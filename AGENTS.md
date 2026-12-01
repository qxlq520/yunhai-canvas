# AGENTS.md · 契约与接手指南（v3 · 2026-11-27）

> **改代码前先读本文件**；项目是什么、怎么跑、接口有哪些见 `README.md`，版权与第三方依赖见 `NOTICE`。
>
> **契约优先于个人偏好**：觉得某条不合理，先改这份文件（并说明理由），再改代码。代码是契约的实现，
> 不是反过来。
>
> **日志不在这里**：按批次的现场 / 根因 / 修法 / 门禁数字全在 `docs/history/`（本机私有，不入库；见 §26）。
> 本文件只回答三件事 —— 什么不能碰（§3 红线）、怎么算完成（§6 门禁）、这类改动该落在哪。
>
> 读法：先 §3 + §6，再按你要动的区域挑一节；`§N.M` 是本文件的编号，代码注释里的
> `AGENTS 9.5` 指的就是这里的小节。

---

## 目录

| § | 主题 | 什么时候读 |
| --- | --- | --- |
| 1 | 定位与不做的事 | 判断某功能该不该存在 |
| 2 | 命名规约 | 改文案、页面标题、品牌图形 |
| 3 | 红线 R1–R20 | 动手之前 |
| 4 | 开源发布规范 | 新增依赖、新增目录、发布前 |
| 5 | 分支与提交 | 每次提交 |
| 6 | 验收门禁 | 改完必跑 |
| 7 | 前端：基线 + 补丁层 + UI 验收 | 改 `static/` |
| 8 | 静态资源与主题 | 改样式、改版本戳、改主题 |
| 9 | 页面与设置 | 改导航、设置弹窗、MCP 开关 |
| 10 | 导入导出 | 碰导入链、碰画布包 |
| 11 | 插件 v2 | 碰插件包与执行端归属 |
| 12 | 生成通道 | 接模型、接工作流 |
| 13 | 渠道与模型接入 | 碰渠道、厂商、模型分类 |
| 14 | 画布选模型 | 碰模型下拉与参数栏 |
| 15 | 工作流契约 | 碰参数、占位符、互通中心 |
| 16 | 画布节点标准 | 新增节点类型 |
| 17 | 画布资源模型 | 碰节点资源与工具绑定 |
| 18 | 任务、并发与流水线 | 碰调度、流水线、媒体操作 |
| 19 | AI 助手 | 碰全局助手面板 |
| 20 | 桌面壳（Tauri） | 碰窗口、打包、外链 |
| 21 | 代码地图 | 找文件在哪 |
| 22 | 不变量 | 重构前 |
| 23 | 已知坑 | 排查怪现象 |
| 24 | 与完整版的关系 | 同步基线前 |
| 25 | 许可与来源 | 引入第三方 |
| 26 | 工作日志与旧编号索引 | 查历史、找旧号 |

## 1. 一句话定位


画布产品的轻量版：**无限画布（分镜台）+ 画布管理 + 手动资产库 + 统一生成通道**。

- 前端画布与完整版**同一份基线**（`static/js/h3-canvas.js`、`static/css/h3-canvas.css`），
  补丁层整套一致 → 观感、交互不分叉。
- 后端自己实现，只保留一条**生成通道**：本地 ComfyUI（含 H3 引擎）与「模型接入」登记的厂商
  （2026-11-22 起 RunningHub 整条链路已拆除，云端只走通用接入，见 §26，原 4.51）。
- 资产库只有「手动收录」一种形态：没有目录扫描、没有自动同步、没有后台轮询。
  生成产物**也不会**自动入库——要进库就点「保存到我的资产」。

明确不做：提示词库、星图工作台、3D 导演台、画布 V2、云端账号体系、工作流互通入口（2026-11-12 用户口径撤除；页面保留可直达，生成链不受影响）。
（AI 助手对话已于 2026-11-10 落地后端，见 §26；本地 CLI / ACP provider 为后续阶段。）
这几个入口在前端可能还在（跟完整版一致），后端一律回 501 + 中文原因，列表类返回空数组。

## 2. 命名规约（2026-11-13 定，优先级高于历史记录）

**产品名只有一个：云海。** 只出现在每页 logo 旁的 `.brand-name` / `.h3-side-name`、启动横幅、
OpenAPI 标题、README / NOTICE 的产品名位置。

- 其余用户可见文案只用**功能名**：`分镜台`、`画布管理`、`AI 应用`、`模型应用`、`参数面板`、
  `资产管理`、`插件管理`、`插件界面`、`工作流互通`。页面 `<title>` 只写功能名，不带「· 云海」后缀。
- 默认新建画布名统一 `画布`（`canvas-list.js` 两处、`h3-canvas.js` 一处、`routes_canvas.py` 一处）。
- **侧栏品牌图形 16 页统一**，唯一来源是 `scripts/brand_icon_sync.py` 的 `BRAND_SVG`：改图改那里，
  再跑 `python scripts/brand_icon_sync.py`；`--check` 由
  `test_brand_icon_is_uniform_across_pages` 每次门禁执行，手改任何一页当场红。
- 现用图形：**五根波形柱**（高 6.8 / 13.2 / 18 / 10.8 / 4.8，x 起步 2.1、间距 1.7、宽 2.6、
  圆头 r1.3），中柱最高，五档 opacity（.5/.72/1/.8/.45）。不需要任何附加元素就能在 21px 下
  读成音频。**已否决、不要重提**：声波扩散（像 wifi）、单轨+进度头（像加号）、四轨时间线
  （像筛选器）、音量阶梯（像文字段落）、双轨+播放头（像滑块）、三横线的任何变体、各页功能 SVG。
- 容器是径向渐变（左上有光源）+ 顶面玻璃高光 + 内描边 + 品牌色外晕：自建页在 `shell.css`，
  画布页在补丁层 `canvas-node-ux.css`，**`h3-canvas.css` 基线一字不改**（R3）。
- favicon 与侧栏**同构**：`brand_icon_sync.py --icon` 按同一份 24 网格重画
  `static/images/logo.png`；`<link rel="icon">` 16 页统一指向它，版本戳由出口注入（§8.1）。
  **不许往侧栏塞 `<img src="/static/images/logo.png">`**。
- **不随品牌改名**（改了丢数据或破兼容）：`format` 值（`storyboard-canvas`、`storyboard-package`、
  `storyboard-channel-plugin`）、`sourceType='libtv'` / `node.libtv` / `__libtv` 协议字段。
  ~~导出元数据 `generator.app`、导出 zip 文件名前缀、`SIMPLE_HOME` 默认目录名与 `.env` 里的路径注释、
  `LICENSE` / `NOTICE` 的 `storyboard-canvas-lite contributors` 版权署名~~
  （2026-11-30 用户拍板：这些都是自家服务，统一改成 `yunhai-canvas`，旧值只出现在
  旧导出文件里，导入链不校验 `generator.app`，改了不破兼容）。
- `AGENTS.md` 历史日志、`tests/功能测试报告.md` 里的旧名属**归档记录**，不追溯改写。

## 3. 红线


| # | 约束 |
| --- | --- |
| R1 | `data/`、`assets/`、`logs/`、`tmp_*`、`.env`、`*.db` 一律不进版本库；长期部署用 `SIMPLE_HOME` 把运行数据搬到仓库外 |
| R2 | 用户数据只增不毁：删除只能软删（`deleted_at`）或显式 `purge`；写盘先 `tmp + os.replace` |
| R3 | `static/js/h3-canvas.js`、`static/css/h3-canvas.css` 与完整版共用同一份基线，**默认不改**；指纹**现算**（`python scripts/baseline_fingerprint.py`），文档里不写死哈希（写过的都过期了）。确需改动要两个仓库同步提交、在 §7.1 登记偏移并重跑门禁 |
| R4 | URL 契约不变：`/assets/<input\|output>/<rel>`、`/api/view?filename=&type=&subfolder=`；画布 JSON 的 `format` 与 `sourceType`（含 `'libtv'` 这个枚举值）不得改名，改了旧画布全废 |
| R5 | 依赖白名单：`fastapi` `uvicorn` `python-multipart` `pillow` `httpx` `mcp`（测试再加 `pytest`）。新增包必须：宽松许可（MIT/BSD/Apache-2.0/ISC）、写进 `requirements.txt`、在 `NOTICE` 与 `LICENSING.md` 第 3 节各补一行 |
| R6 | 安全面不放宽：CORS 不许 `*`，默认只绑 `127.0.0.1`，不新增无鉴权的外部监听；`SIMPLE_ALLOW_REMOTE=1` 只允许用户自己打开。访问鉴权（设置 → 常规 → 「访问鉴权」，HTTP Basic，`app/auth_guard.py`）**默认必须关闭**——保证 clone 即用、零配置能进来；开启由用户自己设账号密码，密码只存 PBKDF2 派生值。设置里的「服务监听」允许改 host/port，但**改非回环地址前必须先开鉴权**（`net_config.update` 硬拦，400），且默认值仍是回环 |
| R7 | `async def` 里不许有同步 sqlite / httpx / 大文件读写 / Pillow / ffmpeg；放普通 `def` 或 `run_in_threadpool` |
| R8 | 不整读大文件：上传、下载、打包、缩略图、产物回传必须流式（`copyfileobj` / `iter_bytes` / 流式 Range） |
| R9 | 迁移/导入不改原数据：保留节点结构与 URL，只换 `id`、重置 `created_at` |
| R10 | 不加前端构建链：无 npm / vite / CDN，保持原生 ES 与离线可跑 |
| R11 | 不膨胀：新增 Python 模块 ≤ 400 行，单函数 ≤ 60 行；`main.py` 只做编排（路由按域拆在 `routes_*.py`）。照搬既有的大模块（`canvas_store.py`、`snapshots.py`、`workflow_spec.py`）保持原样，长度不为它们开例外 |
| R12 | 不许改测试来变绿：测试失败先修代码；新增行为要有对应用例 |
| R13 | 不写死平台：多路径用 `sysenv.split_paths()`、进程/端口用 `procutil.*`；服务端代码里不许出现盘符路径、`curl.exe`、`taskkill`、`netstat -`、`creationflags=` |
| R14 | 仓库里不许出现密钥、个人绝对路径、私有模型文件名、真实用户素材（见第 3 节，脚本可查） |
| R15 | 文档只引用本仓库真实存在的路径；引用完整版才有的文件要写明「完整版才有」 |
| R16 | 前端静态资源引用**不写版本号**：`?v=` 由服务端出口按 `static/` 最新 mtime 统一注入（`app/asset_version.py`，见 §8.1），源码里写死就是第二份来源；改完界面跑 `python scripts/cache_bust_check.py` |
| R17 | **临时文件不进工作区**：根目录只放白名单文件（见 2.7），一次性校验/调试脚本写到 `<SIMPLE_HOME>/tmp`，用完删掉；要长期保留就变成 `tests/` 里的用例。`.gitignore` 只是第二道防线，不是许可 |
| R18 | 插件 v2 允许包内携带**纯前端** HTML/JS/CSS，但必须放进 `sandbox` iframe（不给 `allow-same-origin`），只能经 `postMessage` 桥通信；服务端逐接口校验 `appid` + 注册密钥 + `permissions` 白名单。包内不许有后端可执行代码、不许外联 CDN（见 §11.1） |
| R19 | 插件的 `data_dir` / `config_dir` 在导入时配置，外部路径用 `sysenv.split_paths()` 解析并做越界校验；注册密钥由主程序生成，只存环境变量名与哈希，不回显、不入库（见 §11.1） |
| R20 | 设置只有一份实现：`static/js/settings-modal.js` 是唯一界面，`static/settings.html` 只做落地壳（书签 / 深链 / 刷新不 404）；接入分类用 iframe 载入原页面（`?embed=1`），**不许在弹窗里再写一套表单**，也不许把整页形态复活成第二套。**唯一例外：AI 助手栏**（它管 `data/agents.json`，没有独立整页可嵌，见 §9.4） |

---

## 4. 开源发布规范（本项目的核心约束）


这套东西是要开源的，所以「能跑」不等于「完成」：**仓库里带的每一个字节都会被人下载**。
下面四类规则由 `scripts/open_source_check.py` 机械检查，不靠记性。

### 4.1 发布集 = git 会带走的文件


```
app/  static/  tests/  examples/  workflows/_spec/
scripts/  README.md  AGENTS.md  NOTICE  LICENSE  LICENSING.md  requirements*.txt  .env.example  run.*  serve.py
```

`workflows/` 只有 `_spec/`（变量与自定义参数目录）随仓库走；模板不再随仓库分发——
目录里的每一条都来自用户上传（`workflows/imported/`，`.gitignore` 挡掉，属用户资产）。
`workflows/ui/`、`workflows/comfyui/`、`workflows/custom/`、`workflows/*.json`（根目录实验件）
是本机原始导出与私有模板，**已在 `.gitignore` 里挡掉，别再放回来**。

### 4.2 绝对不能入库


| 类别 | 说明 | 检查 |
| --- | --- | --- |
| 凭据 | 模型接入的厂商 Key、ComfyUI token、任何 `sk-` / `Bearer` / PEM 私钥 | `open_source_check` P0 |
| 个人路径 | `C:\Users\<名字>`、`/home/<名字>`、`/Users/<名字>` | 同上 |
| 私有模型名 | 工作流里的 `unet_name` / `lora_name` / `vae_name` / `clip_name` | `--tier release` |
| 用户数据 | `data/`（画布、任务、快照）、`assets/`（素材）、`logs/`、`*.db` | `.gitignore` + P0 |
| 中间产物 | `tmp_*`、`__pycache__/`、`.venv/`、浏览器 profile、`*.bak` | `open_source_check` P0（见 2.7） |

### 4.3 品牌与命名中性


- 前端（`static/**`）不出现第三方产品名。允许的例外只有数据契约：
  `sourceType` 的枚举值 `'libtv'`、节点字段 `node.libtv`——**改它们会丢老画布的来源**，一律保留。
- 注释与帮助文案不写「某某同款 / 对齐某某」，只描述行为本身。
- **全仓**不许点名外部项目当出处或卖点：代码注释、对外文案、本机私有的 `docs/share/`
  草稿与 `docs/history/` 日志一视同仁——「借鉴 X」「照搬 X」「学自 X」「X 同款」
  「X 官方本地版」一律改成对自家机制的客观描述。别在日志里写外部项目名，也别引用用户
  原话带出项目名（写成需求陈述）。这两个目录不入版本库（`check_private_dirs` 机械检查），
  `open_source_check` 的 `LINEAGE_RX` 仍会检查发布集，大小写敏感：小写 `infinite-canvas`
  是 format 取值（R4），不算违规；`tests/` 里指向完整版仓库的相对路径是跨仓库校验的
  真实依赖，也不算。
- 第三方模型名（Krea2、Qwen、Kling、MiniMax…）**只能作为数据出现**：模型目录条目、
  endpoint、参数声明。不要写进项目名、按钮文案或文件头注释里当卖点。

### 4.4 模型权重的占位符机制


仓库里的工作流**只写占位符**，真实文件名放 `.env`（不入库），加载时透明替换：

```
h3-base-model.safetensors        → SIMPLE_MODEL_H3_UNET
h3-single-unit-model.safetensors → SIMPLE_MODEL_H3_UNET_SINGLE
h3-text-encoder.safetensors      → SIMPLE_MODEL_H3_TEXT_ENCODER
其余                              → SIMPLE_MODEL_MAP='{"占位符":"真实文件"}'
```

没配映射时占位符原样保留：浏览、排节点、存盘都正常，只有提交生成会明确报
「占位符没有映射」。实现见 `app/workflow_models.py`，规则见第 6 节。

> **内置模板的边界（2026-11-26 更新，取代 2026-11-21 的「只带 5 个」）**：
> `workflows/canvas/` 里 13 套模板**全部随安装包**（8 图片 + 5 视频）。判据没变，
> 还是「开源用户装完能不能直接跑」——变的是依赖：VOSR2 + SeedVR2 高清修复这套要的
> `ComfyUI-VOSR2`、孤海节点与 SeedVR2 权重，整合包里已经带齐，所以 0.2.28 起随包
> （原先 `ship: false`，装完在应用库里看不到它）。作者的实验模板（MV、语音克隆、
> H3 二采升格、私有分镜工程等 9 套）在 `workflows/_local/`，不进列表也不进包。
>
> 控制开关是 `workflows/_spec/builtin_apps.json` 每条的 `ship` 字段，**唯一真源**，
> 两层都读它：打包 `build_backend.shipped_canvas()` 逐文件收，落盘
> `workflow_seed.shipped()` 只铺标记过的。清单读不出来时两层都退回整目录 ——
> 宁可多发，不能让一次读文件失败把应用库变成空的。
>
> 清单、插件、权重与 `.env` 示例：`docs/default-templates.md`。
> 门禁：`release_check` 的「内置应用」查双向（该发的在不在 / 不该发的混没混进包）；
> `tests/test_core.DefaultTemplateShipTests` 另查「默认模板是否已进 git」——
> 这条不是多余的：5 个 Qwen 模板曾经全是 untracked，作者本地跑得好好的，
> clone 下来仓库里根本没有它们。
>
> 占位符化脚本（`scripts/placeholderize_workflows.py`）保留给用户上传的自带权重模板用；
> 导入器从契约反推参数落点与参考槽，上传条目与原内置条目同权。

### 4.5 依赖与许可


- 运行时依赖只有 `requirements.txt` 里那 6 个；`requirements-lock.txt` 是「验证过的那一套版本」。
- 代码里 `import` 的第三方模块必须能在 `requirements.txt` 找到（`PIL`→`pillow`、`multipart`→`python-multipart`），
  否则新机器装完直接起不来——这条也在检查里。
- 引入 GPL / AGPL / SSPL 会让整个项目失去商用自由，**直接拒绝**。

### 4.6 发布前检查（必跑）


```bat
python scripts\open_source_check.py                  :: repo 档：日常应全绿
python scripts\open_source_check.py --tier release   :: release 档：额外查工作流占位符
python scripts\placeholderize_workflows.py --apply   :: 只在需要清债务时跑（会改模板，先预览）
```

退出码：`0` 通过 / `1` 有 P0 / `2` 只有 P1 提醒。发布 tag 之前 release 档必须为 0 项。

### 4.7 工作区洁净（临时文件纪律）


`.gitignore` 只能保证「不提交」，保证不了「根目录不变垃圾场」。`tmp_import_check.py`
这种一次性的校验脚本就算进了 ignore，也会被 IDE、全文搜索、`ls` 反复看见，
下一个人（或下一个 AI 会话）会以为它是入口脚本，然后继续往里加。

**根目录只允许这些**（`scripts/open_source_check.py` 的 `ROOT_ALLOWED_*` 是唯一口径）：

```
目录  app/ assets/ data/ examples/ logs/ scripts/ static/ tests/ workflows/
文件  .env .env.example .gitignore AGENTS.md LICENSE NOTICE README.md
      requirements.txt requirements-dev.txt requirements-lock.txt run.py run.bat run.sh serve.py
```

新加根目录文件 = 改契约：先在脚本白名单里加名字并说明理由，否则检查直接红。

规则：

1. **草稿脚本放运行目录**：`cd` 到 `<SIMPLE_HOME>/tmp`（默认 `data/tmp`，整个 `data/` 已被忽略）
   或系统临时目录再建文件，用完删掉。**不许落在仓库根目录与源码目录**——
   这两处的文件会被当成项目的一部分。
2. **要留就变成用例**：验证一个行为 → 写进 `tests/test_e2e.py`（或 `tests/test_core.py`），
   让它以后每次都被跑；不许停在「我本地试过了」。
3. **命名即判据**：`tmp_` / `temp_` / `scratch` / `debug_` / `untitled` / `new_` / `copy of` / `新建`
   开头的文件，出现在仓库任何位置都算 P0（`tests/` 里也不许）。
4. **截图/录屏不进仓库**：产品资源只放 `static/`（如 `static/images/logo.png`）；
   验证用的截图、录屏、抓包留在仓库外（`<SIMPLE_HOME>/tmp/shots/`），否则 P1 提醒。
5. **收尾清干净**：跑完门禁会生成 `__pycache__/`、`.pytest_cache/`，提交前删掉（P1 会提醒）。
6. **提交前自检**：`git status --short` 只应出现你打算改的那些路径；多出来的先解释清楚再提交。

## 5. 分支与提交


**`master` 只接收合并进来的改动，不接受直接提交。** 日常提交落在 `dev`；**合并 `master` 必须由用户显式授权**
（2026-11-29 用户定），AI 不许在改完代码后自行 `merge` / `push master`——先把改动提交到 `dev`、报清状态、等一句
「合吧」再动手。没等到授权就一直停在 `dev`，堆多少个提交都没关系。

```
git switch dev                      # 日常就在这里改、在这里提交
git switch -c feat/口型贴轨          # 单个功能可以再拉短分支
# —— 到这里停手，向用户报告改了什么、门禁数字，等授权 ——
git switch master                   # 仅当用户明确说「合并 / 合 master / 发版」时
git merge --no-ff dev               # 合并（--no-ff 保留分支痕迹）
git push origin master
```

授权是**单次**的：这一次允许合，不代表下一次也允许；用户说「以后都合」才按那个来。

两条 hook 强制这个流程，脚本在 `.githooks/`（入库、团队共用，不在 `.git/` 里）：

| hook | 拦什么 | 绕过 |
|---|---|---|
| `pre-commit` | 当前分支是 `master` / `main` 时拒绝提交 | `ALLOW_MASTER_COMMIT=1 git commit ...` |
| `pre-push` | 推 `master` 时，`remote..local` 之间没有合并提交就拒绝 | `ALLOW_MASTER_PUSH=1 git push ...` |

**新 clone 必须先启用一次**（`core.hooksPath` 是本地配置，不随仓库走）：

```bash
python scripts/install_hooks.py
```

不做这一步，hook 不生效 —— 提交能过，但下次别人在 master 上看到你的直提会被判流程违规。
绕过开关是给热修留的出口：用了要在提交信息里说明原因，别当成常规路径。

---

## 6. 验收门禁（改完必跑，全绿才算完成）


```bat
python tests\test_e2e.py                       :: 主门禁，起真实服务，依赖 requirements（含 MCP SDK）
python tests\test_core.py                      :: 需要 httpx（TestClient）
python tests\test_live_bridge.py              :: 实况桥：工具表契约 / 令牌 / 分派往返（不开浏览器）
python tests\test_provider_platform.py         :: 厂商平台层：密钥 / 三张表 / 协议 v2，纯函数不联网
python tests\test_comfy_result.py              :: 任务结果判定 / 路径清洗 / 更新检查，纯函数不联网
python tests\test_agent_vision.py              :: 看图：附件 → data URL / 模型能力判断，纯函数不联网
python -c "import compileall; print(compileall.compile_dir('app', quiet=1))"
node --check static\js\canvas-list.js
node --check static\js\edition-simple.js
node --check static\js\site-theme.js
node --check static\js\asset-manager.js
node --check static\js\model-app.js
node --check static\js\param-panel.js
node --check static\js\workflow-exchange.js
for %f in (static\js\canvas-*.js) do node --check %f
python scripts\cache_bust_check.py             :: 版本号只许有服务端一个来源（§8.1）
python scripts\open_source_check.py
:: 服务在跑时
curl http://127.0.0.1:3200/api/status
```

- `test_e2e.py` 是主门禁：自己拉 uvicorn、用临时 `SIMPLE_HOME`、随机端口，离线也能跑。
  生成相关用例走 `tests/fake_comfy.py` 起的假 ComfyUI，**不要求本机真有 ComfyUI**。
- `test_core.py` 走 TestClient；`starlette` 要 `httpx`，装不上时以 e2e 为准，但别删它。
- `open_source_check.py` 同时管两件事：开源红线（第 2 节）与**根目录白名单**（2.7）。
  它变红时先看 `[P0]` 行，多数是「忘了删草稿」而不是功能坏了。
- 跑完门禁记得清 `__pycache__/`：门禁本身会生成它，别让它跟着进提交。
- `cache_bust_check.py` 只看源码（不看 mtime），所以**可以**进 CI：它守的是「别把版本号写回来」。
- **只能单进程、单实例**：画布存储的锁是进程内 `threading.RLock`，`--workers N` 或两个实例共用
  一个 `SIMPLE_HOME` 会互相覆盖（后写赢）。要并发先换文件锁或 SQLite。

手工自查：新建画布 → 加节点 / 连线 / 写提示词 → Ctrl+S → 刷新 → 导出 → 导入 →
删除进回收站 → 恢复；有 ComfyUI 时再点一次生成，看任务进度与快照。
1280×720 可用、控制台 0 报错、Esc 能关浮层。

- **动了界面再加一道**：`tests\ui_shot.py --check`（规范见 §7.4）。e2e 证明不了「元素存在
  但没画出来」，这一步能。

---

- **文档改动也过一道**：`tests/test_core.py::test_agents_refs_resolve` 会扫全仓
  `AGENTS <编号>` 引用，编号必须在本文件里真实存在 —— 重排章节后忘了改引用，当场红。

## 7. 前端：基线 + 补丁层



### 7.1 基线（与完整版共用，默认不改）


`static/js/h3-canvas.js`、`static/css/h3-canvas.css`。
指纹现算：`python scripts/baseline_fingerprint.py`。**不要把数字抄进文档** ——
这里曾经同时躺着两个互相矛盾的哈希、真实值又是第三个，校验意义归零。
改动必须两个仓库同步提交，并在 §7.1 登记偏移。
**本仓库当前有四处基线偏移**：

1. （2026-11-09）`runImage` / `runVoice` 的提交体各加了一个 `snapshot`
   （`canvas_id` / `node_id` / `label` / `seed`），让补丁层能认出「这条请求是哪个
   节点发的」。不接模型时它只是落一份跑片快照，行为与原来一致。
2. （2026-11-10）`saveNodeToAssets` 带上 `gen`（模型 / 尺寸 / 步数 / 种子 / 时长 /
   工作流名快照），并把该函数挂到 `window.__h3`——补丁层（图片右键菜单、dock「存资产」）
   复用同一条 capture 通道。payload 只是多一个可选字段，服务端不认识时会被忽略。
3. （2026-11-13）`deleteNode` 的确认改走 `window.siteConfirm`（站内深色弹窗），删除动作
   拆出 `removeNodeAt(id)`；**只认这个别名、不依赖 `__dlg`**，弹层没加载时回退原生
   `confirm`。非删除类 confirm 未动（插六段式骨架 / 导入画布 / 恢复版本）。
4. （2026-11-29）图片模型的目录查找收成一个入口：`modelByKey` → `pickImageModel` →
   `imageModelOf`。原来 `imageModelOf` 查不到就 `|| IMAGE_MODELS[0]`、`addImageGenNodeAt`
   查不到就 `|| defaultImageModel()`，节点上存着一个目录里没有的 id（下架 / 改过 id /
   老画布）时会换成别的模型**静默跑**，产物带着错的 `modelKey` 落库。现在查不到 →
   `unknownModel(key)` 占位（label 用原值），提交前拦住并提示，右键菜单顶部如实写
   「当前 · X（目录里没有，选一个替换）」。`scripts/hardcode_audit.py` 加了 `fallback`
   规则，`|| X_MODELS[0]` / `|| defaultXxxModel()` 再出现就门禁红。

完整版仓库合并时要带上这四处，否则指纹对不上。

### 7.2 补丁层（本仓库整套持有）


