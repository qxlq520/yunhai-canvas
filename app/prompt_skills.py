# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 技能正文来自 data/prompt-skills/*.md，这里只做解析与装配
"""提示词技能：SKILL.md 解析、内置安装、按场景挑选。

为什么复用 `agent_pipelines` 的技能库，而不是另建一份
----------------------------------------------------
云海已经有「流程步骤 → 技能（提示词配方）→ 厂商/模型」这一层，`skills` 就是
用户可编辑的数据（data/agent_pipelines.json），助手聊天时也会把配方拼进上下文。
提示词框是同一台机器上的第二个消费方：如果它再读一份独立文件，用户在设置页
改了配方，提示词扩写却还在用旧版——两份事实来源必然漂移。

所以本模块只做三件事：
  1. 把 SKILL.md（ComfyUI 那批技能的通用格式）解析成 agent_pipelines 的技能条目；
  2. 把 data/prompt-skills/ 里的内置配方幂等装进同一份技能库；
  3. 给 /api/prompt-tasks 按「用户指定 → 全局默认 → 场景自动匹配」挑一条配方。

frontmatter 只用 `key: value` 与 `[a, b]` 两种写法，不引 YAML 依赖：技能文件是
给人写的配置，没必要为它拖一个解析器进来。未知字段忽略，缺字段给安全默认值。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import agent_pipelines, config

BUILTIN_DIR = config.DATA_DIR / "prompt-skills"
MAX_BODY = 6000           # 单条技能正文上限；超长说明该拆技能，不该塞进 system
MAX_DESC = 300
TARGETS = ("h3", "image")
TASKS = ("expand", "adapt", "translate", "polish")

_FM_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)\s*:\s*(.*)$")


def _scalar(value: str) -> str:
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1].strip()
    return text


def _list(value: str) -> list[str]:
    text = str(value or "").strip().strip("[]")
    return [part.strip().strip("\"'") for part in text.split(",") if part.strip()]


def _safe_id(value: str) -> str:
    """文件名 / 中文名 → 合法技能 id。

    agent_pipelines 的 id 正则要求首字符是字母或数字；用户上传 `_01 打戏.md`
    这种很常见的文件名，直接交给它会整单失败。这里统一清洗并补前缀。
    """
    text = re.sub(r"[^a-z0-9._-]+", "-", str(value or "").strip().lower())
    text = text.strip("-._")
    if not text:
        return ""
    if not text[0].isalnum():
        text = "s-" + text
    return text[:40].rstrip("-._")


def parse_skill_md(text: str, fallback_id: str = "") -> dict[str, Any]:
    """把一份 SKILL.md 转成 agent_pipelines 的技能条目。

    `name` 是显示名；技能 id 取调用方给的 fallback_id（导入时用户可改），
    没给就用 frontmatter 的 name。正文取 frontmatter 之后的全部内容。
    """
    raw = str(text or "").replace("\r\n", "\n").strip()
    front: dict[str, str] = {}
    body = raw
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end >= 0:
            for line in raw[3:end].split("\n"):
                m = _FM_LINE.match(line.strip())
                if m:
                    front[m.group(1).lower()] = _scalar(m.group(2))
            body = raw[end + 4:].lstrip("\n")
    body = body.strip()[:MAX_BODY]
    if not body:
        raise ValueError("SKILL.md 没有正文（frontmatter 之后要写提示词配方）")
    name = front.get("name") or fallback_id
    skill_id = _safe_id(fallback_id) or _safe_id(name)
    if not skill_id:
        raise ValueError("没法从文件名或 name 生成合法技能 id，请在上传时指定 id")
    out: dict[str, Any] = {
        "id": skill_id,
        "name": name[:40],
        "prompt": body,
        "desc": front.get("description", "")[:MAX_DESC],
    }
    targets = _list(front.get("targets", ""))
    tasks = _list(front.get("tasks", ""))
    if targets:
        # SKILL.md 按人类语言写 video/image；云海的 /api/prompt-tasks 内部把
        # 视频载体叫 h3。不映射的话视频技能的 targets 会是空，自动匹配会把它
        # 当成「通吃」，于是图片节点也会命中视频配方。
        alias = {"video": "h3", "h3": "h3", "image": "image"}
        mapped = [alias.get(x, x) for x in targets]
        out["targets"] = [x for x in mapped if x in TARGETS]
    if tasks:
        out["tasks"] = [x for x in tasks if x in TASKS]
    for key in ("source", "origin"):
        if front.get(key):
            out[key] = front[key][:160]
    if front.get("auto", "").lower() in ("true", "1", "yes"):
        out["auto"] = True
    return out


def builtin_skills() -> list[dict[str, Any]]:
    """读 data/prompt-skills/*.md；目录不存在返回空，不报错。"""
    if not BUILTIN_DIR.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for file in sorted(BUILTIN_DIR.glob("*.md")):
        try:
            row = parse_skill_md(file.read_text(encoding="utf-8"), file.stem)
        except (OSError, ValueError):
            continue
        row["builtin"] = True
        row["source"] = row.get("source") or "comfyui"
        rows.append(row)
    return rows


def install_builtins() -> dict[str, Any]:
    """把内置配方装进用户技能库。已存在的 id 一律跳过，不覆盖用户改过的内容。"""
    data = agent_pipelines.load()
    known = {str(row.get("id") or "") for row in data["skills"]}
    added: list[str] = []
    for row in builtin_skills():
        if row["id"] in known:
            continue
        try:
            agent_pipelines.upsert_skill(row)
        except ValueError:
            continue
        added.append(row["id"])
    return {"added": added, "total": len(agent_pipelines.load()["skills"])}


def all_skills() -> list[dict[str, Any]]:
    """用户技能库 + 尚未安装的内置技能（后者标 installed=false，供页面提示）。"""
    data = agent_pipelines.load()
    rows = [dict(row) for row in data["skills"]]
    known = {str(row.get("id") or "") for row in rows}
    for row in builtin_skills():
        if row["id"] not in known:
            row["installed"] = False
            rows.append(row)
    for row in rows:
        row.setdefault("installed", True)
        row.setdefault("targets", list(TARGETS))
        row.setdefault("tasks", list(TASKS))
    return rows


def select(skill_id: str, target: str = "h3", task: str = "expand") -> dict[str, Any] | None:
    """按「显式指定 → 全局默认 → 场景自动匹配」挑一条配方。

    自动匹配只认 frontmatter 里标了 auto 的技能，避免用户没配任何东西时
    突然多出一段长规则，把既有扩写行为悄悄改掉。
    """
    data = agent_pipelines.load()
    rows = [row for row in data["skills"] if isinstance(row, dict)]
    wanted = str(skill_id or "").strip()
    if not wanted:
        wanted = str(data.get("defaults", {}).get("skill") or "").strip()
    if wanted:
        return next((row for row in rows if str(row.get("id") or "") == wanted), None)
    for row in rows:
        targets = row.get("targets")
        tasks = row.get("tasks")
        if row.get("auto") is not True:
            continue
        if isinstance(targets, list) and targets and target not in targets:
            continue
        if isinstance(tasks, list) and tasks and task not in tasks:
            continue
        return row
    return None


def context_prompt(skill: dict[str, Any] | None) -> str:
    """拼进提示词 system 的那一段。用户额外说明的优先级仍高于这里。"""
    if not skill:
        return ""
    name = str(skill.get("name") or skill.get("id") or "技能")
    body = str(skill.get("prompt") or "").strip()[:MAX_BODY]
    if not body:
        return ""
    return ("\n\n【技能配方 · " + name[:40] +
            "（优先级低于「用户额外说明」，高于以下默认规则；冲突时照技能写）】\n" + body)
