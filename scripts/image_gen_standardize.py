# -*- coding: utf-8 -*-
"""把图片工作流 config 自动改造到 image-gen-standard/v1（云海标准生图模式）。

为什么需要它
------------
「所有生图工作流默认适配同一套模式」不能靠人记。这个工具把规范
（workflows/_spec/image_gen_standard.json + IMAGE_GEN_STANDARD.md）里的验收条目
机械地落到 `.config.json` 上：

  * 画质固定标准档：采样链参数（steps/cfg/sampler_name/scheduler/denoise）锁进 locked，
    quality 字段一律不出现（本地引擎只有标准画质）；
  * 数量走 batch_size：从 locked 释放到标准面，选项固定 1 / 2 / 4；
  * 派生尺寸收口：width/height/aspect_ratio/megapixels 由 resolution 统一换算，
    不单独摆可编辑框；
  * 产物必须是 image。

设计约束
--------
  * 不写死任何模型名 / 节点号 —— 节点号一律从原 config 的字段反查；
  * 不改动输入文件（R2 用户数据只增不毁）：默认只出报告，--out 才写新文件；
  * 无第三方依赖，单函数 ≤ 60 行。

用法
----
    python scripts/image_gen_standardize.py <config.json>              # 只检查，打印报告
    python scripts/image_gen_standardize.py <config.json> --out b.json # 写改造后的 config
    python scripts/image_gen_standardize.py <config.json> --json       # 报告以 JSON 输出

退出码 0 = 已符合标准（或 --out 成功写出）；1 = 检查发现不符合且未传 --out。
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

# 数据层常量：与 image_gen_standard.json / param_standard.json 对齐，不在此新增口径。
COUNT_OPTIONS = [1, 2, 4]
QUALITY_SAMPLING = ("steps", "cfg", "sampler_name", "scheduler", "denoise")
DERIVED_SIZE = ("width", "height", "aspect_ratio", "megapixels")
QUALITY_PARAM = "quality"
COUNT_PARAM = "batch_size"


def load_config(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("config 顶层必须是对象")
    return data


def iter_vars(cfg: dict[str, Any], section: str):
    """产出 (name, entry)，兼容 standard(带 var) / fields(带 name) / locked(带 input)。"""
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
    """从原 config 反查某个变量所属节点，绝不写死节点号。"""
    for section in ("standard", "fields", "locked"):
        for name, entry in iter_vars(cfg, section):
            if name == param and entry.get("node") is not None:
                return str(entry["node"])
    return None


def all_names(cfg: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for section in ("standard", "fields", "custom", "locked"):
        for name, _ in iter_vars(cfg, section):
            names.add(name)
    return names


def is_image(cfg: dict[str, Any]) -> bool:
    outputs = cfg.get("outputs") or {}
    primary = outputs.get("primary") or {}
    if str(primary.get("kind") or "").lower() == "image":
        return True
    return all(str(o.get("kind") or "").lower() != "video"
               for o in (outputs.get("all") or []))


def inspect(cfg: dict[str, Any]) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    checks["产物是图片"] = is_image(cfg)
    checks["无 quality 字段"] = QUALITY_PARAM not in all_names(cfg)
    names = all_names(cfg)
    checks["数量用 batch_size"] = COUNT_PARAM in names
    lock_inputs = {n for n, _ in iter_vars(cfg, "locked")}
    checks["画质采样参数已锁定"] = all(p in lock_inputs for p in QUALITY_SAMPLING)
    std_inputs = {n for n, _ in iter_vars(cfg, "standard")}
    # fields 的可见名是中文（宽/高），真正绑的节点输入在 input 键上；
    # 只看名字会漏掉没改造的宽高框。standard 里的 width/height 是换算来源，不算暴露。
    field_binds = {str(e.get("input")) for e in (cfg.get("fields") or [])
                   if isinstance(e, dict) and e.get("input") is not None}
    exposed_derived = set(DERIVED_SIZE) & field_binds
    checks["派生尺寸由 resolution 收口"] = not exposed_derived
    checks["分辨率入口存在"] = "resolution" in names or bool(std_inputs & set(DERIVED_SIZE))
    return {"ok": all(checks.values()), "checks": checks}


def adapt(cfg: dict[str, Any]) -> dict[str, Any]:
    """返回改造后的深拷贝，不改输入。"""
    out = copy.deepcopy(cfg)

    # 1) 画质：任何 quality 声明都删掉（本地固定标准档）
    for section in ("standard", "fields", "custom", "locked"):
        out[section] = [e for n, e in iter_vars(out, section) if n != QUALITY_PARAM]

    # 2) 采样链锁进 locked：节点号从原 config 反查，缺失就沿用同类已有 locked 节点
    locked = list(out.get("locked") or [])
    lock_inputs = {str(e.get("input")) for e in locked if isinstance(e, dict)}
    fallback_node = next((str(e.get("node")) for e in locked
                          if isinstance(e, dict) and e.get("node") is not None), None)
    for param in QUALITY_SAMPLING:
        if param in lock_inputs:
            continue
        node = node_of(out, param) or fallback_node
        entry: dict[str, Any] = {
            "input": param, "value": None,
            "reason": "标准生图模式：画质固定标准档，采样链写死模板基线"}
        if node is not None:
            entry["node"] = node
        locked.append(entry)
    out["locked"] = locked

    # 3) 数量走 batch_size：从 locked 释放，选项固定 1/2/4
    node = node_of(out, COUNT_PARAM)
    out["locked"] = [e for e in out["locked"]
                     if not (isinstance(e, dict) and str(e.get("input")) == COUNT_PARAM)]
    std = [e for n, e in iter_vars(out, "standard") if n != COUNT_PARAM]
    count_std: dict[str, Any] = {"var": COUNT_PARAM, "scale": {"kind": "identity"}}
    if node is not None:
        count_std["node"] = node
        count_std["input"] = COUNT_PARAM
    std.append(count_std)
    out["standard"] = std
    fields = [e for n, e in iter_vars(out, "fields") if n != COUNT_PARAM]
    fields.append({"id": "f_count", "node": node, "input": COUNT_PARAM,
                   "name": "生成数量", "type": "select", "default": 1,
                   "min": None, "max": None, "step": None,
                   "options": COUNT_OPTIONS, "random_enabled": None, "bind_prompt": None})
    out["fields"] = fields

    # 4) 派生尺寸不单独摆可编辑框；resolution 入口由导入器按 width/height 自动建
    out["fields"] = [e for e in out["fields"]
                     if str(e.get("input")) not in DERIVED_SIZE]

    # 5) 打上标准模式标记，供 AI / 下游识别
    out["image_standard"] = {
        "schema": "image-gen-standard/v1", "expose": ["ratio", "resolution", "count"],
        "hide": [QUALITY_PARAM], "quality_fixed": "standard",
        "count_options": COUNT_OPTIONS}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="图片工作流 config → image-gen-standard/v1")
    ap.add_argument("config", help="待检查/改造的 .config.json 路径")
    ap.add_argument("--out", help="写出改造后的 config（不传则只检查）")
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
    lines.append("结论: " + ("符合 image-gen-standard/v1" if stage["ok"]
                             else "不符合标准，请按提示改造"))
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
