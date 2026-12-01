# -*- coding: utf-8 -*-
"""云海 后端入口：无限画布（分镜台）+ 画布管理 + 手动资产库 + 生成通道。

范围：
  页面 / 画布 CRUD 与命名版本 / 单画布 JSON 导入导出 / 全量 zip 导入导出导入任务 /
  媒体上传与访问（Range、缩略图、尺寸）/ 节点剪贴板 / 手动维护的资产库 /
  统一生成通道（本地 ComfyUI + H3 引擎 + 模型接入登记的厂商）/ 跑片快照 / 状态

不包含（完整版 storyboard-canvas 才有）：
  提示词库、星图工作台、3D 导演台、AI 助手、画布 V2。相关接口返回 501 + 中文原因，
  列表类接口返回空数组——按钮照原样留在界面上，点了就知道本版本没有后端。

本模块只做编排：路由按域拆在 routes_canvas / routes_media / routes_imports /
routes_assets / routes_gen。
运行：python run.py（默认 127.0.0.1:3200）
"""
from __future__ import annotations

import os
import re

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import __author__, __author_douyin__, __demo_url__, __version__
from . import apps, asset_version, assets, auth_guard, canvas_store, clipboard_store, config, depcheck, diag
from . import live_bridge
from . import imports, net_config, transfer
from . import (routes_assets, routes_agent, routes_agent_pipelines, routes_canvas,
               routes_gen, routes_gen_concurrency, routes_h3_lint, routes_imports,
               routes_import_simple, routes_pipeline_runs, routes_plugins,
               routes_provider, routes_provider_wizard, routes_prompt_ai,
               routes_prompt_skills, routes_update)
from . import (routes_app_exec, routes_channels, routes_mcp, routes_net,
               routes_plugin_host, routes_plugin_roots, routes_studio, routes_taskcenter)
from . import routes_auth
from . import routes_media as media_routes
from . import routes_home
from . import routes_live
from . import routes_node_pack
from . import routes_canvas_tools
from . import routes_reveal
from . import tasks, tool_links, workflow_registry
from . import pipeline_runners, pipeline_runs

APP_VERSION = __version__
APP_AUTHOR = __author__
APP_AUTHOR_DOUYIN = __author_douyin__
APP_DEMO_URL = __demo_url__
config.ensure_dirs()
imports.init()
# 实时桥令牌先落地：MCP 脚本 / 连接器安装器在「还没人调过接口」时也要能读到。
live_bridge.token()

app = FastAPI(title="云海", version=APP_VERSION)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.ALLOW_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
# 打开画布要一次性拉 h3-canvas.js + 画布 JSON（MB 级），压缩能省一半以上传输。
app.add_middleware(GZipMiddleware, minimum_size=1024)


# ------------------------- 静态资源缓存头 -------------------------
# 前端约定：JS/CSS 引用带 ?v= 版本号（改文件必递增），可给长缓存；
# 缩略图按文件 mtime 做缓存键，用一周短缓存兜底。
_STATIC_CACHE_RE = re.compile(r"\.(js|mjs|css|png|jpg|jpeg|svg|webp|ico|woff2?)$", re.I)


@app.middleware("http")
async def _static_cache_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/") and _STATIC_CACHE_RE.search(path):
        if "v=" in request.url.query:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "public, max-age=3600"
    elif path.startswith(("/api/media-preview", "/api/media-size")):
        response.headers["Cache-Control"] = "public, max-age=604800"
    elif (response.headers.get("content-type") or "").startswith("text/html"):
        # HTML 入口页必须可协商缓存：浏览器对无 Cache-Control 的响应会按
        # Last-Modified 启发式缓存，HTML 里的 ?v= 版本号就永远走不到新 CSS/JS。
        response.headers["Cache-Control"] = "no-cache"
    return response