样式 10 个：`canvas-agent` `canvas-asset-bridge` `canvas-boot-boost` `canvas-far-mode`
`canvas-node-dock` `canvas-node-ux` `canvas-ref-click` `canvas-themes` `canvas-wire-select`
`canvas-version-prompt`。
脚本 15 个：上面这些同名 js + `canvas-img-context` `canvas-theme` `canvas-wire-endpoint`
`gg-inline-workflow` `h3-anchor-source` `task-cancel`。
（2026-11-12 起 `canvas-stitch`「视频合成」整体移除，见 §26；后端本就没有对应接口。）
（2026-11-13 追加 `canvas-topbar-tools.js`（右列 ⋯ 收口）与 `canvas-multi-select.js`
（Ctrl+框选 / 批量移动）；两者只挂补丁层，样式复用 `canvas-node-ux.css`。
`msel:change` 的 `detail.multi` 标记手势是不是 Ctrl/⌘ 起的，对比浮层据此让路。）
（2026-11-16 追加 `canvas-groups.js` + `canvas-groups.css`（节点分组：组框 / 组头或框内空白
整组拖动 / 整组执行 / 解组）。这一对自带样式表，`h3.html` 只加一行 script，CSS 由脚本运行时注入。）
（2026-11-21 追加 `canvas-img-compare.js` + `canvas-img-compare.css`：选中恰好 2 个带最终图的
节点 → 选中框下方浮「滑动对比」胶囊 → 全屏浮层叠两张图 + 可拖分割线（clip-path 擦除），
看两图间是否有位移。按钮属性用 `data-c`（分组浮条捕获阶段拦 `[data-a]`）；浮层自建
`.cmp-mask` 不借 `#lightbox`；图片口径只认基线 `finalImageUrl`。同样自带样式表。
浮层里键盘：←/→ 微调（Shift ±10%）、A / B 整幅对照、S 交换左右；Esc 只关浮层
——`keydown` 挂在 **window 捕获**，抢在 msel 的 `document` 捕获（Esc = 清空选中）之前
吃掉，否则关一次浮层选中集就没了。顶栏自带渐变底，压住页头那行面包屑/计时器。）
（2026-11-22 改：对比改成「选中两个同类媒体就**自动生成**」——`msel:change` 里直接 open，
右键「滑动对比」只在「恰好选中两个」时出现，作用退化成「关掉之后叫回来」；原来「单张右键
→ 二级列候选」已删（等于替用户挑对象）。三条刹车：Esc 关掉的那一对不再自动弹
（`dismissedKey`，换过选中集才复位）、浮层已开或 `#panel` 全屏预览开着时不抢屏。
视频对比打开即两路同步起播（等两路元数据都回来才 play，带声被拦则降级静音重试）。
（2026-11-24 补第四条：Ctrl/⌘ 多选手势（`msel:change` 的 `detail.multi`）延迟 900ms 再弹，
期间任何 mousedown / 新的选中集变化都会撤销；Ctrl/⌘ 没松手时浮层加 `.cmp-passthrough`
（`pointer-events:none` + 半透明），点击直接落到下面的画布节点。否则 Ctrl+点第二张图就被
全屏浮层盖住，第三张点不到——用户看到的就是「Ctrl 多选没了」。停手看两图仍会自动弹。）
（2026-11-16 追加 `canvas-side-search.js` + `canvas-side-search.css`：左侧「节点」列表
搜索框，DOM 后处理，不碰基线 `renderSide()` / `sideHTML`。同样自带样式表。）
（2026-11-18 追加 `canvas-live-bridge.js`：实况桥页面侧——连 `/api/live/events` 的 SSE，
把 `tool_call` 在内存 state 上执行并回传结果；不改基线，节点语义复用 `canvas-agent.js`
新暴露的 `window.__cagent`。`h3.html` 只加一行 script。）
（2026-11-15 追加 `canvas-ext-nodes.js` + `canvas-ext-nodes.css`：把本机扩展类型上架到
「添加节点」菜单、按 `x-render` 渲染卡片。基线菜单是写死的六项，别为这个去改 R3。）
（2026-11-26 追加 `canvas-node-time.js` + `canvas-node-time.css`：节点头部的
「生成时间 · 用时」角标 —— 2026-11-26 用户口径「每个节点生成包括版本都要有生成时间，
方便预估」。只读已有字段：时间取该节点当前显示那一版的 `ts`/`createdAt`（图片版本池、
视频 `seg.results`、语音 `n.history`、工具派生节点），用时按产物 url 回查
`state.canvas.logs[].runMs`（图片/语音落盘时写了 outputs + runMs），视频最新版回落
`seg.lastRunSecs`。**不新增落盘字段、不改画布 JSON**；上传/导入素材没有 ts，就不显示
（不拿画布更新时间糊上去）。同一份口径挂在 `window.__nt`，`canvas-gen-history.js`
的版本详情/脚注复用它补「用时」。顺带给基线「N 个版本对比」窗口（`openCompare`，
视频版脚注只有「v3 · 10.0s」）按 `data-cmp-item` 反查补时间。
CSS 在 `h3.html` 静态引入（与 `canvas-node-stack.css` 同一种做法），js 加一行 defer。
（2026-11-29 追加 `canvas-pan-middle.js`：滚珠（中键）按住也能拖动画布 —— 用户
「鼠标左键拖动画布 增加一个 鼠标滚珠按住也能拖动」。基线 `bindBoard` 的入口是
`if (e.button !== 0) return`（R3 不改基线），补丁层在 `#board` 上 **capture** 接管
`button === 1`：`mousedown` 立刻 `preventDefault`（否则 Chromium 开自动滚动圆盘，
松手后页面自己还在滚＝用户眼里的「画布卡死」）；平移只写 `state.view.x/y` +
`__h3.applyView()`，与左键同一条通道，不自己算 transform；**不碰选中态**
（中键是「挪一下看看」，不清 `selId`、不收面板，左键拖空白才清）。收尾认三处：
`mouseup(1)`、`mousemove` 里 `buttons & 4 === 0`、`blur`/`visibilitychange` ——
上游 `releaseGestures` 只管它自己的 drag，补丁层漏一处就会「不按键也一直跟着飘」。
面板 / 菜单 / 顶栏里的中键原样放行；补丁层弹窗挂在 body 上，压根不进 `#board`。
用例 `c268`（真浏览器：位移 140/90 精确跟手、松手收干净、选中态保留、左键平移没被带坏）。）
上面的清单是 §4.2 既有口径，完整引入顺序一律以 `h3.html` 为准。）

- `h3.html` 只静态引入 `canvas-node-ux.css` 与 `canvas-boot-boost.css`，其余 `canvas-*.css`
  由对应脚本运行时插 `<link>`（`CSS_HREF`）。**只搬 js 不搬 css 会出现「本地能跑、部署后没样式」**。
- 引入顺序有依赖：`canvas-asset-bridge.js` 必须先于 `canvas-node-dock.js`（dock 调 `__ab.*`）。
- 刻意没搬的 4 个：`version-switch.js`（要 `/studio.html`）、`director-link.js`（要 `/director.html`）、
  `canvas-v2-link.js`（要 `/canvas-v2.html`）、`edition-canvas-only.js`（会把生成入口藏掉，与第 0 节冲突）。

### 7.3 `edition-simple.js`（本版本独有）


顶栏版本徽标（`/api/status`）+ `<html data-storyboard-edition="simple">` + 侧栏「资产管理」兜底入口。
**不隐藏任何生成入口**：没实装的接口回 501，让画布自己提示。

### 7.4 UI 验收（真实浏览器）


改了 `static/` 下的 HTML/CSS/JS、新增页面、或动了 `svg`/`img`/`button`/`:root` 这类全局
选择器，**必须**按 `.codebuddy/skills/ui-visual-verify/SKILL.md` 走一遍。要点：

- **先量后看**。`getBoundingClientRect()` 与 computed style 是结论，缩略图是印象。
- **DOM 里有 ≠ 画出来了**。`path` 存在、`--dump-dom` 查得到，`rect` 仍可能是 0×0。
- **属性输给样式表**。`<svg width="1276">` 会被 `svg{width:16px}` 覆盖，要写内联 `style`。
- **CDP 传 ws，不传 http 端点**；**不重下浏览器**（用 `%LOCALAPPDATA%\ms-playwright` 缓存）；
  **不写死解释器路径**（`UI_SHOT_PY` + `find_playwright.py`）。
- **截图不进仓库**（落 `%LOCALAPPDATA%\libtvs-shots\`，入库触发红线 P1）。

门禁命令（`UI_SHOT_PY` 指向任意装了 playwright 的解释器）：

```bat
"%UI_SHOT_PY%" tests\ui_shot.py --url http://127.0.0.1:3200/<页面> --wait "<骨架选择器>" ^
    --check --overlap "<列表容器>" --out "%LOCALAPPDATA%\libtvs-shots\<任务>.png"
```

`--check` 有问题时退出码 2，等同于门禁失败。四类问题：`collapsed`（声明尺寸却算出 <2px）、
`overflow-x`（越界且不在滚动容器）、`clipped`（文字硬裁）、`overlap`（同级静态兄弟相交）。
`ellipsis` 单独计数，默认为有意省略，`--strict` 才算问题。

**没有装 playwright 的解释器时不必绕**：`scripts/cdp_shot.py` 只用标准库直连 CDP，
起停自带、判据同一套（同一个 `probe_layout.js`），同样支持 `--cdp` 接管、`--full`/`--shot-el`、
`--json`，另加两个 playwright 路径给不出的东西：

```bat
python scripts\cdp_shot.py --url http://127.0.0.1:3200/<页面> --check ^
    --ignore "#grid" --out "%LOCALAPPDATA%\libtvs-shots\<任务>.png"
python scripts\cdp_shot.py --url http://127.0.0.1:3200/<页面> --flow flow.js
```

- `--flow`：一段 async JS，内部可 `await` 轮询，返回对象原样打进 JSON——
  「点开表单 → 填 → 提交 → 等列表刷新 → 断言计数变化」这种多步流程可以当断言跑，不用靠看图。
- `--ignore`：放过本来就超出视口的容器（画布平移面 `#grid`、宽表容器），否则每次跑都红一片，
  检查会被无视。`ui_shot.py` 也支持同名参数。
- 已知差异：无 `--idle`（只能 `--wait`/`--wait-fn`+`--sleep`）、点击走 DOM 无真鼠标序列、
  DPR 由 `Emulation.setDeviceMetricsOverride` 设。

修完 UI bug 要补一条 e2e 静态断言锁住它（先例：c67 锁 `#ppWires` 必须显式宽高）。

### 7.5 画布手势：收尾不许只认 window 的 mouseup

2026-11-29 用户报「画布经常卡死」。真因不是画布重（实测这张 34 节点 / 26MB 图的画布
空闲 60fps、CPU 0.7%、缩放拖动 p95 16.7ms、服务端 55ms/张），而是**手势状态没人收尾**：

- `bindBoard()` 里 `drag` / `dragWire` / `cardResize` 只在 `window` 的 `mouseup` 里清。
- mouseup 会丢：Alt+Tab、点开别的窗口、系统弹窗（选文件 / 确认框）、拖到窗口外松手。
- 丢一次之后 `drag` 永远非空 —— 鼠标**不按键**也照样平移画布、拖节点，`#board` 的
  `.panning` 也一直挂着。用户看到的就是「卡死、自己乱飘、怎么点都不对」，只有刷新才恢复。
  实测复现：`blur` 之后无键 `mousemove` 把 view 从 605 一路拖到 865。

规矩：**收尾只有一个入口**（`releaseGestures()`），三个来源都要接：
① `window` 的 `blur`；② `visibilitychange` → hidden；③ `mousemove` 里 `e.buttons === 0`
却还挂着拖拽（真拖拽 buttons 必非 0，所以不会误伤）。收尾时若 `drag.moved` 为真还要
`scheduleSave()`，否则「拖完就切窗口」等于白拖。`GestureReleaseTests` 锁这三条。
新增任何「按下—移动—松开」的交互，照这个收尾，别再加一个只听 mouseup 的。

## 8. 静态资源与主题

### 8.1 版本戳只有一处：源码不写版本，出口统一注入

`/static/*.js|css` 的 `?v=` 是**一年 `immutable` 缓存**，写错一个数字 = 那台机器永远拿旧文件。
2026-11-15 之前十几个页面各写各的（`?v=19`、`?v=2026.11.15.6`、`?v=' + VERSION` 三种写法混用），
现在机制只剩一条：

| 层 | 规则 |
|---|---|
| 唯一来源 | `app/asset_version.py::stamp()` = `static/` 树里最新 mtime，格式 `YYYY.MM.DD.HHMM`；`SIMPLE_ASSET_VERSION` 可覆盖（离线打包固定戳） |
| HTML | 源码里 `/static/...` **一律不带 `?v=`**；出口 `_html()` 走 `asset_version.render()` 给每个引用补同一个戳，并在 `<head>` 注入 `window.__ASSET_V__` |
| JS | 运行时插入的样式读 `window.__ASSET_V__`，不许写死数字 |
| 接口 | `/api/edition`、`/api/status` 带 `asset_version`，排错先对这里 |
| 门禁 | `scripts/cache_bust_check.py`：HTML/JS 里出现写死的 `?v=` 就报错（`--fix` 只抹 HTML 里的） |

- 走 StaticFiles 的 `/static/*.html` **不经过出口注入**，里面的 js/css 引用会是裸的 ——
  页面入口只留正式路由（`/canvases?kind=h3`、`/assets-library`），不要再链 `/static/*.html`。
- 改完静态文件必须原地重启（`run.py --kill --no-browser`）翻戳，否则用户普通刷新拿的还是旧 JS。
- 用例：`c07c_asset_version_unified`（五页同戳、等于接口自报、js/css 一个不漏）。

### 8.2 主题色不该写死在页面 CSS：语义色令牌 `--tone-*`


**症状（用户截图，2026-11-14）**：纸白主题下 AI 应用页整页发灰——顶部黑色横幅里的
「一次接入，全画布通用。」与右边四个数字几乎是黑底黑字；列表副标题、模型 ID、计数
（`2.97:1`）、各种「默认 / 内置 / 免费 / 图片应用」小标签（`1.2~1.5:1`）全都读不出来。

两个根因，都不是「颜色不好看」而是**变量用错层级**：

1. `apps.css` 里有一行 `.ap-content { --text3: #8b90a0; }`——把整片内容区的次级色
   钉成深色主题专用的浅灰。纸白主题换不掉它，于是整页次级文字停在 2.97:1。
   **页面 CSS 不许局部重定义 `--text* / --line*` 这类主题变量**（要提亮就在主题层改基值）。
2. 「淡色底 + 彩色字」的标签把颜色写成字面量：`#cfe0ff`（蓝）`#a7f0d2`（绿）
   `#f5c97b`（琥珀）`#ffb3b3`（红）`#dcc9ff`（紫）`#8fb6ff / #9fc0ff`（强调蓝）。
   这些是**深色主题的亮色调**，压到白卡片上必然失真。

落地方式（`static/css/shell.css` + `static/css/canvas-themes.css`）：

- 新增语义令牌：`--tone-ok / --tone-info / --tone-accent / --tone-warn / --tone-danger /
  --tone-violet`。基值 = 原来的亮色调（深色主题零变化）；纸白段换成同色系深色调
  （实测 `#0d7a52` 5.0:1、`#1f46c0` 6.5:1、`#8a5a06` 4.6:1、`#b02424` 5.8:1、`#5b2ea6` 7.0:1）。
- 画布页不加载 `shell.css`，所以 `canvas-themes.css` 的 `:root` 里也写了同一组基值兜底，
  否则补丁样式里的 `var(--tone-*)` 会失效（颜色退回继承）。
- 页面 CSS 只引用令牌：apps / app-studio / asset-manager / model-app / param-panel /
  plugin-manager / workflow-exchange / canvas-gen-history 共 72 处替换。
- **例外（§8.2 同一口径）**：压在图片上的角标（`.ap-badge*`、`.badge / .asset-cat`）
  保持固定亮色 + 深色遮罩，因为底色不随主题变；这一类反过来不能引用令牌。
- 同时修掉：`.ap-hero` 写死 `#16181f` 深色底（改卡片变量 + 文字/强调渐变）、
  apps 的 `.ap-badge` 用 `--text2` 当文字色（纸白下深字压深遮罩）。

验收手段（可复用）：临时注入一段脚本遍历文本节点，按「有效背景色 + WCAG 相对亮度」
算对比度，低于 3:1 的列出来。修前 apps 页 34 处、plugins/param-panel/exchange 各若干，
修后五个页面均为 0（asset-manager 剩 2 处是审计脚本把「半透明/渐变底」误判成页面底色）。

用例：`c123_paper_theme_sidebar_readable`（令牌齐备 + 纸白深色版 + 画布兜底 + 关键类名走令牌）。

### 8.3 六套主题的对比度基线（含脚本量法）


§8.2 把纸白修完之后，把**全部主题**都量了一遍：脚本遍历文本节点，取「有效背景色 +
WCAG 相对亮度」算比值，<3:1 的列出来。覆盖 6 套主题 × 7 个页面
（apps / plugins / param-panel / asset-manager / workflow-exchange / canvas-list / model-app）
外加画布页：

| 主题 | 修完后的结果 |
| --- | --- |
| 原味 default | 全部 0 |
| 简约 paper | apps/plugins/param-panel/exchange/canvas-list/model-app 均 0；asset-manager 剩 2 处是脚本把「半透明渐变底」误判成页面底色 |
| 星图 / 霓虹 / 蓝图 / 暖金 | 全部 0 |

本轮补修的（都是「JS 里写死颜色」或「CSS 里遗漏的浅色」）：

- `model-app.js` 计费标签原来是**内联样式** `style="color:#f5c97b"`——内联优先级最高，
  CSS 令牌根本盖不住。改成类名 `.tag.tag-bill`，颜色交给 `--tone-warn`。
- `asset-manager.js` 的「文件缺失」同样是内联红，改 `.src.src-missing`；
  这类压在缩略图深色渐变上的标记继续用固定亮色（渐变不随主题变）。
- `canvas-model-menu.js` 的 `pill.style.color = '#cbdaff'` 改 `'var(--st-on-accent)'`
  （内联样式可以引用 CSS 变量）。
- `canvas-video-models.js` / `h3-anchor-source.js` 注入的样式表里 5 处深底亮色 → `--tone-*`。
- `model-app.css` 的 `.tag-cat / .kind-badge.video|image|audio` 4 个色 → 令牌。

版本（R16）：`model-app.js 20→21`、`asset-manager.js 4→5`、`canvas-model-menu.js
2026.11.12.3→2026.11.14.1`、`canvas-video-models.js 1→2`、`h3-anchor-source.js
2026.11.01.2→.3`、`canvas-theme.js 2026.11.13.2→2026.11.14.1`（它的 CSS_HREF 也要跟着升，
否则 c132 会报「两个脚本注入的皮肤表版本不一致」）。

已知不修的：画布节点上的 `.h3-playbar`（白字直接压在缩略图上）属基线 `h3-canvas.css`（R3），
只在悬停/选中时出现，且不随主题变化，本轮不动；要改得两个仓库同步。

### 8.4 主题清单只有一份 + 极光主题与自定义背景（2026-11-30）

**症状**：用户拿着别人用同款画布做的效果来要「炫酷主题」，而主题表当时在
`site-theme.js`（自建页）与 `canvas-theme.js`（画布页）里**各抄了一份**——加一套皮肤要改两处，
漏一处就是「画布能选、主页看不见」，且两边的 key/label 会慢慢漂。

落地规则：

| 层 | 规则 |
|---|---|
| 唯一来源 | `static/js/theme-registry.js` 的 `THEMES`：`key / label / hint / bg / accent` 五项人人要，`soft / wire / preset`（连线基调）只有画布用 |
| 加载顺序 | 17 个页面都在各自主题脚本**之前**同步引入它（`<script>` 无 defer）。顺序反了不报错，只会安静退化成「只有原味」——`c132` 同时在源码里锁住先后 |
| 降级 | 两个脚本各留一条 `key:'default'` 兜底：注册表没加载时页面仍可用，不会白屏。这**不是第二份清单**，不随主题增长 |
| 新增一套主题 | ① 注册表加一条；② `canvas-themes.css` 加 `html[data-h3-theme="<key>"]` 一段，并把它加进「站点外壳变量映射」与「首页跟随主题」两个选择器列表（漏加 → 画布好看、别的页面还是旧配色） |
| 禁用 | 代码里不许 `if (theme === 'xxx')` 分支。主题差异全部写在 CSS 选择器与注册表字段里 |

**极光（`aurora`）**：这套主题的差别不在配色而在「层」，三条缺一条就退化成「又一个深蓝主题」：

1. **天幕**：多层渐变（夜空压暗 → 极光帘幕条纹 → 两道主色带 → 天顶光 → 星云 → 地平线与水面）
   存在 `--ct-sky` 里，画布页挂在 `.h3-board::before`，自建页挂在 `body`。**两侧吃同一份变量**，
   改天幕只改那一处。视口级、不随 world 缩放，只跑一个 28s 的 `transform` 漂移动画。
2. **玻璃**：`backdrop-filter` 只给「面积大、数量少」的元素（顶栏 / 侧栏 / 面板 / 右键菜单，20px）。
   节点卡片是几十张同时在场，只给 8px，且 `#board.h3-far`（全景视图）里直接关掉——
   几十张卡同时开 backdrop 会让 GPU 先画黑块再补内容。
3. **半透明色板**：`--h3-card` / `--h3-bg-2` 必须是 rgba。底色不透明，玻璃等于没写。
   侧栏的吸顶分组头（`.h3-clip-group`）基线是实底 `--h3-bg-2`，要单独换成「更透的深色 + 微模糊」，
   否则它是玻璃侧栏里的一块黑板。

**自定义背景（任何主题都能挂）**：`--ct-wall`（`url("...")`）+ `html[data-ct-wall="1"]`，
写入由 `theme-registry.js::applyWall()` 独家负责（只接受 `/`、`http(s)://`，挡 `javascript:`）。
壁纸盖掉天幕，但上面压一层罩子保证可读，罩子**随主题深浅换**（深色压黑、纸白压白）——
只压黑的话，纸白主题挂白底图正文立刻看不见。画布页要同时喂 `#h3app` 与 `.h3-board::before`
两个层，否则侧栏与画布之间会有接缝。

- 上传入口只有设置 → 外观（R20），走既有 `/api/upload` 落 `assets/input`，地址存主题偏好的
  同一个 key 的 `wall` 字段；画布左侧的主题面板只切主题，不做第二套上传。
- 壁纸不进 `S`（画布存档结构）：`normalize()` 只管主题与连线，混进去会把存档带脏。
- 用例：`c133_aurora_theme_and_wallpaper`（注册表唯一来源、极光 CSS 段落与两处映射登记、
  `applyWall` 真跑一遍含非法协议、两脚本开页与跨页同步、设置里走既有上传接口）。

## 9. 页面与设置

### 9.1 侧栏信息架构：项目在前，配置在后


**症状（用户截图，2026-11-14）**：画布管理页左栏从上到下是「工作台 / 创作 / 资产 / 配置 /
插件界面」，而**当前页真正在管理的东西**——项目树（全部画布 + 8 个画布）——被排到最底部，
还夹着一个和「全部画布」指同一页的「画布管理」入口。

规则（`static/js/app-nav.js` + 各页）：

- **对象树置顶**：页面自己的对象树（画布页的项目组、资产页的分类树）排在 `.side-scroll`
  最上面，紧跟品牌，全局导航在它下面。主对象不该埋在配置项后面。
- **同一页入口不重复**：页面已有同一入口时（画布页的「全部画布」），宿主容器写
  `data-hide-current="1"`，组件渲染时跳过 `id === currentId()` 的导航项；组内被清空就
  整组不渲染，不留孤立分组标题。
- 导航项文案与对象树第一项对齐：`画布管理` → `全部画布`（同一个页面，一个名字）。
- 版本（R16）：`app-nav.js?v=5→6`，8 个外壳页批量递增；e2e 的四条 `?v=` 断言同步。

用例：`tests/test_e2e.py::c94_unified_sidebar_nav`（新增：项目组必须排在 `#appNav` 之前、
`data-hide-current` 接线、组件里的去重逻辑与 `label: '全部画布'`）。

### 9.2 菜单与显示只留一个入口（去重 + 扁平化）


**症状（用户截图，2026-11-14）**：「这些有重复就不要显示了」，两条截图分别是画布页侧栏的
「画布内新建（图片 / 音频 / 视频片段 / 提示词）」与「图片生成 / 图片编辑 / 音频生成」。

根因是**同一件事被放进了两个地方**，而且重复项把侧栏撑到必须滚动——`#side .h3-side-scroll`
可视高度 349px，11 条菜单 + 4 个分组标题正好 349px 之后开始溢出，「画布内新建」整组被挤到
可视区外（用户看到的第一张截图其实就是溢出后滚出来的部分）。

规则：

- **画布页侧栏只回答「去哪里」**：`canvas-app-nav.js` 只保留「工作台（分镜台 / 画布管理 /
  AI 应用）」与「资产（资产管理 / 提示词库）」两组。生成类三项等于「AI 应用」按产物筛过的
  同一批模型；新建类四项与右下「+」菜单一字不差 → 一律从侧栏摘掉。
- **「+」是画布内唯一的新建入口**：`groupFab()` 把 7 项按「素材 / 画布 / 生成」分三段标注
  （只插只读标题行，按钮与 `data-act` 不动，事件委托照旧）。
- **全局侧栏扁平化**：`app-nav.js` 的 `FULL / LITE` 改成单个 `group: ''` 段，渲染时
  `if (section.group)` 才画标题。五个链接配四个标题等于白占四行；「插件界面」仍按能力位
  动态发现、单独成组。
- **画布卡片一个导出入口**：封面常驻「画布 + 资源」已是 `.zip`（`canvas_ids`），卡片按钮里
  的「导出包」删掉，卡片动作回到 打开 / 置顶 / 复制 / 删除。
- **应用详情不重复**：信息表格只留 产物 / 能力槽位 / 执行端（+ 外部接口）；分类、来源、
  参数数量、计费在徽标行已出现一次。「当前默认」有徽标就不再给一颗按不动的「已默认」按钮；
  能力槽位格子也不再追加「· 当前默认」。列表行副标题不重复分组标题上的分类名；
  空分类 chip 不占位（当前选中的那个留着，否则取消不掉）。

版本（R16）：`app-nav.js 6→7`（8 页）、`canvas-app-nav.js 3→4`、`canvas-list.js 7→8`、
`apps.js 14→15`。

用例：`tests/test_e2e.py::c142_menu_and_display_dedup`（侧栏只剩两组、重复项被显式移除、
「+」菜单分段、卡片只有一个导出入口、应用详情三处去重），`c94` 的分组断言同步改成扁平口径。

### 9.3 设置只有一层：全局弹窗 + 左右两栏

- 设置是**全局弹窗**（`static/js/settings-modal.js`），不是页面。`static/settings.html` 只是落地壳
  （书签 / 深链 / 刷新不 404），**不许复活成第二套界面**（R20）。
- 顶部 52px 标题栏（左「设置」右 ×），左栏分类、右栏内容，底部一行版本 + 状态点。
- 接入类分类（模型接入 / ComfyUI / 工作流互通）用 `iframe src="...?embed=1"` 载原页面，
  **不许在弹窗里重写表单**：`app-nav.js::applyEmbed()` 摘掉 `.side`，`shell.css` 藏顶栏
  `h1` / `.count`（按钮一个不删）。代价是多一层文档边界，拿不到 iframe 里的全局变量 ——
  设置这边本来也不需要。
- 三个入口都开同一个弹窗：非画布页顶栏 `#smBtn`、侧栏「设置」项、`Ctrl+,`；画布页特例见 9.6。
- 深链 `?tab=` 与 `data-settings-tab` 认分类 id，拼错退回默认栏。

### 9.4 分类表与顺序；ComfyUI 是「简洁模式」

- 当前**七类，顺序锁死**：`appearance / general / comfy / models / pipelines / interop / about`
  （外观 / 常规 / ComfyUI / 模型接入 / AI 助手 / 工作流互通 / 关于）。`TABS` 只有一处
  （`settings-modal.js`），`GROUPS` 只做左栏分段小标题，不改顺序与 `data-sm-tab` 值。
- **AI 助手栏是弹窗内渲染，不再 iframe 载 `/pipelines`**（2026-11-28 用户口径
  「助手配置放到配置 UI 里」）。它直接管 `data/agents.json`：列表 + 新建 / 编辑 /
  删除 / 测连接，走 `/api/agents` 那套 REST；Key 留空不改，关联「模型接入」的
  `provider_ref / model_ref` 原样带回（改名字不能把关联清掉）。`/pipelines` 那页
  （步骤、技能、厂商）仍在，入口是本栏底部一个链接 —— 两件事不混。`TABS` 里这条
  不带 `page`，`c163` 的七栏顺序与 `c254` 的静态/行为断言一起锁。
- **「拉取模型」复用模型接入向导那条只读端口**（2026-11-28 用户口径「之前的拉模型
  也需要」）：助手表单的「模型」一行右侧一颗按钮，打
  `POST /api/provider-wizard/catalog`（`{base, key|agent_id, policy_id:'openai-compatible'}`），
  **不新增后端路由、不落盘、只 GET /models**。编辑一条已存 Key 的助手时前端拿不到
  明文，只传 `agent_id`，由 `routes_provider_wizard._with_saved_agent` 服务端补
  （同样只在这一次请求里用，不回传、不写 `agents.json`）。清单默认只列 `uses`
  含 `chat` 的型号，留「看全部」兜底；勾选结果直接写回输入框，不另存一份清单。
  关联「模型接入」的助手（`provider_ref / model_ref`）不显示这颗按钮、输入框只读。
  用例：`c254_agent_config_lives_in_settings_modal`、
  `VendorWizardTests.test_catalog_reuses_saved_agent_key`。
- **插件不占一栏**：插件是能力注册表，不是配置项 —— 页面 `/plugins` 保留（ZIP 导入、启停、
  检查连接、卸载都在那里），入口收进 `comfy-simple.html` 的「高级」抽屉。
  `comfy-simple.html` 里必须有 `href="/plugins"`，否则插件页成孤儿（`c163` 有反向断言）。
