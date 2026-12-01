# -*- coding: utf-8 -*-
"""技能执行器：把「提示词配方/流程配方」变成 Agent 能自动调用并执行的 skill。

现状：
- agent_pipelines.BUILTIN_SKILLS 里的 skill 只是纯文本配方（prompt 字段），
  挂在流程步骤上，模型读了只知道「这一步该怎么写」，不知道怎么「做」。
- prompt_skills 里的 skill 也是纯文本配方，拼进 system prompt 给模型参考。

本模块做三件事：
  1. 统一的 skill 注册表：把两套系统的 skill 包装成可执行的 skill 定义；
  2. 内置可执行 skill：image-gen / video-gen / canvas-read / prompt-expand，
     分别对应「生成图片 / 生成视频 / 读取画布 / 扩写提示词」四类常见任务；
  3. `execute(skill_id, args, agent, canvas_id)`：按 skill 类型分发执行，
     prompt-only 技能拼配方调模型，生成类技能提交任务，画布类技能读状态。

执行结果返回 {ok, summary, data, kind}，供 openai_http 作为 function calling
的工具结果回喂给模型，或供新端点 /api/agents/skill-call 直接调用。
"""
from __future__ import annotations

import re
from typing import Any

from . import (agent_pipelines, canvas_store, diag, tasks)

SKILL_PREFIX = "skill."
BUILTIN_HANDLERS = frozenset({"image-gen", "video-gen", "canvas-read",
                              "prompt-expand"})
HANDLER_PROMPT = "prompt"      # 纯文本配方，拼进 system 调模型
HANDLER_PYTHON = "python"      # 预留：沙箱内执行 Python（暂不开放）


class SkillError(ValueError):
    """技能执行失败：message 直接给前端看。"""


def _builtin_skill(skill_id: str, name: str, desc: str, prompt: str,
                   capability: str, params: dict[str, Any],
                   auto: bool = True) -> dict[str, Any]:
    return {
        "id": f"{SKILL_PREFIX}{skill_id}",
        "name": name,
        "desc": desc,
        "prompt": prompt,
        "handler": "builtin",
        "builtin_handler": skill_id,
        "capability": capability,
        "params": params,
        "auto": auto,
        "builtin": True,
        "executable": True,
    }


BUILTIN_SKILLS: list[dict[str, Any]] = [
    _builtin_skill(
        "image-gen", "生成图片",
        "根据文字描述生成一张图片，返回任务 ID 与产物地址",
        "你是图片生成助手。根据用户描述，写出适合 ComfyUI 图片生成工作流的英文提示词。",
        "image",
        {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "生成图片的描述（中文或英文）"},
                "model": {"type": "string", "description": "可选，指定使用的模型名"},
                "aspect_ratio": {"type": "string",
                                 "description": "可选，画幅，如 16:9 / 1:1 / 4:3"},
            },
            "required": ["prompt"],
        },
    ),
    _builtin_skill(
        "video-gen", "生成视频",
        "根据文字描述生成一段视频，返回任务 ID 与产物地址",
        "你是视频生成助手。根据用户描述，写出适合 H3 视频生成工作流的六段式英文提示稿。",
        "video",
        {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "生成视频的描述（中文或英文）"},
                "model": {"type": "string", "description": "可选，指定使用的模型名"},
                "duration": {"type": "number", "description": "可选，视频时长（秒），默认 5"},
                "aspect_ratio": {"type": "string",
                                 "description": "可选，画幅，如 16:9 / 9:16 / 4:3"},
            },
            "required": ["prompt"],
        },
    ),
    _builtin_skill(
        "canvas-read", "读取画布",
        "读取当前画布的统计信息与节点列表",
        "你是画布读取助手。把画布的节点与连线概况用中文概述，列出节点 id、类型、标题。",
        "canvas",
        {
            "type": "object",
            "properties": {
                "canvas_id": {"type": "string",
                              "description": "可选，画布 id，省略时用当前画布"},
            },
        },
    ),
    _builtin_skill(
        "prompt-expand", "扩写提示词",
        "把短想法扩成可生成的完整提示词",
        "你是提示词扩写助手。把用户的简短想法扩写成详细、可生成的提示词，保留原意并补充光影、构图、风格等细节。",
        "text",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要扩写的短想法"},
                "target": {"type": "string",
                           "description": "目标载体：h3（视频）或 image（图片），默认 h3"},
            },
            "required": ["text"],
        },
    ),
]


def _pipeline_skill(skill: dict[str, Any]) -> dict[str, Any]:
    """把 agent_pipelines 里的一条 skill 包装成可执行 skill 定义。

    `auto=True` 的技能会被 describe() 下发给模型，Agent 可自动调用；
    否则仍可由 /api/agents/skill-call 或提示词面板显式点名。
    """
    return {
        "id": f"{SKILL_PREFIX}pipe-{str(skill.get('id') or '')}",
        "name": str(skill.get("name") or skill.get("id") or "技能"),
        "desc": str(skill.get("desc") or ""),
        "prompt": str(skill.get("prompt") or ""),
        "handler": HANDLER_PROMPT,
        "capability": str(skill.get("capability") or "text"),
        "params": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要处理的文本内容"},
                "canvas_id": {"type": "string", "description": "可选，画布 id"},
            },
        },
        # 读技能自身的 auto 标记：从 SKILL.md 导入时带了 frontmatter auto=true
        # 的技能才允许模型自动调用；普通配方（auto 未设）仍走显式点名。
        "auto": bool(skill.get("auto")),
        "builtin": False,
        "executable": True,
        "source": "pipeline",
    }