# ------------------------- 准入与安全头 -------------------------
# Host 头必须是本机名，否则 421：防 DNS rebinding（恶意域名解析到 127.0.0.1 后
# 浏览器会把它当同源，能读到本机接口的响应）。对外提供服务须显式关掉这道闸。
#
# 访问鉴权（设置 → 常规）是**另一件事**：默认关闭，开启后全站要 HTTP Basic。
# 为什么用 Basic 而不是给前端发 token：页面、图片、iframe 嵌入页都在同一个源上，
# 只有浏览器自带的凭据缓存能一次覆盖它们；自定义头覆盖不了 <img>/<iframe>。
# `/api/mcp` 自己有一套 Bearer 令牌（外面客户端不一定能弹 Basic 框），单独放行。
def _host_name(value: str) -> str:
    raw = (value or "").strip().lower()
    if raw.startswith("["):                    # [::1]:3200
        return raw.split("]", 1)[0] + "]"
    return raw.split(":", 1)[0]


_AUTH_SKIP_PATHS = ("/api/mcp", "/mcp")

_AUTH_HTML = (
    '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">'
    '<title>需要登录 · 云海</title></head>'
    '<body style="margin:0;display:flex;align-items:center;justify-content:center;'
    'height:100vh;font:15px/1.7 system-ui,-apple-system,Segoe UI,Microsoft YaHei,sans-serif;'
    'background:#111;color:#eee">'
    '<div style="max-width:460px;padding:28px;border:1px solid #333;border-radius:14px">'
    '<b style="font-size:17px">这台机器开启了访问鉴权</b>'
    '<p style="color:#aaa;margin:10px 0 0">浏览器应该弹出登录框。没弹或忘了账号密码时：'
    '在设置里关掉鉴权，或设环境变量 <code>SIMPLE_AUTH_DISABLED=1</code> 重启，'
    '也可以删掉数据目录里的 <code>auth.json</code>。</p>'
    '</div></body></html>'
)


def _auth_needed(request: Request) -> bool:
    """这一条请求要不要过 Basic。开关关闭时一律不拦（默认形态不变）。"""
    if request.method == "OPTIONS":        # CORS 预检不带凭据，拦了等于把跨源接口弄死
        return False
    if request.url.path in _AUTH_SKIP_PATHS:
        return False
    return auth_guard.enabled()


def _unauthorized(request: Request) -> Any:
    """401 必须带 WWW-Authenticate，否则浏览器不弹框、只看到一串 JSON。"""
    headers = {"WWW-Authenticate": auth_guard.REALM}
    wants_html = "text/html" in (request.headers.get("accept") or "")
    if wants_html and not request.url.path.startswith("/api/"):
        return HTMLResponse(_AUTH_HTML, status_code=401, headers=headers)
    return JSONResponse({"detail": "需要登录：这台机器开启了访问鉴权"},
                        status_code=401, headers=headers)


@app.middleware("http")
async def _guard_and_security_headers(request: Request, call_next):
    blocked = False
    # 设置里明确选了非回环监听时，保存那一步已经强制要求先开鉴权；这里随之放行
    # Host 白名单，否则「改成 0.0.0.0」会让局域网请求全被 421 挡回去。
    if not (config.ALLOW_REMOTE or net_config.external_listen()):
        name = _host_name(request.headers.get("host", ""))
        blocked = bool(name) and name not in config.LOOPBACK_HOSTS
    if blocked:
        response = JSONResponse(
            status_code=421,
            content={"detail": "只接受本机回环地址访问。要在局域网提供服务：先打开"
                               "「设置 → 常规 → 访问鉴权」，再把「服务监听」改成"
                               " 0.0.0.0（或设 SIMPLE_ALLOW_REMOTE=1）"},
        )
    elif _auth_needed(request) and not auth_guard.check(
            request.headers.get("authorization", "")):
        response = _unauthorized(request)
    else:
        response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


@app.get("/api/edition")
async def edition_info():
    """前端据此显示/隐藏生成入口（SIMPLE_GENERATION_ENABLED=0 可关掉）。"""
    return {"edition": config.EDITION, "generation": config.GENERATION_ENABLED,
            "version": APP_VERSION,
            # 静态资源的统一版本戳（HTML 里的 ?v= 就是它）：前端自检、排错时对一下
            "asset_version": asset_version.stamp()}