- **ComfyUI 这一栏是「简洁模式」**（`/comfy-simple`）：一页四段（服务地址 / 工作流 /
  显存与缓存 / 高级折叠），**只汇总、不落盘**。
  - 只调 5 个既有接口：`GET /api/exec-channels`、`POST /api/exec-channels/test`、
    `GET /api/gen/workflows/imported`、`GET /api/comfy/memory`、`POST /api/comfy/free`。
  - 页面里不许出现 `<input>` / `<form>` / `localStorage.setItem`；地址不许写死（由接口下发）；
    不许改 `channels.json` 结构、不许新增后端业务路由。
  - **唯一例外（2026-11-28 用户拍板）**：「新节点默认渠道」策略卡**嵌在「执行端」段内**，
    紧挨「默认 / 地址」两行、在执行端列表上方（用户口径「默认渠道要放在执行端这里」，
    不单独占一段）。这一块可用 radio + select + `localStorage.setItem`（只写
    `libtvs.canvasNewNodeChannel.v1`），渠道清单复用执行端组件的 `onData` 回调，
    不新增接口、不碰 `channels.json`。除此之外整页仍不许表单与落盘，c164 按这段白名单校验。
  - 释放显存只发 `mode:'unload'` 且必须先 `confirm`；`free`（连缓存一起清）不可逆，不进这页。
  - 用例：`c164_comfy_simple_is_a_summary_not_a_form`（接口集合**恰好五个**）。
- **常规栏 = 服务监听 + MCP 服务 + 访问鉴权**（2026-11-28 用户口径「平台配置里面增加一个
  鉴权开关，默认关闭，如需开启可以自定义」；同日追加「启动的监听和端口都可以在设置里面更改，
  更改完重启生效」）。鉴权走 **HTTP Basic**（`app/auth_guard.py` +
  `app/routes_auth.py` + `main.py` 中间件），不用自定义 token：只有浏览器凭据缓存能同时
  覆盖页面 / 图片 / iframe 嵌入页 / 下载。四条约死：
  ① **默认必须关闭**（没有 `auth.json` 就一律放行，零配置能进来；R6）；
  ② 打开后除 `/api/mcp`（自带 Bearer 令牌，外部客户端弹不出 Basic 框）外全站 401 +
     `WWW-Authenticate`（不带这个头浏览器不弹框，用户只看到一串 JSON）；
  ③ 密码只存 PBKDF2-HMAC-SHA256 派生值（20 万轮 + 随机 salt），接口不回传；
  ④ 开关 / 用户名 / 密码是同一张表单，点「保存」才落盘 —— 开启要求先有密码，
     即时生效会留下「已打开但没密码」的中间态。自救：`SIMPLE_AUTH_DISABLED=1` 或删
     `<数据目录>/auth.json`，两条都写在面板提示里。
  用例：`c261_platform_auth_switch_defaults_off`、`AuthGuardTests`。
- **服务监听**（`app/net_config.py` + `routes_net.py` + 前端 `#netPanel`）改 host/port，
  存 `<数据目录>/network.json`，**重启才生效**（socket 在启动时绑定，运行期换不掉；
  界面用 `pending` 说「待重启」，桌面版给「立即重启」按钮 = `bridge.restart()`）。三条约死：
  ① 优先级 **`--port` > network.json > 环境变量/.env > 默认**。文件必须赢环境变量，
     否则桌面壳每次注入的 `SIMPLE_PORT` 会把用户的选择永久盖掉（`backend.rs::user_port`
     读同一个文件当 `pick_port` 的窗口起点）；`--port` 走进程内覆盖、不落盘；
  ② 地址只收 IP（`ipaddress` 校验），不收域名——域名要靠 DNS，解析失败服务起不来；
  ③ **host 非回环时保存前必须已开鉴权**（否则 400）。保存成功后 `main.py` 的 Host 闸
     随之放行（`net_config.external_listen()`），不必再设 `SIMPLE_ALLOW_REMOTE`——
     但只认**文件**里的 host，`SIMPLE_HOST=0.0.0.0` 仍要显式 `SIMPLE_ALLOW_REMOTE=1`，
     保持既有语义。端口被占时先查后存（`_port_busy` 真 bind，不用 connect）。
  用例：`c263_listen_host_and_port_live_in_settings`、`NetConfigTests`。

### 9.5 执行端：一份组件，两处挂载

- 执行端的增删改**就地长在 ComfyUI 页里**，不是再嵌一层页面（iframe 叠 iframe = 两层滚动条，
 §9.4 已否掉），也不许在 `comfy-simple.js` 里再写一份列表 / 表单（`c164` 的接口白名单会拦）。
- 唯一实现 `static/js/exec-pool.js`：`mount(host, {intro, foot, toast, onData})` 返回
  `{refresh}`；document 级事件挂 host、ID 查询收进容器 —— 同一页挂两个也不串。
- 两处挂载：`/channels` 整页（`#chMount`，`channels.js` 只剩页面壳）与
  `/comfy-simple` 的「执行端」段（`#csPool`，只读 `onData` 重画摘要，自己不发写请求）。
- 数据仍走 `/api/exec-channels` 那六条路由，**没有新增后端**；「默认执行端」全局一个，
  两处读写同一字段。
- 用例：`c164`、`c169_exec_pool_lives_inside_comfyui_settings`（分类表无 exec、计数挂 ComfyUI、
  两页都只挂组件、路由未变）。

### 9.6 画布设置入口：顶栏齿轮，侧栏撤项

- 画布页顶栏右列是**齿轮 + 「设置」chip**（`#topToolsBtn` → `__settingsModal.open()`），
  侧栏**不再有**「设置」项 —— 画布里不许有第二个设置入口。组件没起来时退回 `/settings` 落地页。
- 原「⋯ 更多工具」四项（操作日志 / 主题 / 说明 / 版本徽标）**不删 DOM**：`remove()` 之后
  别的补丁会把它们重建、又冒回顶栏。移进 `#topToolsSink`（`display:none`）+
  `MutationObserver` 盯 `.h3-top-right`，原按钮的事件绑定完整保留。sink 挂 `.h3-top`
  而不是右列，避免 observer 自激。
- 顶栏**中间**的「排版模板 / 适配视图 / 更多」是 `h3.html` 的另一套菜单，别误删。
- 用例：`c94`（侧栏无设置项、顶栏有齿轮）、`c125`（浮层退役契约）、`c163` ⑤。

### 9.7 MCP 是本项目对外暴露的开关

方向别搞反：MCP 是**本项目对外的开关**（打开后外面的 AI 连进来操作画布），**不是**「登记别人的
MCP 服务」。第一版按后者做（`mcp_store.py` + `data/mcp_servers.json` + 11 条单测）已整体删除，
没留半套。

| 层 | 位置 | 职责 |
|---|---|---|
| 开关与 JSON-RPC | `app/mcp_server.py` | `data/mcp_server.json` 的开关 / 令牌 / 只读 / 来源判定；`initialize` / `tools/list` / `tools/call` / `ping` |
| HTTP 门面 | `app/routes_mcp.py` | `POST /api/mcp`（Streamable HTTP，无状态）、`/api/mcp/config`、`/token`、`/rotate`、`/selfcheck` |
| 工具表 | `scripts/listening_bridge.py` | **唯一来源**，stdio 模式也用它，不复制第二份 |
| 界面 | `settings-modal.js` 常规栏 | 一个滑块 + 只读 / 局域网两个勾选 + 地址令牌复制 + 工具清单 + 客户端 JSON |

四条默认值（都可改，改完不用重启）：

1. **开关现读**：关着时 `POST /api/mcp` 回 **404**（规范允许「服务器不存在」），客户端显示
   连不上而不是无限重试。2026-11-26 起默认 `enabled: True` / `read_only: False`（用户口径
   「mcp 默认打开」）—— 安全面没放松，靠下面三条兜。
2. **只读时摘工具**：`read_only=true` 时六个写工具（`canvas_create` / `node_add` /
   `node_patch` / `node_connect` / `generation_submit` / `task_cancel`）**从 `tools/list` 里摘掉**，
   不是列出来再拒 —— 否则模型会一直去试一个注定失败的调用。
3. **令牌必填**：`mcp-` + 32 位十六进制，`hmac.compare_digest` 比较；三种携带方式都收
   （`Authorization: Bearer` / `X-MCP-Token` / `?token=`）。「换一个」立刻失效旧令牌，
   不留宽限期；视图里一律遮蔽，只有回环请求能取明文。
4. **只听本机**：非回环来源在 `allow_lan=false` 时 403；打开也只是放行来源，令牌照样要。

- **`POST /api/mcp` 是 async，而桥的工具实现是阻塞 urllib 且要打回本机 REST** ——
  整批 JSON-RPC 必须丢进 `run_in_threadpool`，否则就是自己等自己，客户端只看到超时。
  这条别再改回同步循环。
- 破坏性操作走 `agent_approval`；用例 `c162_mcp_switch_exposes_canvas`、`McpServerTests` 11 条。

### 9.8 弹窗只有一套：连输入框也不许用原生 prompt


**症状（用户截图，2026-11-14）**：画布管理页点「新建项目」，弹出的是浏览器自带的
`window.prompt`——淡蓝顶栏、一行「127.0.0.1:3200 显示 / 新项目名称」、两颗灰按钮，
和深色站内界面完全两个世界。上一轮只把 `confirm` 统一了，输入框漏在外面。

规则（`static/js/canvas-dialog.js`）：

- 三种模式一套皮：`siteConfirm(opts)→bool`、`siteChoose(opts)→index|null`、
  `sitePrompt(opts)→string|null`（v4 新增）。prompt 模式渲染标题 + 可选标签 + 单行输入
  + 可选说明，回车提交、Esc 取消，取消返回 `null`（与原生 prompt 语义一致），
  确定返回**原始字符串**（trim 与「空白视为未填」的判断留在业务侧）。
- 编号 `cdlgInput` + `aria-modal` + 首个焦点落在输入框并全选，键盘流与确认框一致。
- 调用方一律 `window.sitePrompt ? await window.sitePrompt({...}) : prompt(...)`：
  脚本没加载时回退原生，不许「点了没反应」。
- 版本（R16）：`canvas-dialog.js?v=2026.11.13.1 → 2026.11.14.1`（6 个页面）、
  `canvas-dialog.css?v=3 → 4`（内联在 JS 的 `CSS_HREF` 里）、`canvas-list.js?v=5 → 6`。
- 仍用原生弹窗的只剩画布基线 `h3-canvas.js`（版本命名 / 插入六段式骨架 / 导入确认），
  属 **R3 基线**：改它要两个仓库同步提交并在 §26 的日志里登记，本轮未动。

用例：`tests/test_e2e.py::c111_site_dialog_replaces_native_confirm`（新增 prompt 模式、
`.cdlg-input` 样式、画布列表两处调用与回退分支计数）。

### 9.9 弹窗按窗口自适应；滚动要看得见

用户报「框太小、拖不动、底下编辑不了」时，真因往往不是框，而是**框里那页从来没滚过**。

- 尺寸用 CSS 表达，不用 JS 量：`min(1200px, 100%) × min(900px, 100%)`（100% 已含外边距），
  `@media (max-width:860px), (max-height:620px)` 整层铺满去圆角。**禁止写死高度回潮**。
- 右栏 `overflow:auto` + `overscroll-behavior:contain` + 10px 常显滚动条；`.smodal-fade`
  底部渐隐只在还能往下滚时亮（`scrollHeight - scrollTop - clientHeight`），滚到底自动收。
- **嵌入模式必须把滚动条交回 iframe 自己**：`shell.css` 里
  `html[data-embed="1"] .shell{height:auto;overflow:visible}`，各接入页顶栏以下那块补
  `flex:1;min-height:0;overflow-y:auto`。否则外层 `height:100vh;overflow:hidden` 直接把下半截裁掉
  —— 表现就是「没有滚动条，也拖不动」。
- 固定视口的设计器（如参数面板）**不要改整页滚动**：左图和右栏必须同时可见才能做字段联动，
  一滚对照关系就散了；只把「能滚」做可见（10px 滚动条 + 渐隐）。
- 用例：`c170_settings_shell_adapts_to_viewport`、`c172_param_panel_scroll_is_visible`。

## 10. 导入导出

### 10.1 导入只有一条落盘链，两个视图

- **六个 HTTP 门面共用一个函数**：`/api/workflow-exchange/import`、`/api/gen/workflows/import`、
  `/api/gen/workflows/import-file`、`/api/apps/studio/publish`、插件 `apps.import`、
  `/api/plugin-roots/{pid}/apps` —— 全部调 `app/workflow_import.py::import_workflow`，
  落盘恒为 `workflows/imported/<slug>.json` + `<slug>.config.json` +
  `data/gen_catalog.json` 里的一条 `custom/*`。
- 「AI 应用」只是这条记录的**另一个视图**（外加 `app` / `purpose` / `owner_appid` 字段），
  **不是第二份数据**。`/api/apps`、`/api/gen/workflows/imported`、画布模型下拉三者同源
  `gen_catalog.models()`。
- 分工锁死：

  | 位置 | 职责 |
  | --- | --- |
  | `/workflow-exchange?direction=import&from=apps` | **唯一导入落点**：拖/贴 json、UI↔API、节点图、契约映射、绑定画布；导完即成应用 |
  | `/apps` | **看与治理**：封面 / 说明 / 分类、设默认、转内置、隐藏、删除；两颗「导入」只送人去落点 |
  | `app-studio.js` 的 comfy 分支 | **进阶封装**：补 `app` 契约 / 归属 / 用途与执行根 |
  | `/comfy-simple` | 工作流段的「导入工作流」指向同一深链 |

- 边界：不改 `import_workflow` / 落盘路径 / `custom/*` id 规则（会毁掉老画布绑定与用户资产）；
  不删向导 comfy 分支（external 分支是「外接 API 封装成应用」的唯一写入口）；不写第二套导入
  表单（R20）。
- 用例：`c165_import_has_one_entry`。

### 10.2 极简导入：用户选的类型决定开放面

端点 `POST /api/workflow-exchange/import-simple`（`app/routes_import_simple.py`）：
`kind ∈ image/video/audio`，video 必须带 `subtype ∈ text/reference`。

- 链路：`parse_document → build_contract`（基线，不写盘）→ `standard_panel`（标准面）→
  `_narrow`（按类型只留关键参数）→ `save(dry_run=True)` 编译 →
  `import_workflow(contract=cfg)` **一次落盘**。收窄后若没有可调参数，退回标准面并给 note ——
  **绝不因此导入失败**。
- 开放面（变量名沿用 `standard_vars.json`）：
  - image = `prompt` + `resolution / width / height / aspect_ratio / megapixels`
  - video = 上述 + `duration_seconds / total_frames / fps`；`reference` 再开参考图/视频/音频槽，
    `text` **一个素材槽都不开**
  - audio = `prompt` + 时长 + `source_audio / drive_audio / ref_audio_*`
- **类型决定开放面，不覆盖产物类型** —— 后者是工作流里输出节点的物理事实。类型与子类型同时
  写进 `description`（`极简导入 · 生成视频 · 参考生成`），应用卡片上看得见。
- 边界：不改 `workflow_probe.classify()` / `workflow_import.build_contract()` /
  `workflow_build.build_config()` 这套共享内核；收窄只作用于本端点新生成的契约 ——
  专家模式 `contract`、老接口、H3 的 `libtv` 开放面、已有 `*.config.json` 与目录条目一律不动。
  定制参数去 `/param-panel?source=model|<id>`，写回同一份 `.config.json`。
- 用例：`SimpleImportFaces` 4 例（不落盘）、`c166_simple_import_is_typed_and_narrow`
  （并回归老 `/import` 仍保留 seed，证明专家模式没被误收窄）。

### 10.3 导入是一个全局弹窗，任何页面就地弹

- 唯一入口 `window.__importOpen()`：`static/js/import-simple.js` 是全局弹窗组件
  （`static/css/import-modal.css`），幂等一份实例。老深链
  `/workflow-exchange?direction=import&from=apps` 继续认，进页面自动弹。
- **必须挂 `window.top.document`**：设置第八类 ComfyUI 是 `iframe ?embed=1`，弹窗挂 iframe 里
  会被父窗口裁掉。同源下跨 document 的元素 / 事件 / `FileReader` 都可用，跨域失败回落自身；
  顶层若是画布页没有 `--card`，挂 `.im-bare` 用深色兜底（与 `sm-bare` 同一个坑）。
  `z-index:320`，高于设置弹窗 260 与 toast 300。
- **脚本顺序是坑**：组件必须排在 `workflow-exchange.js` 之前（它的 `applyImportDeepLink()`
  同步调 `__importOpen`）；组件末尾再 `autoOpenFromDeepLink()` 兜一次，已打开就不重复 reset。
- 详细导入（分析卡 / 参数映射 / 节点图 / 专家模式 / 完成卡）**不进弹窗**：弹窗底部
  `?direction=import&detail=1&from=modal` 落到互通页，页面在 `detail=1` 时直接展开原分析卡，
  且不因 `from=` 再叠一层浮层。
- 后端零改动：弹窗只调 10.2 的端点；成功后派发 `import:done`（应用库重载）与
  `we:models-changed`（互通页刷新来源），复用页面自己的刷新按钮，不写第二份刷新实现。
- 用例：`c167_import_is_one_global_modal`。

### 10.4 导入导出默认口径 = .zip


**用户口径（2026-11-14）**：「导入导出入口统一规划，默认是导入导出的 zip，而不是 json」。
裸 JSON 不带素材，用户导完发现图全缺；默认必须走「画布 + 引用素材」的包。

- 列表页顶栏拆成「主按钮 + 小箭头」：主按钮直接开 `.zip` 选择器（`#importBtn` →
  `#importZip.click()`），箭头（`#importMoreBtn`）才展菜单；菜单里 **zip 在前并标「推荐」**，
  JSON 降级为「单个画布 JSON / 旧文件 · 不含素材」。
- 卡片 hover 的「导出」不再打 `/api/canvases/{id}/export`（裸 JSON），统一到
  `/api/export/all?kind=h3&canvas_ids=…`，与封面常驻入口同一条链路；文案改「导出包」。
- 画布页（h3）原来「更多」里只有「导出画布 JSON」：新增补丁层
  `static/js/canvas-export-menu.js?v=1`，在 JSON 项之上插「导出画布包 .zip」，
  并把 JSON 项标成「不含素材」。**不改基线** `h3-canvas.js`（R3）。
- 用例：`tests/test_e2e.py::c86_project_transfer_ui_contract`（zip 在 json 前、主按钮直接选 zip、
  卡片导出走 canvas_ids、补丁层接线）与 `c90`（封面按钮配色不引主题变量）。

## 11. 插件 v2（子应用化契约）

### 11.1 插件 v2：子应用化契约

> 状态：P0（导入 / 注册）、P1（沙箱界面 + 桥）、P2（显式引入 + 生成任务代理 + 动态侧栏 +
> 包内配置编辑 + release 档脚本扫描）**全部实装**，插件侧不再有 501。`/api/status.features`
> 带 `plugin-v2`。各阶段的落地清单与门禁数字在本机私有日志 `docs/history/2026-11.md`（原 4.6）。

**定位**：插件 = 自带配置 + 自带前端界面的子应用。执行端地址、连接检查、工作流、参数契约
全由包内配置提供，主程序只做导入、注册、隔离、代理、挂载，**不再内嵌插件配置编辑器**。
包不再是纯数据，但**仍不携带后端可执行代码**。

#### 包结构

```
manifest.json  ui/index.html  ui/app.js  ui/app.css
config/defaults.json  config/workflows/*.json  config/panel/*.config.json  README.md
```

- `format` 仍为 `storyboard-channel-plugin`，`version` 升 2；v1 包继续可读、可并列安装。
- 扩展名白名单在 `.json/.md/.txt/.svg/.png/.css` 上加 `.html`、`.js`；zip 的大小 / 条目数 /
  解压上限 / 防穿越 / 防符号链接 / 防炸弹口径不变。
- manifest 新增 `appid`（全局唯一）、`entry`（`ui/<名字>.html`）、`permissions[]`（白名单八项）、
  `registration`（只许写 `key_env` 名，不许写密钥值）、`paths`（只写 `data` / `config` 两个
  **单层相对目录名**）。
- 一律拒绝 `script` / `python` / `backend` / `entrypoint` 之类后端入口字段；v1 仍拒绝 `ui`，
  v2 允许顶层 `entry` 或 `ui.entry`。校验 Fail-loud 且给中文原因；v2 还要求入口页存在、
  前端文件只能在 `ui/` 下、`config/` 下至少一份默认配置 JSON。
- 包内禁止第三方产品名写进按钮文案或文件头（§2）；模型名只作数据、走占位符（§4.4）。

#### 导入时：路径与身份

1. 预览（`confirm=0`）只校验不落盘；摘要给 `appid` / 入口页 / 权限清单 / 包内配置数 /
   默认路径 / SHA-256 / 安全提示。
2. 确认弹窗让用户填 `data_dir` 与 `config_dir`，默认
   `<SIMPLE_HOME>/data/plugin-data/<appid>/data` 与 `.../user-config`
   —— **运行时数据与包目录分开**，升级时旧包进 `.trash` 不会带走数据。外部路径用
   `sysenv.split_paths()` 解析、`resolve()` 后做越界校验（R13）：不许仓库源码目录、不许仓库根 /
   插件根、不许与别的 `appid` 目录重叠、不许 `..` 越级、不许盘符硬编码；两个目录不能相同，
   越界一律 400 + 中文原因。
3. `appid` 冲突必须 `overwrite=1` 才覆盖；旧包只软删进 `data/plugins/.trash`（R2）。
4. 注册密钥由主程序 `secrets.token_urlsafe(32)` 生成，明文只写
   `data/plugin-data/<appid>/plugin.env`（运行数据、git 忽略）；**明文不回显、不入库**，
   注册表只存 `key_env` 与 `key_hash`（SHA-256），导出配置脱敏（R14）。升级会轮换密钥。
   插件前端不持有长期密钥：宿主页建通道时由服务端签发短期会话凭证（`appid` + 签名）。
5. 注册表写盘 `tmp + os.replace`；安装动作仍是普通 `def`（R7）。

#### 运行期：沙箱与桥

- `/plugin/<appid>/` 返回宿主页，包内入口页放进 `<iframe sandbox="allow-scripts allow-forms">`：
  **不给** `allow-same-origin` / `allow-top-navigation` / `allow-popups`。插件因此是 opaque origin，
  拿不到主站 cookie / localStorage，也无法直接 `fetch` 同源 `/api/*` —— 这是 R18 的关键。
- 包内资源走 `/plugin/<appid>/assets/<rel>`，复用 `transfer._safe_member` 防穿越、流式回传（R8）。
  包内 JS 不许外联 CDN / `eval` / `new Function`，`open_source_check.py` release 档静态扫描。
- 唯一通道是 `postMessage`：宿主页校验 `event.source === iframe.contentWindow`、一次性
  `channel_id` 与消息里的 `appid`，再交给服务端；服务端逐条校验 `appid` + 签名 + `permissions`，
  未声明一律 403，不代理任意 URL（防 SSRF）。
- 数据接口统一 `POST /api/plugin-bridge/<appid>/<method>`（普通 `def`），方法白名单：
  `data.read` / `data.write`（限 `data_dir`）、`config.read` / `config.write`（限 `config_dir`）、
  `gen.models.read`、`gen.tasks.submit`、`gen.tasks.read`、`apps.import`。越界路径一律 400。
- 生成任务由 `app/plugin_tasks.py` 代理：复用主程序执行器，`model_id` 只能是本插件
  `apps.import` 引入的 `custom/plugin-<appid>-<slug>`；只收窄六字段
  （`model_id` / `prompt` / `params` / `vars` / `refs` / `type`），拒内联工作流与外链素材，
  每插件 60 秒 12 次限流；查状态按任务自身 `model_id` 复核归属，只回产物 URL 白名单。

#### 与主项目融合

- 装好带界面的 v2 包后，侧栏按能力位 + 注册表动态出现「插件界面」分组（独立工具页，
  **不要求渠道先启用**）；接口失败退回静态四组，不写死任何 appid。
- 主程序侧配置类入口只有一个「插件管理」：「配置与偏好 / 接入与互通 / 参数面板」由 `/plugins`
  顶部配置台标签承载，子页经 `?embed=1` 复用原页面。侧栏徽标取 `/api/apps` 真值，0 时隐藏。
- 插件把包内工作流 + 出入参契约经 `apps.import` **显式**封装成 `custom/plugin-<appid>-*` 应用
  （`app/app_schema.py` 定义 image / video / audio 标准入参与自带参数）。应用带 `owner_appid`，
  插件停用 / 卸载即下架、启用 / 重装即恢复（`plugin_apps.py` + `gen_catalog.models()` 过滤），
  只改 `enabled` 不删文件。跨 appid 的撤销 / 改写一律拒绝。
- `apps.import` 会把反推的 `param_schema`（含 type/default/min/max）回给界面，界面**必须**渲染成
  可编辑控件并放进 `vars` 提交 —— 只传 `prompt` 会按工作流原始大尺寸跑放大节点
  （真机 211s 仍 running）。引入后的应用可经 `gen.tasks.submit` 提交、`gen.tasks.read` 轮询。
- 内置 H3 模板（`gen_catalog.CATALOG`）是出厂基线，未插件化；删插件只让「这个插件提供的模型」
  消失。自定义参数契约 / 封面 / 标签编辑仍只在主程序导入页，不进沙箱。
- R3 / R4 不变，R5 / R6 / R10 / R11 / R12 / R17 不放宽。

#### 分阶段验收（新增行为必须补对应用例）

| 阶段 | 交付 | 必须新增的用例 |
| --- | --- | --- |
| P0 ✅ | 包规范 v2 + 导入路径选项 + `appid` / 密钥注册表 + 预览弹窗 | v1/v2 包兼容、`appid` 冲突、外部路径越界拒绝、密钥不回显且导出脱敏 |
| P1 ✅ | `sandbox` 宿主页 + `postMessage` 桥 + 权限代理 + 动态资源路由 + 示例包 | iframe sandbox 属性静态锁、握手不带凭证、跨 `appid` 数据隔离、未声明权限 403、路径穿越 400 |
| P2 ✅ | `apps.import`；`gen.tasks.submit` / `read`；动态侧栏；示例包三步闭环；release 档脚本扫描 | 导入侧：403 / 缺 workflow / 非法 slug / 垃圾 JSON / 超 2 MB 400、命名空间锁死、重复导入拒绝；任务侧：跨插件与内置模型 403、内联工作流与外链素材 400、限流 429、结果裁剪与归属复核 |

每阶段结束跑 §6 全部门禁；动了界面再加 §7.4 的真实浏览器 `--check`。

### 11.2 插件与应用分开管理；应用侧选执行端

三处职责互不越界：

1. `/plugins` —— 插件安装 / 启停。
2. `/plugin-roots` —— **只管插件侧执行端**：URL / 并发 / 线程 / 调度 / 四档超时 / 体检 / 负载。
   不列派生应用、不放新建表单、不放迁移按钮、不统计应用数；顶部放「AI 应用 · 勾选执行端」跳转。
3. `/apps` 右栏「执行插件」勾选面板（`static/js/app-exec.js` + `app-exec.css`，挂 `#appExecBox`）：
   本机默认端自动勾上；勾多个端点 = 多机并发；外部 REST API 应用只显示说明不显示勾选。

- 数据契约 `app/app_exec.py`：目录条目 `exec_targets: ["<pid>:<endpoint_id>", ...]`。
  缺失 / 空 / `auto` / 勾的端点全部失效 → 动态回落 `default_key()`（内置插件第一个启用端点），
  **不写死 URL**。`save_targets()` 校验每个 key 在 `options()` 里、最多 16 个，非法 400；
  空数组 = 恢复默认。
- 执行链：`gen_api.submit()` 写 `request["exec_targets"] = app_exec.resolve(model)`；
  `exec_pool.acquire_for()` 按 key 前缀分组到各 pid 的池、挑 `running` 最少的池，再
  `Pool.select(allowed)` / `Pool.acquire(cancel, allowed)` 只在该应用白名单端点里调度。
  没配池回落 `root_plugin` 的池（旧全局闸门）。跨插件只做粗粒度选池，池内仍走
  `least_queue` / `round_robin` / 两层闸门。
- 接口（`app/routes_app_exec.py`）：model_id 含 `custom/` 斜杠，所以走 query / body
  而不是 `{model_id:path}` —— `GET /api/app-exec/options`、`GET /api/app-exec?model_id=`、
  `PUT /api/app-exec`、`POST /api/app-exec/reset`；`/api/status.features` 登记 `app-exec`。
- 用例：`AppExecTests` 5 例、`c150_app_exec_targets_default_and_multi`。

## 12. 生成通道契约


**两种提交格式并存是故意的**，落在同一张任务表、同一个执行器：

| 入口 | 格式 | 谁在用 |
| --- | --- | --- |
| `POST /api/canvas-comfy-tasks` | 旧格式：`{workflow_json, params, type, snapshot}`（画布 inline 拼好） | `h3-canvas.js`（不改前端也能跑） |
| `POST /api/gen/tasks` | 窄接口：`{model_id, prompt, params, refs, snapshot}` | 新代码、外部调用方 |