def _safe_fn_name(skill_id: str) -> str:
    """技能 id → OpenAI function 安全名（只允许字母数字下划线）。

    OpenAI / 多数兼容端点的 function.name 正则只收 ``[a-zA-Z0-9_-]``，
    点号会被拒；这里把 ``skill.image-gen`` 变成 ``skill_image_gen``，
    执行时再用 `resolve()` 映射回内部 id。
    """
    text = re.sub(r"[^A-Za-z0-9_]", "_", str(skill_id))
    text = re.sub(r"_+", "_", text).strip("_")
    return text or "skill"


def register_table() -> dict[str, dict[str, Any]]:
    """统一技能注册表：内置 + 流程配置里的 skill。"""
    table: dict[str, dict[str, Any]] = {}
    for skill in BUILTIN_SKILLS:
        table[str(skill["id"])] = skill
    try:
        data = agent_pipelines.load()
        for row in data.get("skills") or []:
            if not isinstance(row, dict):
                continue
            defn = _pipeline_skill(row)
            table[str(defn["id"])] = defn
    except Exception as exc:  # noqa: BLE001 - 注册表坏不该挡住聊天
        diag.note("skill_executor.register", exc, detail="加载流程技能失败")
    return table


def _fn_index() -> dict[str, str]:
    """function 安全名 → 技能 id（双向查找用）。"""
    return {_safe_fn_name(sid): sid for sid in register_table()}


def resolve(name: str) -> str:
    """把模型发来的 function 名解析回内部技能 id；认不出返回原名。"""
    text = str(name or "")
    if text in register_table():
        return text
    return _fn_index().get(text, text)


def describe() -> list[dict[str, Any]]:
    """给模型/前端看的技能清单（OpenAI function 形状），仅返回自动可用技能。"""
    out: list[dict[str, Any]] = []
    for sid, skill in register_table().items():
        if not skill.get("executable") or not skill.get("auto"):
            continue
        out.append({
            "type": "function",
            "function": {
                "name": _safe_fn_name(sid),
                "description": str(skill.get("desc") or str(skill.get("name") or "")),
                "parameters": skill.get("params") or {
                    "type": "object", "properties": {},
                },
            },
        })
    return out


def get(skill_id: str) -> dict[str, Any] | None:
    return register_table().get(resolve(str(skill_id)))


# ---------------------------------------------------------------- 执行

async def execute(skill_id: str, args: dict[str, Any] | None,
                  agent: dict[str, Any], canvas_id: str = "") -> dict[str, Any]:
    """执行一个技能，返回 {ok, summary, data, kind}。

    kind：text / image / video / canvas / task —— 告诉前端结果怎么渲染。
    """
    args = args or {}
    skill = get(str(skill_id))
    if not skill:
        raise SkillError(f"没有这个技能：{skill_id}")

    handler = str(skill.get("handler") or "")
    builtin_handler = str(skill.get("builtin_handler") or "")

    try:
        if handler == "builtin" and builtin_handler in BUILTIN_HANDLERS:
            return await _run_builtin(builtin_handler, args, agent, canvas_id, skill)
        if handler == HANDLER_PROMPT:
            return await _run_prompt_skill(skill, args, agent, canvas_id)
        if handler == HANDLER_PYTHON:
            raise SkillError("python 类型技能暂不开放执行")
        raise SkillError(f"未知的技能处理器：{handler or '（空）'}")
    except SkillError:
        raise
    except Exception as exc:  # noqa: BLE001 - 技能执行失败要原样回给模型
        diag.note("skill_executor.execute", exc, detail=str(skill_id))
        raise SkillError(f"技能 {skill.get('name') or skill_id} 执行失败：{exc}")


async def _run_builtin(handler: str, args: dict[str, Any], agent: dict[str, Any],
                       canvas_id: str, skill: dict[str, Any]) -> dict[str, Any]:
    if handler == "image-gen":
        return await _gen_image(args, agent, canvas_id, skill)
    if handler == "video-gen":
        return await _gen_video(args, agent, canvas_id, skill)
    if handler == "canvas-read":
        return await _read_canvas(args, canvas_id, skill)
    if handler == "prompt-expand":
        return await _expand_prompt(args, agent, canvas_id, skill)
    raise SkillError(f"未知内置技能：{handler}")