# ------------------------------- 页面 -------------------------------

@app.get("/")
@app.get("/home")
async def index():
    """主页：把画布与灵感市集收在一屏（继续创作 + 画布 × 灵感 + 来源）。

    以前 `/` 直接 302 到画布管理，落地即「一屏卡片」；现在先进主页，
    画布管理仍是独立页面（`/canvas-list.html`），侧栏「全部画布」照旧。
    """
    return _html("home.html")


def _html(name: str) -> HTMLResponse:
    """入口页统一出口：版本戳在这里注入，源码里不写死 ?v=（app/asset_version.py）。

    静态资源是一年 immutable，页面是 no-cache，所以「新 HTML 配旧 JS」只可能发生在
    版本号写死在源码里的时候。把注入收到一个函数里，全部页面必然同戳。
    """
    page = config.STATIC_DIR / name
    if not page.is_file():
        raise HTTPException(status_code=500, detail=f"缺少 static/{name}")
    return HTMLResponse(asset_version.render(page))


@app.get("/h3")
@app.get("/h3/")
@app.get("/h3/{canvas_id}")
async def h3_console(canvas_id: str = ""):
    """分镜台：一台画布一个 URL，前端按路径里的 id 载入。"""
    return _html("h3.html")


@app.get("/canvas-list.html")
@app.get("/canvases")
async def canvas_page():
    return _html("canvas-list.html")


@app.get("/asset-manager.html")
@app.get("/assets-library")
async def asset_page():
    """资产库：只收手动保存的素材（画布右键「保存到我的资产」或页面里的上传）。"""
    return _html("asset-manager.html")


@app.get("/workflow-hub.html")
@app.get("/workflow-hub")
@app.get("/models")
async def workflow_hub_page():
    """老「模型接入」页已并入「模型接入与互通」。

    老书签不能 404：302 到合并页的「已接入的模型」段落。页面文件已删除，
    导入/导出/模型管理只有一份实现，免得两页各自长一半功能。
    """
    return RedirectResponse(url="/workflow-exchange#models", status_code=302)


@app.get("/settings.html")
@app.get("/settings")
async def settings_page():
    """设置落地页（2026-11-15 末次调整：设置改成全局弹窗，AGENTS 9.3）。

    设置本身不再是「一页」：`static/js/settings-modal.js` 在每个页面都能调出来
    （顶栏按钮 / 侧栏「设置」项 / Ctrl+,），左栏分类、右栏内容，其中模型接入 /
    执行端 / 插件 / 工作流互通用 iframe 载入各自原页面（?embed=1）。

    这个路由只剩「落地」一件事：书签、深链 `/settings?tab=mcp`、刷新都落在这里，
    页面自动把弹窗打开。老书签不会 404，也不会看到两套并存的设置界面。
    """
    return _html("settings.html")


@app.get("/plugins.html")
@app.get("/plugins")
async def plugins_page():
    """渠道插件管理：导入 zip、插件设置、连接检查、启停与卸载。"""
    return _html("plugins.html")


@app.get("/workflow-exchange.html")
@app.get("/workflow-exchange")
async def workflow_exchange_page():
    """工作流互通中心：ComfyUI ⇄ 画布，引导 / 专家两种模式（AGENTS 15.4）。"""
    return _html("workflow-exchange.html")


@app.get("/param-panel.html")
@app.get("/param-panel")
async def param_panel_page():
    """参数面板设计器：把工作流的每个输入分成开放 / 固定 / 不暴露，并预览简化面板。"""
    return _html("param-panel.html")


@app.get("/model-app.html")
@app.get("/model-app")
async def model_app_page():
    """模型应用：按契约渲染表单 + 效果示例 + 立即运行（第 5.1 节的「用」侧）。"""
    return _html("model-app.html")


@app.get("/apps.html")
@app.get("/apps")
async def apps_page():
    """AI 应用库：用户导入的工作流按分类成应用，可调试 / 配封面 / 转内置。"""
    return _html("apps.html")


@app.get("/channels.html")
@app.get("/channels")
async def channels_page():
    """渠道：一个渠道 = 多台 ComfyUI 节点；设一次全局默认，应用即可免配。"""
    return _html("channels.html")