- **内嵌工作流（节点自带的 `workflowInline`）跟模型走，工作流与入参是两层**（2026-11-28）。
  节点上同一时刻只有「当前模板」的那张图：换模板由 `gg-inline-workflow.js::rebind()` 把旧图
  寄存在 `workflowInlineByWorkflow[旧模板名]` 下，换回同一个模板再取回，**不删**。
  换工作流一个字节都不动素材入参（连线、提示词、种子、比例）—— 这条是用户拍板的口径，
  别再把「图」和「落点」绑死。
  - 目录里**没有**这份模板（导入的复刻画布：图在节点上、`workflows/canvas/` 里没有文件）时，
    `POST /api/canvas/resources/compose` 回落到 `app/inline_compose.py`：按**图自己的连线**
    组装入参 —— 素材填 `LoadImage`/`LoadAudio`/`LoadVideo`（多槽按 `ref_*.N` 槽号排序）、
    提示词填消费者 `prompt` 上游的文本节点、种子填 `RandomNoise.noise_seed` + 字面量 `seed`、
    时长填 `length` 上游那颗浮点旋钮。宽高/清晰度是图里写死的，列进 `baked` 由前端提示，
    不假装应用。只在 `tool_unknown` 时兜底，目录里有的模板照旧走契约。
  - 老数据（没进过菜单、也没有寄存记录的节点）靠提交时那道体检兜底：补丁往图里**已有**的
    节点上写了它不声明的输入就是旧图（实测事故：通用参考换成口型锁源，`136.drive_audio`
    落到 `MiniMaxH3ReferenceToVideo` 上，送到执行端才报 `unexpected keyword argument`，
    连挂三次）。前端 `staleTargets` 判出旧图就不走内嵌、原请求原样放行并提醒一次；后端
    `workflow_slots.unknown_patch_inputs` 按执行端 object_info 复核，对不上直接 400 并说明
    「节点换过模型」，拿不到节点表就不判。autogrow 加槽、整节点定义、值为 null、
    图里没有的节点号都不算。用例 `InlineComposeTests` + `InlinePatchGuardTests` +
    `tests/probe_gg_inline_stale.js`。
- 目录：`GET /api/gen/providers`（provider + 是否已配置，key 只回显「配没配」）、
  `GET /api/gen/models`（模型 + `params` 声明，前端照渲染，加模型只加数据不改代码）。
- provider 三种：`h3`（引擎组装）、`comfy-local`（本地工作流，需节点补丁或 `vars` 标准变量）、
  云端厂商（在「模型接入」登记，执行走协议 v2，能力按领域分类见 §26，原 4.51）。目录可用
  `data/gen_catalog.json` / `data/gen_providers.json` / `data/providers.json` 覆盖（运行数据，不入库）。
- 任务：`data/tasks/<task_id>.json`，重启后能收尾；取消 / 轮询 / 产物落盘到处一致。
- **每次提交都留一条跑片快照**（`data/snapshots/`）：请求全量 + 当次最终 workflow 副本 +
  素材与 workflow 的 sha256 + `Picture 顺序 → 文件名` 映射；`/api/snapshots/{id}/rerun`
  按当时的字节原样重跑（显式锁 seed）。
- 关掉生成：`SIMPLE_GENERATION_ENABLED=0` → 提交直接报「生成通道已关闭」，其余接口不受影响。
- **产物不自动入库**：资产库只认显式保存（`POST /api/hooks/capture`）。
- **本地执行端有并发闸门**（`app/tasks.py` 的 `GATE`）：一次只放 `SIMPLE_COMFY_CONCURRENCY`
  条（默认 **1**）进 ComfyUI，其余在自家队列里等，等的时候不占显存。原因：16G 卡上 H3 基线
  就要 14G，两条同跑必 OOM，而且是「两条一起失败」，比排队慢更难排查。闸门只挡本地 ComfyUI，
  云端 / 外部 API 不受影响。排队状态可在 `GET /api/status` 的 `gen_queue`
  （`limit` / `running` / `waiting` / `retry`）看到；等到 `SIMPLE_COMFY_QUEUE_TIMEOUT`
  （默认 1800s）还没轮到，直接报「排队超时」，不会无限挂着。
- **失败重试只对瞬时错误**（`SIMPLE_COMFY_RETRY`，默认 1 次）：显存不足 / 连接被拒 /
  连接重置这类，重新组图、重新落快照、重新提交（清掉上一个 `prompt_id`，否则查询时
  会接回那条废任务）。渲染超时、参数错、节点报错**不重试**——重跑一小时换同一个错更糟。
  重试次数与原因落在任务的 `retry_count` / `retry_reason` / `attempt` 上，`/api/gen/tasks` 可查。
- **2026-11-13 真机实测（H3 单采 0.4MP / 5s / 864×480，RTX 16G）**：冷启第一条 321.9s
  （含模型首次载入显存），模型驻留后 99~178s；GPU 峰值 15514 / 16303 MB（约 95%）。
  并发两条一起提交 → `/api/status` 的 `gen_queue` 报 `running=1 waiting=1`，两条先后成功、
  无 OOM；被挡住那条的 `queue_s` 如实记 175s。参考图链路（`refs.images` →
  `LoadImage` → `MiniMaxH3ReferenceToVideo.ref_images.ref_image_0`）已由快照工作流逐节点核对，
  成片场景与参考图一致。**并发上限别往上调**：两条同跑就是这个卡的余量极限。

### 12.1 导入 ComfyUI 工作流作为模型


任意 ComfyUI 工作流都能变成目录里的一个模型，之后按 `model_id` 调：

| 接口 | 作用 |
| --- | --- |
| `POST /api/gen/workflows/preview` | 只反推契约、不落盘：会开放哪些参数、锁了什么、输出类型 |
| `POST /api/gen/workflows/import` | 落盘 + 生成 `.config.json` + 登记 `data/gen_catalog.json` |
| `POST /api/gen/workflows/import-file` | 同上，multipart 直接传 ComfyUI 导出的 JSON 文件 |
| `GET /api/gen/workflows/imported` | 已导入的清单 + 指向丢失文件的坏条目 |
| `DELETE /api/gen/models/{id}?purge=` | 撤下：默认只摘登记，`purge=1` 把文件挪进 `imported/.trash`（不真删） |

- **两种格式都收**：API 格式（`Save (API Format)` 导出）原样用；UI 格式（编辑器「保存」）由
  `app/workflow_ui.py` 转成 API——widget 值取 `widgets_values_named`，没有就按
  `object_info.input_order` 对齐，`Reroute` / `SetNode`+`GetNode` / 旁路节点穿透，`PrimitiveNode` 变常量。
- **契约由 `workflow_probe` 反推**，不是手写：素材节点看下游语义（`ref_image_N` / `first_frame` /
  没有更具体语义才兜底成 `input_image`），模型文件名与采样链进 `locked`，其余按开放面收窄。
- 导入的模型调用规则（`app/gen_api.py::_local_request`）：`params` 的键是契约参数名就走 `vars`，
  是节点号/点号就走节点补丁；`prompt` 必须命中契约里的 `prompt` 槽；`refs` 按槽位顺序上传并写入。
  **参数名不在契约里直接 400**，不静默忽略。
- 文件落 `workflows/imported/<slug>.json`（`.gitignore` 内，属用户模板），登记项 `provider=comfy-local`、
  `pinned.source=imported`。别把导入产物搬进随仓库分发的 `workflows/_spec/`。
- 返回里的 `models` 是**能不能跑**的判据（`{unmapped, missing, checked}`）：会把 `locked` 里的
  权重文件名跟 `object_info` 的下拉候选比一遍。导入成功不等于能跑，别把这段当装饰。
- **模型的"门面"可以编辑**（`PATCH /api/gen/models/{id}`，仅限导入的）：名称、说明、分类标记、
  参数默认值覆盖、**启用开关**（`enabled=false` 后 `/api/gen/tasks` 直接拒绝，画布菜单置灰不可选；
  卡片右上角开关一键切换）、**效果示例图**（`cover`，只收 `/assets/` 本站地址；应用页右侧大图，
  运行结果图上点一下即可设为示例）。默认值只有显式覆盖（`default_overridden`）才在调用时注入
  （`gen_api._apply_overrides`），显式传参 > 覆盖值 > 模板原值；反推出来的默认值不动。
  目录筛选：`GET /api/gen/models?kind=video&tag=人像`。
- **模型应用页 `/model-app?id=…`**：RunningHub「应用详情」的本地版——左侧表单完全按目录声明渲染
  （素材槽用 `inputs[bucket].slots` 里的**真实槽名**，猜名字提交必 400），右侧效果示例 +
  「立即运行」→ 轮询 `/api/gen/tasks` → 结果可一键设为效果示例。与画布、外部脚本同一条契约。
- **目录是分类的唯一依据**：`output_kind` 决定表单文案 / 运行按钮 / 结果渲染 / 效果示例，
  `inputs[bucket].slots` 决定素材区。前端不猜槽名：目录没给 slots（h3 / 云端）就提交不带
  `slot` 的 refs，由执行端按契约顺序接入；`slots=[]` 且 `slot_mode=none` 表示模板无契约，
  不渲染上传区（上传了也不会生效）。**产物按 `items[].kind` 优先、目录桶次之、`outputs`
  按扩展名兜底**，图片/视频/音频/文本/文件分别渲染，不许再把 videos+images 拼成一列、
  也不许把非图片 URL 设成 cover。
- **参数下拉 + 统一「分辨率」虚拟参数**（`app/gen_resolutions.py`）：目录把
  `params.*.type=select` 渲染成下拉，`options` 既收 `["2","4"]` 也收
  `{value,label}` 预设（标签含中文/乘号，**不能拿标签当提交值**）；`default=""` +
  `placeholder` 表示「按模板默认」，别给一键运行预选尺寸，否则会悄悄覆盖各模板
  自己的基线清晰度。同一个 `resolution`（`宽x高`）按契约能力在 `gen_api.submit`
  展开成四类真实参数：H3 → `aspect_ratio`+`megapixels`（枚举全文 + 0.7/1.0/1.5 档，
  32 倍数网格，**1920×1080 不在内**：不是 32 倍数且 2.07MP 超引擎上限）；
  高清生图 → `width`+`height`；编辑/放大 → 只有 `megapixels`；无契约老模板 →
  `EmptyLatentImage` 节点补丁（节点号从工作流按 class_type 扫出，不是猜）。
  契约未暴露尺寸变量的模板标 `resolution.mode=fixed`，只提示、不给下拉，
  **绝不绕过契约写节点补丁**；显式传的同名参数优先（`setdefault`）。
  云端模型自带同名 `resolution` 时不走展开，原样透传。
  `H3_MP_TIERS`、视频 9 档与生图 13 档预设都在该模块里，改档位只改这一处
  （`576x1024` / `1024x576` 是画布实际跑过的试错档，别删）。
- **主提示词只有一条通道：顶层 `prompt`**（画布补丁、应用页、外部脚本共用）。
  目录 `params.prompt` 只是「这个模型有没有提示词框」的声明，**不是提交值**；
  `gen_api._normalize_prompt()` 兼容早期把提示词塞在 `params.prompt` 的调用方，
  提升到顶层并从 params 移除。H3 引擎只认顶层（缺了就 400），有契约本地模板由
  `_local_request` 写进 `vars.prompt`。**别把 prompt 放回 params**：无契约模板会把它
  当节点补丁名。
- **无契约本地模板的语义参数**（`app/gen_semantic.py`）：`IMG-Krea2-t2i` /
  `IMG-Qwen21-t2i` 这类没有 `.config.json` 的老模板，窄接口传 `seed` / `steps` /
  `negative_prompt` / `cfg` 时，按工作流里 `KSampler` 的 `positive` / `negative`
  连线与 class_type 扫出真实节点号，翻译成节点补丁（如 `1.text` / `4.seed`），
  与画布宽接口提交的 `params{"1":{"text":...},"4":{"seed":...}}` 完全等价。
  扫不到节点就明确报错，**不许静默忽略参数让任务"假成功"**；节点号补丁
  （含 `resolution` 展开出的 `3.width/height`）原样保留、与语义补丁合并。
  补契约后 `_local_request` 自动改走 `vars` 通道，本模块不再介入。
- **画布成型工作流条目已随内置目录退役（2026-11-14）**：`h3/h3-01-tgds` 这类指向
  `workflows/canvas/` 的条目全部删除，目录只保留上传条目；画布在用的成型工作流
  从上传清单里选（应用页/画布模型菜单同一份 `/api/gen/models`）。

### 12.2 画布怎么用接入的模型（canvas-model-menu.js）


`static/js/canvas-model-menu.js` 是画布补丁，**不改 h3-canvas.js 一行**：

  1. 视频镜头节点的面板工具条多一枚「接入模型」胶囊（自带 MutationObserver/定时器常驻，
     面板重绘后自动补回）；菜单列出 `/api/gen/models` 全部模型（按 视频/图片/音频 分组，
     导入的带说明与标记），选中写节点字段 `n.customModel = {id, label}`，随画布正常落盘。
  2. 包一层 `window.fetch`（gg-inline-workflow 同构）：`POST /api/canvas-comfy-tasks` 时若
     snapshot.node_id 的节点有 customModel，把请求改写成 `POST /api/gen/tasks`——
     `129.noise_seed→seed`、`132.value→duration_seconds`、`115→megapixels/aspect_ratio`、
     `136.ref_*→vars.ref_image_N`（画布 0 基 → 契约 1 基，值是上游已上传的 ComfyUI input
     文件名，不重复上传）；契约里没有的参数不传（用模型默认值）。轮询/进度/结果写回/落盘
     全部复用上游——两条契约同一张任务表，旧路径 GET 一样能查窄接口任务。

边界（有意如此，别"修"掉）：

- **产物类型必须匹配节点类型**：上游 `applyVideoResult` 只取 `pickOutputs(result, 'video')`。
  所以菜单里只有 `output_kind=video` 的模型能写 `n.customModel`；图片/音频模型渲染成
  「打开应用页」链接，产物在应用页按类型展示。别为了"都能选"把它们塞回视频节点，
  那会生成成功却报「工作流没有返回视频」，白跑一次。
- **只对视频镜头节点生效**：图片节点（runImage）的请求体里没有 snapshot（拦不到节点号）。
  菜单里注明了这一点；要支持图片节点，先让上游请求带上 snapshot，而不是在补丁里猜。
- 补丁与 `gg-inline-workflow.js` 是链式 fetch 包装，customModel 优先（加载顺序在后）。
  节点带 `workflowInline` 时换模板一律走 `rebind(node, 新模板名)`（菜单 `parkInline`、
  底栏 `ndParkInline`）：旧图寄存、新图取回，**素材入参不动**。别在 pickModel 里删内嵌图
  （换回原模板要用），也别指望"换个模板顺手把素材也重挂一遍"——素材从来是独立的一层。
- 关闭方式：节点上删掉 customModel（菜单里「恢复内置模板」），或 `__canvasModelMenu.off = true`。

### 12.3 锚点接续的提交前补偿（anchor_overlap.py，2026-11-28 补风格锚）

接续模板（`WF-15` / `WF-16`）在契约里用 `anchor_window` 声明自己怎么接，提交前由
`app/anchor_overlap.py::compensate` 就地改请求。三条各管一件事，**别混在一起**：

| 声明 | 做什么 | 不做的后果 |
|---|---|---|
| `frames` / `fps` | 请求时长 += 窗长（22 帧 = 0.9167s），生成完 `920` 裁掉开头同长 | 成片短 0.9167s |
| `overlap_audio` | 源片尾音拼到驱动音前，裁窗后音画同回本段起点 | 口型整体晚 0.9167s |
| `style_anchor` | 本段**一张参考图都没挂**时，抽接续源尾帧补成 `ref_image_0` | 零参考段画风重抽，接完整条变日漫 |

`style_anchor` 的边界（有意如此）：用户挂了图就完全不动（不在他的素材上做加法）；
补的是**尾帧**（接着演的那一画面，带上一段真实影调）；抽帧/上传失败只让
`anchor_window.style_anchor` 为空，**不许阻断出片**；同源片按文件指纹复用，不重复解码。
模板自带锚点链的提交体里 `900` 是完整节点（`inputs.file`），画布补丁写的是扁平
`{file}` —— 读值/写值一律走 `_slot_value` / `_slot_write`，只读顶层会让时长补偿
和风格锚在完整节点形态下**静默失效**。

前端配套（`h3-anchor-source.js`）：候选列表标「链头 / 第 N 段」（`chainInfo` / `chainTag`），
选到链上非链头时段只劝一次「改接链头」——逐段相接会把画风漂移一段段累加。
用例 `AnchorStyleAnchorTests` + `tests/probe_anchor_source.js`（链深/防环/素材不标注）。

### 12.4 工作流可用性体检（workflow_health.py，2026-11-29）

「这条应用现在能不能跑」要在点生成**之前**回答：缺哪个节点包、缺哪个权重、该放到哪个
目录、怎么验证。三处共用同一份报告，不各写一套：

- 应用库：列表行状态点 + 详情「检查可用性」；
- 导入：`workflow_import.import_workflow` 落盘后体检一次（结果进报告缓存）；
- 画布：生成失败时底栏「排查」直接打开同一份，带上这次的实际报错。

| code | 判据 | 一键修复 |
| --- | --- | --- |
| `executor_down` | 拿不到 `object_info` | 无，给排查步骤 |
| `node_missing` | `class_type` 不在节点表 | 无，给「复制给 AI」装节点包 |
| `model_missing` | **该节点该输入**的候选里没有这个文件 | 无，给目标 `models` 子目录 + 「复制给 AI」 |
| `required_missing` | 必填、图里没有、声明里也没默认值 | 导入的工作流可补默认值并写回 |
| `placeholder_unmapped` | `is_placeholder` 且映射表里没有 | 无，给 `.env` 键名与绝对路径 |

四条硬约束：

1. **不猜**。执行端连不上只报 `executor_down`，节点/模型一律不判——「问不到」不等于
   「全缺」，网络抖一次不该让一屏应用变红。
2. **占位符只能用 `workflow_models.is_placeholder` 判**。写成「不在映射表里就算占位符」
   会把真实模型名全报成未映射（没配表的机器上它们都不在表里，2026-11-29 踩过）。
3. **候选清单按节点按输入取**（`comfy.options_in(info, class_type, input)`），不用
   `file_options()` 的整表并集：同一个文件不同节点写法可能就不一样。
4. **一键修复只做确定安全的**：`fill_defaults` 补必填默认值，原文件先挪
   `imported/.trash` 再写回；内置模板**不改文件**（提交前 `comfy.fill_required_defaults`
   会自动补，改仓库模板等于改交付物）。

缓存 `data/workflow_health.json`（用户数据，R1 不入库）。判过期看两件事：工作流文件
mtime+size，或执行端 base 变了——时间只是兜底。导入路径传 `allow_network=False`，
只吃内存节点表（`cached_info` 绝不走网络），不为体检多等一次超时。

措辞、步骤、AI 说明在 `app/health_advice.py`：判定是逻辑，文案是产品，分开放；
前端 `static/js/workflow-health.js` 只排版与复制，不再写第二套说法。

**检查完要回执宿主页**：`__wfHealth.open(id, {onReport})` 在检查 / 修复成功后回调，
应用库据此重读 `GET /api/apps/health` 并重绘（列表点 + 详情结论一起变）。以前只在
打开页面时读一次缓存，点完「重新检查」徽标还挂着「结果已过期，建议重查」
（2026-11-29 用户：「应用检查完，这个没有更新」）。回执不带报告以外的约定，
画布那边不传 `onReport` 就什么也不做。

接口：`GET /api/apps/health`（批量缓存口径）、`POST /api/apps/{id}/health`（现场检查）、
`POST /api/apps/{id}/health/repair`。用例 `WorkflowHealthTests` + e2e `c264`。

## 13. 渠道与模型接入

### 13.1 渠道：执行来源只有一层

- 渠道 = 一个协议（ComfyUI）+ 多个节点（URL）。节点是执行池端点的引用，形如
  `<pid>:<endpoint_id>`，**不写死 URL**。
- 应用只存 `channel_id`；**不存 = 跟随全局默认**。改一次全局默认，所有没单独指定的应用立即
  跟着变，不用逐个改。旧 `exec_targets` 逐台勾选保留为兼容 + 高级能力，保存它时清掉
  `channel_id`，保证只有一个真相源；只存了「本机默认端」的旧数据视为跟随全局。
- 数据 `data/channels.json`（`app/channels.py`）：
  `{version, default, channels:[{id,name,protocol,nodes,builtin,enabled,note}]}`。
  首次读取自动播种内置渠道 `ch-local`，其节点由 `local_key()` 动态解析。
- 接口 `/api/exec-channels`：GET 列表 / POST 新建 / PUT 改 / DELETE 删 / POST `{cid}/default`
  设全局默认 / POST `test` 测地址。**`/api/channels` 是已存在的渠道插件注册表
  （`channel_plugins`），两者不是一回事，别覆盖。**
- 只有**真的新增节点**时才重写执行池（`new_nodes`）：编辑已有渠道不许把 `/plugin-roots` 里配好的
  并发 / 四档超时覆盖掉（`test_edit_channel_keeps_advanced`）。
- 回落：`expand()` 过滤失效节点并回落本机；渠道删除后引用它的应用自动回落全局默认
  （不删应用数据，R2）。
- **「本机」按地址认，不按顺序认**：`local_key()` 取 URL 是回环地址的那个端点
  （127.* / localhost / ::1），一台都没有才退回第一个 enabled。以前是「第一个
  enabled 就是本机」——端点数组里云 URL 排前面时，`ch-lightcc` 这种节点全停用的
  渠道会**回落云端**，用户选了 A 渠道、任务静默跑在 B 渠道的机器上。回落本身保留
  （宁可跑本机也不要链路断），但 `app_exec._note_fallback` 会往 diag 写一条
  `channel.fallback`，前端把「节点全部停用」的渠道置灰不可选、已钉住的渠道在 pill
  上标「（已停用）」。
- 用例：`ChannelTests` 7 例、`c151_channels_global_default_and_app_override`。

#### 13.1.1 画布节点也能选渠道，上传也认渠道（2026-11-28）

桌面版现场：默认渠道已经改成「仙云宫-1」，点生成仍报
`上传到 ComfyUI（http://127.0.0.1:8188）失败：WinError 10061`。两个缺口，都已补：

- **上传不认渠道**：画布点生成先走 `/api/upload/ensure` 把参考素材转投进 ComfyUI
  input，这一步在建任务之前，以前只能落到「ComfyUI 设置」里那条单机地址（没配过
  就退 `SIMPLE_COMFY_URL`）。现在请求可带 `channel_id`，`app_exec.upload_targets_for_channel()`
  把候选执行端交给 `comfy.upload_multi_scope` 逐台传；`comfy.has_input()` 在多端时
  要求**每台都有**才算「已存在」。
- **画布旧契约不认渠道**：画布 body 没有 `model_id`（模板名塞在 `type` 里），
  `gen_api.submit` 的旧契约分支在建任务前就 return，从来没写过 `exec_targets`，
  渠道对画布完全失效。现在按 `channel_keys(channel_id)` 补上。
- 解析口径（`app_exec.channel_keys`）：显式渠道 → 钉住该渠道端点；空 → 跟随全局默认；
  **例外**是「全局默认还是内置 `ch-local` 且池里有多台」→ 返回空（不钉），否则从没建过
  渠道的多机池会退化成只用第一台。此时素材仍要传遍每一台。
- 节点字段 `node.channelId`（空 = 跟随全局，靠「没有这个键」表达，不写空串），
  提交时以顶层 `channel_id` 走；`canvas-model-menu` 改写窄接口时也要透传，
  否则选了模型的节点会把画布上刚选的机器丢掉。
- UI：生成节点参数条的「⇄ 渠道」pill（清单来自 `/api/exec-channels`）。
- 用例：`ChannelUploadTargetTests` 6 例（`tests/test_gen_upload_target.py`）。

#### 13.1.2 渠道实时状态与队列（2026-11-28）

用户要「看得出哪台机器闲着，好挑一台不排队的」，所以渠道列表要能带**实时状态**：

- `GET /api/exec-channels?probe=1` 才探活，默认不探（渠道页只要配置，不必为每次
  翻页付一轮网络超时）。探活结果挂在每个渠道的 `health` 上：
  `{online, idle, nodes, online_nodes, running, pending, queue, local, ms, detail}`。
- 数据源是 `exec_pool.status_of()` → ComfyUI `GET /queue`：一次拿全
  `queue_running` / `queue_pending`，**只探这一个接口**（多打一次 `/system_stats`
  就多一倍超时风险，队列接口本身已证明在线）。
- 三条硬约定：
  1. **并发探、带缓存**：多台串行问 = 每台一个超时叠起来（3 台 3.6 秒，点开弹层像卡死）。
     `status_many()` 用线程池并发；`STATUS_TTL=5s`，失败也缓存（负缓存）。
  2. **`local` 单独算**：本进程已占执行位、但云端 `/queue` 还没列出来的那一小段空档，
     只看远端会显示「闲置」。`health.idle = online and queue+local == 0`。
  3. **离线 ≠ 空闲**：`idle` 必须 `online` 为真——连不上的机器队列永远是 0。
     这与调度侧 `DEAD_PENALTY` 是同一个判断，别在任一侧写成「0 条就是闲」。
- `exec_pool.save()/reset()` 会清状态缓存（改地址后不能还显示旧机器的状态）。
- UI：弹层按 `rank` 排序——闲置（绿点）→ 有排队（橙点）→ 离线（红点，仍可选，
  云实例可能正在启动）→ 节点全停用（置灰不可选）；多机渠道部分掉线时显示「在线 k/n」。
- 用例：`ChannelTests.test_listing_probe_attaches_health`。

#### 13.1.3 「随机可用」这一档（2026-11-28）

节点弹层里除了「跟随全局」和逐个渠道，还有一档 **随机可用**（`channelId = 'any'`）：
不钉渠道，池里哪台闲就用哪台。它和「跟随全局」是两个东西——后者钉在全局默认渠道上
（那台离线就是离线），前者只要池里还有一台能用就跑。

- 值不是 `AUTO`：`AUTO`（`'auto'`）在应用页的语义是「跟随全局默认渠道」（`save_channel`
  拿它等于清字段），两处混用会让「跟随」和「随便挑一台」变成同一个值。
- 解析**不需要在 `app_exec` 里开特判**：`channels.expand('any')` 直接返回全部启用端点，
  `channel_keys` 走「显式渠道」那条分支就得到全集，执行池照旧按 `least_queue` 挑
  （掉线的端点由 `DEAD_PENALTY` 垫底）。素材上传同理会传遍每一台。
- `listing(probe=1)` 多返回一份 `any`：和渠道 `health` 同形，另有 `pick`（会落到哪台，
  **优先给渠道名**，端点没挂渠道才给地址）与 `pick_key`。它不属于任何渠道，所以自己算。
- `any.available` 每项带端点配置本体：`url` / `label` / `concurrency` / `has_token`。
  右栏必须写出来（`endpointRow` → `.ndch-ep`：`http://… · 并发 1 · 免 Token`）——
  只看渠道名（「本机 ComfyUI」「仙云宫-1」）分不清连的是哪个 ComfyUI，云端那台尤其只能猜
  （2026-11-28 用户：「明确 comfyui 配置」）。`label` 本身就是 host 时不重复写名字。
- **执行厂商是第一层**（2026-11-28 用户：「执行厂商：comfyui 或 外部API，当选 comfyui 的时候
  可以设置 是跟随全局 或 随机可用 或指定。然后根据这个策略再进一步筛选可用模型」）：
  弹层顶部一条 `.ndch-vendor` 两档开关（ComfyUI / 外部 API），下面 `.ndch-main` 才是两栏。
  ComfyUI 一栏左列是「跟随全局 / 随机可用 / ComfyUI 执行端」，外部 API 一栏左列是各家厂商；
  **切栏只换右栏，不落盘**，`node.vendor` 只在提交时写（选渠道 → `'comfyui'`，
  点外部模型 → `pickModel` 写 `'external'`）。老画布没有 `vendor` 字段时用模型反推
  （`vendorOf()` / `vendorOfNode()`），所以外部模型的节点打开就停在外部 API 那一栏。
- **模型菜单按厂商收窄**：`vendorOfNode(node) === 'external'` 只列 `source_kind='external'`，
  否则只列 ComfyUI 能跑的模板；被挡掉的个数写进 `cmm-foot-dim` 脚注（「另有 N 个「外部 API」
  模型按这个策略已隐藏 —— 要换一类，点参数条上的「⇄」」）。收窄在 `renderTabs` 之前，
  页签计数 / 搜索 / 折叠一起继承。
- UI：弹层是**两栏**（2026-11-28 用户：「左侧还是做成相当于渠道厂商，选择后右边的范围变小」）——
  左栏只放清单（ComfyUI 一栏：「跟随全局」「随机可用」两档 + 「ComfyUI 执行端」分组；
  外部 API 一栏：各家厂商），渠道按闲置→排队→离线排，右栏只显示
  **选中那一家**的详情：状态一行写成「可用 · 闲置」/「不可用 · 离线」（不只是靠色点，
  用户问的就是「能不能用」）、`live_nodes` 的机器清单（每台下面一行端点配置）、台数与在线数、
  失效提示，底部一颗
  「用「某渠道」」按钮。**点左栏只切右栏，不落盘**；写 `node.channelId` 只有两条路——
  那颗按钮或双击左栏（已停用的渠道仍可点开看原因，但按钮置灰、双击被挡，后端会回落本机，
  不能假装钉住）。宽度挂在 `.nd-param-pop[data-act="channel"]` 上，别的弹层不继承。
  pill 文本「⇄ 随机可用」，tooltip 带当前落点；`vendor='external'` 时 pill 写厂商名
  （还没挑模型就写「外部 API」）。
