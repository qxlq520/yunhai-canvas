# -*- coding: utf-8 -*-
"""依赖清单：应用/工作流导入时说清「要哪些权重、哪些节点、本机有没有」。

设计取舍
--------
  * **清单优先**：这里只产出「名称 + 类型 + 建议放置路径 + 状态」，从不下载、
    不复制、不执行任何第三方节点代码。下载与安装交给用户，符合 R5/R18。
  * **跨目录算命中**：ComfyUI 的模型目录不止一个（多盘符、软链、外接硬盘）。
    只要任一配置目录里有同名同类型文件就算有，标 `elsewhere` 并给路径；
    用户可一键「关联」把它记进账本，下次这台机器再导就不提示。
  * **不整读大权重**：默认按「文件名 + 大小」建索引，几万个权重也只 stat 不读盘。
    只有声明里带了 sha256、且需要确认命中项是不是同一个文件时才分块哈希。
  * **离线可降级**：ComfyUI 没开就拿不到节点表，节点状态标 `unknown` 而不是
    `missing`——不能因为执行端没开就说用户缺节点。

布局表（目录/输入名/节点来源）在 `workflows/_spec/dependency_layout.json`，
本模块不写死任何模型或节点清单（hardcode audit 的 model_list 类别）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from . import config, sysenv, workflow_probe

LAYOUT_FILE = config.ROOT / "workflows" / "_spec" / "dependency_layout.json"
LEDGER_FILE = config.DATA_DIR / "dependency-ledger.json"
_HASH_CHUNK = 1024 * 1024

_layout_cache: Optional[dict] = None


# ---------------------------------------------------------------- 布局与目录

def layout() -> dict:
    """读布局表并缓存：数据是随包文件，进程内不会变。"""
    global _layout_cache
    if _layout_cache is None:
        try:
            with open(LAYOUT_FILE, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            _layout_cache = data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            _layout_cache = {}
    return _layout_cache


def model_roots() -> list[Path]:
    """本机模型搜索根：显式配置优先，否则从 ComfyUI 根推断。

    多路径走 `sysenv.split_paths`，不写死盘符或分隔符（R13）。显式配置为空时
    尝试 `SIMPLE_COMFY_ROOT/models`（若存在）——这是最常见的安装形态，且只做
    存在性判断，探测不到就返回空，节点状态降为 unknown，不影响导入。
    """
    roots: list[Path] = []
    seen: set[str] = set()
    for item in list(config.COMFY_MODEL_DIRS) + _inferred_roots():
        key = sysenv.norm_key(item)
        if key not in seen and item.is_dir():
            seen.add(key)
            roots.append(item)
    return roots


def _inferred_roots() -> list[Path]:
    root = getattr(config, "COMFY_ROOT", None)
    if root:
        candidate = Path(root) / "models"
        return [candidate] if candidate.is_dir() else []
    return []


def role_dirs(role: str) -> list[str]:
    return list((layout().get("role_dirs") or {}).get(role) or [])


def _rel_path(file_name: str, role: str) -> str:
    """建议放置路径：声明给了子目录就保留，否则用布局表第一个候选目录。"""
    clean = str(file_name or "").replace("\\", "/").strip("/")
    if "/" in clean:
        return clean
    dirs = role_dirs(role)
    return f"{dirs[0]}/{clean}" if dirs else clean


def _role_of_dir(directory: str) -> str:
    """ComfyUI 模板里的 `directory`（如 text_encoders）反查 role。

    UI 工作流的 `properties.models[].directory` 就是 ComfyUI/models 下的子目录名，
    与 role_dirs 是同一套词，直接反查即可，不另建映射表。
    """
    target = str(directory or "").replace("\\", "/").strip("/").lower()
    if not target:
        return "unknown"
    for role, dirs in (layout().get("role_dirs") or {}).items():
        if target in {str(item).lower() for item in dirs}:
            return role
    return "unknown"


def target_dir(declared: str, role: str) -> str:
    """下载落盘用的子目录名（不含文件名）。

    依赖项的 `dir` 形如 `checkpoints/demo.safetensors`：有子目录就取它，只有文件名
    就落布局表第一个候选目录。这样「清单里写的放入路径」和「实际下载到哪」一致。
    """
    clean = str(declared or "").replace("\\", "/").strip("/")
    if "/" in clean:
        return clean.rsplit("/", 1)[0]
    if clean and not workflow_probe.is_model_file(clean):
        return clean
    return (role_dirs(role) or [""])[0]


# ---------------------------------------------------------------- 本地索引

def scan_models() -> dict:
    """按 root + role 目录建 {文件名小写: [命中]} 索引，只 stat 不读内容。"""
    index: dict[str, list[dict]] = {}
    for root in model_roots():
        for role in (layout().get("role_dirs") or {}):
            for dirname in role_dirs(role):
                base = root / dirname
                if not base.is_dir():
                    continue
                for path in base.rglob("*"):
                    if not path.is_file() or not workflow_probe.is_model_file(path.name):
                        continue
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    entry = {"path": str(path), "role": role, "size": stat.st_size,
                             "root": str(root)}
                    index.setdefault(path.name.lower(), []).append(entry)
    return index


def sha256_of(path: str) -> str:
    """分块哈希：只在声明带 sha256 需要比对时调用，避免整读大权重进内存。"""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while True:
                block = handle.read(_HASH_CHUNK)
                if not block:
                    break
                digest.update(block)
    except OSError:
        return ""
    return digest.hexdigest()


# ---------------------------------------------------------------- 账本

def read_ledger() -> dict:
    if not LEDGER_FILE.is_file():
        return {}
    try:
        with open(LEDGER_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_ledger(data: dict) -> None:
    LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER_FILE.with_name(
        f"{LEDGER_FILE.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, LEDGER_FILE)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except (OSError, SystemExit):
                pass


def relink(file_name: str, role: str, path: str) -> dict:
    """把「别处已有」的命中记进账本：后续任何应用导入都直接认它。"""
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise ValueError("这个文件不在本机，无法关联")
    data = read_ledger()
    links = data.setdefault("links", {})
    links[_link_key(file_name, role)] = {
        "path": str(resolved), "size": resolved.stat().st_size,
        "linked_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _write_ledger(data)
    return {"ok": True, "file": file_name, "path": str(resolved)}


def _link_key(file_name: str, role: str) -> str:
    return f"{role or 'unknown'}:{str(file_name or '').lower()}"


# ---------------------------------------------------------------- 提取

def extract(workflow: dict, declared: Optional[dict] = None,
            ui: Optional[dict] = None) -> dict:
    """从工作流 + 包内声明抽依赖清单；多个来源取并集，信息多的覆盖信息少的。

    三个来源：
      1. `declared`（包内 requirements 声明）——最权威，带 sha256/大小可直接校验；
      2. `workflow`（API 格式，id → {class_type, inputs}）——总能抽到，但只有文件名；
      3. `ui`（UI 格式，nodes[].properties.models）——ComfyUI 官方模板的约定，
         带 `url` / `directory`，是唯一能直接下载的来源。我们自己的工作流 json
         也带这个字段，所以「导入即可下载」不用额外配置。
    """
    declared = declared if isinstance(declared, dict) else {}
    role_by_input = layout().get("role_by_input") or {}
    skip = set(layout().get("skip_nodes") or [])
    models: dict[str, dict] = {}
    nodes: dict[str, dict] = {}

    def add_model(item: dict) -> None:
        name = str(item.get("file") or item.get("name") or "").strip()
        if not name or not workflow_probe.is_model_file(name):
            return
        role = str(item.get("role") or "unknown")
        key = f"{role}:{name.lower()}"
        prev = models.get(key) or {}
        # 后到的来源只补空缺，不拿空值覆盖已有信息（API 格式没有 url，会把
        # UI 格式刚读到的下载地址冲掉）。
        models[key] = {
            "file": name, "role": role,
            "dir": str(item.get("dir") or prev.get("dir") or
                       _rel_path(name, role)),
            "title": str(item.get("title") or prev.get("title") or ""),
            "sha256": str(item.get("sha256") or prev.get("sha256") or ""),
            "size": item.get("size") or prev.get("size"),
            "url": str(item.get("url") or prev.get("url") or ""),
            "source": str(item.get("source") or prev.get("source") or "")}

    def add_node(item: dict) -> None:
        klass = str(item.get("class_type") or item.get("name") or "").strip()
        if not klass or klass in skip:
            return
        nodes[klass] = {"class_type": klass,
                        "source": str(item.get("source") or
                                      (layout().get("node_sources") or {}).get(klass, ""))}

    for item in declared.get("models") or []:
        if isinstance(item, dict):
            add_model(item)
    for item in declared.get("nodes") or []:
        if isinstance(item, dict):
            add_node(item)

    if isinstance(workflow, dict):
        for node in workflow.values():
            if not isinstance(node, dict):
                continue
            add_node({"class_type": node.get("class_type")})
            for name, value in (node.get("inputs") or {}).items():
                if workflow_probe.is_model_file(value):
                    role = str(role_by_input.get(name) or "unknown")
                    add_model({"file": value, "role": role})

    for node in (ui or {}).get("nodes") or []:
        if not isinstance(node, dict):
            continue
        add_node({"class_type": node.get("type")})
        props = node.get("properties") if isinstance(node.get("properties"), dict) else {}
        for item in props.get("models") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            directory = str(item.get("directory") or "").replace("\\", "/").strip("/")
            add_model({
                "file": name, "role": _role_of_dir(directory),
                "dir": f"{directory}/{name}" if directory and "/" not in name else "",
                "url": str(item.get("url") or ""),
                "source": str(item.get("url") or "")})
    return {"models": list(models.values()), "nodes": list(nodes.values())}


# ---------------------------------------------------------------- 检测

def check(workflow: dict, declared: Optional[dict] = None,
          node_types: Optional[set[str]] = None,
          ui: Optional[dict] = None) -> dict:
    """产出可直接给前端渲染的依赖报告；node_types=None 表示执行端离线。"""
    deps = extract(workflow, declared, ui)
    roots = model_roots()
    index = scan_models()
    links = (read_ledger().get("links") or {})
    primary = roots[0] if roots else None
    models = [_judge_model(item, index, links, primary) for item in deps["models"]]
    nodes = [_judge_node(item, node_types) for item in deps["nodes"]]
    return {
        "models": models, "nodes": nodes,
        "roots": [str(item) for item in roots],
        "nodes_checked": node_types is not None,
        "summary": _summary(models, nodes, node_types is not None)}


def _judge_model(item: dict, index: dict, links: dict,
                 primary: Optional[Path]) -> dict:
    key = item["file"].lower()
    link = links.get(_link_key(item["file"], item["role"])) or {}
    if isinstance(link, dict) and link.get("path") and Path(link["path"]).is_file():
        return {**item, "status": "linked", "found": link["path"]}
    hits = index.get(key) or []
    if hits:
        # 只有主根的对应子目录算「就绪」；其它根/其它子目录命中算「别处已有」，
        # 给「关联」按钮记进账本。两种状态都不算缺失，都不会提示重复下载。
        same = next((hit for hit in hits if _is_target_dir(
            hit["path"], item["role"], primary)), None)
        chosen = same or hits[0]
        return {**item, "status": "ready" if same else "elsewhere",
                "found": chosen["path"], "size": item.get("size") or chosen["size"]}
    return {**item, "status": "missing", "found": ""}


def _is_target_dir(path: str, role: str, primary: Optional[Path]) -> bool:
    """主根下的标准子目录才算就绪；primary 为空时任何根的同名目录都算。"""
    dirs = {dirname.lower() for dirname in role_dirs(role)}
    if not dirs:
        return False
    parts = {part.lower() for part in Path(path).parts[:-1]}
    if not (parts & dirs):
        return False
    if primary is None:
        return True
    try:
        Path(path).resolve().relative_to(primary.resolve())
        return True
    except ValueError:
        return False


def _judge_node(item: dict, node_types: Optional[set[str]]) -> dict:
    if node_types is None:
        return {**item, "status": "unknown"}
    return {**item, "status": "ready" if item["class_type"] in node_types else "missing"}


def _summary(models: list[dict], nodes: list[dict], checked: bool) -> dict:
    def count(rows: list[dict], status: str) -> int:
        return sum(1 for row in rows if row.get("status") == status)

    return {
        "models": len(models), "models_ready": count(models, "ready"),
        "models_elsewhere": count(models, "elsewhere"),
        "models_linked": count(models, "linked"),
        "models_missing": count(models, "missing"),
        "nodes": len(nodes), "nodes_ready": count(nodes, "ready"),
        "nodes_missing": count(nodes, "missing") if checked else 0,
        "nodes_unknown": count(nodes, "unknown")}


def safe_check(workflow: Optional[dict], declared: Any = None,
               ui: Optional[dict] = None) -> dict:
    """带容错的 check：执行端离线也能出清单，检测异常绝不拦导入。

    供导入端点复用——依赖报告是附加信息，不该让「装一个应用」因为
    ComfyUI 没开或目录扫不动而失败。节点表拿不到就传 None（标 unknown）。
    """
    try:
        node_types: Optional[set[str]] = None
        try:
            from . import comfy
            info = comfy.object_info()
            node_types = set(info.keys()) if isinstance(info, dict) else set()
        except Exception:  # noqa: BLE001 - 离线不判节点缺失
            pass
        return check(workflow or {}, declared, node_types, ui)
    except Exception as exc:  # noqa: BLE001 - 附加信息，绝不拦导入
        return {"models": [], "nodes": [], "roots": [], "nodes_checked": False,
                "summary": {}, "error": str(exc)}


def manifest_text(report: dict) -> str:
    """给人看的清单：复制出来发给别人，按名字和路径找文件即可。"""
    lines = ["云海 · 依赖清单", ""]
    for row in report.get("models") or []:
        mark = {"missing": "缺", "elsewhere": "别处已有", "linked": "已关联",
                "ready": "已就绪"}.get(row.get("status"), "?")
        size = f" · {int(row['size']) // (1024 * 1024)} MB" if row.get("size") else ""
        lines.append(f"[{mark}] {row['file']}{size} → 放入 {row['dir']}")
        if row.get("source"):
            lines.append(f"        来源：{row['source']}")
        if row.get("status") == "elsewhere":
            lines.append(f"        本机已有：{row.get('found')}")
    for row in report.get("nodes") or []:
        mark = {"missing": "缺", "ready": "已安装", "unknown": "未检查"}.get(
            row.get("status"), "?")
        lines.append(f"[{mark}] 节点 {row['class_type']}")
        if row.get("source"):
            lines.append(f"        安装：{row['source']}")
    if not (report.get("models") or report.get("nodes")):
        lines.append("这个应用/工作流没有声明外部依赖。")
    return "\n".join(lines)