@app.get("/comfy-simple.html")
@app.get("/comfy-simple")
async def comfy_simple_page():
    """ComfyUI 简洁模式：一页四段汇总，不新增配置存储（AGENTS 9.4）。

    地址 / 节点读 `/api/exec-channels`，工作流读 `/api/gen/workflows/imported`，
    显存读 `/api/comfy/memory`；高级项折进 details，链接回各原页面。
    设置弹窗的第八类用 iframe `?embed=1` 载入本页，功能仍是「一份实现」。
    """
    return _html("comfy-simple.html")


@app.get("/model-providers.html")
@app.get("/model-providers")
async def model_providers_page():
    """模型接入：连接 / 模型 / 协议 v2 三张表的界面（AGENTS 13.4 的后端在这里有入口）。

    与「渠道」页不是同一套登记：渠道页的外部 API 服务商还是老 `external_models.json`，
    这个页面读写的是 `data/providers.json`。两套并行跑，页面上的「导入旧配置」
    负责把老的搬过来，不删旧文件。
    """
    return _html("model-providers.html")


@app.get("/pipelines.html")
@app.get("/pipelines")
async def pipelines_page():
    """AI 流程：步骤 / 技能 / 厂商三张可换的旋钮。

    后端在 `app/agent_pipelines.py`（校验、解析、给模型的上下文），本页只做编辑。
    设置弹窗用 iframe `?embed=1` 载入，仍是「设置只有一份实现」（AGENTS 9.3）。
    """
    return _html("pipelines.html")


@app.get("/tasks.html")
@app.get("/tasks")
async def tasks_page():
    """任务中心：本机 ComfyUI / 外部 API / 云端共用的一本任务账。

    每条记录带出入参、审计报文与状态流水 —— 排错和看进度都在这一屏，
    不用再去三个页面拼「到底哪一步慢、对方到底回了什么」。
    """
    return _html("tasks.html")


@app.get("/plugin-roots.html")
@app.get("/plugin-roots")
async def plugin_roots_page():
    """高级：按插件逐台调执行池（并发 / 线程 / 调度 / 四档超时）。

    日常配置请走「渠道」页；这里是给需要精细调参的人留的旧入口（AGENTS 13.1）。
    """
    return _html("plugin-roots.html")


# 页面走 StaticFiles 时不会经过版本注入，里面的 js/css 引用就是裸的；这条把它们
# 也收回出口，免得「直接打开 /static/xxx.html」拿到另一套版本（AGENTS 8.1）。
# 必须注册在 mount 之前，否则被 StaticFiles 抢先。
@app.get("/static/{name}.html")
async def static_page(name: str):
    return _html(name + ".html")


app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")

# 各域路由：画布 / 媒体 / 导入任务 / 资产库 / 生成通道
app.include_router(routes_canvas.router)
app.include_router(media_routes.router)
app.include_router(routes_imports.router)
app.include_router(routes_assets.router)
app.include_router(routes_gen.router)
app.include_router(routes_import_simple.router)  # 极简导入：选类型 + 拖文件，参数按类型自动配好
app.include_router(workflow_registry.router)
app.include_router(apps.router)
app.include_router(tool_links.router)          # 画布工具联动：入口 → 应用 / 工作流的配置
app.include_router(routes_plugins.router)
app.include_router(routes_plugin_host.router)
app.include_router(routes_plugin_roots.router)  # 插件管理：执行端 / 并发 / 调度
app.include_router(routes_app_exec.router)      # 应用管理：选渠道 / 兼容逐台勾选
app.include_router(routes_channels.router)     # 渠道：多节点 + 全局默认
app.include_router(routes_gen_concurrency.router)  # 生成并发：串行 / 并发 N 条（运行期生效）
app.include_router(routes_taskcenter.router)   # 任务中心：所有渠道共用的任务账
app.include_router(routes_studio.router)
app.include_router(routes_node_pack.router)     # 节点类型包：上传/卸载自己的节点类型
app.include_router(routes_canvas_tools.router)  # 画布工具包：本地 ffmpeg 合成工具（不依赖 ComfyUI）
app.include_router(routes_reveal.router)  # 画布素材「打开文件夹」：调起本机文件管理器定位文件
app.include_router(routes_pipeline_runs.router)  # 流水线执行：整跑 / 跑一段 / 只跑一步 + 确认点