- 用例：`ChannelTests.test_random_available_mode_spans_whole_pool`、
  `ChannelPopTwoColumnTests`（两栏结构 / 左栏只预览 / 停用渠道可看不可选 / 端点配置写全）、
  `VendorPolicyTests`（厂商是第一层 / 切栏不落盘 / 菜单按厂商收窄）。

#### 13.1.4 图片工具也能选渠道（2026-11-28）

「AI 图像工具」的三条（局部重绘 / 元素移除 / 扩图画板）走 `builtin/qwen21-turbo-*`，
以前提交不带 `channel_id`，只能落到全局默认渠道，本机执行端一忙就报 503。
现在蒙版工作室提交区有「执行渠道」下拉，口径与画布节点完全一致：

- 清单取 `GET /api/exec-channels?probe=1`，只留启用的 comfyui 行；跟随全局 / 随机可用 /
  具体渠道三档，闲置→排队→离线排序，节点全停用的置灰（后端会回落本机，不能假装钉住）。
- 默认取宿主节点 `channelId`；弹窗里改只覆盖本次提交，不写回节点（调试态覆盖，见 13.1）。
- 提交 body 带 `channel_id`，空串 = 跟随全局；快捷放大（不开弹窗）取节点 `channelId`。
- 选项表是纯函数 `channelOptions()`（挂在 `__maskstudio` 上），给用例直接验算。
- 其它生成入口同口径：自定义节点（`/api/canvas-comfy-tasks`）把节点 `channelId`
  写进 body；素材管理页「版本对比」弹窗补了执行渠道下拉（同样取
  `/api/exec-channels?probe=1`），提交带 `channel_id`。
- 用例：`c246_mask_studio_channel_picker`、`c247_other_gen_entries_carry_channel`。

#### 13.1.5 新节点默认随机可用 + 可选在线节点（2026-11-28）

全局默认渠道可能指向一台离线机器，新建节点沿用「跟随全局」会直接失败。
现在画布上**新建的生成节点按全局策略设 `channelId`**：缺省 `any`（随机可用，
池里谁闲用谁），也可在设置里改成「指定渠道」。用户仍可在节点渠道弹层改回
跟随全局或钉具体渠道。

- **策略在设置弹窗「ComfyUI」栏配**（2026-11-28 用户口径，见 §9.4 唯一例外）：
  卡嵌在「执行端」段内、紧挨「默认 / 地址」两行且在列表上方，两档「随机可用 / 指定渠道」，
  指定时下拉选一个 ComfyUI 渠道
  （清单复用执行端组件回调，外部 API 走模型层不进这里）。值存同源
  `localStorage['libtvs.canvasNewNodeChannel.v1']` = `{mode:'random'|'fixed',channel}`，
  与主题同一口径，**不新增后端路由**；`comfy-simple.js` 与 `canvas-node-dock.js`
  各有一份只读解码，坏值一律退回随机。
- 策略只影响**之后新建**的节点；改策略不会回填已有节点，老画布缺字段仍是「跟随全局」。

- 实现在补丁层 `canvas-node-dock.js`，**不改 R3 基线** `h3-canvas.js`：
  `MutationObserver` 盯 `#nodeLayer` 的 childList 认新建卡片，画布加载完
  `state.nodes` 首次非空时 seed 基线；`defaultChannelOnNew()` 只对**没有**
  channelId 字段的节点写 `any`。老画布节点、用户手动改回「跟随全局」
  （`delete n.channelId`）的节点都不回填。
- 「随机可用」档把命中的在线节点摆出来：`channels.listing(probe)` 的 `any`
  汇总新增 `available:[{key,name,load}]`（负载升序、优先报渠道名），前端
  `anyNodesText()` 摘前三台 + 「等 N 台」，单独一行小字显示；无探测结果不编数据。
- 用例：`c249_new_node_defaults_to_random_channel`（含指定策略分支）、
  `c250_global_new_node_channel_policy`（设置项与读写）、
  `ChannelTests.test_random_available_mode_spans_whole_pool`。

#### 13.1.6 外部 API 厂商也在渠道弹层里（2026-11-28）

用户：「还有刚刚新增的 a2a 厂商呢」——弹层只列 `protocol='comfyui'` 的渠道，模型接入
（`/api/model-providers`，落 `data/providers.json`）里刚接的 A2A Fans 根本不出现。
两套外部厂商要分清：

| 来源 | 接口 | 落到弹层的方式 |
| --- | --- | --- |
| 新「模型接入」连接 | `GET /api/model-providers`（providers + models） | `vendorRows()` 转成厂商行，id = `pv:<provider>` |
| 旧「外部 API 服务商」 | `exec-channels` 里 `protocol='external'` 的投影行 | 直接并进来，按 `base` 与上者去重（`mergeVendors()`） |

- 左栏第三组「外部 API 厂商」，右栏列**模型清单 + 地址 + 已配置/缺密钥**，不是机器。
- **写进 channelId 的永远只有 ComfyUI 渠道**：外部模型的执行端由 model id 决定（走
  `tasks_provider` / `tasks_external`），渠道 id 在这条链上没有位置。`commit()` 对 ext id
  与「外部模型节点」直接返回。
- 节点用的正是这一家的模型（`n.customModel.id ∈ vendor.models[].id`）时，pill 改写成
  `⇄ <厂商名>`（`extVendorOf()`），不再挂着节点 `channelId` 的「本机 ComfyUI」——
  以前那个显示是假的，任务其实发给了外部 API。
- **厂商清单是异步拉的，`mine` 必须每次 `draw()` 重算**：首帧拉不到就冻成 null，名单回来
  后右栏会一直说「不是这一家」（实测踩过）。`selId` 在用户没手动点左栏前跟着 `mine` 走。
- 用例：`ChannelPopTwoColumnTests.test_external_vendor_listed_but_never_pinned`。

#### 13.1.7 渠道与模型联动（2026-11-28）

用户：「执行渠道和模型要有联动」。在此之前两边各说各话：右栏的厂商模型是只读清单，
底部按钮写着「由模型决定」死灰一片；模型菜单不知道节点钉了哪条渠道，外部模型的标签
也只是笼统的「外部 API」。现在两条方向都通：

**渠道 → 模型**
- 外部厂商右栏的每个模型是一颗按钮（`data-extmodel`）。点一行 = 换模型：走
  `__cmm.pick(id, node)`（唯一的写入口，`customModel` / `workflow` / `customParams` 的连带
  规则只在 `pickModel` 里有一份，dock 不许自己拼 `customModel`）。当前在用的那行高亮「使用中」。
- 兼容性复用菜单那份判定（`__cmm.fits(model, nodeKind)`）：视频节点看图片厂商，一行都点不了，
  文案写「这一家没有能用于视频的模型」，不是灰着不说。
- 底部按钮：`ext` 且不是当前那家 → 「用这家的「某个模型」」（第一个兼容模型）；`ext` 且就是
  当前那家 → 「当前模型就在这一家」置灰。
- **外部模型节点 + ComfyUI 渠道 →「换回本地模板并用「仙云宫-1」」**：点了先 `pick('')`
  清模型（回到画布默认模板），再写 `channelId`。以前这里是死灰的「换回本地模板后可切换」，
  等于告诉用户「不行」，没给路。

**模型 → 渠道**（`canvas-model-menu.js`）
- 菜单头追加「执行：xxx」：外部模型写厂商名、钉了渠道写渠道名、`any` 写随机可用、
  没钉写「跟随全局 · <全局默认>」（`execOf(node)`，渠道名走 `state.channelNames`）。
- 外部模型行的来源标签写**厂商名**（`state.vendorOf` ← `/api/model-providers` 的 label），
  不是裸 provider id 或笼统的「外部 API」——要和画布上那颗渠道 pill 对上。
- 节点当前是外部模型时，第一行改写「换回本地模板 · 默认执行端…」，说清选它会回到模板+渠道。
- 钉着 ComfyUI 渠道却选外部模型：**不挡**（换厂商本来就是合法诉求），但悬停里写明
  「会把这个节点的执行厂商换成 X，钉的渠道对这条链路不生效」。
- 用例：`ChannelModelLinkTests`（模型行可点且只走一个写入口 / 没有兼容模型要说明 /
  换回本地模板 / `__cmm.pick` 暴露 / 菜单写执行归属）。

#### 13.1.8 应用侧下拉也显示可执行状态（2026-11-29）

用户：「应用的执行渠道也没有可执行状态」。应用详情页（`app-exec.js`）与调试运行页
（`model-app.js`）的下拉以前只有「名字 · N 台」，离线与闲置长得一模一样，选完点运行
才发现提交不上。

- **判定只有一份**：`static/js/channel-health.js`（`window.ChannelHealth`）——
  `of()` 出 `{known, ok, cls, text}`、`suffix()` 拼进 `<option>` 文字、`paint()` 画旁边那颗
  带色状态点。措辞与画布弹层（13.1.2）同口径：在线且队列空=「闲置」、有排队=「排队 N」、
  连不上=「离线」、节点全停用=「无可用节点」。**不许在页面里另写一套判断。**
- **按需探活**：`GET /api/app-exec?model_id=…&probe=1` 才给每行带 `health`（与
  `/api/exec-channels?probe=1` 同一份 `channels._health_of`）。不带 `probe` 零探测——
  生成链路读的就是这条接口，不能每次提交前都去打一轮执行端。
- **异步补，不挡首屏**：先出选项（状态未知写「正在探测执行端…」），探回来只补状态；
  应用详情页探测回来时若 `state.dirty` 或正在新建渠道就不重绘，免得冲掉未保存的选择。
- 原生 `<select>` 的 option 上不了色，所以选项文字带状态、旁边再补一颗点，两处都不能省。
- 用例：`ChannelTests.test_app_exec_probe_flag_carries_channel_health` + e2e `c267`。


### 13.2 外部 API 服务商并入渠道

渠道是**唯一的执行来源抽象**，只有 `protocol` 不同：

| protocol | 含义 | 数据落点 |
| --- | --- | --- |
| `comfyui` | 一组 ComfyUI 节点（多机并发） | `data/channels.json` + `exec_pool` 端点 |
| `external` | 一个外部 REST 服务商（根地址 + 认证 + 其下模型） | `data/external_models.json` 的 `providers` |

- **投影而非搬迁**：`channels.external_rows()` 把 `external_api.providers()` 投影成渠道行
  （`protocol=external`、`provider=<provider id>`、`models` / `model_count` / `configured` / `base`），
  `load()` 把它们并进同一个列表。模型映射、密钥文件、`tasks_external` 全依赖原结构，搬会牵连执行链。
- **写回严格单向**：`_write()` 只落盘 ComfyUI 渠道，**绝不**把投影行反写进 `channels.json`
  —— 否则下次 `load()` 会把它们当 ComfyUI 渠道（协议被强制成 `comfyui`）。
  `default` 允许指向外部渠道（读的时候再投影）。
- CRUD 分流：`create(protocol=external)` → `external_api.register("provider")`；`update` 改
  name / base / 认证三态；`delete` 在渠道下**还有模型时拒绝**（模型引用 provider id，
  留着会成孤儿）；外部渠道不支持单独 `enabled=false`。
- 应用侧：外部模型应用 `targets_of()` 返回 `kind=external / fixed=true / targets=[]`，
  `save_channel()` 直接拒绝；`resolve()` 返回 `[]` 不参与选机；`expand()` 遇外部渠道回落本机
  （否则把全局默认设成外部渠道会把 ComfyUI 应用一起带崩）。
- `POST /api/exec-channels/test` 对外部 API **只验根地址可达**（401/403/404 都算通，
  不猜各家鉴权语义）。
- 用例：`ExternalChannelTests` 6 例、`c153_external_provider_is_channel`。

### 13.3 渠道配置收敛成「粘地址就能用」

- 名称**可留空**：`channels.create()` 在 `name` 为空时用第一个节点地址命名（`10.0.0.9:8188`）。
- Token **可直接粘**：`app/node_secrets.py` 把明文只写
  `<运行数据>/node_secrets/<pid>__<endpoint>.key`（0600），执行池端点只记 `token_file`，
  `exec_pool.target_of()` 用它出 `Authorization: Bearer <token>`。**`token_env` 仍然优先**，
  老配置与 .env 部署不受影响。任何接口都不回显明文，`available_nodes()` 只多一个 `has_token`。
- 表单**一张表**：新建 ComfyUI 渠道只有「名称(可空) + 地址行(+Token)」，行内带「测试」，
  多机就「＋ 再加一台」；编辑时已挂节点独立成行（移除 = 解绑，不删机器）。
- 保存前自动对新地址跑一次连通性检查：连不上只提示、按钮变「仍然保存」，用户再点一次才真存；
  ComfyUI 返回 401 时区分「要口令」与「口令不对」。
- 用例：`test_node_token_and_auto_name`、`test_edit_channel_keeps_advanced`、
  `c155_paste_url_and_token_only`。

### 13.4 厂商平台层：三张表 + 协议 v2

| 文件 | 职责 | 关键约束 |
| --- | --- | --- |
| `app/secrets_store.py` | `ref → data/secrets/<ref>.key`（0600） | ref 严格白名单，含 `/` 或 `..` 直接拒；环境变量优先 |
| `app/provider_store.py` | providers / models 两表 + 目录结果 | 模型 id 强制 `<provider>/<name>`；删连接前必须先删模型 |
| `app/model_protocol.py` | 协议 v2 声明 + 校验 + 执行 | 同源、禁头、禁密钥占位、缺变量整字段省略、提交不重试 |
| `app/provider_policies.py` | 接线策略表（纯数据） | `on_failure` 永远不许是「当作成功」；必须带 `# hardcode-audit: data-layer` |
| `app/http_guard.py` | 八条防坑纯函数 | 200+错误体、三重脱敏、重定向白名单、余额 0 语义 |

- 门面挂 **`/api/model-providers`**、**`/api/model-protocol`**。**不能挂 `/api/providers`** ——
  那个路径已被画布占用（契约 `{"providers": []}`，`h3-canvas.js` 与 `test_core` 都在断言，R4）。
- 助手侧凭据分离（`app/agent_store.py`）：`_write_unlocked()` 是**唯一闸门**（写盘前把 `_key`
  搬进 `data/secrets/agent_*.key` 并从 json 摘掉），放最底层因为导入、批量改等路径也会直接调它；
  `_read_unlocked()` 按 `key_ref` 把明文补回内存；首次 `read()` 自动迁移历史明文（幂等）；
  `hint_of` 对短于 8 位的 Key **一位都不显示**。
- 三个真踩过的坑（别再踩）：读时无条件赋值会抹掉 Key（老数据只有明文 `_key`、没有 `key_ref`，
  必须先判 `ref` 再决定「从文件补」还是「保留明文等写盘搬走」）；`_walk` **必须有数组分支**
  （`data.results[].url` 少了它，表现是「任务成功却说产物地址为空」）；混合模板
  `"{{w}}x{{h}}"` 在 h 缺失时会拼出 `"1024x"` —— 规则是**任一占位取不到值就整个字段省略**。
- 命令行 `scripts/provider_cli.py`（add / key / model / preview / run / balance / migrate）：
  `preview` 不联网、Key 显示 `********`，先看清楚要发什么再 `run`。
- **`/api/provider-wizard/{test,catalog}` 是两个入口共用的一条只读探测**：模型接入的
  「添加厂商」向导，和设置 →「AI 助手」的「拉取模型」（见 §9.4）。两处都不落盘、
  只打 `GET /models`、失败不回显响应体。助手栏多带一个可选 `agent_id`：
  `_with_saved_agent()` 在 `base` / `key` 空着时从 `agent_store.get_agent(raw=True)`
  取一次明文 Key 补进**本次请求**的 payload（不回传、不写盘、不进日志），
  否则编辑一条存过 Key 的助手永远 401。`commit` 不接受 `agent_id`（写盘路径只认表单）。
- 用例：`tests/test_provider_platform.py`。

### 13.5 应用库标识：来源标厂商、计费分色

- 来源收成**一个维度**：`vendor`（机器键）+ `vendor_label`（显示名），别名表在
  `gen_catalog.VENDOR_LABELS`，未命中的厂商原样显示 id、不编品牌。「内置 / 已转内置」是**状态**，
  不再当来源。`provider` 仍是路由键，`vendor` 只做展示。
- 计费**独立成徽标**，一位一义：绿=免费、琥珀=需积分、紫=默认、蓝=内置、红=需配置/停用。
  厂商名带 5px 色点，不做整块底色。
- `/api/apps` 下发 `vendors` 汇总（key / label / count）与 `totals.vendors`，前端不再自己推一份计数。
- 老深链 `/apps?source=plugin` 仍生效（下拉里以「来源：插件」禁用项显出，切厂商即退出）；
  插件应用（`owner_appid`）没有 provider 时显示「插件应用」，不强行归到某家。
- **画布选模型菜单标的不是厂商**：它标「跑在哪」（本机 / 云端 / 外部 API），与「谁家的」不是
  同一件事（见 §14）。
- 用例：`c91`、`c92`、`c95`、`c123`、`c168_apps_show_vendor_and_billing`。

### 13.6 厂商预设：地址与认证进内置配置

同一家厂商的地址 / 认证方式 / 头名前缀 / 接线策略 / 覆盖领域永远是同一份值。让用户每家抄一遍，
抄错一个字的表现就是「连不上」，而提示只会说 401/404。所以收进
`workflows/_spec/vendors.json`（`app/vendor_catalog.py` 归一并校验，坏条目跳过并在 `errors` 点名），
服务端按 mtime 重读 —— 加一家 = 加一条，存盘即生效，不用重启。

字段：`id / label / abbr / tone / desc / policy_id / domains / auth`、`sites[]`（多站点就是下拉）、
`console`（「前往厂商控制台」）、`docs`、`note`、`models[]`（内置候选）。`auth` 缺省
`Authorization: Bearer`，`sites[0]` 是默认站点。

三条红线（测试盯着）：

1. **预设 ≠ 已验证**：`models[]` 落盘时来源只能写 `static_unverified` 并带 warning；只有 commit 时
   `catalog_source == "remote"`（这次真问过厂商 `/models`）才允许写 `remote`。界面每行标
   「预设 / 目录 / 手填」，三者不混。
2. **验证不扣费**：向导只打 `GET /models`（失败再补一次 `GET /`），**永不发 `/chat/completions`**
   —— 设置页点一下「验证」就扣一笔钱是不可接受的。
3. **配置是厂商信息的唯一来源**：`provider-wizard.js` 里不许出现任何厂商域名或邀请链接
   （`c240` 按 `a2afans.cn` / `toapis.cn` / `api.deepseek.com` 扫）。

接线四处（§13.5 那次只落了后端与 JS，线上等于没有）：`routes_provider_wizard.router` 必须
`include_router`、`provider-wizard.css` 必须存在、`model-providers.html` 必须引脚本、
「＋ 新建连接」必须指向向导而不是那张 9 字段高级表单。**写完一个向导，先点一遍。**

### 13.7 模型分类只有两轴：用途 × 能力

唯一词表 `app/domains.py::USES`。只问两件事：

| 轴 | 字段 | 值 | 语义 |
| --- | --- | --- | --- |
| 用途 | `uses` | `chat` / `generate` | **给谁用**：AI 助手下拉 / 画布节点菜单 |
| 能力 | `kinds` | `text` / `image` / `audio` / `video`，多选 | **能接什么活**（语义随用途变） |

同一个「图片」在两处含义不同，这是刻意保留的：**生成**用途下能力 = 产物（能出图/出视频/出音频）；
**助手**用途下能力 = 能理解什么（文本必选；图片 = 能看图；音频 = 能听音），产物恒为文字。

派生字段（界面上不再让用户单独填，否则又长回三套）：`capability` = `kinds[0]`（只为老代码路径）、
`domains` 存（助手读它判视觉）、`ops` 生成用途下细一级（文生图 / 图生图 / 图生视频）。

三条硬规则：

1. `uses == ["chat"]` 时 **`kinds` 强制收成 `["text"]`**（`provider_store.upsert_model`）——
   存着 image 就会在生图菜单里冒出来，破 §14。
2. 老数据没有 `kinds` 时产物**只按 `capability` 算**，绝不拿 `domains` 当产物 ——
   `domains` 含输入模态（图生视频带 image），拿它判产物会让视频模型出现在图片节点菜单。
3. 勾两个以上产物 = 多模态条目，`gen_models` 的 `kind` 落 `multimodal`，画布两页都能选。

两个消费方各取一边，不许串：助手 `agent_providers.openai_http.models_of` 只认
`"chat" in uses`；画布 `/api/gen/models` 只认 `"generate" in uses`；节点互斥
`canvas-model-menu.js::fitsKind` 读 `outputs` / `kinds`（`multimodal` 短路放行）。

界面：接入页按用途分两块（`AI 助手（对话）` / `画布生成（节点）`，各带独立「＋ 添加」），
**「主领域」下拉已删除**，能力清单随用途联动重画；纯对话模型隐藏「可调用类型」整块
（全是文生图/图生视频，摆在只负责聊天的模型下面就是误导）。向导筛选改
「全部 / AI 助手 / 画布生成」。

用例：`ModelTaxonomyTests` 6 条、`c241`。

## 14. 画布选模型：一个下拉同时是渠道选择器与参数契约选择器

### 14.1 页签按节点产物收窄；跨模态禁止互选

用户在画布上只关心三件事：**我要什么能力、怎么收费、能不能跑通** —— 不关心底下是 ComfyUI 节点
还是外部 API。所以下拉不是一张平铺模型清单，选定模型后参数栏也必须跟着换。

- 模态页签：`全部 / 视频生成 / 图片生成 / 音频生成 / 多模态`，打开时默认落在当前节点的产物类型上。
  2026-11-25 起**先按节点产物收窄**：`paintMenuBody()` 里先过
  `fitsKind(model, kindOf(node))`，再交给 `renderTabs()` 计数；「全部」是兼容子集的全集，
  不是全目录。
- **跨模态硬收窄（用户口径，旧「可见但不可选」作废）**：视频节点没有「图片生成」页签，
  图片节点同理；异类模型不进页签、不进搜索、不进星标，`pickModel()` 写节点前**再挡一道**。
  只留同产物与 `multimodal`（目录里真兼容多种产物的条目）。没选中生成节点（`kind` 为空）时不收窄。
- 理由：看得到就容易误以为能换。判定只有一处 `static/js/canvas-model-menu.js::fitsKind()`。

### 14.2 每行写全三件事；搜索与星标不抢选择

- 每行四件事：**渠道徽标**（本地 / 内置 / 云端 / 外部 API / 插件，颜色区分）+ **计费**
  （免费 / ≈ 0.5 积分/次）+ **状态**（`不可用 · 密钥未配` / `已停用`）+ **能吃什么素材**。
- 搜索按空格分词全部命中；星标存 `localStorage['canvasModelFav.v1']`（只存 id），命中进「常用」
  分组置顶。星标是独立按钮 —— 点它不许把模型选掉。

### 14.3 按当前输入推荐：靠槽位声明，不靠名字猜

- `upstreamMedia(node)` 拿节点已连的图 / 视频 / 音频，`fitScore()` 给「能吃掉这些素材」的模型
  +2、吃不掉的 -1，前者进「按当前输入推荐」并打「适配」角标。
- **不靠名字猜 t2v / i2v** —— 目录里没这个字段。`needsRefOf()` 读目录现成的
  `capabilities.ops`（`*.t2i` / `*.t2v` = 能空手生成；`*.edit` / `i2v` / `flf2v` / `r2v` =
  必须带素材；ops 缺失才退回按 `inputs` 猜）。
- **只看 `inputs` 会出错**：KREA2 人物资产流声明 5 张参考槽但 ops 仍是 `image.t2i`，
  属于「可带图」，不是「必须带图」。
- 没连任何素材时：t2i / t2v +2 进推荐组打「适配」，必须带素材的收进默认收起的「需要参考图」
  分组（`data-cmm-fold`），点标题展开照常可选；搜索命中、当前节点正用着的模型强制展开，
  不许「选了却看不见」。连上素材后恢复原打分、不再折叠。

### 14.4 换模型保留兼容参数；底栏该让位就让位

- 参数区从 `model.params` 生成，`carryParams` + `valueFits` 负责**换模型保留兼容值**：同名、
  同类型、新模型值域装得下才带过去（16:9 / 5s 在同契约视频模型之间不用重设；1-15 变 20-30 就丢）。
- 底栏（`syncBar`）：绑定模型后基线 `#modelPill`（MiniMax H3）隐藏、模型胶囊顶上；模型自己声明了
  `duration* / aspect_ratio / resolution / width / height` 时基线 `#paramPill`（16:9 · 2.1MP · 5s）
  也隐藏 —— 同一个时长摆两个控件，改错的那个静默不生效。模型没声明这些时基线胶囊保留，
  否则就没地方改尺寸。
- **`.h3-pill` 自带 `display`，`hidden` 属性会被它盖掉**：补丁层必须显式
  `#modelPill[hidden], #paramPill[hidden] { display: none !important; }`。
- 后端 `gen_catalog`：`needs_config` 兜底 —— 外部模型连 provider 记录都找不到（服务商被删 /
  直接往目录塞模型）同样算「没配」，前端才敢置灰。
- 用例：`c157_model_menu_channel_and_param_memory`（含 node vm 单测：同契约全留、值域装不下就丢）。

## 15. 工作流契约



### 15.1 三层参数


| 层 | 谁能改 | 说明 |
| --- | --- | --- |
| `locked` | 谁都不能改 | 采样器、模型文件名、输出设置；导入时校验一致，不一致直接拒绝 |
| `standard` | 前端按声明渲染 | 只允许映射到 `workflows/_spec/standard_vars.json` 里的变量 |
| `custom` | 模板私有 | 必须在 `workflows/_spec/custom_params.json` 有条目，或作者显式声明 `label/type/范围`；`id` 以 `c_` 开头 |

`*.config.json` 是这份契约的落盘形式（`outputs.primary` 指出输出节点）。没有 `.config.json`
的模板仍能跑，但走旧通道（节点号补丁）。实现：`app/workflow_spec.py` 校验、
`app/workflow_build.py` 生成、`app/workflow_probe.py` 从 ComfyUI API 反推。

### 15.2 放置规则


- 随仓库分发：仅变量目录 `workflows/_spec/*.json`；模板一律来自用户上传
  （`workflows/imported/*.json` + 同名 `.config.json`，见 5.1）。
- 不随仓库：`ui/`（界面导出）、`comfyui/`（API 抓包）、`custom/*.source.json`、根目录实验件，
  以及 `imported/`（接口导入进来的用户模板，见 5.1）。
- 文件名用**中性英文**；个人项目名（剧名、集数、角色名）不进文件名，放画布标题里。

### 15.3 占位符化怎么落地


```bat
python scripts\placeholderize_workflows.py            :: 预览：列出映射与将改写的文件数
python scripts\placeholderize_workflows.py --apply    :: 真的改写，并打印 .env 片段
python scripts\open_source_check.py --tier release    :: 应为 0 项
python tests\test_e2e.py                              :: 假 ComfyUI 覆盖提交流程
```

脚本会保证三件事，手工替换容易漏：

1. **同一真实文件名全局一个占位符**——`.json` 与同名 `.config.json` 一起换，
   否则 `locked` 校验会判定模板被改过而拒绝导入；
2. **保留原扩展名**（`model-weights-1.pth` 不会变成 `.safetensors`）——有的 loader 按后缀决定加载方式；
3. **输出 `SIMPLE_MODEL_MAP` 片段**——贴进本机 `.env`（不入库），生成行为不变。

占位符优先沿用 2.4 那三个既有名字，其余按角色编号（`model-unet-1` / `model-vae-2` / `model-lora-1`…）。

---

### 15.4 工作流互通中心（`/workflow-exchange`）


**一个页面 × 两条方向 × 两种模式**。方向的文案是「ComfyUI → 画布」和「画布 → ComfyUI」；
模式是「引导」（默认）与「专家」，只改 `.guide-only` / `.expert-only` 的显隐，
`state.analysis` / `state.sources` / `state.exportResult` 都留着，随时切回来看。
别做成两个页面、也别在切模式时重新请求或清空表单——这是双模式能成立的前提。

| 端点 | 作用 |
| --- | --- |
| `GET /api/workflow-exchange/sources` | 三类导出来源：模型目录（有本地 workflow 的）、`workflows/` 下文件、画布节点的 `workflowInline` / `customModel`；**另给 `bind_targets`**：所有能接产物的生成节点（含未绑模型的 image / minimax / voice），供导入页绑定下拉使用，与导出侧清单互不混用 |
| `POST /api/workflow-exchange/analyze` | 一次分析两份读法：`summary`（一句话结论 / 产物类型 / 可调项 / 素材 / 风险卡）与 `expert`（节点表、字段归属层、参数映射、完整契约、API 工作流） |
| `POST /api/workflow-exchange/params` | 导出侧规范化可选参数清单：核心语义名 + `resolution` 下拉（图片 13 档 / 视频 9 档）+ 契约高级参数，每项带 `available` / `target` / `current` / `reason` |
| `POST /api/workflow-exchange/export` | 生成 ComfyUI **API 格式** JSON 文本 + 文件名 + 可选 `.config.json` / `.params.json` + `param_report`（applied/skipped）+ 处理说明 + `selfcheck`；`options.normalized_params` 会在裁剪前把选中值写进节点 |
| `POST /api/workflow-exchange/import` | 专家导入：`contract` 自带契约（走 `validate_contract` 校验）、`bind` 一步绑到画布节点；不传这两项等价于老导入 |
| `POST /api/workflow-exchange/validate-contract` | 只校验不落盘，给「参数名不在字典里」这类错误一句话说清 |
| `POST /api/workflow-exchange/bind` | 写节点 `customModel`（画布基线认识的字段）；patch 式只提交 `nodes`，带 `base_updated_at` 过画布乐观锁，返回新 `updated_at`；停用模型 / 回收站画布 / 类型不符一律 400 |

