# -*- coding: utf-8 -*-
"""MCP 服务端：本项目自己就是一台 MCP 服务器，开关打开后外面的 AI 能连上来操作画布。

**方向别搞反**（这事我做过一次反的，白写了一版「登记别的 MCP 服务」）：
- 客户端 = 本项目去连别人的 MCP 服务（`npx xxx`）。不是这里。
- 服务端 = 本项目公开工具表，Claude Desktop / Cursor / 别的 agent 通过 JSON-RPC
  调 `canvases_list` / `node_add` / `node_patch` / `generation_submit`…… —— 是这里。

工具表**不在这里另写一份**：`scripts/listening_bridge.py` 的 `TOOLS` 与 `call_tool`
就是唯一来源（stdio 模式也走它）。本模块只负责三件事：开关与令牌、HTTP 上的
JSON-RPC 外壳、按只读模式过滤写工具。

四条口径：

1. **开关是唯一的门。** `enabled=false` 时端点回 404（MCP 规范允许服务器随时不
   存在），外面连不上；改配置不用重启，每次请求现读。默认**开**（2026-11-20：
   装好即被外部 agent 驱动，门槛降到零）——门还在：令牌必填、只听回环；写权限
   默认开，破坏性操作由交互层的审批决定（见 agent_approval.py）。
2. **令牌必填，且只认常量时间比较。** `Authorization: Bearer <token>` /
   `X-MCP-Token: <token>` / `?token=<token>` 三种都收——不同客户端能配的东西不一样。
   首次访问就会自动生成令牌（`_ensure`），所以空令牌放行的分支只是防御。
3. **默认只听本机。** 没开 `allow_lan` 时非回环来源一律 403，防局域网里随手扫到的
   端口就能改画布。开了局域网也只是放行来源，令牌照样要。
4. **默认开写（2026-11-20 用户拍板）。** 写工具对外部 agent 全部可见。权限决策
   下沉到交互层：内置助手前端对写操作走三按钮审批（见 `agent_approval.py`），
   不再靠本模块静态的 read_only 兜底。`read_only=True` 仍保留为可选兜底——
   打开时写工具连 `tools/list` 都不出现（不是列出来再拒），给需要纯只读的场景用。
   本机只听回环 + 令牌必填两条门不变（R6）。
"""
from __future__ import annotations

import copy
import hmac
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from typing import Any, Optional

from . import __version__, config, diag, live_spec

VERSION = 1
SERVER_NAME = "listening-canvas"
SERVER_TITLE = "云海 · 画布 MCP"
# 客户端报上来的协议版本我们照收（这三个都是已发布的正式版）；不认识的回最新版，
# 由客户端自己决定要不要继续。
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
TOKEN_PREFIX = "mcp-"
LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient", ""}
# 写操作：只读模式下从工具清单里摘掉。名单放在这里而不是靠名字猜（`task_cancel`
# 不含 add/patch 字样，但它是写）。实况工具的写名单在 `app/live_spec.py`，
# 那边是唯一来源，这里只做并集，别抄一遍。
WRITE_TOOLS = frozenset({"canvas_create", "node_add", "node_patch", "node_connect",
                         "generation_submit", "task_cancel"}) | live_spec.WRITE_NAMES
INSTRUCTIONS = (
    "先调用 listening_status 检查服务；读取和修改画布优先用小范围工具；"
    "写操作前向用户说明目标；不要整份覆盖画布 JSON。"
)
EMPTY: dict[str, Any] = {
    "version": VERSION,
    "enabled": True,
    # 2026-11-20 用户拍板：默认开写权限。门从「只读布尔开关」换成「前端交互审批」——
    # 工具和写能力对外部 agent 全部可见，真正的破坏性操作由 AI 助手前端让用户
    # 自己确认范围（拒绝 / 允许一次 / 本会话允许，见 agent_approval.py）。
    # 本机仍只听回环 + 令牌必填（R6），安全面不靠 read_only 兜底。
    "read_only": False,
    "allow_lan": False,
    "token": "",
    "created_at": 0,
    "updated_at": 0,
    "stats": {"calls": 0, "errors": 0, "last_at": 0, "last_tool": "", "last_client": ""},
}

_LOCK = threading.RLock()
_BRIDGE: Any = None
_STATS_DIRTY = False
_STATS_WRITTEN = 0.0


class ConfigError(ValueError):
    """开关配置不合法：给能照着改的中文提示。"""


