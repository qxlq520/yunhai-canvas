# -*- coding: utf-8 -*-
"""AI 流程配置：步骤是数据，不是代码。

为什么要有这一层
----------------
「剧本 → 资产 → 分镜 → 镜头 → 成片」这条链路，最不该写死的就是**每一步用什么**：

* 换一家便宜的生图厂商，不该改代码；
* 某个步骤想换一套提示词（技能），不该动别的步骤；
* 团队里两个人跑同一份剧本，可能一个要 qwen、一个要 anima。

所以流程本身只是一串步骤声明，每步挂三个可换的旋钮：
`skill`（这一步的提示词配方）、`provider` + `model`（生成厂商与模型）。
三个都留空就是「跟全局默认走」，全局默认也留空就按能力自动挑一个能用的
（见 `_auto_engine`）。配置落 `data/agent_pipelines.json`，走 tmp + os.replace。

一次生成的可靠性，取决于「用户当时到底选了哪套规格」有没有被记下来。
所以 `public()` 返回的每一步都带 `resolved`（实际生效的厂商/模型与来源），
助手确认卡与执行日志读的是这份解析结果，不是原始配置。
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from typing import Any

from . import config, provider_store
# 确认卡的剪枝上限只有一处定义：配置里的 gate 与模型现给的 ui.ask 共用同一套，
# 否则两边会慢慢长成「配置能贴 8 组、确认卡只画 4 组」这种对不上的情况。
from .agent_protocol import MAX_ASK_GROUPS, MAX_ASK_OPTIONS

VERSION = 1
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
MAX_STEPS = 24
MAX_PROMPT = 4000
SKILL_IN_CONTEXT = 700   # 单个技能拼进系统提示的正文上限；超了说明该拆成两个技能

# 拼进系统提示那一段的标题。只定义一处：`routes_agent._with_pipelines()` 靠
# 它判断「上下文里是不是已经有这段」，两边各写一份字符串迟早会失配，
# 失配的表现是这段被重复拼两遍（模型读到两份互相矛盾的步骤表）。
CONTEXT_HEAD = "【AI 助手 · 流程配置"

EMPTY: dict[str, Any] = {
    "version": VERSION,
    "defaults": {"provider": "", "model": "", "skill": ""},
    "skills": [],
    "pipelines": [],
}

# 内置技能 = 一步的提示词配方。id 稳定，改名会断掉流程引用（同 R4 的道理）。
# 配方写的是**纪律**，不是描述：能被判对错的规则才值得写进来，
# 「注意保持一致性」这种话模型本来就会说，写进配置只是占地方。
BUILTIN_SKILLS: list[dict[str, Any]] = [
    {"id": "asset-extract", "name": "资产提取",
     "prompt": "从剧本里抽三份清单：角色、场景、道具。每条给：名称、一句话可见外观、"
               "出现在哪些镜头（用镜号区间）、是否主要。"
               "角色额外给「换装时间轴」——剧本里换过衣服或状态的，逐状态写"
               "【状态N｜适用镜头区间】，并锁死脸型/发型/身形不变，只换服装与气质；"
               "全片没变的写「无」。"
               "场景额外标出「同一空间是否换过时间/光线」（晨光→夜），换了就在该场景条目里写明，"
               "不要拆成两个场景。"
               "只抽剧本里明确写到的；拿不准的标「待定」，不要自己补设定。"},

    {"id": "concept-art", "name": "资产概念图",
     "prompt": "按确认后的清单出图。分三层写提示词，层层的写法是反的：\n"
               "① 外形层（脸/发/服装/体型）：有参考图就只写一句「按图」，写细了会和图打架、把脸拽跑；"
               "没有参考图才逐项写死。\n"
               "② 空间层（家具/陈设/尺度/门窗）：场景图覆盖的部分只写站位与朝向，不要罗列物件，"
               "写多了尺度会膨胀成棚拍。\n"
               "③ 氛围层（光位/光质/色温/空气介质/前景景深/材质高光）：参考图给不了，必须写到死。\n"
               "判据一句话：参考图能覆盖的一个字别写，覆盖不了的写到死。\n"
               "角色给六视图（上排正面/侧 90°/背面胸像，下排同样三个全身）——"
               "只有胸像能锁住背身与侧脸的身份，四视图定不住。"
               "场景给主视角一张（整景，供空间锚定）+ 远景一张；道具给单件多角度。\n"
               "同一资产跨图必须保持脸型、发型、服装、配色一致。"},

    {"id": "storyboard", "name": "分镜拆解",
     "prompt": "按剧情节拍拆镜头，不要凭手感凑数字，也不要一律给 5 个。\n"
               "第一步切节拍，六个切分信号：换主体 / 换地点 / 时间跳跃 / 情绪或局势转折 / "
               "对白轮次（一问一答算一个）/ 道具状态改变（拿起、放下、摔碎、递出）。\n"
               "第二步定基线 N₀ = 节拍数。\n"
               "第三步修正：需要建场 +1、需要收尾定格 +1、纯心理或纯过渡的节拍 −1、"
               "同一动作的连续分解合并成 1、一个节拍里动作+对白+表情都有就拆成 2。\n"
               "第四步夹紧：3–12，推荐 3–9；超过 12 一律按节拍拆成多条视频，不要硬塞。\n"
               "第五步台词下限校验：总口播字数 ÷ 3.5 字每秒 ÷ 0.6 ≤ 该段总时长；不满足就加镜头数或拆条。\n"
               "每个镜头写：时长、景别、机位、运镜、动作、台词或旁白、引用了哪些资产。\n"
               "硬边界：单条视频 4–15 秒；对话段以固定机位 + 换嘴切镜为主力，不要镜镜花式运镜。"},

    {"id": "shot-video", "name": "镜头视频",
     "prompt": "把分镜编译成可投喂的 H3 提示稿：六段式，顺序固定 "
               "subject_definitions → summary → retention_analysis → detailed_description → "
               "overall_soundscape → non_diegetic_music；正文英文，台词放 <d>[Chinese] …</d>。\n"
               "铁律：单段 4–15 秒；首镜不带时间戳，后续 At MM:SS.mmm 严格递增且小于段时长；"
               "切镜只用官方绑定短语（the camera cuts to 等），不写中文切镜动词、不写叠化；"
               "越轴只写正向不变式，不出现 line / axis / frame；"
               "推拉必须给距离 + 时长 + 轨道（sliding forward 10 cm over two seconds on a rail）；"
               "单镜正文 ≤70 词，一镜一个主角动作；"
               "道具首现写支撑面（on the low table / in her right hand），否则会悬浮。\n"
               "情绪不写结论词（紧张/愤怒/委屈），写成眉·眼·口·颌的可见动作。\n"
               "写完之后必须调 h3.lint 机检；有 FAIL 改完重检，不要只解释。"},

    {"id": "compose", "name": "合成成片",
     "prompt": "按镜头顺序拼接，铺音轨并对齐时长，输出一条成片。能直拼就不重编码。"
               "拼接前先核对：镜头顺序与镜号一致、每段时长之和与分镜表一致、"
               "段缝处的画幅与色调没有跳变。有缺失镜头先列出来问用户，不要拿别的镜头顶上。"},
]

# 内置一份最小可跑流程，是配置文件缺失/损坏时的兜底。
# 它不是「某个工作流的参数表」（那种该进 workflows/_spec），而是流程配置的默认值本身：
# 迁到 workflows/_spec 会让「流程配置」反过来依赖「工作流目录」，两者不是同一层的东西。
# hardcode-ok: 流程配置的兜底默认值，不是可外置的工作流参数
BUILTIN_PIPELINES: list[dict[str, Any]] = [
    {"id": "script-film", "name": "剧本成片",
     "desc": "剧本 → 资产 → 概念图 → 分镜 → 镜头 → 成片",
     "steps": [
         {"id": "extract", "name": "提取资产", "skill": "asset-extract", "capability": "text"},
         {"id": "concept", "name": "资产概念图", "skill": "concept-art", "capability": "image"},
         {"id": "storyboard", "name": "分镜拆解", "skill": "storyboard", "capability": "text"},
         {"id": "shot", "name": "镜头视频", "skill": "shot-video", "capability": "video"},
         {"id": "compose", "name": "合成成片", "skill": "compose", "capability": "video"},
     ]},
]

ENGINE_SOURCE = {"step": "本步指定", "global": "全局默认", "auto": "自动挑选", "none": "未配置"}


class ConfigError(ValueError):
    """配置不合法：文案要能照着改。"""


def path():
    return config.DATA_DIR / "agent_pipelines.json"


def _builtin() -> dict[str, Any]:
    data = copy.deepcopy(EMPTY)
    data["skills"] = copy.deepcopy(BUILTIN_SKILLS)
    data["pipelines"] = copy.deepcopy(BUILTIN_PIPELINES)
    return data


def _clean_id(value: Any, what: str) -> str:
    text = str(value or "").strip().lower()
    if not text:
        raise ConfigError(f"{what} 不能为空")
    if not ID_RE.match(text):
        raise ConfigError(f"{what} 只能用小写字母、数字、点、下划线、连字符：{text}")
    return text


def _text(value: Any, limit: int = MAX_PROMPT) -> str:
    return str(value or "").strip()[:limit]


def _clean_gate(raw: Any) -> dict[str, Any]:
    """一步的确认点。形状与 `ui.ask` 的分组完全一致，前端复用同一个渲染器。

    两个方向都要能表达，因为它们是两件事：
    `before` 是「还没花钱，先确认参数」（画幅、风格、数量）；
    `after` 是「已经出了东西，确认要不要留」（勾资产、剔镜头）。
    只用一个 `when` 表达不了「前后都确认」，所以内部存两个布尔，
    外面写 `when: "before"` 也只是简写。

    剪枝上限直接复用确认卡那一套：模型（或人手写配置）偶尔会给出 8 组 × 20 项，
    一张卡比聊天记录还长，用户直接关掉。
    """
    gate = raw if isinstance(raw, dict) else {}
    when = str(gate.get("when") or "").strip().lower()
    before = gate.get("before") is True or when == "before"
    after = gate.get("after") is True or when == "after"
    groups: list[dict[str, Any]] = []
    rows = gate.get("groups")
    for group in (rows if isinstance(rows, list) else [])[:MAX_ASK_GROUPS]:
        if not isinstance(group, dict):
            continue
        options = []
        opts = group.get("options")
        for opt in (opts if isinstance(opts, list) else [])[:MAX_ASK_OPTIONS]:
            if not isinstance(opt, dict):
                continue
            options.append({
                "value": _text(opt.get("value") or opt.get("label"), 60),
                "label": _text(opt.get("label") or opt.get("value"), 60),
                "desc": _text(opt.get("desc"), 80),
                "checked": bool(opt.get("checked")),
            })
        if not options:
            continue
        groups.append({
            "key": _text(group.get("key"), 24) or f"g{len(groups) + 1}",
            "label": _text(group.get("label"), 40),
            "multi": group.get("multi") is not False,
            "options": options,
        })
    return {"before": before, "after": after,
            "note": _text(gate.get("note"), 200), "groups": groups}


def load() -> dict[str, Any]:
    """读配置；文件不在或坏了就回到内置（内置是可跑的最小集）。"""
    file = path()
    if not file.is_file():
        return _builtin()
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _builtin()
    if not isinstance(data, dict):
        return _builtin()
    out = copy.deepcopy(EMPTY)
    defaults = data.get("defaults")
    if isinstance(defaults, dict):
        for key in ("provider", "model", "skill"):
            out["defaults"][key] = _text(defaults.get(key), 120)
    for key in ("skills", "pipelines"):
        rows = data.get(key)
        if isinstance(rows, list):
            out[key] = [row for row in rows if isinstance(row, dict)]
    if not out["skills"] and not out["pipelines"]:
        return _builtin()
    return out


def save(data: dict[str, Any]) -> None:
    """原子写。中途断电不会留下半份 JSON，也不会丢上一版。"""
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({**data, "version": VERSION}, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(file.parent), prefix=".pipelines-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, file)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------- 引擎解析

def _providers() -> dict[str, dict[str, Any]]:
    return {str(row.get("id")): row for row in provider_store.providers()}


def _models() -> list[dict[str, Any]]:
    return provider_store.gen_models()


def _pick_model(provider_id: str, capability: str) -> dict[str, Any] | None:
    """在指定厂商下按能力挑一个可用模型；没 key 的不挑。"""
    for row in _models():
        if provider_id and str(row.get("provider") or "") != provider_id:
            continue
        if row.get("needs_config"):
            continue
        if capability and str(row.get("capability") or "") != capability:
            continue
        return row
    return None


def _auto_engine(capability: str) -> tuple[str, str, str]:
    """全局也没配时的兜底：按能力挑第一个「有凭据」的模型。"""
    row = _pick_model("", capability)
    if not row:
        return "", "", ""
    return str(row.get("provider") or ""), str(row.get("id") or ""), str(row.get("label") or "")


def resolve_engine(step: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    """一步实际用哪家厂商、哪个模型，以及这个结论是怎么来的。

    三级回退，每一级都要能说清来源——否则用户看到「用的是 A」却不知道
    自己什么时候选的 A，出了问题只能猜。
    """
    capability = _text(step.get("capability"), 20) or "image"
    step_provider = _text(step.get("provider"), 60)
    step_model = _text(step.get("model"), 120)
    if step_provider or step_model:
        provider, model, source = step_provider, step_model, "step"
    elif defaults.get("provider") or defaults.get("model"):
        provider, model, source = _text(defaults.get("provider"), 60), _text(defaults.get("model"), 120), "global"
    else:
        provider, model, source = "", "", "auto"
    if not model:
        row = _pick_model(provider, capability)
        if row:
            model = str(row.get("id") or "")
            provider = provider or str(row.get("provider") or "")
            source = source if source != "auto" else "auto"
    label = ""
    for row in _models():
        if str(row.get("id") or "") == model:
            label = str(row.get("label") or "")
            provider = provider or str(row.get("provider") or "")
            break
    if not provider and not model:
        return {"provider": "", "model": "", "model_label": "", "source": "none",
                "source_label": ENGINE_SOURCE["none"], "capability": capability}
    return {"provider": provider, "model": model, "model_label": label, "source": source,
            "source_label": ENGINE_SOURCE.get(source, source), "capability": capability}


def public() -> dict[str, Any]:
    """给前端 / 助手的完整视图：每一步都带 resolved。"""
    data = load()
    defaults = data["defaults"]
    pipelines = []
    for pipe in data["pipelines"]:
        row = copy.deepcopy(pipe)
        row["steps"] = [dict(step, resolved=resolve_engine(step, defaults))
                        for step in (pipe.get("steps") or []) if isinstance(step, dict)]
        pipelines.append(row)
    return {
        "defaults": defaults,
        "skills": copy.deepcopy(data["skills"]),
        "pipelines": pipelines,
        "engines": [{"provider": r.get("provider") or "", "model": r.get("id") or "",
                     "label": r.get("label") or r.get("id") or "",
                     "capability": r.get("capability") or "",
                     "provider_label": r.get("provider_label") or r.get("provider") or "",
                     "needs_config": bool(r.get("needs_config"))}
                    for r in _models()],
        "sources": ENGINE_SOURCE,
        # 两个字数额度给前端提示用。前端不写死这两个数：写在页面上就是第二份来源，
        # 后端调了额度而页面还在按旧数字提醒，用户会以为自己被静默截断了。
        "limits": {"prompt": MAX_PROMPT, "context": SKILL_IN_CONTEXT},
    }


# --------------------------------------------------------------- 写入校验

def _known_skill(data: dict[str, Any]) -> set[str]:
    return {str(s.get("id") or "") for s in data.get("skills") or []}


def _check_engine(step: dict[str, Any], provs: dict[str, dict[str, Any]]) -> None:
    provider = _text(step.get("provider"), 60)
    if provider and provider not in provs:
        raise ConfigError(f"厂商 {provider} 还没在模型接入里登记")
    if not provider and _text(step.get("model"), 120):
        raise ConfigError("填了模型却没填厂商，换一家厂商后这个模型 id 可能不存在")


def normalize_pipeline(payload: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """把外部传进来的流程剪成合法形状。多余的字段一律丢掉，不落盘。"""
    pipe_id = _clean_id(payload.get("id"), "流程 id")
    steps_raw = payload.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ConfigError("流程至少要有一步")
    if len(steps_raw) > MAX_STEPS:
        raise ConfigError(f"流程最多 {MAX_STEPS} 步")
    skills = _known_skill(data)
    provs = _providers()
    steps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in steps_raw:
        if not isinstance(item, dict):
            continue
        step_id = _clean_id(item.get("id"), "步骤 id")
        if step_id in seen:
            raise ConfigError(f"步骤 id 重复：{step_id}")
        seen.add(step_id)
        skill = _text(item.get("skill"), 60)
        if skill and skill not in skills:
            raise ConfigError(f"步骤 {step_id} 引用了不存在的技能 {skill}")
        params = item.get("params") if isinstance(item.get("params"), dict) else {}
        step = {
            "id": step_id,
            "name": _text(item.get("name"), 40) or step_id,
            "skill": skill,
            "capability": _text(item.get("capability"), 20) or "",
            "provider": _text(item.get("provider"), 60),
            "model": _text(item.get("model"), 120),
            "params": {str(k)[:40]: v for k, v in list(params.items())[:12]},
            "gate": _clean_gate(item.get("gate")),
            "enabled": item.get("enabled") is not False,
        }
        _check_engine(step, provs)
        steps.append(step)
    if not steps:
        raise ConfigError("流程里没有可用步骤")
    return {"id": pipe_id, "name": _text(payload.get("name"), 40) or pipe_id,
            "desc": _text(payload.get("desc"), 200), "steps": steps}


def _replace_in_place(rows: list[dict[str, Any]], row: dict[str, Any]) -> list[dict[str, Any]]:
    """同 id 的行原地换掉，新 id 才追加。

    早先是「删掉旧的再 append」，效果是每改一次，这一条就跳到列表末尾：
    用户改的是第一张技能卡，保存完再打开页面，第一张已经是别的技能——
    看起来像「改的内容没了」，实际是顺序被换了。顺序是用户的记忆线索，不该被写操作改掉。
    """
    out = list(rows)
    for i, old in enumerate(out):
        if str(old.get("id")) == str(row.get("id")):
            out[i] = row
            return out
    out.append(row)
    return out


def upsert_pipeline(payload: dict[str, Any]) -> dict[str, Any]:
    data = load()
    pipe = normalize_pipeline(payload, data)
    data["pipelines"] = _replace_in_place(data["pipelines"], pipe)
    save(data)
    return pipe


def remove_pipeline(pipeline_id: str) -> int:
    data = load()
    before = len(data["pipelines"])
    data["pipelines"] = [row for row in data["pipelines"]
                         if str(row.get("id")) != str(pipeline_id or "")]
    if before != len(data["pipelines"]):
        save(data)
    return before - len(data["pipelines"])


def upsert_skill(payload: dict[str, Any]) -> dict[str, Any]:
    skill = {"id": _clean_id(payload.get("id"), "技能 id"),
             "name": _text(payload.get("name"), 40) or _clean_id(payload.get("id"), "技能 id"),
             "prompt": _text(payload.get("prompt"))}
    if not skill["prompt"]:
        raise ConfigError("技能要有提示词内容")
    # 场景元数据：从 SKILL.md 导入时带进来，给提示词面板按载体/任务筛选。
    # 老的前端只提交 id/name/prompt，所以下面用 merge 保留已有字段——否则用户
    # 在流程配置页改一个字，技能的 targets/tasks/source 就被静默抹掉了。
    for key, limit in (("desc", 300), ("source", 40), ("origin", 160)):
        value = _text(payload.get(key), limit)
        if value:
            skill[key] = value
    for key in ("targets", "tasks"):
        rows = payload.get(key)
        if isinstance(rows, list):
            # 空列表也要写进去：用户在页面上把「视频 / 图片」两个勾都去掉，
            # 意思是「不限制载体」，不是「保留上次的选择」。
            skill[key] = [_text(x, 40) for x in rows if str(x or "").strip()][:8]
    for key in ("builtin", "auto"):
        if key in payload:
            # 同理 auto=False 必须能存下来，否则取消勾选后 merge 会把旧 true 找回来，
            # 用户永远关不掉自动内嵌。
            skill[key] = bool(payload.get(key))
    data = load()
    old = next((row for row in data["skills"]
                if str(row.get("id") or "") == skill["id"]), {})
    for key in ("desc", "source", "origin", "targets", "tasks", "builtin", "auto"):
        if key not in skill and key in old:
            skill[key] = old[key]
    data["skills"] = _replace_in_place(data["skills"], skill)
    save(data)
    return skill


def remove_skill(skill_id: str) -> int:
    """删技能前先把引用它的步骤解绑——留着悬空引用，下次打开流程就报错。"""
    data = load()
    target = str(skill_id or "")
    removed = 0
    skills = []
    for row in data["skills"]:
        if str(row.get("id")) == target:
            removed += 1
            continue
        skills.append(row)
    if not removed:
        return 0
    data["skills"] = skills
    for pipe in data["pipelines"]:
        for step in pipe.get("steps") or []:
            if str(step.get("skill") or "") == target:
                step["skill"] = ""
    save(data)
    return removed


def set_defaults(payload: dict[str, Any]) -> dict[str, Any]:
    data = load()
    provs = _providers()
    defaults = {}
    for key in ("provider", "model", "skill"):
        defaults[key] = _text(payload.get(key), 120)
    if defaults["provider"] and defaults["provider"] not in provs:
        raise ConfigError(f"厂商 {defaults['provider']} 还没在模型接入里登记")
    if not defaults["provider"] and defaults["model"]:
        raise ConfigError("填了默认模型却没填默认厂商")
    if defaults["skill"] and defaults["skill"] not in _known_skill(data):
        raise ConfigError(f"默认技能 {defaults['skill']} 不存在")
    data["defaults"] = defaults
    save(data)
    return defaults


def reset() -> dict[str, Any]:
    data = _builtin()
    save(data)
    return data


# --------------------------------------------------------------- 给模型的上下文

def context_doc() -> str:
    """拼进助手系统提示的一段流程说明。

    没有这一段，模型不知道「这台机器上定了哪几步、每步用哪家」，
    只能靠猜——猜出来的步骤名和用户配置对不上，配置就成了摆设。

    技能正文也要拼进来：只报技能名字的话，用户在设置页里写的提示词配方
    模型一个字都读不到，「技能」就退化成步骤的别名。正文按首次引用顺序去重
    （同一个技能被三个步骤引用，只写一遍），每条截断——配方本该是纪律，
    不是论文，写不下就该拆成两个技能。
    """
    data = public()
    rows = data["pipelines"]
    if not rows:
        return ""
    skills = {str(s.get("id") or ""): s for s in data["skills"]}
    lines = [CONTEXT_HEAD + "（用户可改，按这里的顺序执行）】"]
    for pipe in rows:
        lines.append(f"流程 {pipe.get('name') or pipe.get('id')}（id={pipe.get('id')}）："
                     f"{pipe.get('desc') or ''}".rstrip("："))
        for i, step in enumerate(pipe.get("steps") or [], 1):
            eng = step.get("resolved") or {}
            bits = [f"{i}. {step.get('name') or step.get('id')}"]
            skill = str(step.get("skill") or "")
            if skill:
                bits.append(f"技能={skills.get(skill, {}).get('name') or skill}")
            model = str(eng.get("model") or "")
            bits.append("引擎=" + (f"{model}（{eng.get('source_label')}）" if model else "未配置"))
            if step.get("enabled") is False:
                bits.append("已停用")
            lines.append("   " + " · ".join(bits))

    used: list[str] = []
    for pipe in rows:
        for step in pipe.get("steps") or []:
            sid = str(step.get("skill") or "")
            if sid and sid in skills and sid not in used:
                used.append(sid)
    if used:
        lines.append("【技能配方（步骤里标了技能的，按这份要求做）】")
        for sid in used:
            row = skills[sid]
            body = _text(row.get("prompt"), SKILL_IN_CONTEXT)
            lines.append(f"· {row.get('name') or sid}：{body}")

    # 画布提示词框会自动内嵌的技能：对话里只报名字与一句说明。
    # 正文由「技能工具」在模型调用时整段返回（skill_executor 的 guidance），
    # 系统提示里再塞一遍等于同一份配方每次对话付两遍 token；技能越多越亏。
    auto_rows = [row for row in data["skills"]
                 if row.get("auto") is True and str(row.get("id") or "") not in used]
    if auto_rows:
        lines.append("【可调用的技能（用技能工具或点名时按配方执行；正文在调用时返回）】")
        for row in auto_rows:
            sid = str(row.get("id") or "")
            desc = _text(row.get("desc") or "", 120)
            lines.append(f"· {row.get('name') or sid}（skill.pipe-{sid}）：{desc}".rstrip("："))

    # 剩下没挂步骤、也没自动内嵌的技能：只列名字与一句说明，正文等用户点名
    # 或模型调用技能工具时再取。整段塞进来会让上下文随技能数量线性膨胀。
    auto_ids = {str(row.get("id") or "") for row in auto_rows}
    spare = [row for row in data["skills"]
             if str(row.get("id") or "") not in used
             and str(row.get("id") or "") not in auto_ids]
    if spare:
        lines.append("【还没挂到步骤的技能（用户点名时再读全文）】")
        for row in spare:
            sid = str(row.get("id") or "")
            desc = _text(row.get("desc") or "", 120)
            lines.append(f"· {row.get('name') or sid}（skill.pipe-{sid}）：{desc}".rstrip("："))

    lines.append("规则：步骤里指定了引擎就用它；没指定用全局默认；全局也没配才按能力自动挑。"
                 "不要自行增删步骤，需要调整先问用户。"
                 "H3 提示稿写完必须先调 h3.lint 机检，有 FAIL 改完重检再交付。")
    return "\n".join(lines)
