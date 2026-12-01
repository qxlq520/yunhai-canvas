# -*- coding: utf-8 -*-
"""把外部 SKILL.md 技能包导入云海 Canvas Agent 技能库（agent_pipelines）。

用法：
    python scripts\\import_skill_packages.py --library <技能库根目录> [--skill 名称=相对路径] [--apply] [--force]

例如（本机个人资料库）：
    python scripts\\import_skill_packages.py --library "D:\\个人资料库" --apply

默认扫描技能库下常见布局（<root>/skills/<id>/SKILL.md 与 <root>/<id>/SKILL.md），
把每份 SKILL.md 的 frontmatter（name / description / license）与正文解析后，
经 agent_pipelines.upsert_skill 落进 data/agent_pipelines.json。

导入的技能会标记 auto=true，从而出现在 Agent 的 function calling 工具清单里，
模型可在对话中自动调用它（技能配方作为指导回喂主模型，由主模型按配方产出）。

不写死任何个人路径：库根目录必须由 --library 传入。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import agent_pipelines, prompt_skills  # noqa: E402


def discover(library: Path) -> dict[str, Path]:
    """扫描技能库，返回 {skill_id: SKILL.md 路径}。

    认两种常见布局：
      <library>/skills/<id>/SKILL.md   （合集仓库）
      <library>/<id>/SKILL.md          （单技能仓库）
    同名 id 先到先得；顶层优先于 skills/ 子目录。
    """
    found: dict[str, Path] = {}
    if not library.is_dir():
        return found
    for candidate in sorted(library.glob("*/SKILL.md")):
        found.setdefault(candidate.parent.name, candidate)
    skills_dir = library / "skills"
    if skills_dir.is_dir():
        for candidate in sorted(skills_dir.glob("*/SKILL.md")):
            found.setdefault(candidate.parent.name, candidate)
    return found


def plan(found: dict[str, Path]) -> list[dict]:
    rows: list[dict] = []
    for skill_id, path in found.items():
        row: dict = {"id": skill_id, "path": str(path)}
        try:
            text = path.read_text(encoding="utf-8")
            skill = prompt_skills.parse_skill_md(text, fallback_id=skill_id)
            row.update({"status": "ok", "name": skill.get("name"),
                        "targets": skill.get("targets"), "tasks": skill.get("tasks")})
        except (OSError, ValueError) as exc:
            row["status"] = f"error: {exc}"
        rows.append(row)
    return rows


def apply(found: dict[str, Path], force: bool = False,
          auto_ids: set[str] | None = None) -> dict:
    """导入技能。auto_ids 里的技能标记 auto=True（可被 Agent 自动调用），
    其余保持 auto=False（仍可被用户按名字点名，不占工具清单）。"""
    data = agent_pipelines.load()
    known = {str(row.get("id") or "") for row in data.get("skills") or []}
    auto_set = {str(x).strip() for x in (auto_ids or set()) if str(x).strip()}
    added: list[str] = []
    skipped: list[str] = []
    for skill_id, path in found.items():
        try:
            text = path.read_text(encoding="utf-8")
            skill = prompt_skills.parse_skill_md(text, fallback_id=skill_id)
        except (OSError, ValueError) as exc:
            skipped.append(f"{skill_id}: 解析失败 {exc}")
            continue
        if str(skill.get("id")) in known and not force:
            skipped.append(f"{skill_id}: 已存在（--force 可覆盖）")
            continue
        skill["builtin"] = False
        skill["auto"] = str(skill.get("id")) in auto_set
        try:
            agent_pipelines.upsert_skill(skill)
            added.append(str(skill.get("id")))
        except Exception as exc:  # noqa: BLE001
            skipped.append(f"{skill_id}: 写入失败 {exc}")
    return {"added": added, "skipped": skipped,
            "total": len(agent_pipelines.load().get("skills") or [])}


def main() -> int:
    parser = argparse.ArgumentParser(description="导入外部 SKILL.md 技能包到 Agent 技能库")
    parser.add_argument("--library", required=True, help="技能库根目录（含 SKILL.md 的仓库/目录）")
    parser.add_argument("--apply", action="store_true", help="真正写入；缺省只干跑打印计划")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的同名技能")
    parser.add_argument("--only", default="",
                        help="只导入这些 id（逗号分隔）；缺省导入全部发现的")
    parser.add_argument("--auto", default="",
                        help="这些 id 标记为可自动调用（逗号分隔）；其余导入为可点名技能")
    args = parser.parse_args()

    library = Path(args.library).expanduser()
    found = discover(library)
    only = {x.strip() for x in str(args.only or "").split(",") if x.strip()}
    if only:
        found = {k: v for k, v in found.items() if k in only}
    auto_ids = {x.strip() for x in str(args.auto or "").split(",") if x.strip()}
    print(f"=== 技能库：{library} ===")
    print(f"发现 {len(found)} 个技能包（only={sorted(only) or '全部'}）")
    for row in plan(found):
        mark = "OK " if row["status"] == "ok" else "!! "
        print(f"{mark}{row['id']}: {row['status']}  ({row.get('name') or ''})")
    if not found:
        print("没有找到 SKILL.md：确认目录布局为 <id>/SKILL.md 或 skills/<id>/SKILL.md，"
              "或检查 --only 过滤的 id 是否正确")
        return 1
    if args.apply:
        print("\n=== 开始导入 ===")
        result = apply(found, force=args.force, auto_ids=auto_ids)
        print(f"导入 {len(result['added'])} 条，跳过 {len(result['skipped'])} 条，"
              f"技能库共 {result['total']} 条")
        for item in result["added"]:
            print(f"  + {item}")
        for item in result["skipped"]:
            print(f"  - {item}")
    else:
        print("\n（干跑结束。真正写入 data/agent_pipelines.json 请加 --apply）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
