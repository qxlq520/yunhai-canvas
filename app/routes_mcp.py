# -*- coding: utf-8 -*-
"""MCP 服务的 HTTP 门面：开关配置 + JSON-RPC 端点（`/api/mcp`）。

两件事分得很开：
- `/api/mcp/config`、`/api/mcp/token`、`/api/mcp/rotate`、`/api/mcp/selfcheck`
  —— 都是**设置页**在用，本机操作，管开关。
- `POST /api/mcp` —— **外面 AI 在用的** JSON-RPC 端点（MCP Streamable HTTP）。
  鉴权、只读、来源限制全在 `mcp_server.authorize` / `handle` 里，这里只翻译状态码。

为什么不把工具逻辑写在这个文件：stdio 模式（`scripts/listening_bridge.py mcp`）
也要用同一份工具表。复制一份到这里，就会变成「两处都说是权威」——上一批刚因为
四个入口各写一份返工过。
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import config, mcp_server

router = APIRouter()

LOOPBACK = mcp_server.LOOPBACK


def _client(request: Request) -> str:
    return str(getattr(request.client, "host", "") or "")


def _loopback(request: Request) -> bool:
    return _client(request).strip().lower() in LOOPBACK


def _base_url(request: Request) -> str:
    """MCP 拆解出来的工具调用都要打回本机 REST：按「这次请求打进来的端口」拼回环地址。"""
    port = request.url.port or 80
    return f"http://127.0.0.1:{port}"


def _rpc_error(status: int, code: int, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": None,
                         "error": {"code": code, "message": message}},
                        status_code=status, headers=headers or {})


# --------------------------------------------------------------- JSON-RPC 端点

@router.post("/api/mcp")
@router.post("/mcp")
async def mcp_endpoint(request: Request):
    """MCP Streamable HTTP：一条 POST 进来，一条 JSON 出去（不落 SSE 长连接）。

    无状态：不校验 `Mcp-Session-Id`（发一个给客户端存着，但我们不依赖它）。
    这样进程重启后老客户端不会因为会话号对不上而卡死。
    """
    auth = request.headers.get("authorization", "")
    token = request.headers.get("x-mcp-token", "")
    allowed, reason, detail = mcp_server.authorize(
        auth, request.query_params.get("token", ""), token, _client(request))
    if not allowed:
        if reason == "disabled":
            # 规范允许：服务器不存在就是 404，客户端会显示「连不上」而不是无限重试
            return _rpc_error(404, -32000, detail)
        if reason == "forbidden":
            return _rpc_error(403, -32000, detail)
        return _rpc_error(401, -32000, detail,
                          {"WWW-Authenticate": 'Bearer realm="mcp"'})

    try:
        payload = await request.json()
    except Exception:                                   # noqa: BLE001  非法 JSON 也要按协议回错
        return _rpc_error(400, -32700, "请求体不是合法 JSON")

    base = _base_url(request)
    client = _client(request)
    batch = isinstance(payload, list)
    items = payload if batch else [payload]

    def run_all() -> list[dict[str, Any]]:
        """工具调用是**阻塞**的（桥用 urllib 打回本机 REST）。

        所以必须丢到线程池里跑：本端点是 async，直接在事件循环里调会把回环请求
        一起堵死——自己等自己，最后客户端只看到超时。这一条踩过一次，别改回去。
        """
        rows = []
        for item in items:
            result = mcp_server.handle(item, base_url=base, client=client)
            if result is not None:
                rows.append(result)
        return rows

    out = await run_in_threadpool(run_all)
    if not out:
        # 整批都是通知（initialize 之后客户端必发 notifications/initialized）
        return Response(status_code=202)

    headers = {}
    if not batch and isinstance(payload, dict) and payload.get("method") == "initialize":
        headers["Mcp-Session-Id"] = uuid.uuid4().hex
    return JSONResponse(out if batch else out[0], headers=headers)


@router.get("/api/mcp")
@router.get("/mcp")
def mcp_get():
    """GET 是给 SSE 流留的：我们不开长连接，按规范回 405 + Allow。"""
    return JSONResponse({"error": "这个端点只接 POST（JSON-RPC）；没有 SSE 流。"},
                        status_code=405, headers={"Allow": "POST"})


# --------------------------------------------------------------- 设置页接口

def _payload(request: Request) -> dict:
    """设置页要的完整视图：开关状态 + 地址 + 片段。

    GET 和 POST 必须回**同一个形状**：界面每次改完都用响应重画，POST 少几个字段
    就会把地址与配置片段刷成「—」（这一条在浏览器里踩过一次）。
    """
    data = mcp_server.view()
    base = f"http://127.0.0.1:{request.url.port or 80}"
    token = mcp_server.token_plain()
    # token 字段永远遮蔽（截图、日志、别人凑过来看屏幕都不该泄露）；
    # 明文只出现在「本机请求拿到的片段」里——那段是要粘到客户端去的，遮蔽了就没用。
    data["token"] = mcp_server.mask_token(token)
    shown = token if _loopback(request) else mcp_server.mask_token(token)
    data["url"] = base + "/api/mcp"
    data["url_with_token"] = f"{base}/api/mcp?token={shown}"
    data["snippet"] = _snippet(base + "/api/mcp", shown)
    data["stdio_command"] = _stdio_command()
    return data


@router.get("/api/mcp/config")
def get_config(request: Request):
    return _payload(request)


@router.post("/api/mcp/config")
def set_config(request: Request, payload: dict = Body(default={})):
    try:
        mcp_server.update(payload)
    except mcp_server.ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _payload(request)


@router.get("/api/mcp/token")
def get_token(request: Request):
    """真令牌只在回环请求上回明文：设置页要「复制」；别的地方只看遮蔽值。"""
    if not _loopback(request):
        raise HTTPException(status_code=403,
                            detail="令牌只能在本机显示。远端连接请在服务端设置页复制。")
    return {"token": mcp_server.token_plain()}


@router.post("/api/mcp/rotate")
def rotate_token():
    return {"token": mcp_server.rotate()}


@router.post("/api/mcp/selfcheck")
def selfcheck():
    return mcp_server.selfcheck()


# --------------------------------------------------------------- 片段拼接

def _snippet(url: str, token: str) -> str:
    """给 Claude Desktop / Cursor 直接粘贴的配置。

    两家字段名不同（`mcpServers` 一样，传输类型一个写 `type: http`、一个认 `url`），
    写一份两边都能读的：多出来的键会被忽略，缺的才是问题。
    """
    return json.dumps({"mcpServers": {"yunhai-canvas": {
        "type": "http",
        "url": url,
        "headers": {"Authorization": f"Bearer {token}"},
    }}}, ensure_ascii=False, indent=2)


def _stdio_command() -> str:
    """客户端不支持 http 时的退路：让它自己起 stdio 桥（不用打开开关）。"""
    script = config.ROOT / "scripts" / "listening_bridge.py"
    return f'python "{script}" mcp'