def path():
    return config.DATA_DIR / "mcp_server.json"


def _now() -> int:
    return int(time.time() * 1000)


def _atomic(data: dict[str, Any]) -> None:
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(file.parent), prefix=".mcp-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, file)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _load() -> dict[str, Any]:
    file = path()
    out = copy.deepcopy(EMPTY)
    if not file.is_file():
        return out
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        diag.note("mcp_server._load", detail="mcp_server.json 不是合法 JSON，按未配置处理")
        return out
    if not isinstance(data, dict):
        return out
    for key in ("enabled", "read_only", "allow_lan"):
        if key in data:
            out[key] = bool(data[key])
    out["token"] = str(data.get("token") or "")
    out["created_at"] = int(data.get("created_at") or 0)
    out["updated_at"] = int(data.get("updated_at") or 0)
    stats = data.get("stats")
    if isinstance(stats, dict):
        out["stats"].update({k: stats.get(k, out["stats"][k]) for k in out["stats"]})
    return out


def _ensure() -> dict[str, Any]:
    """读配置；令牌缺了就补一个并落盘。第一次打开开关之前也有令牌，界面才不用等。"""
    with _LOCK:
        cfg = _load()
        if not str(cfg.get("token") or "").strip():
            cfg["token"] = TOKEN_PREFIX + secrets.token_hex(16)
            cfg["created_at"] = cfg.get("created_at") or _now()
            cfg["updated_at"] = _now()
            try:
                _atomic(cfg)
            except OSError as exc:
                diag.note("mcp_server._ensure", detail=f"写不进 mcp_server.json：{exc}")
        return cfg


# ------------------------------------------------------------------ 配置读写

def _bool(value: Any, what: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{what} 只能是布尔值")


def update(payload: dict[str, Any]) -> dict[str, Any]:
    """改开关。/api/mcp/config 只认这三个键，别的一概忽略——令牌走 rotate。"""
    if not isinstance(payload, dict):
        raise ConfigError("请求体要是 JSON 对象")
    with _LOCK:
        cfg = _ensure()
        for key, label in (("enabled", "开关"), ("read_only", "只读模式"),
                           ("allow_lan", "局域网访问")):
            if key in payload:
                cfg[key] = _bool(payload[key], label)
        # 打开开关时顺手把令牌补上，省得用户看到一个空令牌框以为坏了
        if cfg["enabled"] and not cfg["token"]:
            cfg["token"] = TOKEN_PREFIX + secrets.token_hex(16)
        cfg["updated_at"] = _now()
        _atomic(cfg)
        return cfg


def rotate() -> str:
    """换一个令牌：旧的立刻失效（不回滚、不保留宽限期，画布不是银行）。"""
    with _LOCK:
        cfg = _ensure()
        cfg["token"] = TOKEN_PREFIX + secrets.token_hex(16)
        cfg["updated_at"] = _now()
        _atomic(cfg)
        return cfg["token"]


def token_plain() -> str:
    """真令牌。只给「本机设置页复制」用，HTTP 层负责判来源。"""
    return str(_ensure()["token"] or "")


def mask_token(token: str) -> str:
    token = str(token or "")
    if not token:
        return ""
    tail = token[-4:] if len(token) > 8 else ""
    return TOKEN_PREFIX + "•" * 8 + tail


def view() -> dict[str, Any]:
    """给界面的视图：令牌遮蔽，另附工具清单与调用计数。"""
    cfg = _ensure()
    tools = tool_rows(cfg["read_only"])
    stats = cfg["stats"]
    return {
        "enabled": cfg["enabled"],
        "read_only": cfg["read_only"],
        "allow_lan": cfg["allow_lan"],
        "token": mask_token(cfg["token"]),
        "has_token": bool(cfg["token"]),
        "endpoint": "/api/mcp",
        "server": {"name": SERVER_NAME, "title": SERVER_TITLE, "version": __version__},
        "protocols": list(PROTOCOLS),
        "tools": tools,
        "tool_count": len(tools),
        "write_count": len(WRITE_TOOLS),
        "stats": {k: stats[k] for k in ("calls", "errors", "last_at", "last_tool", "last_client")},
        "updated_at": cfg["updated_at"],
    }


# ------------------------------------------------------------------ 工具表

def bridge():
    """加载 `scripts/listening_bridge.py`（工具表与 REST 调用都在那儿）。

    不搬过来是因为它同时被 stdio 模式与 CLI 用：搬进 app/ 就会变成两份，改一处
    忘一处——上一批刚因为「四入口各写一份」返工过。
    """
    global _BRIDGE
    if _BRIDGE is not None:
        return _BRIDGE
    folder = str(config.ROOT / "scripts")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import listening_bridge          # noqa: PLC0415  延迟导入：缺 SDK 时 stdio 才报错

    _BRIDGE = listening_bridge
    return _BRIDGE


def tool_rows(read_only: Optional[bool] = None) -> list[dict[str, Any]]:
    cfg = _ensure()
    only_read = cfg["read_only"] if read_only is None else bool(read_only)
    rows = []
    for row in bridge().TOOLS:
        if only_read and row["name"] in WRITE_TOOLS:
            continue
        item = copy.deepcopy(row)
        item["write"] = row["name"] in WRITE_TOOLS
        rows.append(item)
    return rows


def _flatten(result: dict[str, Any]) -> dict[str, Any]:
    """桥返回 `{content: [{type:text,text}], isError}`，原样就是 MCP 的形状。"""
    content = result.get("content")
    if not isinstance(content, list):
        content = [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}]
    return {"content": content, "isError": bool(result.get("isError"))}