# 上次进程还在跑的流水线，开机先收尾成「中断」——
# 不收的话它们会永远显示 running，而实际上没有任何线程在动。
pipeline_runners.install()      # 挂上能跑的执行器（当前：文本类）
try:
    pipeline_runs.recover_interrupted()
except Exception:            # noqa: BLE001
    pass                     # 收尾失败不该挡住服务启动


# ------------------------------- 节点剪贴板 -------------------------------
# localStorage 只在同源 + 同 profile 的窗口间共享；落一份服务端副本，
# 前端复制时双写、粘贴时按 at 取新的那份。

@app.get("/api/clipboard")
def get_clipboard():
    return {"clipboard": clipboard_store.read_clipboard()}


@app.put("/api/clipboard")
def put_clipboard(payload: dict = Body(default={})):
    try:
        return {"clipboard": clipboard_store.write_clipboard(payload)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --------------------------- 本版本不提供的接口 ---------------------------
# 画布前端（与完整版同源的补丁层）会调这些接口；给明确的 501 + 中文原因，
# 比 404 更好排查。生成链路（任务 / 工作流 / 节点选项 / 快照）已实现，见 routes_gen.py。

_NOT_IN_SIMPLE = "本版本只含画布、画布管理、手动资产库与生成通道，不含%s"


# 提示词联动（节点提示词框的扩写 / H3 适配 / 翻译 / 润色）走已配置的 AI 助手。
# 放在占位接口之前注册，POST /api/prompt-tasks 才会命中真实现。
app.include_router(routes_prompt_ai.router)
app.include_router(routes_prompt_skills.router)  # 提示词技能：SKILL.md 导入 / 安装内置
app.include_router(routes_h3_lint.router)


@app.get("/api/prompt-tasks/{task_id}")
async def prompt_task(task_id: str):
    raise HTTPException(status_code=404, detail="任务不存在（提示词改写是一次性请求，不存任务）")


@app.get("/api/providers")
async def providers():
    """画布基线的旧契约：保留空清单，不动它；提示词联动从 /api/agents 读模型。"""
    return {"providers": []}


# AI 助手侧栏（canvas-agent.js）：配置 / 绑定 / 会话 / 对话。
# provider 适配层在 app/agent_providers/，落盘在 app/agent_store.py。
# 流程配置必须注册在 routes_agent 之前：那边有 PUT /api/agents/{agent_id}，
# FastAPI 按声明顺序匹配，反了的话 /api/agents/pipelines 会被当成一个 agent id，
# 直接 404「找不到助手 pipelines」——配置页看起来能打开，存的时候全是 404。
app.include_router(routes_agent_pipelines.router)  # AI 流程配置：步骤 / 技能 / 厂商可换
app.include_router(routes_agent.router)

# 厂商 / 模型目录 / 协议预览：三张表 + 协议 v2 + 策略表。
# 门面在 app/routes_provider.py，落盘在 app/provider_store.py。
app.include_router(routes_provider.router)

# 「新建连接」向导：草稿态验证 + 一次落盘（AGENTS 13.5）。
# 单独一条前缀是必要的：挂在 /api/model-providers/wizard/* 会被
# POST /api/model-providers/{provider_id}/test 抢先匹配成 provider_id="wizard"。
app.include_router(routes_provider_wizard.router)

# MCP 服务端：开关打开后本项目就是一台 MCP 服务器，外面的 AI 连 /api/mcp 操作画布。
# 门面在 app/routes_mcp.py，开关与 JSON-RPC 在 app/mcp_server.py，工具表复用
# scripts/listening_bridge.py（stdio 模式也用它，不复制第二份）。
app.include_router(routes_mcp.router)

# 访问鉴权：设置 → 常规里的一个开关（默认关闭）。真正拦请求的是上面那个中间件，
# 这里只提供「读状态 / 改用户名密码」两个接口；存储与校验在 app/auth_guard.py。
app.include_router(routes_auth.router)

# 服务监听：设置 → 常规里改监听地址与端口（重启生效）。存储与校验在 app/net_config.py；
# 真正让新地址生效的是 serve.py 启动时读它，以及桌面壳 backend.rs 的 pick_port。
app.include_router(routes_net.router)

# 画布实时桥：外部 AI 通过 SSE 推 tool_call 给「用户正开着的那一屏画布」执行，
# 补的是 REST 工具看不见的活状态（未保存改动 / 选区 / 点生成）。
# 会话与分派在 app/live_bridge.py，工具表在 app/live_spec.py，页面侧在
# static/js/canvas-live-bridge.js。
app.include_router(routes_live.router)

# 运维小接口：版本更新检查（只查不装）、ComfyUI 显存释放。
app.include_router(routes_update.router)

# 数据根：当前在哪、复制到新目录（桌面版「设置 → 更改数据目录」用）。
app.include_router(routes_home.router)

# 模型资源：扫本机已装模型 + 模糊匹配复用 + HF 镜像下载（进度可轮询）


# ------------------------------- 体检 -------------------------------

@app.get("/api/env/check")
def env_check(deep: bool = True):
    """环境自检：依赖、数据根、生成开关、ComfyUI 连通性、工作流缺哪些节点。

    与 `python run.py --check`、冻结版 `--check` 同一份实现（app/depcheck.py）：
    桌面壳首启引导、排错页、远程诊断都读这里，判定口径只有一处。
    deep=false 跳过 /object_info 与节点核对，用于前端轻量轮询。
    """
    return depcheck.run(deep=deep, include_port=False)


# ------------------------------- 状态 -------------------------------

@app.get("/api/status")
async def status():
    # 前端据此判断后端是否已带项目包 / 单画布包能力：旧进程会忽略 project / canvas_ids
    # 参数，把「导出本项目 / 这台画布」悄悄变成全量导出，必须在 UI 上先拦住
    return {
        "version": APP_VERSION,
        "asset_version": asset_version.stamp(),
        # 作者与体验站：设置 → 关于 展示用。联系渠道（抖音）与在线体验的落点。
        "author": APP_AUTHOR,
        "author_douyin": APP_AUTHOR_DOUYIN,
        "demo_url": APP_DEMO_URL,
        "edition": config.EDITION,
        "features": ["project-transfer", "canvas-transfer", "workflow-registry",
                     "workflow-promote", "external-models", "channel-plugins",
                     "plugin-v2", "app-studio", "plugin-roots", "exec-pool",
                     "app-exec", "channels", "model-providers", "provider-gen",
                     "comfy-simple", "import-simple", "mcp-tools", "mcp-server",
                     "agent-pipelines"],
        "generation": config.GENERATION_ENABLED,
        # 实际监听端口（设置里改过就是新值，不是环境变量那份）
        "port": net_config.running()[1],
        "canvas_count": len(canvas_store.list_canvases()),
        "asset_count": transfer.count_media_files(),
        "library_count": assets.count_assets(),
        "data_dir": str(config.DATA_DIR),
        "asset_dir": str(config.ASSET_DIR),
        # 数据根的上一级：data/assets/logs 都在它下面。设置页「数据目录」显示的
        # 是这一级（整个家），改成新路径也是改它 —— 只改 data/ 会导致素材留在原地。
        "home_dir": str(config.HOME_ROOT),
        # 桌面壳启动后端时注入的标记：网页版没有它，「改数据目录」按钮只在桌面版出现。
        "is_desktop": os.environ.get("LIBTVS_DESKTOP") == "1",
        "degraded": diag.recent(10),
        # 本地执行端的并发闸门现状：running=正在占显存、waiting=在自家队列里等。
        # 显存只有 16G、H3 基线 14G，看到 waiting>0 说明有人被排队了，不是卡死。
        "gen_queue": tasks.gate_stats(),
    }
