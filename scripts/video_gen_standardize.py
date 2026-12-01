# -*- coding: utf-8 -*-
"""把视频工作流 config 自动改造到 video-gen-standard/v1（云海标准生视频模式）。

规则来自 workflows/_spec/video_gen_standard.json + VIDEO_GEN_STANDARD.md：

  * 画质固定标准档：采样链参数锁进 locked，不出现 quality；
  * 分辨率收口：width/height/aspect_ratio/megapixels 由 resolution 统一换算；
  * 时长标准档 5/10 秒，按帧表达的工作流保留 total_frames/fps 换算；
  * 数量按能力：模板声明 batch_size/n 才开放 1/2/4，不伪造批处理；
  * 产物必须是 video。

不写死模型名 / 节点号，不改输入文件；默认只检查，--out 才写新文件。
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

COUNT_OPTIONS = [1, 2, 4]
# 老模板至少有 5 / 10 两档就算合规（不逼着历史模板补档）；
# adapt 写出去的完整档位是 5 / 10 / 15，面板另外允许 1–30 自定义。
BASE_DURATION_OPTIONS = [5, 10]
DURATION_OPTIONS = [5, 10, 15]
SAMPLING = ("steps", "cfg", "sampler_name", "scheduler", "denoise", "guidance_scale")
DERIVED_SIZE = ("width", "height", "aspect_ratio", "megapixels")
DERIVED_TIME = ("total_frames", "fps")
QUALITY_PARAM = "quality"


def load_config(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("config 顶层必须是对象")
    return data


def iter_vars(cfg: dict[str, Any], section: str):
    for entry in cfg.get(section) or []:
        if not isinstance(entry, dict):
            continue
        if section == "standard":
            name = entry.get("var")
        elif section == "fields":
            name = entry.get("name") or entry.get("id")
        else:
            name = entry.get("input")
        if name:
            yield str(name), entry


def node_of(cfg: dict[str, Any], param: str) -> str | None:
    for section in ("standard", "fields", "locked"):
        for name, entry in iter_vars(cfg, section):
            if name == param and entry.get("node") is not None:
                return str(entry["node"])
    return None


def all_names(cfg: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for section in ("standard", "fields", "custom", "locked"):
        for name, _ in iter_vars(cfg, section):
            out.add(name)
    return out


def is_video(cfg: dict[str, Any]) -> bool:
    outputs = cfg.get("outputs") or {}
    primary = outputs.get("primary") or {}
    if str(primary.get("kind") or "").lower() == "video":
        return True
    return any(str(o.get("kind") or "").lower() == "video"
               for o in (outputs.get("all") or []))


def duration_decl(cfg: dict[str, Any]):
    for entry in cfg.get("fields") or []:
        if isinstance(entry, dict) and str(entry.get("input")) == "duration_seconds":
            return entry
    for entry in cfg.get("standard") or []:
        if isinstance(entry, dict) and str(entry.get("var")) == "duration_seconds":
            return entry
    return None


def drop_field_binds(cfg: dict[str, Any], binds) -> list[dict[str, Any]]:
    """fields 的 name 是中文标签；真正绑定的是 input，按它过滤才不会漏掉旧控件。"""
    skip = set(binds)
    return [e for e in (cfg.get("fields") or [])
            if not (isinstance(e, dict) and str(e.get("input")) in skip)]


def count_name(cfg: dict[str, Any]) -> str:
    names = all_names(cfg)
    for name in ("batch_size", "n"):
        if name in names:
            return name
    return ""


def inspect(cfg: dict[str, Any]) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    names = all_names(cfg)
    checks["产物是视频"] = is_video(cfg)
    checks["无 quality 字段"] = QUALITY_PARAM not in names
    checks["分辨率入口存在"] = ("resolution" in names
                              or bool(names & set(DERIVED_SIZE)))
    checks["时长入口存在"] = ("duration_seconds" in names
                            or bool(names & set(DERIVED_TIME)))
    decl = duration_decl(cfg) or {}
    opts = [int(o) for o in (decl.get("options") or [])
            if str(o).isdigit() or isinstance(o, int)]
    checks["时长档位含 5/10"] = set(BASE_DURATION_OPTIONS).issubset(set(opts))
    field_binds = {str(e.get("input")) for e in (cfg.get("fields") or [])
                   if isinstance(e, dict) and e.get("input") is not None}
    checks["派生尺寸已收口"] = not (set(DERIVED_SIZE) & field_binds)
    lock_inputs = {n for n, _ in iter_vars(cfg, "locked")}
    checks["画质采样参数已锁定"] = all(p in lock_inputs for p in SAMPLING)
    cname = count_name(cfg)
    if cname:
        cdecl = None
        for section in ("fields", "standard"):
            for name, entry in iter_vars(cfg, section):
                if name == cname:
                    cdecl = entry
                    break
            if cdecl:
                break
        counts = [int(o) for o in ((cdecl or {}).get("options") or [])
                  if str(o).isdigit() or isinstance(o, int)]
        checks["数量档为 1/2/4"] = set(COUNT_OPTIONS).issubset(set(counts))
    else:
        # 模板不支持批处理：不摆数量胶囊是合规的，不该为了凑检查造一个假字段。
        checks["数量档为 1/2/4（无批处理跳过）"] = True
    return {"ok": all(checks.values()), "checks": checks}


def adapt(cfg: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(cfg)

    for section in ("standard", "fields", "custom", "locked"):
        out[section] = [e for n, e in iter_vars(out, section) if n != QUALITY_PARAM]

    locked = list(out.get("locked") or [])
    lock_inputs = {str(e.get("input")) for e in locked if isinstance(e, dict)}
    fallback_node = next((str(e.get("node")) for e in locked
                          if isinstance(e, dict) and e.get("node") is not None), None)
    for param in SAMPLING:
        if param in lock_inputs:
            continue
        node = node_of(out, param) or fallback_node
        entry: dict[str, Any] = {
            "input": param, "value": None,
            "reason": "标准生视频模式：画质固定标准档，采样链写死模板基线"}
        if node is not None:
            entry["node"] = node
        locked.append(entry)
    out["locked"] = locked

    # 时长：标准档 5/10 秒；只改能落地的 duration_seconds，不动节点号。
    dnode = node_of(out, "duration_seconds")
    standard = [e for n, e in iter_vars(out, "standard") if n != "duration_seconds"]
    standard.append({"var": "duration_seconds", "scale": {"kind": "identity"},
                     **({"node": dnode, "input": "duration_seconds"} if dnode else {})})
    out["standard"] = standard
    fields = drop_field_binds(out, ["duration_seconds"])
    fields.append({"id": "f_duration", "node": dnode, "input": "duration_seconds",
                   "name": "视频时长", "type": "select", "default": 5,
                   "min": 1, "max": 30, "step": 1,
                   "options": DURATION_OPTIONS, "random_enabled": None,
                   "bind_prompt": None})
    out["fields"] = fields

    # 批处理按能力开放；H3 这类一次一条的模板不伪造 batch_size。
    cname = count_name(out)
    if cname:
        cnode = node_of(out, cname)
        out["locked"] = [e for e in out["locked"]
                         if not (isinstance(e, dict) and str(e.get("input")) == cname)]
        standard = [e for n, e in iter_vars(out, "standard") if n != cname]
        standard.append({"var": cname, "scale": {"kind": "identity"},
                         **({"node": cnode, "input": cname} if cnode else {})})
        out["standard"] = standard
        fields = drop_field_binds(out, [cname])
        fields.append({"id": "f_count", "node": cnode, "input": cname,
                       "name": "生成条数", "type": "select", "default": 1,
                       "min": None, "max": None, "step": None,
                       "options": COUNT_OPTIONS, "random_enabled": None,
                       "bind_prompt": None})
        out["fields"] = fields

    # 派生尺寸/帧数不单独摆可编辑框。
    out["fields"] = [e for e in out["fields"]
                     if str(e.get("input")) not in DERIVED_SIZE + DERIVED_TIME]
    hidden = [str(x) for x in (out.get("panel") or {}).get("hidden") or []]
    for name in DERIVED_SIZE + DERIVED_TIME + (QUALITY_PARAM,):
        if name not in hidden:
            hidden.append(name)
    out["panel"] = {**(out.get("panel") or {}), "hidden": hidden}

    out["video_standard"] = {
        "schema": "video-gen-standard/v1",
        "expose": ["ratio", "resolution", "duration", "count"] if cname
                  else ["ratio", "resolution", "duration"],
        "hide": [QUALITY_PARAM], "quality_fixed": "standard",
        "duration_options": DURATION_OPTIONS,
        "count_options": COUNT_OPTIONS if cname else [],
    }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="视频工作流 config → video-gen-standard/v1")
    ap.add_argument("config", help="待检查/改造的 .config.json")
    ap.add_argument("--out", help="写出改造后的 config（不传只检查）")
    ap.add_argument("--json", action="store_true", help="报告以 JSON 输出")
    args = ap.parse_args(argv)
    cfg = load_config(Path(args.config))
    before = inspect(cfg)
    if args.out:
        result = adapt(cfg)
        after = inspect(result)
        Path(args.out).write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report = {"source": args.config, "output": args.out,
                  "before": before, "after": after}
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json
              else _text(report, adapted=True))
        return 0 if after["ok"] else 1
    report = {"source": args.config, "before": before}
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json
          else _text(report, adapted=False))
    return 0 if before["ok"] else 1


def _text(report: dict[str, Any], adapted: bool) -> str:
    stage = report.get("after", report["before"])
    lines = [f"config: {report['source']}"]
    if adapted:
        lines.append(f"输出  : {report['output']}")
    for name, ok in stage["checks"].items():
        lines.append(f"  [{'OK' if ok else 'NG'}] {name}")
    lines.append("结论: " + ("符合 video-gen-standard/v1" if stage["ok"]
                             else "不符合标准，请按提示改造"))
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