def _call(name: str, args: dict[str, Any], base_url: str) -> dict[str, Any]:
    cfg = _ensure()
    if cfg["read_only"] and name in WRITE_TOOLS:
        return {"content": [{"type": "text", "text":
                             "只读模式已开启：这个工具会改画布。"
                             "在「设置 → MCP 服务」里关掉只读再来。"}],
                "isError": True}

    # 桥自己不带地址：它默认读环境变量。这里按「本次请求打进来的端口」指回本机，
    # 不写死 3200——e2e 与用户改端口都靠这个对上。
    target = base_url or f"http://127.0.0.1:{config.PORT}"
    os.environ["LISTENING_API_URL"] = target
    os.environ.setdefault("LISTENING_ALLOW_REMOTE", "0")
    try:
        return _flatten(bridge().call_tool(name, args or {}))
    except Exception as exc:                            # noqa: BLE001  桥里已经兜过一层
        diag.note("mcp_server._call", detail=f"{name}: {exc}")
        return {"content": [{"type": "text", "text": f"调用失败：{exc}"}], "isError": True}


# ------------------------------------------------------------------ 鉴权

def authorize(authorization: str, query_token: str, header_token: str,
              client_host: str) -> tuple[bool, str, str]:
    """返回 (放过?, 原因码, 中文说明)。原因码决定 HTTP 状态，说明直接给客户端看。"""
    cfg = _ensure()
    if not cfg["enabled"]:
        return False, "disabled", ("MCP 服务已关闭。在「设置 → MCP 服务」打开开关后重试。")
    host = str(client_host or "").strip().lower()
    if not cfg["allow_lan"] and host not in LOOPBACK:
        return False, "forbidden", (f"只允许本机访问（来源 {host or '未知'}）。"
                                    "要从局域网连，先在设置里打开「允许局域网访问」。")
    given = ""
    text = str(authorization or "").strip()
    if text:
        given = text.split(None, 1)[1].strip() if " " in text else text
        if text.lower().startswith("bearer "):
            given = text[7:].strip()
    given = given or str(header_token or "").strip() or str(query_token or "").strip()
    want = str(cfg["token"] or "")
    if want:
        if not given:
            return False, "unauthorized", "缺少令牌：请求头加 Authorization: Bearer <token>。"
        if not hmac.compare_digest(given, want):
            return False, "unauthorized", "令牌不对：设置页「访问令牌」里有当前值，可复制或换一个。"
    return True, "", ""


# ------------------------------------------------------------------ JSON-RPC

def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _ok(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _initialize(msg_id: Any, params: dict[str, Any]) -> dict[str, Any]:
    asked = str((params or {}).get("protocolVersion") or "").strip()
    version = asked if asked in PROTOCOLS else PROTOCOLS[0]
    return _ok(msg_id, {
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "title": SERVER_TITLE, "version": __version__},
        "instructions": INSTRUCTIONS,
    })