**边界（有意如此，别"修"掉）**：

- **导出只产 API 格式**。UI 格式带坐标、尺寸、颜色，反推不回来，硬造一份会给用户一个
  打不开的文件；页面 `howto` 里写明 ComfyUI 侧要用「导出 (API 格式)」互导。
- **占位符默认换成本机真实模型名**（`workflow_models.localize`）——ComfyUI 不认识占位符；
  专家模式可关掉拿原始模板。`strip_private` 默认开，去掉 `_meta` 等画布/界面私有字段。
- **规范化参数只在两个地方存**：值写进 `.api.json` 的真实节点 inputs，声明放随附的
  `.params.json` / `.config.json` 的 `ui_params`。ComfyUI 提交时会遍历 API JSON 顶层的每个键
  当节点，塞 `_params` 之类的自定义键会直接把文件弄坏；同理别为了"参数可读"去改
  `strip_private` 的默认行为。参数落点扫不到时 `skipped` 必须带原因回显，不许静默吞。
- **导出顺序**：`normalized_params` / `freeze_params` 必须在 `nodes` 裁剪之前，否则参数对应的节点已被删掉，
  会静默写出「0 个参数生效」；手工 `edits` / `workflow_json` 放最后，所见即所得。
- **回导自检**：导出的 JSON 再喂一次 `analyze()`，读不出参数或输出节点就明确提示，
  不能只给一个「下载成功」。
- **绑定只收视频模型**：画布基线 `applyVideoResult` 只取视频产物（见 5.2），非视频模型
  绑定直接 400 并指向模型应用页。**绑定失败不回滚已落盘的导入**，否则会出现
  「导入没了但文件还在」的半状态；失败信息放在 `bind.ok=false` 里。
- **自定义契约必须先过 `workflow_spec.parse`**：缺字段要补齐（`scale` 默认 identity、
  `custom_quota` 等），坏契约给能照着改的消息，不许静默落盘。
- 画布入口当时是补丁层 `canvas-workflow-io.js`（11-12 撤入口、11-15 删文件），
  capture 阶段拿走自己的 `data-act`，不碰基线。
- **只有一份模型管理实现**：老的经典导入页（html + js + css）已删除，
  `/workflow-hub`、`/models` 一律 302 到 `/workflow-exchange#models`；经典导入接口
  `/api/gen/workflows/*` 仍保留（专家模式与脚本还在用），`?edit=<id>` 也照旧能打开
  编辑弹窗（现在落在互通页的模型表上）。新增功能只加在 `workflow-exchange` /
  `workflow-models`，别再在第二页长一半功能。

### 15.5 参数面板设计器（`/param-panel`）


互通中心解决「一份文件来回转」，设计器解决「这份工作流的几十个输入，哪些给人调」。
页面 `/param-panel?source=model|<id>`（也认 `workflow|<name>` 与 `canvas_node|...`）。

| 端点 | 作用 |
| --- | --- |
| `POST /api/workflow-exchange/panel` | `{ref}` 或 `{workflow,title}` → `fields`（每个标量输入的当前值、类型、建议处置、真实落点）+ `nodes`/`links`/`depth` + 当前契约 + `standard_vars` + `stats`（含配额） |
| `POST /api/workflow-exchange/panel/save` | `{ref, design, dry_run?}` → 编译契约；工作流在 `workflows/` 下有同名 `.config.json` 就原子写盘，否则只回 `contract_json` |

**三态语义（别合并）**：

- `open` → 能映射标准变量就进 `standard`（`scale` 由 `duration_scale` 决定），否则进
  `custom`（必须过 `workflow_custom.validate`，id 以 `c_` 开头）。
- `fixed` → 进 `locked`，`reason` 必填。运行期 `enforce_locked` 每次写回，外部同名字段被
  `workflow_spec.normalize` 拒绝。
- `hidden` → 三层都不写。**不能写成 locked**，否则动态内容（`timeline_data` 这类由编译器
  注入的字段）会被冻进契约，剧本一变就漂移。

**边界**：

- 配额是产品约束：标准槽位 24、自定义默认配额 2、硬上限 6（扩图画板这类多方向几何参数需要）。
  超配额降级 `fixed` 并在 `warnings` 里点名，
  不静默丢、不偷偷放宽。
- 空 `design.fields` 表示「没意见」，保留基线契约；要清空必须把每一项显式设成 `hidden`。
- 同一标准变量只能挂一处，第二处降级 `fixed` 并提示。
- 固定值用 `raw_value`（未截断），展示用 `value`（截断到 42 字）。混用会把半句提示词写进
  契约——这条踩过一次。
- 保存带同名 `.config.json` 的工作流契约等于改文件（上传条目在 `workflows/imported/`）；
  回滚靠重新上传或从 `.trash` 找回。
- 应用页接管只在契约带 `ui` 段时发生；`model-app.js` 有分组就按分组渲染，没有就维持平铺。
- `panel_of()` 里入口级参数（`CORE_ORDER`：prompt / negative_prompt / resolution / seed /
  steps / cfg）固定排最前，`ui.order` 只决定其余顺序。

---

**滚动要看得见（2026-11-16 补）**：参数面板是固定视口设计器，`body{overflow:hidden}`、滚动只发生在
两栏内部 —— 能力一直有，是滚动条 8px / 滑块 12% 白，在深色底上等于隐形。现在 `#ppGraph` /
`.pp-list` / `.pp-preview` 各自 10px 滚动条 + 28% 白滑块（hover 48%，纸白主题换深色），两栏各一条
`.pp-fade` 底部渐隐，`syncScrollHints()` 比较 `scrollHeight - clientHeight - scrollTop` 决定亮灭。
**改布局模型没用**：左图必须和右栏同时可见才能做字段联动，整页一滚对照关系就散。
用例 `c172_param_panel_scroll_is_visible`。

## 16. 画布节点标准（node spec v1）


**开发手册（从零到上架的端到端主线，人 + AI 都先读这里）**：`docs/node-dev/INDEX.md`。
AI/Agent 接到「开发新节点/插件」任务时，先读 `docs/node-dev/AI_CONTRACT.md`（单一机器可消费契约 + SOP + 完成定义），
按 `examples/node-kit/` 脚手架复制开发，用 `python scripts/node_kit_check.py <manifest>` 自检，再按 `docs/node-dev/TESTING.md` 测试上架。

**标准文本**：`workflows/_spec/NODE_STANDARD.md`（权威）；**机器可读目录**：
`workflows/_spec/node_types.json`。本节只写「改代码时必须守的东西」。

一句话：**类型描述只用来「认识」节点，不用来「裁剪」节点。**
没声明的字段原样保留，认不出的类型也不丢数据 —— 兼容性全靠这两条兜底。

### 16.1 三套标准的分工


| 标准 | 回答什么 | 真相源 | 代码 |
| --- | --- | --- | --- |
| 画布节点 | 有哪些类型、卡片长什么样、能接什么 | `workflows/_spec/node_types.json` | `app/node_spec.py` |
| 插件包 | 怎么装、能拿什么权限、界面放哪 | manifest v2 | `app/plugin_spec.py` / `plugin_v2.py` |
| 工作流参数 | 对外暴露哪些参数、单位怎么统一 | `workflows/_spec/standard_vars.json` | `app/workflow_spec.py` |

插件可声明节点（manifest `nodes`），节点可绑定工作流（`workflow` / `customModel`），
工作流参数走参数契约 —— 同一条链上三层，别各写一套命名。

### 16.2 四类来源与命名空间


| 来源 | 位置 | id 规则 | 生效范围 |
| --- | --- | --- | --- |
| 内置 | `workflows/_spec/node_types.json` | 不含点 | 全局，**不可覆盖** |
| 本机扩展 | `<SIMPLE_HOME>/data/canvas-node-types/*.json` | 必须含点 | 全局 |
| 插件 | 包内 `manifest.json` 的 `nodes` | 以 `<appid>.` 开头 | 随插件启停进出 |
| 文档内嵌 | 画布文件 `nodeTypes` | 任意非内置 id | **仅本进程内存** |

冲突优先级：内置 > 本机扩展 > 插件 > 文档，低优先级冲突进 `problems` 而不是静默覆盖。

### 16.3 红线（新增行为必须守）


- **导入的类型定义不落盘、不执行**：`register_document()` 只写进程内字典，
  要长期生效就让用户装节点包。别人发来的画布不该顺带改变本机能力。
- **不许改 `h3-canvas.js` 去渲染扩展节点**（R3）。补丁层只能在 `.h3-node` 内部做装饰：
  加角标（`canvas-node-standard.js` 的伪元素）、换 `.h3-media` 的内容（`canvas-ext-nodes.js`
  的 `x-render` 分支）。命中框、端口、缩放柄、连线锚点一律沿用基线算出来的，别在补丁里
  另算一套坐标 —— 那会在缩放 / 视图平移后与基线错位。
- **内置 id 是保留字**：扩展包 / 插件 / 文档都覆盖不了，写了直接拒。
- **导出只带非内置类型**：把内置语义写进历史文件，等于把今天的默认值钉死给三年后的用户。
- **`format` 不改名**（R4）：`storyboard-canvas` 与 `infinite-canvas` 两个取值都算契约，
  `version` 才是加法位（v1 → v2 只多了 `nodeTypes`）。
- **三条导出、五条导入必须同口径**：新增一条导出通道就得带 `nodeTypes`，新增一条导入通道
  就得先 `register_document()` 再落盘。漏一条，类型就断在那条路上 —— 画布页的导出按钮
  是由补丁层接管的（`canvas-ext-nodes.js` 的 `buildDoc()`），改了导出文档字段记得两边一起改。

### 16.4 加一种节点类型，走哪条路


| 场景 | 做法 |
| --- | --- |
| 本项目自带的常用节点 | 改 `workflows/_spec/node_types.json`；**基线菜单那五项**（见下）还要在 `h3-canvas.js` 加菜单项与专用创建函数（基线，需两仓库同步，见 §7.1） |
| 本项目自带、但不是那五项的新节点 | 只改 `node_types.json` —— 补丁层会把基线菜单没接的 id 放进「自定义」组（`ON_BASELINE_MENU` 白名单之外），不用碰基线 |
| 本机试作 / 私有节点 | 画布「添加节点 → 上传节点类型…」选一个 JSON（等价于丢文件到 `<SIMPLE_HOME>/data/canvas-node-types/`），刷新即生效 |
| 纯展示节点（笔记 / 说明 / 外部数据） | 同上，声明里不写 `runtime`，用 `x-render` 定画法；目前认 `markdown`（示例 `examples/node-types/markdown.json`） |
| 插件自带节点 | manifest 加 `nodes`，id 用 `<appid>.` 前缀；停用即消失 |
| 只想让对方看懂画布 | 不用做什么：导出自动内嵌类型描述，导入端自动登记 |
| 换台机器 / 发给同事整套自制节点 | 「添加节点 → 导出我的节点类型…」打成一份 json，对方上传同一份包装回 |

基线菜单那五项：`image`（图片生成 / 编辑 / 上传素材）、`minimax`（视频）、`voice`（音频）、
`prompt`（提示词）、`output`（汇总）。它们有专用创建函数与默认模型，不走通用建节点。

### 16.5 接口与用例


```
GET  /api/canvas/node-types            全量目录 + problems
GET  /api/canvas/node-types?ids=a,b    只取这些，missing 报缺口
GET  /api/canvas/node-types/<id>       单个；未定义返回 external 而不是 404
POST /api/canvas/node-types/validate   第三方自查，通过回归一化结果
GET  /api/canvas/node-type-pack        本机扩展目录装了哪些（文件 → 类型）
GET  /api/canvas/node-type-pack/export 把装过的原始声明打成一个包（可再 install）
POST /api/canvas/node-type-pack/install  装一份声明（校验 → 写 data/canvas-node-types/<id>.json）
POST /api/canvas/node-type-pack/register 只登记到内存（导入文件自带类型时用）
DELETE /api/canvas/node-type-pack/<id>   卸载（删文件；内置 id 直接拒）
```

**`x-` 扩展键会一路带到前端**：`validate()` 只挡拼错的正式字段名，`x-` 开头的键原样进目录，
前端才有东西可读。目前约定：`x-render`（`markdown` 认；未实现的取值会在空卡与控制台明说）、
`x-icon`、`x-size`（`[宽,高]`）、`x-sample`（新建时的初始正文）、`x-empty`（空卡那行字）、
`x-menu:false`（不进菜单）、`x-nodekind`（`asset` 才按素材算，缺省看 `kind`）。

**菜单与卡片由补丁层接管**（`canvas-ext-nodes.js`）：基线 `openCreateMenu()` 是写死的六项，
扩展类型它不认。补丁往 `.h3-createmenu` 里追加一组「自定义」+ 上传 + 导出 + 逐项卸载，
并用 `window.__h3` 暴露的 `state / render / openPanel` 建节点；卡片只改 `.h3-media` 的内容，
标题栏、端口、缩放柄仍是基线的，所以连线与拖动行为不变。声明里 `prompt` 之外的字段渲染在
面板正文框上方（`title` 那个键直接写 `node.title`）。节点坞（`canvas-node-dock.js`）接管面板后，
纯展示节点只留提示词框，上传/模板/生成那一行按 `data-ext-type` 收起 —— 判据是 `displayOnly()`
（无 `runtime.driver` 且 `caps` 不含 `generate`），生成型扩展节点不受这条影响。

**纯展示节点不能标 `nodeKind:'asset'`**（2026-11-15 实测回归）：`canvas-node-dock.js` 的
`isAssetCard()` 会把素材卡整块藏起来，而面板又被 `syncPanelTakeover()` 自动收回 —— 节点
既没坞也没面板，正文无处可写。所以建节点时纯展示一律按 `gen` 落地（`isAsset = !displayOnly(decl)
&& …`），dock 里再对 `__extNodes.isPlain(n.type)` 放行一次。改这两处之前先想清楚编辑入口在哪。

用例在 `tests/test_core.py::NodeStandardTests`（10 项：目录、兜底、校验、导出内嵌、
导入登记不落盘、未知类型不丢数据、内置不可覆盖、插件命名空间、装/列/卸 + `x-` 键透传）。

---

## 17. 画布资源模型（resource spec v1）


**标准文本**：`workflows/_spec/RESOURCE_MODEL.md`（权威）；**机器可读**：
`workflows/_spec/resource_model.json`；**代码**：`app/resource_spec.py`。

第 12 节说的是「节点长什么样」，本节说「节点此刻在干什么、产出算什么」。
两者合起来才是完整契约：类型描述里 `resource` 字段指向本节定义的类。

### 17.1 一句话


**模式由输入推导，不落盘。** 有参考图就是编辑，没参考图就是文生图 ——
这句话必须是数据里的规则，不是散在各处的 `if`。

### 17.2 三层


| 层 | 在哪 | 回答什么 |
| --- | --- | --- |
| 基类 `resource` | `resource_model.json` | 有哪些槽位：身份/位置/参数/输入/产物/运行态/来源 |
| 子类 `media` → `image`/`video`/`audio`/`custom` | 同上 | 槽位从**哪个字段**读（images / segments / history） |
| 实例（画布节点） | 画布 JSON | 值本身，字段扁平，不改结构 |

槽位是语义，字段是存储：调用方只认 `versions` / `final` / `refs`，不认
`images` 还是 `segments`。**新加媒体类型只补一行映射，不许在 Python/JS 里
再写一份 `if type == 'video'` 的字段名判断。**

### 17.3 模式规则


```json
{ "id": "edit", "label": "图片编辑", "when": {"refs.images": {"gte": 1}},
  "requires": ["refs.ready.images", "params.prompt"], "needs_model_modes": ["edit"] }
```

- `modes` **有序**，第一个命中的就是当前模式，最后一条 `when:{}` 兜底。
- `when` 只支持字面量与 `{gte|lte|eq|in|exists}`，**故意不支持表达式**（前后端
  各求一次值，表达式必漂）。
- `refs.images` 数**连线**，`refs.ready.images` 数**已有产物**。前者定模式，
  后者定 `requires`：连了个还没出图的上游，模式仍是「编辑 · 等底图」，
  不能退回文生图。
- 缺 `requires` 只报缺口，**不降级换模式**。

### 17.4 冲突不许静默


`refs_ignored`（连了素材但模式不吃）/ `refs_required`（编辑缺底图，error）/
`refs_pending` / `lipsync_needs_audio` / `tool_mode_unsupported`（工具不支持当前模式）。
`error` = 点了也跑不了，`warn` = 能跑但结果可能不是你要的。

改造前 `runImage` 是「选了编辑模型但没底图就 throw」，现在这条判断在资源层，
前端只画角标、执行器只在提交前读同一个结果。

### 17.5 自定义节点（ComfyUI / 外部 API / 插件）


继承 `custom`，只声明两样，**不带可执行代码**：

- `ui`：`sections` 只决定分组与顺序，控件类型来自字段 `type`；真要任意界面用
  `ui.frame = "plugin://<appid>/<page>"` 走插件宿主 iframe。
- `runtime`：`driver` ∈ `comfyui`/`http`/`plugin`，`bind` 把 `params.*` / `refs.*`
  映射到工作流节点输入或请求体，`outputs` 把结果映射回槽位。

`bind` 的键必须以 `params.` 或 `refs.` 开头；缺 `node`/`input`、`outputs` 为空、
`driver` 不认识，**校验期就拒**，不等用户点生成才报。

执行落点（§17.9 详述）：`resource_spec.build_runtime_request()` 做映射，
`POST /api/canvas/resources/compose` 暴露，前端 `canvas-custom-node.js` 渲染参数区
并接管生成按钮；`comfyui` 驱动复用基线的 `waitTask / pickOutputs / uploadToComfy`。

### 17.6 红线


- **`mode` 不写进画布**：换模型、删连线后它就该变。
- **槽位映射写在数据里**，不写进代码。
- **不许留本地副本**：工具清单、面板档位、节点号、请求体拼装，代码里一律不留
  「接口挂了就用内置这份」的兜底。副本的坏处不是多几行，是它会在某天悄悄和真数据
  分叉，然后把错误埋在结果里。拉不到就报错。
- **自定义节点不带脚本**：代码要么在 ComfyUI 工作流里，要么在插件宿主里。
- **不因为资源模型改基线渲染**（R3）：角标走伪元素，等基线开渲染钩子再说。
- **冲突不静默**：宁可多一条 warn，也别让用户以为参考图生效了其实没生效。

### 17.7 接口与用例


```
GET  /api/canvas/resources               类目录（继承已展开）
GET  /api/canvas/resources/ui            面板档位（画幅/清晰度/长边/张数/时长/槽上限/
                                         seed 上限/默认工具/分类/布局预设/接续模板）
GET  /api/canvas/resources/<class>       单个类；未知类 404 + available
POST /api/canvas/resources/resolve       {canvas_id} 或 {nodes, connections}，纯函数
POST /api/canvas/resources/tools         {node_id, canvas_id|nodes} 或 {class, mode}
POST /api/canvas/resources/compose       {class, tool, node, values, refs} 或
                                         {class:"custom", type_id, node, refs} → 请求体
POST /api/canvas/resources/validate      {ui, runtime} 自定义节点自查
```

`ui` 是固定路径，**必须声明在 `{class_id}` 参数路由之前**，否则会被当成
`class_id="ui"` 吃掉报 `bad_class`。

用例在 `tests/test_core.py::ResourceModelTests`（12 项：继承链、有图即编辑、
上游未出图仍算编辑但报缺口、视频三模式、mode 不落盘、工具不匹配、文本上游
不算素材、runtime 契约、ui.frame 限 plugin://、接口连通、节点目录带 resource）。

### 17.8 工具绑定（节点拿什么跑）


模式回答「在干什么」，工具回答「拿什么干」。绑定声明在资源类的 `tools` 段：
`image` 用 `imageModel`、`video` 用 `workflow`（工作流文件名）、`audio` 用
`voiceModel`（实际数据常写在 `workflow`，两个都认）、`custom` 由 `runtime` 决定。

- **三种键都能解析**：目录 id / `aliases` 短名（`krea2` → `img/krea2-t2i`）/
  工作流文件名反查。**没有别名就等于查不到**，资源层会当成 `tool_unknown` 报出来。
- **能力从事实推**：`modes` 声明优先，其次按 `endpoint`（text-to-video）与
  `inputs`（吃不吃图/音频）推，并标 `modes_source`。特化工作流（wf14 对口型）
  才需要显式写 `modes`。
- **错配是 error**：主字段查不到、或工具不支持当前模式 → `error`；
  备选字段（`customModel`，交给插件/应用）查不到只 `warn`。
- **候选清单只有一份，画布不留副本**：`/resources/tools` 按当前模式排好序，前端换工具
  读它。启动时**首帧之前**`await syncImageTools()` 把 `class=image` 的候选灌进
  `IMAGE_MODELS`（原地 `splice`），dock 读同一份（`ndImageModels`）。接口拉不到就
  toast 报错并停下 —— **不退回一份内置副本**：静默回落的代价是用户以为在跑 A，
  实际跑的是过期清单里的 B。
- **参数落点也归声明**：目录条目的 `request` 说 `prompt` 落 `1.text`、`steps` 是常量 8、
  `scale_by` 取节点字段 `hqUpscale`。前端只递 `prompt / width / height / seed / source`
  与 `refs`，由 `/resources/compose` 组装 —— 图片、视频、音频、放大四条执行链
  （`runImage` / `runVideo` / `runVoice` / 放大）都走这一个出口，代码里不再有按
  `model.key` 或工作流文件名分支的请求体拼装。
- **参考素材与基座同样归声明**：`refs` 槽位（`id_base` 顺延新建加载节点、`via` 拆帧、
  `drive` 口型改写、`direct` 写进已有节点、`clear_refs` 预置 null）与 `base_lora`
  落点（UNET/CLIP/LoraLoader/采样器节点号，`match` 正则决定「哪族权重配哪族模型」）
  都写在 `gen_catalog`，`build_request()` 照着装。口型那条 `index: 0` 是合法槽位，
  别再用 `or -1` 把它吃掉。
- **面板档位也不是代码**：画幅、清晰度、长边、张数、时长上下限、参考槽上限、seed 上限、
  默认工具、节点分类、布局预设、接续模板落点全由 `workflows/_spec/canvas_ui.json` 声明，
  `GET /api/canvas/resources/ui` 吐出来，前端启动时注入（`loadUiSpec` / `applyUiSpec`）。
  全屏参数弹层、卡片画幅图标、接续模板因此不会再各写一份常量表。

用例在 `tests/test_core.py::ResourceToolTests`（25 项：别名、工作流反查、能力推导、
声明覆盖、解析结果、错配 error、主/备字段级别、候选排序、接口两种入参、无绑定类型、
组装落点 / 缺参不静默 / 节点字段取值 / compose 接口 / 未声明 request 的 400 /
runnable 过滤 / refs 槽位展开与清槽 / 口型 drive 改写 / 固定模板不写尺寸 /
声音克隆 / 基座 LoRA / UI 规格）与 `HardcodeGateTests`（1 项：审计门禁）。
前端逻辑另有 `node tests/probe_image_tools.js`（从源码切出 `applyImageTools` 与
`buildImageBody` 原样执行，不复制实现）。

**门禁**：`python scripts/hardcode_audit.py --check` 扫 `workflow` / `node_id` /
`model_list` / `py_table` / `endpoint` 五类「本该是数据却写成了代码」的字面量，
基线在 `scripts/hardcode_baseline.json`（当前 0 处），**只减不增**。纯数据文件与
「界面形态」文件用头注释豁免：`# hardcode-audit: data-layer` /
`# hardcode-audit: ui-form`。`HardcodeGateTests` 在单测里跑同一条检查，
接口表或规格挪了位置而代码没跟上，这里会先红。

### 17.9 自定义节点的运行时（点生成之后发生什么）


声明齐了才谈执行。链路是三步，每步只做一件事：

1. **映射**：`resource_spec.build_runtime_request(decl, node, refs)` 按 `runtime.bind`
   把 `params.*`（节点字段，缺省用声明里的 `default`）与 `refs.images[N]`（上游素材）
   填进工作流节点输入或请求体；缺值进 `missing`，不静默丢。
2. **提交**：`comfyui` 驱动 → `canvas-comfy-tasks`（复用基线通道）；`http` → 直接打
   `endpoint`；`plugin` → 只回 `handler`，由插件宿主执行（服务端与画布都不跑别人代码）。
3. **回写**：`outputs[].kind` 决定取哪种产物，图片进版本池 + `finalUrl`，视频/音频写
   `node.url`；产物为空按失败处理 —— 声明说会出图却没出图，是声明或工作流的问题，
   不该给一个「成功但什么都没有」的假象。

前端 `static/js/canvas-custom-node.js`：面板按 `ui.sections` 渲染（`prompt` 交给基线
提示词框，不出现两个输入口），值实时写 `node.params`；生成按钮在捕获阶段接管，
只接管「类型声明里带 `runtime`」的节点，内置节点完全不受影响。
卡片本身仍由基线渲染（R3）。

`refs.images[0]` 这类 `upload: true` 的绑定，执行前先把素材传进 ComfyUI 换成文件名 ——
这是执行细节，不写进声明。

真机验收：用 `examples/custom-node.json` 同结构的临时类型（`runtime.workflow` 指
`workflows/imported/` 里的一条上传工作流）走完整链路出过图，产物落在 `/assets/output/`，
任务号与快照都正常；验收后类型文件与画布均已清理。

### 17.10 卡片说的话必须和资源层一致


**症状（用户截图，2026-11-14）**：一个绑了「Qwen 2.1 单图编辑」、没接底图的图片节点，
卡片写「待编辑 · 需一张底图」，角标却写「文生图 · Qwen 2.1 单图编辑」（红）。
用户问的是「这个没有参考，这个怎么来的」——三处说法两个真相。

**根因**：卡片空态是 `isEditModel(imageModelOf(n)) ? '待编辑 · 需一张底图' : '待生成图片'`，
只按模型类型猜；角标走 `/resources/resolve`。模型能干什么、节点此刻在干什么、缺什么，
是三件事，前端只该复述服务端算出来的那两件。

**现在的分工**：
- `resolvedOf(n)` 读 `window.__nodeStd.resourceOf(n.id)`（补丁层每 600ms 去抖调一次
  `/api/canvas/resources/resolve` 的结果），拿不到就返回 null。
- `imageEmptyHint(n)` 按「能不能跑 → 缺什么 → 下一步做什么」出文案：
  `edit` + 底图就绪 → 「待编辑 · 底图已就绪」；`edit` + 没底图 → 「待编辑 · 需一张底图」；
  `t2i` 且工具只做编辑（`tool_mode_unsupported` + `tool.modes ⊆ {edit,i2i}`）→
  **「先接一张底图 · 该模型只做编辑」**；其它不支持 → 「换一个模型 · 它不支持文生图」。
  最后一条是关键：用户此刻能做的事是接图，不是听人复述「待编辑」。
- 节点标题仍按模型给（「图片编辑 9」是名字，不是状态），**别让名字跟着连线变**。

**顺带修的两个真 bug**：
- **上传参考后宿主卡不重绘**：`canvas-node-dock.js::ingestFor` 只 `renderNodeLocal` 新素材卡，
  宿主的卡片和连线都不动，于是「dock 有 P1、卡上还写着缺底图」。改成连完线调
  `__h3.render()`（内部按 `_html` 比对，没变的卡不写 DOM）再 `__ndWake(3)`。
- **编辑模型的权重根本不存在**：`IMG-Qwen21-edit.json` 的 `model-unet-5` 在 `.env` 里映到
  `qwen_image_2.1_bf16.safetensors`，本机没有这个文件（装的是
  `qwen_image_edit_2511_bf16.safetensors`）。占位符检查全绿，跑到 ComfyUI 才回一句
  `Value not in list`。

### 17.11 模型映射守卫：Value not in list 不该让用户看到


占位符机制只保证「`.env` 配了没有」，管不了「配得对不对」：目录改名、漏子目录、
复制时编码坏成 U+FFFD，都能让检查全绿而在 ComfyUI 那侧失败。

- `app/comfy.py::file_options()`：把 `object_info` 里**所有文件型枚举**（`.safetensors`
  / `.pth` / `.ckpt` / `.gguf` …）的候选并集取出来。不预设「哪个文件该进哪个节点」——
  那是配置要回答的问题，这里只回答「这个名字 ComfyUI 认不认」。
