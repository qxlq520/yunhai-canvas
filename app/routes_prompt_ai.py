# -*- coding: utf-8 -*-
"""节点提示词框的 AI 联动：扩写 / H3 适配 / 翻译 / 润色。

画布基线 `h3-canvas.js` 已经把按钮和调用协议写好了（`/api/prompt-tasks`），
但这个精简版以前只有 501 占位。这里把同一条契约接到 `agent_store` 里已经
配好的 AI 助手上——凡是能聊天的大模型都能用来改提示词，不需要再配一份。

为什么单独一个模块而不是塞进 routes_agent：
  - 提示词任务是一次性 text-in/text-out，不吃权限审批/画布工具，也不落会话；
  - 输出要按任务做硬校验（H3 六段式不能少段、占位符不能丢），是独立契约；
  - 画布脚本要的 provider 形状与 AI 助手列表不同，适配只在这一层做。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from fastapi import APIRouter, Body, HTTPException

from . import agent_providers as providers
from . import agent_store, agent_vision, prompt_materials, prompt_skills

router = APIRouter(tags=["prompt-ai"])

TASKS = {"expand", "adapt", "translate", "polish"}
EXTRA_MAX = 2000  # 用户额外说明上限，防止挤掉正文与素材清单
SECTIONS = ['subject_definitions', 'summary', 'retention_analysis',
            'detailed_description', 'overall_soundscape', 'non_diegetic_music']
PLACEHOLDER_RX = re.compile(r'<(?:Picture|Video|Audio)\s+\d+>', re.I)

# 上游不认图时 openai_http 会把一句说明写进正文（"这个模型没能接收图片…"）；
# 那是给人看的，不是提示词的一部分，必须剥掉，否则会被当成正文写进提示词框。
DEGRADE_RX = re.compile(
    r"(?m)^[（(][^\n]{0,220}?(?:这个模型|当前模型|看不到图|没能接收图片)[^\n]{0,220}[)）]\s*$")

# 素材忠实原则：只在这次真的带了素材时追加。纯文字扩写没有图可依，
# 加上它反而会逼模型写「无法确认」。
FAITH_RULES = (
    "【参考素材忠实原则（人物外观以附图为准；场景以用户约束为准）】\n"
    "1. 人物的长相、发型、发色、妆容、服装、体型、配饰一律以附图为准："
    "subject_definitions 里对人物只写「完全按 <Picture N>」这类锁定句，"
    "不要自己描写五官与穿搭。多视图 / 四视图里的同一人物视为同一个主体，不要写成多个人。\n"
    "2. 只有附图本身是实景 / 实拍画面时，场景、光线、天气、时间、道具才按图里能核实的写；"
    "看不出就留空，不许补写。\n"
    "3. 如果附图是角色设定图、四视图、三视图、立绘或纯色 / 灰色背景的人物展示图，"
    "它的背景只是展示底板，不是真实场景：不要据此写「灰色无缝背景」「摄影棚」「棚拍」"
    "等环境。此时场景、光线、天气、时间一律按用户的文字描述与「用户额外说明」写——"
    "用户说街上就写街上，不得改成参考图底板的颜色或场所。\n"
    "4. 用户额外说明里的场景 / 时间 / 地点约束优先于附图背景；"
    "只有人物外貌与附图冲突时才以附图为准。\n"
    "5. 素材有几份就写几份：清单里的 P1..Pn 都要在提示词里出现并被用到；"
    "A1..An 用于口型与音轨，不要凭空添加未接入的素材编号。\n"
    "6. 只补镜头语言（机位、运动、景别、节奏），不新增人物、地点、道具与剧情；"
    "用户额外说明里明确给出的主体（例如怀里的小猫）不算新增。")


def _pick(provider: str, model: str) -> tuple[dict[str, Any], str]:
    """按 provider(=agent id) + model 选助手；没给就退到第一个可用助手。"""
    aid = str(provider or "").strip()
    agent = agent_store.get_agent(aid, raw=True) if aid else None
    if agent is None or agent.get("enabled") is False:
        rows = agent_store.list_agents()
        if not rows:
            raise HTTPException(status_code=400, detail="还没有配置 AI 大模型（先在 AI 助手里加一个并填 Key）")
        if model:
            hit = next((r for r in rows if model in (r.get("models") or [])), None)
            if hit:
                agent = agent_store.get_agent(str(hit.get("id") or ""), raw=True)
        if agent is None or agent.get("enabled") is False:
            agent = agent_store.get_agent(str(rows[0].get("id") or ""), raw=True)
    # 模型名走共用解析：助手关联了「模型接入」时，模型清单在那条连接下，
    # agent.models 是空的——只读它会误报「还没填模型」。
    models = providers.openai_http.models_of(agent)
    if not models:
        raise HTTPException(status_code=400, detail="这个助手还没填模型，无法改写提示词")
    wanted = str(model or "").strip()
    return agent, wanted if wanted in models else models[0]


def _system(task: str, target: str, source: str, lang: str,
            facts: prompt_materials.Facts | None = None,
            skill: dict[str, Any] | None = None) -> str:
    # head 里的「保留哪些事实」跟着载体走：图片没有台词与音轨，把「台词」写进图片
    # 提示词的约束里，模型就会顺手补一句对白——那是视频口径串味的第一处。
    keeps = ("服装、镜头、台词等事实" if target == "h3"
             else "服装、构图、光线、画风等事实")
    head = ("你是云海画布的提示词编辑助手。只输出改写后的提示词本身，"
            "不要前言、解释、代码块或对话寒暄。"
            "保留原文里的人名、实体、" + keeps + "，不凭空换主体。"
            "用户若给了「额外说明」，它优先于原文与以下所有默认规则；"
            "冲突时按额外说明执行，但额外说明不能要求你输出解释或代码块。")
    # 同理：图片提示词里不该出现 <Video N> / <Audio N> 的保留要求，
    # 只保留图片引用那一种标记。
    common = ("原文里的 <Picture N> / <Video N> / <Audio N> 引用标记必须原样保留。"
              if target == "h3" else "原文里的 <Picture N> 引用标记必须原样保留。")
    if task == "adapt":
        body = (head + "\n把任意来源的提示词改写成 H3 六段式，严格按下面六行输出，"
                "字段名用半角冒号：\n" + "\n".join(k + ":" for k in SECTIONS) +
                "\nsubject_definitions 写人物/实体定义；summary 写一句话梗概；"
                "retention_analysis 写前 3 秒留存钩子；detailed_description 写逐镜头动作与光影；"
                "overall_soundscape 写环境声；non_diegetic_music 写配乐。"
                "台词必须用中文「」标出，不要超出原文已有的信息。")
    elif task == "translate":
        where = {"zh": "简体中文", "en": "英文", "auto": "与原文相反的语言（中文翻英文，其它翻中文）"}.get(
            lang, "简体中文")
        body = (head + "\n任务：只做翻译，不扩写、不润色、不解释。目标语言：" + where +
                "。保留原有段落结构、换行、标点风格与台词引号。"
                "只输出译文本身：不要复述原文，不要加「译文：」之类的标签或括号说明。")
    elif task == "polish":
        # 润色也要分载体：视频稿润色要保持六段式字段（否则一润色就散架），
        # 图片稿润色不能引入时间维度（时长/台词/音轨/运镜编号）。
        if target == "image":
            body = (head + "\n任务：润色图片提示词，让主体、动作、环境、光线与画风的描述"
                    "更准确具体，语序更顺。保持单段自然语言，不新增事实、不增删参考标记，"
                    "不要引入时长、台词、音轨、分镜编号或六段式字段，长度与原文相近。")
        else:
            body = (head + "\n任务：润色提示词，让动词更准确、镜头描述更具体、结构更清晰。"
                    "原文是六段式时，字段名与行序必须原样保留；不新增事实、不增删参考标记，"
                    "长度与原文相近。")
    elif target == "image":
        body = (head + "\n任务：把简短想法扩写成一条适合图片生成的提示词，"
                "写清主体、动作、环境、光线、镜头与画风，控制在 120-320 字。"
                "这是**静态画面**：输出一段自然语言，不要分段、不要写字段名"
                "（六段式只用于视频），不要出现时长、台词、音轨、运镜编号。")
    else:
        body = (head + "\n任务：把简短想法扩写成 H3 六段式提示词，严格按下面六行输出，"
                "字段名用半角冒号：\n" + "\n".join(k + ":" for k in SECTIONS) +
                "\n台词用中文「」标出，不要超出原文已有的信息。")
    # 技能配方位在 head 之后、素材规则之前：用户额外说明由 head 声明为最高优先级，
    # 技能是这一台机器上「这一步该怎么写」的纪律，压过下面的通用默认规则。
    out = body + prompt_skills.context_prompt(skill) + common
    if facts is not None and facts.materials and task in ("expand", "adapt"):
        # 图片节点只看图片素材：把音轨/参考视频列进清单，等于邀请模型写口型和音轨。
        use = facts.pictures_only() if target == "image" else facts
        if use.materials:
            out += "\n\n" + FAITH_RULES + "\n\n" + prompt_materials.brief(use)
    return out


def _user_message(payload: dict[str, Any], task: str, target: str = "h3",
                  facts: prompt_materials.Facts | None = None) -> str:
    prompt = str(payload.get("prompt") or "").strip()
    lines = ["原始提示词：\n" + prompt]
    refs = payload.get("refs") or []
    if facts is not None and facts.images and task in ("expand", "adapt"):
        lines.append("附图顺序：P1、P2… 依次对应上面素材清单里的图片（共 %d 张）。"
                     "先逐张核对人物长相 / 发型 / 服装 / 配饰；场景与光线只在附图是实景时"
                     "核对，角色设定图 / 四视图的纯色底板不是场景。再按它们写提示词。"
                     % len(facts.images))
    elif isinstance(refs, list) and refs:
        rows = [r for r in refs if isinstance(r, dict)]
        if target == "image":
            # 图片节点只报图片素材：清单里列着 .wav/.mp4，模型就会往提示词里写口型与音轨。
            rows = [r for r in rows
                    if str(r.get("kind") or "").strip().lower() in prompt_materials.PICTURE_KINDS]
        names = [str(r.get("name") or "") for r in rows]
        names = [n for n in names if n]
        if names:
            lines.append("可用参考素材：" + "、".join(names[:12]))
    if task in ("expand", "adapt"):
        aspect = str(payload.get("aspect") or "16:9")
        if target == "h3":
            seconds = max(1, min(int(payload.get("seconds") or 5), 120))
            lines.append("视频时长 %d 秒；画幅 %s；台词总量不要超过 %d 字。" %
                         (seconds, aspect, max(10, seconds * 5)))
        else:
            # 图片节点只说画幅。以前这里对图片也发「视频时长 5 秒 / 台词不超过 25 字」，
            # 模型于是按视频口径写（补对白、写运镜时间线），正是「图片节点混进视频口径」。
            lines.append("画幅 %s（静态画面，无时长与台词）。" % aspect)
        if task == "adapt":
            src = str(payload.get("source") or "auto")
            lines.append("原文来源口径：" + src + "（auto 表示自动判断）。")
    # 额外说明单独成块放在最后：写在提示词正文里时，模型会把它当「待改写的素材」
    # 稀释掉；独立成块 + system 里的优先级声明，才能压住扩写的自由发挥。
    raw_extra = payload.get("extra")
    extra = raw_extra.strip() if isinstance(raw_extra, str) else ""
    if extra:
        lines.append("【用户额外说明（最高优先级；与原文、附图或默认规则冲突时以此为准）】\n"
                     + extra[:EXTRA_MAX])
    return "\n\n".join(lines)


def _strip_translate_notes(text: str) -> str:
    """模型爱在译文前后加「（原文已是英文，按规则译为中文：）」这类旁白。

    用户要的是可以直接替换进提示词框的纯译文，所以只摘掉「整行就是一句括号说明」
    的行；正文里正常的括号（台词提示等）不动。
    """
    notes = re.compile(
        r'(?m)^[ \t]*[（(][^）)\n]{0,80}(?:原文|已是|按规则|翻译|译文|目标语言|无需翻译)'
        r'[^）)\n]{0,80}[）)][ \t]*$')
    out = notes.sub('', str(text or ''))
    return re.sub(r'\n{3,}', '\n\n', out).strip()


def _drop_echoed_source(text: str, source: str) -> str:
    """模型有时先复述原文再给译文。翻译要能直接替换，把开头那段原文摘掉。"""
    out = str(text or "").strip()
    src = str(source or "").strip()
    if not src or not out.startswith(src):
        return out
    rest = out[len(src):].lstrip(" \t\r\n:：-—")
    return rest if rest.strip() else out


def _strip_degrade(text: str) -> tuple[str, list[str]]:
    """摘掉上游「这一轮看不到图」的说明行，并把它变成给用户的提示。

    说明行本身是 `openai_http` 在图片被拒后写进正文的，人看得懂，但它是**对话
    旁白**：留在正文里会被 `_clean` 当提示词写进提示词框。所以这里剥掉，
    改从 `warnings` 回给前端 toast。
    """
    notes = [m.group(0).strip("（）() \t") for m in DEGRADE_RX.finditer(str(text or ""))]
    out = DEGRADE_RX.sub("", str(text or ""))
    return re.sub(r"\n{3,}", "\n\n", out).strip(), notes


def _clean(text: str, task: str, target: str) -> str:
    out = str(text or "").strip()
    out = re.sub(r'^\s*```[a-z]*\s*', '', out, flags=re.I)
    out = re.sub(r'\s*```\s*$', '', out)
    # 只有改写类任务才要求六段式；翻译/润色原文可能只有一句话，套六段会把
    # 用户要的「只翻译/只润色」变成重写（实测：译文被误判缺 6 段而 502）。
    if task == "adapt" or (task == "expand" and target == "h3"):
        first = out.find(SECTIONS[0])
        if first > 0:
            out = out[first:]
        for key in SECTIONS:
            out = re.sub(r'(?im)^\s*' + key + r'\s*[:：]', key + ':', out)
        missing = [k for k in SECTIONS if not re.search(r'(?im)^\s*' + k + r'\s*:', out)]
        if missing:
            raise HTTPException(status_code=502, detail="模型返回缺少 " + " / ".join(missing) + "，请重试")
    if task == "translate":
        out = _strip_translate_notes(out)
    out = out.strip()
    if not out:
        raise HTTPException(status_code=502, detail="模型没有返回提示词内容")
    if len(out) > 8000:
        out = out[:8000].rstrip()
    return out


def _vision_pick(agent: dict[str, Any], model: str,
                 facts: prompt_materials.Facts) -> tuple[str, str, bool]:
    """带图时确认这个模型真能吃图。返回 ``(模型, 给用户的说明, 能不能发图)``。

    为什么敢替用户换模型：扩写的全部价值就是「按参考图写」。选中的模型看不了图
    却照样发，模型就会拿一句话硬编场景 —— 正是这次要修的毛病。所以只要同一个
    助手里有能看图的型号就换过去，并明确告知换过。
    """
    if not facts.images:
        return model, "", False
    if agent_vision.supports_images(agent, model):
        return model, "", True
    alt = next((str(m).strip() for m in (agent.get("models") or [])
                if str(m or "").strip() and agent_vision.supports_images(agent, m)), "")
    if alt:
        return alt, "当前模型看不了图，本次改用 %s 读取参考图" % alt, True
    return model, "当前模型看不了图，参考图没能送到模型眼前，扩写可能与实际画面不符", False


async def _stream_text(agent: dict[str, Any], message: str, model: str, system: str,
                       images: list[str]) -> str:
    """跑一次流式请求。老 provider（以及测试里的假 provider）没有 images 参数就不传。"""
    kwargs: dict[str, Any] = {}
    if images:
        try:
            from inspect import signature
            if "images" in signature(providers.stream).parameters:
                kwargs["images"] = images
        except (TypeError, ValueError):
            pass
    chunks: list[str] = []
    async for chunk in providers.stream(agent, message, [], model, system, **kwargs):
        chunks.append(chunk)
    return "".join(chunks)


async def _generate(agent: dict[str, Any], model: str, payload: dict[str, Any], task: str,
                    target: str, facts: prompt_materials.Facts,
                    skill: dict[str, Any] | None = None,
                    ) -> tuple[str, list[str], list[str]]:
    """要一次；素材没用全就补一句话再要一次（最多两次，第二次仍缺就认第一次）。

    返回 ``(提示词, 没用上的素材, 上游降级说明)``。
    """
    system = _system(task, target, str(payload.get("source") or "auto"),
                     str(payload.get("lang") or "auto"), facts, skill)
    message = _user_message(payload, task, target, facts)
    images = list(facts.images)
    raw = await _stream_text(agent, message, model, system, images)
    raw, notes = _strip_degrade(raw)
    text = _clean(raw, task, target)
    # 只有 H3 六段式用 `<Picture N>` 语法，覆盖率才说得清；图片提示词是自然语言
    # （「参考第一张图」），拿编号去量只会量出一个假缺口，白多跑一次请求。
    if target != "h3" or task not in ("expand", "adapt"):
        return text, [], notes
    missing = prompt_materials.coverage(text, facts)
    if not missing:
        return text, [], notes
    retry = message + ("\n\n上一次的改写漏掉了这些已接入的素材：%s。"
                       "这次必须把它们全部用上（图片写进 subject_definitions 并参与画面，"
                       "音频挂到口型/音轨）。" % "、".join(missing))
    try:
        again, more = _strip_degrade(await _stream_text(agent, retry, model, system, images))
        notes += more
        text2 = _clean(again, task, target)
    except HTTPException:
        text2 = ""
    if text2 and not prompt_materials.coverage(text2, facts):
        return text2, [], notes
    return text, missing, notes


@router.post("/api/prompt-tasks")
async def prompt_task(payload: dict = Body(default={})):
    """一次性提示词改写：成功返回 {"text": ...}，失败返回人话 400/502。"""
    task = str((payload or {}).get("task") or "").strip().lower()
    if task not in TASKS:
        raise HTTPException(status_code=400, detail="不支持的提示词任务：" + (task or "(空)"))
    src = str(payload.get("prompt") or "").strip()
    if not src:
        raise HTTPException(status_code=400, detail="提示词是空的")
    if len(src) > 12000:
        raise HTTPException(status_code=400, detail="提示词太长（上限 12000 字），先精简再改写")
    target = str(payload.get("target") or "h3").strip().lower()
    if target not in ("h3", "image"):
        target = "h3"
    # 「H3 适配」按定义只产六段式视频提示词：即使调用方把 target 写成 image，
    # 也不能让 head 用图片口径（无台词/无音轨）去写六段式。
    if task == "adapt":
        target = "h3"
    agent, model = _pick(str(payload.get("provider") or ""), str(payload.get("model") or ""))
    # 提示词改写是纯文本任务：关掉 function calling，避免模型顺手去建节点。
    safe_agent = dict(agent)
    safe_agent["native_tools"] = False
    # 翻译/润色只动文字，不需要吃像素（也不该为省事把图发一遍，白花钱）。
    facts = prompt_materials.Facts()
    if task in ("expand", "adapt"):
        facts = await asyncio.to_thread(prompt_materials.collect, payload.get("refs") or [])
    # 技能按「显式 skill_id → 全局默认 → auto 场景匹配」挑；翻译/润色不改事实，
    # 也允许挂技能（配方写的是文风纪律），但传错 id 就当没指定，不让一次改写失败。
    skill = prompt_skills.select(str(payload.get("skill_id") or ""), target, task)
    warnings: list[str] = []
    try:
        model, note, can_see = _vision_pick(safe_agent, model, facts)
        if note:
            warnings.append(note)
        if facts.images and not can_see:
            facts.images = []
        text, missing, degraded = await _generate(
            safe_agent, model, payload, task, target, facts, skill)
        warnings.extend(degraded)
        if task == "translate":
            text = _drop_echoed_source(text, src)
    except providers.ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if missing:
        warnings.append("这次扩写没用上 " + "、".join(missing) + "，生成时这几份参考会被忽略")
    return {"text": text, "task": task, "provider": str(agent.get("id") or ""), "model": model,
            "skill": str(skill.get("id") or "") if skill else "",
            "refs": facts.as_dict(), "warnings": warnings}
