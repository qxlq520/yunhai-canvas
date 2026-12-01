# -*- coding: utf-8 -*-
"""AI 助手侧栏的后端：配置、绑定、会话与对话通道。

这一层只做三件事：
1. 把 `app/agent_store.py` 的落盘结果按前端契约包成响应；
2. **守住 Key**：任何出口都不带 key 本体；
3. 把 provider 的正文增量边收边切，推成**结构化事件流**（阶段 2）。

事件协议在 `app/agent_protocol.py`：正文走 `type=text`，工具块一闭合就变成
`type=step`。切在服务端而不是浏览器，是因为工具卡片要在流式过程中就出现——
等整段回答结束再切，用户会有十几秒完全看不到进展（见该模块的模块注释）。

`text` 事件同时带一份 `choices[0].delta.content`，老前端不改也能跑。

注意 SSE 已经发出 200 之后就没法再用状态码报错了，所以 provider 失败要写成
一条 `data: {"type": "error", ...}` 再收尾——前端 `send()` 里会接住。
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import StreamingResponse

from . import agent_approval as approval
from . import agent_context
from . import agent_events
from . import agent_files
from . import agent_mentions
from . import agent_pipelines
from . import agent_protocol as proto
from . import agent_providers as providers
from .agent_providers import openai_http as openai_provider
from . import agent_store
from . import agent_threads
from . import agent_vision
from . import canvas_store
from . import comfy, diag, error_hints, tasks as task_store
from . import skill_executor
from .skill_executor import SkillError

router = APIRouter(tags=["agents"])


def _public_or_404(agent_id: str) -> dict[str, Any]:
    agent = agent_store.get_agent(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"找不到助手 {agent_id}")
    return agent


def _raw_or_404(agent_id: str) -> dict[str, Any]:
    agent = agent_store.get_agent(agent_id, raw=True)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"找不到助手 {agent_id}")
    return agent


@router.get("/api/agents")
def list_agents():
    return {"agents": [_with_model_options(a) for a in agent_store.list_agents()],
            "tools": agent_store.TOOL_GROUPS}


def _with_model_options(agent: dict[str, Any]) -> dict[str, Any]:
    """给前端补一份模型下拉（名字 + 模态标签）。

    为什么要补：`agent.models` 只在「手填模型名」的模式里有值；一旦关联了
    「设置 → 模型接入」，真实可用的模型名在 provider_store 里，前端拿到的是空
    列表 → 画布面板的模型下拉永远显示「（未设置模型）」，任务台干脆没有下拉。
    用户说的「这个模型怎么没有自己选择的地方」就是这一条。
    """
    row = dict(agent)
    try:
        options = openai_provider.model_options(row)
    except Exception as exc:            # noqa: BLE001 - 下拉缺失不该打挂助手列表
        diag.note("agents.model_options", exc)
        options = []
    row["model_options"] = options
    if options:
        row["models"] = [str(item.get("name") or "") for item in options]
    # 上下文窗口与预算由模型元数据决定（见 agent_context）：界面要能显示
    # 「这个模型窗口多大、正文能读多少字、这个数字从哪来」，否则用户只会看到
    # 稿子被截断，却不知道该去改哪一项。
    want = str(row.get("model_ref") or "")
    try:
        row["context"] = agent_context.summary(row, want)
    except Exception as exc:            # noqa: BLE001 - 摘要缺失不该打挂助手列表
        diag.note("agents.context_summary", exc)
        row["context"] = {}
    return row


@router.post("/api/agents")
def create_agent(payload: dict = Body(default={})):
    try:
        agent = agent_store.upsert(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"agent": agent}


@router.put("/api/agents/{agent_id}")
def update_agent(agent_id: str, payload: dict = Body(default={})):
    if not agent_store.get_agent(agent_id, raw=True):
        raise HTTPException(status_code=404, detail=f"找不到助手 {agent_id}")
    try:
        agent = agent_store.upsert(payload, agent_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"agent": agent}


# 必须在 `/api/agents/{agent_id}` 之前注册：FastAPI 按注册顺序匹配，
# 否则 DELETE /api/agents/events 会被当成「删一个 id 为 events 的助手」→ 404。
@router.delete("/api/agents/events")
def clear_events(canvas_id: str = Query("")):
    return {"ok": True, "removed": agent_events.clear(canvas_id)}


@router.delete("/api/agents/{agent_id}")
def delete_agent(agent_id: str):
    if not agent_store.get_agent(agent_id, raw=True):
        raise HTTPException(status_code=404, detail=f"找不到助手 {agent_id}")
    agent = agent_store.soft_delete(agent_id)
    return {"ok": True, "agent": agent}


@router.post("/api/agents/{agent_id}/test")
async def test_agent(agent_id: str, payload: dict = Body(default={})):
    agent = _raw_or_404(agent_id)
    model = str(payload.get("model") or "")
    result = await providers.test(agent, model)
    return {"ok": bool(result.get("ok")), "latency_ms": int(result.get("latency_") or 0),
            "model": result.get("model") or "", "preview": result.get("preview") or "",
            "reason": result.get("reason") or ""}


@router.get("/api/agents/state")
def get_state(canvas_id: str = Query(default="")):
    data = agent_store.state_for(canvas_id)
    agent_id = str(data.get("agent_id") or "")
    if canvas_id and agent_id:
        # 会话线程化之后，「上一轮对话」= 当前线程的消息，不再是唯一的 session
        box = agent_threads.list_threads(canvas_id, agent_id)
        data["threads"] = box["threads"]
        data["thread_id"] = box["current"]
        data["messages"] = agent_threads.load_messages(canvas_id, agent_id, box["current"])
    else:
        data["threads"] = []
        data["thread_id"] = ""
    data["agents"] = [_with_model_options(a) for a in (data.get("agents") or [])]
    return data


@router.post("/api/agents/bind")
def bind_agent(payload: dict = Body(default={})):
    canvas_id = str(payload.get("canvas_id") or "")
    agent_id = str(payload.get("agent_id") or "")
    try:
        return agent_store.bind(canvas_id, agent_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"找不到助手 {exc.args[0]}") from exc


@router.post("/api/agents/session")
def save_session(payload: dict = Body(default={})):
    canvas_id = str(payload.get("canvas_id") or "")
    agent_id = str(payload.get("agent_id") or "")
    thread_id = str(payload.get("thread_id") or "")
    messages = payload.get("messages") or []
    if not isinstance(messages, list):
        raise HTTPException(status_code=400, detail="messages 必须是数组")
    saved = agent_threads.save_messages(canvas_id, agent_id, messages, thread_id)
    return {"ok": True, "saved": saved}


@router.post("/api/agents/session/clear")
def clear_session(payload: dict = Body(default={})):
    canvas_id = str(payload.get("canvas_id") or "")
    agent_id = str(payload.get("agent_id") or "")
    cleared = agent_threads.clear_all(canvas_id, agent_id)
    return {"ok": True, "cleared": cleared}


# ------------------------------- 会话线程 -------------------------------

def _thread_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"找不到会话 {exc.args[0]}") from exc


@router.get("/api/agents/threads")
def list_threads(canvas_id: str = Query(""), agent_id: str = Query("")):
    return _thread_call(agent_threads.list_threads, canvas_id, agent_id)


@router.post("/api/agents/threads")
def create_thread(payload: dict = Body(default={})):
    return _thread_call(agent_threads.create, str(payload.get("canvas_id") or ""),
                        str(payload.get("agent_id") or ""), str(payload.get("title") or ""))


@router.post("/api/agents/threads/switch")
def switch_thread(payload: dict = Body(default={})):
    return _thread_call(agent_threads.switch, str(payload.get("canvas_id") or ""),
                        str(payload.get("agent_id") or ""), str(payload.get("thread_id") or ""))


@router.post("/api/agents/threads/rename")
def rename_thread(payload: dict = Body(default={})):
    return _thread_call(agent_threads.rename, str(payload.get("canvas_id") or ""),
                        str(payload.get("agent_id") or ""), str(payload.get("thread_id") or ""),
                        str(payload.get("title") or ""))


@router.post("/api/agents/threads/delete")
def delete_thread(payload: dict = Body(default={})):
    return _thread_call(agent_threads.delete, str(payload.get("canvas_id") or ""),
                        str(payload.get("agent_id") or ""), str(payload.get("thread_id") or ""))


@router.get("/api/agents/threads/messages")
def thread_messages(canvas_id: str = Query(""), agent_id: str = Query(""),
                    thread_id: str = Query("")):
    """取某条线程的消息。任务台在侧栏里点一下就切，不必再整页刷新。"""
    if not canvas_id or not agent_id or not thread_id:
        raise HTTPException(status_code=400, detail="canvas_id / agent_id / thread_id 都要给")
    rows = agent_threads.load_messages(canvas_id, agent_id, thread_id)
    return {"messages": rows, "thread_id": thread_id}


@router.get("/api/agents/threads/search")
def search_threads(q: str = Query(""), limit: int = Query(30)):
    """全局助手搜索框：跨全部画布找命中的消息，点结果直接跳到那条会话。"""
    return _thread_call(agent_threads.search, q, limit)


@router.get("/api/agents/threads/overview")
def threads_overview(limit: int = Query(20)):
    """任务台左栏数据：全部画布的会话，按画布分组。

    标题得在这里拼：会话只存了 `canvas::agent` 键，光靠 id 认不出是哪一摊事。
    画布被删了也照样列（title 回退成「已删除画布」）——会话历史不该跟着消失。
    """
    box = _thread_call(agent_threads.overview, max(1, min(int(limit or 20), 60)))
    try:
        canvases = {str(row.get("id")): row for row in canvas_store.list_canvases()}
    except Exception:  # noqa: BLE001  画布目录坏了不能把会话总览一起打挂
        canvases = {}
    agents = {str(row.get("id")): row for row in agent_store.list_agents(include_disabled=True)}
    for group in box.get("groups") or []:
        canvas = canvases.get(str(group.get("canvas_id"))) or {}
        agent = agents.get(str(group.get("agent_id"))) or {}
        group["canvas_title"] = str(canvas.get("title") or "已删除画布")
        group["canvas_icon"] = str(canvas.get("icon") or "🎬")
        group["canvas_missing"] = not canvas
        group["agent_name"] = str(agent.get("name") or "助手")
    return box


# ------------------------------- 运行日志 -------------------------------
# 全部用普通 def：里面是同步文件读写，放 async def 会卡事件循环（R7）。

@router.get("/api/agents/events")
def list_events(canvas_id: str = Query(""), level: str = Query(""), limit: int = Query(120)):
    return agent_events.list_events(canvas_id=canvas_id, level=level, limit=limit)


@router.post("/api/agents/events")
def add_event(payload: dict = Body(default={})):
    row = agent_events.record(
        level=str(payload.get("level") or "info"), kind=str(payload.get("kind") or "note"),
        text=str(payload.get("text") or ""), canvas_id=str(payload.get("canvas_id") or ""),
        tool=payload.get("tool"), ok=payload.get("ok"), ms=payload.get("ms"),
        detail=payload.get("detail"))
    return {"ok": True, "event": row}


def _log_chat(canvas_id: str, agent: dict[str, Any], started: float, chars: int, error: str) -> None:
    """把这一轮对话的结局写进运行日志（同步 IO，调用方负责扔线程池）。"""
    ms = int((time.time() - started) * 1000)
    name = str(agent.get("name") or agent.get("type") or "助手")
    if error:
        agent_events.record("error", "chat.error", f"{name} 回复失败：{error}",
                            canvas_id=canvas_id, ms=ms, agent=name)
    else:
        agent_events.record("info", "chat.done", f"{name} 回复完成（{chars} 字）",
                            canvas_id=canvas_id, ms=ms, agent=name)


def sse(obj: dict) -> bytes:
    # `data: ` 前缀不能省：前端 send() 是 `if (!line.startsWith('data:')) continue;`
    # 逐条跳过的，少了前缀整条流都会被静默丢弃——界面上就是一个字都不出来。
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def _pick_agent(agent_id: str, canvas_id: str) -> dict[str, Any]:
    """按 id 取；没给 id 就取本画布绑定的那个；再退而取第一个可用助手。

    全局助手在所有页面可唤起，非画布页没有 canvas_id 绑定——若此时不回退，
    用户在首页/应用页提问只会拿到 400，体验断裂。只有在「一个助手都没配」
    时才抛 400（保留原有语义，让管理界面提示先去配置）。
    """
    agent = agent_store.get_agent(agent_id, raw=True) if agent_id else None
    if agent is None and canvas_id:
        agent = agent_store.get_agent(agent_store.binding_of(canvas_id), raw=True)
    if agent is None:
        rows = agent_store.list_agents()          # 只取 enabled 且未删除的
        if rows:
            agent = agent_store.get_agent(str(rows[0].get("id") or ""), raw=True)
    if agent is None:
        raise HTTPException(
            status_code=400,
            detail="还没有配置可用的助手：先在画布上的 AI 助手面板点齿轮新建助手，"
                   "并在助手设置里关联「设置 → 模型接入」登记的文本模型；"
                   "模型还没登记就先到「设置 → 模型接入」添加连接和模型。",
        )
    return agent


def _with_tool_protocol(context: str, canvas_id: str) -> str:
    """把工具协议追加到画布上下文尾部。

    以前上下文只有「画布概览 + 节点清单」，模型从没收到过工具名与参数格式，只能
    凭先验猜 —— 猜出 `canvas.get` / `read_node` 这类不存在的名字，或者漏参数，
    用户看到的就是「一问就报错」。协议说明放在服务端拼，好处是唯一来源：前端
    换实现、老版本前端、第三方面板拿到的都是同一份契约。

    用 `dual=True` 而不是在「原生函数调用」和「文本围栏」之间二选一：这里拼
    context 时 provider 还没跟上游握手，不知道这一轮 tools 会不会被拒。写死
    围栏会和 provider 的 NATIVE_HINT 打架，模型折中成 ```json 代码块，前端
    既执行不了、又把它原样贴出来（2026-11-23 现场）。
    """
    if not canvas_id:
        return context            # 非画布会话不该被工具协议污染
    if "【画布工具协议】" in context or "【工具调用规则】" in context:
        return context            # 前端自己塞过就不再叠加，省 token
    doc = proto.protocol_doc(agent_store.TOOL_GROUPS, dual=True)
    return (context + "\n\n" + doc).strip() if context else doc


def _with_pipelines(context: str) -> str:
    """把「这台机器上定了哪几步、每步用哪家厂商」拼进上下文。

    不拼这一段，配置就只是设置页里的一张表：模型仍在自由发挥步骤名与引擎，
    用户在配置里换的厂商根本不会被读到。拼在工具协议之后，是因为它约束的是
    「按什么顺序做什么」，比单个工具的用法更靠后一层。
    """
    doc = agent_pipelines.context_doc()
    if not doc or agent_pipelines.CONTEXT_HEAD in context:
        return context
    return (context + "\n\n" + doc).strip() if context else doc


def _with_named_skills(context: str, message: str, skill_ids: Any = None) -> str:
    """用户点名 / 前端挂载了某些技能时，把它们的完整配方注入上下文。

    `context_doc` 现在只列技能名与一句说明（技能太多时正文不能全塞进系统提示）。
    但用户说「用 h3-storyboard 把这段剧本拆成分镜」、或在助手栏挂了某个技能时，
    模型需要真正的配方正文，所以在这里补（显式挂载最多 3 条 + 文本点名最多 2 条，
    避免一次塞爆）。显式挂载优先：前端选择器给的是权威 id，不做模糊匹配。
    """
    wanted: list[str] = []
    if isinstance(skill_ids, list):
        wanted.extend(str(x).strip() for x in skill_ids if str(x).strip())
    text = str(message or "")
    if not wanted and (not text or len(text) > 4000):
        return context
    try:
        data = agent_pipelines.load()
    except Exception as exc:  # noqa: BLE001 - 读配置失败不该挡住聊天
        diag.note("agents.named_skills", exc)
        return context
    rows = [row for row in (data.get("skills") or []) if isinstance(row, dict)]
    picked: list[tuple[dict[str, Any], str]] = []
    seen: set[str] = set()
    for want in wanted[:3]:
        # 前端从 /api/agents/skills 拿的是注册表 id（skill.pipe-xxx），
        # 存库里的裸 id 是 xxx；两种写法都认。
        bare = want[len(skill_executor.SKILL_PREFIX):] if want.startswith(
            skill_executor.SKILL_PREFIX) else want
        if bare.startswith("pipe-"):
            bare = bare[5:]
        for row in rows:
            sid = str(row.get("id") or "").strip()
            if sid and sid in (want, bare, skill_executor.SKILL_PREFIX + sid) and sid not in seen:
                picked.append((row, "用户挂载"))
                seen.add(sid)
                break
    if text and len(text) <= 4000:
        named = 0
        for row in rows:
            if named >= 2:
                break
            name = str(row.get("name") or "").strip()
            sid = str(row.get("id") or "").strip()
            if sid in seen:
                continue
            if (name and name in text) or (sid and sid in text):
                picked.append((row, "用户点名"))
                seen.add(sid)
                named += 1
    if not picked:
        return context
    blocks: list[str] = []
    for row, source in picked:
        body = str(row.get("prompt") or "").strip()[:agent_pipelines.SKILL_IN_CONTEXT]
        if not body:
            continue
        blocks.append("【技能配方 · " + str(row.get("name") or row.get("id"))[
            :40] + "（" + source + "，按这份执行）】\n" + body)
    if not blocks:
        return context
    return (context + "\n\n" + "\n\n".join(blocks)).strip() if context else "\n\n".join(blocks)


def _has_images(attachments: Any) -> bool:
    """本轮附件里有没有图片（决定要不要提示「模型看不了图」）。

    类型判定走 `agent_files.kind_of`：上传接口对认不出的文件一律给
    `kind="file"`，只看 kind 的话「粘进来一张没有扩展名之外的图」会被当成
    「没有图片」→ 不挑视觉模型 → 图白传了，还不报错。
    """
    if not isinstance(attachments, list):
        return False
    return any(isinstance(item, dict) and agent_files.kind_of(item) == "image"
               for item in attachments)


def _attachment_digest(attachments: Any, plan: dict | None = None) -> str:
    """把聊天框上传的附件整理成模型能读的清单。

    图片/音频/视频本身是本地 `/assets/...` 地址，模型能不能拿到像素由
    `agent_vision` / `agent_files` 单独一条腿负责；这里始终留一份**文字清单**，
    这样即使附件没发出去（纯文本模型 / 上游拒收），助手也知道它的名字、类型和
    可引用地址，prompt.set 里要用哪个文件名不会瞎猜。

    `plan` 是 `agent_files.describe()` 的结果：每个附件后面接一句「正文已读入」
    「已抽 3 帧」「当前模型的接入配置里没勾音频，这段声音它听不到」。计划与清单
    必须同源——分两处写就会出现「清单说发了、其实没发」这种最难查的错。
    """
    if not isinstance(attachments, list) or not attachments:
        return ""
    notes = (plan or {}).get("notes") or {}
    lines = []
    for item in attachments[:12]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("filename") or "附件")
        # 不信前端给的 kind：上传接口对 .docx 之类老记录里是 "file"，
        # 按后缀重判一次，清单和 describe() 的结论才不会各说一套。
        kind = agent_files.kind_of(item)
        url = str(item.get("url") or "")
        comfy = str(item.get("comfy_name") or "")
        size = int(item.get("size") or 0)
        bits = [f"- {name}（{kind}，{size} 字节）"]
        note = str(notes.get(name) or "")
        if note:
            bits.append(note)
        if url:
            bits.append(f"本地地址：{url}")
        if comfy:
            bits.append(f"ComfyUI 文件名：{comfy}")
        lines.append("  ".join(bits))
    return "【用户本次上传的附件】\n" + "\n".join(lines) if lines else ""


def _text_blocks(plan: dict | None) -> str:
    """文字 / 文档类附件的正文，原样贴进消息里。

    什么模型都吃文本，所以这一块**不看模型能力**：一个纯文本模型照样能读
    剧本 `.txt` / `.docx`，没有任何理由因为「不支持多模态」连正文都不给它。

    docx 走 `agent_files` 里的 XML 解析，不额外引依赖；`_read_text` 已经
    丢掉了排版标签，这里只负责按「〈文件名〉+ 正文」分段，让模型知道
    每一段出自哪份稿子 —— 提示词合集和剧本是两份完全不同的东西，
    混成一段它会拿分镜规则去当人物设定读。
    """
    rows = (plan or {}).get("texts") or []
    if not rows:
        return ""
    parts = ["【附件正文】（用户上传的文档 / 文字文件；超出本轮上下文预算的部分会被截断，截断处有说明）"]
    for name, body in rows:
        parts.append(f"〈{name}〉\n{body}")
    return "\n\n".join(parts)


def _compose_message(message: str, results: list, attachments: Any = None,
                     vision_note: str = "", switch_note: str = "",
                     refs: str = "", image_note: str = "",
                     plan: dict | None = None) -> str:
    """把上一轮的工具结果整理成摘要，接在这次输入前面。

    只进这一轮输入、不进会话正文：用户翻记录时不该被一串花括号糊住，
    模型读「第 2 步失败：找不到节点」也比读嵌套 JSON 准。

    `refs` 是聊天框 `@` 点名的节点/素材清单（见 agent_mentions）。它排在上传
    附件前面：先给「说的是哪个对象」，再给「这次还传了什么」，模型读起来才是
    从指代到素材的顺序。`image_note` 必须紧跟 `refs` 之后 —— 它说的是「清单里
    哪几条有图、第几张对应第几条」，离得太远模型就对不上号了。
    """
    heads = [x for x in (switch_note, vision_note, refs, image_note,
                         _attachment_digest(attachments, plan),
                         _text_blocks(plan)) if x]
    digest = proto.result_digest(results)
    if digest:
        heads.append(digest)
    if heads:
        message = ("\n".join(heads) + ("\n\n" + message if message.strip() else "")).strip()
    if not message.strip():
        raise HTTPException(status_code=400, detail="消息是空的")
    return message


def _tally(event: dict, counts: dict) -> None:
    """chars 只算用户真正看得见的正文，工具块不算进日志。"""
    if event.get("type") == "step":
        counts["steps"] += 1
    elif event.get("type") == "text":
        counts["chars"] += len(str(event.get("delta") or ""))


def _media_round(agent: dict[str, Any], model: str, attachments: Any,
                 mentions: Any) -> dict[str, Any]:
    """本轮给模型带什么附件：图片、视频抽帧、音频、文字正文，以及没带成的解释。

    三种来路：
      * 本轮上传的附件（图 / 视频 / 音频 / 文本）；
      * `@` 点名的图片节点 / 素材 —— 过去只发文字清单，于是用户 @ 了一个图片
        节点，助手仍回「我看不到图片内容，工具只返回元数据」。它没撒谎：
        `node.get` 的返回值里确实没有像素，而工具通道（OpenAI tool message）
        只能带文本。唯一能把像素送到模型眼前的位置就是**用户消息**。

    决定权交回模型声明（接入页勾的领域），不再只按名字猜：
      * 勾了「图片」→ 图片 + 视频抽的帧都发；
      * 勾了「音频」→ 音频按 input_audio 发；
      * 一个都没勾 → 一张也不发，但文本正文照读（那是能力无关心）。

    返回的字段直接喂 `_compose_message` 与 `chat_stream`：提示文案和附件必须由
    同一处决定，分开写就会出现「说了在看图、其实一张没发」这种最难查的错。
    """
    has_attach = _has_images(attachments)
    has_ref = agent_vision.has_ref_images(mentions)
    has_video = agent_files.has_videos(attachments)
    out = {"model": model, "images": [], "audios": [], "switch_note": "",
           "vision_note": "", "image_note": "", "plan": {}}
    needs_vision = has_attach or has_ref or has_video
    if not needs_vision:
        # 没有图也没有视频：不用为「看画面」换模型，文字与音频照旧按原模型的能力走
        out["plan"] = agent_files.describe(
            attachments, vision=False,
            audio=agent_vision.supports_audio(agent, model),
            budget=agent_context.doc_chars(agent, model))
        out["audios"] = [f"data:audio/{fmt};base64,{body}"
                         for _, body, fmt in out["plan"]["audios"]]
        return out

    picked, was = agent_vision.pick_model(agent, model)
    out["model"] = picked
    if was:
        out["switch_note"] = f"（本轮带了图片，已从 {was} 切到 {picked} 读图。）"
    vision = agent_vision.supports_images(agent, picked)
    out["plan"] = agent_files.describe(
        attachments, vision=vision, audio=agent_vision.supports_audio(agent, picked),
        budget=agent_context.doc_chars(agent, picked))
    out["audios"] = [f"data:audio/{fmt};base64,{body}"
                     for _, body, fmt in out["plan"]["audios"]]
    if not vision:
        # 纯文本模型：一张也不发，但必须明说，否则助手会对着清单硬编观后感。
        out["vision_note"] = agent_vision.text_only_note(agent, picked)
        return out
    # 顺序跟文字清单一致：`@` 引用的清单排在最前，所以它们的图也先占位；
    # 上传的附件图在正文里靠后，补剩下的名额。超上限时宁可丢附件图，也别丢
    # 用户亲手 @ 的那张 —— 他 @ 就是为了让模型看它。
    shots = agent_vision.build_ref_images(mentions, agent_vision.MAX_IMAGES)
    images = [data for _, data in shots]
    labels = [label for label, _ in shots]
    if has_attach:
        room = agent_vision.MAX_IMAGES - len(images)
        if room > 0:
            for label, data in agent_vision.build_labeled(attachments, room):
                images.append(data)
                labels.append(label)
    # 视频帧排在附件图之后：它代表的是「整段画面」，而用户亲手传的图更具体
    frames = out["plan"]["frames"]
    if frames:
        room = agent_vision.MAX_IMAGES + agent_files.MAX_FRAMES - len(images)
        for _name, label, data in frames[:max(0, room)]:
            images.append(data)
            labels.append(label)
    if labels:
        # 不能用「清单第 N 条」来指代：清单里同时有视频节点时序号会和图片错位，
        # 模型就会把参考图 A 的脸写到节点 B 上 —— 这种错用户看不出来，只会觉得
        # 「生成的怎么不像」。所以每张图都直接标 id + 名字。
        out["image_note"] = (
            "【已附图片】共 %d 张图随本条消息附上，按顺序对应：%s。"
            "直接看图回答，不要再调 node.get 去要像素（工具只返回元数据，给不了图）。"
            % (len(images), "；".join(
                f"图{i + 1} → {label}" for i, label in enumerate(labels))))
    out["images"] = images
    return out


# 兼容老名字：单测与别处还按 `_vision_round` 找它，语义已经扩成「附件」了
_vision_round = _media_round


async def _event_stream(agent: dict[str, Any], message: str, history: list,
                        model: str, context: str, canvas_id: str,
                        permission: dict[str, Any] | None = None,
                        images: list[str] | None = None,
                        audios: list[str] | None = None):
    """边收边切，逐帧推出 text / step / done。"""
    started = time.time()
    counts = {"chars": 0, "steps": 0}
    parser = proto.ToolStreamParser()
    try:
        async for chunk in providers.stream(agent, message, history, model, context,
                                            permission, images, audios):
            for event in parser.feed(chunk):
                _tally(event, counts)
                yield sse(event)
        for event in parser.close():
            _tally(event, counts)
            yield sse(event)
        yield sse({"type": "done", "steps": counts["steps"]})
        await asyncio.to_thread(_log_chat, canvas_id, agent, started, counts["chars"], "")
    except providers.ProviderError as exc:
        # 200 已经发出去了：错误只能走流内的 error 事件，前端会就地报错
        await asyncio.to_thread(_log_chat, canvas_id, agent, started, counts["chars"], str(exc))
        yield sse({"type": "error", "error": str(exc)})


@router.get("/api/agents/syscheck")
def syscheck(limit: int = Query(default=3, ge=1, le=10)):
    """agent 自诊断（学 dsh 的 deploy_check 思路）：只读体检，facts + 有序问题清单。

    以前生成失败时助手只能说「失败了」，用户还得自己去任务中心翻原因。
    这里把执行端状态、队列积压、最近失败任务聚成一份只读快照，每条问题都带
    一句「怎么修」（复用 error_hints 的模式库），助手调 sys.check 就能按单处理，
    不用再猜。
    """
    problems: list[dict[str, Any]] = []
    facts: dict[str, Any] = {}

    # 1) 执行端在线与队列：拿不到快照就是执行端无响应，这是第一优先级问题。
    try:
        snapshot = comfy.queue_snapshot()
        running = len(snapshot.get("queue_running") or [])
        pending = len(snapshot.get("queue_pending") or [])
        facts["comfy"] = {"online": True, "running": running, "pending": pending}
        if pending >= 3:
            problems.append({
                "level": "warn",
                "problem": f"执行端队列积压 {pending} 个任务",
                "fix": "等队列消化后再提新任务；不需要的到任务中心取消",
            })
    except Exception as exc:  # noqa: BLE001 - 体检不能 500，探测失败本身就是结论
        diag.note("agent.syscheck.queue", exc)
        facts["comfy"] = {"online": False}
        problems.append({
            "level": "error",
            "problem": "ComfyUI 执行端无响应",
            "fix": "到系统面板确认执行端已启动且地址可达，再重试生成",
        })

    # 2) 最近失败的任务：带原文报错 + error_hints 的修法，助手照单处理。
    try:
        data = task_store.search(status="failed", limit=limit)
        rows = data.get("items") or []
        facts["recent_failed"] = [
            {"task_id": str(row.get("task_id") or ""), "name": str(row.get("name") or ""),
             "error": str(row.get("error") or "")[:200]} for row in rows]
        for row in rows:
            err = str(row.get("error") or "")
            problems.append({
                "level": "warn",
                "problem": "任务「%s」失败：%s" % (str(row.get("name") or row.get("task_id") or ""),
                                                 err[:120] or "(无报错原文)"),
                "fix": error_hints.hint_for(err) or "到任务中心看详情，确认入参后重试",
            })
    except Exception as exc:  # noqa: BLE001 - 任务账读不到不拦体检
        diag.note("agent.syscheck.tasks", exc)

    # 3) 显存余量探测失败不拦：free_memory 那套已有自己的守卫。
    return {"ok": True, "facts": facts, "problems": problems}


@router.post("/api/agents/chat")
async def chat(payload: dict = Body(default={})):
    """一轮对话：结构化 SSE（正文增量 + 工具步骤 + 结束标记）。

    前端把 `context` 拼进来当系统提示词的一部分；`messages` 是它裁剪过的历史
    （最近 24 条）；`tool_results` 是上一轮在浏览器里执行完的步骤结果——
    工具改的是浏览器内存里的画布，服务端碰不到，所以执行权只能在前面，
    这里负责把结果整理成模型能读的摘要再续跑。
    """
    canvas_id = str(payload.get("canvas_id") or "")
    agent = _pick_agent(str(payload.get("agent_id") or ""), canvas_id)
    results = payload.get("tool_results") or []
    if not isinstance(results, list):
        results = []
    history = payload.get("messages") or []
    if not isinstance(history, list):
        history = []
    # 权限范围由前端交互层显式声明；不传则后端按老的自动执行路径走（向后兼容）。
    permission = payload.get("permission")
    if not isinstance(permission, dict):
        permission = None
    attachments = payload.get("attachments")
    mentions = payload.get("mentions")
    # 附件按模型声明决定怎么送：图/视频帧走 image_url，音频走 input_audio，
    # 文本永远读正文。送不出去的写进清单，免得助手对着清单硬编，用户还以为它看过。
    sight = _media_round(agent, str(payload.get("model") or ""), attachments, mentions)
    text = _compose_message(str(payload.get("message") or ""), results, attachments,
                            sight["vision_note"], sight["switch_note"],
                            agent_mentions.digest(mentions), sight["image_note"],
                            sight["plan"])
    ctx = _with_tool_protocol(str(payload.get("context") or ""), canvas_id)
    # 流程配置要读盘：放线程池，别在 async 里做同步 IO（R7）。
    ctx = await asyncio.to_thread(_with_pipelines, ctx)
    # 用户点名了某项技能时补它的完整配方（context_doc 只列名字，正文按需加载）；
    # 前端技能选择器挂载的 id 走 payload.skills，优先于文本匹配。
    ctx = await asyncio.to_thread(_with_named_skills, ctx,
                                  str(payload.get("message") or ""),
                                  payload.get("skills"))
    stream = _event_stream(agent, text, history, sight["model"],
                           ctx, canvas_id, permission, sight["images"], sight["audios"])
    return StreamingResponse(stream, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@router.post("/api/agents/approval")
def resolve_approval(payload: dict = Body(default={})):
    """前端三按钮审批的回传口：accept / acceptForSession / decline。

    与 chat 的 SSE 是两条独立连接：chat 那条流在写工具处挂着等 Event，
    这个端点从另一个线程把决策写进审批表并唤醒它（见 agent_approval.decide）。
    """
    request_id = str(payload.get("request_id") or payload.get("requestId") or "")
    decision = str(payload.get("decision") or "").strip().lower()
    if not request_id:
        raise HTTPException(status_code=400, detail="缺少 request_id")
    result = approval.decide(request_id, decision)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=str(result.get("reason") or "审批失败"))
    return {"ok": True, "decision": result["decision"], "tool": result.get("tool", "")}


@router.post("/api/agents/skill-call")
async def skill_call(payload: dict = Body(default={})):
    """前端直接调用技能：非对话场景（如节点右键「AI 生成图片」），
    由前端指定 skill_id 与参数，服务端执行后返回结果。

    请求：{"skill_id": "skill.image-gen", "args": {"prompt": "..."},
           "canvas_id": "...", "agent_id": "..."}
    返回：{"ok": true, "summary": "...", "data": {...}, "kind": "task"}
    """
    canvas_id = str(payload.get("canvas_id") or "")
    agent_id = str(payload.get("agent_id") or "")
    agent = agent_store.get_agent(agent_id, raw=True) if agent_id else None
    if agent is None:
        rows = agent_store.list_agents()
        if rows:
            agent = agent_store.get_agent(str(rows[0].get("id") or ""), raw=True)
    if agent is None:
        raise HTTPException(status_code=400, detail="还没有配置可用的助手")
    skill_id = str(payload.get("skill_id") or "")
    if not skill_id:
        raise HTTPException(status_code=400, detail="缺少 skill_id")
    try:
        result = await skill_executor.execute(
            skill_id, payload.get("args") or {}, agent, canvas_id)
    except SkillError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.get("/api/agents/skills")
def list_skills(q: str = "", limit: int = 0):
    """技能清单（只读）：内置 + 技能库，附带是否可被 Agent 自动调用。

    前端可据此展示「助手可用技能」；`auto=true` 的技能会出现在模型的
    function calling 清单里，其余只能由用户按名字点名（或走 skill-call）。

    `q` 按 id / 名字 / 说明模糊过滤（技能库可能上百条，前端要能搜）；
    `limit` 限制返回条数（>0 生效），便于「先看前 N 条」。
    """
    keyword = str(q or "").strip().lower()
    rows = []
    for sid, skill in skill_executor.register_table().items():
        if not skill.get("executable"):
            continue
        name = str(skill.get("name") or sid)
        desc = str(skill.get("desc") or "")
        if keyword and keyword not in f"{sid} {name} {desc}".lower():
            continue
        rows.append({
            "id": sid,
            "name": name,
            "desc": desc,
            "capability": str(skill.get("capability") or ""),
            "auto": bool(skill.get("auto")),
            "builtin": bool(skill.get("builtin")),
            "source": str(skill.get("source") or ""),
        })
    rows.sort(key=lambda r: (not r["auto"], r["id"]))
    auto_count = sum(1 for r in rows if r["auto"])
    total = len(rows)
    if limit and limit > 0:
        rows = rows[:limit]
    return {"skills": rows, "auto_count": auto_count,
            "total": total, "query": keyword}