- `workflow_models.ensure_known()`：跟着 `ensure_resolved` 在 `tasks.py::_execute` 里跑，
  列出「哪个值、`.env` 里哪条占位符、最接近的候选」。拉不到 `object_info` 就跳过
  （查不了 ≠ 配错了）。开关是 `SIMPLE_MODEL_GUARD`，**默认关**（见 17.13）；接假
  ComfyUI 的测试也关着。
- `scripts/check_model_map.py`：一次看全部。按「生成目录里有没有工具用它」分级 ——
  目录里的工具缺文件才算挡路（退出码 1），其余只是陈旧条目。
  接错时最典型的一句是 `文件名里混进了 U+FFFD（编码坏了，原字已经丢了）`：
  在 Windows 终端里用重定向写 `.env` 常把非 ASCII 写成这样，**用编辑器的
  「UTF-8 无 BOM」重存**，别无他法（原字已经不在文件里了）。

用例：`tests/test_core.py::ModelMapGuardTests`（17 项，替换 `file_options` 不依赖服务）、
`tests/test_e2e.py::c140_node_empty_hint_and_model_guard`（解析结果 + 前端契约 + 守卫接线）、
`node tests/probe_image_tools.js`（`imageEmptyHint` 六种输入的真实输出）。

### 17.12 模型名兼容四道闸（2026-11-28，`FLUX2-IDEOGRAM4/flux2-vae` 那一轮）

同一条链上「名字不对」有四种成因（映射错、端点表错、分隔符/子目录写法不同、节点自己的
枚举与全局并集不同），一张表管不住，所以按「越靠后越自动」分四层，任何一层单独失效都
不至于让用户看到 `Value not in list`：

| # | 层 | 在哪 | 作用 |
| --- | --- | --- | --- |
| 1 | 端点表不通配本机 | `model_maps.table(..., local=True)` + `channels.is_local_url` | 通配项 `"*"` 只给云机；本机端点只吃精确条目 |
| 2 | 按端点清单对齐写法 | `workflow_models.align_models` → `normalize_to_pool` | 分隔符/子目录层数不同，按该节点该输入的清单反查唯一候选；**默认不做**（17.13） |
| 3 | 提交前拦 | `ensure_resolved` → `ensure_known` → `ensure_nodes` | 报「哪个值、哪条占位符、最接近什么、该改哪」；`ensure_known` 默认关（17.13） |
| 4 | 被拒后自愈一次 | `ComfyValidation` + `comfy.value_repairs` + `workflow_models.apply_repairs`（`tasks._submit_workflow`） | 按对面**当场**列的候选改一次再提，改写进 `model_rewrites`、快照重落 |

- **本机不吃通配的理由**：`"*"` 描述的是「同一镜像 clone 出来的云机」——端点 id 每次
  开机都变，命名不变。本机的模型名就是它自己枚举出来的那一套，套过来只会把 Windows 的
  `A\x.safetensors` 改成 Linux 的 `A/x.safetensors`。判定按**地址**（回环）认，不按
  端点 id 或渠道名——用户会自己登记指向 127.0.0.1 的渠道。
- **自愈只做一次，且只改挑得出唯一候选的条目**：第二次还被拒就把原始报错抛上去；
  目录段也分不出唯一时保持原样（猜错等于静默跑另一个模型，比失败更糟）。
- **并集 ≠ 这个节点认**：`file_options()` 是全节点文件型枚举的并集，同一个文件可能被
  原生节点按 `\` 列、被某个自定义节点按 `/` 列。所以 `ensure_known` / `normalize_to_pool`
  都优先用「该节点该输入」的清单（`workflow_models._accepts`），拿不到节点表才退回并集。
  2026-11-28 的原始故障就是并集放行、`VAELoader` 拒单。
- **同族的另一套权重 ≠ 改名**：`ensure_known` 比「最接近的候选」时会算 `_weights_key`
  （去掉 int8/fp8/bf16/convrot 这类只影响精度的词）。两张名字归到同一个键 = 同一个权重的
  另一种量化，教用户去 `model_maps.json` 配同义名是对的；归到不同键（`…_turbo_int8` 多了
  `turbo`）就是**另一套权重**，蒸馏版的步数/CFG 与原版不同，硬指过去等于用错参数跑它 ——
  这时报错改成「这台执行端没有对应版本」，让用户换配套工作流或上传权重，不再提配同义名
  （2026-11-28 `ep-f466eb90c0` 云端只有 `qwen_image_2.1_turbo_int8_convrot` 实证）。
- 端点表本身在 `data/model_maps.json`（用户资产，不入库），键可以是占位符也可以是本机
  真实文件名，值必须是**该端点** `object_info` 里列出来的那个写法。

用例：`test_endpoint_map_skips_wildcard_for_local_endpoint`、
`test_rejected_name_is_repaired_from_endpoint_own_list`、
`test_submit_carries_candidate_list_for_auto_repair`、
`test_task_retries_once_after_repairing_names`。

### 17.13 以用户工作流原值为准（2026-11-29 拍板，优先级高于 17.11/17.12 的前置拦截）

**提交前不改名、不预判模型名对错。** 用户工作流里写的是什么文件名，就原样提交什么。

为什么推翻 17.11 的默认开：

- 对齐靠的是**我们缓存的节点表**（`comfy.cached_info()`），它可能是另一台机器、另一个
  节点包版本的清单。拿它给用户的工作流改名＝替用户换模型，而且改完还看不出来。
- 预检（`ensure_known`）会在生成前抛一条长报错，把用户指去改 `.env` 的
  `SIMPLE_MODEL_MAP`。用户反馈：这条提示比 ComfyUI 原话更难处理，而且他要的只是
  「按我这份工作流跑」。
- 真错的模型名，ComfyUI 在提交时一定会拒，且**当场带候选清单**（`value_not_in_list`），
  这比任何缓存都准。第 4 道闸（`_submit_workflow`）只按那份清单改**同名文件**一次，
  挑不出唯一就保持原样报错——不换权重、不连环猜。

落地：

- `config.MODEL_GUARD` 默认 `0`；`ensure_known` 与新增的 `workflow_models.align_models`
  都看这个开关，关着时直接原样返回。
- `tasks._execute` 里 `normalize_to_pool` 换成 `align_models`；链路其余不变
  （`ensure_resolved` 仍只管占位符——内置模板非它不可；`ensure_nodes` 仍拦真缺节点）。
- 排查对齐逻辑：`SIMPLE_MODEL_GUARD=1` 临时打开，测完关掉。
- 用例：`AlignModelsTests`（关＝原样；开＝仍能对齐）。

### 17.14 第三方工作流走通用面，不按内置模板的名字办事（2026-11-29 审计）

用户导入的是**别人的工作流**：节点类、保存节点、提示词输入名、导出格式都可能不是我们
内置模板那一套。这一轮把「只有自家模板才成立」的写法逐条改成按节点表/名字关键词判定：

- **保存节点名单只有一份**（`workflow_probe.SAVE_NODE_TYPES`，`comfy.save_nodes` 引用它）。
  以前两处各写一份：`SaveWEBM` / `SaveAnimatedWEBP` / `DecodeAndSaveVideo` /
  `easy imageSave` 在保存名单里、却不在产物映射里 —— 导入这类模板后 `outputs` 判空，
  目录把视频模型标成图片（画布视频节点上选不到）。`output_kind_of` 现在按
  「名单 + 名字关键词」定类型（动图 webp/png 仍归图片），名单外保留前缀兜底。
- **提示词别名补全**：`positive_prompt` / `negative_prompt`（WanVideo 系）。`negative_prompt`
  早就在 `strong_aliases` 里、却不在 `aliases` 里 —— `match_var` 先查 aliases，等于永不命中。
  另外正负提示词接到**同一个文本节点**时（Flux / 单文本模板），`decide_fields` 合并
  `scan_nodes` 的字典推导会让 `negative_prompt` 覆盖 `prompt`，正向槽整条消失；现在
  正向优先占键、负向退让。
- **UI 格式自带控件名就不看节点表**：`widgets_values_named` / 具名 `widgets_values` /
  `inputs[].widget` 任一存在即视为可解析。以前这三个都不算，`class_type` 不在
  `object_info` 就判「缺定义」—— 新版前端导出的图在 ComfyUI 没开时也导不进来。
- **缺控件名的两种原因分开说**：节点表是空 → 没连上 ComfyUI；表在但没这个类 →
  本机没装该自定义节点。以前一律「离线时无法对齐，请联网后重试」，在线缺节点的用户
  会照着反复重试。
- **子图（`definitions.subgraphs`）明确拒绝**，不静默转成 `class_type=UUID` 的坏图；
  话术给出两条出路（API 格式导出 / 先解组）。API 导出夹带 `definitions`/`extra` 等
  顶层元数据时仍按 API 格式认，并 `strip_meta` 后再走后续流程（无元数据时返回原对象，
  保持「干净 API 图原样透传」）。

已知限制（未做，遇到时按这个口径回答）：子图不展开；老版 UI 导出（无控件名）首次导入
需要 ComfyUI 在线一次；`custom_quota` 仍是 2、`steps/cfg/denoise` 仍默认固定（要放开走
「参数映射」）；画布参考视频通道写死 `LoadVideo` + `GetVideoComponents`；单文件 8 MB。

### 17.14 第三方导入的图原样直通：不裁节点，素材改在原链上（2026-11-29 拍板）

「直接用 ComfyUI 工作流 API」这件事**协议层早就做了**：提交就是 ComfyUI 原生的
`POST /prompt {prompt: <api 图>, client_id, partial_execution_targets}`，没有任何私有封装；
导入侧也早就认 API 格式（`is_api_format` 命中即原样透传，不做 UI→API 转换）。所以
「兼容性差」的根因不在格式，在**组图层动过别人的图**。

按目录分流（`workflows.build_workflow` 里 `imported = workflow_name.startswith("imported/")`；
`import_workflow` 只往 `imported/` 写，内置模板在 `canvas/`）：

| 步骤 | 自家模板（`canvas/`） | 第三方导入（`imported/`） |
|---|---|---|
| `prune_unprovided`（摘没传的素材槽；`_detach_slot_chain` 沿唯一使用者一路删节点） | 做 | **不做** |
| `prune_defaults`（摘仍等于契约占位值的槽） | 做 | **不做** —— 那里的默认素材是作者的设计，不是占位符 |
| `_reuse_loader` 找不到直连 loader 时 | 另插 9000 号 loader，原链变孤儿 | **沿唯一上游回溯 ≤4 层**，改原链 `LoadImage` 的文件名 |
| 值写回 / `enforce_locked` / `repair_media_loaders` | 做 | 做（只改值，属修复不属裁剪） |

代价与配套：不裁剪意味着「本次没填的素材槽会按模板原值一起提交」。这在自家模板里是
事故（H3-02 大圣事件），在别人的图里是原意。所以 `meta["spec"]` 记
`passthrough` / `kept_default_slots` / `kept_default_count`，`tasks._execute` 提交前发一条
任务事件把槽名念出来，不让用户对着结果猜。

回溯只认「每层唯一被引用」，碰到汇聚点立刻停，与 `_detach_slot_chain` 同一条规矩。
用例：`ImportedPassthroughTests`（导入不删节点 / 改原链 loader / 内置模板行为不变）。

### 17.15 与 ComfyUI 编辑器互通：双向格式 + 写进它的工作流列表（2026-11-29）

目标：平台的工作流能在 ComfyUI 里打开改，ComfyUI 的工作流能进平台跑，改完能取回。

**协议层不用造东西**。提交本来就是 `POST /prompt`，导入侧也认 API 格式。缺的是「编辑器
格式」那一半：ComfyUI 前端保存的是 `{"nodes":[...],"links":[...]}`，和 API 图的字段几乎
不重叠，删字段转不过去 —— 必须按 `object_info` 重新推。所以新增三个模块：

| 模块 | 职责 |
|---|---|
| `app/workflow_to_ui.py` | API 图 → 编辑器保存格式（v0.4）。控点顺序、控件数组、输出槽、自动布局 |
| `app/comfy_userdata.py` | 读写 ComfyUI 的 `/api/userdata/workflows`（编辑器工作流列表背后那份） |
| `app/workflow_bridge.py` | 导出 / 状态 / 取回三个动作 + `data/comfy_bridge.json` 记指纹 |

**为什么不写磁盘路径**：ComfyUI 桌面版、便携版、`--user-directory` 改过的实例，用户目录
各不相同；`/api/userdata` 是编辑器自己用的通道，写进去下一秒就出现在它的列表里。

**反推格式的四条硬规矩**（对着一份真实 UI 导出核过，`WorkflowToUITests` 锁住）：

1. `inputs` 数组**只放连线输入**，控件不进数组（进去前端会多画一个连线孔）。
2. `widgets_values` 顺序 = required → optional；`seed` / `noise_seed` 后面**多占一格**
   `control_after_generate`，漏掉它 steps/cfg 全部左移。
3. 判「是不是控件」**只看值，不看类型**：API 里连线一定是 `["7", 0]` 形状，标量就是控件。
   按类型表认会漏掉新版动态下拉（`COMFY_DYNAMICCOMBO_V3`）和 `input_order` 漏项的节点
   （`VHS_VideoCombine` 的 pix_fmt / crf）。
4. `properties["Node name for S&R"]` 必须等于 `type`，否则前端搜索替换失效。

**回读侧的一处补丁**（`workflow_ui._widget_values`）：具名控件里定义表没覆盖的键要保留，
否则「导进来一次、导出去一次，参数少一半」——`VHS` 的 pix_fmt/crf、点分参数
`selection.tau` 都是这么丢的。`control_after_generate` 反过来要排除，它不是节点输入。

**同步的身份**：`imported/` 的工作流原地覆盖（同 model_id、同 slug）；`canvas/` 是随版本
分发的只读模板，改完取回时**新建**一条导入（标题加「（ComfyUI 改）」）——覆盖它等于下次
升级就把改动冲掉。状态文件记内容指纹不记时间：在 ComfyUI 里点开顺手 Ctrl+S 很常见，
按 mtime 会一直提示「有新改动」。

**已知边界**：子图不展开；ComfyUI 前端没有稳定的「按名字打开某个工作流」深链，`editor_url`
只给根地址，靠列表里唯一的 `LTV_` 前缀文件名让人找到；`bgcolor`/`color` 等纯样式字段不写
（前端有默认值）。

## 18. 任务、并发与流水线

### 18.1 生成并发：模式与数量都能在运行期改

- 契约只有两件：`mode ∈ {serial, parallel}`、`limit ∈ 1..32`，落 `data/gen_concurrency.json`
  （tmp + `os.replace`）。**`serial` 恒等于 1 条**，不让两套表达同时存在。
- 闸门用 `threading.Condition` 自己实现（`Gate`），**不用 `Semaphore`**：后者容量固定，想改只能
  新建，而新建会丢掉「现在有几条在跑」，计数立刻漂。`set_limit` 只改字段 + `notify_all`。
- **降上限不砍在跑的**：4 调到 1，已跑的 4 条跑完为止，之后只放 1 条。强断正在吃显存的任务
  只会换来几个更难查的半成品。
- **切模式不忘数字**：串行时 `limit` 落 1，`last_parallel_limit` 留住用户心里那个数；
  只发 `{mode:'parallel'}` 的请求会恢复成它 —— 前端少传一个字段不该让数字丢。
- **总闸套分闸**：`_run` 先 `_acquire_gate`（全局），再 `exec_pool.acquire_for`（选端点 +
  每台上限）；释放先还端点位、再还总闸。旧的「有池走池、没池走闸」二选一已拿掉 ——
  配了执行池就对全局闸门免疫，是「串行悄悄失效」的真因。
- 控件长在 **`exec-pool.js` 组件里**（「生成并发」一行：串行/并发 + 数量 + 在跑 `x/y` · 排队 `n`），
  所以设置里的 ComfyUI 栏与 `/channels` 两处挂载都有。**单执行端却开多条时直接写明「会一起 OOM」**
  —— 把这层代价藏起来，用户只会在两条一起失败时怀疑软件坏了。
- `tasks.gate_stats()` 保留旧键（`limit/running/waiting/retry`），新增
  `mode / mode_label / last_parallel_limit / max_limit`；老部署首读沿用 `.env` 的
  `COMFY_CONCURRENCY`（>1 自动落 `parallel`），升级不会把用户调过的值改回 1。

### 18.2 流水线：状态机在后端，落节点在前端

- 生成任务本来就在后端跑（`tasks.py` 队列 + 18.1 的闸门），前端只是「点按钮 + 组装请求体」。
  真正要切的是**谁决策下一步、谁记着跑到哪**。
- **状态机必须在后端**：剧本成片十几分钟，用户必然切走窗口，前端一跑轮询和上下文一起消失。
  纯后端也不行：节点树是前端内存对象（`window.__h3.state`），后端只持有磁盘副本，直接写会覆盖
  没保存的改动。切分点是**「落节点」**：编排与生成在后端，建节点由前端 apply。
- **单步与整跑是同一套逻辑**（`app/pipeline_runs.py`）：一次执行 = 「从这里跑到那里」。
  整跑 = 起 0 终不设 / 跑一段 = 起 i 终 j / 只跑一步 = 起 i 终 i。多写一个 `run_one` 分支，
  两边的停止条件迟早长歪。
- `resume()` **必须清 `stop_after`** —— 那是上一次指令的边界，不是 run 的属性；不清的话
  「只跑一步 → 继续」会走一步又停一次，看起来像卡死。
- 状态分两层，别混：`step.status` 只说执行到哪（pending/running/done/failed/skipped/stale），
  `step.waiting` 只说在等谁（空 / params / result）。把「等确认」塞进 status，前端就分不清
  「还没跑」和「跑完了等你点头」。
- 确认点**两个方向都要**：`before`（还没花钱先确认参数）与 `after`（已经出了东西确认要不要留），
  内部存两个布尔，`when` 只是简写；闸的形状与 `ui.ask` 的分组一致（复用
  `MAX_ASK_GROUPS/OPTIONS`），前端一套渲染器。
- **stale 的语义**：重跑第 i 步，第 i+1.. 里已 done 的标 stale，没跑过（pending）的不标；
  stale 不自动重跑，停在 `awaiting` 等人表态（`keep` 沿用 / `rerun` 重跑）。
- 三个「界面说在跑、其实死了」的坑：`confirm(auto_resume=False)` 曾把状态置 `running` 却不启线程
  （现在不继续就置 `paused`）；服务重启后 `running` 的 run 没有线程，`recover_interrupted()` 在
  `main.py` 启动时收尾成 `failed` + 「服务重启，执行中断」；线程里的异常必须自己兜住并落盘成
  `failed`，炸出去就是 `running` 卡死，比失败更难查。

### 18.3 媒体操作只有一份实现

- 旋转 / 翻转 / 裁剪 / 截帧 / 插帧 / 放大六类能力只在 `__mt`（`canvas-media-tools.js`）与
  `h3-canvas` 实现一份，`canvas-agent.js::runTool` 只做参数校验与转发。产物一律 = 新派生节点
  + 连线，**原素材一个字节不动**（R2）。
- **插帧自 2026-11-29 起没有 UI 入口**（用户：「视频两个插帧不要了」）：右键
  （`canvas-img-context.js::appendVideoTools`）与 dock 的 `VIDEO_ITEMS` 同时撤掉 ×2 / ×3，
  `interpolate()` 实现与 `media.interpolate` 仍保留给 MCP/助手，别从界面把入口加回来。
- `media.op`（`rot-l/rot-r/flip-h/flip-v`，仅图片）、`media.crop`（`rect{x,y,w,h}`，坐标换算收敛进
  `__mt.bakeImage` 的 `ops.rect`，裁剪工坊与 agent 共用同一烘焙入口）、`media.frame`
  （`first/last/time`，time 必带 seconds，仅视频）、`media.interpolate`（multiplier 只认 2/3，
  **越界落 2，不是夹到 3**）、`media.upscale`（scale 只认 2/3，越界落 2）。
- **放大只有一个活条目** `builtin/upscale-vosr2-seedvr2`：目标长边 = 原长边 × 倍数
  （`fetchImageSize` 量原图），64 步长取整夹 1024–8192。`up/vosr2-*` / `up/seedvr2-image` 已随模板
  占位化删除，不许再被引用。
- **出图链路里没有放大这一步**（2026-11-29 用户：「去掉默认放大开关，一律不自己放大」）：
  `runImage` 出图就是成品，跑片快照也不记倍数。演变史：2026-11-28 先把「文生图默认开、编辑
  默认关」的隐式默认收成「节点显式写 `n.upscale === true` 才跑」，同一天又把这颗开关收进右键
  「图片基础操作」；11-29 连开关一起撤掉 —— 起因是漏网的旧画布还挂着 `upscale: true`，又把上一轮的
  放大产物当底图接回来，每轮再 ×2：3072×1728 的出图放到 6144×3456，编辑端顶到 4096 上限、成片
  8192，16GB 卡必 OOM。
- **放大只剩一条手动入口**：右键「图片基础操作 → 放大图片…」（`upscalePick`）。用户当场看着图点
  才跑。旧画布上残留的 `n.upscale` / `n.upscaleScale` **不迁移、不清理、也没有代码再读**（R2）。
  `NoAutoUpscaleTests` 锁这两条。
- **这条入口背后用哪个应用归「画布工具」配置**（§18.4）：2026-11-29 起菜单不再写死
  `builtin/upscale-vosr2-seedvr2` —— 档位（2K/4K/6K 与快档）× 应用都从绑定读，提交走
  `__toolLinks.run` → `/api/gen/tasks`（model_id + refs），与蒙版工作室同一条通道。
  `composeUpscaleBody` / `submitVosr2` 只留给 agent 通道（`media.upscale`）。
- **视频放大出厂没有工具，但可以绑**：`video.upscale` 槽位出厂 `default` 为空 → 视频右键里
  **不出现**这条（不给假入口）；用户在「设置 → 画布工具」绑了自己的视频放大应用之后才出现，
  跑通了就落新视频节点。没绑时 `media.upscale` 对视频节点仍如实报错。
- 提交后必须后台启动 `finishVosr2` 收尾（等任务 → 落新节点 → 清 pending，`localStorage` 兜底、
  刷新由 `resumeVosr2Pending` 接回）—— 没有这一步，agent 提交的任务 succeeded 后产物永远不落画布。

### 18.4 工具联动：入口 → 应用，看得见也换得掉

2026-11-29 用户原话：「这种界面是联动的配置，比如放大，关联工作流或 AI 应用，需要有地方配置，
要不然用户也懵，同时用户可以换为自己的，图片高清或视频高清工具关联配置」。

以前右键「放大图片…」「局部重绘…」背后调哪条模板写死在前端代码里：用户既看不见跑的是谁，
导入自己的放大工作流之后画布也不认。现在拆成三层：

- **清单只有一处**：`workflows/_spec/tool_links.json`（`schema: tool-links/v1`）。
  一个槽位一行：`id / label / entry（画布上在哪儿点）/ accept / kinds / needs / default / tiers`。
  加一个工具入口只改这里，代码不动。槽位现状：
  `image.upscale.fast`、`image.upscale`、`video.upscale`、`image.inpaint`、`image.remove`、
  `image.outpaint`。
- **用户覆盖**：`<数据目录>/tool_links.json`（`config.TOOL_LINKS_FILE`，只存被改过的那几条）。
  选回出厂那条 = **删键**，不是写个一样的值；想关掉某条入口 = 写空串（`video.upscale` 出厂就是这样）。
- **候选不另抄名单**：`app/tool_links.py::options()` 直接问目录 —— kind 在槽位 `kinds` 里、
  且真的声明了对应输入槽（`inputs.videos.slots` → 能力画像 `capabilities.roles.video` →
  只有 max 时的兜底）的应用才列出来。当前绑定即使被隐藏/不再满足，也会出现在候选里并标
  `unavailable`（不然下拉框里空着一个值，用户不知道现在指的是谁）。
- **API**：`GET /api/tool-links`（全部槽位 + 当前绑定 + 候选 + 运行配方）、
  `POST /api/tool-links {slot, app}`（`app: ""` = 关掉这条入口）。校验如实拒绝：应用不存在、
  停用、kind 不匹配、没有对应输入槽都是 400，并说清原因。
- **运行配方由后端给**：`ref_slot`（素材落哪个槽，优先契约 `roles.source`）、`tiers`
  （只有应用真声明了 `tiers.param` 才给，例如 VOSR2 的 `c_long_side`，否则不问、也不传 ——
  执行器对未知参数是 400 不是忽略）。
- **前端三处读同一份绑定**：`static/js/tool-links.js`（客户端：`load/get/run`）、
  `canvas-img-context.js`（放大档位与右键说明）、`canvas-mask-studio.js`（三个模式只留槽位 id）、
  `canvas-media-tools.js`（视频菜单按绑定追加「高清放大」）。运行时**不许再出现应用 id 字面量**。
- **配置入口**：设置 →「画布工具」（`settings-modal.js` 的 `tools` 栏）。每条入口一行，
  下拉直接换、一键恢复默认，并写明「现在跑哪个应用」「出图前会问哪几档长边」。
  `ToolLinksTests` 锁清单唯一性、覆盖落盘/复位、校验、档位只在参数声明时出现。

## 19. AI 助手

### 19.1 全局助手：能停、能换人、出错说人话

- **停止键**：`AbortController` 早就建了，但全文件没有一处 `abort()` —— 上游 120s 才超时，这段时间
  发送键是禁用的，用户唯一能做的就是等。现在忙时发送键旁出现红色「停止」。
- **标记必须写在 abort 之前**：Chrome 里中断一个正在读的 SSE，`reader.read()` 常常是
  **正常 resolve 成 `{done:true}`** 而不是 reject `AbortError` —— 只靠 catch 判 `AbortError`，
  界面会没有任何「已停止」痕迹、消息被当成正常跑完。先落 `last.stopped = true` 再 abort。
- `finish()` 里 `if (msg.stopped) return;` —— 喊停之后不许再回喂执行剩下的工具步骤
  （用户叫停还去改画布，是最不该有的「听话不及时」）。
- **换助手**：`.ga-agentbar` 一个下拉，选项来自 `/api/agents/state` 的 `agents` 并标出各自
  `model_options` 条数；只有一个助手时 `disabled` 但仍显示名字。切换 =
  `POST /api/agents/bind {canvas_id, agent_id}` → 清 `messages/threads` → `applyModels()`
  （模型是上一个助手的偏好，换人退回「自动」）→ `loadThreads(true)`。
  **失败必须回滚** `state.agentId` + 重画下拉 —— 否则界面说 A、请求发 B。
- 面板显示的助手与请求实际发的必须是同一个：全局面板发消息要**点名面板里那个助手**
  （不带就会用服务端默认，表现是 400 `supported API model names are …`，见 §13.7）。

### 19.2 技能自动调用：skill 从「配方文本」升级为可执行工具

**做法**（`app/skill_executor.py`）：把两套技能统一成可执行单元，作为工具下发给模型，
Agent 在对话中**自动决定调用哪个技能**，服务端执行后把结果回喂模型继续作答。

- **三层来源**：内置 4 个（`image-gen` / `video-gen` / `canvas-read` / `prompt-expand`）+
  `agent_pipelines` 技能库（含从外部 SKILL.md 导入的；`auto=true` 的才自动下发）。
- **工具名安全化**：OpenAI function.name 只收 `[A-Za-z0-9_]`，技能 id 是
  `skill.image-gen` 这种点号形状 → 下发时转成 `skill_image_gen`，执行前用
  `resolve()` 映射回内部 id（`describe()` / `resolve()` 成对，别单边改）。
- **prompt 类技能返回 guidance 而不是再调一次模型**：一次工具调用把完整配方
  （最长 `MAX_PROMPT`）作为工具结果交给主模型，由主模型按配方产出；不在执行器里
  嵌套 `chat_stream`（会递归触发工具循环、延迟翻倍）。
- **生成类技能直接提交任务**：`image-gen` / `video-gen` 走 `tasks.submit`，返回 task_id；
  `canvas-read` 直接读 `canvas_store`。缺参一律抛 `SkillError`，由路由转 400 /
  框架回喂错误，不静默。
- **两条入口**：聊天里走原生 function calling（`native_tools()` 合并
  `canvas_tools + server_tools + skill_executor.describe()`）；文本协议回退里
  `agent_protocol.tool_call_of` 放行 `skill.` / `skill_` 前缀（不存在的名字由
  `resolve()` 在执行时报「没有这个技能」）。前端非对话场景可直调
  `POST /api/agents/skill-call`，前端不改也能用。
- **导入外部技能包**：`scripts/import_skill_packages.py --library <根目录> [--only id1,id2] [--auto id1] [--apply]`，
  解析 SKILL.md frontmatter 后写进 `agent_pipelines`。`--auto` 里的技能标记 `auto=true`
  （进模型工具清单，调用时整段返回配方）；其余只以「名字 + 一句说明」进 `context_doc`，
  正文等用户点名（`routes_agent._with_named_skills`）或模型调用技能工具时再加载。
  **别全量导入**：个人技能库动辄数百个 SKILL.md；即便只列名字，几百行也会挤占上下文。
  库根目录必须由参数传入（R14：仓库里不许出现个人绝对路径）。
- **`context_doc` 的取舍**：只有「挂到流程步骤上的技能」保留正文（截 `SKILL_IN_CONTEXT` =
  700 字）；`auto` 与未挂载技能只列名字 + 说明。早期版本把未挂载技能正文也整段塞进系统提示，
  技能一多上下文线性膨胀（`test_agent_pipelines` 用「只列名字」锁住这条）。
- **查看清单**：`GET /api/agents/skills` 返回全部可选技能与 `auto` / `capability` / `source`，
  支持 `q`（按 id/名字/说明过滤）与 `limit`；前端据此展示「助手可用技能」。
- **前端挂载选择器**（`canvas-agent.js` 补丁层）：输入区「⚡ 技能」按钮开浮层，搜索 +
  勾选（上限 `MAX_PIN = 3`，与后端 `wanted[:3]` 对齐），挂载的技能 chip 显示在输入框上方、
  用户气泡顶部。发送时 `payload.skills` 带注册表 id（`skill.pipe-xxx`），
  `_with_named_skills` 按 id 注入完整配方（标签「用户挂载」），文本点名走「用户点名」标签，
  两条路径按 id 去重。**挂载持续附着**直到用户点 × 移除：技能是「本轮起的工作模式」，
  不是「一次性标签」。选择器与 @ 引用浮层互斥（同锚一处，同时开会互相盖住）。
- 用例：`tests/test_skill_executor.py`（注册表 / 函数名安全化 / guidance 语义 /
  文本协议 / native_tools 合并 / skills 列表接口 / 点名注入 / 挂载 id 注入）、
  `tests/test_agent_pipelines.py`（未挂载技能只列名字）、
  `tests/test_e2e.py::c269_agent_skill_picker_wired_end_to_end`（前端接线 ↔ 后端契约对齐）。

## 20. 桌面壳（Tauri）


### 20.1 窗口大小：档位由用户定，默认只生效一次

- 三个来源，只改一个没用：首窗写死 `inner_size`、`window-state.json` 记住上次拖出来的尺寸、
  用户选的档位。开窗优先级：
  `window-prefs.json`（用户选的档）→ **`window-default.stamp` 不存在则按 1280×800 开一次并写标记**
  → `window-state.json` → `fit_to_monitor()`。
- `window-default.stamp` 与 `window-prefs.json` **同目录**（`app_config_dir`），不新开配置路径；
  `window_size::save()` 里顺手打标记（用户选过档 = 旧 window-state 不再代表他想要的大小）。
- 常量 `DEFAULT_W/DEFAULT_H` 与 `lib.rs` 的 `.inner_size(1280.0, 800.0)` 必须同值
  （`test_default_applies_once_for_old_window_state` 校）。
- 三层缺一层就是「点了没反应」或「下次不生效」：页面（`settings-modal.js` 的 `windowSizeHtml`
  /`loadWinSize`/`applyWinSize`，无壳时整块 `hidden`，不给假入口）+ 桥
  （`desktop-bridge.js::windowSize`，参数包成 `req`）+ 壳（`src-tauri/src/window_size.rs`）。
  `desktop/capabilities.json` 要同步登记 `windowSize`（`tauriCommand` / `returns` / `webFallback`），
  别只改 Rust 两处。档位与三套比例的实际尺寸表在 `docs/DESKTOP.md` 第五节。

### 20.2 重打包：`app/` 或 `static/` 改过就不许 `--skip-backend`

- `build_winexe.py` 的 `--skip-backend` 会直接复用 `desktop/src-tauri/resources/backend` 里**上一份**
  冻结产物。0.2.32 / 0.2.33 都是「只重打壳」发出去的，装完仍是 0.2.31 的后端，后端修复一条都没进包。
- 判据只有一个：**`resources/backend/yunhai-canvas-backend.exe` 的 mtime 早于修复提交时间**
  就说明没带后端。别用安装包时间戳判断 —— NSIS 每打一次都是新的。
- 顺序：升 `app/__init__.py` 版本 → 完整四步打包 → 冻结后端冒烟（临时 `SIMPLE_HOME` + 独立端口
  起 exe，真发一次请求）→ `dist_check.py --write --upload`。
- 升级不许改安装路径与配置路径：`window-prefs.json` / `window-default.stamp` / 数据目录都按
  同一个 `%APPDATA%\com.yunhai.canvas\` 与 `YunHaiCanvasData` 认，卸载器只删用户勾了的那部分。

### 20.3 改窗口不许在 IPC 线程直接调窗口 API

- 症状是「程序崩溃」，实际是 **UI 线程被卡死**被判无响应（事件日志只有
  `WER 1001 AppHangTransient`，没有 `Application Error 1000/1002`）。
- 根因：tao 在非主线程执行 `set_size` / `center` 时会 post 消息**并同步等待**主线程处理；
  Tauri 的同步命令跑在 IPC 线程，主线程此刻还在 WebView2 的点击回调栈里 → 两边互等。
- 规矩：**窗口操作一律 `run_on_main_thread` 派发，命令侧用 async**。同步命令里直接调窗口 API
  就是冻结复现器。

### 20.4 壳里点外链没反应：壳侧统一接管 `on_new_window`

- 不是浏览器关联问题（`UrlAssociations\UserChoice` 正常）。真因在 wry 的 WebView2 后端：
  `NewWindowRequested` 没设处理器时 `args.SetHandled(true)` —— **请求被直接吞掉**，
  既不弹窗也不转系统浏览器。于是 `static/js` 里 20 余处 `<a target="_blank">` 与
  `window.open` 在桌面版全是死链接，浏览器里却一切正常。
- 修法是**壳侧统一接管**（挂 `on_new_window` → `open_external` 走系统默认浏览器），
  不是「每个页面各自调桥接」—— 后者要改二十多处，漏一处就再犯一次。
- 新增外链不许另开一套：页面里照常写 `target="_blank"` 即可。
- 用户视角的说法（点外链走系统浏览器、应用内页面当前窗打开）写在 `docs/DESKTOP.md` 第六节，
  改行为时两边一起改。

## 20.5 版本更新与公告服务（hub，oneops.top/hub）

### 20.5.1 两端架构：发布在 `tingyin-admin`，消费在画布

- **服务端是独立仓库** `git@github.com:getway/tingyin-admin.git`
  （本地 `Desktop/gitcode2/tingyin-admin`），FastAPI 单进程 + sqlite 单文件，
  部署在 oneops.top（`/opt/tingyin-admin`，systemd `tingyin-admin`，nginx `location /hub`
  → 127.0.0.1:3202）。**改服务端去那个仓库改**，这个仓库只有客户端消费侧。
- 公开接口（无鉴权，给所有客户端）：`/hub/v1/latest?current=X.Y.Z`（版本检查，
  形状兼容 `app/update_check.py::normalize()`）、`/hub/v1/notices`（生效中的公告）、
  `/hub/dl/<版本>`（302 到安装包直链）、`/hub/healthz`。
- 管理后台 `https://oneops.top/hub/admin`：白名单外的来源一律 404（含页面壳），
  密码 + TOTP 两段登录 + CSRF + 限流锁定。发布 = 后台上传安装包（自动算 sha256/size、
  只留最新 3 版）；公告 = 级别 info/warn/critical + 时间窗 + 置顶。
