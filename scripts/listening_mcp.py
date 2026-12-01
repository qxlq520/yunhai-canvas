# -*- coding: utf-8 -*-
"""使用官方 MCP Python SDK 承载画布接入桥的 stdio server。

协议、JSON-RPC、stdio framing、通知与工具输入校验都由 SDK 负责；
本模块只把 ``listening_bridge`` 的工具表与 handler 适配到 SDK 类型。
"""
from __future__ import annotations

import asyncio
from typing import Any

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from listening_bridge import SERVER_INFO, TOOLS, call_tool


INSTRUCTIONS = (
    "【云海画布】工具操作的是用户眼前这一屏画布（内存实时状态），不是磁盘文件。\n"
    "① 改之前先读：canvas_state / canvas_selection / node_get，不要凭记忆操作。\n"
    "② 画布页没开时报错是正常的：先 canvas_open 打开，再重试；不要改用 REST 写工具硬写。\n"
    "③ 提示词必须写在生成节点自身（flow_create / flow_batch 已代劳）；"
    "连一条提示词卡过去不会把文字带进生成，上游只传素材。\n"
    "④ 批量优先：多镜头用 flow_batch 一次建链，参数用 node_set_params 批量刷，"
    "生成用 node_generate_many 批量点，别逐个节点往返。\n"
    "⑤ 生成是异步的：提交后只能说「已提交」，用 task_wait 等出结果再看产物；"
    "task_wait 返回 timeout 表示还在跑，不是失败。\n"
    "⑥ 顺序：建 → 设参数 → 生图 → 等 → 生视频 → 等。跳过「等」是最常见的失败原因。\n"
    "⑦ 多屏时用 client_id 指定；指定了却不在线会直接报错，不要改投别的屏。\n"
    "⑧ 删除前说明删哪些、影响哪些连线；用户没要求就别删。"
)


def build_server() -> Server:
    server = Server(
        SERVER_INFO["name"],
        version=SERVER_INFO["version"],
        instructions=INSTRUCTIONS,
    )

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return [types.Tool(**row) for row in TOOLS]

    @server.call_tool()
    async def call_tool_handler(name: str, arguments: dict[str, Any]):
        result = call_tool(name, arguments)
        content = [
            types.TextContent(type="text", text=item.get("text", ""))
            for item in result.get("content", [])
            if item.get("type") == "text"
        ]
        if result.get("isError"):
            return types.CallToolResult(content=content, isError=True)
        return content

    return server


async def serve_stdio() -> None:
    server = build_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


def run() -> None:
    asyncio.run(serve_stdio())
