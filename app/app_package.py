# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 包格式与字段白名单本身就是数据，审计跳过
"""AI 应用包（`.libapp`）：把「一个配好的应用」打成一个文件带走。

一个应用在库里其实是四样东西拼起来的：

  1. 目录条目 `data/gen_catalog.json` —— 门面、参数声明、素材槽、请求映射
  2. 工作流 `<WORKFLOW_DIR>/<...>.json`
  3. 契约 `<工作流同名>.config.json` —— 参数落在哪个节点、怎么换算
  4. 封面图（效果示例）

少一样就「看得见跑不起来」或「跑得起来但参数得重配」。所以导出把它们打成一个
压缩包一起带走，导入一次落齐：用户不必再「先导应用、再单独导工作流」。

两条硬原则：

  * **原样还原**：参数是用户在应用页一项项调好的，导入时重新反推只会得到
    「差不多但不一样」的一套控件 —— 那等于白配。这里只搬运，不重新推断。
  * **只按固定名字读成员**，绝不把 zip 解压到磁盘任意路径 —— 天然避开 zip 路径穿越。
"""
from __future__ import annotations

import io
import json
import os
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional

from . import config, dependency_check, gen_catalog, media, workflow_import, workflow_registry

SCHEMA = "libtvs-app/1"
SUFFIX = ".libapp"
MAX_BYTES = 32 * 1024 * 1024

# 随包走的字段：目录条目里除了「本机路径 / 本机状态」之外的东西都在这里。
# 刻意不带的：workflow / contract / cover（另有文件）、pinned（打包时间戳会被误读成
# 上游版本）、enabled / owner_appid / needs_config（本机状态，不该跟着包传播）。
APP_FIELDS = (
    "label", "name", "kind", "mode", "modes", "output_kind", "category", "capability",
    "description", "note", "tags", "params", "inputs", "capabilities", "request",
    "billing", "credit_hint", "vendor", "vendor_label", "aliases", "purpose",
    "requirements",
)
COVER_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


class PackageError(ValueError):
    """包不符合约定 / 目标已存在 / 文件读不到。路由层按 status 转 HTTP。"""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ---------------------------------------------------------------- 导出