async def _gen_image(args: dict[str, Any], agent: dict[str, Any],
                     canvas_id: str, skill: dict[str, Any]) -> dict[str, Any]:
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise SkillError("image-gen 需要 prompt 参数")
    model = str(args.get("model") or "").strip() or None
    aspect = str(args.get("aspect_ratio") or "16:9").strip()
    from . import tasks as task_mod
    req = {
        "type": "comfy",
        "provider": "",
        "model_id": model or "",
        "prompt": prompt,
        "params": {"aspect_ratio": aspect},
        "snapshot": {"canvas_id": canvas_id, "label": f"skill: {skill['name']}"},
        "client_id": "skill-executor",
    }
    submitted = task_mod.submit(req)
    return {
        "ok": True,
        "summary": f"已提交图片生成任务（{submitted['task_id']}），提示词：{prompt[:40]}",
        "data": {"task_id": submitted["task_id"], "status": "queued",
                 "prompt": prompt, "aspect_ratio": aspect, "model": model},
        "kind": "task",
    }


async def _gen_video(args: dict[str, Any], agent: dict[str, Any],
                     canvas_id: str, skill: dict[str, Any]) -> dict[str, Any]:
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise SkillError("video-gen 需要 prompt 参数")
    model = str(args.get("model") or "").strip() or None
    duration = float(args.get("duration") or 5)
    aspect = str(args.get("aspect_ratio") or "16:9").strip()
    from . import tasks as task_mod
    req = {
        "type": "comfy",
        "provider": "",
        "model_id": model or "",
        "prompt": prompt,
        "params": {"duration": duration, "aspect_ratio": aspect},
        "snapshot": {"canvas_id": canvas_id, "label": f"skill: {skill['name']}"},
        "client_id": "skill-executor",
    }
    submitted = task_mod.submit(req)
    return {
        "ok": True,
        "summary": f"已提交视频生成任务（{submitted['task_id']}），提示词：{prompt[:40]}",
        "data": {"task_id": submitted["task_id"], "status": "queued",
                 "prompt": prompt, "duration": duration, "aspect_ratio": aspect,
                 "model": model},
        "kind": "task",
    }


async def _read_canvas(args: dict[str, Any], canvas_id: str,
                       skill: dict[str, Any]) -> dict[str, Any]:
    cid = str(args.get("canvas_id") or canvas_id or "").strip()
    if not cid:
        raise SkillError("canvas-read 需要 canvas_id")
    canvas = canvas_store.load_canvas(cid)
    nodes = canvas.get("nodes") or []
    conns = canvas.get("connections") or []
    summary = (f"画布「{canvas.get('title') or '未命名'}」：{len(nodes)} 个节点，"
               f"{len(conns)} 条连线")
    node_list = [
        {"id": n.get("id"), "type": n.get("type"),
         "text": str(n.get("text") or n.get("prompt") or "")[:40]}
        for n in nodes if isinstance(n, dict)
    ][:20]
    return {
        "ok": True,
        "summary": summary,
        "data": {"canvas_id": cid, "title": canvas.get("title"),
                 "node_count": len(nodes), "connection_count": len(conns),
                 "nodes": node_list},
        "kind": "canvas",
    }


async def _expand_prompt(args: dict[str, Any], agent: dict[str, Any],
                         canvas_id: str, skill: dict[str, Any]) -> dict[str, Any]:
    """扩写提示词：把技能配方 + 用户原文作为「指导」回喂主模型。

    不在执行器里再调一次模型（那会嵌套两条 stream、延迟翻倍且可能递归触发
    工具循环）；直接把配方正文交给主模型，由它按配方产出扩写结果。
    """
    text = str(args.get("text") or "").strip()
    if not text:
        raise SkillError("prompt-expand 需要 text 参数")
    target = str(args.get("target") or "h3").strip()
    recipe = str(skill.get("prompt") or "").strip()
    guidance = (f"【技能配方 · {skill.get('name')}】\n{recipe}\n\n"
                f"【任务】按上面的配方，为「{target}」载体扩写这条提示词，"
                f"只输出扩写后的提示词正文：\n{text}")
    return {
        "ok": True,
        "summary": f"已加载扩写配方（{target}），请按配方产出扩写结果",
        "data": {"guidance": guidance, "text": text, "target": target},
        "kind": "guidance",
    }


async def _run_prompt_skill(skill: dict[str, Any], args: dict[str, Any],
                            agent: dict[str, Any], canvas_id: str) -> dict[str, Any]:
    """纯文本配方技能：把技能完整配方作为指导回喂主模型，由主模型继续完成任务。

    这样一次工具调用就把「该怎么做」交到主模型手里（完整配方最长 6000 字，
    远多于 system prompt 里被截断的 700 字摘要），不产生嵌套模型调用。
    """
    text = str(args.get("text") or args.get("prompt") or "").strip()
    if not text:
        raise SkillError(f"技能 {skill.get('name')} 需要 text 参数")
    recipe = str(skill.get("prompt") or "").strip()
    if not recipe:
        raise SkillError(f"技能 {skill.get('name')} 没有配方正文")
    guidance = (f"【技能配方 · {skill.get('name')}】\n{recipe}\n\n"
                f"【任务材料】\n{text}")
    return {
        "ok": True,
        "summary": f"已加载技能「{skill.get('name')}」（{len(recipe)} 字配方），请按其执行",
        "data": {"guidance": guidance},
        "kind": "guidance",
    }
