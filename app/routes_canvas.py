# -*- coding: utf-8 -*-
"""画布路由：CRUD、回收站、命名版本、单画布导出导入、全量 zip、节点追加。

画布 JSON 是唯一真相（`data/canvases/<id>.json`），这里只做参数校验与编排，
读写语义全在 `canvas_store` / `transfer`。
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import uuid
from typing import Any

from fastapi import APIRouter, Body, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from . import canvas_store, canvas_ui, config, inline_compose, node_spec, resource_spec, transfer

router = APIRouter()


# ------------------------------- 列表与增删 -------------------------------

@router.get("/api/canvases")
@router.get("/api/canvases/")
async def list_canvases(kind: str = "", project: str = ""):
    return {"canvases": canvas_store.list_canvases(kind, project)}


@router.get("/api/canvases/trash")
async def trash(kind: str = ""):
    return {"canvases": canvas_store.list_deleted(kind), "retention_days": 30}


@router.post("/api/canvases")
async def create_canvas(payload: dict = Body(default={})):
    canvas = canvas_store.new_canvas(
        title=str(payload.get("title") or "画布"),
        icon=str(payload.get("icon") or "🎬"),
        kind=str(payload.get("kind") or "h3"),
        project=str(payload.get("project") or ""),
        board_x=payload.get("board_x"),
        board_y=payload.get("board_y"),
    )
    return {"canvas": canvas}


@router.post("/api/canvases/{canvas_id}/duplicate")
async def duplicate_canvas(canvas_id: str, title: str = ""):
    return {"canvas": canvas_store.duplicate_canvas(canvas_id, title)}


@router.get("/api/canvases/{canvas_id}/meta")
async def get_meta(canvas_id: str):
    canvas = canvas_store.load_canvas(canvas_id)
    return {
        "id": canvas.get("id"),
        "title": canvas.get("title"),
        "icon": canvas.get("icon"),
        "kind": canvas_store.normalize_kind(canvas.get("kind")),
        "updated_at": canvas.get("updated_at", 0),
    }


@router.post("/api/canvases/{canvas_id}/meta")
async def update_meta(canvas_id: str, payload: dict = Body(default={})):
    return {"canvas": canvas_store.update_meta(canvas_id, payload)}


@router.get("/api/canvases/{canvas_id}")
async def get_canvas(canvas_id: str):
    return {"canvas": canvas_store.load_canvas(canvas_id)}


@router.put("/api/canvases/{canvas_id}")
async def put_canvas(canvas_id: str, payload: dict = Body(default={})):
    """整体保存。带 base_updated_at 时，落后就 409（不许静默覆盖）。"""
    return {"canvas": canvas_store.save_nodes(canvas_id, payload)}


@router.post("/api/canvases/{canvas_id}/touch")
async def touch_canvas(canvas_id: str):
    canvas = canvas_store.load_canvas(canvas_id)
    canvas_store.save_canvas(canvas)
    return {"ok": True, "updated_at": canvas.get("updated_at", 0)}


@router.delete("/api/canvases/{canvas_id}")
async def delete_canvas(canvas_id: str):
    canvas_store.soft_delete(canvas_id)
    return {"ok": True}


@router.post("/api/canvases/{canvas_id}/restore")
async def restore_canvas(canvas_id: str):
    return {"canvas": canvas_store.restore(canvas_id)}


@router.delete("/api/canvases/{canvas_id}/purge")
async def purge_canvas(canvas_id: str):
    canvas_store.purge(canvas_id)
    return {"ok": True}


@router.get("/api/projects")
async def projects():
    return {"projects": canvas_store.list_projects()}


# ---------------------------- 画布命名版本 ----------------------------
# 「永久留档」用 _versions/，「撤销手滑」用 _backups/，两套不要混。

@router.get("/api/canvases/{canvas_id}/versions")
async def list_canvas_versions(canvas_id: str):
    return {"versions": canvas_store.list_versions(canvas_id)}


@router.post("/api/canvases/{canvas_id}/versions")
async def create_canvas_version(canvas_id: str, payload: dict = Body(default={})):
    return {"version": canvas_store.create_version(
        canvas_id,
        label=str(payload.get("label") or "")[:80],
        note=str(payload.get("note") or "")[:500],
        auto=bool(payload.get("auto")),
    )}


@router.get("/api/canvases/{canvas_id}/versions/diff")
async def diff_canvas_versions(canvas_id: str, left: str, right: str):
    return {"diff": canvas_store.diff_versions(canvas_id, left, right)}


@router.get("/api/canvases/{canvas_id}/versions/{version_id}")
async def get_canvas_version(canvas_id: str, version_id: str):
    return canvas_store.get_version(canvas_id, version_id)


@router.post("/api/canvases/{canvas_id}/versions/{version_id}/restore")
async def restore_canvas_version(canvas_id: str, version_id: str,
                                 payload: dict = Body(default={})):
    keep = payload.get("keep_current")
    canvas = canvas_store.restore_version(
        canvas_id, version_id, keep_current=True if keep is None else bool(keep))
    return {"canvas": canvas, "restored_version": version_id}


# ------------------------------- 导出 / 导入 -------------------------------

@router.get("/api/canvases/{canvas_id}/export")
async def export_canvas(canvas_id: str):
    payload = canvas_store.export_canvas(canvas_id)
    title = canvas_store.load_canvas(canvas_id).get("title") or "canvas"
    filename = f"{title}.storyboard.json"
    headers = {"Content-Disposition":
               f"attachment; filename*=UTF-8''{urllib.parse.quote(filename)}"}
    return Response(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
                    media_type="application/json", headers=headers)


@router.post("/api/canvases/import")
async def import_canvas(payload: Any = Body(default={})):
    """导入单个/多个画布 JSON；兼容裸画布、{canvas:...}、[...]、{canvases:[...]}。

    文档自带的 `nodeTypes` 段先登记（只在内存生效，不落盘不执行）；没有定义的
    节点类型不拦导入 —— 数据原样保留，前端按外部节点渲染，并在 `node_types.unknown`
    里报出来，方便用户判断「要不要装对应的节点包」。
    """
    items = payload
    if isinstance(payload, dict) and isinstance(payload.get("canvases"), list):
        items = payload["canvases"]
    elif isinstance(payload, dict):
        items = [payload]
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="没有可导入的画布")
    imported, failed = [], []
    health = {"accepted": [], "rejected": [], "unknown": []}
    for index, item in enumerate(items):
        try:
            if isinstance(item, dict):
                report = node_spec.register_document(item.get("nodeTypes"))
                health["accepted"].extend(report["accepted"])
                health["rejected"].extend(report["rejected"])
            canvas = canvas_store.import_canvas(item)
            health["unknown"].extend(
                node_spec.note_unknown(node_spec.used_ids(canvas.get("nodes"))))
            imported.append(canvas)
        except HTTPException as exc:
            failed.append({"index": index, "detail": exc.detail})
    if not imported:
        raise HTTPException(status_code=400, detail={"message": "全部导入失败", "failed": failed})
    health["unknown"] = sorted(set(health["unknown"]))
    return {"canvas": imported[0], "canvases": imported, "failed": failed,
            "node_types": health}


# ------------------------------- 节点类型标准 -------------------------------
# 节点标准的唯一真相源（workflows/_spec/node_types.json + 扩展目录 + 插件声明）。
# 前端渲染、插件作者自查、CLI 都读这一份，别各留一份常量。

@router.get("/api/canvas/node-types")
def list_node_types(ids: str = ""):
    """类型目录；`ids` 逗号分隔时只回这些，并在 missing 里报出没有定义的。"""
    wanted = [item.strip() for item in str(ids or "").split(",") if item.strip()][:200]
    return node_spec.describe(wanted or None)


@router.get("/api/canvas/node-types/{type_id}")
def get_node_type(type_id: str):
    """单个类型描述。不认识的 type 不报 404，回 external 兜底 —— 前端不用特判。"""
    item = node_spec.get(type_id)
    return {"type": item, "builtin": item["id"] in node_spec.builtin_ids(),
            "defined": not item.get("external"),
            "disabled": bool(item.get("disabled"))}


@router.post("/api/canvas/node-types/validate")
def validate_node_type(payload: dict = Body(default={})):
    """第三方写类型描述时先自查：通过就返回归一化后的结果，不通过给 400 + 中文原因。"""
    body = dict(payload or {})
    namespace = str(body.pop("namespace", "") or "")
    try:
        return {"ok": True, "type": node_spec.validate(body, namespace=namespace)}
    except node_spec.NodeSpecError as exc:
        raise HTTPException(status_code=400, detail=exc.detail()) from exc


# ------------------------------- 资源模型 -------------------------------
# 每个节点是一个资源：类定义「有哪些槽位」，子类映射到字段，模式由输入事实现算。
# 三个只读接口：类目录、单个类、整张画布试算（前端角标与生成前体检共用）。

@router.get("/api/canvas/resources/ui")
def canvas_ui_spec():
    """画布面板的形态数据：画幅、清晰度档、尺寸档、分类、布局、默认工具、槽位上限。

    前端启动时拉一次。以前这些东西各是一份写死在 h3-canvas.js 里的常量，
    加一个档位/分类要改前端（而且会和基线仓库冲突）。
    """
    return {"ok": True, **canvas_ui.spec()}


@router.get("/api/canvas/resources")
def list_resources():
    """资源类目录（继承已展开）：第三方继承哪一支、槽位从哪读，看这一份就够。"""
    return resource_spec.catalog()


@router.get("/api/canvas/resources/{class_id}")
def get_resource(class_id: str):
    """单个资源类。不认识的类给 404 + 可用类列表，不做兜底猜测。"""
    try:
        spec = resource_spec.flatten(class_id)
    except resource_spec.ResourceSpecError as exc:
        if exc.code == "bad_class":
            raise HTTPException(status_code=404, detail={
                "code": exc.code, "message": exc.message,
                "available": sorted(resource_spec.classes())}) from exc
        raise HTTPException(status_code=400, detail=exc.detail()) from exc
    return {"ok": True, "class": spec}


@router.post("/api/canvas/resources/resolve")
def resolve_resources(payload: dict = Body(default={})):
    """算一张画布上每个资源的模式与冲突。

    传 canvas_id 由后端读盘（省一次前端序列化）；也可直接传 nodes / connections
    （前端有未保存改动时用这条）。纯函数，不改任何数据。
    """
    body = dict(payload or {})
    canvas_id = str(body.get("canvas_id") or "").strip()
    nodes, connections = body.get("nodes"), body.get("connections")
    if canvas_id:
        canvas = canvas_store.load_canvas(canvas_id)
        nodes, connections = canvas.get("nodes"), canvas.get("connections")
    if not isinstance(nodes, list):
        raise HTTPException(status_code=400, detail="需要 canvas_id 或 nodes 数组")
    return resource_spec.resolve_canvas(nodes, connections or [])


@router.post("/api/canvas/resources/validate")
def validate_resource_contract(payload: dict = Body(default={})):
    """自定义节点自查：ui（界面）与 runtime（怎么调）分开验，错在哪一条直接说。"""
    body = dict(payload or {})
    try:
        return {"ok": True, "ui": resource_spec.validate_ui(body.get("ui")),
                "runtime": resource_spec.validate_runtime(body.get("runtime"))}
    except resource_spec.ResourceSpecError as exc:
        raise HTTPException(status_code=400, detail=exc.detail()) from exc


def _mode_of(node: dict, spec: dict, connections, by_id: dict, mode_id: str = "") -> dict:
    """当前模式：显式指定优先，否则按输入事实现算 —— 与画布角标用同一套规则。"""
    modes = [item for item in (spec.get("modes") or []) if item.get("id")]
    if mode_id:
        for mode in modes:
            if mode.get("id") == mode_id:
                return mode
        raise HTTPException(status_code=400, detail={
            "code": "bad_mode", "message": f"{spec.get('id')} 没有模式 {mode_id}",
            "available": [item["id"] for item in modes]})
    if not node:
        return {}
    try:
        decl = node_spec.types().get(str(node.get("type") or ""))
        res = resource_spec.resolve(node, connections, by_id, None, decl)
    except resource_spec.ResourceSpecError:
        return {}
    for mode in modes:
        if mode.get("id") == res.get("mode"):
            return mode
    return {"id": res.get("mode"), "label": res.get("label")}


@router.post("/api/canvas/resources/tools")
def list_resource_tools(payload: dict = Body(default={})):
    """这个节点能挂哪些工具：按当前模式排序，不兼容的也列出来并说明原因。

    传 node_id + (canvas_id 或 nodes/connections) 查某个节点；只传 class + mode
    则按类型查（做工具选择器、给第三方看契约都够用）。
    """
    body = dict(payload or {})
    nodes, connections = body.get("nodes"), body.get("connections") or []
    if not isinstance(nodes, list):
        canvas_id = str(body.get("canvas_id") or "").strip()
        if canvas_id:
            canvas = canvas_store.load_canvas(canvas_id)
            nodes, connections = canvas.get("nodes") or [], canvas.get("connections") or []
        elif body.get("class"):
            nodes = []          # 只按类型查候选：做选择器 / 看契约时不需要具体节点
        else:
            raise HTTPException(status_code=400, detail="需要 canvas_id、nodes 数组或 class")
    rows = [item for item in nodes if isinstance(item, dict)]
    by_id = {str(item.get("id") or ""): item for item in rows}
    node = by_id.get(str(body.get("node_id") or "")) or {}
    class_id = str(body.get("class") or "") or resource_spec.class_of(node.get("type"))
    try:
        spec = resource_spec.flatten(class_id)
    except resource_spec.ResourceSpecError as exc:
        raise HTTPException(status_code=404, detail={
            "code": exc.code, "message": exc.message,
            "available": sorted(resource_spec.classes())}) from exc
    mode = _mode_of(node, spec, connections, by_id, str(body.get("mode") or ""))
    return {"ok": True, **resource_spec.tools_for(class_id, mode, node)}


@router.post("/api/canvas/resources/compose")
def compose_resource_request(payload: dict = Body(default={})):
    """按工具声明把用户填的值组装成执行请求体。

    画布点生成时走这里拿 body，再 POST /api/canvas-comfy-tasks：前端不需要知道
    工作流里第几号节点叫什么，换工具只是换 tool 一个字段。落点写错、工具没声明
    request、缺必填值，都在这里如实报出来，不会到执行器才 400。
    """
    body = dict(payload or {})
    node = body.get("node") if isinstance(body.get("node"), dict) else {}
    node_id = str(body.get("node_id") or "")
    if node_id and not node:
        canvas_id = str(body.get("canvas_id") or "").strip()
        if canvas_id:
            canvas = canvas_store.load_canvas(canvas_id) or {}
            node = next((item for item in canvas.get("nodes") or []
                         if str(item.get("id") or "") == node_id), {})
    class_id = str(body.get("class") or "") or resource_spec.class_of(node.get("type"))
    tool = str(body.get("tool") or "") or resource_spec.model_id_of(node)
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    # 画布上的「H3 转换」开关：只有前端明确传 False 才不转（老前端不带这个字段 → 照旧转）
    ref_convert = body.get("ref_convert") is not False    # 自定义节点：调用目标不是目录里的模型，而是类型声明里的 runtime
    node_type = str(node.get("type") or body.get("type_id") or "").strip()
    if class_id == "custom" or node_type and resource_spec.class_of(node_type) == "custom":
        decl = node_spec.get(node_type)
        if not decl.get("runtime"):
            raise HTTPException(status_code=400, detail={
                "code": "no_runtime",
                "message": f"{node_type or '该节点'} 没有 runtime 声明，画布不知道该调什么",
                "hint": "在类型声明里写 runtime.driver（comfyui / http / plugin）"})
        refs = body.get("refs") if isinstance(body.get("refs"), dict) else {}
        try:
            out = resource_spec.build_runtime_request(decl, node, refs, ref_convert=ref_convert)
        except resource_spec.ResourceSpecError as exc:
            raise HTTPException(status_code=400, detail={
                "code": exc.code, "message": exc.message, **exc.extra}) from exc
        return {"ok": True, "class": "custom", "tool": {"id": out["type_id"]},
                **out}
    refs = body.get("refs") if isinstance(body.get("refs"), dict) else {}
    try:
        out = resource_spec.build_request(class_id, tool, values, node, refs, ref_convert=ref_convert)
    except resource_spec.ResourceSpecError as exc:
        # 目录里没有这份模板、节点却把整份工作流带在身上：按图自己的连线组装入参。
        # 导入的「复刻画布」就是这种节点 —— 图跟着画布走，workflows/canvas/ 里没有
        # 那份文件，目录自然没有契约；没有这一步，工作流（图）和入参（落点）就被
        # 绑死：素材带得过来、落点带不过来，点生成只剩一句「目录里没有 xxx.json」。
        graph = _inline_graph(node, node_id, body)
        if exc.code != "tool_unknown" or not graph:
            raise HTTPException(status_code=400, detail={
                "code": exc.code, "message": exc.message, **exc.extra}) from exc
        return {"ok": True, **inline_compose.build(graph, values, node, refs,
                                                   ref_convert=ref_convert, type_id=tool)}
    return {"ok": True, **out}


def _inline_graph(node: dict, node_id: str, body: dict) -> dict:
    """节点自带的内嵌工作流（前端没带 node 时按 canvas_id + node_id 回查一次）。"""
    graph = node.get("workflowInline") if isinstance(node, dict) else None
    if isinstance(graph, dict) and graph:
        return graph
    canvas_id = str(body.get("canvas_id") or "").strip()
    if not node_id or not canvas_id:
        return {}
    canvas = canvas_store.load_canvas(canvas_id) or {}
    row = next((item for item in canvas.get("nodes") or []
                if isinstance(item, dict) and str(item.get("id") or "") == node_id), {})
    found = row.get("workflowInline")
    return found if isinstance(found, dict) else {}


@router.get("/api/export/all")
async def export_all(kind: str = "h3", project: str = "", canvas_ids: str = ""):
    """导出画布 + 引用到的素材。

    project 非空 → 该项目全部画布；canvas_ids 非空（逗号分隔）→ 指定画布的
    完整 JSON + 它引用的全部素材（不打包历史版本/快照/备份/任务记录）；
    两者都空 → 全量导出。单画布包优先，避免旧前端漏传 project 时误导出全量。
    """
    ids = [item.strip() for item in str(canvas_ids or "").split(",") if item.strip()][:50]
    path, stats = transfer.build_export_zip(kind, project=project or None,
                                            canvas_ids=ids or None)
    stamp = time.strftime("%Y%m%d-%H%M")
    safe_kind = re.sub(r"[^a-z0-9]+", "", (kind or "all").lower()) or "all"
    if stats.get("scope") == "canvas":
        safe_title = re.sub(r'[\\/:*?"<>|\r\n\t]+', "-",
                            str(stats.get("canvas_title") or "canvas").strip()).strip(" .")[:40]
        filename = f"yunhai-canvas-{safe_title or 'canvas'}-{stamp}.zip"
    elif str(project or "").strip():
        safe_project = re.sub(r'[\\/:*?"<>|\r\n\t]+', "-", project.strip()).strip(" .")[:40]
        filename = f"yunhai-canvas-project-{safe_project or 'project'}-{stamp}.zip"
    else:
        filename = f"yunhai-canvas-{safe_kind}-{stamp}.zip"
    # 响应头只能放 latin-1：项目名可能是中文，这里必须转义成纯 ASCII 的 \uXXXX
    headers = {"X-Export-Stats": json.dumps(stats, ensure_ascii=True)}
    return FileResponse(
        path,
        media_type="application/zip",
        filename=filename,
        headers=headers,
        background=BackgroundTask(lambda: path.unlink(missing_ok=True)),
    )


@router.post("/api/import/package")
async def import_package(file: UploadFile = File(...), overwrite: bool = False,
                         project: str = Form(""), project_mode: str = Form("keep")):
    """全量导入（同步）：上传 zip 包，素材逐项落盘；可指定导入后的项目归属。"""
    if not str(file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="请上传 .zip 包")
    mode, target_project = transfer.parse_import_scope(project, project_mode)
    config.IMPORT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    target = config.IMPORT_UPLOAD_DIR / f"{uuid.uuid4().hex[:16]}.zip"
    try:
        with open(target, "wb") as handle:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
        return transfer.import_package(target, overwrite=overwrite,
                                       project_mode=mode, project=target_project)
    finally:
        target.unlink(missing_ok=True)


# ------------------------------- 节点追加 -------------------------------
# 给脚本 / 助手用：不经过前端也能往画布里插节点、补连线。

@router.post("/api/canvases/{canvas_id}/nodes")
async def append_node(canvas_id: str, payload: dict = Body(default={})):
    node = payload.get("node") if isinstance(payload.get("node"), dict) else payload
    node.setdefault("id", f"node_{uuid.uuid4().hex[:10]}")
    return {"canvas": canvas_store.append_node(canvas_id, node), "node": node}


@router.post("/api/canvases/{canvas_id}/connections")
async def append_connection(canvas_id: str, payload: dict = Body(default={})):
    conn = payload.get("connection") if isinstance(payload.get("connection"), dict) else payload
    return {"canvas": canvas_store.append_connection(canvas_id, conn)}