def export_bytes(model_id: str) -> tuple[bytes, str, dict]:
    """一个应用 → (zip 字节, 下载文件名, 统计)。读不到就抛 PackageError。"""
    model = gen_catalog.model(model_id)
    if not model:
        raise PackageError("not_found", f"应用库里没有 {model_id}", 404)
    if str(model.get("source_kind") or "") == "external" or not str(model.get("workflow") or ""):
        raise PackageError("no_workflow", "这个应用是外部 API 登记的，没有本地工作流，打包带不走", 400)
    if str(model.get("owner_appid") or ""):
        raise PackageError("plugin_app", "插件提供的应用归插件管理，请导出插件而不是单个应用", 400)

    rel = str(model.get("workflow") or "")
    wf_path = (config.WORKFLOW_DIR / rel).resolve()
    if not _under(config.WORKFLOW_DIR, wf_path) or not wf_path.is_file():
        raise PackageError("no_workflow", f"工作流文件不在库里：{rel}", 404)
    workflow = _read_json_file(wf_path, "工作流")
    if not isinstance(workflow, dict) or not workflow:
        raise PackageError("bad_workflow", f"工作流 {rel} 是空的或不是对象", 400)

    contract: Optional[dict] = None
    cfg_rel = str(model.get("contract") or "")
    if cfg_rel:
        cfg_path = (config.WORKFLOW_DIR / cfg_rel).resolve()
        if _under(config.WORKFLOW_DIR, cfg_path) and cfg_path.is_file():
            try:
                contract = _read_json_file(cfg_path, "契约")
            except PackageError:
                contract = None        # 契约坏了不至于让整个应用导不出去

    cover_name, cover_bytes = "", b""
    cover_ref = str(model.get("cover") or "")
    if cover_ref:
        path = media.resolve_asset_url(cover_ref)
        if path and path.is_file() and path.suffix.lower() in COVER_EXTS:
            try:
                cover_bytes = path.read_bytes()
                cover_name = "cover" + path.suffix.lower()
            except OSError:
                cover_bytes = b""

    slug = _slug_of(model.get("id") or "", model.get("label") or "")
    portable = _portable(model)
    if not isinstance(portable.get("requirements"), dict) or not portable["requirements"]:
        # 把这份应用要的权重/节点一起写进包：别人导入时不用猜，清单直接出来。
        # 只有 API 工作流时抽不到下载地址，但名称、类型、放入目录是全的。
        try:
            portable["requirements"] = dependency_check.extract(workflow)
        except Exception:  # noqa: BLE001 - 声明是附加信息，算不出就不写
            pass
    manifest: dict[str, Any] = {
        "schema": SCHEMA,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "generator": {"app": "云海", "note": "应用包：门面 + 参数 + 工作流 + 契约 + 封面 + 依赖声明"},
        "app": portable,
        "workflow": "workflow.json",
        "contract": "contract.json" if contract else "",
        "cover": cover_name,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("app.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("workflow.json", json.dumps(workflow, ensure_ascii=False, indent=1))
        if contract:
            zf.writestr("contract.json", json.dumps(contract, ensure_ascii=False, indent=2))
        if cover_bytes:
            zf.writestr(cover_name, cover_bytes)
        zf.writestr("README.txt", _readme(model, manifest))
    stats = {"model": str(model.get("id") or ""), "workflow": rel,
             "params": len((model.get("params") or {})),
             "contract": bool(contract), "cover": bool(cover_bytes),
             "bytes": buf.tell()}
    return buf.getvalue(), slug + SUFFIX, stats


def _readme(model: dict, manifest: dict) -> str:
    label = str(model.get("label") or model.get("id") or "")
    return (
        f"{label} —— 云海应用包\n"
        "\n"
        "这个文件里装的是一个配好的 AI 应用：界面说明、可调参数、素材槽、\n"
        "它用的 ComfyUI 工作流、参数落在哪个节点（契约），以及一张效果示例图。\n"
        "\n"
        "怎么用：打开云海 →「AI 应用」→「导入应用」，选这个文件即可。\n"
        "导入后参数与你打包时看到的一致，不需要再导入工作流、也不需要重新配。\n"
        "\n"
        f"格式：{manifest.get('schema')}\n"
        f"导出时间：{manifest.get('exported_at')}\n"
    )


def _portable(model: dict) -> dict:
    out: dict[str, Any] = {}
    for key in APP_FIELDS:
        if key in model and model[key] not in (None, "", [], {}):
            out[key] = model[key]
    out["id"] = str(model.get("id") or "")
    out["provider"] = str(model.get("provider") or "comfy-local")
    return out


# ---------------------------------------------------------------- 导入

def _dependencies(workflow: Optional[dict], declared: Any,
                  ui: Optional[dict] = None) -> dict:
    """导入后说清缺什么；检测失败不影响导入本身（离线也能装包）。"""
    return dependency_check.safe_check(workflow, declared, ui)


def import_bytes(blob: bytes, overwrite: bool = False) -> dict:
    """一个包 → 落盘 + 登记。中途任何校验失败都在动盘之前抛出。"""
    if not blob:
        raise PackageError("empty", "上传的是一个空文件")
    if len(blob) > MAX_BYTES:
        raise PackageError("too_big", f"包超过 {MAX_BYTES // (1024 * 1024)} MB，先精简封面再试")
    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile as exc:
        raise PackageError("bad_package", f"这不是一个应用包（.libapp 应为 zip）：{exc}") from exc

    with zf:
        names = [name for name in zf.namelist() if not name.endswith("/")]
        manifest_name = _find_member(names, "app.json")
        if not manifest_name:
            raise PackageError("bad_package", "包里没有 app.json —— 可能选错了文件，或选了工作流 json")
        manifest = _load_member(zf, names, "app.json")
        if not isinstance(manifest, dict):
            raise PackageError("bad_package", "app.json 不是对象")
        schema = str(manifest.get("schema") or "")
        if not schema.startswith("libtvs-app/"):
            raise PackageError("bad_schema", f"包的格式是 {schema or '未知'}，这个版本只认 libtvs-app/1")
        app = manifest.get("app")
        if not isinstance(app, dict) or not app:
            raise PackageError("bad_package", "app.json 里没有应用信息（app 字段）")

        workflow = _optional_member(zf, names, manifest.get("workflow"), "workflow.json")
        if workflow is not None and (not isinstance(workflow, dict) or not workflow):
            raise PackageError("bad_workflow", "包里的工作流是空的或不是对象")
        contract = _optional_member(zf, names, manifest.get("contract"), "contract.json")
        if contract is not None and not isinstance(contract, dict):
            contract = None
        # 可选：UI 格式工作流。只有它带 properties.models 的下载地址，老包没有
        # 这一项也不影响导入，依赖清单退化成只有文件名。
        workflow_ui = _optional_member(zf, names, manifest.get("workflow_ui"),
                                       "workflow_ui.json")
        if workflow_ui is not None and not isinstance(workflow_ui, dict):
            workflow_ui = None
        cover_name = str(manifest.get("cover") or "")
        cover_bytes = b""
        cover_ext = ""
        if cover_name:
            hit = _find_member(names, _basename(cover_name))
            if hit:
                suffix = Path(hit).suffix.lower()
                if suffix in COVER_EXTS:
                    cover_bytes = zf.read(hit)
                    cover_ext = suffix

    notes: list[str] = []
    label = str(app.get("label") or app.get("name") or app.get("id") or "导入的应用")
    slug = workflow_import.ascii_slug(_strip_prefix(app.get("id") or "") or label)
    rows = _catalog_rows()
    taken = {str(row.get("id") or "") for row in rows}
    new_id = workflow_import.MODEL_PREFIX + slug
    replaced = new_id in taken
    if replaced and not overwrite:
        old = next((row for row in rows if row.get("id") == new_id), {})
        raise PackageError("conflict",
                           f"应用库里已经有同名应用「{old.get('label') or new_id}」。"
                           "确认要用包里的版本覆盖它吗？", 409)
    if not replaced and not overwrite:
        slug = _free_slug(slug, taken)
        new_id = workflow_import.MODEL_PREFIX + slug

    # 没有请求映射就跑不起来：有工作流 + 契约就按同一套规则补算，别再让用户去手填
    if not app.get("request") and workflow and contract:
        try:
            app = {**app, "request": workflow_import.request_of(contract, workflow)}
            notes.append("包里没带请求映射，已按契约补算（与导入工作流同一套规则）")
        except Exception as exc:  # noqa: BLE001 - 补算失败不该让落盘白做
            notes.append(f"请求映射没能自动补算：{exc}")

    entry = _portable(app)
    entry["id"] = new_id
    entry["label"] = label
    entry["note"] = f"应用包导入（{time.strftime('%Y-%m-%d')}），参数按打包时的配置还原"
    workflow_rel = f"imported/{slug}.json"
    entry["workflow"] = workflow_rel
    if contract:
        entry["contract"] = f"imported/{slug}.config.json"
    else:
        entry.pop("contract", None)
        notes.append("包里没带契约，参数面板只能按目录条目里的声明渲染")

    provider = str(entry.get("provider") or "comfy-local")
    if not gen_catalog.provider_of(provider):
        entry["provider"] = "comfy-local"
        notes.append(f"执行端 {provider} 在本机没登记，已接到本地 ComfyUI（参数不变）")

    wf_path = workflow_import.IMPORT_DIR / f"{slug}.json"
    cfg_path = workflow_import.IMPORT_DIR / f"{slug}.config.json"
    if workflow:
        _atomic_write(wf_path, json.dumps(workflow, ensure_ascii=False, indent=1))
    elif wf_path.is_file():
        # 允许「只有参数、复用本机既有工作流」的瘦包：文件已存在就继续用它
        notes.append(f"包里没有工作流，沿用本机已有的 {workflow_rel}")
    else:
        raise PackageError("bad_workflow", "包里有应用信息，但没有工作流，本机也没有同名模板可用")
    if contract:
        _atomic_write(cfg_path, json.dumps(contract, ensure_ascii=False, indent=2))

    if cover_bytes:
        target = config.OUTPUT_DIR / f"appcover_{slug}{cover_ext}"
        try:
            config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            target.write_bytes(cover_bytes)
            entry["cover"] = f"/assets/output/{target.name}"
        except OSError as exc:
            notes.append(f"封面没写进库：{exc}")
    else:
        entry.pop("cover", None)

    entry["pinned"] = {"rev": time.strftime("%Y-%m-%d"), "source": "package"}
    rows = [row for row in rows if str(row.get("id") or "") != new_id] + [entry]
    _write_catalog(rows)
    # 同 id 的应用之前可能被「已移除」过：装回来就要能看见，不然导入成功却找不到
    workflow_registry.ensure_visible(new_id)
    if replaced:
        notes.append(f"已覆盖同名应用 {new_id}（旧的工作流与契约文件被这一版替换）")
    params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
    notes.append(f"参数 {len(params)} 项按打包时的配置还原，未重新推断")
    dependencies = _dependencies(workflow, app.get("requirements"), workflow_ui)
    return {
        "ok": True,
        "dependencies": dependencies,
        "id": new_id,
        "slug": slug,
        "label": label,
        "model": entry,
        "workflow": workflow_rel,
        "contract": entry.get("contract") or "",
        "cover": entry.get("cover") or "",
        "replaced": replaced,
        "notes": notes,
    }


def _optional_member(zf: zipfile.ZipFile, names: list[str],
                     declared: Any, fallback: str) -> Optional[dict]:
    """包里声明了就读声明的名字；没声明但恰好有同名文件也读（宽容老包）。"""
    wanted = _basename(str(declared or "")) or fallback
    if not _find_member(names, wanted):
        return None
    return _load_member(zf, names, wanted, required=False)


def _find_member(names: list[str], wanted: str) -> str:
    """按文件名找成员，允许包外层套一层文件夹（用户常整目录压缩）。

    只按 basename 匹配、只接受唯一命中，绝不拿成员名去拼磁盘路径。
    """
    if not wanted:
        return ""
    hits = [name for name in names if _basename(name) == wanted]
    if not hits:
        return ""
    hits.sort(key=lambda name: (name.count("/"), len(name)))
    return hits[0]


def _load_member(zf: zipfile.ZipFile, names: list[str], wanted: str,
                 required: bool = True) -> Any:
    hit = _find_member(names, _basename(wanted))
    if not hit:
        if required:
            raise PackageError("bad_package", f"包里找不到 {wanted}")
        return None
    try:
        return json.loads(zf.read(hit).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageError("bad_json", f"{wanted} 不是合法的 JSON：{exc}") from exc


def _basename(name: str) -> str:
    return str(name or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _strip_prefix(value: Any) -> str:
    """去掉来源命名空间再当 slug：`builtin/h3-lossless` → `h3-lossless`。

    名字空间是「这条记录从哪来」，换台机器装成 custom/ 之后那段前缀就没意义了；
    留着会让 id 变成 `custom/builtin-h3-lossless` 这种读起来像拼错的东西。
    """
    text = str(value or "").strip()
    for prefix in (workflow_import.MODEL_PREFIX, "builtin/", "local/", "cloud/", "imported/"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    return text


def _slug_of(model_id: Any, label: Any) -> str:
    slug = workflow_import.ascii_slug(_strip_prefix(model_id) or str(label or ""))
    return slug


def _free_slug(slug: str, taken: set[str]) -> str:
    """不撞 id 也不撞文件：两者任一被占用就换下一个后缀。

    先试原 slug（多数情况就到这里返回），再试 `-2/-3…`：同一套模板装第二次
    应该出现两个应用，而不是「第二次导入静默覆盖第一次」。
    """
    def free(name: str) -> bool:
        return ((workflow_import.MODEL_PREFIX + name) not in taken
                and not (workflow_import.IMPORT_DIR / f"{name}.json").is_file())

    if free(slug):
        return slug
    base = slug
    for index in range(2, 100):
        candidate = f"{base}-{index}"[:workflow_import.MAX_SLUG]
        if free(candidate):
            return candidate
    return f"{base}-{uuid.uuid4().hex[:6]}"


def _catalog_rows() -> list[dict]:
    path = config.GEN_CATALOG_FILE
    if not path.is_file():
        return []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise PackageError("catalog_broken", f"模型目录文件读不了：{exc}", 500) from exc
    rows = data.get("models") if isinstance(data, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _write_catalog(rows: list[dict]) -> None:
    path = config.GEN_CATALOG_FILE
    data: dict = {}
    if path.is_file():
        try:
            with open(path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            data = loaded if isinstance(loaded, dict) else {}
        except (OSError, json.JSONDecodeError):
            data = {}
    data["models"] = rows
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
        # Windows 上 os.replace 会撞上「别人正打开着目标文件」的瞬时拒绝（WinError 5）：
        # Defender 扫描 / 索引器读一下就够了。重试几次，别把一次扫描变成安装失败。
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.3)
    except OSError as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise PackageError("write_failed", f"写文件失败：{exc}", 500) from exc


def _read_json_file(path: Path, label: str) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise PackageError("bad_json", f"{label} {path.name} 读不出来：{exc}", 500) from exc


def _under(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False