- 客户端三个消费口，全部走本地后端代理，前端不直连公网：
  `/api/update`（`app/update_check.py`，缓存 6h/失败 5min）、`/api/notices`
  （`app/notices.py`，缓存 10min，**失败静默返回空列表**——公告是装饰性信息，
  拉不到不许在侧栏挂红色报错）、`/api/dist`（网盘兜底，见 §9 的 distribution）。
- 前端入口只在 `static/js/side-dist.js` 一处：先问 `/api/update`，`available` 时
  亮橙色「新版本 vX.Y.Z」直链安装包；hub 没接住才回落「网盘下载」；公告是版本行
  旁一枚小圆点（critical 红色），点击 alert 正文。两条腿都失败时侧栏安静如常。
- 更新源地址在 `app/config.py`：`UPDATE_URL` / `HUB_NOTICES_URL`（两个独立变量，
  **不从 URL 推导公告地址**——换自建源的人可能只要更新不要公告）。
- 发版流程不变（§20.2 打包 → `dist_check.py --write --upload` 上传夸克），
  **新增最后一步**：把同一份 `-setup.exe` 在 hub 后台上传一次（或
  `curl -F file=@... https://oneops.top/hub/admin/api/releases/upload`）。
  网盘与 hub 是两条并行货架，hub 快（服务器直链）、网盘稳（历史版本全量）。
- 强制更新语义：后台给版本设 `min_supported` 时，低于它的客户端会收到
  `force=true`；客户端本地**不重算** force（`update_check.py` 有注释），判定权在服务端。

## 21. 代码地图


| 路径 | 作用 |
| --- | --- |
| `app/main.py` | 装配、静态缓存、页面、剪贴板、未实现接口的 501、状态（只做编排） |
| `app/routes_canvas.py` | 画布 CRUD / 回收站 / 命名版本 / 导入导出 / 全量 zip / 节点追加 |
| `app/routes_media.py` | 素材访问（Range）/ `/api/view` / 缩略图 / 尺寸 / 上传 |
| `app/routes_imports.py` | 导入任务：提交、进度、列表、删记录 |
| `app/routes_assets.py` | 资产库：列表 / 分面 / 详情 / 编辑 / 回收站 / `POST /api/hooks/capture` |
| `app/routes_gen.py` | 生成：`/api/gen/*`、旧契约 `/api/canvas-comfy-tasks`、工作流列表与 spec、快照 |
| `app/gen_api.py` | 提交编排（两种格式 → 同一任务），不碰 HTTP |
| `app/gen_catalog.py` | provider / 模型 / 参数声明（三层来源合并） |
| `app/comfy.py` | ComfyUI 执行端的 HTTP 客户端（上传、提交、轮询、取产物） |
| `app/comfy_result.py` | ComfyUI 结果判定（pending/failed/unavailable…）与产物路径清洗（见 §26，原 4.17） |
| `app/tasks.py` / `app/tasks_external.py` / `app/tasks_provider.py` / `app/task_outputs.py` | 任务表、外部 REST / 模型接入（协议 v2）两条执行器、产物落盘 |
| `app/snapshots.py` | 跑片快照：可复现记录、指纹、重跑 |
| `app/workflows.py` / `workflow_*.py` | 模板读取、三层 spec、变量与自定义参数、模型占位符、契约反推 |
| `app/inline_compose.py` | 节点自带内嵌工作流、目录里又没有这份模板时，按**图自己的连线**组装入参（素材→加载节点、提示词→文本节点、种子、时长；宽高写死列进 `baked`，见 §12 开头那条） |
| `app/workflow_health.py` / `health_advice.py` | 工作流可用性体检：逐项核节点/模型/必填/占位符，产出报告与「复制给 AI」的修复说明（§12.4）；文案单独放 `health_advice.py` |
| `app/workflow_ui.py` | ComfyUI UI 格式（nodes/links）→ API 格式；变量对/旁路/Reroute 穿透 |
| `app/workflow_import.py` | 导入一条工作流成模型：命名、落盘、反推契约、登记 `gen_catalog`、撤下 |
| `app/canvas_store.py` | 画布 JSON：原子写、备份（30 份）、回收站（30 天）、命名版本、409、导入导出 |
| `app/node_spec.py` + `workflows/_spec/node_types.json` | 画布节点类型标准：目录、校验、注册表、导出内嵌、导入登记（见第 12 节） |
| `app/media.py` / `transfer.py` / `imports.py` / `clipboard_store.py` | 素材解析、全量 zip、导入任务、剪贴板副本 |
| `app/assets.py` / `asset_db.py` / `asset_query.py` / `asset_taxonomy.py` | 资产库门面、索引、查询、类目 |
| `app/config.py` / `sysenv.py` / `procutil.py` / `diag.py` | 配置与路径、跨平台、进程端口、降级记录 |
| `app/asset_version.py` | 静态资源版本戳：读 `static/` 最新 mtime，出 HTML 时统一注入 `?v=` 与 `__ASSET_V__`（见 §8.1） |
| `app/provider_store.py` / `secrets_store.py` | 厂商三张表（连接 / 模型 / 凭据引用）与密钥仓库（见 §13.4） |
| `app/model_protocol.py` / `provider_policies.py` / `http_guard.py` | 协议 v2 校验与执行、接线策略表、对外 HTTP 八条防坑 |
| `app/update_check.py` / `routes_update.py` | 版本更新检查（只查不装）、`/api/comfy/free` 显存释放（见 §26，原 4.17） |
| `app/routes_provider.py` | `/api/model-providers`、`/api/model-protocol` 门面（Key 只进不出） |
| `static/h3.html` + `static/js/h3-canvas.js` + `static/css/h3-canvas.css` | 画布基线（与完整版同源） |
| `static/css/canvas-*.css`、`static/js/canvas-*.js` | 画布补丁层（第 4 节登记） |
| `static/canvas-list.*` / `static/asset-manager.*` | 画布管理页 / 资产管理页 |
| `static/js/settings-modal.js` + `static/css/settings.css` | 设置浮层：左栏六分类 + 右栏内容；接入分类用 iframe 载入原页面（见 §9.3 / 4.36） |
| `static/settings.html` | 设置落地页：只剩壳，负责把浮层叫起来（书签 / 深链 / 刷新不 404） |
| `static/model-providers.html` + `static/js/model-providers.js` + `static/css/model-providers.css` | 模型接入页：连接 / 模型 / 协议 v2 的界面入口（见 §26，原 4.19） |
| `app/vendor_catalog.py` + `workflows/_spec/vendors.json` | 内置厂商预设：地址 / 认证 / 策略 / 邀请链接 / 预设型号的唯一来源（见 §13.6） |
| `static/js/provider-wizard.js` + `static/css/provider-wizard.css` + `app/routes_provider_wizard.py` | 「新建连接」向导：选厂商 → 填 Key → 勾型号，一次落盘（见 §13.5 / 4.59） |
| `app/live_spec.py` | 实况工具表（**唯一来源**）：21 个工具的 schema / 描述 / 是否服务端本地执行 |
| `app/live_bridge.py` | 实况桥会话：页面连接、tool_call 分派、超时、令牌、断线回收 |
| `app/routes_live.py` | 实况桥门面：`/api/live/events`(SSE) / `state` / `result` / `tool` / `status` |
| `static/js/canvas-live-bridge.js` | 实况桥页面侧：SSE 客户端 + 在内存 state 上执行工具 |
| `scripts/live_tools.py` | 实况工具的 MCP / CLI 入口（打本机 `/api/live/tool`，自带令牌解析） |
| `scripts/install_workbuddy_connector.py` | 生成并合并 `~/.workbuddy/mcp.json`（安装 WorkBuddy 连接器） |
| `connectors/workbuddy/` | WorkBuddy 连接器包：元信息 / mcp.json 模板 / 图标 / Canvas Skill |
| `scripts/open_source_check.py` | 开源发布检查（第 2 节规则的实现） |
| `scripts/cdp_shot.py` | 无依赖 UI 验收：标准库直连 CDP 截图 / 体检 / `--flow` 多步断言（见 §26，原 4.5） |
| `scripts/provider_cli.py` | 厂商命令行：add / key / model / preview（不联网）/ run / balance / migrate |
| `scripts/placeholderize_workflows.py` | 工作流模型名 → 占位符迁移（第 6.3 节，默认只预览） |
| `tests/fake_comfy.py` | 假 ComfyUI，给 e2e 用，别在生产路径引用 |

---

## 22. 不变量


1. **画布 JSON 是唯一真相**：`data/canvases/<id>.json`，不要引入第二套存储。
2. **素材文件是唯一真相**：`assets/` 下的文件；`data/library.db` 只是索引，删库不删文件。
3. **资产库只收显式保存**：不写目录扫描、文件监视、轮询与保存画布时的后台同步；
   生成产物也不自动入库。
4. **保存前备份**：走 `canvas_store.save_canvas`，别绕过它直接写文件。
5. **冲突不覆盖**：`PUT /api/canvases/{id}` 带 `base_updated_at`，落后返回 409（`detail` 是对象），
   新代码不得写「409 就自动重试覆盖」。
6. **版本两套别混**：`_backups/` 是撤销手滑（30 份轮转），`_versions/` 是命名留档（永久）。
7. **导入逐项落盘**：每导入一台画布立即写盘，中断只丢未处理的部分。
8. **提交必留快照**：任何新增的生成入口都要经过 `tasks.submit`，不许绕过快照直接打 ComfyUI。
9. **未实现的接口要明说**：501 + 中文原因（列表类返回空数组），不要用 404 让人以为是路径写错。
10. **单进程假设**：见第 3 节，别加 worker。
11. **导入的模型只按契约传参**：参数名走 `vars`、节点号才是补丁；新加工作流先反推契约
    （第 5.1 节），不要为某个模板在前端或后端写死节点号。

---

## 23. 已知坑


- **AI 助手/IDE 默认把脚本丢在仓库根目录**：让它验证个接口，它会新建 `tmp_import_check.py`
  然后忘了删。约定是先 `cd <SIMPLE_HOME>/tmp`，或直接写成 `tests/` 用例；
  收尾跑一遍 `python scripts/open_source_check.py` 确认根目录没多东西。
- **改前端不用重启，改路由必须重启**：`/static` 是 `StaticFiles` 读磁盘；`@app.get` 是启动时注册的。
  页面入口别写死新路由，跳转目标优先 `/static/xxx.html`。
- **`os.replace` 会因 PermissionError 失败**：tmp 名必须唯一（`uuid4` 后缀）并带重试。
- **删除失败要吞 `BaseException`**：安全钩子拦删除时抛的是 `SystemExit`，只捕 `OSError` 会打成 500。
- **`[hidden]` 会被 `display:flex` 覆盖**：`static/css/shell.css` 有全局 `[hidden]{display:none!important}`，
  新页面务必引入。
- **视频缩略图依赖 ffmpeg**：没有 ffmpeg 时 `/api/media-preview` 返回 415，这是预期行为。
- **本机回环被拦时测试都跑不起来**：安全软件按进程拦入站时 `TestClient` 会卡住；
  给该解释器加一条仅 127.0.0.1 的入站放行，不是改代码。
- **`TestClient` 默认 Host 是 `testserver`**：服务的 Host 闸只认回环名，会直接 421。
  测试里写 `TestClient(app, base_url="http://127.0.0.1")`。
- **首次打开会自动整理布局并落盘**：`h3-canvas.js` 在 `canvas.settings.h3Tidy` 未设时对已有节点跑
  `tidyLayout()`；示例画布要保住坐标就写 `{"h3Tidy": true}`。
- **`with sqlite3.connect(...) as conn` 只提交、不关闭**：资产库统一走 `asset_db.session()`。
- **工作流模板里出现真实模型名 = 泄露私有权重线索**：见第 2.4 / 6.3 节。
- **UI 格式导入依赖控件顺序**：老版导出的 `widgets_values` 没有名字，必须靠
  `object_info.input_order` 对齐；`seed` 后面还有一个 `control_after_generate` 值要跳过，
  漏跳会让后面所有控件整体错位（`steps` 读成 `"fixed"`）。ComfyUI 离线且没有
  `widgets_values_named` 时导入会明确报错，别改成"猜"。
- **素材节点兜底语义**：`semantic_of` 只认素材类变量，别让它命中 `width` 这类尺寸变量——
  `LoadImage → GetImageSize+ → 节点.width` 那条链会把动态连线改成固定标量。
- **`seed = -1` 不是「随机」，是「非法」**：ComfyUI 的 KSampler seed 声明 `min=0`，
  提交 -1 直接 `Value -1 smaller than min of 0` 整单拒单。三处都要守住：
  模板里别留 -1（6 个生图/编辑模板踩过）；请求里 `-1/0/空` 只算随机语义不算
  「显式给定」（`workflows._fixed_seed` 只认正数）；`_randomize_seeds` 的 frozen
  只冻结正数，负数一律换随机——契约 `locked` 里锁着 -1 的模板（`krea2*`）同样要换。
- **不落盘的节点也可能自称输出节点**：ComfyUI 把 object_info 里 `output_node: true`
  的节点全当交付物，而 Easy-Use 把 `easy imageSizeByLongerSide` 这类计算节点也标了。
  08 号放大模板因此只执行到尺寸计算就「成功」收工，3 秒零产物，SaveImage 没跑。
  `comfy.submit()` 现在按 `SAVE_NODE_TYPES` 白名单显式传 `partial_execution_targets`；
  认不出落盘节点时（用户导入的自定义保存节点）不传，退回 ComfyUI 自己的判定。
- **导入目录别搬**：`workflows/imported/` 与 `data/gen_catalog.json` 都是运行数据，
  要备份就整目录复制；把导入结果手工挪进 `canvas/` 会让目录登记指向不存在的文件。
- **占位符没配就提交**：会报「占位符没有映射」而不是 ComfyUI 的 `Value not in list`，这是刻意的。
- **PowerShell 内联 JSON 中文化**：`Invoke-RestMethod -Body` 默认编码会把中文弄成 `?`，
  自检脚本用 Python 发请求。

---

- **新 HTML 配旧 JS**：改了页面结构（删了 `#externalModal` 之类），JS 里还在
  `$('#id').addEventListener(...)` —— 元素不存在抛 TypeError，`init()` 就此断掉，后面的绑定全没跑。
  表现是「按钮集体没反应」，而静态资源没错、服务端没报错、截图看着正常。判据：
  `scripts/cache_bust_check.py`（资源 mtime 晚于引用它的页面就是漏了）。
- **`exec_pool.load()` 没配置必须走 `defaults()`**：`normalize({})` 不报错，但会把 endpoints
  洗成空数组，于是 `/api/app-exec/options` 返回 `total=0`、「默认自动勾选」直接失效。
- **后端写完不等于接线完成**：新模块要 `include_router`、静态文件要真的存在、页面要引脚本、
  按钮要指向新组件，四处缺一处就是「代码在库里，线上等于没有」。写完先点一遍。
- **预设数据 ≠ 已验证**：配置文件里的模型清单只是候选，来源字段不许写成 `remote`。

## 24. 与完整版 `storyboard-canvas` 的关系


- 共用：画布 JSON 结构与 `format`、素材 URL 规则、画布前端基线与补丁层。
  两边画布可以互导（单画布 JSON 或全量 zip）。
- 不共用：后端实现（本项目独立重写）、数据目录变量（`SIMPLE_*` vs 完整版）、端口（3200 vs 3100）。
- 想接回提示词库 / 星图 / 导演台 / AI 助手：整组搬后端 + 前端入口，别只留按钮。
  只留按钮不接后端 = 用户点了报 501，看起来像坏了。

---

## 25. 许可与来源


**核心 Apache License 2.0，`examples/`（示例插件 + 契约样例）MIT** —— 分层口径写死在这里，
别在别处另立一套。可商用、可闭源分发、可收费部署；条件见 `LICENSE` 全文。

| 文件 | 作用 |
| --- | --- |
| `LICENSE` | Apache 2.0 全文（`app/` `static/` `workflows/` `scripts/` `tests/`） |
| `examples/LICENSE` | MIT 全文（**只有** `examples/` 下的文件适用） |
| `NOTICE` | 归属声明（本项目 + 第三方组件），不放许可条件 |
| `LICENSING.md` | 分层表、选型理由、商标与贡献规则、商用与责任、来源与独立实现 |

- 判定规则只有一条：**文件在 `examples/` 下就是 MIT，其余一律 Apache-2.0**。
  新增目录不要发明第三种许可；真要加，先改 `LICENSING.md` 第 1 节那张表。
- 为什么不是 MIT：要专利授权 + 报复条款（第 3 条）、贡献默认授权（第 5 条）、商标被明确
  排除（第 6 条）。代价是 NOTICE 与「标注改过的文件」，以及与 GPLv2 不兼容 —— 本项目不链接
  任何 GPLv2 代码，ComfyUI（GPL-3.0）走 HTTP + 工作流 JSON 的进程间接口，不受影响。
- 不要改回任何「非商业 / 二次开发必须开源」类条款，也不要给静态文件加许可头。
- 新增依赖只接受 MIT / BSD / Apache-2.0 / ISC，并在 `NOTICE` 与 `LICENSING.md` 第 3 节各补一行。
- 对外描述不要写「source-available / 非商业」，那是旧版条款的措辞。
- 与完整版 / 另一个工程逐字节同步的补丁层文件，**三处必须同许可**；换许可时同步清单一起过一遍
  （`LICENSING.md` 第 7 节）。画布 JSON 与 URL 契约（R4）继续与完整版保持一致：兼容性要求，与许可无关。

---

---

## 26. 工作日志与旧编号索引

**日志不在这份文件里。** 2026-11-27 起，所有按批次的实战记录（现场 / 根因 / 修法 / 门禁数字）
写到本机私有的 `docs/history/2026-11.md`（不进版本库、不随开源发布），本文件只留
「下次动手前必须知道的」。这么切是因为原文件 10888 行里 85% 是日志，而它开头的
「改代码前先读完」在 800KB 面前是空话 —— 作为项目上下文注入时会被截断，等于契约部分
靠运气被读到。

- **新写一笔日志**：加到本机私有日志 `docs/history/2026-11.md` 顶部（按日期倒序），格式照旧 ——
  现场、根因、修法、边界、门禁用例号。**如果结论改变了某条规矩，同时改本文件对应小节**，
  别只写日志。日志里别贴用户原话、内网地址或网盘链接。
- **R3 说的「改共用基线要登记」**，登记处从原 §4.4 改成 `docs/history/`（同上）。
- 下面这张表是**旧编号 → 新位置**：代码注释、issue、历史提交里引用的旧号都能查到。
  标「归档 4.x」的表示该条已进本机私有 history，去那里按同名标题找。


```text
0→1              0.1→2            1→3              2→4
2.1→4.1          2.2→4.2          2.3→4.3          2.4→4.4
2.5→4.5          2.6→4.6          2.7→4.7          2.8→5
3→6              4→7              4.1→7.1          4.2→7.2
4.3→7.3          4.4→归档 26 #4.4   4.5→7.4          4.6→11.1
4.7→26#4.7       4.8→11.2         4.9→13.1         4.10→13.2
4.11→13.3        4.12→14          4.13→26#4.13     4.14→26#4.14
4.15→26#4.15     4.16→13.4        4.17→26#4.17     4.18→26#4.18
4.19→26#4.19     4.20→26#4.20     4.21→23          4.22→8.1
4.23→9.7         4.24→9.3         4.25→9.4         4.26→10.1
4.27→9.6         4.28→10.2        4.29→10.3        4.30→13.5
4.31→9.5         4.32→9.9         4.33→26#4.33     4.34→15.5
4.35→26#4.35     4.36→9.4         4.37→26#4.37     4.38→26#4.38
4.39→26#4.39     4.40→26#4.40     4.41→26#4.41     4.42→26#4.42
4.43→26#4.43     4.44→26#4.44     4.45→26#4.45     4.46→26#4.46
4.47→26#4.47     4.48→26#4.48     4.49→26#4.49     4.50→26#4.50
4.51→26#4.51     4.52→26#4.52     4.53→26#4.53     4.54→26#4.54
4.55→18.3        4.56→26#4.56     4.57→26#4.57     4.58→26#4.58
4.59→13.6        4.60→13.7        4.61→20.1        4.62→19.1
4.63→20.2        4.64→20.3        4.65→20.4        4.66→20.2
5→12             5.1→12.1         5.2→12.2         5.3→15.4
5.4→15.5         6→15             6.1→15.1         6.2→15.2
6.3→15.3         7→21             8→22             9→23
10→24            11→25            12→26#12         12.1→16.1
12.2→16.2        12.3→16.3        12.4→16.4        12.5→16.5
13→26#13         13.1→17.1        13.2→17.2        13.3→17.3
13.4→17.4        13.5→17.5        13.6→17.6        13.7→17.7
13.8→17.8        13.9→17.9        13.10→17.10      13.11→17.11
13.12→9.1        13.13→9.8        13.14→26#13.14   13.15→10.4
13.16→8.2        13.17→8.3        13.18→26#13.18   13.19→9.2
13.20→26#13.20   13.21→26#13.21   13.22→26#13.22   13.23→26#13.23
13.24→26#13.24   13.25→26#13.25   13.26→26#13.26   13.27→26#13.27
13.28→26#13.28   13.29→26#13.29   13.30→26#13.30   13.31→26#13.31
13.32→26#13.32   13.33→26#13.33   13.34→26#13.34   13.35→26#13.35
13.36→26#13.36   13.37→26#13.37   13.38→26#13.38   13.39→26#13.39
13.40→18.1       13.41→26#13.41   13.42→18.2       13.43→26#13.43
13.44→26#13.44   13.45→26#13.45   13.46→26#13.46   13.47→26#13.47
13.48→26#13.48   13.49→26#13.49   13.50→26#13.50   13.51→26#13.51
13.52→26#13.52   13.53→26#13.53   13.54→26#13.54   13.55→26#13.55
13.56→26#13.56   13.57→26#13.57   13.58→26#13.58   13.59→26#13.59
13.60→26#13.60   13.61→26#13.61
```

标 `26#x` 的是已归档条目，去本机私有日志 `docs/history/2026-11.md` 按同名标题找。