def handle(message: Any, *, base_url: str = "", client: str = "") -> Optional[dict[str, Any]]:
    """处理一条 JSON-RPC。通知（没有 id）返回 None，调用方回 202。"""
    if not isinstance(message, dict):
        return _error(None, -32600, "请求要是 JSON-RPC 对象")
    msg_id = message.get("id")
    method = str(message.get("method") or "")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    is_note = msg_id is None and method.startswith("notifications/")

    if method == "initialize":
        return _initialize(msg_id, params)
    if is_note or method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return _ok(msg_id, {})
    if method == "tools/list":
        return _ok(msg_id, {"tools": tool_rows()})
    if method == "tools/call":
        name = str(params.get("name") or "").strip()
        if not name:
            return _error(msg_id, -32602, "tools/call 缺 name")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        known = {row["name"] for row in tool_rows()}
        started = time.time()
        if name not in known:
            cfg = _ensure()
            hint = "（只读模式把写工具摘掉了：设置里关掉只读再试）" \
                if name in WRITE_TOOLS and cfg["read_only"] else ""
            bump(name, False, client)
            return _ok(msg_id, {"content": [{"type": "text", "text":
                                            f"没有这个工具：{name}{hint}"}], "isError": True})
        result = _call(name, args, base_url)
        bump(name, not result.get("isError"), client, time.time() - started)
        return _ok(msg_id, result)
    if method in ("resources/list", "prompts/list"):
        # 只做工具，不假装有资源/提示词：说没有比返回半个空壳更让人放心
        return _ok(msg_id, {"resources": []} if method.startswith("resources") else {"prompts": []})
    if not method:
        return _error(msg_id, -32600, "缺 method")
    if is_note:
        return None
    return _error(msg_id, -32601, f"不支持的方法：{method}")


def bump(name: str, ok: bool, client: str, seconds: float = 0.0) -> None:
    """调用计数：界面上的「上次调用」靠它。写盘节流 1 秒，免得每调一次都 fsync。"""
    global _STATS_DIRTY, _STATS_WRITTEN
    with _LOCK:
        cfg = _ensure()
        stats = cfg["stats"]
        stats["calls"] = int(stats.get("calls") or 0) + 1
        if not ok:
            stats["errors"] = int(stats.get("errors") or 0) + 1
        stats["last_at"] = _now()
        stats["last_tool"] = name
        stats["last_client"] = str(client or "")[:60]
        _STATS_DIRTY = True
        now = time.time()
        if now - _STATS_WRITTEN < 1.0:
            return
        try:
            _atomic(cfg)
            _STATS_WRITTEN = now
            _STATS_DIRTY = False
        except OSError as exc:
            diag.note("mcp_server.bump", detail=str(exc))


def flush() -> None:
    """把还没落盘的计数写掉（进程退出 / 测试收尾用）。"""
    global _STATS_DIRTY
    with _LOCK:
        if not _STATS_DIRTY:
            return
        try:
            _atomic(_ensure())
            _STATS_DIRTY = False
        except OSError:
            pass


# ------------------------------------------------------------------ 自检

def selfcheck() -> dict[str, Any]:
    """在进程内跑一遍 initialize + tools/list：不经过网络，证明「开关打开后就真能用」。

    不调任何工具——自检不该产生副作用（生成任务、写画布都不行）。
    """
    cfg = _ensure()
    started = time.time()
    if not cfg["enabled"]:
        return {"ok": False, "detail": "开关是关的：打开后端点才开始接客", "ms": 0,
                "tools": 0, "write_tools": 0}
    try:
        init = handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"protocolVersion": PROTOCOLS[0], "capabilities": {},
                                  "clientInfo": {"name": "selfcheck", "version": "1"}}})
        row = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    except Exception as exc:                            # noqa: BLE001
        return {"ok": False, "detail": f"自检异常：{exc}", "ms": 0, "tools": 0, "write_tools": 0}
    tools = ((row or {}).get("result") or {}).get("tools") or []
    info = ((init or {}).get("result") or {}).get("serverInfo") or {}
    ok = bool(info) and bool(tools)
    detail = (f"握手成功：{info.get('title') or info.get('name')} v{info.get('version')}"
              f" · 开放 {len(tools)} 个工具") if ok else "握手没有拿到 serverInfo / 工具清单"
    if cfg["read_only"]:
        detail += f"（只读模式，{len(WRITE_TOOLS)} 个写工具已隐藏）"
    return {"ok": ok, "detail": detail, "ms": int((time.time() - started) * 1000),
            "tools": len(tools), "write_tools": 0 if cfg["read_only"] else len(WRITE_TOOLS),
            "protocol": ((init or {}).get("result") or {}).get("protocolVersion", "")}
