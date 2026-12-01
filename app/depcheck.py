# -*- coding: utf-8 -*-
"""环境体检：一条命令说清「这台机器能不能干活，缺什么」。

三种运行方式共用这一份判定，不各写一套：

    python run.py --check        源码 / 终端
    GET /api/env/check           浏览器 / 桌面壳 / 远程排错
    yunhai-canvas-backend.exe --check   冻结版（desktop/scripts/backend_entry.py）

判定分四档，只有 ``fail`` 会让命令以非零退出：

    ok    能用
    warn  能用但降级（没 ComfyUI 就不能出片，画布照样编辑）
    fail  起不来（缺 Python 包、数据根不可写）
    skip  前置不满足，没测（生成通道关掉时不去探 ComfyUI）

**不做「装了什么节点」的黑名单**：缺哪些节点由工作流自己声明，拿 ComfyUI 的
``object_info`` 反查，工作流里没出现的节点不会凭空报警。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from . import config, workflow_seed

# 依赖分档：缺哪一档，后果不一样
CORE = "core"        # 服务起不来
GEN = "gen"          # 不能出片，画布照用
BRIDGE = "bridge"    # stdio MCP 桥不可用（冻结版没有这档）

# 直接依赖 → (pip 包名, 档位)。key 是 import 名（`PIL` 与 `pillow` 不是一回事），
# 两张名字表没法互相推导，所以这份映射就是代码本身，不是漏配的数据。
#
# 为什么 `mcp` 不是核心：服务端的 JSON-RPC 外壳是自己写的，不 import SDK；
# 只有 scripts/listening_mcp.py 的 stdio 桥要它，冻结版也故意不打包。
# 把桥当硬依赖，安装版一开机就会报「缺 mcp」—— 那是误报。
# hardcode-ok: import 名 ≠ pip 名，没有可以代替它的数据源
REQUIRED_MODULES = {
    "fastapi": ("fastapi", CORE),
    "uvicorn": ("uvicorn", CORE),
    "multipart": ("python-multipart", CORE),
    "PIL": ("pillow", CORE),
    "httpx": ("httpx", GEN),
    "mcp": ("mcp", BRIDGE),
}

OK = "ok"
WARN = "warn"
FAIL = "fail"
SKIP = "skip"

_MARKS = {OK: "[ok]  ", WARN: "[warn]", FAIL: "[fail]", SKIP: "[--]  "}

# 探活超时：/system_stats 是几百字节，2.5 秒够；/object_info 是几 MB 的大包，另给。
_PROBE_TIMEOUT = 2.5
_INFO_TIMEOUT = 20.0


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def _item(key: str, label: str, status: str, detail: str, hint: str = "") -> dict:
    return {"id": key, "label": label, "status": status, "detail": detail, "hint": hint}


def _get_json(url: str, timeout: float) -> Any:
    """不带任何重定向地把 JSON 拿回来（本机请求不该被带去别的主机）。"""
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D102 - 明确拒绝跳转
        return None


def _human_size(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def _dir_size(path: Path, limit: int = 20000) -> tuple[int, int]:
    """目录体积与文件数；数到上限就停，避免几万个素材把体检拖成十几秒。"""
    total = 0
    count = 0
    if not path.is_dir():
        return 0, 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            count += 1
            if count > limit:
                return total, count
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total, count


# --------------------------------------------------------------------------
# 各项检查
# --------------------------------------------------------------------------
def check_python() -> dict:
    version = ".".join(str(part) for part in sys.version_info[:3])
    frozen = bool(getattr(sys, "frozen", False))
    if sys.version_info < (3, 10):
        return _item("python", "Python", FAIL, f"{version}（需要 3.10 以上）",
                     "升级到 3.12 / 3.13 后重装依赖")
    where = "安装包内置解释器" if frozen else sys.executable
    return _item("python", "Python", OK, f"{version} · {where}")


def missing_modules(tier: Optional[str] = None) -> list[str]:
    """缺哪些包。``tier`` 不传就返回所有档位里的缺失项。"""
    import importlib.util

    return [package for module, (package, level) in REQUIRED_MODULES.items()
            if (tier is None or level == tier)
            and importlib.util.find_spec(module) is None]


def check_modules() -> dict:
    frozen = bool(getattr(sys, "frozen", False))
    core_missing = missing_modules(CORE)

    parts: list[str] = []
    status, hint = OK, ""
    if core_missing:
        status = FAIL
        hint = ("python run.py --install（或 pip install -r requirements.txt）"
                if not frozen else "安装包不完整，重新安装")
        parts.append("缺 " + "、".join(core_missing))
    else:
        parts.append(f"{len(REQUIRED_MODULES)} 个直接依赖齐全")

    gen_missing = missing_modules(GEN)
    if gen_missing:
        status = FAIL if status == FAIL else WARN
        parts.append("缺 " + "、".join(gen_missing) + "（出片通道不可用）")

    if frozen:
        # 冻结版按设计不带 mcp：stdio 桥不在安装包里，别把它报成问题。
        parts.append("MCP stdio 桥未打包（设计如此）")
    else:
        bridge_missing = missing_modules(BRIDGE)
        if bridge_missing:
            status = FAIL if status == FAIL else WARN
            parts.append("缺 " + "、".join(bridge_missing) + "（stdio 桥不可用，HTTP MCP 不受影响）")

    return _item("deps", "运行依赖", status, " · ".join(parts), hint)


def check_home() -> dict:
    home = config.HOME_ROOT
    detail = str(home)
    inside_repo = home == config.ROOT
    try:
        home.mkdir(parents=True, exist_ok=True)
        probe = home / ".depcheck.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return _item("home", "数据目录", FAIL, f"{detail}（不可写：{exc}）",
                     "改 SIMPLE_HOME 指到一个可写目录")

    canvases = 0
    if config.CANVAS_DIR.is_dir():
        canvases = len([p for p in config.CANVAS_DIR.glob("*.json") if p.is_file()])
    size, count = _dir_size(config.ASSET_DIR)
    detail = f"{detail} · {canvases} 张画布 · 素材 {count} 个 / {_human_size(size)}"
    if inside_repo and getattr(sys, "frozen", False):
        return _item("home", "数据目录", WARN, detail + "（安装目录里）",
                     "直接跑 exe 时不会注入 SIMPLE_HOME；桌面壳启动会自动指到用户目录")
    if inside_repo:
        return _item("home", "数据目录", WARN, detail + "（在仓库内）",
                     "长期使用建议 SIMPLE_HOME 指到仓库外，升级/重装不丢数据")
    return _item("home", "数据目录", OK, detail)


def check_port() -> dict:
    """端口空闲 = 可以直接起；已经被本程序占 = 正在运行；被别的东西占 = 要换端口。"""
    import socket

    host, port = config.HOST, config.PORT
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        in_use = sock.connect_ex((host, port)) == 0
    if not in_use:
        return _item("port", "监听端口", OK, f"{host}:{port} 空闲")

    try:
        info = _get_json(f"http://{host}:{port}/api/edition", 1.5)
        return _item("port", "监听端口", OK,
                     f"{host}:{port} 已有本程序在跑（{info.get('edition', '?')}）")
    except (urllib.error.URLError, OSError, ValueError):
        pass
    return _item("port", "监听端口", WARN, f"{host}:{port} 被其它程序占用",
                 "python run.py --port 3201  或 python run.py --kill")


def check_generation() -> dict:
    if not config.GENERATION_ENABLED:
        return _item("generation", "生成通道", SKIP, "已关闭（SIMPLE_GENERATION_ENABLED=0）",
                     "只当画布用不需要打开")
    return _item("generation", "生成通道", OK, "已开启")


def check_comfy(deep: bool) -> tuple[dict, Optional[dict]]:
    """探 ComfyUI。返回 (报告项, object_info)；没开生成通道就不探。

    **连通性看 /system_stats，不看 /object_info**：后者是整份节点表，本机实测
    9.6 MB / 4~5 秒，用两三秒的超时去探它只会得到假的「连不上」。
    object_info 只在 deep 时才拉，且给它自己的长超时。
    """
    if not config.GENERATION_ENABLED:
        return _item("comfy", "ComfyUI", SKIP, "生成通道已关闭，不检测"), None
    base = config.COMFY_URL
    started = time.time()
    try:
        stats = _get_json(f"{base}/system_stats", _PROBE_TIMEOUT)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        hint = ("没装 ComfyUI 不影响画布：导入导出、资产管理都能用。"
                "要出片再启动 ComfyUI，或在「模型接入」里配一家云端厂商")
        return _item("comfy", "ComfyUI", WARN, f"{base} 连不上（{reason}）", hint), None
    cost = int((time.time() - started) * 1000)

    detail = f"{base} 可用 · {cost} ms"
    device = _primary_device(stats)
    if device:
        detail += f" · {device}"
    if not deep:
        return _item("comfy", "ComfyUI", OK, detail), None

    try:
        info = _get_json(f"{base}/object_info", _INFO_TIMEOUT)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return _item("comfy", "ComfyUI", WARN, f"{detail}，但节点表读取失败"
                     f"（{getattr(exc, 'reason', exc)}）",
                     "节点表是几 MB 的大包，超时了可以重跑 --check 或先用 --quick"), None
    if not isinstance(info, dict):
        return _item("comfy", "ComfyUI", WARN, f"{detail}，节点表格式不对", ""), None
    return _item("comfy", "ComfyUI", OK, f"{detail} · {len(info)} 个节点"), info


def _primary_device(stats: Any) -> str:
    """从 /system_stats 里挑一句「哪张卡、还剩多少显存」——H3 吃 14G，这条最该看见。"""
    if not isinstance(stats, dict):
        return ""
    devices = stats.get("devices")
    if not isinstance(devices, list) or not devices:
        return ""
    device = devices[0]
    if not isinstance(device, dict):
        return ""
    # ComfyUI 给的名字形如 "cuda:0 NVIDIA GeForce RTX 5070 Ti : cudaMallocAsync"，
    # 去掉设备号前缀和后端后缀，只留卡名。
    name = str(device.get("name") or "").split(" : ")[0].strip()
    if name.startswith("cuda:"):
        name = name.split(" ", 1)[-1].strip()
    total = device.get("vram_total")
    free = device.get("vram_free")
    if not isinstance(total, (int, float)) or not isinstance(free, (int, float)):
        return name
    gib = 1024 ** 3
    return f"{name} · 显存 {free / gib:.1f}/{total / gib:.1f} GB"


def _workflow_files() -> list[Path]:
    """体检要核对的工作流：默认模板 + 用户自己的，不含作者的实验模板。

    `canvas/` 里既有默认模板也有实验模板（依赖私有节点、未公开模型）。全扫的后果：
    开源用户 clone 源码跑 `--check`，看到一片「缺 MiniMaxH3* / H3Anchor*」——
    而那些模板根本不该用、也不随安装包分发，报出来只会让人以为环境坏了。

    用户自己导入的模板（`imported/` 等）一律核对：那是他真要用起来的东西。
    清单读不出来时退回全扫（`shipped()` 返回 None），宁可多报不漏报。
    """
    root = config.WORKFLOW_DIR
    if not root.is_dir():
        return []
    keep = workflow_seed.shipped(root)
    out: list[Path] = []
    for path in root.rglob("*.json"):
        if not path.is_file():
            continue
        if keep is not None and path.parent.name == "canvas" and path.name not in keep:
            continue
        out.append(path)
    return sorted(out)


def check_workflows(info: Optional[dict], deep: bool = True) -> dict:
    """拿工作流里声明的 class_type 去对 ComfyUI 的节点表，报「这个节点你没装」。"""
    if not config.GENERATION_ENABLED:
        return _item("workflows", "工作流节点", SKIP, "生成通道已关闭")
    files = _workflow_files()
    if not files:
        return _item("workflows", "工作流节点", SKIP, "workflows/ 下没有工作流")

    from . import workflow_probe

    wanted: dict[str, set[str]] = {}
    readable = 0
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not workflow_probe.is_api_format(data):
            continue
        readable += 1
        for node in data.values():
            if not isinstance(node, dict):
                continue
            name = node.get("class_type")
            if isinstance(name, str) and name:
                wanted.setdefault(name, set()).add(path.name)

    if not readable:
        return _item("workflows", "工作流节点", SKIP, f"{len(files)} 个 JSON 都不是 API 格式")
    if info is None:
        if not deep:
            return _item("workflows", "工作流节点", SKIP,
                         f"{readable} 条工作流 · --quick 跳过了节点核对",
                         "去掉 --quick 再跑一次就能核对")
        return _item("workflows", "工作流节点", WARN,
                     f"{readable} 条工作流，ComfyUI 不可达，无法核对节点",
                     "ComfyUI 起来后重跑一次 --check")

    missing = {name: where for name, where in wanted.items() if name not in info}
    if missing:
        names = "、".join(sorted(missing)[:6])
        more = f" 等 {len(missing)} 个" if len(missing) > 6 else ""
        first = sorted(missing.values(), key=len)[0]
        return _item("workflows", "工作流节点", WARN,
                     f"{readable} 条工作流 · 缺节点：{names}{more}",
                     f"先看 {first}；缺的节点包装完重启 ComfyUI 再重跑")
    return _item("workflows", "工作流节点", OK,
                 f"{readable} 条工作流 · {len(wanted)} 个节点全在")


def check_models(info: Optional[dict]) -> dict:
    """占位符映射体检：随包模板要用的模型，映射到了没有、对面认不认。

    这一项专门治「第一次跑撞一句 *.safetensors 没映射」：那条报错发生在提交时，
    用户已经填好参数、等了队列，才知道要先去改配置。体检里提前说清「哪几个没配、
    该写进哪个文件」，报错与体检用的是同一份默认表（`_spec/model_map.default.json`）。
    """
    from . import workflow_models

    files = _workflow_files()
    if not files:
        return _item("models", "模型映射", SKIP, "没有要检查的工作流")

    pending: dict[str, set[str]] = {}
    mapped: set[str] = set()
    readable = 0
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        readable += 1
        for item in workflow_models.unresolved(data):
            pending.setdefault(item, set()).add(path.name)
        # 记下这条工作流里「已经被当前表解掉」的占位符，用于下面核对面认不认
        def walk(node: Any) -> None:
            if isinstance(node, str):
                if workflow_models.is_placeholder(node) and node not in pending:
                    mapped.add(node)
            elif isinstance(node, list):
                for sub in node:
                    walk(sub)
            elif isinstance(node, dict):
                for sub in node.values():
                    walk(sub)

        walk(data)
    if not readable:
        return _item("models", "模型映射", SKIP, f"{len(files)} 个 JSON 都读不出来")

    if pending:
        names = "、".join(f"{name}（{workflow_models.title_of(name)}）"
                          for name in sorted(pending)[:4])
        more = f" 等 {len(pending)} 个" if len(pending) > 4 else ""
        return _item("models", "模型映射", WARN,
                     f"有 {len(pending)} 个占位符没有映射：{names}{more}",
                     f"写进 {config.env_file()} 的 SIMPLE_MODEL_MAP（格式见 docs/DEPENDENCIES.md）；"
                     "python scripts/check_model_map.py 能列出现有的候选文件")

    table = workflow_models.mapping()
    unknown = []
    if info:
        pool = _model_pool(info)
        if pool:
            back = workflow_models.reverse(table)
            for placeholder in sorted(mapped):
                real = table.get(placeholder, "")
                if real and real not in pool:
                    unknown.append((placeholder, real))
    if unknown:
        preview = "、".join(f"{real}（{placeholder}）" for placeholder, real in unknown[:3])
        return _item("models", "模型映射", WARN,
                     f"映射没问题，但 ComfyUI 不认这 {len(unknown)} 个文件：{preview}",
                     "多半是这台机器没装、或装了别的版本；改 .env 的 "
                     "SIMPLE_MODEL_MAP 指向真实文件名，或跑 python scripts/check_model_map.py")
    detail = f"{len(mapped)} 个占位符有映射"
    if table:
        detail += f"（默认表 {len(workflow_models.defaults())} 条 + 本机覆盖）"
    return _item("models", "模型映射", OK, detail)


def _model_pool(info: dict) -> set[str]:
    """从 /object_info 里捞出「所有文件型枚举」的并集：ComfyUI 认得哪些模型文件。"""
    exts = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".onnx")
    pool: set[str] = set()
    for node in info.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("input") or {}
        for section in ("required", "optional"):
            for spec in (inputs.get(section) or {}).values():
                options = spec[0] if isinstance(spec, list) and spec else None
                if not isinstance(options, list) or not options:
                    continue
                if all(isinstance(x, str) and x.lower().endswith(exts) for x in options):
                    pool.update(options)
    return pool


def check_ffmpeg() -> dict:
    from . import procutil

    if procutil.ffmpeg_available():
        return _item("ffmpeg", "ffmpeg", OK, "可用（画布合成 / 缩略图）")
    return _item("ffmpeg", "ffmpeg", WARN, "未找到",
                 "视频缩略图与本地合成会降级；放进 PATH 即可")


# --------------------------------------------------------------------------
# 汇总
# --------------------------------------------------------------------------
def run(deep: bool = True, include_port: bool = True) -> dict:
    """跑完整套检查，返回结构化报告（HTTP 与 CLI 共用）。

    ``include_port=False``：从 HTTP 端点调用时用。此时「端口有人监听」是必然的，
    而且不该在请求线程里再往自己打一发（线程池打满时就是自锁）。
    """
    items: list[dict] = [check_python(), check_modules(), check_home()]
    if include_port:
        items.append(check_port())
    items.append(check_generation())
    comfy, info = check_comfy(deep)
    items.append(comfy)
    items.append(check_workflows(info, deep))
    items.append(check_models(info))
    items.append(check_ffmpeg())

    level = FAIL
    if not any(item["status"] == FAIL for item in items):
        level = WARN if any(item["status"] == WARN for item in items) else OK
    return {
        "ok": level != FAIL,
        "level": level,
        "items": items,
        "env": {
            "python": ".".join(str(part) for part in sys.version_info[:3]),
            "frozen": bool(getattr(sys, "frozen", False)),
            "executable": sys.executable,
            "home": str(config.HOME_ROOT),
            "workflows": str(config.WORKFLOW_DIR),
            "host": config.HOST,
            "port": config.PORT,
            "generation": config.GENERATION_ENABLED,
            "comfy": config.COMFY_URL,
        },
    }


def _display_width(text: str) -> int:
    return sum(2 if ord(char) > 0x2E80 else 1 for char in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def format_text(report: dict) -> str:
    """给人看的那份：对齐两列，问题行在后面缩进给建议。"""
    lines = []
    label_width = max((_display_width(item["label"]) for item in report["items"]), default=8)
    for item in report["items"]:
        mark = _MARKS.get(item["status"], "[?]   ")
        lines.append(f"  {mark} {_pad(item['label'], label_width)}  {item['detail']}")
        if item["hint"] and item["status"] in (WARN, FAIL):
            lines.append(f"         {' ' * label_width}  → {item['hint']}")
    env = report["env"]
    lines.append("")
    lines.append(f"  Python {env['python']} · 数据根 {env['home']}")
    # 独立一行：桌面版升级最容易被问「我导入的应用去哪了」，答案就是这个目录。
    lines.append(f"  工作流 {env['workflows']}")
    if not any(item["id"] == "port" for item in report["items"]):
        lines.append("  端口未检测（从运行中的服务调用）")
    else:
        lines.append(f"  访问地址 http://{env['host']}:{env['port']}/")
    summary = {
        OK: "一切就绪。",
        WARN: "能起来；带 warn 的项是「少装了东西」，不影响画布编辑。",
        FAIL: "起不来，先按上面的 → 处理。",
    }[report["level"]]
    lines.append(f"  结论：{summary}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    from . import sysenv

    sysenv.setup_console()
    parser = argparse.ArgumentParser(description="环境体检")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--quick", action="store_true", help="跳过节点表核对（快）")
    args = parser.parse_args(argv)

    report = run(deep=not args.quick)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=" * 62)
        print("  云海 · 环境体检")
        print("=" * 62)
        print(format_text(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
