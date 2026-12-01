# -*- coding: utf-8 -*-
"""云海 冒烟测试（标准库 unittest，不依赖 pytest）。

覆盖：页面 / 画布 CRUD 与 409 冲突 / 命名版本 / 单画布导出导入 /
全量 zip 导出与导入任务 / 上传与媒体访问 / 剪贴板 / 版本模式 /
资产库（手动入库、去重、编辑筛选、回收站、引用保护）/
生成通道（模型目录、H3 窄接口、任务状态机、快照、取消）。

运行：
  python tests/test_core.py
或：
  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import zipfile
from pathlib import Path
from unittest import mock  # noqa: F401 - 多个用例共用 patch/mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 必须在 import app 之前把数据目录指到临时目录，避免污染本地画布/素材
TEMP_ROOT = Path(tempfile.mkdtemp(prefix="storyboard_test_"))
os.environ["SIMPLE_HOME"] = ""
os.environ["SIMPLE_DATA_DIR"] = str(TEMP_ROOT / "data")
os.environ["SIMPLE_CANVAS_DIR"] = str(TEMP_ROOT / "data" / "canvases")
os.environ["SIMPLE_ASSET_DIR"] = str(TEMP_ROOT / "assets")
os.environ["SIMPLE_LOG_DIR"] = str(TEMP_ROOT / "logs")
os.environ["SIMPLE_PREVIEW_DIR"] = str(TEMP_ROOT / "data" / "previews")
os.environ["SIMPLE_LEGACY_ASSET_ROOTS"] = ""
os.environ["SIMPLE_OPEN_BROWSER"] = "0"

# 假 ComfyUI 必须在 import app 之前起好：config.COMFY_URL 是导入期读的
sys.path.insert(0, str(ROOT / "tests"))
import fake_comfy  # noqa: E402

FAKE_COMFY = fake_comfy.start()
os.environ["SIMPLE_COMFY_URL"] = FAKE_COMFY.url
os.environ["SIMPLE_COMFY_HISTORY_TIMEOUT"] = "15"
# 提交前的「文件名 ComfyUI 认不认」校验：假服务只广告 fake.safetensors 一个名字，
# 而这里故意把占位符映到 fake_h3 之类的假名，开着必然误判。校验逻辑本身由
# ModelMapGuardTests 直接测（替换 file_options，不依赖任何服务）。
os.environ["SIMPLE_MODEL_GUARD"] = "0"
# 同理，假服务也不广告真实节点表；提交前节点核对本身由 ModelMapGuardTests 直接测。
os.environ["SIMPLE_NODE_GUARD"] = "0"
# H3 模板里的模型占位符：测试里映射到不存在的文件名，ComfyUI 是假的不会真加载
os.environ["SIMPLE_MODEL_H3_UNET"] = "fake_h3.safetensors"
os.environ["SIMPLE_MODEL_H3_UNET_SINGLE"] = "fake_h3_single.safetensors"
os.environ["SIMPLE_MODEL_H3_TEXT_ENCODER"] = "fake_text_encoder.safetensors"

# 批量占位符也必须离线可测：扫描仓库模板，全部映射到假文件名，不吃开发者本机 .env。
_MODEL_RX = __import__("re").compile(
    r"model-[A-Za-z0-9-]+\.(?:safetensors|ckpt|pt|pth|bin|gguf|onnx)")

_FAKE_MODEL_MAP = {}
for _path in (ROOT / "workflows" / "canvas").glob("*.json"):
    _text = _path.read_text(encoding="utf-8")
    for _match in _MODEL_RX.finditer(_text):
        _FAKE_MODEL_MAP[_match.group(0)] = "fake_" + _match.group(0)
os.environ["SIMPLE_MODEL_MAP"] = json.dumps(
    _FAKE_MODEL_MAP, ensure_ascii=False, separators=(",", ":"))

from fastapi.testclient import TestClient  # noqa: E402

from app import (canvas_store, config, gen_catalog, node_spec, plugin_spec,  # noqa: E402
                 resource_spec, transfer)
from app.main import app  # noqa: E402

import atexit  # noqa: E402

atexit.register(FAKE_COMFY.stop)

# base_url 必须是回环地址：服务端的 Host 闸只认 127.0.0.1/localhost，
# TestClient 默认的 `testserver` 会被 421 拦掉（不是代码 bug，是测试客户端的 Host）。
client = TestClient(app, base_url="http://127.0.0.1")


# ---------------------------------------------------------------------------
# 目录夹具：见 tests/fixtures_catalog.py（test_core / test_e2e 共用）。
# ---------------------------------------------------------------------------
from tests import fixtures_catalog as _fxcat  # noqa: E402

FIXTURE_MODELS = _fxcat.bootstrap()
FX_IMAGE = _fxcat.FX_IMAGE
FX_IMAGE2 = _fxcat.FX_IMAGE2
FX_EDIT = _fxcat.FX_EDIT
FX_VIDEO = _fxcat.FX_VIDEO
FX_AUDIO = _fxcat.FX_AUDIO
_bootstrap_fixture_catalog = _fxcat.bootstrap


def png_bytes(width: int = 8, height: int = 6, color: tuple = (30, 120, 200)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _wipe_fixture_dir(folder: Path) -> None:
    """清空一个测试夹具目录，但只允许动临时目录里的东西。

    config 的路径是**导入期**算死的：本模块先 import 了 app.config，若同一进程里
    更早还有别的测试模块把 config 按真实路径初始化过，那么下面这些 config.* 就指向
    用户的 data/canvases —— 曾经这样把整库画布 unlink 掉过一次。所以这里先校验
    目标在 TEMP_ROOT 之内，不在就当场炸掉用例，宁可测试红也不碰真实数据。
    """
    folder = Path(folder)
    if not folder.is_dir():
        return
    try:
        folder.resolve().relative_to(TEMP_ROOT.resolve())
    except ValueError:
        raise AssertionError(
            f"拒绝清理非测试目录：{folder}\n"
            f"config 已被其他测试模块按真实路径初始化，请单独运行本模块：\n"
            f"  python -m unittest tests.test_core"
        )
    for item in folder.iterdir():
        if item.is_file():
            item.unlink()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        config.ensure_dirs()
        # 有些用例会清空/重写 gen_catalog.json（registry、应用归属测试），
        # 夹具条目被连带删掉时在这里补回：import 走 overwrite，幂等。
        if gen_catalog.model(FX_IMAGE) is None:
            _bootstrap_fixture_catalog()
        # 每个用例从空画布目录开始：断言可以写"只有我建的那一块"
        for folder in (config.CANVAS_DIR, config.BACKUP_DIR, config.VERSION_DIR):
            _wipe_fixture_dir(folder)
        # 资产库同理（库文件在临时目录里）：清掉索引行，素材文件不必删
        from app import asset_db

        asset_db.init_db()
        with asset_db.session() as conn:
            conn.execute("DELETE FROM asset_tags")
            conn.execute("DELETE FROM assets")

    def make_canvas(self, title: str = "测试画布") -> dict:
        res = client.post("/api/canvases", json={"title": title, "kind": "h3"})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["canvas"]


class FixtureGuardTests(unittest.TestCase):
    """夹具清理闸门自身的行为：真实目录必须被拒绝，临时目录才允许清。"""

    def test_refuses_real_data_dir(self):
        real = ROOT / "data" / "canvases"
        real.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(AssertionError) as ctx:
            _wipe_fixture_dir(real)
        self.assertIn("拒绝清理非测试目录", str(ctx.exception))
        # 真实目录必须原样保住（至少没被这个函数动过）
        self.assertTrue(real.is_dir())

    def test_allows_temp_dir(self):
        # 必须落在 TEMP_ROOT 之内：闸门比的是路径层级，不是目录名前缀
        probe = TEMP_ROOT / "guard_probe"
        probe.mkdir(parents=True, exist_ok=True)
        (probe / "a.json").write_text("{}", encoding="utf-8")
        _wipe_fixture_dir(probe)
        self.assertEqual(list(probe.iterdir()), [])
        probe.rmdir()


class PageTests(Base):
    def test_index_is_home(self):
        """`/` 是主页（画布 × 灵感总览），不再是画布管理的 302 跳板。"""
        for path in ("/", "/home"):
            res = client.get(path, follow_redirects=False)
            self.assertEqual(res.status_code, 200, path)
            self.assertIn("home.js", res.text)
            self.assertIn("画布 × 灵感", res.text)

    def test_canvas_list_page(self):
        res = client.get("/canvas-list.html")
        self.assertEqual(res.status_code, 200)
        self.assertIn("画布管理", res.text)
        self.assertIn("canvas-list.js", res.text)

    def test_storyboard_page_is_served_for_any_canvas_id(self):
        for path in ("/h3", "/h3/", "/h3/abcdef"):
            res = client.get(path)
            self.assertEqual(res.status_code, 200, path)
            self.assertIn("h3-canvas.js", res.text)
            self.assertIn("edition-simple.js", res.text)

    def test_static_assets(self):
        for path in ("/static/js/h3-canvas.js", "/static/js/edition-simple.js",
                     "/static/js/canvas-node-standard.js",
                     "/static/js/home.js", "/static/css/home.css",
                     "/static/css/canvas-node-standard.css",
                     "/static/css/h3-canvas.css", "/static/images/logo.png"):
            self.assertEqual(client.get(path).status_code, 200, path)

    def test_brand_icon_is_uniform_across_pages(self):
        """侧栏图标只有一份来源（scripts/brand_icon_sync.py），手改任何一页当场红。

        背景：2026-11-20 前 16 个页面各写各的内联 SVG，散出 6 种图形（四宫格 /
        文件夹 / 三横线 / 五角星 / 箭头 / 任务列表），同一产品看着像六个产品。
        """
        r = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "brand_icon_sync.py"), "--check"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[:800])


class CanvasApiTests(Base):
    def test_crud_flow(self):
        canvas = self.make_canvas("第一块")
        canvas_id = canvas["id"]

        listed = client.get("/api/canvases?kind=h3").json()["canvases"]
        self.assertEqual([item["id"] for item in listed], [canvas_id])

        got = client.get(f"/api/canvases/{canvas_id}").json()["canvas"]
        self.assertEqual(got["title"], "第一块")
        self.assertEqual(got["nodes"], [])

        saved = client.put(f"/api/canvases/{canvas_id}", json={
            "title": "改名",
            "nodes": [{"id": "n1", "type": "prompt", "x": 0, "y": 0}],
            "connections": [{"id": "c1", "from": "n1", "to": "n1"}],
            "base_updated_at": got["updated_at"],
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["canvas"]["title"], "改名")
        self.assertEqual(len(saved.json()["canvas"]["nodes"]), 1)

        meta = client.post(f"/api/canvases/{canvas_id}/meta",
                           json={"pinned": True, "project": "项目A"}).json()["canvas"]
        self.assertTrue(meta["pinned"])
        self.assertEqual(meta["project"], "项目A")

    def test_manual_cover_overrides_auto_and_can_be_reset(self):
        """自选封面优先于节点自动推导；传空串清掉后回到自动。"""
        cid = self.make_canvas("封面测试")["id"]

        def listed_cover():
            rows = client.get("/api/canvases?kind=h3").json()["canvases"]
            return next(item["cover"] for item in rows if item["id"] == cid)

        client.put(f"/api/canvases/{cid}", json={
            "nodes": [{"id": "n1", "type": "image", "images": [{"url": "/assets/input/auto.png"}]}],
        })
        self.assertEqual(listed_cover(), "/assets/input/auto.png")

        chosen = "/assets/input/chosen.png"
        client.post(f"/api/canvases/{cid}/meta", json={"cover": chosen})
        self.assertEqual(listed_cover(), chosen)
        self.assertEqual(client.get(f"/api/canvases/{cid}").json()["canvas"]["cover"], chosen)

        # 画布内容变了也不能冲掉用户选的封面
        client.put(f"/api/canvases/{cid}", json={
            "nodes": [{"id": "n2", "type": "image", "images": [{"url": "/assets/input/other.png"}]}],
        })
        self.assertEqual(listed_cover(), chosen)

        # 清空 = 恢复自动推导
        client.post(f"/api/canvases/{cid}/meta", json={"cover": ""})
        self.assertEqual(listed_cover(), "/assets/input/other.png")

    def test_stale_save_is_rejected_with_409(self):
        canvas = self.make_canvas()
        client.put(f"/api/canvases/{canvas['id']}", json={"nodes": []})
        res = client.put(f"/api/canvases/{canvas['id']}",
                         json={"nodes": [], "base_updated_at": 1})
        self.assertEqual(res.status_code, 409)
        self.assertIsInstance(res.json()["detail"], dict)

    def test_duplicate_trash_restore_purge(self):
        canvas = self.make_canvas("原画布")
        clash = client.post(f"/api/canvases/{canvas['id']}/duplicate").json()["canvas"]
        self.assertNotEqual(clash["id"], canvas["id"])
        self.assertIn("副本", clash["title"])

        self.assertEqual(client.delete(f"/api/canvases/{canvas['id']}").status_code, 200)
        self.assertEqual(client.get(f"/api/canvases/{canvas['id']}").status_code, 404)
        trash = client.get("/api/canvases/trash?kind=h3").json()
        self.assertTrue(any(item["id"] == canvas["id"] for item in trash["canvases"]))

        self.assertEqual(client.post(f"/api/canvases/{canvas['id']}/restore").status_code, 200)
        self.assertEqual(client.get(f"/api/canvases/{canvas['id']}").status_code, 200)

        self.assertEqual(client.delete(f"/api/canvases/{canvas['id']}/purge").status_code, 200)
        self.assertFalse(canvas_store.canvas_path(canvas["id"]).exists())

    def test_backup_is_written_before_overwrite(self):
        canvas = self.make_canvas("带备份")
        client.put(f"/api/canvases/{canvas['id']}", json={"nodes": []})
        backups = list(config.BACKUP_DIR.glob(f"{canvas['id']}_*.json"))
        self.assertTrue(backups, "每次保存前应留一份 _backups")

    def test_append_node_and_connection(self):
        canvas = self.make_canvas()
        node = client.post(f"/api/canvases/{canvas['id']}/nodes",
                           json={"type": "prompt", "x": 10, "y": 20}).json()
        self.assertTrue(node["node"]["id"].startswith("node_"))
        second = client.post(f"/api/canvases/{canvas['id']}/nodes",
                             json={"id": "v1", "type": "minimax", "x": 400, "y": 20}).json()
        res = client.post(f"/api/canvases/{canvas['id']}/connections",
                          json={"from": node["node"]["id"], "to": second["node"]["id"]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(len(res.json()["canvas"]["connections"]), 1)

    def test_missing_canvas_is_404(self):
        self.assertEqual(client.get("/api/canvases/nope").status_code, 404)
        self.assertEqual(client.put("/api/canvases/nope", json={"nodes": []}).status_code, 404)

    def test_bad_canvas_id_is_400(self):
        self.assertEqual(client.get("/api/canvases/%20").status_code, 400)


class VersionTests(Base):
    def test_version_roundtrip(self):
        canvas = self.make_canvas("版本画布")
        client.put(f"/api/canvases/{canvas['id']}", json={"nodes": [
            {"id": "s1", "type": "minimax", "segments": [{"prompt": "第一版台词"}]},
        ]})
        created = client.post(f"/api/canvases/{canvas['id']}/versions",
                              json={"label": "第一版"}).json()["version"]
        self.assertEqual(created["label"], "第一版")
        self.assertEqual(created["unit_count"], 1)

        listed = client.get(f"/api/canvases/{canvas['id']}/versions").json()["versions"]
        self.assertEqual(len(listed), 1)

        client.put(f"/api/canvases/{canvas['id']}", json={"nodes": [
            {"id": "s1", "type": "minimax", "segments": [{"prompt": "改坏了"}]},
        ]})
        restored = client.post(
            f"/api/canvases/{canvas['id']}/versions/{created['version_id']}/restore",
            json={"keep_current": False})
        self.assertEqual(restored.status_code, 200, restored.text)
        prompt = restored.json()["canvas"]["nodes"][0]["segments"][0]["prompt"]
        self.assertEqual(prompt, "第一版台词")

    def test_version_diff(self):
        canvas = self.make_canvas()
        first = client.post(f"/api/canvases/{canvas['id']}/versions",
                            json={"label": "v1"}).json()["version"]
        client.put(f"/api/canvases/{canvas['id']}", json={"nodes": [
            {"id": "s1", "type": "minimax", "segments": [{"prompt": "新词"}]},
        ]})
        second = client.post(f"/api/canvases/{canvas['id']}/versions",
                             json={"label": "v2"}).json()["version"]
        diff = client.get(f"/api/canvases/{canvas['id']}/versions/diff",
                          params={"left": first["version_id"],
                                  "right": second["version_id"]}).json()["diff"]
        self.assertFalse(diff["identical"])
        self.assertEqual(diff["units_added"], ["s1"])


class ExportImportTests(Base):
    def test_single_canvas_export_then_import(self):
        canvas = self.make_canvas("导出画布")
        exported = client.get(f"/api/canvases/{canvas['id']}/export")
        self.assertEqual(exported.status_code, 200)
        self.assertIn("attachment", exported.headers["content-disposition"])
        payload = exported.json()
        self.assertEqual(payload["canvas"]["id"], canvas["id"])

        imported = client.post("/api/canvases/import", json=payload)
        self.assertEqual(imported.status_code, 200, imported.text)
        clone = imported.json()["canvas"]
        self.assertNotEqual(clone["id"], canvas["id"])
        self.assertEqual(clone["title"], "导出画布")

    def test_import_rejects_garbage(self):
        res = client.post("/api/canvases/import", json={"hello": 1})
        self.assertEqual(res.status_code, 400)

    def test_export_all_zip(self):
        self.make_canvas("打包画布")
        res = client.get("/api/export/all?kind=h3")
        self.assertEqual(res.status_code, 200, res.text)
        with zipfile.ZipFile(io.BytesIO(res.content)) as archive:
            names = archive.namelist()
            self.assertIn("manifest.json", names)
            self.assertTrue(any(name.startswith("canvases/") for name in names))
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        self.assertEqual(manifest["format"], "storyboard-package")
        self.assertGreaterEqual(len(manifest["canvases"]), 1)


class NodeStandardTests(Base):
    """画布节点标准：目录、外部类型兜底、导出内嵌、导入体检、插件命名空间。

    对应的标准文本是 `workflows/_spec/NODE_STANDARD.md`；这里的用例只锁行为，
    不锁文案。
    """

    def tearDown(self) -> None:
        node_spec.reset_document_types()

    def test_builtin_catalog(self):
        data = client.get("/api/canvas/node-types").json()
        self.assertEqual(data["format"], "storyboard-node-types")
        self.assertEqual(data["problems"], [])
        ids = {item["id"] for item in data["types"]}
        self.assertTrue({"image", "minimax", "voice", "prompt", "output"} <= ids)
        video = next(item for item in data["types"] if item["id"] == "minimax")
        self.assertEqual(video["card"], "video")
        self.assertIn("video", video["ports"]["out"])
        self.assertIn("segments", {field["key"] for field in video["fields"]})

    def test_ids_query_reports_missing(self):
        data = client.get("/api/canvas/node-types?ids=minimax,vendor.timeline").json()
        self.assertEqual([item["id"] for item in data["types"]], ["minimax"])
        self.assertEqual(data["missing"], ["vendor.timeline"])

    def test_unknown_type_is_external_not_404(self):
        res = client.get("/api/canvas/node-types/vendor.timeline")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertFalse(body["defined"])
        self.assertFalse(body["builtin"])
        self.assertEqual(body["type"]["card"], "generic")

    def test_validate_endpoint(self):
        ok = client.post("/api/canvas/node-types/validate",
                         json={"id": "acme.shot", "label": "镜头卡", "namespace": "acme"})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["type"]["id"], "acme.shot")
        bad = client.post("/api/canvas/node-types/validate",
                          json={"id": "acme.shot", "card": "画布"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["detail"]["code"], "bad_card")

    def test_install_extension_type_from_api(self):
        """节点类型包：装 / 列 / 卸，x- 说明键要一路带到前端（否则声明白写）。"""
        pack = {"id": "acme.note", "label": "便签", "kind": "asset", "card": "generic",
                "x-render": "markdown", "x-size": [380, 240],
                "fields": [{"key": "prompt", "type": "textarea"}]}
        res = client.post("/api/canvas/node-type-pack/install", json=pack)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["installed"], ["acme.note"])
        path = config.DATA_DIR / "canvas-node-types" / "acme.note.json"
        self.assertTrue(path.is_file())
        got = client.get("/api/canvas/node-types/acme.note").json()
        self.assertTrue(got["defined"])
        self.assertEqual(got["type"]["x-render"], "markdown")
        self.assertEqual(got["type"]["x-size"], [380, 240])
        self.assertIn("acme.note", client.get("/api/canvas/node-type-pack").json()["types"])
        # 内置 id 不可覆盖
        bad = client.post("/api/canvas/node-type-pack/install", json={"id": "image", "label": "假图片"})
        self.assertEqual(bad.status_code, 400, bad.text)
        self.assertEqual(node_spec.get("image")["label"], "图片节点")
        # 卸载：删文件，类型回到「本机没定义」
        rm = client.delete("/api/canvas/node-type-pack/acme.note")
        self.assertEqual(rm.status_code, 200, rm.text)
        self.assertFalse(rm.json()["still_defined"])
        self.assertFalse(path.exists())
        root = config.DATA_DIR / "canvas-node-types"
        if root.is_dir() and not any(root.iterdir()):
            root.rmdir()

    def test_export_pack_round_trips(self):
        """本机装过的类型能打成一个包带走，装回去与原来逐字一致。

        导出的是扩展目录里的原始声明（不是注册表归一化的那份）：`note`、`x-` 键、
        原始 `version` 都要在 —— 换台机器装回来才是同一个节点，不是「长得差不多」。
        """
        pack = {"format": "storyboard-node-types", "version": 1, "types": [
            {"id": "acme.exporta", "label": "导出甲", "kind": "asset", "card": "generic",
             "x-render": "markdown", "x-empty": "甲卡还没写正文",
             "fields": [{"key": "prompt", "type": "textarea"}],
             "note": "随身带的说明文字"},
            {"id": "acme.exportb", "label": "导出乙", "kind": "gen", "card": "generic",
             "fields": [{"key": "prompt", "type": "textarea"}]}]}
        res = client.post("/api/canvas/node-type-pack/install", json=pack)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(sorted(res.json()["installed"]), ["acme.exporta", "acme.exportb"])

        got = client.get("/api/canvas/node-type-pack/export")
        self.assertEqual(got.status_code, 200, got.text)
        body = got.json()
        self.assertEqual(body["format"], node_spec.FORMAT)
        by_id = {item["id"]: item for item in body["types"]}
        self.assertEqual(sorted(by_id), ["acme.exporta", "acme.exportb"])
        self.assertEqual(by_id["acme.exporta"]["x-empty"], "甲卡还没写正文")
        self.assertEqual(by_id["acme.exporta"]["note"], "随身带的说明文字")
        self.assertEqual(by_id["acme.exporta"]["x-render"], "markdown")
        self.assertNotIn("source", by_id["acme.exporta"], "来源标记属于本机，不该进包")

        # 换台机器：删掉本机文件，用包再装一次，声明要能原样回来
        for tid in ("acme.exporta", "acme.exportb"):
            client.delete("/api/canvas/node-type-pack/" + tid)
        again = client.post("/api/canvas/node-type-pack/install", json=body)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(sorted(again.json()["installed"]), ["acme.exporta", "acme.exportb"])
        back = client.get("/api/canvas/node-types/acme.exporta").json()["type"]
        self.assertEqual(back["x-empty"], "甲卡还没写正文")
        self.assertEqual(back["note"], "随身带的说明文字")

        for tid in ("acme.exporta", "acme.exportb"):
            client.delete("/api/canvas/node-type-pack/" + tid)
        root = config.DATA_DIR / "canvas-node-types"
        if root.is_dir() and not any(root.iterdir()):
            root.rmdir()

    def test_register_endpoint_for_frontend_import(self):
        """画布页「导入画布」走前端建画布，不经过后端导入接口 —— 它靠这个接口登记类型。

        要点与后端导入一致：只在内存（不落盘）、x- 键要透传、内置 id 不可覆盖。
        """
        pack = {"id": "acme.front", "label": "前端导入卡", "kind": "asset",
                "card": "generic", "x-render": "markdown", "x-size": [380, 240],
                "fields": [{"key": "prompt", "type": "textarea"}]}
        res = client.post("/api/canvas/node-type-pack/register", json={"types": [pack]})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["accepted"], ["acme.front"])
        self.assertFalse(body["persisted"], "登记只该在内存，不能顺手落盘")
        got = client.get("/api/canvas/node-types/acme.front").json()
        self.assertEqual(got["type"]["source"], "document")
        self.assertEqual(got["type"]["x-render"], "markdown")
        self.assertFalse((config.DATA_DIR / "canvas-node-types" / "acme.front.json").exists())
        # 内置 id 一律拒
        bad = client.post("/api/canvas/node-type-pack/register",
                          json={"types": [{"id": "image", "label": "假的"}]})
        self.assertEqual(bad.json()["accepted"], [])
        self.assertTrue(bad.json()["rejected"])
        # 空输入不报错（画布里没有类型时前端不必先判断）
        empty = client.post("/api/canvas/node-type-pack/register", json={"types": []})
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json()["total"], 0)

    def test_package_export_carries_node_types(self):
        """全量包里的画布也要带 nodeTypes：包是最常见的分发单位，缺了它类型就断在这。"""
        pack = {"id": "acme.pack", "label": "包里也要认", "kind": "asset",
                "card": "generic", "x-render": "markdown",
                "fields": [{"key": "prompt", "type": "textarea"}]}
        installed = client.post("/api/canvas/node-type-pack/install", json=pack)
        self.assertEqual(installed.status_code, 200, installed.text)
        canvas = self.make_canvas("打包带类型")
        canvas_store.save_nodes(canvas["id"], {"nodes": [
            {"id": "n1", "type": "acme.pack", "x": 0, "y": 0, "prompt": "# hi"},
            {"id": "n2", "type": "image", "x": 100, "y": 0}], "connections": []})

        res = client.get("/api/export/all?kind=h3&canvas_ids=" + canvas["id"])
        self.assertEqual(res.status_code, 200, res.text)
        with zipfile.ZipFile(io.BytesIO(res.content)) as archive:
            inner = json.loads(archive.read(f"canvases/{canvas['id']}.json"))
        self.assertEqual(inner["format"], "storyboard-canvas")
        self.assertEqual([item["id"] for item in inner["nodeTypes"]], ["acme.pack"])
        self.assertEqual(inner["nodeTypes"][0]["x-render"], "markdown")
        self.assertNotIn("source", inner["nodeTypes"][0], "来源标记属于本机，不该进文件")
        # 内置类型不写进文件：node_types.json 就是权威
        self.assertNotIn("image", [item["id"] for item in inner["nodeTypes"]])

        # 换一台没装这个类型的机器：导入包里自带的定义后，节点仍能按原类型读回
        node_spec.reset_document_types()
        client.delete("/api/canvas/node-type-pack/acme.pack")
        self.assertFalse(client.get("/api/canvas/node-types/acme.pack").json()["defined"])
        imported = client.post("/api/import/package",
                               files={"file": ("pack.zip", res.content, "application/zip")})
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual(imported.json()["node_types"]["accepted"], ["acme.pack"])
        new_id = imported.json()["canvas_ids"][0]
        restored = canvas_store.load_canvas(new_id)
        self.assertEqual(restored["nodes"][0]["type"], "acme.pack")
        self.assertEqual(restored["nodes"][0]["prompt"], "# hi")

    def test_disable_type_keeps_file_and_export(self):
        """禁用 ≠ 卸载：文件不动、菜单里不出现、已有节点不再被接管，但导出仍带定义。

        最容易做错的地方是「在出口把禁用类型过滤掉，连带 embed() 也导不出」——
        别人的机器只会收到一个空壳，禁用就从「暂停」变成了静默丢数据。
        """
        pack = {"id": "acme.off", "label": "可禁用卡", "kind": "asset", "card": "generic",
                "x-render": "markdown", "note": "禁用测试",
                "fields": [{"key": "prompt", "type": "textarea"}]}
        res = client.post("/api/canvas/node-type-pack/install", json=pack)
        self.assertEqual(res.status_code, 200, res.text)
        path = config.DATA_DIR / "canvas-node-types" / "acme.off.json"
        self.assertTrue(path.is_file())

        off = client.post("/api/canvas/node-type-pack/acme.off/disable")
        self.assertEqual(off.status_code, 200, off.text)
        self.assertTrue(off.json()["disabled"])
        self.assertTrue(path.is_file(), "禁用不能删文件")

        # 目录里没有了 → 前端建不出新节点
        listed = [item["id"] for item in client.get("/api/canvas/node-types").json()["types"]]
        self.assertNotIn("acme.off", listed)
        # 但「有定义」仍成立：报成 external 会让前端以为本机没装、催着去安装
        got = client.get("/api/canvas/node-types/acme.off").json()
        self.assertTrue(got["defined"])
        self.assertTrue(got["disabled"])
        self.assertFalse(got["type"].get("external"))
        # 禁用清单要能被界面拿到（拿不到就再也恢复不回来）
        pack_list = client.get("/api/canvas/node-type-pack").json()
        self.assertEqual([row["id"] for row in pack_list["disabled"]], ["acme.off"])
        self.assertEqual(pack_list["disabled"][0]["label"], "可禁用卡")

        # 类型包导出照样带原始声明，且禁用状态不随包传播
        body = client.get("/api/canvas/node-type-pack/export").json()
        by_id = {item["id"]: item for item in body["types"]}
        self.assertIn("acme.off", by_id)
        self.assertNotIn("disabled", by_id["acme.off"])

        # 画布导出（embed）也要带：这是「禁用后数据仍完整」的硬指标
        canvas = self.make_canvas("禁用后导出")
        canvas_store.save_nodes(canvas["id"], {"nodes": [
            {"id": "n1", "type": "acme.off", "x": 0, "y": 0}], "connections": []})
        pkg = client.get("/api/export/all?kind=h3&canvas_ids=" + canvas["id"])
        self.assertEqual(pkg.status_code, 200, pkg.text)
        with zipfile.ZipFile(io.BytesIO(pkg.content)) as archive:
            inner = json.loads(archive.read(f"canvases/{canvas['id']}.json"))
        self.assertEqual([item["id"] for item in inner["nodeTypes"]], ["acme.off"])
        self.assertNotIn("disabled", inner["nodeTypes"][0])
        self.assertEqual(inner["nodeTypes"][0]["x-render"], "markdown")

        # 恢复：文件一直在，一次 enable 就全回来
        on = client.post("/api/canvas/node-type-pack/acme.off/enable")
        self.assertEqual(on.status_code, 200, on.text)
        listed = [item["id"] for item in client.get("/api/canvas/node-types").json()["types"]]
        self.assertIn("acme.off", listed)
        self.assertEqual(client.get("/api/canvas/node-type-pack").json()["disabled"], [])

        # 内置类型不能禁用（没有扩展文件，也没有「恢复」的意义）
        bad = client.post("/api/canvas/node-type-pack/image/disable")
        self.assertEqual(bad.status_code, 400, bad.text)
        self.assertEqual(bad.json()["detail"]["code"], "builtin_locked")

        client.delete("/api/canvas/node-type-pack/acme.off")
        root = config.DATA_DIR / "canvas-node-types"
        if root.is_dir() and not any(root.iterdir()):
            root.rmdir()

    def test_disabled_type_blocks_document_registration(self):
        """禁用过的类型，别人的画布文件也带不进来 —— 否则「禁用了还能跑」就是摆设。"""
        pack = {"id": "acme.gate", "label": "门卡", "kind": "asset", "card": "generic",
                "fields": [{"key": "prompt", "type": "textarea"}]}
        client.post("/api/canvas/node-type-pack/install", json=pack)
        client.post("/api/canvas/node-type-pack/acme.gate/disable")
        node_spec.reset_document_types()

        res = client.post("/api/canvas/node-type-pack/register", json={"types": [pack]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["accepted"], [])
        self.assertEqual(len(res.json()["rejected"]), 1)
        self.assertIn("禁用", res.json()["rejected"][0]["reason"])

        client.post("/api/canvas/node-type-pack/acme.gate/enable")
        ok = client.post("/api/canvas/node-type-pack/register", json={"types": [pack]})
        self.assertEqual(ok.json()["accepted"], ["acme.gate"])
        node_spec.reset_document_types()

        client.delete("/api/canvas/node-type-pack/acme.gate")
        root = config.DATA_DIR / "canvas-node-types"
        if root.is_dir() and not any(root.iterdir()):
            root.rmdir()

    def test_uninstall_cleans_tool_pack_and_disabled_flag(self):
        """卸载要连带两个落点：工具包配方目录、禁用清单残留。

        只删类型文件的话 `data/canvas-tools/<id>/` 会一直留着（磁盘上凭空多一份
        配方）；禁用记录留着更坏 —— 以后重装同一个类型「装上却看不见」，
        用户只能去翻 `.disabled.json` 才知道为什么。
        """
        tools = config.DATA_DIR / "canvas-tools"
        dest = tools / "acme-tool"
        dest.mkdir(parents=True, exist_ok=True)
        decl = {"id": "acme.compose", "label": "合成", "kind": "gen", "card": "video",
                "runtime": {"driver": "http", "endpoint": "/api/canvas/tools/compose",
                            "outputs": [{"kind": "video"}]}}
        (dest / "manifest.json").write_text(json.dumps({
            "format": "storyboard-canvas-tool", "version": 2, "id": "acme-tool",
            "name": "测试工具", "node": decl,
            "recipe": {"steps": ["normalize", "concat"]}}), encoding="utf-8")
        res = client.post("/api/canvas/node-type-pack/install", json=decl)
        self.assertEqual(res.status_code, 200, res.text)

        # 工具包的启停状态派生自节点类型，不另存一份（两处各存一份必然漂）
        on = client.post("/api/canvas/tools/acme-tool/disable")
        self.assertEqual(on.status_code, 200, on.text)
        row = [item for item in client.get("/api/canvas/tools").json()["tools"]
               if item["id"] == "acme-tool"]
        self.assertTrue(row and row[0]["disabled"])

        # 禁用的工具不执行：请求可以手写，服务端要自己挡
        denied = client.post("/api/canvas/tools/compose",
                             json={"clips": ["/assets/output/none.mp4"], "tool": "acme-tool"})
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertEqual(denied.json()["detail"]["code"], "tool_disabled")

        # 卸载：删类型文件 + 清禁用记录 + 连带删工具包目录
        rm = client.delete("/api/canvas/node-type-pack/acme.compose")
        self.assertEqual(rm.status_code, 200, rm.text)
        self.assertEqual(rm.json()["removed_tools"], ["acme-tool"])
        self.assertFalse(dest.exists(), "工具包配方要跟着类型一起删")
        self.assertEqual(node_spec.disabled_ids(), set(), "禁用记录不能残留")
        self.assertFalse(client.get("/api/canvas/node-types/acme.compose").json()["defined"])
        if tools.is_dir() and not any(tools.iterdir()):
            tools.rmdir()

    def test_save_nodes_merges_repeated_ids(self):
        """同一个节点 ID 只能存一条。

        前端对重复 ID 的取法不一致：端口走 `nodeById()` 的 find（永远第一条），
        卡片走 `renderNodes()` 的 getElementById（后者覆盖成同一个 DOM）。两条并存
        时卡片在一处、端口在另一处，画面上就是「线从空白处出发」的断头
        （2026-11-22 实拍）。这里按 find 的语义保留第一条。
        """
        canvas = self.make_canvas("重复 ID")
        canvas_store.save_nodes(canvas["id"], {"nodes": [
            {"id": "out_a", "type": "output", "x": 0, "y": 0},
            {"id": "out_a", "type": "output", "x": 0, "y": 900},
            {"id": "n2", "type": "image", "x": 100, "y": 0},
        ], "connections": []})
        saved = canvas_store.load_canvas(canvas["id"])["nodes"]
        self.assertEqual([n["id"] for n in saved], ["out_a", "n2"])
        self.assertEqual(saved[0]["y"], 0, "保留第一次出现的那条，位置才和端口算法一致")

    def test_canvas_ids_are_uuid(self):
        """前端建节点/连线的 ID 一律 UUIDv4。

        旧实现是「时间戳 36 进制 + 4 位随机」：一帧里连造十几个节点时时间戳全同，
        只剩 36^4 的碰撞空间 —— 2026-11-22 真撞出同 ID 两条节点，画布上表现为
        卡片在一处、端口在另一处的断头线。这条用例防止有人图省事改回去。
        """
        for name in ("h3-canvas.js", "canvas-node-ux.js", "canvas-asset-bridge.js",
                     "canvas-groups.js", "canvas-agent.js", "canvas-ext-nodes.js",
                     "canvas-gen-history.js", "import-simple.js"):
            src = (ROOT / "static" / "js" / name).read_text(encoding="utf-8")
            self.assertIn("randomUUID", src, f"{name} 的 ID 生成没走 UUID")
            self.assertNotIn("Date.now().toString(36)", src, f"{name} 还留着时间戳式 ID")

    def test_export_embeds_only_extension_types(self):
        canvas = self.make_canvas("扩展节点")
        canvas_store.save_nodes(canvas["id"], {"nodes": [
            {"id": "n1", "type": "minimax", "x": 0, "y": 0},
            {"id": "n2", "type": "acme.shot", "x": 100, "y": 0, "note": "保留我"}],
            "connections": []})
        payload = client.get(f"/api/canvases/{canvas['id']}/export").json()
        self.assertEqual(payload["version"], 2)
        self.assertEqual([item["id"] for item in payload["nodeTypes"]], ["acme.shot"])
        self.assertTrue(payload["nodeTypes"][0]["external"])

    def test_import_registers_document_types_in_memory_only(self):
        doc = {
            "format": "storyboard-canvas", "version": 2,
            "nodeTypes": [{"id": "acme.shot", "label": "镜头卡", "kind": "gen",
                           "card": "generic",
                           "fields": [{"key": "note", "type": "textarea"}]}],
            "canvas": {"title": "带类型的画布"},
            "nodes": [{"id": "n1", "type": "acme.shot", "x": 0, "y": 0, "note": "hi"}],
            "connections": [],
        }
        res = client.post("/api/canvases/import", json=doc)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["node_types"]["accepted"], ["acme.shot"])
        self.assertEqual(body["node_types"]["unknown"], [])
        canvas = body["canvas"]
        self.assertEqual(canvas["nodes"][0]["note"], "hi")
        self.assertNotIn("nodeTypes", canvas)
        self.assertTrue(client.get("/api/canvas/node-types/acme.shot").json()["defined"])
        self.assertFalse((config.DATA_DIR / "canvas-node-types").exists())

    def test_import_without_type_definition_keeps_node(self):
        doc = {"format": "storyboard-canvas",
               "nodes": [{"id": "n1", "type": "vendor.timeline", "x": 0, "y": 0}]}
        res = client.post("/api/canvases/import", json=doc)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["node_types"]["unknown"], ["vendor.timeline"])
        self.assertEqual(body["canvas"]["nodes"][0]["type"], "vendor.timeline")

    def test_documented_type_cannot_override_builtin(self):
        report = node_spec.register_document([{"id": "image", "card": "text"}])
        self.assertEqual(report["accepted"], [])
        self.assertTrue(report["rejected"])
        self.assertEqual(node_spec.get("image")["card"], "image")

    def test_plugin_manifest_nodes_are_namespaced(self):
        base = {"format": "storyboard-channel-plugin", "version": 1,
                "id": "acme-kit", "protocol": "rest", "name": "Acme"}
        ok = plugin_spec.validate_manifest(dict(base, nodes=[{"id": "acme-kit.shot"}]))
        self.assertEqual([item["id"] for item in ok["nodes"]], ["acme-kit.shot"])
        with self.assertRaises(plugin_spec.PluginError):
            plugin_spec.validate_manifest(dict(base, nodes=[{"id": "image"}]))
        with self.assertRaises(plugin_spec.PluginError):
            plugin_spec.validate_manifest(dict(base, nodes=[{"id": "other.shot"}]))

    def test_plain_ext_node_keeps_an_edit_entry(self):
        """纯展示节点必须留着编辑入口：坞是它唯一的正文输入框。

        回归背景（2026-11-15 实测）：把 `kind:"asset"` 直接落成 `nodeKind="asset"`，
        `canvas-node-dock.js` 的 `isAssetCard()` 会把素材卡整块藏起来，而面板又被
        `syncPanelTakeover()` 自动收回 —— 节点既没坞也没面板，正文无处可写。
        两处约定用源码钉住：建节点时纯展示一律 `gen`；dock 对纯展示扩展节点放行。
        """
        js = (ROOT / "static" / "js" / "canvas-ext-nodes.js").read_text(encoding="utf-8")
        dock = (ROOT / "static" / "js" / "canvas-node-dock.js").read_text(encoding="utf-8")
        self.assertRegex(js, r"isAsset\s*=\s*!displayOnly\(decl\)",
                         "纯展示节点不能按声明标成 asset：坞会消失、正文没处写")
        self.assertIn("isPlain: function", js, "补丁层要把 isPlain 暴露给 dock")
        self.assertIn("isPlainExtNode", dock, "dock 的素材卡判定没给纯展示扩展节点放行")

    def test_create_menu_lists_types_baseline_does_not_own(self):
        """「添加节点 → 自定义」的上架口径：只跳过基线菜单真有的那几项。

        基线菜单写死六项（video/image-gen/image-edit/prompt/audio/upload），每项配一个
        专用创建函数。补丁层据此维护一份 id 白名单；**白名单之外的内置类型必须照常上架**，
        否则往 node_types.json 里加一条新类型，菜单上什么都不会出现 —— 这是「以后加节点」
        最容易静默坏掉的一处，用源码断言钉住。
        """
        js = (ROOT / "static" / "js" / "canvas-ext-nodes.js").read_text(encoding="utf-8")
        match = re.search(r"var ON_BASELINE_MENU = \{([^}]*)\}", js)
        self.assertTrue(match, "补丁层没有 ON_BASELINE_MENU 白名单")
        keys = set(re.findall(r"([a-z][a-z0-9_]*)\s*:", match.group(1)))
        self.assertTrue(keys, "白名单是空的")
        self.assertLessEqual(keys, node_spec.builtin_ids(),
                             "白名单里出现了非内置 id：会在菜单里多出一条重复项")
        self.assertNotIn("if (item.source === 'builtin') return;", js,
                         "不能整类跳过内置类型：基线菜单没接的新内置类型会从菜单消失")


class ResourceModelTests(Base):
    """画布资源模型：类继承、模式由输入推导、冲突、自定义节点契约。

    对应文本是 `workflows/_spec/RESOURCE_MODEL.md`。这里锁的是「有参考图就是编辑」
    这条判断本身 —— 它是用户提出的规则，不能在重构里被悄悄改掉。
    """

    @staticmethod
    def _node(nid, typ, **kw):
        return {"id": nid, "type": typ, "x": 0, "y": 0, **kw}

    def test_class_catalog_and_chain(self):
        data = client.get("/api/canvas/resources").json()
        ids = [item["id"] for item in data["classes"]]
        for expected in ("resource", "media", "image", "video", "audio",
                         "text", "output", "custom"):
            self.assertIn(expected, ids)
        image = next(item for item in data["classes"] if item["id"] == "image")
        self.assertEqual(image["chain"], ["resource", "media", "image"])
        self.assertIn("versions", image["slots"])
        self.assertEqual(image["slots"]["versions"]["field"], "images")

    def test_unknown_class_is_404(self):
        res = client.get("/api/canvas/resources/nope")
        self.assertEqual(res.status_code, 404)
        self.assertIn("available", res.json()["detail"])

    def test_image_mode_follows_refs(self):
        """有参考图 → 编辑；没参考图 → 文生图；没绑模型 → 素材。"""
        gen = self._node("g1", "image", imageModel="krea2-edit", prompt="改成夜景")
        blank = self._node("g0", "image", prompt="还没选模型")
        self.assertEqual(resource_spec.resolve(blank)["mode"], "asset")
        self.assertEqual(resource_spec.resolve(gen, model={"id": "m", "modes": ["t2i"]})["mode"],
                         "t2i")
        src = self._node("s1", "image", finalUrl="http://x/1.png")
        hit = resource_spec.resolve(gen, [{"from": "s1", "to": "g1"}], {"s1": src},
                                    {"id": "m", "modes": ["edit"]})
        self.assertEqual(hit["mode"], "edit")
        self.assertEqual(hit["refs"]["ready"]["images"], 1)
        self.assertEqual(hit["conflicts"], [])
        self.assertTrue(hit["derived"])

    def test_pending_upstream_keeps_mode_but_reports_gap(self):
        """连了还没出图的上游：模式仍是编辑，但要说清缺底图，不能退回文生图。"""
        gen = self._node("g2", "image", imageModel="krea2-edit", prompt="改")
        empty = self._node("s2", "image")
        res = resource_spec.resolve(gen, [{"from": "s2", "to": "g2"}], {"s2": empty},
                                    {"id": "m", "modes": ["edit"]})
        self.assertEqual(res["mode"], "edit")
        self.assertIn("refs.ready.images", res["missing"])
        self.assertIn("refs_pending", [c["code"] for c in res["conflicts"]])

    def test_video_modes(self):
        v = self._node("v1", "minimax", workflow="h3-t2v")
        self.assertEqual(resource_spec.resolve(v)["mode"], "t2v")
        a = self._node("a", "image", images=[{"url": "u1"}])
        b = self._node("b", "image", images=[{"url": "u2"}])
        one = resource_spec.resolve(v, [{"from": "a", "to": "v1"}], {"a": a})
        self.assertEqual(one["mode"], "i2v")
        two = resource_spec.resolve(v, [{"from": "a", "to": "v1"}, {"from": "b", "to": "v1"}],
                                    {"a": a, "b": b})
        self.assertEqual(two["mode"], "ref2v")

    def test_mode_is_not_written_back(self):
        node = self._node("g3", "image", imageModel="x", prompt="p")
        resource_spec.resolve(node, model={"id": "x", "modes": ["t2i"]})
        self.assertNotIn("mode", node)
        self.assertNotIn("resource", node)

    def test_refs_ignored_conflict(self):
        src = self._node("s3", "image", finalUrl="http://x/1.png")
        gen = self._node("g4", "image", imageModel="flux", prompt="p")
        res = resource_spec.resolve(gen, [{"from": "s3", "to": "g4"}], {"s3": src},
                                    {"id": "flux", "modes": ["t2i"]})
        self.assertEqual(res["mode"], "edit")
        # 连了参考图、工具却是文生图 → 工具能力不匹配，点了必失败，直接 error
        self.assertIn("tool_mode_unsupported", [c["code"] for c in res["conflicts"]])

    def test_text_upstream_is_not_a_media_ref(self):
        src = self._node("t1", "prompt", prompt="一段提示词")
        gen = self._node("g5", "image", imageModel="x", prompt="p")
        res = resource_spec.resolve(gen, [{"from": "t1", "to": "g5"}], {"t1": src},
                                    {"id": "x", "modes": ["t2i"]})
        self.assertEqual(res["refs"]["total"], 0)
        self.assertEqual(res["mode"], "t2i")

    def test_custom_runtime_contract(self):
        ok = resource_spec.validate_runtime({
            "driver": "comfyui", "workflow": "workflows/acme/style.json",
            "bind": {"params.strength": {"node": "12", "input": "strength"},
                     "refs.images[0]": {"node": "10", "input": "image"}},
            "outputs": [{"node": "9", "kind": "image"}]})
        self.assertEqual(ok["driver"], "comfyui")
        self.assertEqual(ok["outputs"][0]["kind"], "image")
        for bad in ({"driver": "shell", "outputs": [{"kind": "image"}]},
                    {"driver": "comfyui", "bind": {"prompt": {"node": "1", "input": "t"}},
                     "outputs": [{"kind": "image"}]},
                    {"driver": "comfyui", "workflow": "w.json", "bind": {},
                     "outputs": []},
                    {"driver": "http", "endpoint": "file:///etc/passwd",
                     "outputs": [{"kind": "image"}]}):
            with self.assertRaises(resource_spec.ResourceSpecError):
                resource_spec.validate_runtime(bad)

    def test_ui_frame_must_go_through_plugin_host(self):
        self.assertEqual(resource_spec.validate_ui({})["sections"], [])
        ok = resource_spec.validate_ui({"frame": "plugin://acme/panel"})
        self.assertEqual(ok["frame"], "plugin://acme/panel")
        with self.assertRaises(resource_spec.ResourceSpecError):
            resource_spec.validate_ui({"frame": "https://example.com/x"})

    def test_ui_groups_is_alias_of_sections(self):
        """分组收两种写法，且组名认 label 与 title。

        回归背景（2026-11-20 实测）：data/canvas-node-types/local.video-compose.json
        写的是 `ui.groups` + `label`，而契约只认 `ui.sections` + `title`。结果归一化后
        `ui.sections` 是空数组 —— 合成台的 6 个参数在界面上一个都没有，`problems` 却
        空空如也。这不是「写法不规范」，是只要写错一个键就整块参数区消失。
        """
        ui = resource_spec.validate_ui({"groups": [
            {"label": "编排", "fields": ["order", "transition"]},
            {"title": "字幕", "fields": ["subtitle"]}]})
        self.assertEqual([row["title"] for row in ui["sections"]], ["编排", "字幕"])
        self.assertEqual(ui["sections"][0]["fields"], ["order", "transition"])
        # 同时写两份：以 sections 为准（lint 会提示重复，见下一个用例）
        both = resource_spec.validate_ui({
            "sections": [{"title": "A", "fields": ["a"]}],
            "groups": [{"title": "B", "fields": ["b"]}]})
        self.assertEqual([row["title"] for row in both["sections"]], ["A"])

    def test_decl_lint_reports_silent_noops(self):
        """「装上了但界面不按预期生效」必须报出来，且不能混进 problems。

        problems 的语义是「这个类型读不出来/被忽略」，前端会当成坏包处理；
        这些项是合法声明，只是写错了键或漏了字段 —— 只能作为 warnings 提示。
        """
        decl = {"id": "acme.lint", "label": "L", "kind": "gen",
                "fields": [{"key": "a", "type": "text"}, {"key": "b", "type": "text"}],
                "ui": {"sections": [{"title": "组", "fields": ["a", "ghost"]}]},
                "runtime": {"driver": "http", "endpoint": "/api/x", "bind": {},
                            "outputs": [{"kind": "image"}]}}
        item = node_spec.validate(decl)
        rows = node_spec.lint(decl, item)
        text = " ".join(row["message"] for row in rows)
        self.assertIn("ghost", text, "分组引用了不存在的字段，必须报出来")
        self.assertIn("b", text, "没被任何分组收进去的字段，也要提示")
        self.assertTrue(all(row["level"] in ("warn", "info") for row in rows))

        coexist = dict(decl, ui={"sections": [{"title": "A", "fields": ["a"]}],
                                 "groups": [{"title": "B", "fields": ["b"]}]})
        self.assertIn("groups 被忽略",
                      " ".join(row["message"] for row in node_spec.lint(coexist)))

        # 真装一个到临时扩展目录：warnings 随目录下发，problems 保持干净
        root = node_spec.ext_dir()
        root.mkdir(parents=True, exist_ok=True)
        path = root / "acme.lint.json"
        path.write_text(json.dumps({"format": node_spec.FORMAT, "version": 1,
                                    "types": [decl]}, ensure_ascii=False), encoding="utf-8")
        try:
            data = node_spec.registry()
            self.assertTrue([row for row in data["warnings"] if row["id"] == "acme.lint"],
                            "声明问题要随 /api/canvas/node-types 一起下发")
            self.assertFalse([row for row in data["problems"] if row.get("id") == "acme.lint"],
                             "这些问题不该进 problems：那是「读不出来」的语义")
        finally:
            path.unlink()

    def test_driver_registry_tables_stay_in_sync(self):
        """三张 driver 表必须键集合一致：加一种执行方式漏一处，就是「装上了跑不起来」。

        以前校验、bind 落点、请求体各是一段 if，加 driver 要改四五处（还有两处在
        前端），漏哪一处都是运行时才炸。现在用表钉住：新增一种方式，三张表必须同时加。
        """
        checks = set(resource_spec.DRIVER_CHECKS)
        self.assertEqual(checks, set(resource_spec.DRIVERS))
        self.assertEqual(checks, set(resource_spec.DRIVER_BODIES))
        self.assertEqual(checks, set(resource_spec.DRIVER_BIND_APPLY))
        self.assertEqual(checks, set(resource_spec.DRIVER_BIND_REQUIRES))
        for driver in checks:
            self.assertTrue(callable(resource_spec.DRIVER_CHECKS[driver]))
            self.assertTrue(callable(resource_spec.DRIVER_BODIES[driver]))

    def test_custom_node_fields_have_one_implementation(self):
        """参数区只能有一份实现：两套渲染会漂成「同一字段两种长相」。

        2026-11-20 实测的两个后果：ext-nodes 那份支持 textarea/select/bool/number，
        custom-node 那份多个 media，两边控件集合不一致；而 custom-node 那份只认
        #panel，坞一接管就永不渲染 —— 合成台六个参数一个都填不了。
        """
        fields_js = (ROOT / "static" / "js" / "canvas-node-fields.js").read_text(encoding="utf-8")
        cn_js = (ROOT / "static" / "js" / "canvas-custom-node.js").read_text(encoding="utf-8")
        en_js = (ROOT / "static" / "js" / "canvas-ext-nodes.js").read_text(encoding="utf-8")
        html = (ROOT / "static" / "h3.html").read_text(encoding="utf-8")
        self.assertIn("window.__nodeFields", fields_js)
        self.assertIn("canvas-node-fields.js", html, "画布页要引入共享字段模块")
        self.assertLess(html.index("canvas-node-fields.js"), html.index("canvas-custom-node.js"),
                        "共享字段模块必须先加载：后面两份都要用它")
        self.assertIn("__nodeFields", cn_js)
        self.assertIn("__nodeFields", en_js)
        # 两份旧实现必须消失，否则下次有人只改其中一份就又漂了
        self.assertNotIn("function control(", cn_js, "custom-node 不该自己再渲染一遍控件")
        self.assertNotIn("function fieldRow(", en_js, "ext-nodes 不该自己再渲染一遍控件")
        # 锚点统一：坞优先，不能只看 #panel。custom-node 只在「改面板标题/胶囊」时
        # 才看 panel.hidden，参数区必须先挂上（顺序错了就会整块消失）。
        self.assertIn("nd-dock", fields_js)
        mount_at = cn_js.index("NF.mount('cnParams'")
        panel_guard = cn_js.index("if (!panel || panel.hidden) return;")
        self.assertLess(mount_at, panel_guard,
                        "参数区要在面板可见性判断之前挂上：坞接管时面板是隐藏的")
        self.assertNotIn("box.className = 'cn-params'", cn_js,
                         "custom-node 不该自己建参数区 DOM，交给共享模块")

    def test_type_can_declare_its_own_modes(self):
        """自定义节点自带模式时，用它自己的规则，不用资源类的默认 invoke。"""
        modes = resource_spec.validate_modes([
            {"id": "transfer", "label": "风格迁移", "when": {"refs.images": {"gte": 1}},
             "requires": ["refs.ready.images"], "produces": ["image"]},
            {"id": "t2i", "label": "纯文生", "when": {}, "produces": ["image"]},
        ])
        self.assertEqual([item["id"] for item in modes], ["transfer", "t2i"])
        decl = {"id": "acme.style", "resource": "custom", "modes": modes}
        src = self._node("s9", "image", finalUrl="http://x/1.png")
        node = self._node("c9", "acme.style", prompt="水彩化")
        hit = resource_spec.resolve(node, [{"from": "s9", "to": "c9"}], {"s9": src}, None, decl)
        self.assertEqual(hit["mode"], "transfer")
        plain = resource_spec.resolve(self._node("c8", "acme.style", prompt="猫"), None, None, None, decl)
        self.assertEqual(plain["mode"], "t2i")
        with self.assertRaises(resource_spec.ResourceSpecError):
            resource_spec.validate_modes([{"id": "x", "when": {"refs.images": {"gte": 1}}}])

    def test_resolve_api_and_node_types_carry_resource(self):
        nodes = [self._node("a1", "image", finalUrl="http://x/1.png"),
                 self._node("b1", "image", imageModel="krea2-edit", prompt="改")]
        res = client.post("/api/canvas/resources/resolve",
                          json={"nodes": nodes, "connections": [{"from": "a1", "to": "b1"}]})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["resources"]["b1"]["mode"], "edit")
        self.assertEqual(body["resources"]["a1"]["mode"], "asset")
        types = client.get("/api/canvas/node-types").json()["types"]
        for item in types:
            self.assertIn("resource", item)
            self.assertTrue(item.get("resource_chain"))
            self.assertTrue(item.get("slots"))


class ProjectTransferTests(Base):
    """项目级「画布 JSON + 资源」：按项目导出、manifest 兜底、三种归属、跨仓库包。"""

    def _canvas(self, title: str, project: str, asset_url: str = "") -> dict:
        canvas = canvas_store.new_canvas(title, kind="h3", project=project)
        nodes = ([{"id": "n1", "type": "output",
                   "images": [{"url": asset_url, "kind": "video"}]}]
                 if asset_url else [])
        canvas_store.save_nodes(canvas["id"], {"nodes": nodes, "connections": []})
        return canvas

    def _package(self, manifest: dict, canvases: list[dict],
                 assets: dict | None = None) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            for index, canvas in enumerate(canvases):
                archive.writestr(f"canvases/c{index}.json",
                                 json.dumps(canvas, ensure_ascii=False))
            for path, data in (assets or {}).items():
                archive.writestr("assets/" + path, data)
        return buffer.getvalue()

    def _bare_canvas(self, title: str) -> dict:
        return {"id": "from-package", "title": title, "kind": "h3",
                "nodes": [], "connections": []}

    def _sync_import(self, package: bytes, **fields):
        return client.post("/api/import/package",
                           files={"file": ("pack.zip", package, "application/zip")},
                           data=fields)

    def _project_of(self, canvas_id: str) -> str:
        res = client.get(f"/api/canvases/{canvas_id}")
        self.assertEqual(res.status_code, 200, res.text)
        return str(res.json()["canvas"].get("project") or "")

    def _wait_job(self, job_id: str, timeout: float = 5.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            res = client.get(f"/api/imports/{job_id}")
            self.assertEqual(res.status_code, 200)
            job = res.json()["job"]
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(0.03)
        self.fail("导入任务超时")

    def test_export_project_only_with_assets(self):
        asset = config.ASSET_DIR / "output" / "sample.bin"
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(b"project-package-asset" * 100)
        self._canvas("甲-1", "甲项目", "/assets/output/sample.bin")
        self._canvas("甲-2", "甲项目")
        self._canvas("乙-1", "乙项目")

        res = client.get("/api/export/all?kind=h3&project=" +
                         urllib.parse.quote("甲项目"))
        self.assertEqual(res.status_code, 200, res.text)
        stats = json.loads(res.headers["x-export-stats"])
        self.assertEqual(stats["scope"], "project")
        self.assertEqual(stats["project"], "甲项目")
        self.assertEqual(stats["canvases"], 2)
        with zipfile.ZipFile(io.BytesIO(res.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            files = archive.namelist()
            self.assertEqual(manifest["format"], "storyboard-package")
            self.assertEqual(manifest["scope"], "project")
            self.assertEqual(manifest["project"], "甲项目")
            self.assertEqual(manifest["projects"], ["甲项目"])
            self.assertEqual(len([f for f in files if f.startswith("canvases/")]), 2)
            self.assertIn("assets/output/sample.bin", files)
            self.assertEqual(archive.read("assets/output/sample.bin"), asset.read_bytes())

    def test_full_export_still_legacy_scope(self):
        self._canvas("全量一台", "甲项目")
        res = client.get("/api/export/all?kind=h3")
        self.assertEqual(res.status_code, 200, res.text)
        with zipfile.ZipFile(io.BytesIO(res.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        self.assertEqual(manifest["format"], "storyboard-package")
        self.assertEqual(manifest["scope"], "all")
        self.assertEqual(manifest["project"], "")

    def test_single_canvas_package_contains_full_json_and_assets(self):
        """单画布包 = 整份画布 JSON（关系）+ 全画布扫出的素材，不含历史记录。"""
        node_asset = config.ASSET_DIR / "output" / "single_node.bin"
        log_asset = config.ASSET_DIR / "output" / "single_log.bin"
        for path, payload in ((node_asset, b"node-asset" * 80),
                              (log_asset, b"log-asset" * 80)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        canvas = self._canvas("单画布全内容", "", "/assets/output/single_node.bin")
        full = canvas_store.load_canvas(canvas["id"])
        full["connections"] = [{"from": "n1", "to": "n2"}]
        full["logs"] = [{"result": "/assets/output/single_log.bin"}]
        full["settings"] = {"cover": "/assets/output/single_node.bin"}
        canvas_store.save_canvas(full)

        res = client.get("/api/export/all?kind=h3&canvas_ids=" + canvas["id"])
        self.assertEqual(res.status_code, 200, res.text)
        stats = json.loads(res.headers["x-export-stats"])
        self.assertEqual(stats["scope"], "canvas")
        self.assertEqual(stats["canvases"], 1)
        self.assertEqual(stats["assets"], 2)
        self.assertEqual(stats["canvas_title"], "单画布全内容")
        self.assertIn("yunhai-canvas-", res.headers.get("content-disposition", ""))
        with zipfile.ZipFile(io.BytesIO(res.content)) as archive:
            files = archive.namelist()
            manifest = json.loads(archive.read("manifest.json"))
            archived = json.loads(archive.read(f"canvases/{canvas['id']}.json"))
        self.assertEqual(manifest["scope"], "canvas")
        self.assertEqual(manifest["canvas"]["id"], canvas["id"])
        self.assertEqual(manifest["project"], "")
        self.assertFalse([f for f in files if f.startswith("extras/")], "不该带历史记录")
        self.assertEqual(len([f for f in files if f.startswith("canvases/")]), 1)
        # 包内画布是 v2 信封（与单画布导出同一份组装）：画布数据在 canvas 下，
        # 信封上多一段 nodeTypes —— 扩展类型跟着包走，别处才认得出这些节点
        self.assertEqual(archived["format"], "storyboard-canvas")
        self.assertIsInstance(archived.get("nodeTypes"), list)
        self.assertEqual(archived["canvas"]["connections"], full["connections"])
        self.assertEqual(archived["canvas"]["logs"], full["logs"])
        self.assertEqual(archived["canvas"]["settings"], full["settings"])
        self.assertIn("assets/output/single_node.bin", files)
        self.assertIn("assets/output/single_log.bin", files)

    def test_single_canvas_unknown_id_is_404(self):
        res = client.get("/api/export/all?kind=h3&canvas_ids=does-not-exist")
        self.assertEqual(res.status_code, 404)

    def test_single_canvas_round_trip_restores_relations(self):
        asset = config.ASSET_DIR / "output" / "roundtrip.bin"
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(b"roundtrip-asset" * 60)
        canvas = self._canvas("可回导的画布", "回导项目", "/assets/output/roundtrip.bin")
        full = canvas_store.load_canvas(canvas["id"])
        full["connections"] = [{"from": "a", "to": "b"}]
        full["logs"] = [{"url": "/assets/output/roundtrip.bin"}]
        canvas_store.save_canvas(full)

        res = client.get("/api/export/all?kind=h3&canvas_ids=" + canvas["id"])
        self.assertEqual(res.status_code, 200, res.text)
        imported = self._sync_import(res.content)
        self.assertEqual(imported.status_code, 200, imported.text)
        data = imported.json()
        self.assertEqual(data["scope"], "canvas")
        self.assertEqual(len(data["canvas_ids"]), 1)
        new_id = data["canvas_ids"][0]
        self.assertNotEqual(new_id, canvas["id"])
        restored = canvas_store.load_canvas(new_id)
        self.assertEqual(restored["connections"], full["connections"])
        self.assertEqual(restored["logs"], full["logs"])
        self.assertEqual(restored["nodes"], full["nodes"])
        self.assertEqual(restored.get("project"), "回导项目")
        self.assertEqual(asset.read_bytes(), b"roundtrip-asset" * 60)

    def test_asset_urls_scans_logs_and_absolute_local_urls(self):
        """资源不只在 nodes：logs 里的成片、本机绝对地址都要带走，外链不收。"""
        found = transfer.asset_urls({
            "nodes": [{"images": [{"url": "/assets/output/a.png"}]}],
            "logs": [{"url": "http://127.0.0.1:3200/assets/output/b.mp4"}],
            "cover": "https://example.com/outside.png",
            "note": "普通文本",
        })
        self.assertEqual(found, {"/assets/output/a.png", "/assets/output/b.mp4"})

    def test_status_advertises_canvas_transfer(self):
        res = client.get("/api/status")
        self.assertEqual(res.status_code, 200)
        self.assertIn("canvas-transfer", res.json()["features"])

    def test_export_unknown_project_is_404(self):
        self._canvas("只有乙", "乙项目")
        res = client.get("/api/export/all?kind=h3&project=" +
                         urllib.parse.quote("不存在的项目"))
        self.assertEqual(res.status_code, 404)

    def test_keep_restores_project_from_cross_repo_manifest(self):
        """完整版 libtvs-package 的项目包：画布没写 project 也能靠 manifest 恢复分组。"""
        package = self._package(
            {"format": "libtvs-package", "version": 1, "scope": "project",
             "project": "大闹天宫", "projects": ["大闹天宫"]},
            [self._bare_canvas("没有分组字段的旧画布")])
        res = self._sync_import(package)
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data["source_project"], "大闹天宫")
        self.assertEqual(data["scope"], "project")
        self.assertEqual(self._project_of(data["canvas_ids"][0]), "大闹天宫")

    def test_target_mode_forces_project(self):
        package = self._package(
            {"format": "storyboard-package", "version": 1, "scope": "project",
             "project": "原项目"},
            [self._bare_canvas("换到别的项目")])
        res = self._sync_import(package, project_mode="target", project="新项目")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["project_mode"], "target")
        self.assertEqual(self._project_of(res.json()["canvas_ids"][0]), "新项目")

    def test_clear_mode_drops_project(self):
        package = self._package(
            {"format": "storyboard-package", "version": 1, "scope": "project",
             "project": "原项目"},
            [{**self._bare_canvas("带分组"), "project": "原项目"}])
        res = self._sync_import(package, project_mode="clear")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self._project_of(res.json()["canvas_ids"][0]), "")

    def test_target_without_project_is_400(self):
        package = self._package({"format": "storyboard-package", "version": 1},
                                [self._bare_canvas("一台")])
        self.assertEqual(self._sync_import(package, project_mode="target").status_code, 400)
        res = client.post("/api/imports",
                          files={"files": ("pack.zip", package, "application/zip")},
                          data={"project_mode": "target"})
        self.assertEqual(res.status_code, 400)

    def test_imports_job_records_scope(self):
        package = self._package(
            {"format": "storyboard-package", "version": 1, "scope": "project",
             "project": "包内项目"},
            [self._bare_canvas("任务导入")])
        res = client.post("/api/imports",
                          files={"files": ("pack.zip", package, "application/zip")},
                          data={"project_mode": "target", "project": "新项目"})
        self.assertEqual(res.status_code, 200, res.text)
        job = res.json()["job"]
        self.assertEqual(job["project"], "新项目")
        self.assertEqual(job["project_mode"], "target")
        done = self._wait_job(job["id"])
        self.assertEqual(done["status"], "succeeded", done)
        self.assertEqual(done["source_project"], "包内项目")
        self.assertEqual(self._project_of(done["items"][0]["canvas_id"]), "新项目")

    def test_status_advertises_project_transfer(self):
        res = client.get("/api/status")
        self.assertEqual(res.status_code, 200)
        self.assertIn("project-transfer", res.json()["features"])

    def _libtv_package(self) -> bytes:
        """libtv 网页版「本地复刻」包：canvas.json + resources-manifest.json + resources/。

        实测「过来人」1.4GB 的包就是这个布局：老逻辑按 canvases/*.json 找，解完
        135 条一条都进不了库，任务还报「已完成」（0 画布 0 失败）。
        """
        canvas = {
            "id": "libtv-one", "title": "libtv 本地复刻", "kind": "h3",
            "project": "libtv项目",
            "nodes": [
                {"id": "a1", "type": "output", "images": [
                    {"url": "/assets/output/libtv_1/keep.mp3", "kind": "audio"}]},
                {"id": "v1", "type": "output", "images": [
                    {"url": "https://libtv-res.liblib.art/u/ext.mp4", "kind": "video"}],
                 "libtv": {"sourceUrl": "https://libtv-res.liblib.art/u/ext.mp4"}},
            ],
            "connections": [],
        }
        manifest = {"canvas_id": "libtv-one", "resources": [
            {"url": "/assets/output/libtv_1/keep.mp3",
             "file": "resources/keep.mp3", "size": 9},
            {"url": "https://libtv-res.liblib.art/u/ext.mp4",
             "file": "resources/ext.mp4", "size": 8},
            {"url": "https://libtv-res.liblib.art/u/only-remote.mp4",
             "file": "resources/only-remote.mp4", "size": 7},
        ]}
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("canvas.json", json.dumps(canvas, ensure_ascii=False))
            archive.writestr("resources-manifest.json",
                             json.dumps(manifest, ensure_ascii=False))
            archive.writestr("resources/keep.mp3", b"keep-audio")
            archive.writestr("resources/ext.mp4", b"ext-video")
            archive.writestr("resources/only-remote.mp4", b"remote!")
        return buffer.getvalue()

    def test_libtv_package_imports_canvas_and_rewrites_external_urls(self):
        package = self._libtv_package()
        res = self._sync_import(package)
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(len(data["canvas_ids"]), 1)
        self.assertNotEqual(data["canvas_ids"][0], "libtv-one")
        self.assertEqual(data["assets"], 3)
        # 本地 /assets 路径原样落盘，画布里的引用不改
        self.assertEqual((config.ASSET_DIR / "output" / "libtv_1" / "keep.mp3").read_bytes(),
                         b"keep-audio")
        saved = canvas_store.load_canvas(data["canvas_ids"][0])
        urls = [img["url"] for node in saved["nodes"] for img in node.get("images") or []]
        self.assertIn("/assets/output/libtv_1/keep.mp3", urls)
        # 外链改写成 libtv_ext 下的本地路径，且文件真的在
        exter = [u for u in urls if u != "/assets/output/libtv_1/keep.mp3"]
        self.assertEqual(len(exter), 1)
        self.assertTrue(exter[0].startswith("/assets/output/libtv_ext/"))
        self.assertEqual((config.ASSET_DIR / exter[0][len("/assets/"):]).read_bytes(),
                         b"ext-video")
        # 画布上的 libtv.sourceUrl 一起换成新路径：否则还得连 libtv 才有图
        video = [node for node in saved["nodes"] if node.get("id") == "v1"][0]
        self.assertEqual(video["libtv"]["sourceUrl"], exter[0])
        # 项目归属沿用画布自带的 project
        self.assertEqual(self._project_of(data["canvas_ids"][0]), "libtv项目")

    def test_unknown_package_layout_fails_instead_of_silent_success(self):
        """一条画布都没进库不许报 succeeded：老逻辑会变成「已完成 · 0 画布」。"""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("something/readme.txt", "no canvas here")
        res = client.post("/api/imports",
                          files={"files": ("pack.zip", buffer.getvalue(), "application/zip")})
        self.assertEqual(res.status_code, 200, res.text)
        job = self._wait_job(res.json()["job"]["id"])
        self.assertEqual(job["status"], "failed", job)
        self.assertEqual(job["imported"], 0)
        self.assertIn("canvas.json", job["error"])

    def test_json_import_scope(self):
        res = client.post("/api/imports",
                          files={"files": ("a.json",
                                           json.dumps(self._bare_canvas("裸画布")).encode(),
                                           "application/json")},
                          data={"project_mode": "target", "project": "JSON项目"})
        self.assertEqual(res.status_code, 200, res.text)
        job = self._wait_job(res.json()["job"]["id"])
        self.assertEqual(job["status"], "succeeded", job)
        self.assertEqual(self._project_of(job["items"][0]["canvas_id"]), "JSON项目")


class UploadAndMediaTests(Base):
    def test_upload_then_serve_and_preview(self):
        res = client.post("/api/upload",
                          files={"files": ("参考图.png", png_bytes(40, 30), "image/png")})
        self.assertEqual(res.status_code, 200, res.text)
        info = res.json()["files"][0]
        self.assertEqual(info["kind"], "image")
        # 生成通道开着时上传会转投 ComfyUI：comfy_name 是 ComfyUI 侧文件名
        self.assertTrue(info["comfy_ready"])
        self.assertEqual(info["comfy_name"], info["filename"])

        view = client.get("/api/view", params={"filename": info["comfy_name"], "type": "input"})
        self.assertEqual(view.status_code, 200)
        self.assertEqual(view.headers["content-type"], "image/png")

        asset = client.get(info["url"])
        self.assertEqual(asset.status_code, 200)

        size = client.get("/api/media-size", params={"url": info["url"]}).json()
        self.assertEqual((size["width"], size["height"]), (40, 30))

        preview = client.get("/api/media-preview", params={"url": info["url"], "w": 32})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.headers["content-type"], "image/webp")

    def test_range_request(self):
        info = client.post("/api/upload",
                           files={"files": ("v.mp4", b"0123456789", "video/mp4")}).json()["files"][0]
        res = client.get(info["url"], headers={"Range": "bytes=2-5"})
        self.assertEqual(res.status_code, 206)
        self.assertEqual(res.content, b"2345")
        self.assertEqual(res.headers["content-range"], "bytes 2-5/10")

    def test_missing_media(self):
        self.assertEqual(client.get("/assets/input/none.png").status_code, 404)
        self.assertEqual(client.get("/api/view", params={"filename": "none.png"}).status_code, 404)
        self.assertEqual(client.get("/api/media-size",
                                    params={"url": "/assets/input/none.png"}).status_code, 404)

    def test_upload_empty_is_400(self):
        self.assertEqual(client.post("/api/upload").status_code, 400)


class ImportJobTests(Base):
    def wait_job(self, job_id: str, timeout: float = 5.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = client.get(f"/api/imports/{job_id}").json()["job"]
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(0.05)
        self.fail("导入任务超时")

    def test_import_json_job(self):
        canvas = self.make_canvas("待导入")
        payload = client.get(f"/api/canvases/{canvas['id']}/export").json()
        res = client.post("/api/imports", files={
            "files": ("one.json", json.dumps(payload).encode("utf-8"), "application/json"),
        })
        self.assertEqual(res.status_code, 200, res.text)
        job = self.wait_job(res.json()["job"]["id"])
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(job["imported"], 1)
        self.assertEqual(job["items"][0]["title"], "待导入")

        listed = client.get("/api/imports?limit=5").json()["jobs"]
        self.assertTrue(any(item["id"] == job["id"] for item in listed))
        self.assertEqual(client.delete(f"/api/imports/{job['id']}").status_code, 200)

    def test_import_package_job(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("canvases/a.json", json.dumps({
                "id": "from-zip", "title": "包内画布", "kind": "h3",
                "nodes": [], "connections": [],
            }))
            archive.writestr("manifest.json", json.dumps({"format": "storyboard-package", "version": 1}))
        res = client.post("/api/imports",
                          files={"files": ("pack.zip", buffer.getvalue(), "application/zip")})
        self.assertEqual(res.status_code, 200, res.text)
        job = self.wait_job(res.json()["job"]["id"])
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(job["imported"], 1)

    def test_import_rejects_unknown_type(self):
        res = client.post("/api/imports", files={"files": ("a.txt", b"x", "text/plain")})
        self.assertEqual(res.status_code, 400)

    def test_missing_job_is_404(self):
        self.assertEqual(client.get("/api/imports/nope").status_code, 404)


class MiscTests(Base):
    def test_edition_reports_generation(self):
        info = client.get("/api/edition").json()
        self.assertEqual(info["edition"], "simple")
        self.assertTrue(info["generation"])

    def test_remaining_gaps_are_honest(self):
        # 生成通道已实装：空请求是 400，不是 501
        self.assertEqual(client.post("/api/canvas-comfy-tasks", json={}).status_code, 400)
        # 资产库是「手动保存」范围内的功能：没有 url 是 400，而不是 501
        self.assertEqual(client.post("/api/hooks/capture", json={}).status_code, 400)
        # 提示词改写已接已配置的 AI 助手：空请求是 400（任务/正文都不能空），
        # 任务详情仍保持 404，不能被多余的装饰器意外叠到 /api/status 上
        self.assertEqual(client.post("/api/prompt-tasks", json={}).status_code, 400)
        self.assertEqual(client.get("/api/prompt-tasks/nope").status_code, 404)
        self.assertEqual(client.get("/api/providers").json(), {"providers": []})
        self.assertTrue(client.get("/api/workflows").json()["workflows"])
        # AI 助手已实装（配置 + 绑定 + 会话 + 对话）：state 返回空配置而不是 404，
        # 聊天缺字段是 400，不再是 501
        state = client.get("/api/agents/state", params={"canvas_id": "c1"}).json()
        self.assertEqual(state["agents"], [])
        self.assertEqual(state["messages"], [])
        self.assertIn("node.move", state["tools"])  # 13 个画布工具的 read/write/delete 分组
        self.assertEqual(client.post("/api/agents/chat", json={}).status_code, 400)

    def test_generated_model_placeholders_require_mapping(self):
        """批量新增模型走 SIMPLE_MODEL_MAP；漏配要在提交前拦住，不等到 ComfyUI。"""
        from unittest import mock

        from app import workflow_models

        placeholder = "model-new-vae.safetensors"
        real = "models/vae/new-real.safetensors"
        self.assertTrue(workflow_models.is_placeholder(placeholder))
        self.assertFalse(workflow_models.is_placeholder(real))
        payload = {placeholder: real}
        with mock.patch.dict(os.environ,
                             {"SIMPLE_MODEL_MAP": json.dumps(payload)}, clear=False):
            mapping = workflow_models.mapping()
            workflow = {"1": {"inputs": {"vae_name": placeholder}}}
            self.assertEqual(mapping[placeholder], real)
            self.assertEqual(workflow_models.unresolved(workflow), [])
            localized = workflow_models.localize(workflow)
            self.assertEqual(localized["1"]["inputs"]["vae_name"], real)

        # 不带 mapping() 表时也要能发现 model-* 占位符漏配
        self.assertEqual(workflow_models.unresolved(workflow), [placeholder])

    def test_local_tool_agent_providers(self):
        """本地工具 provider 只用固定 Codex CLI，不许前端传任意可执行程序。"""
        import tempfile
        from unittest import mock

        from app.agent_providers import kind_of as provider_kind_of, local_tools

        self.assertEqual(provider_kind_of({"type": "codex-cli"}), "codex_cli")
        self.assertEqual(provider_kind_of({"type": "workbuddy"}), "workbuddy")
        self.assertEqual(provider_kind_of({"type": "openai-http"}), "openai_http")

        with tempfile.TemporaryDirectory(prefix="codex_agent_") as tmp:
            agent = {"type": "codex-cli", "base_url": tmp,
                     "capabilities": {"read": True, "write": False, "delete": False}}
            with mock.patch.object(local_tools, "_codex_exe", return_value="codex"):
                readonly = local_tools.codex_command(agent, "检查画布")
                agent["capabilities"]["write"] = True
                writeable = local_tools.codex_command(agent, "修改提示词", "glm-5.3")
            self.assertIn("--sandbox", readonly)
            self.assertEqual(readonly[readonly.index("--sandbox") + 1], "read-only")
            self.assertIn("--ephemeral", readonly)
            self.assertEqual(writeable[writeable.index("--sandbox") + 1], "workspace-write")
            self.assertIn("glm-5.3", writeable)
            self.assertIn("修改提示词", writeable[-1])
            # 运行时 cwd 可以是用户配置的绝对路径；服务端源码本身不许写死盘符。
            source = Path(ROOT / "app/agent_providers/local_tools.py").read_text(encoding="utf-8")
            self.assertNotRegex(source, r"[A-Za-z]:\\\\")

    def test_mcp_bridge_and_skill_contract(self):
        """MCP / Skill 是产品基础能力：官方 SDK、无构建链，工具契约必须锁住。"""
        import importlib.util

        path = ROOT / "scripts/listening_bridge.py"
        spec = importlib.util.spec_from_file_location("listening_bridge", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        names = [row["name"] for row in mod.TOOLS]
        self.assertEqual(len(names), len(set(names)))
        expected = {"listening_status", "canvases_list", "canvas_get", "canvas_create",
                    "node_add", "node_connect", "node_patch", "assets_search",
                    "models_list", "generation_submit", "task_get", "task_list",
                    "task_cancel"}
        # app/ 已在 sys.path 时（其它测试先加载过真桥）live_tools 导入成功，
        # TOOLS 会并入实况工具——扩展名必须能在 live_spec.NAMES 里对上号，
        # 出现名单之外的才是真契约破坏。
        extra = set(names) - expected
        if extra:
            from app import live_spec
            self.assertTrue(extra <= set(live_spec.NAMES),
                            "工具表出现名单外的扩展：%s" % (extra - set(live_spec.NAMES)))
        self.assertTrue(expected <= set(names), "核心工具缺失：%s" % (expected - set(names)))
        for row in mod.TOOLS:
            if row["name"] in extra:
                continue    # 实况工具没有 handler 条目（call_tool 走 _live.mcp_call）
            self.assertEqual(row["inputSchema"].get("type"), "object")
            self.assertEqual(row["inputSchema"].get("additionalProperties"), False)
            self.assertTrue(callable(mod.TOOL_HANDLERS[row["name"]]))
            for required in row["inputSchema"]["required"]:
                self.assertIn(required, row["inputSchema"]["properties"])
        listed = next(row for row in mod.TOOLS if row["name"] == "canvases_list")
        self.assertNotIn("limit", listed["inputSchema"]["required"])
        patched = next(row for row in mod.TOOLS if row["name"] == "node_patch")
        patch_schema = patched["inputSchema"]["properties"]["patch"]
        self.assertIn("x", patch_schema["properties"])
        self.assertIn("y", patch_schema["properties"])
        self.assertFalse(patch_schema["additionalProperties"])

        unknown = mod.call_tool("not_a_tool", {})
        self.assertTrue(unknown["isError"])

        skill = (ROOT / "examples/skills/canvas-ops/SKILL.md").read_text(encoding="utf-8")
        continuation = (ROOT / "examples/skills/canvas-ops/CONTINUATION.md").read_text(encoding="utf-8")
        self.assertIn("node_patch", skill)
        self.assertIn("listening_bridge.py", skill)
        self.assertIn("task_cancel", skill)
        self.assertIn("node_patch", continuation)
        self.assertIn("nodes_layout", continuation)
        source = path.read_text(encoding="utf-8")
        mcp_path = ROOT / "scripts/listening_mcp.py"
        mcp_source = mcp_path.read_text(encoding="utf-8")
        self.assertNotIn("import httpx", source)
        self.assertNotIn("import fastapi", source)
        self.assertNotIn("shutil.rmtree", source)
        self.assertIn("from listening_mcp import run", source)
        self.assertIn("from mcp.server import Server", mcp_source)
        self.assertIn("stdio_server", mcp_source)
        self.assertIn("types.Tool(**row)", mcp_source)
        self.assertLessEqual(len(source.splitlines()), 400)
        self.assertLessEqual(len(mcp_source.splitlines()), 400)

    def test_clipboard_roundtrip(self):
        node = {"id": "n1", "type": "prompt", "prompt": "复制我"}
        res = client.put("/api/clipboard", json={"nodes": [node], "at": 1, "from": "test"})
        self.assertEqual(res.status_code, 200, res.text)
        data = client.get("/api/clipboard").json()["clipboard"]
        self.assertEqual(data["nodes"][0]["prompt"], "复制我")
        self.assertEqual(client.put("/api/clipboard", json={"nodes": []}).status_code, 400)

    def test_status(self):
        data = client.get("/api/status").json()
        self.assertEqual(data["edition"], "simple")
        self.assertIn("canvas_count", data)
        self.assertIn("data_dir", data)

    def test_projects_grouping(self):
        canvas = self.make_canvas("分组画布")
        client.post(f"/api/canvases/{canvas['id']}/meta", json={"project": "组A"})
        projects = client.get("/api/projects").json()["projects"]
        self.assertTrue(any(item["name"] == "组A" for item in projects))


class AssetLibraryTests(Base):
    """资产库：只收手动保存的素材，没有扫描与自动同步。"""

    def upload(self, name: str = "asset.png", width: int = 8) -> dict:
        res = client.post("/api/upload",
                          files={"files": (name, png_bytes(width=width), "image/png")})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["files"][0]

    def capture(self, url: str = "", **extra) -> dict:
        payload = dict(extra)
        if url:
            payload["url"] = url
        res = client.post("/api/hooks/capture", json=payload)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["asset"]

    def test_upload_does_not_auto_register(self):
        item = self.upload()
        self.assertEqual(client.get("/api/assets").json()["total"], 0)
        self.assertEqual(client.get("/api/status").json()["library_count"], 0)
        self.assertTrue(item["url"].startswith("/assets/input/"))

    def test_capture_is_idempotent(self):
        item = self.upload("capture.png")
        first = self.capture(item["url"], name="参考脸", prompt="宋朝女子")
        second = self.capture(item["url"], tags=["人物"])
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(client.get("/api/assets").json()["total"], 1)
        self.assertEqual(client.get("/api/assets/facets").json()["total"], 1)

    def test_edit_and_filter_by_tag_tree(self):
        item = self.upload("tag.png")
        asset = self.capture(item["url"], name="旧名")
        res = client.patch(f"/api/assets/{asset['id']}", json={
            "name": "新名", "category": "人物", "tags": ["人物/美女/宋朝"],
            "prompt": "红衣", "favorite": True,
        })
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["asset"]["name"], "新名")
        self.assertEqual(client.get("/api/assets?tag=人物").json()["total"], 1)
        self.assertEqual(client.get("/api/assets?tag=人物/美女").json()["total"], 1)
        self.assertEqual(client.get("/api/assets?tag=场景").json()["total"], 0)
        self.assertEqual(client.get("/api/assets?favorite=true").json()["total"], 1)
        self.assertEqual(client.get("/api/assets?prompt=true").json()["total"], 1)
        facets = client.get("/api/assets/facets").json()
        self.assertEqual(facets["by_kind"]["image"], 1)
        self.assertEqual(facets["categories"][0]["count"], 1)

    def test_trash_restore_and_usage(self):
        item = self.upload("trash.png")
        asset = self.capture(item["url"], name="待删素材")
        canvas = self.make_canvas("引用画布")
        client.put(f"/api/canvases/{canvas['id']}", json={
            "nodes": [{"id": "n1", "type": "output", "images": [{"url": asset["url"]}]}],
            "connections": [],
        })
        detail = client.get(f"/api/assets/{asset['id']}").json()["asset"]
        self.assertEqual(detail["usage"][0]["canvas_id"], canvas["id"])

        self.assertEqual(client.delete(f"/api/assets/{asset['id']}").status_code, 200)
        self.assertEqual(client.get("/api/assets").json()["total"], 0)
        self.assertEqual(client.get("/api/assets?trash=true").json()["total"], 1)
        self.assertTrue(Path(asset["path"]).is_file())          # 软删不动文件

        self.assertEqual(client.post(f"/api/assets/{asset['id']}/restore").status_code, 200)
        self.assertEqual(client.get("/api/assets").json()["total"], 1)

        # 仍被画布引用：purge 先 409，force 之后才真删
        self.assertEqual(client.delete(f"/api/assets/{asset['id']}?purge=1").status_code, 409)
        res = client.delete(f"/api/assets/{asset['id']}?purge=1&force=1")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertFalse(Path(asset["path"]).exists())
        self.assertEqual(client.get(f"/api/assets/{asset['id']}").status_code, 404)

    def test_external_file_is_copied_into_library(self):
        source = TEMP_ROOT / "outside" / "external.png"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(png_bytes())
        asset = self.capture(path=str(source), name="库外素材")
        self.assertTrue(asset["url"].startswith("/assets/output/_library/"))
        self.assertTrue(Path(asset["path"]).is_file())
        self.assertTrue(Path(asset["path"]).is_relative_to(config.OUTPUT_DIR))
        self.assertEqual(client.get(asset["url"]).status_code, 200)

    def test_batch_trash_and_empty(self):
        ids = []
        for index in range(2):
            # 内容必须不同：同 sha1 的重复文件只保留一条（这是「资源较精」的去重）
            item = self.upload(f"batch{index}.png", width=8 + index)
            ids.append(self.capture(item["url"])["id"])
        res = client.post("/api/assets/batch", json={"ids": ids, "action": "trash"})
        self.assertEqual(res.json()["done"], 2)
        self.assertEqual(client.get("/api/assets?trash=true").json()["total"], 2)
        res = client.post("/api/assets/trash/empty", json={})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["done"], 2)
        self.assertEqual(client.get("/api/assets").json()["total"], 0)

    def test_capture_rejects_bad_input(self):
        # 解析不到磁盘文件的 url：400（说不清是哪种失败，别假装 404）
        self.assertEqual(
            client.post("/api/hooks/capture", json={"url": "/assets/input/none.png"}).status_code, 400)
        self.assertEqual(
            client.post("/api/hooks/capture",
                        json={"url": "https://example.com/a.png"}).status_code, 400)
        # 明确给了 path 但文件不存在：404
        missing = TEMP_ROOT / "outside" / "missing.png"
        self.assertEqual(
            client.post("/api/hooks/capture", json={"path": str(missing)}).status_code, 404)
        self.assertEqual(client.get("/api/assets/nope").status_code, 404)


class GenCatalogTests(Base):
    """目录与契约：模型条目必须指向真实模板，能力位来自契约而不是猜。"""

    def test_providers_and_models(self):
        """provider 只剩本地 ComfyUI；目录 = 上传夹具 + 随仓库分发的内置模板。"""
        providers = client.get("/api/gen/providers").json()
        ids = [row["id"] for row in providers["providers"]]
        self.assertEqual(ids, ["comfy-local"])
        self.assertTrue(providers["generation"])

        models = client.get("/api/gen/models").json()["models"]
        ids = {row["id"] for row in models}
        self.assertTrue({FX_IMAGE, FX_EDIT, FX_VIDEO, FX_AUDIO} <= ids, ids)
        by_kind = {}
        for row in models:
            by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + 1
        # 内置清单（workflows/_spec/builtin_apps.json）会自带条目，所以不锁总数：
        # 只锁「每类不少于夹具数」，分类正确性由下面按 id 的断言负责。
        # 内置清单自带条目（视频类现在有 H3 五套 + 公开权重的 Wan2.2 备选），
        # 所以只能断言「不少于夹具数」，不能锁死 1——分类正确性由下面按 id 的断言负责。
        self.assertGreaterEqual(by_kind.get("video-generic"), 1)
        self.assertGreaterEqual(by_kind.get("image"), 3)
        self.assertGreaterEqual(by_kind.get("audio"), 1)
        by_id = {row["id"]: row for row in models}
        for mid in (FX_IMAGE, FX_IMAGE2, FX_EDIT):
            self.assertEqual(by_id[mid]["kind"], "image", mid)
        self.assertEqual(by_id[FX_VIDEO]["kind"], "video-generic")
        self.assertEqual(by_id[FX_AUDIO]["kind"], "audio")
        for row in models:
            workflow = row.get("workflow")
            if workflow:
                self.assertTrue((config.WORKFLOW_DIR / workflow).is_file(), workflow)

    def test_kind_accepts_coarse_alias(self):
        """`kind=video` 要能拿到 video-h3 / video-generic。

        外部 agent 与 MCP 客户端说的是粗粒度分类（「视频模型」），而目录里的
        kind 是细分值；精确匹配会让 `kind=video` 返回 0 条（2026-11-25 MCP 实测），
        调用方只能靠猜细分值才能选中模型。

        反过来 `kind=image` / `kind=video-h3` 必须仍然是**精确语义**：画布启动的
        `/api/canvas/resources/ui` 用 `models(kind="image")` 取画幅枚举，把 upscale
        这类 capability=image 的模板并进来，会让档位跟着变。
        """
        rows = gen_catalog.models(kind="video")
        self.assertTrue(rows, "kind=video 不该是空")
        self.assertTrue({row["kind"] for row in rows} <= {"video-h3", "video-generic"})
        self.assertEqual(len(rows), len(gen_catalog.models(kind="video-h3"))
                         + len(gen_catalog.models(kind="video-generic")))

        images = gen_catalog.models(kind="image")
        upscale = gen_catalog.models(kind="upscale")
        self.assertTrue(images)
        self.assertTrue(all(row["kind"] == "image" for row in images))
        self.assertFalse({row["id"] for row in upscale} & {row["id"] for row in images})

    def test_models_cache_keeps_callers_isolated(self):
        """目录缓存对调用方不可见：拿到的是副本，改它不许污染下一次调用。

        缓存命中时返回深拷贝是刻意的 —— gen_api / workflow_registry 历来会随手改
        自己拿到的那一行（补字段、改默认值）。共享同一批 dict 会让「改一个模型」
        变成「这个进程里所有模型都变了」，而且只在缓存生效后才出现，极难查。
        """
        first = gen_catalog.models()
        self.assertTrue(first, "目录不该是空的")
        first[0]["label"] = "被调用方改过的标签"
        first[0].setdefault("request", {})["__cache_probe__"] = 1

        second = gen_catalog.models()
        self.assertNotEqual(second[0].get("label"), "被调用方改过的标签")
        self.assertNotIn("__cache_probe__", second[0].get("request") or {})

    def test_uploaded_capabilities_and_details(self):
        """上传条目的能力来自契约：参考槽上限、可调参数、默认标记。"""
        rows = client.get("/api/gen/models?kind=video-generic&detail=true").json()["models"]
        by_id = {row["id"]: row for row in rows}
        self.assertIn(FX_VIDEO, by_id)
        detail = by_id[FX_VIDEO]["capabilities"]
        self.assertEqual(detail["limits"], {"image": 2})
        self.assertIn("prompt", detail["exposed"])

    def test_workflows_and_spec(self):
        bundle = client.get("/api/workflows").json()
        names = [item["name"] for item in bundle["workflows"]]
        self.assertIn("imported/fx-image.json", names)
        spec = client.get("/api/workflows/imported/fx-image.json/spec").json()
        self.assertEqual(spec["spec_version"], 2)
        self.assertTrue(spec["params"])
        one = client.get("/api/workflows/imported/fx-image.json").json()
        self.assertIn("20", one["workflow"])
        # 非法名字挡住（不要用 .. 做用例：客户端可能先规范化路径，测不到服务端）
        self.assertEqual(client.get("/api/workflows/nope!.json").status_code, 400)

    def test_unknown_model_is_400(self):
        res = client.post("/api/gen/tasks", json={"model_id": "nope/none", "prompt": "x"})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("未知", res.json()["detail"])


class BuiltinCoverOverlayTests(unittest.TestCase):
    """内置只读模型自定义效果示例：只写覆盖层，不碰随版本分发的只读清单。

    2026-11-23 用户截图：模型应用页跑出图后点「设为效果示例」，PATCH 到内置模型
    被当成「改参数」拒绝，报红字像任务失败。现在只开放 cover，写进 data 覆盖层。
    """

    MID = "builtin/qwen21-turbo-t2i"

    def setUp(self) -> None:
        from app import config
        config.ensure_dirs()
        self.path = Path(config.GEN_CATALOG_FILE)
        self.original = self.path.read_bytes() if self.path.is_file() else None

    def tearDown(self) -> None:
        from app import gen_catalog
        if self.original is None:
            self.path.unlink(missing_ok=True)
        else:
            self.path.write_bytes(self.original)
        gen_catalog.invalidate()

    def _row(self):
        from app import gen_catalog
        return next(r for r in gen_catalog.models(include_hidden=True)
                    if r.get("id") == self.MID)

    def _overlay(self):
        return [r for r in json.loads(self.path.read_text(encoding="utf-8"))["models"]
                if r.get("id") == self.MID]

    def test_set_cover_writes_overlay_only_and_reads_back(self):
        from app import workflow_import
        out = workflow_import.update_model(self.MID, {"cover": "/assets/output/demo.png"})
        self.assertEqual(out["cover"], "/assets/output/demo.png")
        self.assertEqual(self._row()["cover"], "/assets/output/demo.png")
        # 覆盖行只有 id + cover，其余字段仍来自只读清单
        overlay = self._overlay()
        self.assertEqual(len(overlay), 1)
        self.assertEqual(set(overlay[0]), {"id", "cover"})
        self.assertEqual(self._row()["label"], "Qwen2.1 Turbo 九步｜生图")
        self.assertEqual(self._row()["source_kind"], "builtin")

    def test_second_set_and_clear_leave_no_overlay_row(self):
        from app import workflow_import
        workflow_import.update_model(self.MID, {"cover": "/assets/output/a.png"})
        workflow_import.update_model(self.MID, {"cover": "/assets/output/b.png"})
        self.assertEqual(self._row()["cover"], "/assets/output/b.png")
        workflow_import.update_model(self.MID, {"cover": ""})
        self.assertFalse(self._row().get("cover"))
        self.assertEqual(self._overlay(), [])

    def test_rename_disable_defaults_are_refused(self):
        from app import workflow_import
        for bad in ({"label": "改名"}, {"enabled": False},
                    {"defaults": {"seed": 1}}, {"cover": "/assets/output/a.png", "label": "x"}):
            with self.subTest(bad=bad), self.assertRaises(workflow_import.ImportFailure) as ctx:
                workflow_import.update_model(self.MID, bad)
            self.assertIn("只读模型", str(ctx.exception))
            self.assertIn("效果示例", str(ctx.exception))

    def test_external_cover_url_is_refused(self):
        from app import workflow_import
        with self.assertRaises(workflow_import.ImportFailure) as ctx:
            workflow_import.update_model(self.MID, {"cover": "https://evil.test/x.png"})
        self.assertIn("/assets/", str(ctx.exception))
        self.assertEqual(self._overlay(), [])

    def test_remove_builtin_still_refused_after_cover_set(self):
        from app import workflow_import
        workflow_import.update_model(self.MID, {"cover": "/assets/output/a.png"})
        with self.assertRaises(workflow_import.ImportFailure) as ctx:
            workflow_import.remove(self.MID)
        self.assertIn("只读模型", str(ctx.exception))
        # 封面覆盖行没被误删（remove 不该把用户数据清掉）
        self.assertEqual(len(self._overlay()), 1)

    def test_overlay_survives_builtin_spec_refresh(self):
        from app import gen_catalog, workflow_builtin, workflow_import
        workflow_import.update_model(self.MID, {"cover": "/assets/output/keep.png"})
        # 模拟升级：新版本清单把 label 改了、且不再自带 cover。
        # 覆盖层的 cover 必须还在（用户数据不丢），label 则跟新清单走。
        upgraded = []
        for item in workflow_builtin.apps():
            row = dict(item)
            if row.get("id") == self.MID:
                row["label"] = "升级后的新名字"
                row.pop("cover", None)
            upgraded.append(row)
        with mock.patch.object(workflow_builtin, "apps", return_value=upgraded):
            gen_catalog.invalidate()
            row = self._row()
        self.assertEqual(row["label"], "升级后的新名字")
        self.assertEqual(row["cover"], "/assets/output/keep.png")


class ReimportAfterRemovalTests(unittest.TestCase):
    """撤下模型后再导入同名工作流：孤儿文件不该当成「已有同名模型」。

    2026-11-28 现场：删掉「Krea2 高清生图」再导同一份，提示还是「已经有一个同名模型」。
    实际撞的是 `remove()` 默认保留的 `imported/<slug>.json` —— 目录里已经没人登记它了。
    引导模式又没有「覆盖同名模型」勾选框，等于「删过一次就再也导不进来」。
    """

    TITLE = "重导测试用例"

    WF = {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": "fake.safetensors", "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": "fake.safetensors", "type": "stable_diffusion"}},
        "20": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "a cat"}},
        "3": {"class_type": "EmptyLatentImage",
              "inputs": {"width": 512, "height": 288, "batch_size": 1}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": ["20", 0]}},
        "4": {"class_type": "KSampler",
              "inputs": {"seed": 7, "steps": 8, "cfg": 6.5, "sampler_name": "euler",
                         "scheduler": "normal", "denoise": 1.0, "model": ["1", 0],
                         "positive": ["5", 0], "negative": ["5", 0],
                         "latent_image": ["3", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["4", 0], "filename_prefix": "t"}},
    }

    def setUp(self) -> None:
        from app import workflow_import
        self.wi = workflow_import
        self.slug = workflow_import.slug_of(self.TITLE)
        self.wf = Path(workflow_import.IMPORT_DIR) / f"{self.slug}.json"
        self.cfg = Path(workflow_import.IMPORT_DIR) / f"{self.slug}.config.json"
        self.catalog = Path(config.GEN_CATALOG_FILE)
        self.original = self.catalog.read_bytes() if self.catalog.is_file() else None
        for path in (self.wf, self.cfg):
            path.unlink(missing_ok=True)

    def tearDown(self) -> None:
        for path in (self.wf, self.cfg):
            path.unlink(missing_ok=True)
        for path in Path(self.wi.TRASH_DIR).glob(f"{self.slug}.*"):
            path.unlink(missing_ok=True)
        if self.original is None:
            self.catalog.unlink(missing_ok=True)
        else:
            self.catalog.write_bytes(self.original)
        gen_catalog.invalidate()

    def _import(self, **kw):
        return self.wi.import_workflow(self.WF, title=self.TITLE, **kw)

    def test_orphan_file_does_not_block_reimport(self):
        """文件还在、目录里没人认领 → 直接覆盖，并把旧文件挪进 .trash。"""
        self.wf.write_text('{"leftover": true}', encoding="utf-8")
        out = self._import()
        self.assertEqual(out["workflow"], f"imported/{self.slug}.json")
        self.assertIn('"SaveImage"', self.wf.read_text(encoding="utf-8"))
        self.assertTrue(list(Path(self.wi.TRASH_DIR).glob(f"{self.slug}.*")),
                        "旧文件应挪进 .trash（R2：不真删）")

    def test_file_owned_by_other_model_still_refused(self):
        """真被另一个模型用着才算冲突，并且要把那个模型说出来。"""
        self.wf.write_text("{}", encoding="utf-8")
        data = json.loads(self.catalog.read_text(encoding="utf-8"))
        data.setdefault("models", []).append(
            {"id": "custom/other-owner", "label": "别的模型", "provider": "comfy-local",
             "workflow": f"imported/{self.slug}.json"})
        self.catalog.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        gen_catalog.invalidate()
        with self.assertRaises(self.wi.ImportFailure) as ctx:
            self._import()
        self.assertIn("custom/other-owner", str(ctx.exception))

    def test_preview_separates_leftover_from_conflict(self):
        """预览侧同一把尺子：孤儿报 leftover，被占用才报 conflict。"""
        self.wf.write_text("{}", encoding="utf-8")
        model_id = self.wi.MODEL_PREFIX + self.wi.ascii_slug(self.TITLE)
        out = self.wi._existing(model_id, self.slug)
        self.assertTrue(out["leftover_file"])
        self.assertFalse(out["conflict"])
        data = json.loads(self.catalog.read_text(encoding="utf-8")) if self.catalog.is_file() \
            else {"models": []}
        data.setdefault("models", []).append(
            {"id": "custom/other-owner", "workflow": f"imported/{self.slug}.json"})
        self.catalog.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        out = self.wi._existing(model_id, self.slug)
        self.assertEqual(out["file_owner"], "custom/other-owner")
        self.assertTrue(out["conflict"])
        self.assertFalse(out["leftover_file"])


class ParamStudioTests(Base):
    """参数面板设计器：变量三态、配额降级、契约编译、面板分组。"""

    def setUp(self) -> None:
        super().setUp()
        from app import param_studio

        self.studio = param_studio
        self.doc = {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["9", 0], "text": "正向"},
                  "_meta": {"title": "正向提示词"}},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["9", 0], "text": "负向"},
                  "_meta": {"title": "负向提示词"}},
            "3": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
            "4": {"class_type": "KSampler",
                  "inputs": {"seed": 42, "steps": 20, "cfg": 7.5, "denoise": 1.0,
                             "sampler_name": "euler", "scheduler": "normal",
                             "model": ["8", 0], "positive": ["1", 0], "negative": ["2", 0],
                             "latent_image": ["3", 0]}},
            "5": {"class_type": "VAEDecode", "inputs": {"samples": ["4", 0], "vae": ["9", 2]}},
            "6": {"class_type": "SaveImage", "inputs": {"images": ["5", 0], "filename_prefix": "x"}},
            "8": {"class_type": "UNETLoader",
                  "inputs": {"unet_name": "base.safetensors", "weight_dtype": "default"}},
            "9": {"class_type": "CLIPLoader",
                  "inputs": {"clip_name": "t5.safetensors", "type": "wan", "device": "default"}},
        }
        self.meta = {"title": "设计器单元测试", "workflow": "", "source": "测试"}

    def design_from(self, cat, **overrides):
        design = {"fields": {
            field["id"]: {"mode": field["mode"], "var": field["var"],
                          "custom": field["custom"], "label": field["label"],
                          "group": field["group"]}
            for field in cat["fields"] if not field["wired"]}}
        design["fields"].update(overrides)
        return design

    def test_catalog_lists_every_input_and_marks_wiring(self):
        cat = self.studio.catalog(self.doc, self.meta)
        self.assertEqual(cat["schema"], "workflow-param-panel/v1")
        self.assertEqual(len(cat["nodes"]), 8)
        # 正负向是同一类节点，靠采样器连线分出来，不能都叫 prompt
        by_id = {field["id"]: field for field in cat["fields"]}
        self.assertEqual(by_id["1.text"]["var"], "prompt")
        self.assertEqual(by_id["2.text"]["var"], "negative_prompt")
        self.assertEqual(by_id["4.seed"]["mode"], "open")
        self.assertEqual(by_id["4.sampler_name"]["mode"], "fixed")
        # 连线输入只画线，不进变量表
        self.assertTrue(by_id["4.model"]["wired"])
        self.assertGreaterEqual(cat["stats"]["wired"], 6)
        self.assertGreaterEqual(len(cat["links"]), 6)
        self.assertEqual(cat["writable"], False)
        self.assertIn("note", cat)

    def test_compile_fixed_custom_and_quota(self):
        cat = self.studio.catalog(self.doc, self.meta)
        design = self.design_from(
            cat,
            **{"4.seed": {"mode": "fixed", "value": 123456, "reason": "统一封面种子"},
               "4.denoise": {"mode": "open", "var": "", "custom": True,
                             "label": "重绘幅度", "group": "sampling",
                             "min": 0.1, "max": 1.0, "step": 0.05},
               "4.cfg": {"mode": "open", "var": "", "custom": True,
                         "label": "引导强度", "group": "sampling"},
               "4.steps": {"mode": "open", "var": "", "custom": True,
                           "label": "步数", "group": "sampling"}})
        cfg, notes, warns = self.studio.compile_design(self.doc, self.meta, design)
        seed = [item for item in cfg["locked"] if item["input"] == "seed"][0]
        self.assertEqual(seed["value"], 123456)
        self.assertEqual(seed["reason"], "统一封面种子")
        denoise = [item for item in cfg["custom"] if item["input"] == "denoise"][0]
        self.assertEqual(denoise["id"], "c_denoise")
        self.assertEqual((denoise["min"], denoise["max"]), (0.1, 1.0))
        # 配额 2：第三个自定义降级成固定，并说明原因
        self.assertEqual(len(cfg["custom"]), 2)
        self.assertTrue(any(item["input"] == "steps" for item in cfg["locked"]), cfg["locked"])
        self.assertTrue(any("配额" in line for line in warns), warns)
        self.assertTrue(any("开放" in line for line in notes), notes)
        # 编译产物必须能过正式契约解析
        from app import workflow_spec

        spec = workflow_spec.parse(cfg)
        self.assertIn("prompt", spec["entries"])
        self.assertIn(("4", "seed"), {(item["node"], item["input"])
                                      for item in spec["locked"]})

    def test_panel_groups_and_fixed_list(self):
        cat = self.studio.catalog(self.doc, self.meta)
        design = self.design_from(
            cat, **{"4.seed": {"mode": "fixed", "value": 7, "reason": "复现同一张"}})
        cfg, _, _ = self.studio.compile_design(self.doc, self.meta, design)
        panel = self.studio.panel_of(cfg, self.doc)
        names = [row["name"] for group in panel["groups"] for row in group["rows"]]
        self.assertEqual(names[0], "prompt")
        # steps / cfg 属采样基线：对外开放只会让「换个模型跑同一张」变不可复现，
        # 对外标准面（param_standard）里也没有这两个字段，默认固定。
        self.assertNotIn("steps", names)
        self.assertTrue(any(item["id"].endswith(".steps") for item in panel["fixed"]),
                        panel["fixed"])
        self.assertNotIn("seed", names)
        self.assertTrue(any(item["label"] for item in panel["fixed"]))
        self.assertEqual(panel["params"]["prompt"]["type"], "text")

    def test_save_writes_config_and_rereads(self):
        import tempfile
        from unittest import mock

        cat = self.studio.catalog(self.doc, self.meta)
        design = self.design_from(
            cat, **{"4.seed": {"mode": "fixed", "value": 99, "reason": "固定"}})
        meta = dict(self.meta, workflow="imported/design.json")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "probe.config.json"
            with mock.patch.object(self.studio, "_config_path", return_value=target):
                out = self.studio.save(self.doc, meta, design)
                self.assertTrue(out["saved"], out["warnings"])
                self.assertTrue(target.is_file())
                written = json.loads(target.read_text(encoding="utf-8"))
                self.assertEqual(written["ui"]["version"], 1)
                self.assertTrue(written["ui"]["order"])
                self.assertIn("locked", written)
                # 二次读取：固定项回到 fixed，不再当成可调参数
                got = self.studio.catalog(self.doc, meta)
                seed = [field for field in got["fields"] if field["id"] == "4.seed"][0]
                self.assertEqual(seed["mode"], "fixed")
                self.assertEqual(seed["locked_value"], 99)

    def test_all_hidden_clears_every_layer(self):
        cat = self.studio.catalog(self.doc, self.meta)
        design = self.design_from(cat)
        for item in design["fields"].values():
            item["mode"] = "hidden"
        cfg, _, _ = self.studio.compile_design(self.doc, self.meta, design)
        self.assertEqual(cfg["standard"], [])
        self.assertEqual(cfg["custom"], [])
        self.assertEqual(cfg["locked"], [])
        # 空 design 表示「没有意见」：保留基线，不把契约清空
        base, _, _ = self.studio.compile_design(self.doc, self.meta, {"fields": {}})
        self.assertTrue(base["standard"] or base["locked"])
        # 不存在的字段只警告，不炸
        _, _, warns = self.studio.compile_design(
            self.doc, self.meta, {"fields": {"99.width": {"mode": "open", "var": "width"}}})
        self.assertTrue(any("找不到" in line for line in warns), warns)


class ParamAdapterTests(Base):
    """画布/外部脚本传参的适配层：枚举写法对齐、无契约模板的语义认领。

    这两块是「画布节点接了模型之后参数能不能真生效」的地基：一个管值写法不同，
    一个管节点号不写死。都不碰 ComfyUI，纯函数级验证。
    """

    def test_loosen_enum_matches_same_meaning(self):
        from app.workflow_vars import loosen_enum

        wide = ["16:9 (Widescreen)", "9:16 (Portrait Widescreen)", "1:1 (Square)"]
        self.assertEqual(loosen_enum("16:9 (Widescreen)", wide), "16:9 (Widescreen)")
        self.assertEqual(loosen_enum("16:9", wide), "16:9 (Widescreen)")
        self.assertEqual(loosen_enum("  1:1 ", wide), "1:1 (Square)")
        self.assertIsNone(loosen_enum("5:4", wide))
        self.assertIsNone(loosen_enum("", wide))
        self.assertIsNone(loosen_enum("16:9", []))

        sizes = ["1024x576", "576x1024", "1344x768"]
        self.assertEqual(loosen_enum("1024×576", sizes), "1024x576")
        self.assertEqual(loosen_enum("1344*768", sizes), "1344x768")
        self.assertIsNone(loosen_enum("1280x720", sizes))

        # 选项是 {value,label} 时取 value，别把整个对象写进节点
        labelled = [{"value": "16:9", "label": "横屏"}]
        self.assertEqual(loosen_enum("16:9 (Widescreen)", labelled), "16:9")

    def test_coerce_enum_uses_loosened_value(self):
        from app.workflow_vars import SpecError, coerce

        defn = {"label": "画面比例", "type": "enum",
                "options": ["16:9 (Widescreen)", "9:16 (Portrait Widescreen)"]}
        self.assertEqual(coerce(defn, "16:9"), "16:9 (Widescreen)")
        with self.assertRaises(SpecError):
            coerce(defn, "5:4")

    def test_scan_claims_unique_inputs_only(self):
        from app import gen_semantic

        # 夹具音频模板：台词在多行字符串节点，采样参数都在 KSampler
        audio = gen_semantic.scan("imported/fx-audio.json")
        self.assertEqual(audio["prompt"], ("1", "value"))
        for name in ("seed", "steps"):
            self.assertEqual(audio[name], ("4", name), audio)

        # 夹具生图模板：宽高批量在 EmptyLatent，采样在 KSampler
        image = gen_semantic.scan("imported/fx-image.json")
        self.assertEqual(image["width"], ("3", "width"))
        self.assertEqual(image["height"], ("3", "height"))
        self.assertEqual(image["batch_size"], ("3", "batch_size"))
        self.assertEqual(image["seed"], ("4", "seed"))

        # 两个候选就不猜：契约有问题时宁可报错，也不能张冠李戴
        graph = {
            "1": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}},
            "2": {"class_type": "EmptyLatentImage", "inputs": {"width": 768, "height": 768}},
        }
        self.assertNotIn("width", gen_semantic.scan_nodes(graph))

    def test_expand_writes_tts_node(self):
        from app import gen_semantic

        patch = gen_semantic.expand("imported/fx-audio.json",
                                    {"steps": 12, "seed": 7}, "这一句")
        self.assertEqual(patch["4"], {"steps": 12, "seed": 7})
        self.assertEqual(patch["1"], {"value": "这一句"})

    def test_sdxl_latent_batch_size_is_exposable(self):
        """SDXL latent 节点也要能开放「批量」。

        回归：类名白名单只登记 EmptyLatentImage / EmptySD3LatentImage 时，
        EmptySdxlLatentImage 的 batch_size 被判成「标准变量表达不了」→ 面板上没有
        批量个数控件；宽高因为不限类反而正常。三处白名单必须一起跟上。
        """
        from app import gen_resolutions, gen_semantic, param_studio
        from app import workflow_probe, workflow_vars

        doc = {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "正向"}},
            "3": {"class_type": "EmptySdxlLatentImage",
                  "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
            "4": {"class_type": "KSampler",
                  "inputs": {"seed": 1, "steps": 4, "cfg": 7, "positive": ["1", 0],
                             "negative": ["1", 0], "latent_image": ["3", 0]}},
            "5": {"class_type": "VAEDecode", "inputs": {"samples": ["4", 0]}},
            "9": {"class_type": "SaveImage", "inputs": {"images": ["5", 0]}},
        }
        # 语义扫描：批量与宽高都认到同一个 latent 节点
        scan = gen_semantic.scan_nodes(doc)
        self.assertEqual(scan["batch_size"], ("3", "batch_size"))
        self.assertEqual(scan["width"], ("3", "width"))
        # 标准变量字典 / 分辨率展开 / 节点角色：三处类名白名单都认 SDXL
        self.assertEqual(workflow_vars.match_var(doc["3"], "batch_size"), "batch_size")
        self.assertEqual(gen_resolutions.latent_node_in(doc), "3")
        self.assertEqual(param_studio._role_of("EmptySdxlLatentImage"), "size")

        # 导入分类：批量是「开放」的标准变量，不是自定义参数（不占配额）
        pick = workflow_probe.decide_fields(doc, "full")["fields"][("3", "batch_size")]
        self.assertEqual((pick["mode"], pick["var"]), ("open", "batch_size"))

        # 设计器：字段标成开放「批量」；编译出的面板真有这个数字控件
        cat = param_studio.catalog(doc)
        field = next(item for item in cat["fields"] if item["id"] == "3.batch_size")
        self.assertEqual((field["mode"], field["var"], field["label"]),
                         ("open", "batch_size", "批量"))
        out = param_studio.standard_panel(doc)
        panel = param_studio.panel_of(out["contract"], doc)
        decl = panel["params"].get("batch_size") or {}
        self.assertEqual((decl.get("type"), decl.get("min"), decl.get("max")),
                         ("number", 1, 8))
        count = next(row for row in out["mapping"]["rows"] if row["id"] == "count")
        self.assertEqual(count["status"], "direct")
        self.assertEqual(count["targets"][0]["node"], "3")

        # 已保存过的旧设计稿：把该字段手动改成「开放」也能编译成标准变量，不占自定义配额
        design = {"fields": {
            item["id"]: {"mode": "open" if item["id"] == "3.batch_size" else item["mode"],
                         "var": item["var"], "custom": item["custom"],
                         "label": item["label"]}
            for item in cat["fields"] if not item["wired"]}}
        cfg, _, warns = param_studio.compile_design(doc, {}, design, cat["contract"])
        self.assertTrue(any(row["var"] == "batch_size" for row in cfg["standard"]))
        self.assertFalse(any("batch_size" in line for line in warns), warns)
        self.assertIn("batch_size", param_studio.panel_of(cfg, doc)["params"])

        # 窄接口提交：batch_size 真写进 latent 节点，不是被当节点号静默吞掉
        from unittest import mock

        with mock.patch.object(gen_semantic, "scan", return_value=scan):
            patch = gen_semantic.expand("whatever.json", {"batch_size": 4})
        self.assertEqual(patch["3"]["batch_size"], 4)


class OrphanMaterialSlotTests(unittest.TestCase):
    """没接线的素材节点不能被开成参考图槽。

    回归：KREA2 人物/场景资产流里各留了 5 个 LoadImage（149/150/152/154/242），
    只带了文件名、没有任何下游。导入器按「素材节点兜底」把它们全认成
    ref_image_1..5，于是 UI 上参考图看着可用、写进去却没人读；更糟的是
    request.refs 只有单个 slot 配 max=5，过不了目录校验，整段 request 被摘掉，
    模型在画布里直接选不到（runnable=false）。
    """

    def _graph(self):
        """一条 i2i 链（6 接进 VAEEncode 7）＋ 一个彻底孤立的 8。"""
        return {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "正向"}},
            "2": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
            "3": {"class_type": "KSampler",
                  "inputs": {"seed": 1, "steps": 8, "cfg": 7, "denoise": 0.6,
                             "positive": ["1", 0], "negative": ["1", 0],
                             "latent_image": ["7", 0]}},
            "4": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0]}},
            "5": {"class_type": "SaveImage", "inputs": {"images": ["4", 0]}},
            "6": {"class_type": "LoadImage", "inputs": {"image": "wired.png"}},
            "7": {"class_type": "VAEEncode", "inputs": {"pixels": ["6", 0], "vae": ["9", 0]}},
            "8": {"class_type": "LoadImage", "inputs": {"image": "orphan.png"}},
            "9": {"class_type": "VAELoader", "inputs": {"vae_name": "x.safetensors"}},
        }

    def test_wired_load_image_still_opens_slot(self):
        from app import workflow_probe

        fields = workflow_probe.decide_fields(self._graph(), "full")["fields"]
        wired = fields[("6", "image")]
        self.assertEqual(wired["mode"], "open", "接了 VAEEncode 的底图必须还能开槽")
        self.assertTrue(wired["slot"])

    def test_orphan_load_image_is_pinned(self):
        from app import workflow_probe

        fields = workflow_probe.decide_fields(self._graph(), "full")["fields"]
        orphan = fields[("8", "image")]
        self.assertEqual(orphan["mode"], "fixed",
                         "孤立素材节点开成参考槽会让用户传了图却毫无影响")
        self.assertFalse(orphan["slot"])
        self.assertIn("没有接到任何下游", orphan["reason"])


class ComfyOutputDedupTests(unittest.TestCase):
    """同一个文件在同一节点下被列了两遍，只能算一张产物。

    回归：TE_image_pro_save_image_with_output 同时返回 `images` 与
    `te_saved_preview_images`，两个键指向同一个 output 文件名。逐键收产物会
    把它下载两次，画布拿到 2 条结果 —— Krea2 人物资产流实测「要 1 张出 2 张」。
    """

    def _workflow(self):
        return {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "正向"}},
            "2": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": 512, "height": 512, "batch_size": 1}},
            "3": {"class_type": "KSampler",
                  "inputs": {"seed": 1, "steps": 8, "cfg": 1,
                             "positive": ["1", 0], "negative": ["1", 0],
                             "latent_image": ["2", 0]}},
            "4": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0]}},
            "7": {"class_type": "TE_image_pro_save_image_with_output",
                  "inputs": {"images": ["4", 0]}},
        }

    def test_same_file_under_two_keys_counts_once(self):
        from app import comfy

        entry = {"outputs": {"7": {
            "images": [{"filename": "TE_MAN_1.png", "subfolder": "", "type": "output"}],
            "te_saved_preview_images": [
                {"filename": "TE_MAN_1.png", "subfolder": "", "type": "output"}],
        }}}
        out = comfy.outputs_of(self._workflow(), entry)
        self.assertEqual(len(out), 1, "同一张图被两个键各列一次，不能算两个产物")
        self.assertEqual(out[0]["item"]["filename"], "TE_MAN_1.png")

    def test_distinct_files_are_kept(self):
        from app import comfy

        entry = {"outputs": {"7": {
            "images": [{"filename": "TE_MAN_1.png", "subfolder": "", "type": "output"},
                       {"filename": "TE_MAN_2.png", "subfolder": "", "type": "output"}],
        }}}
        out = comfy.outputs_of(self._workflow(), entry)
        self.assertEqual([row["item"]["filename"] for row in out],
                         ["TE_MAN_1.png", "TE_MAN_2.png"])


class GenTaskTests(Base):
    """任务状态机：用假 ComfyUI 跑通「提交 → 轮询 → 产物落盘 → 快照」。"""

    INLINE = {
        "3": {"class_type": "KSampler", "inputs": {"seed": 1, "steps": 4}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["3", 0]}},
    }

    def setUp(self) -> None:
        super().setUp()
        FAKE_COMFY.reset()

    def wait_task(self, task_id: str, timeout: float = 20.0) -> dict:
        end = time.time() + timeout
        last = {}
        while time.time() < end:
            res = client.get(f"/api/gen/tasks/{task_id}")
            self.assertEqual(res.status_code, 200, res.text)
            last = res.json()
            if last.get("status") in ("succeeded", "failed", "cancelled"):
                return last
            time.sleep(0.15)
        self.fail(f"任务超时：{last}")

    def test_legacy_inline_task(self):
        res = client.post("/api/canvas-comfy-tasks", json={
            "workflow_json": self.INLINE, "params": {}, "type": "test"})
        self.assertEqual(res.status_code, 200, res.text)
        task = self.wait_task(res.json()["task_id"])
        self.assertEqual(task["status"], "succeeded", task.get("error"))
        images = task["result"]["images"]
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0].startswith("/assets/output/"))
        name = images[0].rsplit("/", 1)[-1]
        self.assertTrue((config.OUTPUT_DIR / name).is_file())
        # 生成产物不自动进资产库（本版本只收手动保存的）
        self.assertEqual(client.get("/api/assets").json()["total"], 0)
        # 旧路径也能查到同一条任务
        self.assertEqual(client.get(f"/api/canvas-comfy-tasks/{task['task_id']}").status_code, 200)
        # 旧契约没有目录条目：model_id 记成 template/<body.type>。
        # 以前这里留空串，外部 agent 点完生成拿 generation_status{model_id}
        # 一条都查不到（2026-11-25 MCP 实测），只能翻全量任务猜。
        self.assertEqual(task["model_id"], "template/test")

    def test_task_lookup_by_canvas_node(self):
        """画布点生成后，外部 agent 只知道节点 id：任务账要能按它查。

        snapshot 是画布提交时带上的（canvas_id / node_id / segment_id）。以前只有
        「按模型 id」一种过滤方式，而画布模板任务的 model_id 是 `template/<模板名>`，
        按模型反查会漏掉自己刚提交的那条（2026-11-25 MCP 实测）。
        """
        from app import tasks as task_store
        res = client.post("/api/gen/tasks", json={
            "model_id": FX_IMAGE, "prompt": "一杯咖啡",
            "snapshot": {"canvas_id": "canvas_probe", "node_id": "node_probe"},
        })
        self.assertEqual(res.status_code, 200, res.text)
        task_id = res.json()["task_id"]
        self.wait_task(task_id)
        rows = task_store.list_recent(node_id="node_probe")
        self.assertEqual([row["task_id"] for row in rows], [task_id])
        self.assertEqual(rows[0]["canvas_id"], "canvas_probe")
        self.assertEqual(task_store.list_recent(node_id="node_other"), [])
        self.assertEqual(task_store.list_recent(canvas_id="canvas_other"), [])

    def test_model_task_with_refs_and_snapshot(self):
        """目录模型走 compose 组装：prompt/参数/参考图都按 request 落点进 workflow。"""
        res = client.post("/api/gen/tasks", json={
            "model_id": FX_VIDEO,
            "prompt": "雨夜巷口，女人回头",
            "params": {"duration_seconds": 5, "seed": 7},
            "refs": {"images": [{"name": "ref.png"}]},
            "snapshot": {"canvas_id": "canvas_x", "node_id": "n1", "label": "测试镜头"},
        })
        self.assertEqual(res.status_code, 200, res.text)
        task = self.wait_task(res.json()["task_id"])
        self.assertEqual(task["status"], "succeeded", task.get("error"))
        self.assertEqual(task["model_id"], FX_VIDEO)

        workflow = list(FAKE_COMFY.state["prompts"].values())[-1]
        self.assertEqual(workflow["2"]["inputs"]["value"], "雨夜巷口，女人回头")
        self.assertEqual(float(workflow["3"]["inputs"]["length"]), 5.0)
        loaders = [node for node in workflow.values()
                   if node.get("class_type") == "LoadImage"
                   and node.get("inputs", {}).get("image") == "ref.png"]
        self.assertEqual(len(loaders), 1, "参考图没有接进 workflow")
        # 快照：提交前就落了一条，且存的是最终 workflow
        rows = client.get("/api/snapshots?canvas_id=canvas_x").json()["snapshots"]
        self.assertEqual(len(rows), 1)
        stored = client.get(f"/api/snapshots/{rows[0]['snapshot_id']}/workflow").json()["workflow"]
        self.assertEqual(stored["2"]["inputs"]["value"], "雨夜巷口，女人回头")

    def test_ref_guards(self):
        """参考素材的上限与未知桶都挡在提交前：上限来自目录 request.refs。"""
        base = {"prompt": "x", "params": {"duration_seconds": 5}}
        # 上限：夹具视频只收 2 张参考图
        res = client.post("/api/gen/tasks", json={
            "model_id": FX_VIDEO, **base,
            "refs": {"images": [{"name": f"{i}.png"} for i in range(3)]}})
        self.assertEqual(res.status_code, 400, res.text)
        # 没声明的参考桶不收：视频夹具没有音频槽
        res = client.post("/api/gen/tasks", json={
            "model_id": FX_VIDEO, **base,
            "refs": {"audios": [{"name": "v.wav"}]}})
        self.assertEqual(res.status_code, 400, res.text)

    def test_orphan_task_without_prompt_id_is_closed(self):
        """服务重启丢掉的任务不许永远「排队中」：没拿到 prompt_id = 直接判中断。"""
        from app import tasks as task_store

        task_id = "task_orphan_no_prompt"
        path = config.TASK_DIR / f"{task_id}.json"
        config.TASK_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "id": task_id, "task_id": task_id, "type": "comfy", "provider": "",
            "model_id": "custom/fx-image", "status": "queued",
            "created_at": time.time(), "updated_at": time.time(),
            "prompt_id": "", "snapshot_id": "", "request": {}, "result": None, "error": "",
        }, ensure_ascii=False), encoding="utf-8")
        with task_store.LOCK:
            task_store.TASKS.pop(task_id, None)

        task = task_store.get(task_id)
        self.assertEqual(task["status"], "failed", task)
        self.assertTrue(task.get("interrupted"), task)
        self.assertIn("服务重启", task["error"])
        # 收尾要落盘：下次查询不该又变回 queued
        stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(stored["status"], "failed")
        with task_store.LOCK:
            task_store.TASKS.pop(task_id, None)
        path.unlink(missing_ok=True)

    def test_orphan_task_keeps_running_while_comfy_still_has_it(self):
        """有 prompt_id 且 ComfyUI 队列里还有它：保持运行中，不许误判中断。"""
        from app import comfy as comfy_mod
        from app import tasks as task_store

        task_id = "task_orphan_queued"
        path = config.TASK_DIR / f"{task_id}.json"
        config.TASK_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "id": task_id, "task_id": task_id, "type": "comfy", "provider": "",
            "model_id": "custom/fx-image", "status": "running",
            "created_at": time.time(), "updated_at": time.time(),
            "prompt_id": "pid-still-queued", "snapshot_id": "",
            "request": {}, "result": None, "error": "",
        }, ensure_ascii=False), encoding="utf-8")
        with task_store.LOCK:
            task_store.TASKS.pop(task_id, None)

        old_history, old_queue = comfy_mod.history, comfy_mod.queue_state
        comfy_mod.history = lambda pid: None
        comfy_mod.queue_state = lambda pid: "queued"
        try:
            task = task_store.get(task_id)
        finally:
            comfy_mod.history, comfy_mod.queue_state = old_history, old_queue
            with task_store.LOCK:
                task_store.TASKS.pop(task_id, None)
            path.unlink(missing_ok=True)
        self.assertEqual(task["status"], "running", task)
        self.assertFalse(task.get("interrupted"), task)

    def test_orphan_with_unreadable_queue_is_not_closed(self):
        """ComfyUI 问不到 ≠ 任务没了：队列读不到的时候不许判中断。

        2026-11-29 09:21 实测：ComfyUI 的监听 socket 在采样中途坏掉，几次探测全落空，
        一条 33 秒后跑完、已出 5.8MB 成片的任务被判成「队列与历史都没有」。
        探不到就继续等（返回 None），最多一直显示运行中，也不能给一个假死讯。
        """
        from app import comfy as comfy_mod
        from app import tasks as task_store

        task_id = "task_orphan_unknown"
        path = config.TASK_DIR / f"{task_id}.json"
        config.TASK_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "id": task_id, "task_id": task_id, "type": "comfy", "provider": "",
            "model_id": "custom/fx-image", "status": "running",
            "created_at": time.time(), "updated_at": time.time(),
            "prompt_id": "pid-unreadable", "snapshot_id": "",
            "request": {}, "result": None, "error": "",
        }, ensure_ascii=False), encoding="utf-8")
        with task_store.LOCK:
            task_store.TASKS.pop(task_id, None)

        old_history, old_queue = comfy_mod.history, comfy_mod.queue_state
        comfy_mod.history = lambda pid: None
        comfy_mod.queue_state = lambda pid: "unknown"
        try:
            task = task_store.get(task_id)
        finally:
            comfy_mod.history, comfy_mod.queue_state = old_history, old_queue
            with task_store.LOCK:
                task_store.TASKS.pop(task_id, None)
            path.unlink(missing_ok=True)
        self.assertEqual(task["status"], "running", task)
        self.assertFalse(task.get("interrupted"), task)

    def test_orphan_missing_in_comfy_is_closed(self):
        """队列和历史都没有 = ComfyUI 那边也没了：两次确认后判中断，并带上快照 id 方便复盘。"""
        from app import comfy as comfy_mod
        from app import tasks as task_store

        task_id = "task_orphan_lost"
        path = config.TASK_DIR / f"{task_id}.json"
        config.TASK_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "id": task_id, "task_id": task_id, "type": "comfy", "provider": "",
            "model_id": "custom/fx-image", "status": "running",
            "created_at": time.time(), "updated_at": time.time(),
            "prompt_id": "pid-gone", "snapshot_id": "snap_probe",
            "request": {}, "result": None, "error": "",
        }, ensure_ascii=False), encoding="utf-8")
        with task_store.LOCK:
            task_store.TASKS.pop(task_id, None)

        old_history, old_queue = comfy_mod.history, comfy_mod.queue_state
        old_every = task_store.LOST_CHECK_EVERY
        comfy_mod.history = lambda pid: None
        comfy_mod.queue_state = lambda pid: "missing"
        task_store.LOST_CHECK_EVERY = 0.01   # 真跑时两次确认隔 15 秒，测试里缩到 10 毫秒
        try:
            first = task_store.get(task_id)
            time.sleep(0.03)
            task = task_store.get(task_id)
            rows = task_store.list_recent(model_id="custom/fx-image", limit=20)
        finally:
            comfy_mod.history, comfy_mod.queue_state = old_history, old_queue
            task_store.LOST_CHECK_EVERY = old_every
            with task_store.LOCK:
                task_store.TASKS.pop(task_id, None)
            path.unlink(missing_ok=True)
        self.assertEqual(first["status"], "running", "第一次只是记账，不许一票判死")
        self.assertEqual(task["status"], "failed", task)
        self.assertTrue(task.get("interrupted"))
        self.assertIn("ComfyUI", task["error"])
        row = next(r for r in rows if r["task_id"] == task_id)
        self.assertEqual(row["status"], "failed", row)
        self.assertTrue(row["interrupted"], row)
        self.assertEqual(row["snapshot_id"], "snap_probe", row)

    def test_missing_task_and_cancel(self):
        self.assertEqual(client.get("/api/gen/tasks/task_nope").status_code, 404)
        self.assertEqual(client.post("/api/gen/tasks/task_nope/cancel").status_code, 404)
        self.assertEqual(client.post("/api/gen/tasks", json={}).status_code, 400)

    def test_comfy_offline_fails_honestly(self):
        # 关掉假服务一小会儿：任务应落 failed，而不是永远 queued
        fake = FAKE_COMFY
        fake.stop()
        try:
            res = client.post("/api/canvas-comfy-tasks", json={
                "workflow_json": self.INLINE, "params": {}, "type": "test"})
            task = self.wait_task(res.json()["task_id"])
            self.assertEqual(task["status"], "failed")
            self.assertIn("ComfyUI", task["error"])
        finally:
            _restart_fake_comfy(fake)


def _restart_fake_comfy(old) -> None:
    """假服务重启后端口会变：config.COMFY_URL 是模块级常量，只能就地改。"""
    global FAKE_COMFY
    FAKE_COMFY = fake_comfy.start()
    config.COMFY_URL = FAKE_COMFY.url


class AutogrowSlotDeclTests(unittest.TestCase):
    """素材槽数量以工作流 JSON 自己的声明为准，不再一律补到节点类上限。

    背景：H3 的 `MiniMaxH3ReferenceToVideo` 在 ComfyUI 里是 `min:0 / max:9` 的
    autogrow 组。旧实现「按类能力补满」，一张只按 6 张图设计的模板导入后会显示
    9 个图位；正确口径是 JSON 声明几个就是几个，什么都没写才退回上限。
    """

    @staticmethod
    def _h3_node(**meta) -> dict:
        return {"136": {"class_type": "MiniMaxH3ReferenceToVideo",
                        "inputs": {"prompt": ["238", 0], "ref_image_size": "match"},
                        "_meta": {"title": "MiniMax H3 参考转视频", **meta}},
                "238": {"class_type": "PrimitiveStringMultiline",
                        "inputs": {"value": "a girl"}}}

    def _images(self, workflow: dict) -> int:
        from app import workflow_import

        contract, _notes = workflow_import.build_contract(workflow, "decl", "声明测试")
        return len((workflow_import.media_slots(contract).get("images") or {})
                   .get("slots") or [])

    def test_meta_declaration_caps_slots(self):
        self.assertEqual(self._images(self._h3_node(libtv_slots={"ref_images": 6})), 6)

    def test_existing_slot_keys_count_as_declaration(self):
        # UI 格式转换后留下的扁平点号键（未接线也留着）就是模板声明的数量
        node = self._h3_node()
        for index in range(4):
            node["136"]["inputs"][f"ref_images.ref_image_{index}"] = None
        self.assertEqual(self._images(node), 4)

    def test_without_declaration_falls_back_to_class_ceiling(self):
        self.assertEqual(self._images(self._h3_node()), 9)

    def test_declaration_never_exceeds_class_ceiling(self):
        self.assertEqual(self._images(self._h3_node(libtv_slots={"ref_images": 12})), 9)

    def test_ui_format_keeps_unlinked_autogrow_count(self):
        from app import workflow_probe, workflow_ui

        doc = {"nodes": [{"id": 136, "type": "MiniMaxH3ReferenceToVideo",
                          "inputs": [{"name": f"ref_images.ref_image_{i}",
                                      "type": "IMAGE", "link": None}
                                     for i in range(6)],
                          "widgets_values_named": {"ref_image_size": "match"}}],
               "links": []}
        graph, _notes = workflow_ui.to_api(doc, info={})
        self.assertEqual(graph["136"]["_meta"][workflow_probe.SLOT_DECL_KEY],
                         {"ref_images": 6})
        self.assertEqual(workflow_probe.declared_slot_count(graph["136"], "ref_images"), 6)
        images = [row for row in workflow_probe.autogrow_entries(graph, set(), set())
                  if row["var"].startswith("ref_image_")]
        self.assertEqual(len(images), 6)


class DualOutputTests(unittest.TestCase):
    """一采直出 + 二采精修：识别、给选择、按选择真裁掉整条支路。"""

    @staticmethod
    def graph():
        def node(cls, **inputs):
            return {"class_type": cls, "inputs": inputs}

        return {
            "1": node("CLIPTextEncode", text="a cat"),
            "2": node("CheckpointLoaderSimple"),
            "3": node("KSampler", positive=["1", 0], model=["2", 0], seed=1, steps=8, cfg=1),
            "4": node("VAEDecode", samples=["3", 0], vae=["2", 1]),
            "5": node("SaveImage", images=["4", 0]),
            "6": node("KSampler", positive=["1", 0], model=["2", 0],
                      latent_image=["3", 1], seed=2, steps=4, cfg=1),
            "7": node("VAEDecode", samples=["6", 0], vae=["2", 1]),
            "8": node("SaveImage", images=["7", 0]),
        }

    def test_routes_and_modes(self):
        from app import workflow_probe

        routes = workflow_probe.output_routes(self.graph())
        self.assertEqual(len(routes), 2)
        by_role = {row["role"]: row for row in routes}
        self.assertIn("primary", by_role)
        self.assertIn("early", by_role)
        self.assertEqual(by_role["primary"]["node"], "8")
        self.assertEqual(by_role["primary"]["label"], "二采精修")
        self.assertEqual(by_role["early"]["label"], "一采直出")
        modes = [item["value"] for item in workflow_probe.route_modes(routes)]
        self.assertEqual(modes, ["both", "primary", "early"])
        # 单路工作流不该给用户输出路数下拉
        single = {k: v for k, v in self.graph().items() if k not in ("6", "7", "8")}
        self.assertEqual(workflow_probe.route_modes(workflow_probe.output_routes(single)), [])
        # 写进契约的是可序列化结构（不含 set）
        json.dumps(workflow_probe.pick_outputs(self.graph())["routes"])

    def test_prune_really_drops_the_second_sampler(self):
        from app import workflow_probe, workflows

        graph = self.graph()
        routes = workflow_probe.output_routes(graph)
        both, dropped = workflow_probe.prune_for_route(graph, routes, "both")
        self.assertEqual(dropped, [])
        self.assertEqual(len(both), 8)

        early, dropped = workflow_probe.prune_for_route(graph, routes, "early")
        self.assertEqual(sorted(dropped), ["6", "7", "8"], dropped)
        self.assertIn("5", early)
        self.assertNotIn("6", early)

        primary, dropped = workflow_probe.prune_for_route(graph, routes, "primary")
        self.assertEqual(sorted(dropped), ["4", "5"], dropped)
        self.assertIn("8", primary)
        self.assertNotIn("5", primary)

        # 三种入口都要生效：顶层字段、旧格式 params、以及 both 不改图
        for req in ({"output_route": "early"}, {"params": {"output_route": "early"}}):
            built, meta = workflows.build_workflow(
                {"workflow_json": graph, "params": req.get("params") or {},
                 "vars": {}, "output_route": req.get("output_route", "")})
            self.assertNotIn("6", built, req)
            self.assertEqual(meta["spec"]["output_route"]["mode"], "early")
        built, _ = workflows.build_workflow(
            {"workflow_json": graph, "params": {}, "vars": {}, "output_route": "both"})
        self.assertEqual(len(built), 8)


class SeedSanitizeTests(Base):
    """非法种子（-1 / 0）必须在提交前换成随机正数。

    2026-11-28 线上实测：06 号 MOSS 模板 KSampler `seed=-1`，画布把「随机」也写成
    `seed=-1` 传进 vars；旧实现按「参数里有 seed 就当显式指定」跳过随机化，-1 原样
    提交，ComfyUI 校验 min=0 直接拒单（`Value -1 smaller than min of 0: seed`），
    整单不出图。所以这里钉三件事：模板原值、vars 写法、params 写法，负数都要换掉；
    用户真正写死的正数不能被碰。
    """

    GRAPH = {
        "9": {"class_type": "KSampler", "inputs": {"seed": -1, "steps": 25, "cfg": 2.5}},
        "12": {"class_type": "KSampler", "inputs": {"seed": -1, "steps": 8, "cfg": 1.0}},
        "11": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}},
    }
    SEED_MAX = 9007199254740991

    def _build(self, **extra):
        from app import workflows

        body = {"workflow_json": json.loads(json.dumps(self.GRAPH)), "params": {}, "vars": {}}
        body.update(extra)
        built, _meta = workflows.build_workflow(body)
        return built

    def _seed(self, built, node="9"):
        return built[node]["inputs"]["seed"]

    def _assert_legal(self, value, node):
        self.assertGreaterEqual(value, 1, f"{node} 的种子必须是非负正数，实际 {value}")
        self.assertLessEqual(value, self.SEED_MAX, f"{node} 的种子超过 JS 安全整数：{value}")

    def test_template_negative_seed_is_replaced(self):
        built = self._build()
        for node in ("9", "12"):
            self._assert_legal(self._seed(built, node), node)

    def test_explicit_negative_seed_from_vars_is_still_randomised(self):
        # 画布「每次随机」的写法就是 vars.seed = -1
        self._assert_legal(self._seed(self._build(vars={"seed": -1})), "9")

    def test_explicit_zero_seed_from_params_is_still_randomised(self):
        self._assert_legal(self._seed(self._build(params={"9": {"seed": 0}})), "9")

    def test_fixed_seed_survives_while_other_nodes_are_sanitised(self):
        built = self._build(params={"9": {"seed": 123456}})
        self.assertEqual(self._seed(built, "9"), 123456, "用户挑的固定种子不能被随机掉")
        self._assert_legal(self._seed(built, "12"), "12")

    def test_dotted_fixed_seed_counts_as_explicit(self):
        built = self._build(params={"9.seed": 777})
        self.assertEqual(self._seed(built, "9"), 777)


class InlinePatchGuardTests(Base):
    """内嵌工作流（节点自带的 workflowInline）收到它不认识的补丁，必须在组装时拦下。

    2026-11-28 真机：画布节点的模型从「通用参考」换成「口型锁源」，提交体按新契约写了
    `136.drive_audio`，节点上残留的内嵌图里 136 却是 `MiniMaxH3ReferenceToVideo`。
    内嵌图没有契约，`missing_targets` 管不到，于是一路送到 ComfyUI 才炸一句
    `execute() got an unexpected keyword argument 'drive_audio'`，连挂三次。
    """

    AUTOGROW = ["COMFY_AUTOGROW_V3", {"prefix": "ref_image_", "max": 9}]
    # 老快照 / 老执行端的 autogrow 声明：选项里只有 template，前缀得从模板输入名推
    AUTOGROW_OLD = ["COMFY_AUTOGROW_V3", {"template": {"input": {
        "required": {"ref_video": ["IMAGE", {}]}}}}]
    INFO = {
        "MiniMaxH3ReferenceToVideo": {"input": {
            "required": {"clip": ["CLIP", {}], "prompt": ["STRING", {"multiline": True}]},
            "optional": {"audio_vae": ["VAE", {}], "ref_images": AUTOGROW,
                         "ref_audios": ["COMFY_AUTOGROW_V3", {"prefix": "ref_audio_"}]}}},
        "MiniMaxH3AudioConditioningT8": {"input": {
            "required": {"clip": ["CLIP", {}]},
            "optional": {"drive_audio": ["AUDIO", {}], "ref_images": AUTOGROW}}},
        "OldRef2Va": {"input": {"optional": {"ref_videos": AUTOGROW_OLD,
                                             "ref_images": ["AUTOGROW", {}]}}},
        "LoadAudio": {"input": {"required": {"audio": ["COMBO", {}]}}},
    }
    LOADER = {"class_type": "LoadAudio", "inputs": {"audio": "d.wav"}}

    def _inline(self, class_type, **inputs):
        return {"136": {"class_type": class_type, "inputs": dict(inputs, clip=["128", 0])},
                "128": {"class_type": "CLIPLoader", "inputs": {"clip_name": "x.safetensors"}}}

    def _build(self, workflow, params, info=None):
        from fastapi import HTTPException
        from app import comfy, workflows

        table = self.INFO if info is None else info
        with mock.patch.object(comfy, "object_info", return_value=table):
            try:
                built, meta = workflows.build_workflow(
                    {"workflow_json": json.loads(json.dumps(workflow)), "params": params})
            except HTTPException as exc:
                return exc
        self.assertTrue(meta["inline"])
        return built

    def _ref2va(self):
        return self._inline("MiniMaxH3ReferenceToVideo",
                            **{"ref_images.ref_image_0": ["9000", 0],
                               "ref_audios.ref_audio_0": ["9060", 0]})

    def test_stale_inline_is_rejected_with_a_readable_reason(self):
        res = self._build(self._ref2va(), {
            "136": {"drive_audio": ["9110", 0], "ref_images.ref_image_0": ["9070", 0],
                    "ref_images.ref_image_1": None},
            "9110": self.LOADER})
        self.assertEqual(res.status_code, 400)
        detail = str(res.detail)
        self.assertIn("136（MiniMaxH3ReferenceToVideo）.drive_audio", detail)
        self.assertIn("换过模型", detail, "要说清是节点换过模型，而不是让用户去猜 ComfyUI")

    def test_inline_that_matches_the_request_still_builds(self):
        inline = self._inline("MiniMaxH3AudioConditioningT8",
                              **{"drive_audio": ["9060", 0], "ref_images.ref_image_0": ["9000", 0]})
        built = self._build(inline, {"136": {"drive_audio": ["9110", 0]}, "9110": self.LOADER})
        self.assertEqual(built["136"]["inputs"]["drive_audio"], ["9110", 0])
        self.assertEqual(built["9110"]["inputs"]["audio"], "d.wav")

    def test_autogrow_additions_and_node_definitions_are_not_patches(self):
        built = self._build(self._ref2va(), {
            "136": {"ref_images.ref_image_3": ["9030", 0], "ref_audios.ref_audio_0": ["9110", 0]},
            "9110": self.LOADER})
        self.assertEqual(built["136"]["inputs"]["ref_images.ref_image_3"], ["9030", 0])

    def test_autogrow_without_prefix_option(self):
        """老快照只给 template：前缀从模板输入名推；连模板都没有就整组放行。"""
        inline = {"136": {"class_type": "OldRef2Va", "inputs": {}}}
        ok = {"136": {"ref_videos.ref_video_2": ["9040", 0], "ref_images.anything": ["9000", 0]}}
        self.assertIn("ref_videos.ref_video_2", self._build(inline, ok)["136"]["inputs"])
        res = self._build(inline, {"136": {"ref_videos.ref_audio_0": ["9060", 0]}})
        self.assertEqual(res.status_code, 400, "组在、前缀也对不上：仍要拦")
        res = self._build(inline, {"136": {"ref_audios.ref_audio_0": ["9060", 0]}})
        self.assertEqual(res.status_code, 400, "整组都没声明：拦")

    def test_dotted_patch_form_is_checked_too(self):
        res = self._build(self._ref2va(), {"136.drive_audio": ["9110", 0]})
        self.assertEqual(res.status_code, 400)

    def test_missing_node_or_missing_class_never_blocks(self):
        built = self._build(self._ref2va(), {"115": {"megapixels": 1}, "9110": self.LOADER})
        self.assertNotIn("115", built, "图里没有 115：补丁本来就不写，也不该拦")
        # 节点类不在节点表里（自定义节点没装 / 迷你快照）：问不到就不判
        odd = {"136": {"class_type": "SomeCustomNode", "inputs": {"anything": 1}}}
        self.assertEqual(self._build(odd, {"136": {"whatever": 2}})["136"]["inputs"]["whatever"], 2)
        self.assertEqual(self._build(odd, {"136": {"whatever": 2}}, info={"SomeCustomNode": {}})
                         ["136"]["inputs"]["whatever"], 2)

    def test_offline_never_blocks(self):
        from fastapi import HTTPException
        from app import comfy, workflows

        with mock.patch.object(comfy, "object_info", side_effect=comfy.ComfyError("offline")):
            built, _meta = workflows.build_workflow(
                {"workflow_json": self._ref2va(), "params": {"136": {"drive_audio": ["9110", 0]}}})
        self.assertNotIsInstance(built, HTTPException)

    def test_named_templates_keep_their_own_checks(self):
        """带名字的模板走契约体检（missing_targets），不重复套这一道。"""
        from app import workflow_slots, workflows

        with mock.patch.object(workflow_slots, "unknown_patch_inputs",
                               side_effect=AssertionError("不该对具名模板调用")) as spy:
            built, meta = workflows.build_workflow(
                {"workflow_json": "canvas/WF-13-h3-lossless-canvas.json", "params": {}})
        self.assertFalse(meta["inline"])
        self.assertEqual(built["136"]["class_type"], "MiniMaxH3ReferenceToVideo")
        spy.assert_not_called()

    def test_frontend_probe_passes(self):
        """提交体那头的同一体检（旧图不走内嵌）也进 core 门禁：探针只读源码切片。"""
        node = shutil.which("node")
        if not node:
            self.skipTest("本机没有 node")
        proc = subprocess.run([node, str(ROOT / "tests/probe_gg_inline_stale.js")],
                              capture_output=True, text=True, timeout=90, cwd=str(ROOT))
        self.assertEqual(proc.returncode, 0, (proc.stderr or "") + (proc.stdout or ""))


class InlineComposeTests(Base):
    """目录里没有这份模板、图却带在节点上时，入参按【图自己的连线】组装。

    2026-11-28 真机：H3-B 的模型是导入时带来的 `canvas/GG-MV-30S-768.json`，图在
    `workflowInline` 上，本机 `workflows/canvas/` 没有这份文件、目录也就没有契约，
    点生成只得到 `目录里没有 canvas/GG-MV-30S-768.json` —— 工作流带得过来、素材落点
    带不过来。这里钉住「工作流和入参是两层」：图决定落点，素材只管往里填。
    """

    GRAPH = {
        "128": {"class_type": "CLIPLoader", "inputs": {"clip_name": "x.safetensors"}},
        "129": {"class_type": "RandomNoise", "inputs": {"noise_seed": 1, "control": "fixed"}},
        "132": {"class_type": "PrimitiveFloat", "inputs": {"value": 4.0}},
        "136": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {
            "clip": ["128", 0], "prompt": ["138", 0], "length": ["224", 1],
            "width": 1344, "height": 768,
            "ref_images.ref_image_0": ["9000", 0], "ref_audios.ref_audio_0": ["9060", 0]}},
        "138": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "模板占位"}},
        "224": {"class_type": "ComfyMathExpression",
                "inputs": {"expression": "round(a*24)", "values.a": ["132", 0]}},
        "261": {"class_type": "SelfLiftAvatarH3Sampler", "inputs": {"seed": 1, "cfg": 1}},
        "9000": {"class_type": "LoadImage", "inputs": {"image": "sample.png", "upload": "image"}},
        "9060": {"class_type": "LoadAudio", "inputs": {"audio": "sample.wav"}},
    }

    def _build(self, values=None, refs=None, graph=None, **kwargs):
        from app import inline_compose

        return inline_compose.build(
            graph if graph is not None else json.loads(json.dumps(self.GRAPH)),
            values, {"workflow": "canvas/GG-MV-30S-768.json"}, refs, **kwargs)

    def test_materials_prompt_seed_and_duration_land_on_the_graph_itself(self):
        out = self._build({"prompt": "subject_definitions: 测试", "seed": 42, "duration": 15.0833},
                          {"images": ["身份.png"], "audios": ["驱动.wav"]})
        params = out["body"]["params"]
        self.assertEqual(params["9000"], {"image": "身份.png"})
        self.assertEqual(params["9060"], {"audio": "驱动.wav"})
        self.assertEqual(params["138"], {"value": "subject_definitions: 测试"})
        self.assertEqual(params["129"]["noise_seed"], 42)
        self.assertEqual(params["261"]["seed"], 42, "采样器上的字面量种子一起搬")
        self.assertEqual(params["132"]["value"], 15.0833, "时长落在 length 上游那颗浮点上")
        self.assertEqual(out["body"]["type"], "canvas/GG-MV-30S-768.json")
        self.assertTrue(out["inline"])
        self.assertEqual(out["missing"], [])

    def test_the_node_graph_is_never_mutated(self):
        graph = json.loads(json.dumps(self.GRAPH))
        out = self._build({"prompt": "p"}, {"images": ["a.png"]}, graph=graph)
        self.assertEqual(graph["9000"]["inputs"]["image"], "sample.png")
        self.assertEqual(graph["138"]["inputs"]["value"], "模板占位")
        self.assertEqual(out["body"]["workflow_json"]["9000"]["inputs"]["image"], "sample.png",
                         "图是图、入参是入参：素材走 params 补丁，不改图里的文件名")
        self.assertEqual(out["body"]["params"]["9000"]["image"], "a.png")

    def test_materials_follow_the_ref_slot_order_not_the_json_order(self):
        graph = json.loads(json.dumps(self.GRAPH))
        graph["136"]["inputs"]["ref_images.ref_image_1"] = ["9030", 0]
        graph["9030"] = {"class_type": "LoadImage", "inputs": {"image": "second.png"}}
        out = self._build({}, {"images": ["第一张.png", "第二张.png"]}, graph=graph)
        self.assertEqual(out["body"]["params"]["9000"]["image"], "第一张.png")
        self.assertEqual(out["body"]["params"]["9030"]["image"], "第二张.png")

    def test_unplaced_and_unfilled_are_reported_not_hidden(self):
        out = self._build({}, {"images": ["a.png", "b.png"]})
        self.assertEqual(out["unplaced"], ["images[1]"], "槽不够用：多出来的素材如实报")
        self.assertEqual(out["unfilled"], ["audios<-9060"], "没给素材的槽也如实报")
        self.assertEqual(out["refs_used"], {"images": 1, "videos": 0, "audios": 0})

    def test_prompt_ref_syntax_follows_the_h3_switch(self):
        on = self._build({"prompt": "看 {{Mixed 1}} 与 {{Mixed 2}}"})
        self.assertIn("<Picture 1>", on["body"]["params"]["138"]["value"])
        off = self._build({"prompt": "看 {{Mixed 1}}"}, ref_convert=False)
        self.assertEqual(off["body"]["params"]["138"]["value"], "看 {{Mixed 1}}")

    def test_baked_values_are_named_instead_of_silently_dropped(self):
        out = self._build({"aspect_ratio": "9:16", "megapixels": 1})
        self.assertEqual(out["baked"], ["aspect_ratio", "megapixels"])
        self.assertNotIn("136", out["body"]["params"], "宽高是图里写死的，不去改像素")

    def test_body_feeds_build_workflow_without_a_contract(self):
        from app import comfy, workflows

        out = self._build({"prompt": "p", "seed": 7}, {"images": ["a.png"], "audios": ["d.wav"]})
        with mock.patch.object(comfy, "object_info", return_value={}):
            built, meta = workflows.build_workflow({
                "workflow_json": out["body"]["workflow_json"],
                "type": out["body"]["type"], "params": out["body"]["params"]})
        self.assertTrue(meta["inline"])
        self.assertEqual(built["9000"]["inputs"]["image"], "a.png")
        self.assertEqual(built["9060"]["inputs"]["audio"], "d.wav")
        self.assertEqual(built["138"]["inputs"]["value"], "p")
        self.assertEqual(built["129"]["inputs"]["noise_seed"], 7)
        self.assertEqual(built["132"]["inputs"]["value"], 4.0, "没给时长就不动原来的旋钮")

    def test_compose_falls_back_to_the_inline_graph_only_when_the_tool_is_missing(self):
        payload = {"class": "video", "tool": "canvas/GG-MV-30S-768.json",
                   "values": {"prompt": "p"},
                   "refs": {"images": ["a.png"], "audios": ["d.wav"]},
                   "node": {"id": "H3-B", "type": "minimax",
                            "workflow": "canvas/GG-MV-30S-768.json",
                            "workflowInline": json.loads(json.dumps(self.GRAPH))}}
        res = client.post("/api/canvas/resources/compose", json=payload)
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertTrue(data.get("inline"))
        self.assertEqual(data["body"]["params"]["9000"]["image"], "a.png")
        # 没有内嵌图：仍旧如实报「目录里没有」，不猜
        bare = dict(payload, node={"id": "N", "type": "minimax", "workflow": "canvas/GG-MV-30S-768.json"})
        bad = client.post("/api/canvas/resources/compose", json=bare)
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["detail"]["code"], "tool_unknown")
        # 目录里有的模板照旧走契约那条路（不被这条兜底抢走）
        from app import inline_compose

        with mock.patch.object(inline_compose, "build", side_effect=AssertionError("不该兜底")) as spy:
            ok = client.post("/api/canvas/resources/compose", json={
                "class": "video", "tool": "canvas/WF-14-h3-lipsync-canvas.json",
                "values": {"prompt": "p", "duration": 8, "aspect_ratio": "16:9", "megapixels": 0.7},
                "refs": {"images": [], "audios": []},
                "node": {"id": "N", "type": "minimax",
                         "workflow": "canvas/WF-14-h3-lipsync-canvas.json",
                         "workflowInline": json.loads(json.dumps(self.GRAPH))}})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertFalse(ok.json().get("inline"))
        spy.assert_not_called()


class SubmitOutputTargetTests(unittest.TestCase):
    """提交时必须钉住「哪个节点负责落盘」。

    2026-11-28 全量实跑 13 个工作流时发现：08 号放大模板里 `easy
    imageSizeByLongerSide`（2 号）也声明了 OUTPUT_NODE，ComfyUI 就把它当唯一输出，
    只执行到尺寸计算就收工 —— 3 秒「成功」、零产物，VOSR2 与 SaveImage 全没跑。
    带 `partial_execution_targets` 显式指定 SaveImage 之后才正常出 4096 图。
    """

    SAVE_GRAPH = {
        "2": {"class_type": "easy imageSizeByLongerSide", "inputs": {}},
        "17": {"class_type": "SaveImage", "inputs": {"images": ["16", 0]}},
        "148": {"class_type": "VHS_VideoCombine",
                "inputs": {"images": ["920", 0], "format": "video/h264-mp4"}},
    }

    def _payload(self, graph):
        from app import comfy

        box = {}

        class FakeResp:
            status_code = 200

            def json(self):
                return {"prompt_id": "pid-1"}

        class FakeClient:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, path, json=None):  # noqa: A002 - 对齐 requests 的签名
                box["path"] = path
                box["payload"] = json
                return FakeResp()

        with mock.patch.object(comfy, "_client", lambda *a, **k: FakeClient()):
            comfy.submit(graph, "unit-client")
        return box

    def test_only_save_nodes_are_pinned_as_targets(self):
        box = self._payload(json.loads(json.dumps(self.SAVE_GRAPH)))
        self.assertEqual(box["path"], "/prompt")
        self.assertEqual(sorted(box["payload"]["partial_execution_targets"]), ["148", "17"])

    def test_no_save_node_means_no_interference(self):
        graph = {"2": {"class_type": "easy imageSizeByLongerSide", "inputs": {}}}
        box = self._payload(graph)
        self.assertNotIn("partial_execution_targets", box["payload"],
                         "认不出落盘节点就别干预，交回 ComfyUI 自己的判定")


class ExchangeBindTests(Base):
    """互通页「绑定到画布节点」的回归：清单口径、乐观锁、停用/回收站守卫。"""

    NODES = (
        {"id": "gen-img", "type": "image", "imageModel": FX_IMAGE, "w": 384, "h": 384},
        {"id": "gen-video", "type": "minimax"},
        {"id": "asset-card", "type": "image", "nodeKind": "asset",
         "images": [{"url": "asset.png"}]},
        {"id": "text-note", "type": "text"},
    )

    def _canvas_with_nodes(self) -> str:
        cid = self.make_canvas("绑定清单")["id"]
        for node in self.NODES:
            res = client.post(f"/api/canvases/{cid}/nodes", json=node)
            self.assertEqual(res.status_code, 200, res.text)
        return cid

    def _node(self, cid: str, nid: str) -> dict:
        nodes = client.get(f"/api/canvases/{cid}").json()["canvas"]["nodes"]
        return next(item for item in nodes if item["id"] == nid)

    def test_sources_separates_bind_targets_from_export_nodes(self):
        from app import workflow_exchange

        cid = self._canvas_with_nodes()
        src = workflow_exchange.sources()
        targets = {n["node_id"]: n for n in src["bind_targets"]
                   if n["canvas_id"] == cid}
        exported = {n["node_id"] for n in src["canvas_nodes"]
                    if n["canvas_id"] == cid}
        self.assertEqual(targets["gen-img"]["output_kind"], "image")
        self.assertEqual(targets["gen-video"]["output_kind"], "video")
        self.assertNotIn("asset-card", targets)
        self.assertNotIn("text-note", targets)
        # 没绑过模型的生成节点能绑，却不能当导出来源（旧实现把它俩混成一份）
        self.assertNotIn("gen-img", exported)
        self.assertNotIn("gen-video", exported)
        self.assertEqual(src["totals"]["bind_targets"], len(src["bind_targets"]))

    def test_bind_patches_single_node_and_honors_optimistic_lock(self):
        from app import workflow_exchange

        cid = self._canvas_with_nodes()
        old = client.get(f"/api/canvases/{cid}").json()["canvas"]["updated_at"]
        out = workflow_exchange.bind(cid, "gen-img", FX_IMAGE)
        self.assertTrue(out["ok"])
        self.assertEqual(out["base_updated_at"], old)
        self.assertGreater(out["updated_at"], 0)
        self.assertEqual(self._node(cid, "gen-img")["customModel"]["id"], FX_IMAGE)
        self.assertIsNone(self._node(cid, "gen-video").get("customModel"))

        # 过期基线：抛冲突而不是把别人刚保存的内容盖掉
        with self.assertRaises(workflow_exchange.ExchangeError) as ctx:
            workflow_exchange.bind(cid, "gen-img", FX_EDIT, base_updated_at=1)
        self.assertIn("别处被改过", str(ctx.exception))
        self.assertEqual(self._node(cid, "gen-img")["customModel"]["id"], FX_IMAGE)

    def test_bind_rejects_disabled_model_and_trashed_canvas(self):
        from unittest.mock import patch

        from app import workflow_exchange

        cid = self._canvas_with_nodes()
        disabled = {"id": FX_IMAGE, "label": "夹具", "kind": "image",
                    "enabled": False}
        with patch("app.workflow_exchange.gen_catalog.model", return_value=disabled):
            with self.assertRaises(workflow_exchange.ExchangeError) as ctx:
                workflow_exchange.bind(cid, "gen-img", FX_IMAGE)
        self.assertIn("已停用", str(ctx.exception))
        self.assertIsNone(self._node(cid, "gen-img").get("customModel"))

        res = client.delete(f"/api/canvases/{cid}")
        self.assertEqual(res.status_code, 200, res.text)
        with self.assertRaises(workflow_exchange.ExchangeError) as ctx:
            workflow_exchange.bind(cid, "gen-img", FX_IMAGE)
        self.assertIn("回收站", str(ctx.exception))

    def test_bind_route_translates_lock_conflict_to_400(self):
        cid = self._canvas_with_nodes()
        res = client.post("/api/workflow-exchange/bind", json={
            "canvas_id": cid, "node_id": "gen-img",
            "model_id": FX_IMAGE, "base_updated_at": 1})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("别处被改过", str(res.json()["detail"]))
        res = client.post("/api/workflow-exchange/bind", json={
            "canvas_id": cid, "node_id": "gen-img", "model_id": FX_IMAGE})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["model_id"], FX_IMAGE)


class WorkflowRegistryTests(Base):
    """内置工作流能力矩阵：生图 / 生视频绑定、切默认、恢复内置、配置导入合并。"""

    def setUp(self):
        super().setUp()
        # 注册表清零。目录不能跟着删：目录现在完全由数据文件构成（代码里一条
        # 内置都没有），删文件等于删光模型 —— 恢复夹具基线即可。
        from app import workflow_registry
        if workflow_registry._file().is_file():
            workflow_registry._file().unlink()
        # 无条件恢复：前面的类（应用归属测试）会往目录里塞种子模型，
        # 只有「缺 fx-image 才补」判断挡不住这种新增，计数断言会漂移。
        _bootstrap_fixture_catalog()

    def _slot(self, data, slot_id):
        return next(row for row in data["slots"] if row["id"] == slot_id)

    def test_status_advertises_registry(self):
        features = client.get("/api/status").json()["features"]
        self.assertIn("workflow-registry", features)
        self.assertIn("canvas-transfer", features)

    def test_core_generation_slots_have_uploaded_bindings(self):
        """能力矩阵的候选完全来自上传：T2I / I2I / 视频槽都有绑定与默认。"""
        data = client.get("/api/workflow-registry").json()
        self.assertEqual(data["totals"]["slots"], 11)
        # 至少包含全部夹具条目；同类的其它用例会往目录里再播种，不锁死总数
        self.assertGreaterEqual(data["totals"]["builtin"], 5)
        self.assertEqual(data["link_mode"], "exchange")
        group_names = [g["name"] for g in data["groups"]]
        self.assertTrue(any("核心生成" in name for name in group_names))
        self.assertTrue(any("工具增强" in name for name in group_names))
        for slot_id in ("t2i", "i2i", "omniVideo"):
            slot = self._slot(data, slot_id)
            self.assertEqual(slot["group"], "core", slot_id)
            self.assertTrue(slot["items"], slot_id + " 必须有候选")
            current = [item for item in slot["items"] if item["is_default"]]
            self.assertEqual(len(current), 1, slot_id + " 必须有且只有一个默认")
            self.assertTrue(current[0]["size_label"], slot_id + " 要显示文件大小")
            self.assertTrue(current[0]["source"].endswith(".json"))
            self.assertTrue(slot["desc"], slot_id + " 要有调用时机说明")

    def test_switching_default_changes_generation_binding(self):
        """在设置页切「文生图」默认 → 画布生成链路立刻走新工作流。"""
        before_img = gen_catalog.default_model("image")["id"]
        data = client.get("/api/workflow-registry").json()
        t2i = self._slot(data, "t2i")
        alt_img = next(item for item in t2i["items"] if not item["is_default"])["id"]

        res = client.post("/api/workflow-registry/default",
                          json={"slot": "t2i", "item_id": alt_img})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(gen_catalog.default_model("image")["id"], alt_img)

        # 恢复：回到切换前的绑定
        res = client.post("/api/workflow-registry/reset", json={"slot": "t2i"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(gen_catalog.default_model("image")["id"], before_img)

    def test_add_custom_item_and_reset(self):
        data = client.get("/api/workflow-registry").json()
        source = data["available"][0]["name"]
        res = client.post("/api/workflow-registry/items", json={
            "slot": "t2i", "name": "我的文生图", "source": source,
            "description": "测试用"})
        self.assertEqual(res.status_code, 200, res.text)
        item_id = res.json()["item"]["id"]
        self.assertTrue(item_id.startswith("custom/"))
        slot = self._slot(client.get("/api/workflow-registry").json(), "t2i")
        self.assertTrue(any(item["id"] == item_id and not item["is_builtin"]
                            for item in slot["items"]))
        # 自定义项也能被设为默认，但 default_model 不会误把它当模型 id
        res = client.post("/api/workflow-registry/default",
                          json={"slot": "t2i", "item_id": item_id})
        self.assertEqual(res.status_code, 200, res.text)
        from app import gen_catalog, workflow_registry
        self.assertEqual(workflow_registry.default_for_kind("image"), "")
        self.assertTrue(gen_catalog.default_model("image"))
        # 恢复内置：自定义项被清掉
        client.post("/api/workflow-registry/reset", json={"slot": "t2i"})
        self.assertFalse(client.get("/api/workflow-registry").json()["totals"]["custom"])

    def test_config_export_import_merges_without_clobbering(self):
        """升级/导入只补新增，不覆盖已有自定义项与用户选中的默认。"""
        data = client.get("/api/workflow-registry").json()
        source = data["available"][0]["name"]
        added = client.post("/api/workflow-registry/items", json={
            "slot": "i2i", "name": "自定义图生图", "source": source}).json()["item"]
        exported = client.get("/api/workflow-registry/export").json()
        self.assertEqual(exported["format"], "libtvs-workflow-registry")
        self.assertEqual(len(exported["custom"]), 1)

        res = client.post("/api/workflow-registry/import", json=exported)
        self.assertEqual(res.status_code, 200, res.text)
        after = client.get("/api/workflow-registry").json()
        self.assertEqual(after["totals"]["custom"], 1)  # 不是 2，不重复追加
        self.assertEqual(client.get("/api/workflow-registry/export").json()["custom"],
                         exported["custom"])
        res = client.post("/api/workflow-registry/import",
                          json={"format": "not-ours", "custom": []})
        self.assertEqual(res.status_code, 400, res.text)

    def test_clear_all_backs_up_then_blanks_state(self):
        """全部清空：先落备份（可用导入找回），再把 defaults/custom/hidden/promoted 清零。"""
        from app import config
        data = client.get("/api/workflow-registry").json()
        source = data["available"][0]["name"]
        client.post("/api/workflow-registry/items",
                    json={"slot": "t2i", "name": "清空前的自定义", "source": source})
        alt = next(i["id"] for i in self._slot(data, "t2i")["items"] if not i["is_default"])
        client.post("/api/workflow-registry/default", json={"slot": "t2i", "item_id": alt})
        exported = client.get("/api/workflow-registry/export").json()

        res = client.post("/api/workflow-registry/clear-all")
        self.assertEqual(res.status_code, 200, res.text)
        out = res.json()
        self.assertTrue(out["ok"] and out["backup"], out)

        # 状态已清零
        after = client.get("/api/workflow-registry").json()
        self.assertEqual(after["totals"]["custom"], 0)
        state = client.get("/api/workflow-registry/export").json()
        self.assertEqual(state["custom"], [])
        self.assertEqual(state["defaults"], {})

        # 备份文件在临时 DATA_DIR，内容与清空前一致；灌回导入能复原
        backup = config.DATA_DIR / out["backup"]
        self.assertTrue(backup.is_file(), out["backup"])
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8"))["custom"],
                         exported["custom"])
        res = client.post("/api/workflow-registry/import", json=exported)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(client.get("/api/workflow-registry").json()["totals"]["custom"], 1)

        # 清空后再清一次：依然成功（备份空状态），不报错
        res = client.post("/api/workflow-registry/clear-all")
        self.assertEqual(res.status_code, 200, res.text)

    def test_hide_filters_lists_but_keeps_id_resolution(self):
        """隐藏只摘列表：/api/gen/models 与 /api/apps?scope=all 看不到，
        但 gen_catalog.model(id) 仍解析得到（老画布绑定 / 任务提交不受影响）。"""
        from app import gen_catalog
        target = next(m["id"] for m in client.get("/api/gen/models").json()["models"]
                      if m.get("source_kind") in ("builtin", "imported", "cloud"))
        res = client.post("/api/workflow-registry/hide",
                          json={"item_id": target, "hidden": True})
        self.assertEqual(res.status_code, 200, res.text)
        after = client.get("/api/gen/models").json()["models"]
        self.assertNotIn(target, [m["id"] for m in after])
        self.assertIsNotNone(gen_catalog.model(target), "按 id 解析必须保留隐藏模型")
        all_apps = client.get("/api/apps?scope=all").json()
        self.assertEqual(all_apps["scope"], "all")
        self.assertIn(target, [a["id"] for a in all_apps["hidden"]])
        self.assertNotIn(target, [a["id"] for a in all_apps["apps"]])
        self.assertGreaterEqual(all_apps["totals"]["hidden"], 1)
        # 旧口径仍是用户应用（不被内置卡片污染）
        self.assertNotIn(target, [a["id"] for a in client.get("/api/apps").json()["apps"]])
        res = client.post("/api/workflow-registry/hide",
                          json={"item_id": target, "hidden": False})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIn(target, [m["id"] for m in client.get("/api/gen/models").json()["models"]])
        self.assertEqual(client.post("/api/workflow-registry/hide",
                                     json={"item_id": "nope", "hidden": True}).status_code, 404)

    def test_apps_scope_all_covers_uploaded(self):
        """统一管控口径：上传条目全在一张清单，且带默认标记。"""
        data = client.get("/api/apps?scope=all").json()
        kinds = {a["source_kind"] for a in data["apps"]}
        self.assertIn("imported", kinds, kinds)
        self.assertTrue(any(a["is_default"] for a in data["apps"]))
        self.assertTrue(any(a["slot"] for a in data["apps"]))
        self.assertEqual(client.get("/api/apps").json()["scope"], "apps")

    def test_bad_slot_and_unknown_item_are_rejected(self):
        self.assertEqual(client.post("/api/workflow-registry/default",
                                     json={"slot": "nope", "item_id": "x"}).status_code, 400)
        self.assertEqual(client.post("/api/workflow-registry/default",
                                     json={"slot": "t2i", "item_id": "nope"}).status_code, 404)
        self.assertEqual(client.post("/api/workflow-registry/items", json={
            "slot": "t2i", "name": "x", "source": "../../etc/passwd.json"}).status_code, 400)
        self.assertEqual(client.post("/api/workflow-registry/reset",
                                     json={"slot": "nope"}).status_code, 400)

    def _seed_imported_model(self):
        """在临时目录里造一条「用户导入」的模型（custom/ 前缀 + imported 能力 + params）。"""
        from app import config
        path = config.GEN_CATALOG_FILE
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        row = {
            "id": "custom/uploaded-t2i", "provider": "comfy-local", "kind": "image",
            "mode": "image", "label": "用户上传的文生图",
            "workflow": "imported/uploaded-t2i.json",
            "capabilities": {"imported": True},
            "params": {"prompt": {}, "steps": {}, "seed": {}, "width": {}},
        }
        raw["models"] = [m for m in (raw.get("models") or [])
                         if str(m.get("id")) != row["id"]] + [row]
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return row["id"]

    def test_imported_model_enters_matrix_with_own_params(self):
        """用户上传/导入的工作流进入能力矩阵，带自己的参数列表，标「已接入」。"""
        mid = self._seed_imported_model()
        data = client.get("/api/workflow-registry").json()
        self.assertIn("workflow-promote", data["features"])
        self.assertGreaterEqual(data["totals"]["imported"], 1)
        slot = next(s for s in data["slots"] if s["id"] == "t2i")
        hit = next(i for i in slot["items"] if i["id"] == mid)
        self.assertEqual(hit["origin"], "imported")
        self.assertFalse(hit["is_builtin"])
        self.assertEqual(set(hit["params"]), {"prompt", "steps", "seed", "width"})
        # 云端模型不该被兜底规则误收进 t2i
        self.assertFalse(any("kling" in i["id"] for i in slot["items"]))

    def test_promote_demote_builtin_roundtrip(self):
        """设为内置 → 出现在内置清单、可设为默认、绑定生效；取消内置回退。"""
        from app import gen_catalog
        mid = self._seed_imported_model()
        res = client.post("/api/workflow-registry/promote", json={"item_id": mid})
        self.assertEqual(res.status_code, 200, res.text)
        data = client.get("/api/workflow-registry").json()
        self.assertEqual(data["totals"]["promoted"], 1)
        slot = next(s for s in data["slots"] if s["id"] == "t2i")
        hit = next(i for i in slot["items"] if i["id"] == mid)
        self.assertTrue(hit["promoted"] and hit["is_builtin"])
        self.assertEqual(hit["origin"], "builtin")
        # 转内置后设为默认，生成链路必须真的用它（custom/ 前缀 bug 回归）
        self.assertEqual(client.post("/api/workflow-registry/default",
                                     json={"slot": "t2i", "item_id": mid}).status_code, 200)
        self.assertEqual(gen_catalog.default_model("image")["id"], mid)
        # /api/gen/models 把 promoted 透给画布提示词编辑器
        rows = client.get("/api/gen/models").json()["models"]
        self.assertTrue(next(m for m in rows if m["id"] == mid)["promoted"])
        # 取消内置
        self.assertEqual(client.post("/api/workflow-registry/demote",
                                     json={"item_id": mid}).status_code, 200)
        after = client.get("/api/workflow-registry").json()
        self.assertEqual(after["totals"]["promoted"], 0)
        hit2 = next(i for i in next(s for s in after["slots"] if s["id"] == "t2i")["items"]
                    if i["id"] == mid)
        self.assertEqual(hit2["origin"], "imported")

    def test_promoted_custom_item_survives_reset(self):
        """用户「设为内置」的自定义项是资产，恢复出厂不该把它删掉。"""
        data = client.get("/api/workflow-registry").json()
        source = data["available"][0]["name"]
        cid = client.post("/api/workflow-registry/items", json={
            "slot": "t2i", "name": "要转内置的工作流", "source": source}).json()["item"]["id"]
        client.post("/api/workflow-registry/promote", json={"item_id": cid})
        self.assertEqual(client.post("/api/workflow-registry/reset",
                                     json={"slot": "t2i"}).status_code, 200)
        after = client.get("/api/workflow-registry").json()
        slot = next(s for s in after["slots"] if s["id"] == "t2i")
        self.assertTrue(any(i["id"] == cid and i["promoted"] for i in slot["items"]),
                        "恢复出厂把用户转内置的资产删掉了")

    def test_config_export_carries_promoted(self):
        mid = self._seed_imported_model()
        client.post("/api/workflow-registry/promote", json={"item_id": mid})
        exported = client.get("/api/workflow-registry/export").json()
        self.assertIn(mid, exported["promoted"])
        # 合并导入不重复追加
        res = client.post("/api/workflow-registry/import", json=exported)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(client.get("/api/workflow-registry").json()["totals"]["promoted"], 1)


class PluginAppOwnershipTests(unittest.TestCase):
    """插件拥有的 AI 应用：出入参契约、归属、上下架与示例包。"""

    def setUp(self) -> None:
        config.ensure_dirs()
        self.path = Path(config.GEN_CATALOG_FILE)
        self.original = self.path.read_bytes() if self.path.is_file() else None

    def tearDown(self) -> None:
        if self.original is None:
            self.path.unlink(missing_ok=True)
        else:
            self.path.write_bytes(self.original)

    def _seed(self, appid, model_id):
        from app import plugin_apps
        self.path.write_text(json.dumps({"models": [
            {"id": model_id, "provider": "comfy-local", "kind": "image",
             "label": "测试应用", "workflow": "imported/x.json", "params": {}}]},
            ensure_ascii=False), encoding="utf-8")
        plugin_apps.attach(appid, model_id, None)

    def test_app_schema_normalizes_standard_inputs(self):
        from app import app_schema
        app = app_schema.normalize({"output_kind": "image"})
        self.assertEqual([row["key"] for row in app["inputs"][:4]],
                         ["prompt", "negative_prompt", "orientation", "aspect_ratio"])
        self.assertIn("resolution", [row["key"] for row in app["inputs"]])
        self.assertEqual(app["outputs"][0]["kind"], "image")
        self.assertTrue(app["inputs"][0]["required"])
        video = app_schema.normalize({"output_kind": "video"})
        self.assertIn("duration_seconds", [row["key"] for row in video["inputs"]])

    def test_app_schema_rejects_unknown_and_reserved(self):
        from app import app_schema
        for bad in ({"output_kind": "3d"}, {"inputs": ["not_a_field"]},
                    {"params": {"prompt": {"type": "text"}}}):
            with self.assertRaises(app_schema.SchemaError):
                app_schema.normalize(bad)

    def test_catalog_patch_keeps_reserved_fields_out(self):
        from app import app_schema
        app = app_schema.normalize({
            "output_kind": "image", "loras": [{"name": "胶片", "strength": 0.7}],
            "params": {"steps": {"type": "number", "label": "步数"}}})
        patch = app_schema.catalog_patch(app)
        keys = set(patch["params"])
        for key in ("negative_prompt", "orientation", "aspect_ratio", "lora", "steps"):
            self.assertIn(key, keys)
        for key in ("prompt", "resolution", "ref_image"):
            self.assertNotIn(key, keys)
        self.assertEqual(patch["params"]["lora"]["options"], ["胶片"])

    def test_owned_app_disappears_when_disabled(self):
        from app import gen_catalog, plugin_apps
        appid = "unit.owner"
        model_id = "custom/" + plugin_apps.namespace(appid) + "t2i"
        self._seed(appid, model_id)
        self.assertIn(model_id, [row["id"] for row in gen_catalog.models()])
        self.assertEqual(plugin_apps.set_enabled(appid, False)["changed"], 1)
        self.assertNotIn(model_id, [row["id"] for row in gen_catalog.models()])
        plugin_apps.set_enabled(appid, True)
        self.assertIn(model_id, [row["id"] for row in gen_catalog.models()])

    def test_cross_appid_revoke_is_rejected(self):
        from app import plugin_apps
        appid = "unit.alpha"
        model_id = "custom/" + plugin_apps.namespace(appid) + "t2i"
        self._seed(appid, model_id)
        with self.assertRaises(plugin_apps.AppOwnerError):
            plugin_apps.revoke("unit.beta", model_id)
        self.assertEqual(plugin_apps.list_apps(appid)["total"], 1)

    def test_example_package_declares_apps_contract(self):
        folder = ROOT / "examples/plugins/comfyui-console"
        mf = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        for perm in ("apps.import", "apps.list", "apps.revoke"):
            self.assertIn(perm, mf["permissions"])
        decl = json.loads((folder / "config/apps/t2i.json").read_text(encoding="utf-8"))
        for key in ("prompt", "negative_prompt", "orientation",
                    "aspect_ratio", "resolution", "lora"):
            self.assertIn(key, decl["inputs"])
        js = (folder / "ui/app.js").read_text(encoding="utf-8")
        for token in ("apps.list", "apps.revoke", "workflows/sample-t2i.json"):
            self.assertIn(token, js)


class AppsTests(Base):
    """AI 应用库：导入模型自动按产物类型成应用、分类字段、promoted 透出。"""

    def setUp(self):
        super().setUp()
        self._clean()

    def tearDown(self):
        # 用例往 gen_catalog.json 写过种子数据，必须清掉，否则按类字母序后跑的
        # GenCatalogTests 会数到多出来的模型（27 → 28）
        self._clean()

    def _clean(self):
        from app import config, workflow_registry
        for path in (workflow_registry._file(), config.GEN_CATALOG_FILE):
            if path.is_file():
                path.unlink()

    def _seed(self, mid, kind="image", mode="image", **extra):
        from app import config
        path = config.GEN_CATALOG_FILE
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        row = {"id": mid, "provider": "comfy-local", "kind": kind, "mode": mode,
               "label": mid.split("/")[-1], "workflow": "imported/x.json",
               "capabilities": {"imported": True},
               "params": {"prompt": {}, "seed": {}}, **extra}
        raw["models"] = [m for m in (raw.get("models") or [])
                         if str(m.get("id")) != mid] + [row]
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        return mid

    def test_imported_models_become_apps_grouped_by_category(self):
        self._seed("custom/app-image", "image", "image",
                   description="出图应用", tags=["海报", "电商"],
                   cover="/assets/output/demo.png")
        self._seed("custom/app-video", "video-generic", "video", description="出片应用")
        self._seed("custom/app-audio", "audio", "audio", description="出声应用")
        # 出厂内置 / 云端不算用户应用
        self._seed("img/krea2-t2i", "image", "image")
        data = client.get("/api/apps").json()
        self.assertEqual(data["mode"], "full")
        self.assertEqual(data["totals"]["apps"], 3)   # 只收 custom/*
        self.assertEqual(data["totals"]["by_category"],
                         {"image": 1, "video": 1, "audio": 1, "text": 0, "multimodal": 0})
        self.assertEqual(len(data["groups"]), 5)
        by_id = {a["id"]: a for a in data["apps"]}
        img = by_id["custom/app-image"]
        self.assertEqual(img["category"], "image")
        self.assertEqual(img["description"], "出图应用")
        self.assertEqual(img["tags"], ["海报", "电商"])
        self.assertEqual(img["cover"], "/assets/output/demo.png")
        # prompt 独占提示词框，不算「参数表单」里的控件 → 只剩 seed 一项
        self.assertEqual(img["params_count"], 1)
        self.assertIn("海报", data["tags"])

    def test_promoted_app_is_flagged(self):
        self._seed("custom/app-promo", "image", "image")
        self.assertFalse(client.get("/api/apps").json()["apps"][0]["promoted"])
        self.assertEqual(client.post("/api/workflow-registry/promote",
                                     json={"item_id": "custom/app-promo"}).status_code, 200)
        data = client.get("/api/apps").json()
        self.assertTrue(data["apps"][0]["promoted"])
        self.assertEqual(data["totals"]["promoted"], 1)

    def test_params_count_matches_visible_controls(self):
        """卡片「N 参数」只数应用页真正会渲染的项：排除素材槽 / prompt / 隐藏项。"""
        from app.apps import _visible_param_count
        model = {
            "params": {
                "prompt": {"type": "text"}, "seed": {"type": "number"},
                "width": {"type": "number"}, "resolution": {"type": "select"},
                "ref_image_1": {"type": "text"}, "ref_image_2": {"type": "text"},
                "ref_audio_1": {"type": "image"}, "hidden_one": {"type": "number"},
            },
            "inputs": {"images": {"slots": ["ref_image_1", "ref_image_2"]},
                       "audios": {"slots": ["ref_audio_1"]}},
            "panel": {"hidden": ["hidden_one"]},
        }
        # seed / width / resolution = 3；prompt、两个图片槽、一个音频槽、hidden 都不算
        self.assertEqual(_visible_param_count(model), 3)

    def test_external_delete_target_splits_provider_store_and_legacy(self):
        """外部应用删哪套登记由服务端给：provider_store 走模型接入接口，老外部 API 走旧接口。

        回归 bug：两类应用在应用库都标 external=true，前端一律打 /api/external-models，
        provider_store 那批（协议 v2）在 external_models.json 里根本不存在 → 404 删不掉。
        """
        from app import apps as apps_mod

        # 模型接入页登记（协议 v2 / pinned.source=provider）→ model-provider
        provider_row = apps_mod._app_of({
            "id": "a2afans-gpt2/image-2", "provider": "a2afans-gpt2",
            "source_kind": "external", "protocol_v2": True,
            "pinned": {"source": "provider", "rev": "provider-store"},
        }, set())
        self.assertEqual(provider_row["external"], True)
        self.assertEqual(provider_row["delete_mode"], "purge")
        self.assertEqual(provider_row["delete_target"], "model-provider")

        # 只有 pinned.source=provider（没写 protocol_v2）也要认
        by_pin = apps_mod._app_of({
            "id": "v/some-model", "provider": "v", "source_kind": "external",
            "pinned": {"source": "provider"},
        }, set())
        self.assertEqual(by_pin["delete_target"], "model-provider")

        # 老外部 API 登记 → external-api
        legacy = apps_mod._app_of({
            "id": "old-ext/model", "provider": "old-ext", "source_kind": "external",
        }, set())
        self.assertEqual(legacy["delete_target"], "external-api")

        # provider 前缀和 id 对不上（无法安全拆出 model_name）→ 兜底旧接口
        mismatch = apps_mod._app_of({
            "id": "orphan-model", "provider": "somewhere", "source_kind": "external",
            "protocol_v2": True,
        }, set())
        self.assertEqual(mismatch["delete_target"], "external-api")

        # 非 external 的应用不给删除目标
        local = apps_mod._app_of({"id": "builtin/x", "source_kind": "builtin"}, set())
        self.assertEqual(local["delete_target"], "")

    def test_app_exposes_registry_slot_for_deep_link(self):
        """转内置成功卡要能深链到正确的能力槽位（t2i / omniVideo）。"""
        from app import config
        path = config.GEN_CATALOG_FILE
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        rows = [
            {"id": "custom/app-image", "provider": "comfy-local", "kind": "image",
             "mode": "image", "label": "出图", "workflow": "imported/x.json",
             "capabilities": {"imported": True}, "params": {"prompt": {}, "seed": {}}},
            {"id": "custom/app-video", "provider": "comfy-local", "kind": "video-generic",
             "mode": "video", "label": "出片", "workflow": "imported/y.json",
             "capabilities": {"imported": True}, "params": {"prompt": {}, "seed": {}}},
        ]
        raw["models"] = rows
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        by_id = {a["id"]: a for a in client.get("/api/apps").json()["apps"]}
        self.assertEqual(by_id["custom/app-image"]["slot"], "t2i")
        self.assertEqual(by_id["custom/app-video"]["slot"], "omniVideo")
        # 参数数不再把素材槽算进来（这里只有 prompt + seed → 1 个可见控件）
        self.assertEqual(by_id["custom/app-image"]["params_count"], 1)

    def test_disabled_app_is_not_flagged_enabled(self):
        self._seed("custom/app-off", "image", "image", enabled=False)
        app = client.get("/api/apps").json()["apps"][0]
        self.assertFalse(app["enabled"])


class VideoPresetsTests(Base):
    """统一视频模型选择器：用途推断 / 分组 / 默认 / 排除放大类。"""

    def test_purpose_inference(self):
        from app import gen_catalog
        p = gen_catalog._video_purpose
        self.assertEqual(p({"id": "kling-v2.6-std-t2v", "label": "可灵 文生视频",
                            "mode": "text", "capability": "video"}), "t2v")
        self.assertEqual(p({"id": "kling-v2.6-pro-i2v", "label": "图生视频",
                            "mode": "image", "capability": "video"}), "i2v")
        self.assertEqual(p({"id": "kling-v2.5-turbo-pro-i2v", "label": "图生视频（首尾帧）",
                            "capability": "video"}), "i2v")
        self.assertEqual(p({"id": "h3/wf14-lipsync", "label": "口型贴轨",
                            "capability": "video"}), "lipsync")
        self.assertEqual(p({"id": "h3/wf15-anchor", "label": "接续帧",
                            "capability": "video"}), "anchor")
        self.assertEqual(p({"id": "h3/wf13-lossless", "label": "无损融合",
                            "capability": "video"}), "general")
        self.assertEqual(p({"id": "foo/x", "label": "x", "capability": "image"}), "")
        # 外部模型可显式声明用途
        self.assertEqual(p({"id": "foo/x", "capability": "video", "purpose": "i2v"}), "i2v")

    def test_presets_groups_and_default(self):
        """选择器骨架不变：分组固定六个，条目按用途落组；云端清空后只剩本地。"""
        from app import gen_catalog
        p = gen_catalog.video_presets()
        self.assertEqual({g["id"] for g in p["groups"]},
                         {"t2v", "i2v", "r2v", "lipsync", "anchor", "general"})
        items = [m for g in p["groups"] for m in g["models"]]
        self.assertEqual(len(items), p["totals"]["models"])
        self.assertTrue(items)
        # 放大类不是生成，不进选择器
        self.assertTrue(all("upscale" not in str(m["kind"]) for m in items))
        for m in items:
            self.assertTrue(m["purpose"] and m["source_kind"] and m["billing"])
            self.assertTrue(m["workflow"], m)
        self.assertTrue(all(m["source_kind"] in ("imported", "builtin") for m in items))
        self.assertEqual(len([m for m in items if m["default"]]), 1)
        self.assertTrue(next(m for m in items if m["default"])["recommended"])

    def test_purpose_filter(self):
        from app import gen_catalog
        rows = gen_catalog.models(capability="video", purpose="general")
        self.assertTrue(rows)
        self.assertTrue(all(r["purpose"] == "general" for r in rows))
        # 没有条目的用途返回空清单，而不是把别的用途混进来
        # （t2v / i2v / lipsync / anchor 现在内置清单都有条目，纯 r2v 只剩空集）
        self.assertEqual(gen_catalog.models(capability="video", purpose="r2v"), [])


class ExternalApiTests(Base):
    """外部 REST 模型：路径提取 / 模板渲染 / 契约校验 / 注册 / 提交与消耗回显。"""

    def setUp(self):
        super().setUp()
        from app import config, external_api
        self._old = config.EXTERNAL_MODELS_FILE
        config.EXTERNAL_MODELS_FILE = TEMP_ROOT / "external_models.json"
        self.ext = external_api
        self.ext.register("provider", {"id": "foo", "label": "Foo 云",
                                       "base": "https://api.foo.com"}, overwrite=True)

    def tearDown(self):
        from app import config
        # 清掉本类写入的配置，避免按类字母序后跑的其它测试读到外部模型
        try:
            (TEMP_ROOT / "external_models.json").unlink(missing_ok=True)
        except OSError:
            pass
        import shutil
        shutil.rmtree(TEMP_ROOT / "external_secrets", ignore_errors=True)
        config.EXTERNAL_MODELS_FILE = self._old

    def _model(self, **over):
        m = {"id": "foo/t2i", "provider": "foo", "label": "Foo 文生图",
             "capability": "image", "endpoint": "/v1/images", "billing": "credits",
             "credit_hint": "2 积分",
             "request": {"prompt": "{{prompt}}", "w": "{{params.width}}"},
             "response": {"mode": "sync", "urls": "data.images[].url",
                          "usage_path": "usage.coins"}}
        m.update(over)
        self.ext.register("model", m, overwrite=True)
        return m

    def test_walk_and_flatten(self):
        self.assertEqual(self.ext._walk({"a": {"b": [{"c": "u1"}, {"c": "u2"}]}}, "a.b[].c"),
                         ["u1", "u2"])
        self.assertEqual(self.ext._walk({"data": {"task_id": "t1"}}, "data.task_id"), "t1")

    def test_list_recent_filters_and_carries_audit(self):
        """任务审计的主动入口：按 model_id 过滤，行内带耗时与脱敏报文。"""
        from app import tasks
        self._model()
        self.assertIsInstance(tasks.list_recent("foo/t2i", 10), list)  # 空库也不炸
        task = tasks.submit({"type": "external", "provider": "external", "model_id": "foo/t2i",
                             "prompt": "一只猫", "params": {"model": "foo/t2i", "values": {}}})
        rows = tasks.list_recent("foo/t2i", 10)
        self.assertTrue(any(r["task_id"] == task["task_id"] for r in rows))
        row = next(r for r in rows if r["task_id"] == task["task_id"])
        self.assertEqual(row["prompt"], "一只猫")
        self.assertEqual(row["status"], "queued")
        self.assertIn("audit", row)
        # 其它模型查不到它
        self.assertFalse(any(r["task_id"] == task["task_id"]
                             for r in tasks.list_recent("foo/none", 10)))

    def test_audit_masking_and_clipping(self):
        """任务审计：报文留痕给用户排错，但敏感键与 sk- 形态必须脱敏，超长截断。"""
        # sk 串拼接构造：红线扫描器按字面匹配疑似凭据，测试数据不能写成那副模样
        sk_like = "sk-" + "abcdefgh12345678"
        body = {"prompt": "hi", "api_token": "TOKENVALUE123",
                "nested": {"secret_key": "SECRETVALUE456"},
                "note": "call " + sk_like + " now"}
        audit = self.ext.audit_request({"base": "https://a"},
                                       {"method": "POST", "endpoint": "/v1/x"}, body)
        self.assertEqual(audit["endpoint"], "POST https://a/v1/x")
        text = audit["body"]
        self.assertNotIn("TOKENVALUE123", text)
        self.assertNotIn("SECRETVALUE456", text)
        self.assertNotIn(sk_like, text)
        self.assertIn("***", text)
        self.assertIn("hi", text)  # 普通字段原样保留
        huge = {"data": "x" * 5000}
        self.assertTrue(self.ext.audit_response({"raw": huge}).endswith("已截断)"))
        self.assertLessEqual(len(self.ext.audit_response({"raw": huge})), 2100)

    def test_provider_direct_key_paste(self):
        """小白口径：Key 直接粘贴——明文进运行数据密钥文件（0600），配置只留引用，不回显。"""
        self.ext.register("provider", {"id": "bar", "label": "Bar 云",
                                       "base": "https://api.bar.com",
                                       "auth_key": "sk-secret-123",
                                       "auth_header": "Authorization",
                                       "auth_prefix": "Bearer "}, overwrite=True)
        raw = next(r for r in self.ext._load()["providers"] if r["id"] == "bar")
        self.assertNotIn("auth_key", raw)                 # 明文不进配置 JSON
        self.assertEqual(raw["auth_secret"], "bar.key")   # 只留文件引用
        secret = TEMP_ROOT / "external_secrets" / "bar.key"
        self.assertTrue(secret.is_file())
        self.assertIn("sk-secret-123", secret.read_text(encoding="utf-8"))
        # 摘要（给前端管理页）只回结构：没有 key，只有「配没配」
        prov = next(p for p in self.ext.config_summary()["providers"] if p["id"] == "bar")
        self.assertTrue(prov["configured"])
        for token in ("auth_key", "auth_secret", "sk-secret-123"):
            self.assertNotIn(token, json.dumps(prov))
        # 请求头真的带上 Bearer（执行期从密钥文件读）
        bar_raw = next(r for r in self.ext._load()["providers"] if r["id"] == "bar")
        headers = self.ext._headers(bar_raw)
        self.assertEqual(headers.get("Authorization"), "Bearer sk-secret-123")
        # env: 前缀仍走环境变量口径
        self.ext.register("provider", {"id": "baz", "base": "https://b", "auth_key": "env:BAZ_KEY"},
                          overwrite=True)
        row = next(r for r in self.ext._load()["providers"] if r["id"] == "baz")
        self.assertEqual(row.get("auth_env"), "BAZ_KEY")
        self.assertNotIn("auth_secret", row)
        self.assertEqual(self.ext._flatten(["http://a/1.png", ["http://b/2.png"]]),
                         ["http://a/1.png", "http://b/2.png"])

    def test_template_rendering(self):
        m = self._model()
        body = self.ext.build_body(self.ext.model_of(m["id"]), "一只猫", {"width": 512}, [])
        # v2.2：整串单占位符保类型（512 是 int），严格校验的外部 API 不接受 "512"
        self.assertEqual(body, {"prompt": "一只猫", "w": 512})

    def test_validation_rejects_bad_config(self):
        from app.external_api import ExternalError
        for bad in ({"model": {"id": "x", "provider": "foo", "capability": "image"}},
                    {"model": {"id": "x", "provider": "foo", "capability": "nope",
                               "endpoint": "/x", "response": {"mode": "sync", "urls": "u"}}},
                    {"model": {"id": "x", "provider": "foo", "endpoint": "/x",
                               "response": {"mode": "weird", "urls": "u"}}},
                    {"model": {"id": "x", "provider": "foo", "endpoint": "/x",
                               "billing": "nope", "response": {"mode": "sync", "urls": "u"}}}):
            with self.assertRaises(ExternalError):
                self.ext.validate(bad)

    def test_register_models_are_in_catalog_with_metadata(self):
        from app import gen_catalog
        self._model()
        self._model(id="foo/omni", capability="multimodal", billing="free",
                    response={"mode": "sync", "urls": "data.output.url"})
        rows = {r["id"]: r for r in gen_catalog.models()}
        self.assertEqual(rows["foo/t2i"]["capability"], "image")
        self.assertEqual(rows["foo/t2i"]["source_kind"], "external")
        self.assertEqual(rows["foo/t2i"]["billing"], "credits")
        self.assertEqual(rows["foo/t2i"]["provider_label"], "Foo 云")
        self.assertEqual(rows["foo/omni"]["capability"], "multimodal")
        self.assertEqual(rows["foo/omni"]["billing"], "free")
        # 筛选
        self.assertEqual([r["id"] for r in gen_catalog.models(source_kind="external",
                          capability="multimodal")], ["foo/omni"])
        # 上传条目也有元数据（source_kind=imported，本地免费）
        fx = next(r for r in gen_catalog.models() if r["id"] == FX_IMAGE)
        self.assertEqual((fx["source_kind"], fx["billing"]), ("imported", "free"))

    def test_providers_hide_key_and_carry_billing(self):
        from app import gen_api
        self.ext.register("provider", {"id": "secret", "label": "S", "base": "https://s.io",
                                       "auth_env": "SECRET_KEY"}, overwrite=True)
        rows = gen_api.providers()["providers"]
        s = next(r for r in rows if r["id"] == "secret")
        self.assertIn("api_key_env", s)
        self.assertNotIn("auth_env", s)
        self.assertNotIn("api_key", s)
        self.assertEqual(s["billing"], "credits")
        # 本地 ComfyUI provider 仍在，且不是密钥型
        local = next(r for r in rows if r["id"] == "comfy-local")
        self.assertNotIn("api_key_env", local)

    def test_external_request_and_narrow_mode(self):
        from app import gen_api, gen_catalog
        m = self._model()
        row = gen_catalog.model(m["id"])
        self.assertEqual(gen_api._narrow_mode(row), "cloud")
        req = gen_api._external_request(row, {"prompt": "hi", "params": {"w": 1},
                                              "refs": {"images": ["/assets/a.png"]}})
        self.assertEqual(req["type"], "external")
        self.assertEqual(req["provider"], "external")
        self.assertEqual(req["params"]["model"], m["id"])
        self.assertEqual(req["params"]["images"], ["/assets/a.png"])

    def test_config_summary_and_remove(self):
        self._model()
        summary = self.ext.config_summary()
        self.assertGreaterEqual(summary["totals"]["models"], 1)
        self.assertTrue(all("api_key_env" in p for p in summary["providers"]))
        self.ext.remove("model", "foo/t2i")
        self.assertIsNone(self.ext.model_of("foo/t2i"))

    def test_refs_follow_channel_style(self):
        """素材形态跟着渠道走：本地只认文件名，外部 API 要么 URL 要么 base64。

        画布上传落的是本地文件名，直接发给外部 API 只会得到「图片打不开」；
        这里验三件事：没公网基址自动内联 base64、配了基址发 URL、模板能指定形态。
        """
        from app import config
        png = TEMP_ROOT / "ref_style.png"
        png.parent.mkdir(parents=True, exist_ok=True)
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 40)
        old_input = getattr(config, "INPUT_DIR", None)
        old_base = config.PUBLIC_BASE_URL
        try:
            config.INPUT_DIR = png.parent
            model = self._model(request={
                "prompt": "{{prompt}}",
                "img": "{{refs.images.0}}",
                "img_url": "{{refs.images.0.url}}",
                "img_b64": "{{refs.images.0.b64}}",
            })

            config.PUBLIC_BASE_URL = ""
            self.assertEqual(self.ext.ref_style_of(model), "b64")
            refs = self.ext.prepare_refs(model, ["ref_style.png"])
            self.assertTrue(refs[0]["default"].startswith("data:image/png;base64,"))
            self.assertEqual(refs[0]["url"], "")
            body = self.ext.build_body(model, "hi", {}, refs)
            self.assertTrue(body["img"].startswith("data:image/png;base64,"))

            config.PUBLIC_BASE_URL = "https://demo.example.com"
            self.assertEqual(self.ext.ref_style_of(model), "url")
            refs = self.ext.prepare_refs(model, ["ref_style.png"])
            self.assertEqual(refs[0]["default"],
                             "https://demo.example.com/assets/input/ref_style.png")
            body = self.ext.build_body(model, "hi", {}, refs)
            self.assertEqual(body["img_url"], "https://demo.example.com/assets/input/ref_style.png")
            # 显式 .b64 仍然能拿到内联形态（有些 API 只要 base64）
            self.assertTrue(body["img_b64"].startswith("data:image/png;base64,"))
            # 审计报文不能把几 MB 的 base64 原样塞进去
            masked = self.ext._mask(body)["img_b64"]
            self.assertIn("base64 已省略", masked)
            self.assertLess(len(masked), 200)

            # 模型自己声明要哪种形态时，auto 让位
            model["ref_style"] = "name"
            self.assertEqual(self.ext.ref_style_of(model), "name")
            self.assertEqual(self.ext.prepare_refs(model, ["ref_style.png"])[0]["default"],
                             "ref_style.png")
        finally:
            config.PUBLIC_BASE_URL = old_base
            if old_input is not None:
                config.INPUT_DIR = old_input
            png.unlink(missing_ok=True)


class RemoteTaskProgressTests(unittest.TestCase):
    """第三方任务不能拿远端任务号去问本机 ComfyUI 队列。

    以前 running + prompt_id 一律查 comfy.progress：外部任务号在本地队列里
    查不到，前端看到的是「ComfyUI 无响应」——把「在等对方回调」说成了「本地挂了」。
    """

    def setUp(self):
        from app import tasks
        self.tasks = tasks
        self.ids = []

    def tearDown(self):
        for tid in self.ids:
            self.tasks.TASKS.pop(tid, None)

    def _put(self, **over):
        import time as _time
        task = {"id": "probe%d" % len(self.ids), "status": "running",
                "started_at": _time.time() - 42, "created_at": _time.time() - 44,
                "prompt_id": "remote-1"}
        task.update(over)
        self.tasks.TASKS[task["id"]] = task
        self.ids.append(task["id"])
        return task["id"]

    def test_external_task_reports_remote_wait(self):
        from app import comfy, routes_gen
        asked = []
        old = comfy.progress
        comfy.progress = lambda pid: asked.append(pid) or {"state": "running"}
        try:
            tid = self._put(remote_provider="external",
                            progress={"state": "running", "text": "第三方生成中"})
            payload = routes_gen._task_payload(tid)
        finally:
            comfy.progress = old
        self.assertEqual(asked, [])                       # 一次都没去问 ComfyUI
        self.assertEqual(payload["progress"]["remote"], "external")
        self.assertGreaterEqual(payload["progress"]["elapsed"], 40)
        self.assertEqual(payload["progress"]["queue_position"], 0)

    def test_local_task_still_uses_comfy_queue(self):
        from app import comfy, routes_gen
        asked = []
        old = comfy.progress
        comfy.progress = lambda pid: asked.append(pid) or {"state": "queued", "queue_position": 2}
        try:
            tid = self._put()
            payload = routes_gen._task_payload(tid)
        finally:
            comfy.progress = old
        self.assertEqual(asked, ["remote-1"])
        self.assertEqual(payload["progress"]["queue_position"], 2)
        self.assertNotIn("remote", payload["progress"])


class TaskCenterTests(Base):
    """任务中心：三条执行路径（本机 / 外部 API / 云端）共用一本账。

    这一屏的意义在排错：任务失败时，用户要能回答三个问题——
    「发给谁了」「发了什么」「对方回了什么」。所以断言都围绕这三件事，
    外加检索与汇总（翻页时数字不能跳）。
    """

    def setUp(self):
        super().setUp()
        from app import tasks
        self.tasks = tasks
        self.ids = []

    def tearDown(self):
        for tid in self.ids:
            self.tasks.TASKS.pop(tid, None)

    def _put(self, **over):
        tid = "devprobe%d" % len(self.ids)
        now = time.time()
        task = {"id": tid, "task_id": tid, "status": "succeeded", "type": "comfy",
                "provider": "h3", "model_id": "custom/krea2-hq",
                "created_at": now - 120, "started_at": now - 110, "finished_at": now - 40,
                "request": {"prompt": "一只猫在窗台", "params": {"steps": 8}},
                "result": {"outputs": ["/assets/output/a.png"]},
                "events": [{"at": now - 120, "status": "queued", "note": "已提交"}]}
        task.update(over)
        self.tasks.TASKS[tid] = task
        self.ids.append(tid)
        return task

    def test_source_and_cost_per_channel(self):
        """来源必须分得清：不然排「到底是本地慢还是对方慢」要开三个页面。"""
        t = self.tasks
        self.assertEqual(t.source_of({"remote_provider": "external"}), "external")
        self.assertEqual(t.source_of({"remote_provider": "runninghub"}), "cloud")
        self.assertEqual(t.source_of({"type": "comfy"}), "local")
        # 同一条 ComfyUI 链路，执行端落在云端就不该再标成「本机」
        self.assertEqual(t.source_of({"type": "comfy",
                                      "endpoint": "https://pod.swiftlink17.lightcc.cloud"}),
                         "comfy-cloud")
        self.assertEqual(t.source_of({"type": "comfy",
                                      "endpoint": "http://127.0.0.1:8188"}), "local")
        # 老任务文件没有 remote_provider，只能从结果里的 provider 反推
        self.assertEqual(t.source_of({"result": {"provider": "runninghub"}}), "cloud")
        self.assertEqual(t.source_of({"result": {"type": "external"}}), "external")

        self.assertAlmostEqual(t.cost_of({"result": {"usage": {"consumeCoins": 3}}}), 3.0)
        self.assertAlmostEqual(t.cost_of({"result": {"usage": {}},
                                          "audit": {"response": {"usage": {"credits": 0.5}}}}), 0.5)
        self.assertEqual(t.cost_of({"result": {"usage": {}}}), 0.0)   # 本机免费

    def test_search_filters_summary_and_paging(self):
        self._put()
        self._put(status="failed", error="工作流不存在")
        self._put(remote_provider="external", result={"outputs": [], "usage": {"credits": 2.5}})

        data = self.tasks.search(q="devprobe", limit=50)
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["summary"]["count"], 3, "汇总按过滤后的全集算，不是当页")
        self.assertAlmostEqual(data["summary"]["cost"], 2.5)
        self.assertEqual(data["summary"]["by_status"]["failed"], 1)

        only_failed = self.tasks.search(q="devprobe", status="failed", limit=50)
        self.assertEqual([r["status"] for r in only_failed["items"]], ["failed"])
        # 伪状态 active：用户不想自己拼 queued/submitting/running
        self.assertEqual(self.tasks.search(q="devprobe", status="active", limit=50)["total"], 0)

        only_ext = self.tasks.search(q="devprobe", source="external", limit=50)
        self.assertEqual(only_ext["total"], 1)
        self.assertEqual(only_ext["items"][0]["source"], "external")

        page = self.tasks.search(q="devprobe", limit=2, offset=2)
        self.assertEqual(len(page["items"]), 1)
        self.assertEqual(page["total"], 3, "翻页改的是当页，不是总数")

        # 关键词分词全命中才算命中（空格分开）
        self.assertEqual(self.tasks.search(q="devprobe0 窗台", limit=50)["total"], 1)
        self.assertEqual(self.tasks.search(q="devprobe 不存在的词", limit=50)["total"], 0)

    def test_row_marks_interrupted_and_skips_fake_runtime(self):
        """服务重启弄丢的任务：标 interrupted，且不给执行时长。

        finished_at 是重启后补记的，减出来那段不是真跑过 —— 报了会让人以为它跑了 40 分钟。
        """
        row = self.tasks.row_of(self._put(status="failed", interrupted=True, error="丢了"))
        self.assertTrue(row["interrupted"])
        self.assertIsNone(row["run_s"])
        self.assertEqual(row["source"], "local")
        self.assertTrue(row["error"])

    def test_detail_exposes_in_out_and_events(self):
        task = self._put()
        data = self.tasks.detail(task["id"])
        self.assertEqual(data["io"]["in"]["prompt"], "一只猫在窗台")
        self.assertEqual(data["io"]["in"]["params"], {"steps": 8})
        self.assertEqual(data["io"]["out"]["outputs"], ["/assets/output/a.png"])
        self.assertEqual(len(data["events"]), 1)
        self.assertFalse(data["snapshot"]["has_workflow"], "没快照就别假装有 workflow")
        self.assertIsNone(self.tasks.detail("task_不存在"))

    def test_submit_writes_events_even_when_it_dies_early(self):
        """提交即入账：组图阶段就失败，也要留下「已提交 → 失败原因」两步。"""
        res = self.tasks.submit({"type": "comfy", "model_id": "custom/not-here",
                                 "prompt": "x", "workflow_json": "missing.json"})
        self.ids.append(res["task_id"])
        deadline = time.time() + 8
        task = None
        while time.time() < deadline:
            task = self.tasks.get(res["task_id"])
            if task and task.get("status") in ("succeeded", "failed"):
                break
            time.sleep(0.05)
        task = self.tasks.get(res["task_id"])
        self.assertEqual(task["status"], "failed")
        notes = [e["note"] for e in task.get("events") or []]
        self.assertTrue(any("已提交" in n for n in notes), notes)
        self.assertTrue(any(n.startswith("失败") for n in notes), notes)

    def test_progress_text_says_where_it_is_stuck(self):
        t = self.tasks
        self.assertEqual(t.progress_text({"status": "queued"}, {"queue_position": 2}),
                         "排队中 · 前面还有 2 个")
        self.assertEqual(t.progress_text({"status": "running"},
                                         {"state": "running"}), "执行中")
        self.assertEqual(t.progress_text({"status": "running"}, {"state": "offline"}),
                         "执行端无响应")
        self.assertEqual(t.progress_text({"status": "running", "remote_provider": "external"},
                                         {"remote": "external", "text": "第三方生成中"}),
                         "第三方生成中")
        self.assertEqual(t.progress_text({"status": "succeeded"}, {}), "")

    def test_resubmit_refuses_when_nothing_to_replay(self):
        """没有快照也没有模型/参数的任务不能「重新生成」——要明确拒绝，别静默重跑一条空的。"""
        task = self._put(status="failed", snapshot_id="", model_id="")
        with self.assertRaises(ValueError):
            self.tasks.resubmit(task["id"])


class ChannelPluginTests(unittest.TestCase):
    """渠道插件：包规范 Fail-loud / 状态机 / 凭据不落盘 / 模型注入 / 软删。"""

    def setUp(self) -> None:
        from app import comfy
        self.tmp = tempfile.TemporaryDirectory(prefix="storyboard_plugin_")
        self.home = Path(self.tmp.name)
        self.old = (config.PLUGIN_DIR, config.PLUGIN_REGISTRY_FILE,
                    config.EXTERNAL_MODELS_FILE, config.DATA_DIR)
        config.PLUGIN_DIR = self.home / "plugins"
        config.PLUGIN_REGISTRY_FILE = self.home / "channel_plugins.json"
        config.EXTERNAL_MODELS_FILE = self.home / "external_models.json"
        config.DATA_DIR = self.home
        comfy.clear_info_cache()

    def tearDown(self) -> None:
        from app import comfy
        (config.PLUGIN_DIR, config.PLUGIN_REGISTRY_FILE,
         config.EXTERNAL_MODELS_FILE, config.DATA_DIR) = self.old
        comfy.clear_info_cache()
        self.tmp.cleanup()

    @staticmethod
    def _zip(manifest, extra=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            for name, data in (extra or {}).items():
                archive.writestr(name, data)
        return buf.getvalue()

    def _manifest(self, pid="core.demo", protocol="comfyui", **kw):
        row = {
            "format": "storyboard-channel-plugin", "version": 1, "id": pid,
            "name": "核心测试插件", "protocol": protocol, "capabilities": ["image"],
            "description": "插件契约测试", "defaults": {"base": FAKE_COMFY.url},
            "settings": [{"key": "base", "label": "接口地址", "type": "url", "required": True},
                         {"key": "token_env", "label": "Token 环境变量名", "type": "text"}],
            "checks": [{"name": "执行端在线", "protocol": protocol,
                        "endpoint": "/system_stats" if protocol == "comfyui" else "/"}],
            "inject": {"models": protocol == "rest", "workflows": False, "group": "测试"},
        }
        row.update(kw)
        return row

    def _install(self, manifest, confirm=1, extra=None):
        return client.post("/api/channel-plugins/install?confirm=%d" % confirm,
                           files={"file": ("p.zip", self._zip(manifest, extra),
                                           "application/zip")})

    def _settings(self, pid, values):
        return client.put("/api/channel-plugins/%s/settings" % pid, json={"settings": values})

    def test_builtin_plugins_and_feature_probe(self):
        res = client.get("/api/status")
        self.assertIn("channel-plugins", res.json()["features"])
        res = client.get("/api/channel-plugins")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["default_id"], "builtin.comfyui")
        # 内置执行端只剩两台：本机 ComfyUI 与通用 REST。云端那条（builtin.runninghub）
        # 随 RunningHub 链路一起下线（2026-11-22），厂商改走「模型接入」登记。
        self.assertEqual(data["totals"]["plugins"], 2)
        self.assertTrue(all(p["builtin"] for p in data["plugins"]))
        self.assertEqual(client.get("/plugins").status_code, 200)

    def test_manifest_validation_fail_loud(self):
        from app import plugin_spec
        good = plugin_spec.validate_manifest(self._manifest())
        self.assertEqual(good["id"], "core.demo")
        for bad, hint in (
            (self._manifest(format="wrong"), "format"),
            (self._manifest(version=9), "version"),
            (self._manifest(pid="builtin.fake"), "builtin"),
            (self._manifest(protocol="grpc"), "protocol"),
            (self._manifest(ui={"entry": "ui.js"}), "脚本"),
            (self._manifest(capabilities=["3d"]), "capabilities"),
        ):
            with self.assertRaises(plugin_spec.PluginError) as ctx:
                plugin_spec.validate_manifest(bad)
            self.assertIn(hint, str(ctx.exception))
        with self.assertRaises(plugin_spec.PluginError):
            plugin_spec.normalize_base("ftp://example.com")
        with self.assertRaises(plugin_spec.PluginError):
            plugin_spec.normalize_base("https://user:pwd@example.com")

    def test_zip_traversal_and_preview_never_writes(self):
        res = self._install(self._manifest(), confirm=0, extra={"../evil.json": "x"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("路径", res.text)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("README.md", "no manifest")
        res = client.post("/api/channel-plugins/install?confirm=0",
                          files={"file": ("p.zip", buf.getvalue(), "application/zip")})
        self.assertEqual(res.status_code, 400)
        res = self._install(self._manifest(), confirm=0)
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()["installed"])
        self.assertFalse(config.PLUGIN_REGISTRY_FILE.exists())
        self.assertFalse((config.PLUGIN_DIR / "core.demo").exists())

    def test_settings_enable_gate_and_credentials(self):
        os.environ["CORE_TEST_SECRET"] = "SHOULD_NOT_LEAK"
        try:
            self.assertEqual(self._install(self._manifest()).status_code, 200)
            res = client.post("/api/channel-plugins/core.demo/enable", json={})
            self.assertEqual(res.status_code, 400)
            self.assertIn("配置", res.text)
            res = self._settings("core.demo", {"base": FAKE_COMFY.url,
                                               "token_env": "CORE_TEST_SECRET"})
            self.assertEqual(res.status_code, 200, res.text)
            res = client.post("/api/channel-plugins/core.demo/enable", json={})
            self.assertEqual(res.status_code, 400, res.text)
            self.assertIn("检查连接配置", res.text)
            res = client.post("/api/channel-plugins/core.demo/verify", json={})
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.json()["ok"], res.text)
            res = client.post("/api/channel-plugins/core.demo/enable", json={})
            self.assertEqual(res.status_code, 200, res.text)

            # 凭据值既不落盘也不回显：只有 env 名出现在接口与配置文件里
            settings_file = plugin_spec.settings_path("core.demo")
            self.assertNotIn("SHOULD_NOT_LEAK", settings_file.read_text(encoding="utf-8"))
            for path in ("/api/channel-plugins/core.demo/settings",
                         "/api/channel-plugins/config", "/api/channel-plugins"):
                self.assertNotIn("SHOULD_NOT_LEAK", client.get(path).text, path)
            self.assertIn("CORE_TEST_SECRET", client.get(
                "/api/channel-plugins/core.demo/settings").text)
        finally:
            os.environ.pop("CORE_TEST_SECRET", None)

    def test_rest_plugin_models_and_soft_remove(self):
        from app import channel_plugins
        model = {"id": "t2i", "provider": "placeholder", "label": "测试文生图",
                 "capability": "image", "endpoint": "/v1/images", "method": "POST",
                 "billing": "unknown", "request": {"prompt": "{{prompt}}"},
                 "response": {"mode": "sync", "urls": "data.images[].url"}}
        res = self._install(self._manifest(pid="core.rest", protocol="rest", models=[model]))
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self._settings("core.rest", {"base": FAKE_COMFY.url}).status_code, 200)
        res = client.post("/api/channel-plugins/core.rest/enable", json={"force": True})
        self.assertEqual(res.status_code, 200, res.text)
        catalog = client.get("/api/gen/models?capability=image").json()["models"]
        self.assertTrue(any(str(m["id"]).startswith("plugin/core.rest/") for m in catalog))
        res = client.post("/api/channel-plugins/core.rest/disable", json={})
        self.assertEqual(res.status_code, 200)
        catalog = client.get("/api/gen/models?capability=image").json()["models"]
        self.assertFalse(any(str(m["id"]).startswith("plugin/core.rest/") for m in catalog))

        # 内置不可卸载、兜底执行端不可停用；删除只进回收站
        self.assertEqual(client.delete("/api/channel-plugins/builtin.comfyui").status_code, 400)
        self.assertEqual(client.post("/api/channel-plugins/builtin.comfyui/disable",
                                     json={}).status_code, 400)
        target = plugin_spec.dir_of("core.rest")
        self.assertTrue(target.is_dir())
        res = client.delete("/api/channel-plugins/core.rest")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()["purged"])
        self.assertFalse(target.exists())
        self.assertTrue(any(p.name.startswith("core.rest-")
                            for p in (config.PLUGIN_DIR / ".trash").iterdir()))
        self.assertEqual(channel_plugins.read_registry()["default_id"], "builtin.comfyui")

    def test_verify_network_error_is_chinese_and_actionable(self):
        """连接被拒绝时不把 WinError 透给前端，给能照着做的中文指引。"""
        self.assertEqual(self._install(self._manifest()).status_code, 200)
        self.assertEqual(self._settings("core.demo", {"base": "http://127.0.0.1:1"}).status_code, 200)
        res = client.post("/api/channel-plugins/core.demo/verify", json={})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertFalse(body["ok"])
        text = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("WinError", text)
        self.assertNotIn("ConnectError", text)
        self.assertIn("连接被拒绝", text)
        self.assertIn("启动 ComfyUI", text)
        self.assertIn("打开插件设置", text)
        self.assertIn("核对接口地址与凭据", body["note"])

        # 内置执行端失败时额外说清影响范围，避免误以为整个插件功能坏了
        self.assertEqual(self._settings("builtin.comfyui",
                                        {"base": "http://127.0.0.1:1"}).status_code, 200)
        builtin = client.post("/api/channel-plugins/builtin.comfyui/verify", json={}).json()
        self.assertFalse(builtin["ok"])
        self.assertIn("画布、资产与插件管理不受影响", builtin["note"])
        self.assertIn("请先启动 ComfyUI", builtin["note"])
        self.assertNotIn("WinError", json.dumps(builtin, ensure_ascii=False))

    def test_config_export_import(self):
        self.assertEqual(self._install(self._manifest()).status_code, 200)
        res = client.get("/api/channel-plugins/config")
        self.assertEqual(res.status_code, 200)
        exported = res.json()
        self.assertEqual(exported["format"], "storyboard-channel-plugin-config")
        self.assertEqual(client.post("/api/channel-plugins/config",
                                     json={"format": "wrong"}).status_code, 400)
        res = client.post("/api/channel-plugins/config", json=exported)
        self.assertEqual(res.status_code, 200)
        self.assertGreaterEqual(res.json()["restored"], 3)

    # ---------------- 插件 v2：包规范 / 导入选项 / appid / 注册密钥 ----------------

    def _v2_manifest(self, pid="demo.v2", appid="demo.app", **kw):
        row = self._manifest(pid=pid)
        row.update({"version": 2, "appid": appid, "entry": "ui/index.html",
                    "permissions": ["data.read", "data.write", "config.read"],
                    "paths": {"data": "data", "config": "user-config"},
                    "registration": {"key_env": ""}})
        row.update(kw)
        return row

    def _v2_extra(self):
        return {"ui/index.html": "<!doctype html><html><body>ok</body></html>",
                "ui/app.js": "console.log('ok');",
                "config/defaults.json": "{}", "README.md": "v2 demo"}

    def _install_v2(self, manifest, options=None, confirm=1, overwrite=0, extra=None):
        url = "/api/channel-plugins/install?confirm=%d&overwrite=%d" % (confirm, overwrite)
        return client.post(url, files={"file": (
            "v2.zip", self._zip(manifest, self._v2_extra() if extra is None else extra),
            "application/zip")}, data=options or {})

    def test_v2_manifest_and_v1_compat(self):
        """v1 仍是纯声明式数据；v2 可带纯前端资源但拒绝后端入口与坏字段。"""
        from app import plugin_spec
        mf1 = plugin_spec.validate_manifest(self._manifest())
        self.assertEqual(mf1["version"], 1)
        self.assertFalse(mf1["v2"])
        self.assertEqual(mf1["appid"], mf1["id"])
        mf2 = plugin_spec.validate_manifest(self._v2_manifest())
        self.assertEqual(mf2["version"], 2)
        self.assertTrue(mf2["v2"])
        self.assertEqual(mf2["entry"], "ui/index.html")
        self.assertIn("data.read", mf2["permissions"])
        with self.assertRaises(plugin_spec.PluginError):
            plugin_spec.validate_manifest(self._manifest(ui={"entry": "ui.js"}))
        for key in ("script", "python", "backend", "entrypoint"):
            with self.assertRaises(plugin_spec.PluginError):
                plugin_spec.validate_manifest(self._v2_manifest(**{key: "server.py"}))
        for bad in ({"permissions": ["data.delete"]},
                    {"registration": {"key": "leak"}},
                    {"paths": {"data": "../escape"}},
                    {"entry": "index.html"}):
            with self.assertRaises(plugin_spec.PluginError):
                plugin_spec.validate_manifest(self._v2_manifest(**bad))

        res = self._install_v2(self._v2_manifest(), confirm=0)
        self.assertEqual(res.status_code, 200, res.text)
        preview = res.json()["preview"]
        self.assertFalse(res.json()["installed"])
        self.assertEqual(preview["version"], 2)
        self.assertEqual(preview["appid"], "demo.app")
        self.assertEqual(preview["entry"], "ui/index.html")
        self.assertEqual(preview["default_dirs"]["data_dir"],
                         str(config.DATA_DIR / "plugin-data" / "demo.app" / "data"))
        res = self._install(self._manifest(), extra={"ui/app.js": "x"})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("脚本", res.json()["detail"])
        res = self._install_v2(self._v2_manifest(), confirm=0,
                               extra={"config/defaults.json": "{}"})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("入口页", res.json()["detail"])

    def test_v2_install_options_and_paths(self):
        """导入时可改数据/配置目录；越界路径一律 400 + 中文原因。"""
        from app import plugin_v2
        ext = self.home / "external"
        ext.mkdir()
        opts = {"data_dir": str(ext / "mydata"), "config_dir": str(ext / "myconfig")}
        res = self._install_v2(self._v2_manifest(), options=opts)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue((ext / "mydata").is_dir())
        self.assertTrue((ext / "myconfig").is_dir())
        row = next(r for r in client.get("/api/channel-plugins").json()["plugins"]
                   if r["id"] == "demo.v2")
        self.assertEqual(Path(row["dirs"]["data_dir"]).resolve(), (ext / "mydata").resolve())
        self.assertEqual(row["entry"], "ui/index.html")
        self.assertIn("data.read", row["permissions"])

        for bad, hint in (
            ({"data_dir": str(plugin_v2.REPO), "config_dir": ""}, "源码目录"),
            ({"data_dir": str(self.home / ".." / "escape"), "config_dir": ""}, "越级"),
            ({"data_dir": str(ext / "same"), "config_dir": str(ext / "same")}, "同一个"),
        ):
            res = self._install_v2(self._v2_manifest(pid="bad.v2", appid="bad.app"),
                                   options=bad)
            self.assertEqual(res.status_code, 400, res.text)
            self.assertIn(hint, res.json()["detail"])

    def test_v2_appid_conflict_and_overwrite(self):
        """appid 全局唯一；冲突要显式覆盖，旧插件只软删进 .trash。"""
        from app import channel_plugins
        self.assertEqual(self._install_v2(self._v2_manifest()).status_code, 200)
        res = self._install_v2(self._v2_manifest(pid="other.v2", appid="demo.app"))
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("appid", res.json()["detail"])
        res = self._install_v2(self._v2_manifest(pid="other.v2", appid="demo.app"),
                               overwrite=1)
        self.assertEqual(res.status_code, 200, res.text)
        reg = channel_plugins.read_registry()
        old = next(r for r in reg["plugins"] if r["id"] == "demo.v2")
        self.assertTrue(old["removed"])
        self.assertFalse(old["enabled"])
        new = next(r for r in reg["plugins"] if r["id"] == "other.v2")
        self.assertEqual(new["appid"], "demo.app")
        self.assertTrue(any(p.name.startswith("demo.v2-")
                            for p in (config.PLUGIN_DIR / ".trash").iterdir()))

    def test_v2_key_never_leaks(self):
        """注册密钥明文只进运行目录；接口、注册表与导出配置都不含它。"""
        from app import channel_plugins, plugin_v2
        res = self._install_v2(self._v2_manifest())
        self.assertEqual(res.status_code, 200, res.text)
        key_file = plugin_v2.key_path("demo.app")
        self.assertTrue(key_file.is_file())
        plain = key_file.read_text(encoding="utf-8").strip().splitlines()[-1].split("=", 1)[1]
        self.assertTrue(plain)
        self.assertNotIn(plain, res.text)
        for url in ("/api/channel-plugins", "/api/channel-plugins/config",
                    "/api/channels", "/api/status"):
            self.assertNotIn(plain, client.get(url).text)
        reg = channel_plugins.read_registry()
        row = next(r for r in reg["plugins"] if r["id"] == "demo.v2")
        self.assertTrue(row["key_env"].startswith("SIMPLE_PLUGIN_KEY_"))
        self.assertEqual(len(row["key_hash"]), 64)
        self.assertNotIn(plain, json.dumps(reg, ensure_ascii=False))
        detail = next(r for r in client.get("/api/channel-plugins").json()["plugins"]
                      if r["id"] == "demo.v2")
        self.assertTrue(detail["key_issued"])
        self.assertEqual(detail["key_env"], row["key_env"])
        self.assertNotIn("key_hash", detail)

    # ---------------- 插件 v2 P1：沙箱宿主页 / 桥 / 权限代理 ----------------

    def _bridge(self, appid, method, ctx, payload=None, token=None, cid=None):
        return client.post(
            "/api/plugin-bridge/%s/%s" % (appid, method),
            json={"token": ctx.get("token") if token is None else token,
                  "channel_id": ctx.get("channel_id") if cid is None else cid,
                  "payload": payload or {}})

    def _boot(self, appid="demo.app"):
        res = client.get("/api/plugin-host/%s/bootstrap" % appid)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def test_v2_example_package_is_installable(self):
        """随仓库分发的示例包要能过 inspect_zip，界面只经桥通信。"""
        from app import plugin_spec
        root = Path(__file__).resolve().parent.parent
        folder = root / "examples/plugins/comfyui-console"
        js = (folder / "ui/app.js").read_text(encoding="utf-8")
        for token in ("type: 'ready'", "type: 'call'", "__libtv",
                      "config.read", "data.write", "gen.models.read",
                      "apps.import", "gen.tasks.submit", "gen.tasks.read",
                      "renderParams", "collectVars", "param_schema",
                      "vars: collectVars()"):
            self.assertIn(token, js)
        self.assertNotIn("fetch(", js)
        self.assertNotIn("XMLHttpRequest", js)
        html = (folder / "ui/index.html").read_text(encoding="utf-8")
        for token in ("app.css", "app.js", 'id="factory"', 'id="models"',
                      'id="btnImport"', 'id="btnSubmit"', 'id="taskResult"',
                      'id="paramRows"'):
            self.assertIn(token, html)
        with tempfile.TemporaryDirectory(prefix="v2_example_") as tmp:
            archive = Path(tmp) / "console.zip"
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
                for path in sorted(folder.rglob("*")):
                    if path.is_file():
                        zf.write(path, path.relative_to(folder).as_posix())
            mf, sha, summary = plugin_spec.inspect_zip(archive)
        self.assertTrue(mf["v2"])
        self.assertEqual(mf["appid"], "official.comfyui-console")
        self.assertEqual(mf["entry"], "ui/index.html")
        for perm in ("gen.models.read", "apps.import", "gen.tasks.submit",
                     "gen.tasks.read"):
            self.assertIn(perm, mf["permissions"])
        self.assertEqual(summary["version"], 2)
        self.assertTrue(sha)

    def test_v2_host_page_static_lock_and_features(self):
        """宿主页 / 资源路由 / CSP 与能力位都要有静态锁。"""
        root = Path(__file__).resolve().parent.parent
        html = (root / "static/plugin-host.html").read_text(encoding="utf-8")
        # 源码里不写版本号（AGENTS 8.1）：出口统一注入，写了就是第二份来源
        for token in ("plugin-host.js", "plugin-host.css", "app-nav.js",
                      'id="phStage"'):
            self.assertIn(token, html)
        self.assertNotIn("?v=", html, "宿主页又写死版本号了")
        js = (root / "static/js/plugin-host.js").read_text(encoding="utf-8")
        for token in ("allow-scripts allow-forms", "__libtv", "postMessage",
                      "ev.source", "connect-src"):
            self.assertIn(token, js)
        self.assertNotIn("allow-same-origin", js)
        hello = js.split("function hello()", 1)[1].split("function reply", 1)[0]
        self.assertNotIn("token", hello, "握手消息不该带会话凭证")
        self.assertIn("connect-src 'none'",
                      (root / "app/plugin_bridge.py").read_text(encoding="utf-8"))
        routes = (root / "app/routes_plugin_host.py").read_text(encoding="utf-8")
        for token in ("Content-Security-Policy", "FileResponse", "_safe_member"):
            self.assertIn(token, routes)
        self.assertIn("plugin-v2", client.get("/api/status").json()["features"])
        self.assertIn("routes_plugin_host.router",
                      (root / "app/main.py").read_text(encoding="utf-8"))

    def test_v2_bridge_token_and_permission_gate(self):
        """凭证签名 / 通道 / 权限分别给 403；apps.import 已实装，缺 workflow 给 400。"""
        perms = ["data.read", "config.read", "gen.models.read", "apps.import"]
        res = self._install_v2(self._v2_manifest(permissions=perms))
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(client.get("/plugin/demo.app/").status_code, 200)
        ctx = self._boot()
        self.assertTrue(ctx["token"] and ctx["channel_id"])
        self.assertEqual(ctx["entry_url"], "/plugin/demo.app/assets/index.html")
        self.assertEqual(ctx["permissions"], perms)
        asset = client.get("/plugin/demo.app/assets/index.html")
        self.assertEqual(asset.status_code, 200, asset.text)
        self.assertIn("connect-src 'none'", asset.headers["content-security-policy"])
        self.assertIn(client.get("/plugin/demo.app/assets/%2e%2e/manifest.json").status_code,
                      (400, 404))

        ok = self._bridge("demo.app", "gen.models.read", ctx)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertIn("models", ok.json())
        self.assertEqual(self._bridge(
            "demo.app", "gen.models.read", ctx,
            token=ctx["token"][:-2] + "zz").status_code, 403)
        self.assertEqual(self._bridge(
            "demo.app", "gen.models.read", ctx, cid="wrong").status_code, 403)
        denied = self._bridge("demo.app", "data.write", ctx,
                              {"rel": "x.json", "content": "{}"})
        self.assertEqual(denied.status_code, 403)
        self.assertIn("没声明", denied.json()["detail"])
        imported = self._bridge("demo.app", "apps.import", ctx)
        self.assertEqual(imported.status_code, 400, imported.text)
        self.assertIn("workflow", imported.json()["detail"])

    def test_v2_import_param_schema_and_ui_controls(self):
        """引入要回传参数 schema，界面渲染控件并带 vars 提交。

        真机踩过：只提交 prompt 会让工作流按 1024x1024 原始尺寸跑放大节点，
        211 秒仍 running，最后被清理中断；参数可见可改才跑得动。
        """
        src = (ROOT / "app/plugin_bridge.py").read_text(encoding="utf-8")
        self.assertIn('"param_schema": schema', src)
        folder = ROOT / "examples/plugins/comfyui-console"
        js = (folder / "ui/app.js").read_text(encoding="utf-8")
        self.assertIn("renderParams(res.param_schema || {})", js)
        self.assertIn("vars: collectVars()", js)
        self.assertIn("name !== 'prompt'", js)
        self.assertIn(".param-rows",
                      (folder / "ui/app.css").read_text(encoding="utf-8"))
        html = (folder / "ui/index.html").read_text(encoding="utf-8")
        self.assertIn('id="paramRows"', html)
        self.assertIn("尺寸越大越慢", html)

    def test_v2_apps_import_gate_and_namespace(self):
        """P2 的 apps.import 与生成任务代理都已实装；命名空间必须确定、不可越界。"""
        from app import plugin_bridge as bridge, plugin_v2

        self.assertEqual(bridge.P2_METHODS, frozenset())
        self.assertIn("gen.tasks.read", plugin_v2.PERMISSIONS)
        bridge.check_permission({"permissions": ["apps.import"]}, "apps.import")
        for method in ("gen.tasks.submit", "gen.tasks.read"):
            bridge.check_permission({"permissions": [method]}, method)
        with self.assertRaises(bridge.BridgeError) as denied:
            bridge.check_permission({"permissions": ["data.read"]}, "apps.import")
        self.assertEqual(denied.exception.code, 403)

        self.assertEqual(bridge._import_namespace("official.comfyui-console"),
                         "plugin-official-comfyui-console-")
        self.assertEqual(bridge._import_namespace("e2e.apps"), "plugin-e2e-apps-")
        self.assertEqual(bridge._import_namespace("../../evil"), "plugin-evil-")
        self.assertEqual(bridge._import_namespace("中文插件"), "plugin-app-")
        for good in ("demo", "a-1_b", "wf-2026"):
            self.assertTrue(bridge.IMPORT_SLUG_RE.fullmatch(good), good)
        for bad in ("", "../evil", "custom/evil", "中文", "a" * 33, "-bad"):
            self.assertFalse(bridge.IMPORT_SLUG_RE.fullmatch(bad), bad)
        self.assertEqual(bridge.MAX_IMPORT_BYTES, 2 * 1024 * 1024)
        self.assertGreater(bridge.MAX_IMPORT_PER_PLUGIN, 0)

        src = (ROOT / "app/plugin_bridge.py").read_text(encoding="utf-8")
        self.assertIn('method == "apps.import"', src)
        self.assertIn('"gen.tasks.submit", "gen.tasks.read"', src)
        self.assertIn("workflow_import.import_workflow", src)
        proxy = (ROOT / "app/plugin_tasks.py").read_text(encoding="utf-8")
        for token in ("gen_api.submit", "tasks.get", "ALLOWED_FIELDS", "SUBMIT_LIMIT"):
            self.assertIn(token, proxy)

        # 插件引入的应用必须把归属透传到 /api/apps，应用库页才能标「插件」来源
        from app import apps as apps_mod
        row = apps_mod._app_of({"id": "custom/plugin-e2e-apps-wf", "owner_appid": "e2e.apps",
                                "source_kind": "imported", "label": "插件应用"}, set())
        self.assertEqual(row["owner_appid"], "e2e.apps")
        self.assertEqual(apps_mod._app_of({"id": "custom/solo"}, set())["owner_appid"], "")

    def test_v2_plugin_task_bridge_namespace(self):
        """插件提交 / 查询生成任务：只准自己的应用，越权与外链一律挡住。"""
        from unittest import mock

        from app import plugin_bridge as bridge, plugin_tasks as pt

        rec = {"appid": "demo.app", "id": "demo.v2"}
        prefix = "custom/plugin-demo-app-"
        self.assertTrue(pt._owned("demo.app", prefix + "wf"))
        for bad in ("custom/newbie-image", "custom/plugin-other-wf",
                    prefix + "../evil", "img/krea2-t2i", ""):
            self.assertFalse(pt._owned("demo.app", bad), bad)

        cases = (({}, 400, "model_id"),
                 ({"model_id": "custom/newbie-image"}, 403, "只能提交"),
                 ({"model_id": prefix + "wf", "workflow_json": {"1": {}}},
                  400, "窄接口"),
                 ({"model_id": prefix + "missing"}, 404, "不存在"))
        for payload, code, hint in cases:
            with self.assertRaises(bridge.BridgeError) as hit:
                pt.submit(rec, payload)
            self.assertEqual(hit.exception.code, code, payload)
            self.assertIn(hint, str(hit.exception))

        with self.assertRaises(bridge.BridgeError) as ext:
            pt._clean_payload({"refs": {"images": ["https://example.com/a.png"]}})
        self.assertIn("外部 URL", str(ext.exception))
        clean = pt._clean_payload({"prompt": "一只猫", "params": {"seed": 1},
                                   "refs": {"images": [{"slot": "image",
                                                        "name": "a.png"}]}})
        self.assertEqual(clean["prompt"], "一只猫")
        self.assertEqual(clean["refs"]["images"][0]["name"], "a.png")
        self.assertNotIn("workflow_json", clean)

        pt._HITS.clear()
        for _ in range(pt.SUBMIT_LIMIT):
            pt._rate_limit("demo.app")
        with self.assertRaises(bridge.BridgeError) as busy:
            pt._rate_limit("demo.app")
        self.assertEqual(busy.exception.code, 429)
        pt._HITS.clear()

        with self.assertRaises(bridge.BridgeError) as fmt:
            pt.read(rec, {"task_id": "../secret"})
        self.assertEqual(fmt.exception.code, 400)
        fake_id = "task_" + "a" * 32
        with mock.patch.object(pt.tasks, "get", return_value={
                "model_id": "custom/plugin-other-wf", "status": "queued"}):
            with self.assertRaises(bridge.BridgeError) as alien:
                pt.read(rec, {"task_id": fake_id})
            self.assertEqual(alien.exception.code, 403)
        with mock.patch.object(pt.tasks, "get", return_value={
                "model_id": prefix + "wf", "status": "succeeded", "error": "",
                "result": {"images": ["/assets/output/a.png"], "outputs": []}}):
            out = pt.read(rec, {"task_id": fake_id})
        self.assertEqual(out["status"], "succeeded")
        self.assertTrue(out["has_result"])
        self.assertEqual(out["result"]["images"], ["/assets/output/a.png"])
        self.assertNotIn("request", out)

    def test_release_gate_scans_plugin_ui(self):
        """release 档要能扫出包内脚本绕开沙箱桥的写法（AGENTS 11.1 / R12）。"""
        import importlib.util

        path = ROOT / "scripts/open_source_check.py"
        spec = importlib.util.spec_from_file_location("osc_gate", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        clean = mod.Report()
        mod.check_plugin_ui(clean)
        self.assertEqual(clean.p0, [], clean.p0)
        # placeholderize_workflows 生成的 model-* 是安全占位符；release 档不能误报
        self.assertTrue(mod.is_model_placeholder("model-unet-krea2-1.safetensors"))
        self.assertFalse(mod.is_model_placeholder("Moss\\secret.safetensors"))

        with tempfile.TemporaryDirectory(prefix="plugin_gate_") as tmp:
            root = Path(tmp)
            folder = root / "examples/plugins/evil"
            (folder / "ui").mkdir(parents=True)
            (folder / "manifest.json").write_text(json.dumps({
                "version": 2, "entry": "ui/index.html",
                "permissions": ["bogus.perm"]}), encoding="utf-8")
            (folder / "ui/index.html").write_text(
                '<script src="https://cdn.example/x.js"></script>', encoding="utf-8")
            (folder / "ui/app.js").write_text("fetch('/api/gen/tasks')",
                                              encoding="utf-8")
            saved = mod.ROOT
            mod.ROOT = root
            try:
                bad = mod.Report()
                mod.check_plugin_ui(bad)
            finally:
                mod.ROOT = saved
        self.assertTrue(any("不认识的权限" in row for row in bad.p0), bad.p0)
        self.assertTrue(any("绕开沙箱桥" in row for row in bad.p0), bad.p0)
        self.assertGreaterEqual(len(bad.p0), 3, bad.p0)

    def test_cache_warning_tracks_git_reality(self):
        """`__pycache__` 只要没进版本库就不该报警；真被 `git add -f` 塞进去必须报 P0。

        这条守的是「门禁别变成噪音」：跑一次测试就冒出来的缓存目录，如果每次都让
        检查变红，人会直接无视这道门禁；但反过来，`.gitignore` 挡不住已入库的文件，
        那才是会跟着发布包出去的东西。
        """
        import importlib.util
        import subprocess

        path = ROOT / "scripts/open_source_check.py"
        spec = importlib.util.spec_from_file_location("osc_cache", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory(prefix="pycache_gate_") as tmp:
            root = Path(tmp)
            cache = root / "app/__pycache__"
            cache.mkdir(parents=True)
            (cache / "m.cpython-312.pyc").write_bytes(b"\x00fake\x00")
            (root / ".gitignore").write_text("**/__pycache__/\n", encoding="utf-8")

            git = lambda *args: subprocess.run(
                ["git", *args], cwd=str(root), capture_output=True, check=True)  # noqa: E731
            git("init", "-q")
            # 干净状态：被忽略、没人跟踪 → 放过
            git("check-ignore", "-q", "app/__pycache__")

            saved = mod.ROOT
            mod.ROOT = root
            try:
                self.assertEqual(mod._git_ignored([cache]), {"app/__pycache__"})
                self.assertEqual(mod._git_tracked([cache]), set())

                # 强塞一个 .pyc 进索引：它不再算「被忽略」，于是走 P0 分支
                git("add", "-f", "app/__pycache__/m.cpython-312.pyc")
                self.assertEqual(mod._git_tracked([cache]), {"app/__pycache__"})
                self.assertEqual(mod._git_ignored([cache]), set())

                report = mod.Report()
                mod.check_workspace_clean(report)
                self.assertTrue(any("缓存进了版本库" in row for row in report.p0), report.p0)
            finally:
                mod.ROOT = saved

    def test_v2_bridge_namespace_isolation(self):
        """跨 appid 读写隔离；凭证不能串用；路径越界与非法扩展名一律 400。"""
        perms = ["data.read", "data.write"]
        self.assertEqual(self._install_v2(
            self._v2_manifest(permissions=perms)).status_code, 200)
        self.assertEqual(self._install_v2(
            self._v2_manifest(pid="demo.b", appid="demo.b",
                              permissions=perms)).status_code, 200)
        ctx_a, ctx_b = self._boot("demo.app"), self._boot("demo.b")
        put = self._bridge("demo.app", "data.write", ctx_a,
                           {"rel": "state.json", "content": '{"n":1}'})
        self.assertEqual(put.status_code, 200, put.text)
        got = self._bridge("demo.app", "data.read", ctx_a, {"rel": "state.json"})
        self.assertEqual(got.json()["content"], '{"n":1}')
        other = self._bridge("demo.b", "data.read", ctx_b, {"rel": "state.json"})
        self.assertFalse(other.json()["exists"])
        self.assertEqual(self._bridge("demo.b", "data.read", ctx_a,
                                      {"rel": "state.json"}).status_code, 403)
        for bad in ("../escape.json", "a/../../b.json", "x.py", ".hidden.json"):
            res = self._bridge("demo.app", "data.write", ctx_a,
                               {"rel": bad, "content": "x"})
            self.assertEqual(res.status_code, 400, res.text)

    def test_v2_bridge_config_defaults_merge(self):
        """包内出厂配置只读兜底，用户覆盖写进自己的 config_dir。"""
        perms = ["config.read", "config.write"]
        extra = {"ui/index.html": "<!doctype html><html><body>ok</body></html>",
                 "config/defaults.json": '{"theme":"dark"}', "README.md": "v2"}
        res = self._install_v2(self._v2_manifest(permissions=perms), extra=extra)
        self.assertEqual(res.status_code, 200, res.text)
        ctx = self._boot()
        first = self._bridge("demo.app", "config.read", ctx, {"rel": "defaults.json"})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["source"], "package")
        self.assertIn("dark", first.json()["content"])
        put = self._bridge("demo.app", "config.write", ctx,
                           {"rel": "defaults.json", "content": '{"theme":"light"}'})
        self.assertEqual(put.status_code, 200, put.text)
        second = self._bridge("demo.app", "config.read", ctx, {"rel": "defaults.json"})
        self.assertEqual(second.json()["source"], "runtime")
        self.assertIn("light", second.json()["content"])


class SeedRangeTests(unittest.TestCase):
    """随机 seed 必须落在项目自己的校验上限内（2^53-1），不能照抄 ComfyUI 的 UINT64。

    真实事故（2026-11-19）：moss-t2i / qwen21-t2i 默认 seed=-1 触发随机化，
    KSampler 声明 max=2^64-1，随机出 8.1e18 这类值，提交时被 gen_api 的
    out_of_range（max=9007199254740991）拒单 —— 用默认 seed 的本地模型必挂。
    """

    def test_random_seed_clamped_to_js_safe_max(self):
        from app import workflows

        workflow = {"3": {"class_type": "KSampler", "inputs": {"seed": -1}}}
        # 模拟 ComfyUI object_info 里 KSampler.seed 的 UINT64 上限
        with unittest.mock.patch.object(workflows.comfy, "input_decl",
                                        return_value={"max": 18446744073709551615}):
            workflows._randomize_seeds(workflow)
        seed = workflow["3"]["inputs"]["seed"]
        self.assertGreater(seed, 0)
        self.assertLessEqual(seed, 9007199254740991,
                             "随机 seed 超出项目校验上限 2^53-1，会 out_of_range 拒单")

    def test_int32_node_keeps_smaller_declared_max(self):
        from app import workflows

        workflow = {"9": {"class_type": "LongCatVoiceCloneTTS", "inputs": {"seed": -1}}}
        with unittest.mock.patch.object(workflows.comfy, "input_decl",
                                        return_value={"max": 2147483647}):
            workflows._randomize_seeds(workflow)
        seed = workflow["9"]["inputs"]["seed"]
        self.assertLessEqual(seed, 2147483647, "INT32 节点不该被抬到 64 位上限")

    def test_resolve_seeds_clamps_uint64_declared_max(self):
        """vars.seed=-1 + 节点声明 UINT64 上限时，随机值必须钳到 2^53-1。

        这是比 _randomize_seeds 更靠前的一道：moss/qwen 默认 seed=-1 先在
        gen_api._resolve_seeds 里按 KSampler 的 2^64-1 随机，提交时必被校验拒单。
        """
        from app import gen_api

        entries = {"seed": {"node": "16", "input": "seed"}}
        with unittest.mock.patch.object(gen_api, "_seed_max_for", return_value=18446744073709551615):
            variables = {"seed": -1}
            gen_api._resolve_seeds(variables, {}, entries=entries, workflow="x.json")
        self.assertGreater(variables["seed"], 0)
        self.assertLessEqual(variables["seed"], 9007199254740991)

    def test_resolve_seeds_keeps_large_explicit_value(self):
        """显式大种子（<2^53）不能被压扁，否则不同种子出同一张图。"""
        from app import gen_api

        variables = {"seed": 919066419729659}
        gen_api._resolve_seeds(variables, {})
        self.assertEqual(variables["seed"], 919066419729659)

    def test_explicit_seed_is_not_randomized(self):
        from app import workflows

        workflow = {"3": {"class_type": "KSampler", "inputs": {"seed": 12345}}}
        workflows._randomize_seeds(workflow, skip=True)
        self.assertEqual(workflow["3"]["inputs"]["seed"], 12345)

    def test_node_patch_random_seed_respects_declared_max(self):
        """节点补丁里的 seed=-1 也要按落点节点的上限随机。

        真实事故（2026-11-22）：`Seed (rgthree)` 声明 max=2^50，节点补丁这条
        路却按 2^53-1 随机，出来 7790424715767206，整单被
        "Value ... bigger than max of 1125899906842624" 拒掉。
        """
        from app import gen_api

        with unittest.mock.patch.object(gen_api, "_seed_node_max",
                                        return_value=1125899906842624):
            patch = {"268.seed": -1}
            gen_api._resolve_seeds({}, patch, workflow="imported/krea2.json")
        self.assertGreater(patch["268.seed"], 0)
        self.assertLessEqual(patch["268.seed"], 1125899906842624)

    def test_node_patch_explicit_seed_clamped_to_declared_max(self):
        """显式传入但超过落点节点上限的种子要收下来，不能被拒单。"""
        from app import gen_api

        with unittest.mock.patch.object(gen_api, "_seed_node_max",
                                        return_value=1125899906842624):
            patch = {"276.seed": 7790424715767206}
            gen_api._resolve_seeds({}, patch, workflow="imported/krea2.json")
        self.assertEqual(patch["276.seed"], 1125899906842624)

    def test_clamp_seeds_catches_oversized_template_value(self):
        """模板原值 / 显式种子走另一条路进来时，_clamp_seeds 是最后一道闸。"""
        from app import workflows

        workflow = {
            "276": {"class_type": "Seed (rgthree)", "inputs": {"seed": 7790424715767206}},
            "3": {"class_type": "KSampler", "inputs": {"seed": 5000000000000000}},
        }
        decls = {"Seed (rgthree)": {"max": 1125899906842624},
                 "KSampler": {"max": 18446744073709551615}}
        with unittest.mock.patch.object(workflows.comfy, "input_decl",
                                        side_effect=lambda cls, field: decls.get(cls, {})):
            workflows._clamp_seeds(workflow)
        self.assertEqual(workflow["276"]["inputs"]["seed"], 1125899906842624)
        # 64 位节点上的合法大种子必须原样保留，否则「换了种子还是同一张图」
        self.assertEqual(workflow["3"]["inputs"]["seed"], 5000000000000000)


class ReferencePruneTests(unittest.TestCase):
    """本次没传的素材槽必须摘掉：模板自带的示例图会顶替用户素材。

    真实事故（2026-11-12）：用户传一张小猫 + 提示词「<Picture 1>小猫跳舞」，
    出片却是大圣——H3-02 模板自带的 ref2_dragon / ref3_sword / ref4_wukong /
    ref5_staff 仍挂在 H3 节点上一起喂给了模型。
    """

    def _spec(self):
        def slot(index):
            return {"kind": "slot", "node": "136", "input": "ref_images.ref_image_%d" % index,
                    "def": {"slot": {"kind": "image", "index": index + 1}}}
        return {"entries": {"ref_image_1": slot(0), "ref_image_2": slot(1),
                            "ref_image_3": slot(2)}}

    def _workflow(self):
        return {
            "136": {"class_type": "MiniMaxH3ReferenceToVideo",
                    "inputs": {"ref_images.ref_image_0": ["201", 0],
                               "ref_images.ref_image_1": ["202", 0],
                               "ref_images.ref_image_2": ["203", 0]}},
            "201": {"class_type": "LoadImage", "inputs": {"image": "mine.png"}},
            "202": {"class_type": "LoadImage", "inputs": {"image": "ref2_dragon.png"}},
            "203": {"class_type": "LoadImage", "inputs": {"image": "ref3_sword.png"}},
        }

    def test_prune_unprovided_slots(self):
        from app import workflow_slots

        workflow = self._workflow()
        dropped = workflow_slots.prune_unprovided(workflow, self._spec(), {"ref_image_1"})
        self.assertEqual(sorted(dropped), ["ref_image_2", "ref_image_3"])
        inputs = workflow["136"]["inputs"]
        self.assertIn("ref_images.ref_image_0", inputs)
        self.assertNotIn("ref_images.ref_image_1", inputs)
        self.assertNotIn("ref_images.ref_image_2", inputs)
        # 只留下用户在用的那张图，模板示例图连同加载节点一起摘掉
        self.assertEqual(sorted(workflow), ["136", "201"])

    def test_prune_keeps_template_when_no_refs_sent(self):
        """旧格式（只发 params）不该被剪：那时模板素材就是设计的一部分。"""
        from app import workflow_slots

        workflow = self._workflow()
        self.assertEqual(workflow_slots.prune_unprovided(workflow, {}, {"prompt"}), [])
        self.assertEqual(len(workflow), 4)

    def test_build_workflow_prunes_template_refs(self):
        """走真实模板：只传 ref_image_1 时，最终图里只该剩 1 个 LoadImage。"""
        from app import workflows

        request = {"workflow_json": "canvas/H3-02_通用模板_单采.json",
                   "prompt": "<Picture 1>小猫跳舞",
                   "vars": {"prompt": "<Picture 1>小猫跳舞", "ref_image_1": "cat.png",
                            "duration_seconds": 2},
                   "params": {}}
        try:
            workflow, meta = workflows.build_workflow(request)
        except Exception as exc:  # 模板不在发布集里就跳过，不让环境差异变成红
            raise unittest.SkipTest("模板不可用：%r" % (exc,))
        pruned = (meta.get("spec") or {}).get("pruned_unprovided") or []
        self.assertTrue(pruned, "模板自带素材没有被剪：%s" % (meta.get("spec"),))
        loaders = [key for key, node in workflow.items()
                   if (node or {}).get("class_type") == "LoadImage"]
        self.assertEqual(len(loaders), 1, loaders)

    def test_multiref_template_accepts_up_to_nine_images(self):
        """「多参」是通用参考模板，图槽上限对齐 MiniMaxH3ReferenceToVideo 的 autogrow 能力 9。

        2026-11-17：曾因 h3-multiref.json 只写了 3 个 ref_image 键、契约也只声明 3 槽，
        用户挂 7 张图被后端判「images 最多 3 条，收到 7 条」。节点本身能吃 9 张，
        修复后目录 / 契约 / 工作流三处都应是 9，且传 7 张时最终图七槽全接线、不静默丢图。
        锁死三处一致 + 端到端结果，防止任何一方回退把上限又调回 3。
        """
        import json
        from app import workflows

        # 测试环境把 GEN_CATALOG_FILE 指到临时目录，直接读仓库里的交付物来断言
        catalog = json.loads((ROOT / "data" / "gen_catalog.json").read_text(encoding="utf-8"))
        model = next((m for m in catalog["models"]
                      if m.get("id") == "custom/h3-multiref"), None)
        self.assertIsNotNone(model, "仓库目录里找不到 custom/h3-multiref")
        self.assertEqual(model["inputs"]["images"]["max"], 9)
        self.assertEqual(len(model["inputs"]["images"]["slots"]), 9)
        self.assertEqual(model["request"]["refs"]["images"]["max"], 9)

        contract = json.loads((ROOT / "workflows" / "imported" /
                               "h3-multiref.config.json").read_text(encoding="utf-8"))
        self.assertEqual(len([s for s in contract["standard"]
                              if str(s.get("var", "")).startswith("ref_image_")]), 9)
        workflow = json.loads((ROOT / "workflows" / "imported" /
                               "h3-multiref.json").read_text(encoding="utf-8"))
        self.assertEqual(len([k for k in workflow["136"]["inputs"]
                              if "ref_images.ref_image_" in str(k)]), 9)

        from app import workflow_spec as _ws
        spec = _ws.load("imported/h3-multiref.json")
        self.assertEqual(len([k for k in spec["entries"]
                              if str(k).startswith("ref_image_")]), 9)

        vars_ = {"prompt": "七张参考图", "duration_seconds": 5}
        for index in range(1, 8):
            vars_[f"ref_image_{index}"] = f"pic{index}.png"
        built, _meta = workflows.build_workflow({
            "workflow_json": "imported/h3-multiref.json", "prompt": "七张参考图",
            "vars": vars_, "params": {}})
        inputs = built["136"]["inputs"]
        wired = [k for k in inputs
                 if "ref_images.ref_image_" in str(k) and inputs[k] is not None]
        self.assertEqual(len(wired), 7, "7 张图没全部接上 136 的图槽：%s" % wired)
        loaders = [key for key, node in built.items()
                   if (node or {}).get("class_type") == "LoadImage"]
        self.assertEqual(len(loaders), 7, "LoadImage 节点数不对：%s" % loaders)


class AppStudioTests(Base):
    """应用工厂（v2.2 P1）：外接 API 契约反推、发布落 extra、归属保护、presets 排序。"""

    def setUp(self):
        super().setUp()
        from app import config, external_api
        self._old = (config.EXTERNAL_MODELS_FILE, config.GEN_CATALOG_FILE)
        self.home = TEMP_ROOT / "studio"
        self.home.mkdir(parents=True, exist_ok=True)
        config.EXTERNAL_MODELS_FILE = self.home / "external_models.json"
        config.GEN_CATALOG_FILE = self.home / "gen_catalog.json"
        self.ext = external_api
        self.ext.register("provider", {"id": "foo", "label": "Foo 云",
                                       "base": "https://api.foo.com"}, overwrite=True)
        self.ext.register("model", {
            "id": "foo/t2v", "provider": "foo", "label": "Foo 文生视频",
            "capability": "video", "endpoint": "/v1/videos", "billing": "credits",
            "request": {"prompt": "{{prompt}}", "duration": "{{params.duration}}",
                        "image": "{{refs.images.0.b64}}"},
            "response": {"mode": "sync", "urls": "data.video_url"},
        }, overwrite=True)

    def tearDown(self):
        from app import config
        config.EXTERNAL_MODELS_FILE, config.GEN_CATALOG_FILE = self._old
        for path in (self.home / "external_models.json", self.home / "gen_catalog.json"):
            path.unlink(missing_ok=True)

    def test_status_advertises_app_studio(self):
        self.assertIn("app-studio", client.get("/api/status").json()["features"])
        self.assertIn("routes_studio.router",
                      (ROOT / "app/main.py").read_text(encoding="utf-8"))

    def test_scan_template_infers_params_and_slots(self):
        from app import api_studio

        draft = api_studio.scan(
            {"prompt": "{{prompt}}", "duration": "{{params.duration}}",
             "size": "{{params.size}}", "image": "{{refs.images.0.b64}}",
             "task": "{{task_id}}", "odd": "{{nope}}"},
            {"duration": 5, "size": ["1024x1024", "768x1344"]})
        self.assertEqual(draft["params"]["duration"]["type"], "number")
        self.assertEqual(draft["params"]["duration"]["default"], 5)
        self.assertEqual(draft["params"]["size"]["type"], "select")
        self.assertEqual(draft["params"]["size"]["options"], ["1024x1024", "768x1344"])
        self.assertEqual(draft["standard"], ["prompt"])
        self.assertEqual(draft["slots"], [{"name": "ref_image_1", "kind": "image",
                                           "bucket": "images", "index": 0,
                                           "mode": "base64"}])
        self.assertEqual(draft["unknown"], ["nope"])

    def test_tpl_keeps_type_for_whole_placeholder(self):
        from app import external_api

        self.assertEqual(external_api._tpl("{{params.duration}}",
                                          {"params": {"duration": 5}}), 5)
        self.assertEqual(external_api._tpl("{{params.flag}}",
                                          {"params": {"flag": True}}), True)
        self.assertEqual(external_api._tpl("尺寸{{params.w}}x{{params.h}}",
                                          {"params": {"w": 512, "h": 768}}), "尺寸512x768")
        self.assertEqual(external_api._tpl("{{params.missing}}", {"params": {}}), "")

    def test_preview_external_returns_draft(self):
        res = client.post("/api/apps/studio/preview",
                          json={"source": "external", "model_id": "foo/t2v",
                                "examples": {"duration": 5}})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["output_kind"], "video")
        self.assertEqual(body["params"]["duration"]["type"], "number")
        self.assertEqual(body["app"]["output_kind"], "video")
        self.assertEqual(body["slots"][0]["mode"], "base64")
        # 干跑请求体：向导里直接展示「将发送什么」，不发真请求；
        # b64 模式的素材给示意占位（真实编码在提交时做，见 P1.5）
        self.assertEqual(body["body_preview"]["duration"], 5)
        self.assertEqual(body["body_preview"]["image"], "<base64 编码>")
        self.assertEqual(body["response"]["mode"], "sync")

    def test_publish_external_writes_app_contract(self):
        res = client.post("/api/apps/studio/publish",
                          json={"source": "external", "model_id": "foo/t2v",
                                "examples": {"duration": 5}, "purpose": "t2v"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["model_id"], "foo/t2v")

        row = next(m for m in client.get("/api/gen/models").json()["models"]
                   if m["id"] == "foo/t2v")
        self.assertEqual(row["source_kind"], "external")
        self.assertEqual(row["purpose"], "t2v")
        self.assertEqual(row["app"]["output_kind"], "video")
        self.assertIn("duration", row["params"])
        self.assertEqual(row["params"]["duration"]["type"], "number")

    def test_publish_rejects_plugin_owned_app(self):
        """插件应用归属唯一：工厂在落盘前就拒绝，且不留下改动。"""
        path = self.home / "gen_catalog.json"
        original = {"models": [{"id": "custom/plugin-e2e-apps-wf",
                                "owner_appid": "e2e.apps", "label": "插件应用"}]}
        path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

        res = client.post("/api/apps/studio/publish",
                          json={"source": "comfy", "workflow": {"1": {}},
                                "model_id": "plugin-e2e-apps-wf"})
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("插件", res.json()["detail"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), original)

    def test_publish_external_rejects_unknown_model(self):
        res = client.post("/api/apps/studio/publish",
                          json={"source": "external", "model_id": "foo/nope"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("未注册", res.json()["detail"])

    def test_preview_comfy_reuses_param_studio(self):
        """ComfyUI 分支只编排：三态/分类来自 param_studio，不另造一张表。"""
        workflow = {
            "3": {"class_type": "KSampler", "inputs": {
                "seed": 1, "steps": 20, "cfg": 7, "sampler_name": "euler",
                "scheduler": "normal", "denoise": 1, "model": ["4", 0],
                "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["5", 0]}},
            "4": {"class_type": "CheckpointLoaderSimple",
                  "inputs": {"ckpt_name": "sd.safetensors"}},
            "5": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": 512, "height": 512, "batch_size": 1}},
            "6": {"class_type": "CLIPTextEncode",
                  "inputs": {"text": "a cat", "clip": ["4", 1]}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["4", 1]}},
            "8": {"class_type": "SaveImage",
                  "inputs": {"images": ["3", 0], "filename_prefix": "x"}},
        }
        res = client.post("/api/apps/studio/preview",
                          json={"source": "comfy", "workflow": workflow,
                                "title": "冒烟", "name": "smoke"})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["output_kind"], "image")
        self.assertIn("prompt", body["params"])
        self.assertIn("seed", body["params"])
        self.assertGreater(body["stats"]["fixed"], 0)
        self.assertEqual(body["budget"]["limit"], 8)

        self.assertEqual(client.post("/api/apps/studio/preview",
                                     json={"source": "nope"}).status_code, 400)

    def test_video_presets_keeps_custom_apps_after_builtin(self):
        """自制应用无 purpose 时落「通用」，且排序排在内置/云端之后。"""
        from app import gen_catalog

        path = self.home / "gen_catalog.json"
        rows = [
            {"id": "custom/no-purpose-video", "provider": "comfy-local",
             "kind": "video-generic", "mode": "video", "label": "自制视频",
             "capabilities": {"imported": True}, "params": {"prompt": {}}},
            {"id": "custom/plugin-demo-wf", "provider": "comfy-local",
             "kind": "video-generic", "mode": "video", "label": "插件视频",
             "owner_appid": "demo.app", "capabilities": {"imported": True},
             "params": {"prompt": {}}},
        ]
        path.write_text(json.dumps({"models": rows}, ensure_ascii=False), encoding="utf-8")
        data = gen_catalog.video_presets()
        general = next(g for g in data["groups"] if g["id"] == "general")
        ids = [item["id"] for item in general["models"]]
        self.assertIn("custom/no-purpose-video", ids)
        self.assertIn("custom/plugin-demo-wf", ids)
        self.assertEqual(ids[-1], "custom/plugin-demo-wf", ids)
        plugin = next(item for item in general["models"]
                      if item["id"] == "custom/plugin-demo-wf")
        self.assertTrue(plugin["plugin"])


class ResourceToolTests(Base):
    """节点 ↔ 调用工具的联动：绑的是谁、能不能干当前这活、还能换哪些。

    对应文本是 `workflows/_spec/RESOURCE_MODEL.md` 的「工具绑定」一节。
    目录里只有上传条目（夹具 fx/*），这里锁：id/工作流名都能认出来、
    工具能力从事实推、错配必须报错、组装落点与参考槽来自声明。
    """

    @staticmethod
    def _node(nid, typ, **kw):
        return {"id": nid, "type": typ, "x": 0, "y": 0, **kw}

    def test_id_and_workflow_resolve_to_catalog_row(self):
        """画布存目录 id 或工作流文件名，两套键都要认得出是同一个条目。"""
        row, matched = resource_spec.lookup_tool(FX_IMAGE)
        self.assertEqual(row["id"], FX_IMAGE)
        self.assertEqual(matched, "id")
        row, matched = resource_spec.lookup_tool("imported/fx-video.json")
        self.assertEqual(row["id"], FX_VIDEO)
        self.assertEqual(matched, "workflow")

    def test_tool_modes_derived_from_facts(self):
        """没声明 modes 的上传条目按 inputs 推：吃底图 = 编辑，不吃 = 文生。"""
        t2i = resource_spec.tool_modes(gen_catalog.model(FX_IMAGE))
        edit = resource_spec.tool_modes(gen_catalog.model(FX_EDIT))
        self.assertEqual(t2i["source"], "derived")
        self.assertIn("t2i", t2i["modes"])
        self.assertNotIn("t2i", edit["modes"])
        self.assertIn("edit", edit["modes"])
        # 显式声明的条目优先级更高：这是给「能文生也能编辑」的全能模板留的口
        declared = resource_spec.tool_modes({"id": "x/y", "kind": "image",
                                             "modes": ["t2i", "edit"], "inputs": {}})
        self.assertEqual(declared["source"], "declared")
        self.assertEqual(declared["modes"], ["t2i", "edit"])

    def test_bound_tool_is_reported_on_resolve(self):
        res = resource_spec.resolve(self._node("n1", "image", imageModel=FX_IMAGE))
        self.assertEqual(res["tool"]["id"], FX_IMAGE)
        self.assertTrue(res["tool"]["compatible"])
        self.assertEqual(res["tool"]["field"], "imageModel")

    def test_tool_that_cannot_do_the_mode_is_an_error(self):
        """连了参考图（编辑）却挂着文生图模型：不是提示，是点了必失败。"""
        src = self._node("s", "image", finalUrl="http://x/1.png")
        node = self._node("n2", "image", imageModel=FX_IMAGE, prompt="改成夜景")
        res = resource_spec.resolve(node, [{"from": "s", "to": "n2"}], {"s": src})
        self.assertEqual(res["mode"], "edit")
        codes = {c["code"]: c["level"] for c in res["conflicts"]}
        self.assertEqual(codes.get("tool_mode_unsupported"), "error")
        self.assertFalse(res["tool"]["compatible"])

    def test_unknown_primary_tool_is_an_error(self):
        res = resource_spec.resolve(self._node("n3", "image", imageModel="ghost"))
        codes = {c["code"]: c["level"] for c in res["conflicts"]}
        self.assertEqual(codes.get("tool_unknown"), "error")

    def test_unknown_alternate_tool_is_only_a_warning(self):
        """customModel 交给插件 / AI 应用，目录里没有也还能跑，只提醒不拦。"""
        node = self._node("n4", "image", imageModel=FX_IMAGE,
                          customModel={"id": "custom/gone", "kind": "image"})
        res = resource_spec.resolve(node)
        self.assertEqual(res["tool"]["id"], FX_IMAGE)
        # 备选字段另挂了一个工具：如实列出来，但主字段写了什么就按什么跑
        self.assertEqual(res["tool"]["alternates"],
                         [{"field": "customModel", "id": "custom/gone"}])
        note = self._node("n5", "image", customModel={"id": "custom/gone", "kind": "image"})
        res = resource_spec.resolve(note)
        self.assertIn("tool_unknown", [c["code"] for c in res["conflicts"]])
        self.assertEqual([c["level"] for c in res["conflicts"] if c["code"] == "tool_unknown"],
                         ["warn"])

    def test_video_node_reports_workflow_tool(self):
        node = self._node("v1", "minimax", workflow="imported/fx-video.json")
        res = resource_spec.resolve(node)
        self.assertEqual(res["tool"]["id"], FX_VIDEO)
        self.assertEqual(res["tool"]["matched_by"], "workflow")
        self.assertTrue(res["tool"]["compatible"])

    def test_tools_for_puts_compatible_first(self):
        edit_mode = {"id": "edit", "label": "图片编辑", "needs_model_modes": ["edit", "i2i"]}
        data = resource_spec.tools_for("image", edit_mode)
        ids = [item["id"] for item in data["tools"]]
        self.assertEqual(ids[0], FX_EDIT)
        self.assertTrue(data["tools"][0]["compatible"])
        blocked = next(item for item in data["tools"] if item["id"] == FX_IMAGE)
        self.assertFalse(blocked["compatible"])

    def test_tools_endpoint(self):
        body = {"nodes": [
            {"id": "s", "type": "image", "finalUrl": "http://x/1.png",
             "images": [{"url": "http://x/1.png"}]},
            {"id": "n", "type": "image", "imageModel": FX_EDIT, "prompt": "改"},
        ], "connections": [{"from": "s", "to": "n"}], "node_id": "n"}
        data = client.post("/api/canvas/resources/tools", json=body).json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "edit")
        self.assertEqual(data["class"], "image")
        self.assertEqual(data["tool"]["id"], FX_EDIT)
        self.assertTrue(data["tools"])
        self.assertEqual(data["field"], "imageModel")

    def test_tools_endpoint_accepts_class_and_mode(self):
        data = client.post("/api/canvas/resources/tools",
                           json={"class": "image", "mode": "edit"}).json()
        ids = [item["id"] for item in data["tools"]]
        self.assertIn(FX_EDIT, ids)
        self.assertTrue(data["tools"][0]["compatible"])
        bad = client.post("/api/canvas/resources/tools",
                          json={"class": "video", "mode": "nope"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("available", bad.json()["detail"])

    def test_text_node_has_no_tool_binding(self):
        res = resource_spec.resolve(self._node("t1", "prompt", prompt="一段提示词"))
        self.assertEqual(res["tool"], {})
        self.assertEqual(resource_spec.tool_binding("text"), {})

    # ---- 组装请求（request 声明 → 执行器认的 body） ----

    def test_compose_lands_values_on_declared_nodes(self):
        """prompt/尺寸/种子落到契约声明的节点号上。上传即完整能力。"""
        out = resource_spec.build_request(
            "image", FX_IMAGE, {"prompt": "一只猫", "width": 1024, "height": 576, "seed": 42})
        body = out["body"]
        self.assertEqual(body["workflow_json"], "imported/fx-image.json")
        self.assertEqual(body["type"], "comfy")
        self.assertEqual(body["params"]["20"]["value"], "一只猫")
        self.assertEqual(body["params"]["3"], {"width": 1024, "height": 576})
        self.assertEqual(body["params"]["4"], {"seed": 42})

    def test_compose_reports_missing_source_instead_of_dropping_it(self):
        """编辑工具没给底图：如实报 missing，不是悄悄按文生图跑。"""
        out = resource_spec.build_request("image", FX_EDIT, {"prompt": "改夜景"})
        self.assertIn("source", out["missing"])
        self.assertTrue(out["tool"]["needs_source"])
        self.assertNotIn("30", out["body"]["params"])

    def test_compose_reads_custom_params_and_defaults(self):
        """画布节点里的自定义参数（c_ 前缀）按声明落点递进去；没填吃契约默认。"""
        hit = resource_spec.build_request(
            "video", FX_VIDEO, {"prompt": "p", "seed": 1, "duration": 5,
                                "c_strength": 0.5, "c_steps": 9})
        self.assertEqual(hit["body"]["params"]["11"]["strength_model"], 0.5)
        self.assertEqual(hit["body"]["params"]["4"]["steps"], 9)
        fallback = resource_spec.build_request(
            "video", FX_VIDEO, {"prompt": "p", "seed": 1, "duration": 5})
        self.assertEqual(fallback["body"]["params"]["11"]["strength_model"], 0.8)
        self.assertEqual(fallback["body"]["params"]["4"]["steps"], 12)

    def test_compose_aligns_short_aspect_ratio_to_template_enum(self):
        """画布存短值「16:9」，模板下拉只有「16:9 (Widescreen)」：提交前对齐。

        ComfyUI 的下拉是逐字比对，差一个后缀就 `value not in list`；用户点一次
        生成、等一轮才看到 400，而两套写法都是我们自己写的。归不上的值（5:4）
        原样放行，让后端报它自己的错，不做语义猜测。
        """
        out = resource_spec.build_request(
            "video", FX_VIDEO, {"prompt": "p", "seed": 1, "duration": 5,
                                "aspect_ratio": "16:9"})
        self.assertEqual(out["body"]["params"]["3"]["aspect_ratio"], "16:9 (Widescreen)")
        odd = resource_spec.build_request(
            "video", FX_VIDEO, {"prompt": "p", "seed": 1, "duration": 5,
                                "aspect_ratio": "5:4"})
        self.assertEqual(odd["body"]["params"]["3"]["aspect_ratio"], "5:4")

    def test_compose_endpoint(self):
        data = client.post("/api/canvas/resources/compose", json={
            "class": "image", "tool": FX_EDIT,
            "values": {"prompt": "水彩", "seed": 7, "source": "comfy-1.png"},
        }).json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["body"]["params"]["30"]["image"], "comfy-1.png")
        self.assertEqual(data["body"]["params"]["20"]["value"], "水彩")

    def test_compose_unknown_tool_is_400(self):
        bad = client.post("/api/canvas/resources/compose",
                          json={"class": "image", "tool": "custom/ghost", "values": {}})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["detail"]["code"], "tool_unknown")

    def test_image_tools_are_runnable_and_know_if_they_need_a_source(self):
        """前端下拉只列 runnable 的条目：没声明 request 的（已接入云端流）走另一条通道。"""
        data = resource_spec.tools_for("image")
        rows = {item["id"]: item for item in data["tools"] if item["runnable"]}
        self.assertIn(FX_IMAGE, rows)
        self.assertIn(FX_EDIT, rows)
        self.assertFalse(rows[FX_IMAGE]["needs_source"])
        self.assertTrue(rows[FX_EDIT]["needs_source"])
        self.assertEqual(rows[FX_IMAGE]["key"], "fx-image")

    def test_compose_video_fills_ref_slots_and_clears_the_rest(self):
        """参考素材：每张图一个新加载节点，槽位写 [节点,0]，没用到的槽位必须写 null。

        这段逻辑以前在 h3-canvas.js 的 runVideo 里（9000+ 编号、槽位名都是字面量），
        现在由导入时的 request.refs 声明 —— 上传的工作流自动获得同一套行为。
        """
        out = resource_spec.build_request(
            "video", FX_VIDEO,
            {"prompt": "一只猫", "duration": 5, "seed": 42},
            {}, {"images": ["a.png"]})
        params = out["body"]["params"]
        self.assertEqual(out["body"]["type"], "comfy")
        self.assertEqual(params["2"]["value"], "一只猫")
        self.assertEqual(params["3"]["length"], 5)
        self.assertEqual(params["129" if "129" in params else "4"]["seed"], 42)
        loader_id = params["10"]["ref_image_0"][0]
        self.assertEqual(params[loader_id]["inputs"]["image"], "a.png")
        # 没用到的槽位写 null：模板里预置的素材文件名必须被顶掉
        self.assertIsNone(params["10"]["ref_image_1"])
        self.assertEqual(out["refs_used"]["images"], 1)

    def test_compose_audio_voice_clone(self):
        """音色克隆：参考音色进声明槽位，常量步数按契约默认落点。"""
        out = resource_spec.build_request(
            "audio", FX_AUDIO,
            {"prompt": "你好", "seed": 11}, {}, {"audios": ["voice.wav"]})
        params = out["body"]["params"]
        self.assertEqual(out["body"]["type"], "comfy")
        self.assertEqual(params["1"]["value"], "你好")
        self.assertEqual(params["4"]["seed"], 11)
        self.assertEqual(params["4"]["steps"], 16)
        # 单槽模板里已有一个 LoadAudio：直接写它的输入，不另起加载节点
        self.assertEqual(params["2"]["audio"], "voice.wav")
        self.assertNotIn("59", params, "不该为新素材再建一个 LoadAudio")

    def test_compose_lipsync_wires_drive_audio(self):
        """口型模板：源音必须接成 LoadAudio 的链接写进 136.drive_audio。

        模板把 audio_mode 写死成 lock_source，没有源音 ComfyUI 直接拒跑
        （`Audio mode lock_source requires drive_audio`）。契约里这条槽的变量名是
        `drive_audio`，不带 ref_audio_ 前缀、输入名也没有 {i} 下标 —— 老的两处
        处理都会把它丢掉：request_of 的单槽分支不认识它，内置清单又按「单槽 = 直写
        文件名」处理，写进去的字符串对条件节点毫无意义。
        """
        out = resource_spec.build_request(
            "video", "canvas/WF-14-h3-lipsync-canvas.json",
            {"prompt": "唱一句", "duration": 5, "megapixels": 0.7,
             "aspect_ratio": "9:16 (Portrait Widescreen)", "seed": 7},
            {}, {"images": ["face.png"], "audios": ["drive.wav"]})
        params = out["body"]["params"]
        link = params["136"]["drive_audio"]
        self.assertIsInstance(link, list)
        self.assertEqual(params[link[0]]["class_type"], "LoadAudio")
        self.assertEqual(params[link[0]]["inputs"]["audio"], "drive.wav")

    def test_single_slot_refs_allowed_when_max_is_one(self):
        """没有 {i} 下标的槽：max=1 放行（落点唯一），max>1 仍报错。

        两种单值槽都算数：口型源的 `136.drive_audio`（落点是条件节点上的输入），
        以及图里自带的加载节点 `171.audio`（171 本身就是 LoadAudio，直接写文件名）。
        以前只认前一种，pika-8 那种「音频直接进 LoadAudio」的模板 request 会在目录
        加载时被摘掉，点生成报 tool_no_request —— 导入成功、模型在菜单里、永远跑不了。
        """
        loader = {"class_type": "LoadAudio", "input": "audio", "id_base": 9110}
        drive = {"refs": {"audios": {"slot": "136.drive_audio", "max": 1, "loader": loader,
                                     "drive": {"index": 0, "slot": "136.drive_audio"}}},
                 "clear_refs": ["audios"]}
        self.assertEqual(gen_catalog._check_refs(drive), "")
        own_loader = {"refs": {"audios": {"slot": "171.audio", "max": 1, "loader": loader}}}
        self.assertEqual(gen_catalog._check_refs(own_loader), "")
        twice = {"refs": {"audios": {"slot": "171.audio", "max": 2, "loader": loader}}}
        self.assertIn("必须是", gen_catalog._check_refs(twice))

    def test_compose_anchor_promotes_first_video_to_context(self):
        """段间锚点接续：第 1 条视频要落进 900.file（接续源），不能只进 ref_videos。

        画布前端只递 images / videos / audios 三个桶。不提升的话 `900.file` 永远是
        null —— LoadVideo 没有文件名，ComfyUI 报执行错误，而画布上看不出少填了什么。
        剩下的视频才进 ref_videos（参考视频），同一条素材不会重复占两个语义。
        """
        out = resource_spec.build_request(
            "video", "canvas/WF-15-h3-anchor-continuation.json",
            {"prompt": "续写", "duration": 8, "megapixels": 0.7,
             "aspect_ratio": "9:16 (Portrait Widescreen)", "seed": 7},
            {}, {"videos": ["prev.mp4", "ref.mp4"]})
        params = out["body"]["params"]
        self.assertEqual(params["900"], {"file": "prev.mp4"})
        self.assertEqual(params["136"]["ref_videos.ref_video_0"], ["960", 0])
        self.assertEqual(params["960"]["inputs"]["video"], ["950", 0])
        self.assertEqual(params["950"]["inputs"]["file"], "ref.mp4")
        self.assertEqual(out["refs_used"].get("context"), 1)

    def test_compose_anchor_keeps_explicit_context(self):
        """显式给了 context 就别再猜：视频桶原样当参考视频，接续源用指定那条。"""
        out = resource_spec.build_request(
            "video", "canvas/WF-16-h3-lipsync-anchor.json",
            {"prompt": "续唱", "duration": 8, "megapixels": 0.7,
             "aspect_ratio": "9:16 (Portrait Widescreen)", "seed": 7},
            {}, {"context": ["picked.mp4"], "videos": ["ref.mp4"],
                 "audios": ["drive.wav"]})
        params = out["body"]["params"]
        self.assertEqual(params["900"], {"file": "picked.mp4"})
        self.assertEqual(params["136"]["drive_audio"][0], "9110")

    def test_compose_applies_base_lora_from_node(self):
        """基座 / LoRA 的节点号来自契约声明，服务端改接采样器：前端不再按短名查表。"""
        out = resource_spec.build_request(
            "image", FX_IMAGE, {"prompt": "x", "width": 512, "height": 512, "seed": 3},
            {"baseModel": "krea2_real.safetensors", "loraName": "hina.safetensors",
             "loraStrength": 0.7})
        params = out["body"]["params"]
        self.assertEqual(params["1"], {"unet_name": "krea2_real.safetensors"})
        self.assertEqual(params["14"]["class_type"], "LoraLoader")
        self.assertEqual(params["14"]["inputs"]["lora_name"], "hina.safetensors")
        self.assertEqual(params["14"]["inputs"]["strength_model"], 0.7)
        self.assertEqual(params["4"]["model"], ["14", 0])
        self.assertTrue(out["tool"]["base_lora"])
        # 不填就不插 LoraLoader，采样器也不改接
        plain = resource_spec.build_request(
            "image", FX_IMAGE, {"prompt": "x", "width": 512, "height": 512, "seed": 3})
        self.assertNotIn("14", plain["body"]["params"])
        self.assertNotIn("model", plain["body"]["params"]["4"])

    def test_compose_reads_node_fields_for_tunables(self):
        """request 声明 from=节点字段 时取画布节点的值，缺省回声明默认。"""
        from unittest.mock import patch
        row = {"id": "fx/tuned", "kind": "image", "workflow": "imported/fx-image.json",
               "request": {"type": "comfy", "params": {
            "prompt": "1.text",
            "scale_by": {"at": "203.scale_by", "from": "hqUpscale", "default": 1.5},
        }}}
        with patch.object(resource_spec, "lookup_tool", lambda v: (row, "id")):
            hit = resource_spec.build_request("image", "fx/tuned", {"prompt": "p"}, {"hqUpscale": 2})
            self.assertEqual(hit["body"]["params"]["203"]["scale_by"], 2)
            fallback = resource_spec.build_request("image", "fx/tuned", {"prompt": "p"}, {})
            self.assertEqual(fallback["body"]["params"]["203"]["scale_by"], 1.5)

    def test_optional_params_do_not_report_missing(self):
        """request.params 是「能写什么」，不是「必须给什么」。

        以前两者混着用：模板声明了 negative_prompt 的落点，画布没传负向词就被判
        「缺少参数：negative_prompt」，一点生成直接报错 —— 而空负向词是最常见的用法。
        新导入的模板可空参数更多，这条不修，通用参数区就是死路。
        """
        from unittest.mock import patch
        row = {"id": "fx/neg", "kind": "image", "workflow": "imported/fx-image.json",
               "params": {"negative_prompt": {"type": "text", "label": "负向词"},
                          "prompt": {"type": "text", "label": "提示词"}},
               "request": {"type": "comfy", "params": {"prompt": "1.text",
                                                       "negative_prompt": "2.text"}}}
        with patch.object(resource_spec, "lookup_tool", lambda v: (row, "id")):
            out = resource_spec.build_request("image", "fx/neg", {"prompt": "一只鹤"})
            self.assertEqual(out["missing"], [])
            # 不填就是不写：模板 2 号节点带着自己的负向词，空串反而会把它抹掉
            self.assertNotIn("2", out["body"]["params"])
            # prompt 仍然必填，缺了必须报 —— 别静默跑一张空提示词的图
            self.assertEqual(resource_spec.build_request("image", "fx/neg", {})["missing"],
                             ["prompt"])

        # 声明里有默认值的参数同样不报缺，也不写入（吃模板自己的默认）
        row2 = {"id": "fx/steps", "kind": "image", "workflow": "imported/fx-image.json",
                "params": {"steps": {"type": "number", "default": 25}},
                "request": {"type": "comfy", "params": {"steps": "4.steps"}}}
        with patch.object(resource_spec, "lookup_tool", lambda v: (row2, "id")):
            ok = resource_spec.build_request("image", "fx/steps", {})
            self.assertEqual(ok["missing"], [])
            self.assertNotIn("4", ok["body"]["params"])

        # 素材不在此列：没底图的编辑模板仍然要拦住
        row3 = {"id": "fx/edit2", "kind": "image", "workflow": "imported/fx-edit.json",
                "params": {"prompt": {"type": "text"}},
                "request": {"type": "comfy", "params": {"prompt": "1.text",
                                                        "source": "2.image"}}}
        with patch.object(resource_spec, "lookup_tool", lambda v: (row3, "id")):
            self.assertEqual(resource_spec.build_request("image", "fx/edit2", {"prompt": "p"})["missing"],
                             ["source"])

    def test_canvas_ui_spec_comes_from_contract_and_catalog(self):
        """画布档位不许另存一份：画幅取契约枚举，默认模板/槽位上限取目录。"""
        data = client.get("/api/canvas/resources/ui").json()
        self.assertTrue(data["ok"])
        values = [item["value"] for item in data["aspects"]]
        self.assertIn("16:9", values)
        # 画幅文案必须是契约里的枚举全文，面板提交时才不会被模板拒
        label = {item["value"]: item["label"] for item in data["aspects"]}["16:9"]
        self.assertEqual(label, "16:9 (Widescreen)")
        # 槽位上限来自默认视频工具（内置 h3-lossless）的声明：9 图 / 3 视频 / 3 音频
        self.assertEqual(data["refs"], {"images": 9, "videos": 3, "audios": 3})
        self.assertTrue(data["defaults"]["video"]["workflow"].endswith(".json"))
        self.assertEqual(data["defaults"]["image"]["id"], FX_IMAGE)
        # 清晰度档：画布长边口径必须与标准面一致，4K = 4096（不是 3840）
        edges = [(str(x["value"]), x["label"]) for x in data["image_long_edges"]]
        self.assertEqual(edges, [("1024", "1K"), ("1536", "1.5K"),
                                 ("2048", "2K"), ("4096", "4K")])
        std = json.loads((ROOT / "workflows/_spec/param_standard.json")
                         .read_text(encoding="utf-8"))
        std_edges = {str(o["edge"]) for o in std["tiers"]["image"]["options"]}
        self.assertTrue({"1024", "2048", "4096"}.issubset(std_edges))
        # 接续模板是可选能力：目录里没有 anchor 条目时就是空，前端不显示入口
        self.assertIsInstance(data["defaults"]["anchor"], dict)
        self.assertEqual(len(data["megapixels"]), 4)
        self.assertGreaterEqual(len(data["node_categories"]), 3)


class HardcodeGateTests(Base):
    """硬编码门禁：工具清单、节点号、模板文件名不许再写回前端。

    审计脚本把「数据类硬编码」按类别扫出来（workflow / node_id / model_list /
    endpoint），已经被数据层替代的地方标记豁免。这里把它接进单测：
    新增一处硬编码就让 CI 红，修掉一处不会（基线只减不增）。
    """

    def test_no_new_data_hardcode(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        try:
            import hardcode_audit
        finally:
            sys.path.pop(0)
        hits = hardcode_audit.scan()
        detail = "\n".join(f"  {h['file']}:{h['line']} [{h['rule']}] {h['text']}"
                           for h in hits[:12])
        self.assertEqual(hits, [], "发现数据类硬编码（应迁到目录 / workflows/_spec）：\n" + detail)


class ModelMapGuardTests(Base):
    """映射写错要在提交前就报，别让用户去读 ComfyUI 的 Value not in list。

    背景：占位符机制只保证「配了没有」，不保证「配得对不对」。目录改名、复制时编码
    坏成 U+FFFD、漏了子目录前缀，都能让占位符检查全绿、跑到 ComfyUI 才失败，
    而 ComfyUI 只说一句 Value not in list —— 用户看不出是 .env 的问题。
    """

    def setUp(self):
        super().setUp()
        from app import config, workflow_models

        self.wm = workflow_models
        # 整个测试模块为了假 ComfyUI 把开关关了（见文件头），这里单独打开来测逻辑
        self._old_guard = config.MODEL_GUARD
        config.MODEL_GUARD = True
        self._old_map = os.environ.get("SIMPLE_MODEL_MAP")
        os.environ["SIMPLE_MODEL_MAP"] = json.dumps({
            "model-lora-krea2-1.safetensors": "Krea2-功能\\Krea2-编辑identity_edit_v1_2.safetensors",
            "model-unet-5.safetensors": "qwen_image_edit_2511_bf16.safetensors",
        })

    def tearDown(self):
        from app import config

        config.MODEL_GUARD = self._old_guard
        if self._old_map is None:
            os.environ.pop("SIMPLE_MODEL_MAP", None)
        else:
            os.environ["SIMPLE_MODEL_MAP"] = self._old_map
        super().tearDown()

    def test_known_files_pass(self):
        pool = {"Krea2-功能\\Krea2-编辑identity_edit_v1_2.safetensors"}
        wf = {"1": {"class_type": "LoraLoaderModelOnly",
                    "inputs": {"lora_name": "Krea2-功能\\Krea2-编辑identity_edit_v1_2.safetensors"}}}
        self.assertEqual(self.wm.unknown_models(wf, pool), [])

    def test_unknown_file_reports_placeholder_and_hint(self):
        pool = {"Krea2-功能\\Krea2-编辑identity_edit_v1_3.safetensors"}
        wf = {"1": {"class_type": "LoraLoaderModelOnly",
                    "inputs": {"lora_name": "Krea2-功能\\Krea2-编辑identity_edit_v1_2.safetensors"}}}
        bad = self.wm.unknown_models(wf, pool)
        self.assertEqual(len(bad), 1, bad)
        self.assertEqual(bad[0]["placeholder"], "model-lora-krea2-1.safetensors",
                         "报错要说清是 .env 里哪一条，而不是只给个文件名")
        self.assertIn("v1_3", bad[0]["hint"])

    def test_garbled_name_is_reported(self):
        pool = {"anything.safetensors"}
        wf = {"1": {"class_type": "UNETLoader",
                    "inputs": {"unet_name": "Moss\\KOOK-MOSS-SFT-\ufffd\ufffd.safetensors"}}}
        bad = self.wm.unknown_models(wf, pool)
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("\ufffd", bad[0]["value"])

    def test_empty_pool_never_blocks(self):
        wf = {"1": {"inputs": {"unet_name": "whatever.safetensors"}}}
        self.assertEqual(self.wm.unknown_models(wf, set()), [],
                         "拿不到清单时不能判人家有错")

    def test_ensure_known_skips_when_comfy_unreachable(self):
        from app import comfy

        old = comfy.file_options
        comfy.file_options = lambda: (_ for _ in ()).throw(comfy.ComfyError("down"))
        try:
            self.wm.ensure_known({"1": {"inputs": {"unet_name": "nope.safetensors"}}})
        finally:
            comfy.file_options = old

    def test_ensure_known_respects_switch(self):
        from app import comfy, config

        old_flag, old_fn = config.MODEL_GUARD, comfy.file_options
        config.MODEL_GUARD = False
        comfy.file_options = lambda: {"only.safetensors"}
        try:
            self.wm.ensure_known({"1": {"inputs": {"unet_name": "nope.safetensors"}}})
        finally:
            config.MODEL_GUARD, comfy.file_options = old_flag, old_fn

    def test_ensure_known_raises_with_pointer(self):
        from app import comfy

        old = comfy.file_options
        comfy.file_options = lambda: {"other.safetensors"}
        try:
            with self.assertRaises(self.wm.ModelFileMissing) as ctx:
                self.wm.ensure_known({"1": {"class_type": "UNETLoader",
                                            "inputs": {"unet_name": "nope.safetensors"}}})
        finally:
            comfy.file_options = old
        self.assertIn("check_model_map.py", str(ctx.exception),
                      "报错要给出一次看全部条目的入口")

    def test_endpoint_variant_is_not_a_rename(self):
        """云端只装了 turbo 蒸馏版：这不是改名问题，别教用户去 model_maps 里硬指过去。

        2026-11-28 ep-f466eb90c0 实证：工作流要 qwen_image_2.1_int8_convrot，
        那台机器只有 qwen_image_2.1_turbo_int8_convrot。名字像、权重不是一套，
        指过去等于拿原权重的 20 步 / CFG 2.5 去跑蒸馏版——能出图，但画质变味。
        所以这种情形不能复用「配同义名」那套话术。
        """
        from app import comfy

        old = comfy.file_options
        saved_info = dict(comfy._INFO_CACHE)
        comfy._INFO_CACHE.clear()  # 别让别的用例留下的节点表替我们决定候选
        comfy.file_options = lambda: {"qwen_image_2.1_turbo_int8_convrot.safetensors"}
        try:
            with self.assertRaises(self.wm.ModelFileMissing) as ctx:
                self.wm.ensure_known({"1": {"class_type": "UNETLoader", "inputs": {
                    "unet_name": "qwen_image_2.1_int8_convrot.safetensors"}}},
                    endpoint_id="ep-cloud")
        finally:
            comfy.file_options = old
            comfy._INFO_CACHE.clear()
            comfy._INFO_CACHE.update(saved_info)
        msg = str(ctx.exception)
        self.assertIn("不是同一个文件", msg)
        self.assertIn("qwen_image_2.1_turbo_int8_convrot.safetensors", msg)
        self.assertNotIn("配同义名", msg, "蒸馏版不能靠改名顶替")

    def test_quantization_sibling_is_still_a_rename(self):
        """同一个模型的另一种精度：改名表指过去是对的，话术照旧。"""
        from app import comfy

        old = comfy.file_options
        saved_info = dict(comfy._INFO_CACHE)
        comfy._INFO_CACHE.clear()
        comfy.file_options = lambda: {"qwen_image_2.1_fp8_scaled.safetensors"}
        try:
            with self.assertRaises(self.wm.ModelFileMissing) as ctx:
                self.wm.ensure_known({"1": {"class_type": "UNETLoader", "inputs": {
                    "unet_name": "qwen_image_2.1_int8_convrot.safetensors"}}},
                    endpoint_id="ep-cloud")
        finally:
            comfy.file_options = old
            comfy._INFO_CACHE.clear()
            comfy._INFO_CACHE.update(saved_info)
        msg = str(ctx.exception)
        self.assertIn("配同义名", msg)
        self.assertNotIn("不是同一个文件", msg)

    def test_weights_key_ignores_precision_only(self):
        self.assertEqual(self.wm._weights_key("qwen_image_2.1_int8_convrot.safetensors"),
                         self.wm._weights_key("Qwen/qwen_image_2.1_bf16.safetensors"))
        self.assertNotEqual(self.wm._weights_key("qwen_image_2.1_int8_convrot.safetensors"),
                            self.wm._weights_key("qwen_image_2.1_turbo_int8_convrot.safetensors"))

    def test_endpoint_map_rewrites_only_its_own_endpoint(self):
        """云端那台机器是另一套命名：端点表只在该端点生效，本机不动。"""
        from app import config, model_maps

        old = config.DATA_DIR
        tmp = tempfile.mkdtemp(prefix="mm-")
        config.DATA_DIR = Path(tmp)
        model_maps._CACHE.update({"path": "", "mtime": -1.0, "data": None})
        try:
            model_maps.save("ep-cloud", {
                "Qwen\\qwen3vl_8b_int8_convrot.safetensors": "qwen3vl_8b_bf16.safetensors",
                "model-unet-6.safetensors": "qwen_image_2.1_bf16.safetensors",
            })
            work = {"1": {"class_type": "CLIPLoader", "inputs": {
                "clip_name": "Qwen\\qwen3vl_8b_int8_convrot.safetensors"}},
                "2": {"class_type": "UNETLoader", "inputs": {
                    "unet_name": "qwen_image_2.1_int8_convrot.safetensors"}}}
            # 全局表已经把 model-unet-6 换成了本机名；端点表要能反查回占位符
            table = {"model-unet-6.safetensors": "qwen_image_2.1_int8_convrot.safetensors"}
            cloud = self.wm.relocalize(work, "ep-cloud", table)
            self.assertEqual(cloud["1"]["inputs"]["clip_name"], "qwen3vl_8b_bf16.safetensors")
            self.assertEqual(cloud["2"]["inputs"]["unet_name"], "qwen_image_2.1_bf16.safetensors")
            # 没配表的端点（比如本机）原样返回
            self.assertEqual(self.wm.relocalize(work, "ep-local", table), work)
            self.assertEqual(self.wm.relocalize(work, "", table), work)
        finally:
            config.DATA_DIR = old
            model_maps._CACHE.update({"path": "", "mtime": -1.0, "data": None})
            shutil.rmtree(tmp, ignore_errors=True)

    def test_endpoint_map_wildcard_covers_new_endpoint(self):
        """通配表兜住「从同一镜像开出来的新机器」：端点 id 每次都换，命名不变。

        2026-11-28 实测：给 ep-8aee315264 配好 6 条反斜杠别名后换台机器，
        端点变成 ep-660bf7c826，18 个模型又全被判「ComfyUI 不认」。
        """
        from app import config, model_maps

        old = config.DATA_DIR
        tmp = tempfile.mkdtemp(prefix="mm-")
        config.DATA_DIR = Path(tmp)
        model_maps._CACHE.update({"path": "", "mtime": -1.0, "data": None})
        try:
            model_maps.save(model_maps.WILDCARD, {
                "Qwen\\qwen3vl_8b_int8_convrot.safetensors":
                    "Qwen/qwen3vl_8b_int8_convrot.safetensors",
            })
            # 从没配过的端点也拿到通配表
            self.assertEqual(model_maps.table("ep-never-seen"),
                             {"Qwen\\qwen3vl_8b_int8_convrot.safetensors":
                              "Qwen/qwen3vl_8b_int8_convrot.safetensors"})
            # 精确表叠加在通配之上，同键以精确为准
            model_maps.save("ep-special", {
                "Qwen\\qwen3vl_8b_int8_convrot.safetensors": "qwen3vl_8b_bf16.safetensors",
                "model-unet-6.safetensors": "qwen_image_2.1_bf16.safetensors",
            })
            rows = model_maps.table("ep-special")
            self.assertEqual(rows["Qwen\\qwen3vl_8b_int8_convrot.safetensors"],
                             "qwen3vl_8b_bf16.safetensors", "同键精确优先")
            self.assertEqual(rows["model-unet-6.safetensors"],
                             "qwen_image_2.1_bf16.safetensors", "精确表独有的键也在")
            # 没选中端点时不套通配：走全局闸门，不该被改
            self.assertEqual(model_maps.table(""), {})
        finally:
            config.DATA_DIR = old
            model_maps._CACHE.update({"path": "", "mtime": -1.0, "data": None})
            shutil.rmtree(tmp, ignore_errors=True)

    def test_endpoint_map_skips_wildcard_for_local_endpoint(self):
        """本机端点不吃通配表：通配写的是云机命名，套到本机等于把 `\\` 改成 `/`。

        2026-11-28 实证：通配里一条 `FLUX2-IDEOGRAM4\\flux2-vae` → `/` 的改写，
        提交本机 8188 时照样生效，ComfyUI 当场回 `Value not in list`，整张图卡死。
        判定按**地址**认（回环），不按端点 id 或渠道名——用户会自己登记本机渠道。
        """
        from app import comfy, config, model_maps

        old = config.DATA_DIR
        tmp = tempfile.mkdtemp(prefix="mm-")
        config.DATA_DIR = Path(tmp)
        model_maps._CACHE.update({"path": "", "mtime": -1.0, "data": None})
        try:
            model_maps.save(model_maps.WILDCARD, {
                "FLUX2-IDEOGRAM4\\flux2-vae.safetensors":
                    "FLUX2-IDEOGRAM4/flux2-vae.safetensors",
            })
            self.assertEqual(model_maps.table("ep-local", local=True), {},
                             "本机端点不拿通配表")
            self.assertEqual(model_maps.table("ep-local"),
                             {"FLUX2-IDEOGRAM4\\flux2-vae.safetensors":
                              "FLUX2-IDEOGRAM4/flux2-vae.safetensors"},
                             "云机照旧吃通配")
            # 明确给本机配的条目照常生效（那是用户写的，不是猜的）
            model_maps.save("ep-local", {
                "model-vae-flux2-ideogram4-1.safetensors":
                    "FLUX2-IDEOGRAM4\\flux2-vae.safetensors"})
            self.assertEqual(model_maps.table("ep-local", local=True),
                             {"model-vae-flux2-ideogram4-1.safetensors":
                              "FLUX2-IDEOGRAM4\\flux2-vae.safetensors"})
            # 走真实判定：绑回环端点 → 只认精确条目；绑云端 → 吃通配
            comfy.bind_target({"endpoint_id": "ep-local", "base": "http://127.0.0.1:8188"})
            try:
                self.assertEqual(self.wm.endpoint_mapping("ep-local"),
                                 {"model-vae-flux2-ideogram4-1.safetensors":
                                  "FLUX2-IDEOGRAM4\\flux2-vae.safetensors"})
            finally:
                comfy.bind_target(None)
            comfy.bind_target({"endpoint_id": "ep-cloud-2",
                               "base": "https://abc.container.x-gpu.com"})
            try:
                self.assertEqual(self.wm.endpoint_mapping("ep-cloud-2"),
                                 {"FLUX2-IDEOGRAM4\\flux2-vae.safetensors":
                                  "FLUX2-IDEOGRAM4/flux2-vae.safetensors"})
            finally:
                comfy.bind_target(None)
        finally:
            config.DATA_DIR = old
            model_maps._CACHE.update({"path": "", "mtime": -1.0, "data": None})
            shutil.rmtree(tmp, ignore_errors=True)

    def test_rejected_name_is_repaired_from_endpoint_own_list(self):
        """ComfyUI 的报错本身就带着「我这儿有哪些」：按它改，比我们的缓存可信。

        两种响应形态都认（新版 `extra_info` 结构化、老版只有 python 味的
        `details`），挑不出唯一候选就保持原样——猜错等于静默跑另一个模型。
        """
        from app import comfy

        wf = {"80": {"class_type": "VAELoader",
                     "inputs": {"vae_name": "FLUX2-IDEOGRAM4/flux2-vae.safetensors"}}}
        body = {"node_errors": {"80": {"class_type": "VAELoader", "errors": [{
            "type": "value_not_in_list", "message": "Value not in list",
            "details": "vae_name: 'FLUX2-IDEOGRAM4/flux2-vae.safetensors' not in "
                       "['FLUX2-IDEOGRAM4\\flux2-vae.safetensors', "
                       "'Flux\\flux2-vae.safetensors']",
            "extra_info": {
                "input_name": "vae_name",
                "received_value": "FLUX2-IDEOGRAM4/flux2-vae.safetensors",
                "input_config": [["FLUX2-IDEOGRAM4\\flux2-vae.safetensors",
                                  "Flux\\flux2-vae.safetensors"]],
            },
        }]}}}
        rows = comfy.value_repairs(body)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["node"], rows[0]["input"]), ("80", "vae_name"))
        self.assertEqual(len(rows[0]["options"]), 2, "候选清单要一起带出来")
        fixed, changes = self.wm.apply_repairs(wf, rows)
        self.assertEqual(fixed["80"]["inputs"]["vae_name"],
                         "FLUX2-IDEOGRAM4\\flux2-vae.safetensors", "按目录段挑唯一那一个")
        self.assertEqual(wf["80"]["inputs"]["vae_name"],
                         "FLUX2-IDEOGRAM4/flux2-vae.safetensors", "原图不被就地改")
        self.assertEqual(changes[0]["placeholder"], "")
        # 目录段也分不出来 → 保持原样，交给上层报原始错误
        vague = [{"node": "80", "input": "vae_name",
                  "value": "FLUX2-IDEOGRAM4/flux2-vae.safetensors",
                  "options": ["A\\flux2-vae.safetensors", "B\\flux2-vae.safetensors"]}]
        same, none = self.wm.apply_repairs(wf, vague)
        self.assertEqual(none, [])
        self.assertEqual(same, wf, "不猜：宁可失败也不静默换模型")
        # 老版只有 details：ComfyUI 按 repr 输出，反斜杠是转义过的
        legacy = {"node_errors": {"6": {"class_type": "VAELoader", "errors": [{
            "message": "Value not in list",
            "details": "vae_name: 'A/x.safetensors' not in ['A\\\\x.safetensors']"}]}}}
        rows2 = comfy.value_repairs(legacy)
        self.assertEqual((rows2[0]["input"], rows2[0]["options"]),
                         ("vae_name", ["A\\x.safetensors"]))
        # 没转义的（literal_eval 会炸）也照样把候选名拿出来
        raw = {"node_errors": {"6": {"errors": [{
            "message": "Value not in list",
            "details": "vae_name: 'A/x.safetensors' not in ['A\\x.safetensors']"}]}}}
        self.assertEqual(comfy.value_repairs(raw)[0]["options"], ["A\\x.safetensors"])
        # 别的校验失败不改名
        self.assertEqual(comfy.value_repairs({"node_errors": {"6": {"errors": [
            {"message": "Required input is missing", "details": "unet_name"}]}}}), [])

    def test_submit_carries_candidate_list_for_auto_repair(self):
        """带候选清单的 400 → ComfyValidation（可自动修一次）；别的仍是 ComfyError。"""
        from app import comfy

        class FakeResp:
            status_code = 400

            def __init__(self, body):
                self._body = body

            def json(self):
                return self._body

        class Client:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, path, json=None):  # noqa: A002 - 对齐 requests 的签名
                return FakeResp(self.body)

        bad = {"node_errors": {"80": {"class_type": "VAELoader", "errors": [{
            "type": "value_not_in_list", "message": "Value not in list",
            "details": "vae_name: 'a/b.safetensors' not in ['a\\b.safetensors']"}]}}}
        graph = {"80": {"class_type": "VAELoader", "inputs": {"vae_name": "a/b.safetensors"}}}
        with mock.patch.object(comfy, "_client", lambda *a, **k: Client(bad)):
            with self.assertRaises(comfy.ComfyValidation) as hit:
                comfy.submit(graph, "unit")
        self.assertTrue(comfy.value_repairs(hit.exception.body), "异常要带上原始响应")
        with mock.patch.object(comfy, "_client",
                               lambda *a, **k: Client({"error": {"type": "x"}})):
            with self.assertRaises(comfy.ComfyError) as other:
                comfy.submit(graph, "unit")
        self.assertNotIsInstance(other.exception, comfy.ComfyValidation,
                                 "改名字修不好的失败别引诱重试")

    def test_task_retries_once_after_repairing_names(self):
        """提交被拒 → 按候选清单改一次 → 重提；改写记进 model_rewrites 并重落快照。"""
        from app import comfy, tasks

        wf = {"80": {"class_type": "VAELoader",
                     "inputs": {"vae_name": "FLUX2-IDEOGRAM4/flux2-vae.safetensors"}}}
        body = {"node_errors": {"80": {"class_type": "VAELoader", "errors": [{
            "type": "value_not_in_list", "message": "Value not in list",
            "extra_info": {"input_name": "vae_name",
                           "received_value": "FLUX2-IDEOGRAM4/flux2-vae.safetensors",
                           "input_config": [["FLUX2-IDEOGRAM4\\flux2-vae.safetensors",
                                             "Flux\\flux2-vae.safetensors"]]}}]}}}
        seen, notes = [], []

        def fake_submit(workflow, client_id="libtvs"):
            seen.append(json.loads(json.dumps(workflow)))
            if len(seen) == 1:
                raise comfy.ComfyValidation("Value not in list", body)
            return "pid-after-repair"

        with mock.patch.object(comfy, "submit", fake_submit), \
                mock.patch.object(tasks, "_update",
                                  lambda task_id, **patch: notes.append(patch)), \
                mock.patch.object(tasks, "_capture_snapshot",
                                  lambda *a, **k: "snap-repaired"):
            pid, final, rewrites, snap = tasks._submit_workflow(
                "task-x", wf, {}, {}, [], "snap-original")
        self.assertEqual(pid, "pid-after-repair")
        self.assertEqual(len(seen), 2, "只重提一次")
        self.assertEqual(final["80"]["inputs"]["vae_name"],
                         "FLUX2-IDEOGRAM4\\flux2-vae.safetensors")
        self.assertEqual(rewrites[0]["from"], "FLUX2-IDEOGRAM4/flux2-vae.safetensors")
        self.assertEqual(snap, "snap-repaired", "快照要跟着重落")
        self.assertTrue(any("重提" in str(row.get("event", "")) for row in notes),
                        "用户要能看到「自动改过名」")

    def test_unknown_models_hint_stays_in_family(self):
        """同族没有可对应的文件时不许给假线索（云端只有 H3 时别把 Krea2 指到 H3 上）。"""
        pool = {"minimax_h3_ref2va_int8_convrot.safetensors",
                "qwen_image_2.1_bf16.safetensors"}
        rows = self.wm.unknown_models(
            {"1": {"inputs": {"unet_name": "krea2_turbo_int8_convrot.safetensors"}}}, pool)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["hint"], "", "跨族猜测会把用户指向不存在的对应关系")

    def test_ensure_nodes_checks_current_endpoint(self):
        """提交前按执行端节点表核对 class_type；缺失时点名端点，不是笼统报本地。"""
        from app import config, comfy

        old_flag, old_info, old_target = (config.NODE_GUARD, comfy.object_info,
                                          comfy.current_target)
        config.NODE_GUARD = True
        comfy.object_info = lambda: {"UNETLoader": {}, "CLIPLoader": {}}
        comfy.current_target = lambda: {"base": "https://cloud.example.com"}
        try:
            with self.assertRaises(self.wm.NodeMissing) as ctx:
                self.wm.ensure_nodes({
                    "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "a.safetensors"}},
                    "2": {"class_type": "ConditioningKrea2Rebalance", "inputs": {}},
                }, "ep-cloud")
            msg = str(ctx.exception)
            self.assertIn("ConditioningKrea2Rebalance", msg)
            self.assertIn("ep-cloud", msg)
            self.assertIn("cloud.example.com", msg)
            # 全都在就不报
            self.wm.ensure_nodes({"1": {"class_type": "CLIPLoader"}}, "ep-cloud")
            # 节点表拿不到时跳过：查不了不等于没装
            comfy.object_info = lambda: (_ for _ in ()).throw(comfy.ComfyError("offline"))
            self.wm.ensure_nodes({"1": {"class_type": "ConditioningKrea2Rebalance"}}, "ep-cloud")
        finally:
            config.NODE_GUARD, comfy.object_info, comfy.current_target = (
                old_flag, old_info, old_target)

    def test_audit_row_carries_endpoint(self):
        """任务审计行要带 endpoint，否则云端任务在任务中心被显示成本地。"""
        from app import tasks

        row = tasks._audit_row({"task_id": "task_x", "status": "succeeded",
                                "endpoint": "https://cloud.example.com"})
        self.assertEqual(row["endpoint"], "https://cloud.example.com")

    def test_task_center_row_marks_remote_comfy_as_cloud(self):
        """任务中心那本账也要按 endpoint 分来源，并把地址带到详情。"""
        from app import tasks

        row = tasks.row_of({"task_id": "task_x", "status": "succeeded",
                            "type": "comfy",
                            "endpoint": "https://pod.swiftlink17.lightcc.cloud"})
        self.assertEqual(row["source"], "comfy-cloud")
        self.assertEqual(row["source_label"], "云端 ComfyUI")
        self.assertEqual(row["endpoint"], "https://pod.swiftlink17.lightcc.cloud")



class AlignModelsTests(Base):
    """提交前不改用户的模型名：工作流里写什么就交什么（2026-11-29 拍板）。

    改名要靠「本机节点表」，而那份缓存可能来自另一台机器；猜出来的对齐等于替用户
    换模型。名字真不对时让 ComfyUI 当场说，再按它给的候选清单改一次同名文件。
    """

    def setUp(self):
        super().setUp()
        from app import config, workflow_models

        self.wm = workflow_models
        self._old = config.MODEL_GUARD

    def tearDown(self):
        from app import config

        config.MODEL_GUARD = self._old
        super().tearDown()

    def _wf(self):
        return {"1": {"class_type": "CLIPLoader",
                      "inputs": {"clip_name": "Qwen\\qwen3.5_9b_int8_convrot.safetensors"}}}

    def test_switch_off_keeps_workflow_values(self):
        from app import config

        config.MODEL_GUARD = False
        out, changes = self.wm.align_models(self._wf())
        self.assertEqual(out["1"]["inputs"]["clip_name"],
                         "Qwen\\qwen3.5_9b_int8_convrot.safetensors",
                         "默认不改用户工作流里的模型名（含子目录写法）")
        self.assertEqual(changes, [])

    def test_switch_on_still_aligns_for_debug(self):
        from app import comfy, config

        config.MODEL_GUARD = True
        old = comfy.file_options
        comfy.file_options = lambda: {"Qwen/qwen3.5_9b_int8_convrot.safetensors"}
        try:
            out, changes = self.wm.align_models(self._wf())
        finally:
            comfy.file_options = old
        self.assertEqual(out["1"]["inputs"]["clip_name"],
                         "Qwen/qwen3.5_9b_int8_convrot.safetensors")
        self.assertEqual(len(changes), 1)


class ModelPathNormalizeTests(Base):
    """提交前按执行端候选清单对齐模型路径写法（2026-11-28 云端 8188 实证）。

    现象：工作流里是 `Qwen\\qwen3vl_8b_int8_convrot.safetensors`（Windows 子目录写法），
    云端 Linux 的 ComfyUI 只认 `Qwen/qwen3vl_8b_int8_convrot.safetensors` —— 反斜杠在
    Linux 里不是分隔符，只是文件名里的一个字符。于是 18 个模型逐个报「ComfyUI 不认」，
    而文件其实一个不缺。改名表（data/model_maps.json）能按端点硬配，但换一台机器就
    得再配一遍；按对方自己的清单反查，连「多写了一层子目录」也一并修掉。
    """

    def setUp(self):
        super().setUp()
        from app import workflow_models

        self.wm = workflow_models

    def test_backslash_switches_to_pool_separator(self):
        pool = {"Moss/KOOK-MOSS-SFT-观澜.safetensors",
                "Qwen/qwen3vl_8b_int8_convrot.safetensors"}
        wf = {"1": {"inputs": {"lora_name": "Moss\\KOOK-MOSS-SFT-观澜.safetensors",
                               "clip_name": "Qwen\\qwen3vl_8b_int8_convrot.safetensors"}}}
        out, changes = self.wm.normalize_to_pool(wf, pool, {})
        self.assertEqual(out["1"]["inputs"]["lora_name"], "Moss/KOOK-MOSS-SFT-观澜.safetensors")
        self.assertEqual(out["1"]["inputs"]["clip_name"], "Qwen/qwen3vl_8b_int8_convrot.safetensors")
        self.assertEqual(len(changes), 2, changes)

    def test_extra_subdir_is_dropped(self):
        """pool 里文件就在根目录时，工作流多写的 `Qwen\\` 前缀也该去掉。"""
        pool = {"qwen3vl_32b_minimax_h3_int8_convrot.safetensors"}
        wf = {"1": {"inputs": {
            "clip_name": "Qwen\\qwen3vl_32b_minimax_h3_int8_convrot.safetensors"}}}
        out, _changes = self.wm.normalize_to_pool(wf, pool, {})
        self.assertEqual(out["1"]["inputs"]["clip_name"],
                         "qwen3vl_32b_minimax_h3_int8_convrot.safetensors")

    def test_ambiguous_leaf_is_left_alone(self):
        """两个子目录下同名文件时不猜：保持原样，让 ensure_known 照常报错。

        猜错目录比保持原样更糟——原样至少会报错，猜错会静默跑另一个模型。
        """
        pool = {"a/x.safetensors", "b/x.safetensors"}
        wf = {"1": {"inputs": {"unet_name": "c\\x.safetensors"}}}
        out, changes = self.wm.normalize_to_pool(wf, pool, {})
        self.assertEqual(out["1"]["inputs"]["unet_name"], "c\\x.safetensors")
        self.assertEqual(changes, [])

    def test_already_known_and_non_model_strings_untouched(self):
        pool = {"ok.safetensors"}
        wf = {"1": {"inputs": {"unet_name": "ok.safetensors", "image": "example.png"}}}
        out, changes = self.wm.normalize_to_pool(wf, pool, {})
        self.assertEqual(out["1"]["inputs"]["image"], "example.png")
        self.assertEqual(out["1"]["inputs"]["unet_name"], "ok.safetensors")
        self.assertEqual(changes, [])

    def test_missing_pool_is_not_an_error(self):
        """读不到候选清单就原样交下去：查不了不等于配错，更不能让任务在提交前挂掉。"""
        wf = {"1": {"inputs": {"unet_name": "Moss\\x.safetensors"}}}
        out, changes = self.wm.normalize_to_pool(wf, set(), {})
        self.assertEqual(out, wf)
        self.assertEqual(changes, [])

    def test_health_report_uses_same_alignment_as_submit(self):
        """体检脚本的分档要和提交口径一致：同名不同写法算「自动对齐」，不算跑不起来。

        2026-11-28 云端实证：脚本只做严格成员判断，把 `Qwen\\x` 那批全报成
        「生成目录里的工具跑不起来」，而提交前 `normalize_to_pool` 本来就会改成
        `Qwen/x` —— 假警报会把用户引去改本来就对的配置。
        """
        import importlib.util
        from pathlib import Path as _Path

        path = _Path(__file__).resolve().parent.parent / "scripts" / "check_model_map.py"
        spec = importlib.util.spec_from_file_location("check_model_map_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        self.assertEqual(mod.aligned("Qwen\\qwen3vl_8b.safetensors",
                                     ["Qwen/qwen3vl_8b.safetensors"]),
                         "Qwen/qwen3vl_8b.safetensors")
        self.assertEqual(mod.aligned("Moss\\x.safetensors",
                                     ["a/x.safetensors", "b/x.safetensors"]), "",
                         "同名多目录不猜（猜错等于静默跑另一个文件）")
        self.assertEqual(mod.aligned("nope.safetensors", ["other.safetensors"]), "")
        self.assertTrue(mod.is_local_url("http://127.0.0.1:8188"))
        self.assertFalse(mod.is_local_url("https://bs6wz8pzjbptvlqc-8188.container.x-gpu.com"))

    def test_health_report_tables_follow_submit_semantics(self):
        """体检叠加端点表的口径要和 relocalize 一致：通配只给云机、真实名键要反查。"""
        import importlib.util
        import json as _json
        from pathlib import Path as _Path

        path = _Path(__file__).resolve().parent.parent / "scripts" / "check_model_map.py"
        spec = importlib.util.spec_from_file_location("check_model_map_under_test2", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        tmp = Path(tempfile.mkdtemp(prefix="cm-"))
        (tmp / "data").mkdir()
        (tmp / "data" / "model_maps.json").write_text(_json.dumps({"version": 1, "endpoints": {
            "*": {"A\\x.safetensors": "A/x.safetensors"},
            "ep-x": {"model-b.safetensors": "B/y.safetensors"},
        }}), encoding="utf-8")
        old_root, mod.ROOT = mod.ROOT, tmp
        try:
            table = {"model-a.safetensors": "A\\x.safetensors",
                     "model-b.safetensors": "B\\y.safetensors",
                     "model-c.safetensors": "C\\z.safetensors"}
            cloud = mod.merged_mapping(table, "ep-x", local=False)
            local = mod.merged_mapping(table, "ep-x", local=True)
            self.assertEqual(cloud["model-a.safetensors"], "A/x.safetensors",
                             "通配项按「真实名 → 占位符」反查后覆盖")
            self.assertEqual(cloud["model-b.safetensors"], "B/y.safetensors",
                             "端点表直接按占位符写也要生效")
            self.assertEqual(cloud["model-c.safetensors"], "C\\z.safetensors")
            self.assertEqual(local["model-a.safetensors"], "A\\x.safetensors",
                             "本机端点不吃通配（会把 Windows 的 \\ 改成 /）")
        finally:
            mod.ROOT = old_root

    # ---- 「该节点该输入」口径（2026-11-28 本机实证）--------------------------
    # 现象：改名表把本机名 `Qwen\\x` 改成了 `/` 写法，全节点表的并集里「认」
    # （某个自定义节点按 `/` 列），于是占位符检查、模型体检全绿，提交过去被
    # ComfyUI 原生 CLIPLoader 拒单（Value not in list）。并集认 ≠ 这个节点认。

    @staticmethod
    def _info(**nodes) -> dict:
        """迷你节点表：{class_type: (input_name, options)} → object_info 的那一段形状。"""
        return {cls: {"input": {"required": {name: [list(opts)]}}}
                for cls, (name, opts) in nodes.items()}

    def test_union_accepts_but_node_rejects(self):
        """并集里有两种写法、这个节点只列反斜杠：必须改回这个节点认的那一种。"""
        pool = {"Qwen\\qwen3vl_8b_int8_convrot.safetensors",
                "Qwen/qwen3vl_8b_int8_convrot.safetensors"}
        info = self._info(CLIPLoader=("clip_name", ["Qwen\\qwen3vl_8b_int8_convrot.safetensors"]),
                          AICG3D_H3Loader=("text_encoder", ["Qwen/qwen3vl_8b_int8_convrot.safetensors"]))
        wf = {"1": {"class_type": "CLIPLoader", "inputs": {
            "clip_name": "Qwen/qwen3vl_8b_int8_convrot.safetensors"}}}
        # 老口径（只有并集）：值在并集里，不动 —— 这就是截图里那次失败
        out, changes = self.wm.normalize_to_pool(wf, pool, {}, {})
        self.assertEqual(out["1"]["inputs"]["clip_name"], "Qwen/qwen3vl_8b_int8_convrot.safetensors")
        self.assertEqual(changes, [])
        # 新口径：按这个节点的清单纠回，并记一笔改写
        out, changes = self.wm.normalize_to_pool(wf, pool, {}, info)
        self.assertEqual(out["1"]["inputs"]["clip_name"], "Qwen\\qwen3vl_8b_int8_convrot.safetensors")
        self.assertEqual(changes, [{"from": "Qwen/qwen3vl_8b_int8_convrot.safetensors",
                                    "to": "Qwen\\qwen3vl_8b_int8_convrot.safetensors",
                                    "placeholder": ""}])

    def test_same_leaf_follows_written_directory(self):
        """两个目录下同名文件：按工作流写的目录段（不分大小写与分隔符）对上唯一的那一个。"""
        pool = {"FLUX2-IDEOGRAM4\\flux2-vae.safetensors", "Flux\\flux2-vae.safetensors"}
        info = self._info(VAELoader=("vae_name", sorted(pool)))
        wf = {"1": {"class_type": "VAELoader", "inputs": {
            "vae_name": "FLUX2-IDEOGRAM4/flux2-vae.safetensors"}}}
        out, changes = self.wm.normalize_to_pool(wf, pool, {}, info)
        self.assertEqual(out["1"]["inputs"]["vae_name"], "FLUX2-IDEOGRAM4\\flux2-vae.safetensors")
        self.assertEqual(len(changes), 1)
        # 目录也对不上（工作流写的是第三个目录）就仍然不猜
        wf["1"]["inputs"]["vae_name"] = "flux2-ideogram4\\flux2-vae.safetensors"
        self.assertEqual(self.wm.normalize_to_pool(wf, pool, {}, info)[0]["1"]["inputs"]["vae_name"],
                         "FLUX2-IDEOGRAM4\\flux2-vae.safetensors", "大小写不同仍是同一个目录")
        wf["1"]["inputs"]["vae_name"] = "Other/flux2-vae.safetensors"
        out, changes = self.wm.normalize_to_pool(wf, pool, {}, info)
        self.assertEqual(out["1"]["inputs"]["vae_name"], "Other/flux2-vae.safetensors")
        self.assertEqual(changes, [])

    def test_node_without_match_does_not_fall_back_to_union(self):
        """这个节点的清单里没有可对应的：保持原样交给 ensure_known 点名，不拿并集糊过去。"""
        pool = {"Qwen\\x.safetensors", "Other/y.safetensors"}
        info = self._info(CLIPLoader=("clip_name", ["Other/y.safetensors"]),
                          SomeLoader=("weights", ["Qwen\\x.safetensors"]))
        wf = {"1": {"class_type": "CLIPLoader", "inputs": {"clip_name": "Qwen/x.safetensors"}}}
        out, changes = self.wm.normalize_to_pool(wf, pool, {}, info)
        self.assertEqual(out["1"]["inputs"]["clip_name"], "Qwen/x.safetensors")
        self.assertEqual(changes, [])
        bad = self.wm.unknown_models(out, pool, {}, info)
        self.assertEqual([row["value"] for row in bad], ["Qwen/x.safetensors"])
        self.assertEqual(bad[0]["node"], "CLIPLoader.clip_name", "报错要点名是哪个节点的哪个输入")
        self.assertEqual(bad[0]["hint"], "", "这个输入的候选里没有同名的，不许拿别的节点的来凑")
        # 末段对得上、只是目录不同：这个节点只认 Other 目录下的那一个，就改过去
        wf["1"]["inputs"]["clip_name"] = "Qwen/y.safetensors"
        out, changes = self.wm.normalize_to_pool(wf, pool, {}, info)
        self.assertEqual(out["1"]["inputs"]["clip_name"], "Other/y.safetensors")
        self.assertEqual(len(changes), 1)

    def test_unknown_models_reports_node_and_hint(self):
        """截图那次：值是 `/` 写法，节点只列 `\\` → 报出节点.输入 + 最接近的候选。"""
        from unittest.mock import patch
        from app import comfy, config

        guard = config.MODEL_GUARD
        config.MODEL_GUARD = True  # tests 顶部为了别的用例把它关了；这里要的就是它开着
        pool = {"Qwen\\qwen3vl_8b_int8_convrot.safetensors",
                "Qwen/qwen3vl_8b_int8_convrot.safetensors"}
        info = self._info(CLIPLoader=("clip_name", ["Qwen\\qwen3vl_8b_int8_convrot.safetensors"]))
        wf = {"1": {"class_type": "CLIPLoader", "inputs": {
            "clip_name": "Qwen/qwen3vl_8b_int8_convrot.safetensors"}}}
        # 没有节点表（老口径）：并集认 → 不报（这正是以前放过它的原因）
        self.assertEqual(self.wm.unknown_models(wf, pool), [])
        bad = self.wm.unknown_models(wf, pool, {}, info)
        self.assertEqual(len(bad), 1, bad)
        self.assertEqual(bad[0]["value"], "Qwen/qwen3vl_8b_int8_convrot.safetensors")
        self.assertEqual(bad[0]["hint"], "Qwen\\qwen3vl_8b_int8_convrot.safetensors")
        self.assertEqual(bad[0]["node"], "CLIPLoader.clip_name")
        try:
            with patch.object(comfy, "file_options", lambda: pool), \
                    patch.object(comfy, "cached_info", lambda: info):
                with self.assertRaises(self.wm.ModelFileMissing) as ctx:
                    self.wm.ensure_known(wf, "ep-local")
        finally:
            config.MODEL_GUARD = guard
        text = str(ctx.exception)
        self.assertIn("CLIPLoader.clip_name", text)
        self.assertIn("Qwen\\qwen3vl_8b_int8_convrot.safetensors", text)
        self.assertIn("ep-local", text)

    def test_same_value_reported_once_per_node_list(self):
        """同一个值在两个节点里各有一份清单：提示不同就各报一次，不按值去重吞掉一个。"""
        pool = {"A\\x.safetensors", "B\\x.safetensors"}
        info = self._info(LoaderA=("model", ["A\\x.safetensors"]),
                          LoaderB=("model", ["B\\x.safetensors"]))
        wf = {"1": {"class_type": "LoaderA", "inputs": {"model": "c/x.safetensors"}},
              "2": {"class_type": "LoaderB", "inputs": {"model": "c/x.safetensors"}}}
        bad = self.wm.unknown_models(wf, pool, {}, info)
        self.assertEqual([(row["node"], row["hint"]) for row in bad],
                         [("LoaderA.model", "A\\x.safetensors"),
                          ("LoaderB.model", "B\\x.safetensors")])
        # 两个节点清单一样就只报一次
        info = self._info(LoaderA=("model", ["A\\x.safetensors"]),
                          LoaderB=("model", ["A\\x.safetensors"]))
        self.assertEqual(len(self.wm.unknown_models(wf, pool, {}, info)), 1)

    def test_inputs_without_file_enum_use_union(self):
        """输入不是文件型枚举（自定义节点用字符串收模型名）：说不准，退回并集的老口径。"""
        pool = {"Moss\\x.safetensors"}
        info = {"MyLoader": {"input": {"required": {"name": ["STRING", {"multiline": False}],
                                                    "mode": ["enable", "disable"]}}}}
        wf = {"1": {"class_type": "MyLoader", "inputs": {"name": "Moss/x.safetensors",
                                                       "mode": "disable"}}}
        out, changes = self.wm.normalize_to_pool(wf, pool, {}, info)
        self.assertEqual(out["1"]["inputs"]["name"], "Moss\\x.safetensors")
        self.assertEqual(len(changes), 1)
        # 节点表里没这个节点（没装节点包）也一样退回并集
        out, _changes = self.wm.normalize_to_pool(wf, pool, {}, self._info(Other=("x", ["y.safetensors"])))
        self.assertEqual(out["1"]["inputs"]["name"], "Moss\\x.safetensors")

    def test_options_in_and_cached_info(self):
        """options_in 是纯函数；cached_info 只读内存，缓存空时返回空表、绝不走网络。"""
        from app import comfy

        info = {"CLIPLoader": {"input": {"required": {
            "clip_name": [["a.safetensors", "b.safetensors"]],
            "device": [["default", "cpu"]]}}},
                "LoadAudio": {"input": {"required": {
                    "audio": ["COMBO", {"options": ["x.wav", "y.mp3"]}]}}}}
        self.assertEqual(comfy.options_in(info, "CLIPLoader", "clip_name"), ["a.safetensors", "b.safetensors"])
        self.assertEqual(comfy.options_in(info, "CLIPLoader", "device"), ["default", "cpu"])
        self.assertEqual(comfy.options_in(info, "LoadAudio", "audio"), ["x.wav", "y.mp3"])
        self.assertEqual(comfy.options_in(info, "Nope", "clip_name"), [])
        self.assertEqual(comfy.options_in(info, "CLIPLoader", "nope"), [])
        self.assertEqual(comfy.options_in(None, "CLIPLoader", "clip_name"), [])
        with comfy._INFO_LOCK:
            saved = dict(comfy._INFO_CACHE)
            comfy._INFO_CACHE.clear()
        def _boom(*_args, **_kw):
            raise AssertionError("cached_info 不许走网络")
        fetch = comfy._fetch_info
        comfy._fetch_info = _boom
        try:
            self.assertEqual(comfy.cached_info(), {})
            comfy._INFO_CACHE[comfy._current_base()] = {"data": info, "ts": 1.0}
            self.assertEqual(comfy.cached_info(), info)
            comfy.cached_info()["CLIPLoader"] = None
            self.assertIsNotNone(info["CLIPLoader"], "返回的是浅拷贝，调用方改不坏缓存")
        finally:
            comfy._fetch_info = fetch
            with comfy._INFO_LOCK:
                comfy._INFO_CACHE.clear()
                comfy._INFO_CACHE.update(saved)


class PluginRootsTests(Base):
    """插件根 + 执行池：多 URL 调度、根归属、同机链路（2026-11-15）。"""

    PID = "builtin.comfyui"

    def setUp(self):
        super().setUp()
        from app import exec_pool
        self.poolmod = exec_pool
        self.path = exec_pool.path_of(self.PID)
        self.saved = self.path.read_bytes() if self.path.is_file() else None
        if self.path.is_file():
            self.path.unlink()
        with exec_pool._POOL_LOCK:
            exec_pool._POOLS.clear()

    def tearDown(self):
        from app import comfy, exec_pool
        with exec_pool._POOL_LOCK:
            exec_pool._POOLS.clear()
        if self.saved is None:
            self.path.unlink(missing_ok=True)
        else:
            self.path.write_bytes(self.saved)
        comfy.clear_target()
        comfy._PROMPT_TARGETS.clear()
        super().tearDown()

    def _cfg(self, **kw):
        base = {
            "enabled": True, "mode": "thread", "load_policy": "round_robin",
            "concurrency": 2, "max_workers": 6, "queue_timeout": 30,
            "probe_remote": False, "poll_interval": 0.5,
            "timeouts": {"request": 12, "poll": 90, "interval": 0.5, "download": 45},
            "endpoints": [
                {"id": "ep-a", "url": "http://127.0.0.1:18188", "label": "A",
                 "enabled": True, "weight": 1, "concurrency": 1},
                {"id": "ep-b", "url": "http://127.0.0.1:28188", "label": "B",
                 "enabled": True, "weight": 3, "concurrency": 1},
            ],
        }
        base.update(kw)
        return self.poolmod.normalize(base)

    def test_execution_contract_fails_loud(self):
        ep = self.poolmod
        with self.assertRaises(ep.ExecPoolError):
            ep.normalize({"endpoints": [{"url": "ftp://x"}]})
        with self.assertRaises(ep.ExecPoolError):
            ep.normalize({"load_policy": "magic"})
        with self.assertRaises(ep.ExecPoolError):
            ep.normalize({"concurrency": 8, "max_workers": 2})
        with self.assertRaises(ep.ExecPoolError):
            ep.normalize({"endpoints": [{"url": "http://a"}, {"url": "http://a"}]})
        cfg = self._cfg()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["timeouts"]["poll"], 90)
        self.assertEqual(len(cfg["endpoints"]), 2)
        # 没配过就回落成单 URL 串行，行为等同改造前
        self.assertFalse(ep.defaults(self.PID)["enabled"])

    def test_pool_round_robin_lease_and_stats(self):
        ep = self.poolmod
        pool = ep.Pool(self.PID, self._cfg())
        self.assertEqual([pool.select()["id"] for _ in range(4)],
                         ["ep-a", "ep-b", "ep-a", "ep-b"])
        lease = pool.acquire()
        self.assertTrue(lease)
        self.assertEqual(lease.target["base"], "http://127.0.0.1:18188")
        self.assertEqual(lease.target["timeouts"]["download"], 45)
        self.assertEqual(pool.stats()["running"], 1)
        pool.release(lease, failed=True)
        stats = pool.stats()
        self.assertEqual(stats["running"], 0)
        self.assertEqual(stats["endpoints"][0]["failed"], 1)

    def test_pool_least_queue_prefers_idle_endpoint(self):
        ep = self.poolmod
        pool = ep.Pool(self.PID, self._cfg(load_policy="least_queue"))
        pool.state["ep-a"]["running"] = 1
        self.assertEqual(pool.select()["id"], "ep-b")
        pool.state["ep-b"]["running"] = 1
        self.assertIn(pool.select()["id"], ("ep-a", "ep-b"))

    def test_plugin_roots_api_and_execution_lifecycle(self):
        roots = client.get("/api/plugin-roots")
        self.assertEqual(roots.status_code, 200)
        row = next(r for r in roots.json()["roots"] if r["id"] == self.PID)
        self.assertTrue(row["usable"])
        self.assertFalse(row["execution"]["enabled"])
        saved = client.put("/api/plugin-roots/%s/execution" % self.PID,
                           json={"execution": self._cfg()})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()["enabled"])
        stats = client.get("/api/plugin-roots/%s/execution/stats" % self.PID)
        self.assertEqual(stats.status_code, 200)
        self.assertEqual(stats.json()["stats"]["concurrency"], 2)
        reset = client.post("/api/plugin-roots/%s/execution/reset" % self.PID)
        self.assertFalse(reset.json()["enabled"])

    def test_no_plugin_no_app(self):
        bad = client.post("/api/plugin-roots/missing.plugin/apps",
                          json={"slug": "x", "workflow": {"1": {}}})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("找不到这个插件", bad.json()["detail"])
        from app import plugin_roots
        self.assertEqual(plugin_roots.require_root(""), self.PID)
        with self.assertRaises(plugin_roots.RootError):
            plugin_roots.require_root("missing.plugin")

    def test_create_app_is_namespaced_and_owned(self):
        from unittest.mock import patch
        from app import plugin_roots
        wf = {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "x"}}}
        fake_entry = {"id": "custom/plugin-builtin-comfyui-unit",
                      "label": "单元", "params": {"seed": {}}}
        with patch.object(plugin_roots.workflow_import, "import_workflow",
                          return_value={"model": fake_entry,
                                        "workflow": "imported/x.json",
                                        "contract": "imported/x.config.json",
                                        "notes": []}), \
             patch.object(plugin_roots.plugin_apps, "attach",
                          return_value={"param_schema": fake_entry["params"]}), \
             patch.object(plugin_roots, "attach_root",
                          return_value={"ok": True, "changed": True}):
            out = plugin_roots.create_app(self.PID, {"slug": "unit",
                                                     "title": "单元应用", "workflow": wf})
        self.assertTrue(out["ok"])
        self.assertTrue(out["model_id"].startswith("custom/plugin-"))
        self.assertEqual(out["owner_appid"], plugin_roots.appid_of(self.PID))
        self.assertEqual(out["root_plugin"], self.PID)
        self.assertIn("seed", out["param_schema"])

    def test_comfy_target_binding_keeps_same_host(self):
        import threading
        from app import comfy
        target = {"base": "http://127.0.0.1:18188", "headers": {}, "timeout": 12,
                  "timeouts": {"request": 12, "poll": 90,
                               "interval": 0.5, "download": 45}}
        comfy.clear_target()
        self.assertIsNone(comfy.current_target())
        comfy.bind_target(target)
        with comfy._client(1) as c:
            self.assertEqual(str(c.base_url).rstrip("/"), target["base"])
        self.assertEqual(comfy._current_base(), target["base"])
        self.assertEqual(comfy._bound_timeout("download", 20), 45)
        comfy.mark_submitted("unit-prompt")
        comfy.clear_target()
        self.assertIsNone(comfy.current_target())
        box = {}

        def other_thread():
            # HTTP 线程没有绑定，按 prompt_id 自动恢复到提交时那台机器
            with comfy._prompt_scope("unit-prompt"):
                box["base"] = comfy._current_base()

        th = threading.Thread(target=other_thread)
        th.start()
        th.join(2)
        self.assertEqual(box.get("base"), target["base"])
        comfy._PROMPT_TARGETS.pop("unit-prompt", None)
        comfy._PROMPT_STARTED.pop("unit-prompt", None)

    def test_static_locks_for_root_architecture(self):
        for rel, tokens in (
            ("app/exec_pool.py", ["least_queue", "BoundedSemaphore", "queue_timeout"]),
            ("app/plugin_roots.py", ["def require_root(", "def create_app(", "root_plugin"]),
            ("app/tasks.py", ["exec_pool.acquire_for", "comfy.bind_target"]),
            ("app/comfy.py", ["bind_target", "_prompt_scope", "_INFO_CACHE"]),
            ("app/gen_api.py", ['request["root_plugin"]']),
            ("static/plugin-roots.html", ["app-nav.js", "plugin-roots.js"]),
            ("static/js/plugin-roots.js", ["/api/plugin-roots", "load_policy"]),
        ):
            body = (ROOT / rel).read_text(encoding="utf-8")
            for token in tokens:
                self.assertIn(token, body, rel + " 缺 " + token)
        st = client.get("/api/status")
        self.assertIn("exec-pool", st.json()["features"])
        self.assertIn("pools", st.json()["gen_queue"])




class AppExecTests(Base):
    """应用侧执行端选择：默认自动勾本机、可加远端、按 allowlist 调度（AGENTS 11.2）。"""

    PID = "builtin.comfyui"
    MID = FX_IMAGE

    def setUp(self):
        super().setUp()
        from app import app_exec, exec_pool, plugin_apps
        self.appexec, self.poolmod, self.pluginapps = app_exec, exec_pool, plugin_apps
        self.cfg_path = exec_pool.path_of(self.PID)
        self.saved = self.cfg_path.read_bytes() if self.cfg_path.is_file() else None
        self.saved_targets = None
        for row in plugin_apps._rows(plugin_apps._read()):
            if row.get("id") == self.MID:
                self.saved_targets = row.get(app_exec.FIELD)
                break
        exec_pool.save(self.PID, {
            "enabled": True, "mode": "thread", "load_policy": "round_robin",
            "concurrency": 2, "max_workers": 6, "queue_timeout": 30,
            "probe_remote": False, "poll_interval": 0.5,
            "timeouts": {"request": 12, "poll": 90, "interval": 0.5, "download": 45},
            "endpoints": [
                {"id": "ep-local", "url": "http://127.0.0.1:18188", "label": "本机",
                 "enabled": True, "weight": 1, "concurrency": 1},
                {"id": "ep-remote", "url": "http://127.0.0.1:28188", "label": "远端",
                 "enabled": True, "weight": 1, "concurrency": 1},
            ],
        })

    def tearDown(self):
        with self.poolmod._POOL_LOCK:
            self.poolmod._POOLS.clear()
        if self.saved is None:
            self.cfg_path.unlink(missing_ok=True)
        else:
            self.cfg_path.write_bytes(self.saved)
        data = self.pluginapps._read()
        for row in self.pluginapps._rows(data):
            if row.get("id") == self.MID:
                if self.saved_targets is None:
                    row.pop(self.appexec.FIELD, None)
                else:
                    row[self.appexec.FIELD] = self.saved_targets
                self.pluginapps._write(data)
                break
        super().tearDown()

    def _keys(self):
        return [self.PID + ":ep-local", self.PID + ":ep-remote"]

    def test_no_execution_file_still_exposes_default_endpoint(self):
        """没配过执行池时 load() 必须给一个本机默认端，否则应用页候选是空的。"""
        self.cfg_path.unlink(missing_ok=True)
        with self.poolmod._POOL_LOCK:
            self.poolmod._POOLS.clear()
        cfg = self.poolmod.load(self.PID)
        self.assertEqual(len(cfg["endpoints"]), 1)
        self.assertFalse(cfg["enabled"])
        opts = self.appexec.options()
        self.assertGreaterEqual(opts["total"], 1)
        self.assertTrue(opts["default_key"])

    def test_default_is_auto_local(self):
        d = self.appexec.targets_of(self.MID)
        self.assertTrue(d["auto"])
        self.assertEqual(d["targets"], [d["default_key"]])
        self.assertTrue(d["default_key"].startswith(self.PID + ":"))
        opts = self.appexec.options()
        self.assertEqual(opts["total"], 2)
        self.assertEqual(opts["default_key"], d["default_key"])

    def test_save_reset_and_reject_unknown(self):
        out = self.appexec.save_targets(self.MID, self._keys())
        self.assertEqual(out["targets"], self._keys())
        self.assertFalse(out["auto"])
        got = client.get("/api/app-exec", params={"model_id": self.MID})
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.json()["targets"], self._keys())
        self.assertEqual(self.appexec.resolve({"id": self.MID}), self._keys())
        with self.assertRaises(self.appexec.AppExecError):
            self.appexec.save_targets(self.MID, ["nope:ep-x"])
        bad = client.put("/api/app-exec", json={"model_id": self.MID,
                                                "targets": ["nope:ep-x"]})
        self.assertEqual(bad.status_code, 400)
        reset = client.post("/api/app-exec/reset", json={"model_id": self.MID})
        self.assertEqual(reset.status_code, 200)
        self.assertTrue(reset.json()["auto"])

    def test_allowlist_only_picks_selected_endpoint(self):
        pool = self.poolmod.pool_for(self.PID)
        self.assertTrue(pool)
        self.assertEqual([pool.select({"ep-remote"})["id"] for _ in range(3)],
                         ["ep-remote"] * 3)
        lease = self.poolmod.acquire_for(
            {"exec_targets": [self.PID + ":ep-remote"], "root_plugin": self.PID})
        self.assertTrue(lease)
        self.assertEqual(lease.endpoint_id, "ep-remote")
        self.poolmod.release(lease)
        picks = []
        for _ in range(4):
            one = self.poolmod.acquire_for(
                {"exec_targets": self._keys(), "root_plugin": self.PID})
            if one:
                picks.append(one.endpoint_id)
                self.poolmod.release(one)
        self.assertEqual(set(picks), {"ep-local", "ep-remote"})

    def test_pages_and_features_expose_app_exec(self):
        status = client.get("/api/status")
        self.assertIn("app-exec", status.json()["features"])
        apps = client.get("/apps")
        self.assertEqual(apps.status_code, 200)
        self.assertIn(b"app-exec.js?v=", apps.content)
        roots = client.get("/plugin-roots")
        self.assertEqual(roots.status_code, 200)
        self.assertNotIn("派生应用".encode("utf-8"), roots.content)
        opts = client.get("/api/app-exec/options")
        self.assertEqual(opts.status_code, 200)
        self.assertIn("default_key", opts.json())

    def test_builtin_app_resolves_exec_from_catalog(self):
        """内置模板（builtin/*）只在清单里，不在用户目录层，执行渠道照样要能读。

        以前 `targets_of` 只看 `data/gen_catalog.json`（覆盖层），内置条目一律回
        「目录里找不到应用」，调试运行页的渠道下拉直接瘫成「读取失败」。
        """
        d = self.appexec.targets_of("builtin/h3-lossless")
        self.assertEqual(d["using"], "default")
        self.assertTrue(d["targets"])
        self.assertTrue(d["channels"], "内置应用也要能列出可选渠道")
        got = client.get("/api/app-exec", params={"model_id": "builtin/h3-lossless"})
        self.assertEqual(got.status_code, 200, got.text)
        self.assertIn("channels", got.json())


class ChannelTests(Base):
    """渠道：多节点、全局默认、应用单独指定、旧 exec_targets 兼容（AGENTS 13.1）。"""

    PID = "builtin.comfyui"
    MID = FX_IMAGE

    def setUp(self):
        super().setUp()
        from app import app_exec, channels, exec_pool, plugin_apps
        self.ae, self.ch, self.poolmod = app_exec, channels, exec_pool
        self.pluginapps = plugin_apps
        self.cfg_path = exec_pool.path_of(self.PID)
        self.ch_path = channels.path()
        self.saved_cfg = self.cfg_path.read_bytes() if self.cfg_path.is_file() else None
        self.saved_ch = self.ch_path.read_bytes() if self.ch_path.is_file() else None
        self.saved_row = None
        for row in plugin_apps._rows(plugin_apps._read()):
            if row.get("id") == self.MID:
                self.saved_row = (row.get(app_exec.CHANNEL_FIELD),
                                  row.get(app_exec.FIELD))
                break
        exec_pool.save(self.PID, {
            "enabled": True, "mode": "thread", "load_policy": "round_robin",
            "concurrency": 2, "max_workers": 6, "queue_timeout": 30,
            "probe_remote": False, "poll_interval": 0.5,
            "endpoints": [{"id": "ep-local", "url": "http://127.0.0.1:18188",
                           "label": "本机 ComfyUI", "enabled": True,
                           "weight": 1, "concurrency": 1}],
        })
        self.ch_path.unlink(missing_ok=True)   # 每次从内置默认渠道开始

    def tearDown(self):
        with self.poolmod._POOL_LOCK:
            self.poolmod._POOLS.clear()
        for path, saved in ((self.cfg_path, self.saved_cfg),
                            (self.ch_path, self.saved_ch)):
            if saved is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(saved)
        data = self.pluginapps._read()
        for row in self.pluginapps._rows(data):
            if row.get("id") == self.MID:
                cid, targets = self.saved_row or (None, None)
                for key, value in ((self.ae.CHANNEL_FIELD, cid),
                                   (self.ae.FIELD, targets)):
                    if value is None:
                        row.pop(key, None)
                    else:
                        row[key] = value
                self.pluginapps._write(data)
                break
        super().tearDown()

    def _create(self):
        return self.ch.create({
            "name": "双卡集群",
            "new_nodes": [
                {"url": "http://127.0.0.1:28188", "label": "远端 A"},
                {"url": "http://127.0.0.1:38188", "label": "远端 B"},
            ],
        })

    def test_seed_default_and_follow_global(self):
        d = self.ch.listing()
        self.assertEqual(d["default"], self.ch.LOCAL_ID)
        self.assertTrue(d["nodes"])
        got = self.ae.targets_of(self.MID)
        self.assertEqual(got["using"], "default")
        self.assertEqual(got["channel_id"], "")
        self.assertTrue(got["auto"])
        self.assertTrue(got["targets"])

    def test_builtin_app_saves_channel_as_overlay_row(self):
        """内置条目选渠道：只在覆盖层留 id + channel_id，门面仍来自清单。

        写整行会把清单的门面抄进 `data/gen_catalog.json`，清单改了名字/工作流，
        覆盖层还留着旧的那份（两份真相）；跟随全局时则一个字段都不落盘。
        """
        mid = "builtin/h3-lossless"
        cid = self._create()["channel"]
        try:
            self.assertEqual(self.ae.save_channel(mid, cid)["channel_id"], cid)
            data = self.pluginapps._read()
            row = next(r for r in self.pluginapps._rows(data) if r.get("id") == mid)
            self.assertEqual(set(row), {"id", "channel_id"})
            gen_catalog.invalidate()
            merged = gen_catalog.model(mid)
            self.assertEqual(merged.get("workflow"), "canvas/WF-13-h3-lossless-canvas.json")
            self.assertEqual(merged.get("channel_id"), cid)
            self.assertEqual(self.ae.targets_of(mid)["channel_id"], cid)
            self.ae.save_channel(mid, "")
            row = next((r for r in self.pluginapps._rows(self.pluginapps._read())
                        if r.get("id") == mid), {})
            self.assertIsNone(row.get("channel_id"))
        finally:
            data = self.pluginapps._read()
            data["models"] = [r for r in self.pluginapps._rows(data)
                              if r.get("id") != mid]
            self.pluginapps._write(data)
            gen_catalog.invalidate()

    def test_create_channel_writes_nodes_and_enables_pool(self):
        out = self._create()
        self.assertTrue(out["ok"])
        self.assertTrue(out["channel"].startswith("ch-") and len(out["channel"]) > 3)
        self.assertEqual(len(out["nodes"]), 2)
        cfg = self.poolmod.load(self.PID)
        self.assertTrue(cfg["enabled"])
        self.assertEqual(len(cfg["endpoints"]), 3)
        self.assertEqual(self.ch.expand(out["channel"]), out["nodes"])

    def test_listing_probe_attaches_health(self):
        """probe=1 才探活：health 给出 在线 / 闲置 / 队列，默认列表不探。

        弹层靠 idle 把「不排队的机器」排到第一行；渠道页只要配置，不该为翻页
        付一轮网络超时，所以默认 listing() 必须不带 health。
        """
        out = self._create()
        cid, keys = out["channel"], out["nodes"]
        rows = {r["id"]: r for r in self.ch.listing()["channels"]}
        self.assertNotIn("health", rows[cid], "默认列表不该探活")

        def status(queue, local, online=True):
            key = keys[0]
            return {key: {"key": key, "online": online, "running": queue,
                          "pending": 0, "queue": queue, "local": local,
                          "ms": 8, "detail": "HTTP 200"}}

        with mock.patch.object(self.poolmod, "status_many", return_value=status(0, 0)):
            health = {r["id"]: r for r in self.ch.listing(probe=True)["channels"]}[cid]["health"]
        self.assertTrue(health["online"])
        self.assertTrue(health["idle"], "队列空且没有本机在跑 = 闲置")
        self.assertEqual(health["queue"], 0)

        with mock.patch.object(self.poolmod, "status_many", return_value=status(2, 1)):
            health = {r["id"]: r for r in self.ch.listing(probe=True)["channels"]}[cid]["health"]
        self.assertTrue(health["online"])
        self.assertFalse(health["idle"], "有排队就不是闲置")
        self.assertEqual((health["queue"], health["local"]), (2, 1))

        with mock.patch.object(self.poolmod, "status_many",
                               return_value=status(0, 0, online=False)):
            health = {r["id"]: r for r in self.ch.listing(probe=True)["channels"]}[cid]["health"]
        self.assertFalse(health["online"])
        self.assertFalse(health["idle"], "连不上的机器再空也不能算闲置")

    def test_app_exec_probe_flag_carries_channel_health(self):
        """应用页的渠道下拉要能看出「这条现在能不能跑」（2026-11-29 用户）。

        `targets_of(probe=True)` 才带 health：生成链路读的是同一个接口，不能每次
        提交前都去逐台打执行端。所以这里同时锁「不加 probe 时一个网络都不打」，
        以及「探测只补状态，选择语义一个字都不改」。
        """
        out = self._create()
        cid = out["channel"]
        self.ae.save_channel(self.MID, cid)
        try:
            with mock.patch.object(self.poolmod, "status_many",
                                   side_effect=AssertionError("不探测时不许打执行端")):
                plain = self.ae.targets_of(self.MID)
            self.assertTrue(plain["channels"])
            self.assertTrue(all("health" not in r for r in plain["channels"]),
                            "默认口径不该带 health")

            def offline(keys, timeout=None):
                return {k: {"key": k, "online": False, "running": 0, "pending": 0,
                            "queue": 0, "local": 0, "ms": 0, "detail": "超时"}
                        for k in keys}

            with mock.patch.object(self.poolmod, "status_many", side_effect=offline):
                probed = self.ae.targets_of(self.MID, probe=True)
            for row in probed["channels"]:
                self.assertIn("health", row, "probe=1 时每行都要带状态")
            picked = next(r for r in probed["channels"] if r["id"] == cid)
            self.assertFalse(picked["health"]["online"], "连不上就该报离线")
            self.assertEqual(probed["channel_id"], plain["channel_id"])
            self.assertEqual(probed["targets"], plain["targets"])

            got = client.get("/api/app-exec",
                             params={"model_id": self.MID, "probe": 1})
            self.assertEqual(got.status_code, 200)
            self.assertTrue(any("health" in row for row in got.json()["channels"]))
        finally:
            self.ae.save_channel(self.MID, "")

    def test_random_available_mode_spans_whole_pool(self):
        """「随机可用」不属于任何渠道：展开=全部启用端点，提交时不钉端点。

        它和「跟随全局」是两件事：后者钉在全局默认渠道上（那台离线就是离线），
        前者只要池里还有一台能用就跑。弹层要能看出「此刻能不能用、会落到哪台」，
        所以 listing(probe) 里多一份全池汇总 `any`。
        """
        out = self._create()
        keys = out["nodes"]
        self.assertEqual(self.ch.expand(self.ch.ANY), sorted(self.ch.available_keys()))
        self.assertEqual(sorted(self.ae.channel_keys(self.ch.ANY)),
                         sorted(self.ae.enabled_keys()),
                         "随机可用 = 池里所有启用端点都是候选，调度再按负载挑")
        self.assertEqual(len(self.ae.upload_targets_for_channel(self.ch.ANY)),
                         len(self.ae.enabled_keys()),
                         "上传要打每一台，少传一台就是 Invalid image file")

        def status(key, queue=0, local=0, online=True):
            return {key: {"key": key, "online": online, "running": queue,
                          "pending": 0, "queue": queue, "local": local,
                          "ms": 8, "detail": "HTTP 200"}}

        with mock.patch.object(self.poolmod, "status_many", return_value=status(keys[0])):
            anyh = self.ch.listing(probe=True)["any"]
        self.assertTrue(anyh["online"] and anyh["idle"])
        name = [c for c in self.ch.listing()["channels"] if c["id"] == out["channel"]][0]["name"]
        self.assertEqual(anyh["pick"], name,
                         "要说清会落到哪一台：报渠道名，不是 127.0.0.1:8188")
        self.assertEqual(anyh["pick_key"], keys[0])
        # 「随机可用」档要把在线节点清单摆出来，按负载升序、报渠道名而非 key
        self.assertEqual(len(anyh["available"]), 1)
        self.assertEqual(anyh["available"][0]["name"], name)
        self.assertEqual(anyh["available"][0]["key"], keys[0])
        self.assertEqual(anyh["available"][0]["load"], 0)
        # 端点配置跟着清单走：弹层要写出「连的哪个地址 / 并发几条 / 要不要 Token」，
        # 不能只有一个渠道名（2026-11-28 用户：「明确 comfyui 配置」）。
        node = [x for x in self.ch.available_nodes() if x["key"] == keys[0]][0]
        self.assertEqual(anyh["available"][0]["url"], node["url"])
        self.assertEqual(anyh["available"][0]["concurrency"], node["concurrency"])
        self.assertEqual(anyh["available"][0]["has_token"], node["has_token"])
        with mock.patch.object(self.poolmod, "status_many",
                               return_value=status(keys[0], online=False)):
            anyh = self.ch.listing(probe=True)["any"]
        self.assertFalse(anyh["online"])
        self.assertEqual(anyh["pick"], "", "一台都没在线时不许编一个 pick 出来")
        self.assertEqual(anyh["available"], [], "全离线时不许编可用节点清单")

    def test_resolve_run_overrides_for_this_call_only(self):
        """调试运行的「本次渠道」只临时展开目标，不写应用配置。"""
        out = self._create()
        cid, keys = out["channel"], out["nodes"]
        before = self.pluginapps._read()
        # 应用本身跟随全局（本机），本次临时选新渠道
        self.assertEqual(self.ae.resolve({"id": self.MID}),
                         self.ae.resolve_run({"id": self.MID}, ""))
        got = self.ae.resolve_run({"id": self.MID}, cid)
        self.assertEqual(got, keys)
        self.assertEqual(self.ae.targets_of(self.MID)["using"], "default",
                         "临时选择不能改写应用设置")
        self.assertEqual(self.ae.targets_of(self.MID)["channel_id"], "")
        self.assertEqual(self.pluginapps._read(), before, "一行都不能落盘")
        # 无效渠道安静回落，不让一次临时选择拖垮提交
        self.assertEqual(self.ae.resolve_run({"id": self.MID}, "ch-not-exist"),
                         self.ae.resolve({"id": self.MID}))

    def test_app_override_global_default_and_reset(self):
        out = self._create()
        cid, keys = out["channel"], out["nodes"]
        saved = self.ae.save_channel(self.MID, cid)
        self.assertFalse(saved["auto"])
        got = self.ae.targets_of(self.MID)
        self.assertEqual(got["using"], "channel")
        self.assertEqual(got["channel_id"], cid)
        self.assertEqual(got["targets"], keys)
        self.assertEqual(self.ae.resolve({"id": self.MID}), keys)

        self.ch.set_default(cid)
        self.ae.save_channel(self.MID, "")    # 跟随全局：不落盘任何字段
        got = self.ae.targets_of(self.MID)
        self.assertEqual(got["using"], "default")
        self.assertEqual(got["targets"], keys)   # 全局默认一改，应用立即跟着变
        self.assertEqual(got["effective_channel"], cid)

        self.ch.delete(cid)
        self.assertEqual(self.ch.listing()["default"], self.ch.LOCAL_ID)
        self.assertNotEqual(self.ae.targets_of(self.MID)["targets"], keys)

    def test_node_token_and_auto_name(self):
        """粘地址＋Token 就能建渠道：名称可留空、口令只落 0600 密钥文件（AGENTS 13.3）。"""
        from app import node_secrets

        secret = "tk-test-%d" % id(self)
        try:
            out = self.ch.create({"name": "", "new_nodes": [
                {"url": "10.9.9.9:8188", "token": secret}]})
            ch = next(c for c in self.ch.load()["channels"] if c["id"] == out["channel"])
            self.assertEqual(ch["name"], "10.9.9.9:8188")   # 名称留空按地址命名

            cfg = self.poolmod.load(self.PID)
            ep = next(e for e in cfg["endpoints"] if e["url"] == "http://10.9.9.9:8188")
            self.assertTrue(ep["token_file"], "导入口令后端点应记下密钥文件名")
            # 明文绝不出现在执行池配置里
            self.assertNotIn(secret, self.cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(node_secrets.resolve(ep), secret)
            target = self.poolmod.target_of(ep, cfg, self.PID)
            self.assertEqual(target["headers"]["Authorization"], "Bearer " + secret)
            hit = next(n for n in self.ch.available_nodes()
                       if n["url"] == "http://10.9.9.9:8188")
            self.assertTrue(hit["has_token"])

            # 已挂节点改口令；留空＝不动，不能把旧口令清掉
            key = "%s:%s" % (self.PID, ep["id"])
            self.ch.update(out["channel"], {"node_tokens": [{"key": key, "token": "tk-2"}]})
            after = next(e for e in self.poolmod.load(self.PID)["endpoints"]
                         if e["id"] == ep["id"])
            self.assertEqual(node_secrets.resolve(after), "tk-2")
            self.ch.update(out["channel"], {"node_tokens": [{"key": key, "token": ""}]})
            kept = next(e for e in self.poolmod.load(self.PID)["endpoints"]
                        if e["id"] == ep["id"])
            self.assertEqual(node_secrets.resolve(kept), "tk-2")
        finally:
            for ep in self.poolmod.load(self.PID)["endpoints"]:
                node_secrets.remove(ep.get("token_file") or "")

    def test_edit_channel_keeps_advanced(self):
        """只改渠道节点集合时不能重写执行池，否则高级调参页的并发/超时被渠道页默认值覆盖。"""
        before = self.poolmod.load(self.PID)
        base = (before["load_policy"], before["concurrency"], dict(before["timeouts"]))
        out = self.ch.create({"name": "第二台", "new_nodes": [{"url": "10.9.9.8:8188"}]})
        made = self.poolmod.load(self.PID)
        self.assertEqual((made["load_policy"], made["concurrency"], made["timeouts"]), base)
        self.ch.update(out["channel"], {"nodes": [self.PID + ":ep-local"],
                                        "advanced": {"concurrency": 2}})
        kept = self.poolmod.load(self.PID)
        self.assertEqual((kept["load_policy"], kept["concurrency"], kept["timeouts"]), base)

    def test_legacy_targets_and_http_routes(self):
        self.ae.save_targets(self.MID, [self.PID + ":ep-local"])
        # 只勾本机默认端的旧数据视为「跟随全局」，不会被误判成自定义
        self.assertEqual(self.ae.targets_of(self.MID)["using"], "default")
        bad = client.put("/api/app-exec/channel",
                         json={"model_id": self.MID, "channel_id": "nope"})
        self.assertEqual(bad.status_code, 400)
        r = client.get("/api/exec-channels")
        self.assertEqual(r.status_code, 200)
        self.assertIn("default", r.json())
        self.assertEqual(client.get("/channels").status_code, 200)
        self.assertIn(b"channels.js?v=", client.get("/channels").content)
        self.assertIn("channels", client.get("/api/status").json()["features"])
        apps = client.get("/apps")
        self.assertIn(b"app-exec.js?v=", apps.content)


class RequestSyncTests(unittest.TestCase):
    """目录行 request 的校准：契约是真相，落盘那份只是导入当时的快照。

    代码升级（参数别名补全、多槽不再压成单槽）之后老条目不会自己变好：应用页能改
    的参数在画布上连胶囊都不出现，首尾帧模板挂第二张图直接被「最多 1 张」挡住。
    这里锁的是**只补不覆盖**的合并规则本身，不依赖某个具体模板。
    """

    def setUp(self):
        from app import request_sync
        self.rs = request_sync
        self._fresh = request_sync._fresh
        request_sync.invalidate()

    def tearDown(self):
        self.rs._fresh = self._fresh
        self.rs.invalidate()

    def _row(self, request, **extra):
        return {"id": "custom/fx-sync", "workflow": "imported/fx-sync.json",
                "contract": "imported/fx-sync.config.json",
                "request": request, **extra}

    def test_bigger_capacity_wins_and_template_facts_kept(self):
        old = {"params": {"prompt": "138.value", "seed": "129.noise_seed"},
               "refs": {"images": {"slot": "136.first_frame", "max": 1,
                                   "loader": {"class_type": "LoadImage",
                                              "input": "image", "id_base": 149}},
                        "videos": {"slot": "136.ref_videos.ref_video_{i}", "max": 3,
                                   "via": {"class_type": "GetVideoComponents"}}},
               "clear_refs": ["images"]}
        fresh = {"params": {"prompt": "1.value", "megapixels": "115.megapixels"},
                 "refs": {"images": {"slot": "136.first_frame", "max": 2,
                                     "slots": ["136.first_frame", "136.last_frame"],
                                     "loader": {"class_type": "LoadImage",
                                                "input": "image", "id_base": 149}}},
                 "clear_refs": ["images"]}
        self.rs._fresh = lambda *a, **k: fresh
        row = self.rs.sync(self._row(old))
        refs = row["request"]["refs"]
        self.assertEqual(refs["images"]["max"], 2)
        self.assertEqual(refs["images"]["slots"], ["136.first_frame", "136.last_frame"])
        self.assertEqual(refs["videos"]["via"]["class_type"], "GetVideoComponents",
                         "模板事实（via/via 这类）不能被校准删掉")
        params = row["request"]["params"]
        self.assertEqual(params["megapixels"], "115.megapixels", "缺的落点要补上")
        self.assertEqual(params["prompt"], "138.value", "现存值优先，不覆盖用户/清单显式写的")
        self.assertEqual(row["request"]["clear_refs"], ["images", "videos"],
                         "每个 refs 桶都要清：不清的桶会把上一次的素材留在模板里")

    def test_skips_builtin_and_rows_without_contract(self):
        fresh = {"params": {"prompt": "1.value"}, "refs": {}}
        self.rs._fresh = lambda *a, **k: fresh
        builtin = self._row({}, source_kind="builtin")
        self.assertEqual(self.rs.sync(builtin), builtin)
        self.assertFalse(builtin.get("request"), "内置条目由清单现算，这里不碰")
        plain = {"id": "custom/fx-plain", "workflow": "imported/fx-plain.json"}
        self.assertEqual(self.rs.sync(plain), plain)


class SingleValueRefTests(unittest.TestCase):
    """单值素材通道（接续源 / 驱动音频）：目录要给出上传区，提交要落到契约变量。

    历史坑：`inputs` 只从 `capabilities.ref_slots` 的三段折算，`context_video`
    进不去；应用页表单上没有这个上传位，而契约里它是必填 —— 点运行必 400
    「缺少必填素材：接续源视频」。这里锁三件事：目录有桶、前端能按桶名提交、
    后端按同名变量落点。
    """

    def setUp(self):
        from app import gen_catalog, gen_api, workflow_builtin, workflow_spec
        self.gc, self.ga, self.wb, self.ws = gen_catalog, gen_api, workflow_builtin, workflow_spec

    def test_anchor_exposes_single_bucket_and_reaches_contract_var(self):
        row = self.gc.model("builtin/h3-anchor")
        self.assertTrue(row, "内置接续模板不在目录里，用例前提不成立")
        bucket = (row.get("inputs") or {}).get("context_video")
        self.assertIsInstance(bucket, dict, "接续源没进 inputs，应用页就没有上传位")
        self.assertEqual(bucket.get("accept"), "video")
        self.assertEqual(bucket.get("max"), 1)
        self.assertTrue(bucket.get("single"), "单值通道要标出来：提交是对象不是数组")
        self.assertEqual(bucket.get("slots"), ["context_video"])
        # 提交路径：refs 里用顶层同名键，后端必须落到契约变量
        req = self.ga._local_request(row, {"refs": {"context_video": {"url": "prev.mp4"}}})
        self.assertEqual(req.get("vars", {}).get("context_video"), "prev.mp4")

    def test_lipsync_anchor_takes_source_video_and_drive_audio(self):
        row = self.gc.model("builtin/h3-lipsync-anchor")
        self.assertTrue(row)
        self.assertIn("context_video", (row.get("inputs") or {}))
        req = self.ga._local_request(row, {"refs": {
            "context_video": {"url": "prev.mp4"}, "audios": [{"url": "voice.wav"}]}})
        vars_ = req.get("vars") or {}
        self.assertEqual(vars_.get("context_video"), "prev.mp4")
        self.assertEqual(vars_.get("drive_audio"), "voice.wav",
                         "第 1 条音频要进 drive_audio，不是 ref_audios")

    def test_ref_keys_cover_every_single_var(self):
        """单值键的清单必须由契约推导：手抄一份就会「目录有上传区、提交 400」。"""
        for var in self.ws.single_vars():
            self.assertIn(var, self.ga.REF_KEYS, var)
        self.assertEqual(self.ws.bucket_of_var("context_video"), "videos")
        self.assertEqual(self.ws.bucket_of_var("drive_audio"), "audios")
        self.assertEqual(self.ws.bucket_of_var("不是变量"), "")

    def test_var_of_slot_and_dedicated_slot_are_key_name_agnostic(self):
        """目录里的桶叫 `context` 还是 `context_video` 都不影响识别。"""
        entries = {"context_video": {"node": "900", "input": "file"},
                   "ref_image_1": {"node": "136", "input": "ref_images.ref_image_0"}}
        self.assertEqual(self.ws.var_of_slot(entries, "900.file"), "context_video")
        self.assertEqual(self.ws.var_of_slot(entries, "999.file"), "")
        refs = {"images": {"slot": "136.ref_images.ref_image_{i}", "max": 1},
                "context": {"slot": "900.file", "max": 1, "direct": True}}
        self.assertEqual(self.ws.dedicated_slot(refs, entries), "900.file")
        renamed = {"context_video": {"slot": "900.file", "max": 1, "direct": True}}
        self.assertEqual(self.ws.dedicated_slot(renamed, entries), "900.file",
                         "换了键名也要认得出来（内置清单写 context、导入反推写变量名）")

    def test_unknown_ref_bucket_is_rejected_not_ignored(self):
        """目录没声明的单值键不能静默吞掉：报错要能看懂缺哪个槽。"""
        from app.gen_api import GenError
        row = self.gc.model("builtin/h3-lossless")
        with self.assertRaises(GenError):
            self.ga._local_request(row, {"refs": {"not_a_slot": {"url": "x.mp4"}}})


class ParamCountTests(unittest.TestCase):
    """「N 项参数」只有一个算法：应用库 / 接入页 / 画布都显示同一个数。"""

    def setUp(self):
        from app import gen_catalog
        self.gc = gen_catalog

    def test_counts_only_controls_the_form_shows(self):
        row = {
            "params": {
                "prompt": {"type": "text"},
                "seed": {"type": "number"},
                "duration_seconds": {"type": "number"},
                "first_frame": {"type": "file"},          # 素材槽
                "resolution": {"type": "select"},
                "brand_new": {"type": "number"},          # panel.hidden
            },
            "inputs": {"images": {"slots": ["first_frame"], "max": 1}},
            "panel": {"hidden": ["brand_new"]},
        }
        # prompt / 素材槽 / 隐藏项 / 单值槽名都不算：seed + duration_seconds + resolution
        self.assertEqual(self.gc._param_count(row), 3)

    def test_builtin_rows_carry_the_field(self):
        for row in self.gc.models():
            self.assertIn("param_count", row, row.get("id"))
            self.assertIsInstance(row["param_count"], int)

    def test_tool_keys_are_unique(self):
        """同一个工作流既有导入条目又有内置条目时，后一条不能因为短名撞车而选不到。"""
        from app import resource_spec
        taken = set()
        first = resource_spec._unique_key({"id": "custom/moss-t2i"}, taken)
        second = resource_spec._unique_key({"id": "builtin/moss-t2i"}, taken)
        self.assertEqual(first, "moss-t2i", "第一条保留短名（老画布存的也是它）")
        self.assertEqual(second, "builtin/moss-t2i", "撞车时退回完整 id")
        self.assertEqual(len({first, second}), 2)


class ExternalChannelTests(Base):
    """外部 API 服务商 = 渠道：同一列表、同一默认、应用固定归属（AGENTS 13.2）。

    这是「合并」的契约测试：服务商不再是另一套实体，建它就是在建渠道；
    渠道列表、全局默认、应用下拉共用一份数据；外部模型的执行不参与 ComfyUI 选机。
    """

    def setUp(self):
        super().setUp()
        from app import app_exec, channels, external_api
        self.ae, self.ch, self.ext = app_exec, channels, external_api
        self.ch_path = channels.path()
        self.ext_path = external_api._file()
        self.saved_ch = self.ch_path.read_bytes() if self.ch_path.is_file() else None
        self.saved_ext = self.ext_path.read_bytes() if self.ext_path.is_file() else None
        self.ch_path.unlink(missing_ok=True)
        self.ext_path.unlink(missing_ok=True)
        self.secret_dir = self.ext_path.parent / "external_secrets"
        self.pid = ""

    def tearDown(self):
        for path, saved in ((self.ch_path, self.saved_ch),
                            (self.ext_path, self.saved_ext)):
            if saved is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(saved)
        if self.secret_dir.is_dir():
            for item in self.secret_dir.glob("*.key"):
                item.unlink(missing_ok=True)
        super().tearDown()

    def _provider(self, name="Foo 云", pid="foo", key="sk-unit-test"):
        out = self.ch.create({"protocol": "external", "name": name, "provider": pid,
                              "base": "https://api.foo.com", "auth_type": "bearer",
                              "auth_key": key})
        self.pid = pid
        return out

    def _model(self, mid="foo/t2i", pid=None):
        self.ext.register("model", {
            "id": mid, "provider": pid or self.pid, "label": "Foo 文生图",
            "capability": "image", "endpoint": "/v1/images",
            "response": {"mode": "sync", "urls": "data.url"}}, overwrite=True)
        return mid

    def test_provider_shows_up_as_channel(self):
        out = self._provider()
        assert out["protocol"] == "external" and out["channel"], out
        rows = {c["id"]: c for c in self.ch.listing()["channels"]}
        assert out["channel"] in rows, rows
        row = rows[out["channel"]]
        assert row["protocol"] == "external" and row["source"] == "external"
        assert row["model_count"] == 0 and row["configured"] is True, row
        # 建它就是建渠道，不需要另外再 post 一次
        assert self.ch.listing()["counts"]["external"] == 1

    def test_external_rows_never_leak_into_channels_json(self):
        out = self._provider()
        raw = self.ch_path.read_text(encoding="utf-8") if self.ch_path.is_file() else ""
        assert out["channel"] not in raw, raw
        # 设成全局默认会真的写一次 channels.json：外部行仍不能落盘
        self.ch.set_default(out["channel"])
        data = json.loads(self.ch_path.read_text(encoding="utf-8"))
        assert out["channel"] not in [c.get("id") for c in data["channels"]], data
        assert all(c.get("protocol") != "external" for c in data["channels"]), data
        # default 可以指向外部渠道，只是渠道行不落盘（读的时候再投影出来）
        assert data["default"] == out["channel"], data
        # 再读一次仍然只有投影出来的那一个（不是每次叠加一份）
        assert self.ch.listing()["counts"]["external"] == 1

    def test_models_block_channel_delete(self):
        out = self._provider()
        mid = self._model()
        try:
            self.ch.delete(out["channel"])
            raise AssertionError("渠道下还有模型时不该允许删除")
        except self.ch.ChannelError as exc:
            assert "模型" in str(exc), exc
        self.ext.remove("model", mid)
        assert self.ch.delete(out["channel"])["ok"] is True
        assert self.ch.listing()["counts"]["external"] == 0

    def test_external_app_is_fixed_to_its_channel(self):
        out = self._provider()
        mid = self._model()
        cur = self.ae.targets_of(mid)
        assert cur["kind"] == "external" and cur["fixed"] is True, cur
        assert cur["channel_name"] == "Foo 云" and cur["channel_id"], cur
        assert cur["targets"] == [], cur
        # 外部模型不参与 ComfyUI 选机，也不会因为全局默认是它而被拉进 comfy 链路
        assert self.ae.resolve({"id": mid}) == []
        try:
            self.ae.save_channel(mid, "ch-local")
            raise AssertionError("外部模型应用不该能改执行渠道")
        except self.ae.AppExecError as exc:
            assert "固定" in str(exc), exc

    def test_v2_provider_model_is_fixed_not_comfyui(self):
        """协议 v2 的外部模型（`data/providers.json`）也必须固定在自己厂商上。

        回归 bug：`app_exec` 只问旧适配器 `external_models.json`，v2 登记的模型
        认不出来就掉进 ComfyUI 分支——应用页把执行渠道显示成「本机 ComfyUI」，
        还能让人改成别的本机渠道，可模型根本不在 ComfyUI 上跑。
        v2 的渠道表里没有对应记录（`channels.by_provider` 返回 None），
        名称要回落到厂商 label，而不是「应用默认」或本机渠道名。
        """
        from app import provider_store
        v2_path = provider_store.path()
        saved = v2_path.read_bytes() if v2_path.is_file() else None
        try:
            v2_path.write_text(json.dumps({
                "version": 2,
                "providers": [{"id": "v2cloud", "label": "V2 云",
                               "base": "https://api.v2.example", "enabled": True}],
                "models": [{"id": "v2cloud/t2i", "provider": "v2cloud",
                            "label": "V2 文生图", "capability": "image", "enabled": True}],
            }, ensure_ascii=False), encoding="utf-8")
            cur = self.ae.targets_of("v2cloud/t2i")
            assert cur["kind"] == "external" and cur["fixed"] is True, cur
            assert cur["channel_name"] == "V2 云", cur
            assert cur["channel_base"] == "https://api.v2.example", cur
            assert cur["targets"] == [], cur
            assert self.ae.resolve({"id": "v2cloud/t2i"}) == []
            try:
                self.ae.save_channel("v2cloud/t2i", "ch-local")
                raise AssertionError("外部 API 应用不该被改成 ComfyUI 渠道")
            except self.ae.AppExecError as exc:
                assert "固定" in str(exc), exc
        finally:
            if saved is None:
                v2_path.unlink(missing_ok=True)
            else:
                v2_path.write_bytes(saved)

    def test_external_channel_can_be_global_default(self):
        out = self._provider()
        self.ch.set_default(out["channel"])
        listing = self.ch.listing()
        assert listing["default"] == out["channel"], listing
        # 全局默认是外部渠道时，ComfyUI 应用仍然要有可跑的节点（回落本机）
        assert self.ch.expand(""), self.ch.expand("")

    def test_key_is_masked(self):
        self._provider(key="sk-should-not-leak")
        rows = self.ch.listing()["channels"]
        row = [c for c in rows if c["protocol"] == "external"][0]
        assert "sk-should-not-leak" not in json.dumps(row), row

    def test_no_auth_channel_is_configured(self):
        """不需要认证的接口不该被标成「还没配 Key」——那会误导用户去填一个不存在的 Key。"""
        out = self.ch.create({"protocol": "external", "name": "公开接口",
                              "provider": "open-api", "base": "https://open.example.com",
                              "auth_type": "none"})
        row = [c for c in self.ch.listing()["channels"] if c["id"] == out["channel"]][0]
        assert row["configured"] is True, row

class PromptRefTests(unittest.TestCase):
    """libtv 的 {{Mixed N}} → H3 的 <Picture N>（2026-11-15）。

    画布数据里 {{Mixed 1..11}} 已经出现 700+ 次，而 MiniMax H3 只认
    <Picture N> / <Video N> / <Audio N>（1-based，顺序 = 上游素材顺序）。
    不转换的话，这些引用在 ComfyUI 侧等于不存在，模型只看到一串花括号。

    改写只发生在提交那一刻：画布 JSON、编辑器里永远是用户写的原文。
    """

    def test_mixed_maps_to_picture(self):
        from app import prompt_refs
        self.assertEqual(
            prompt_refs.normalize("场景 {{Mixed 1}} - 万米高空云层之上；持国：{{Mixed 2}} 怀抱玉琵琶"),
            "场景 <Picture 1> - 万米高空云层之上；持国：<Picture 2> 怀抱玉琵琶")

    def test_alias_and_case_insensitive(self):
        from app import prompt_refs
        self.assertEqual(prompt_refs.normalize("{{mixed 3}}{{IMAGE 4}}{{Ref 5}}"),
                         "<Picture 3><Picture 4><Picture 5>")
        self.assertEqual(prompt_refs.normalize("{{Video 1}} 与 {{Audio 2}}"),
                         "<Video 1> 与 <Audio 2>")

    def test_template_placeholders_untouched(self):
        """{{prompt}} / {{refs.images.0}} / {{task_id}} 是模板占位符，长得一样但不是素材引用。"""
        from app import prompt_refs
        text = "{{prompt}} + {{refs.images.0}} + {{task_id}} + {{params.width}}"
        self.assertEqual(prompt_refs.normalize(text), text)
        self.assertFalse(prompt_refs.has_libtv_refs(text))

    def test_idempotent(self):
        from app import prompt_refs
        once = prompt_refs.normalize("{{Mixed 1}} 和 <Picture 2>")
        self.assertEqual(prompt_refs.normalize(once), once)

    def test_usage_reads_both_dialects(self):
        from app import prompt_refs
        self.assertEqual(prompt_refs.usage("{{Mixed 1}} 与 <Picture 2>")["images"], [1, 2])
        self.assertEqual(prompt_refs.usage("{{Video 1}}{{Audio 2}}"),
                         {"images": [], "videos": [1], "audios": [2]})

    def test_out_of_range_kept_for_upper_layer(self):
        """{{Mixed 0}} / {{Mixed 999}} 是笔误：留住原文，让上层按上游素材数报越界。"""
        from app import prompt_refs
        self.assertEqual(prompt_refs.normalize("{{Mixed 0}}"), "{{Mixed 0}}")
        self.assertEqual(prompt_refs.normalize("{{Mixed 999}}"), "{{Mixed 999}}")

    def test_h3_engine_normalizes_prompt(self):
        from unittest import mock

        from app.h3_engine import catalog as h3_catalog
        from app.h3_engine.build import build as h3_build
        fake = {"id": "fx-h3", "workflow": "", "contract": ""}
        with mock.patch.object(h3_catalog, "get", return_value=fake):
            out = h3_build("fx-h3", {"prompt": "场景 {{Mixed 1}}，持国 {{Mixed 2}}"})
        self.assertEqual(out["prompt"], "场景 <Picture 1>，持国 <Picture 2>")

    def test_compose_request_normalizes(self):
        """画布提交链路：落进工作流的值已经是 H3 写法（前端不做也算数）。"""
        from unittest import mock

        from app import resource_spec
        row = {"id": "fx-tool", "workflow": "fx.json",
               "request": {"params": {"prompt": "20.value"}}}
        with mock.patch.object(resource_spec, "lookup_tool", return_value=(row, "id")):
            out = resource_spec.build_request("video", "fx-tool",
                                              {"prompt": "场景 {{Mixed 1}}"}, {}, {})
        params = (out.get("body") or {}).get("params") or {}
        self.assertEqual(params["20"]["value"], "场景 <Picture 1>")

    def test_front_end_shares_the_same_alias_table(self):
        """两端 h3-canvas.js 必须都认 {{Mixed N}}，否则画布会误报「没引用参考图」。"""
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        local = (ROOT.parent / "libtvs-local/static/js/h3-canvas.js").read_text(encoding="utf-8")
        for text, label in ((js, "3200"), (local, "3100")):
            self.assertIn("function promptRefNormalize", text, "%s 端缺改写函数" % label)
            self.assertIn("const src = promptRefNormalize(text)", text,
                          "%s 端 h3RefUsage 没接上改写" % label)
        # 提交一律走 promptForEngine：它是开关的唯一入口，绕过去就等于开关失效
        self.assertIn("body.prompt = promptForEngine(prompt)", js,
                      "3200 端视频/语音提交没走开关")
        self.assertNotIn("body.prompt = promptRefNormalize(prompt)", js,
                         "还有地方绕过开关直接改写")

    def test_switch_off_keeps_raw_text(self):
        """「H3 转换」关掉 = 原文原样提交：外部模板的 {{...}} 不能被碰。"""
        from unittest import mock

        from app import resource_spec
        from app.h3_engine import catalog as h3_catalog
        from app.h3_engine.build import build as h3_build

        row = {"id": "fx-tool", "workflow": "fx.json",
               "request": {"params": {"prompt": "20.value"}}}
        with mock.patch.object(resource_spec, "lookup_tool", return_value=(row, "id")):
            out = resource_spec.build_request("video", "fx-tool",
                                              {"prompt": "场景 {{Mixed 1}}"}, {}, {},
                                              ref_convert=False)
        params = (out.get("body") or {}).get("params") or {}
        self.assertEqual(params["20"]["value"], "场景 {{Mixed 1}}",
                         "开关关掉后不该再改写")

        fake = {"id": "fx-h3", "workflow": "", "contract": ""}
        with mock.patch.object(h3_catalog, "get", return_value=fake):
            keep = h3_build("fx-h3", {"prompt": "{{Mixed 1}}", "ref_convert": False})
            conv = h3_build("fx-h3", {"prompt": "{{Mixed 1}}"})
        self.assertEqual(keep["prompt"], "{{Mixed 1}}")
        self.assertEqual(conv["prompt"], "<Picture 1>", "不带开关字段时照旧改写")

    def test_switch_is_a_real_toggle_in_both_apps(self):
        """开关必须是可点、可记、能改显示口径的真开关，两端一个口径。

        2026-11-15 定案：不做「静默转换」，给一颗「引用转换 开/关」，
        框里的 {{Mixed 1}} 跟着显示成 P1 缩略图（原文存在 data-ref-src 里，
        序列化写回去，不能因为显示就改掉画布上用户写的字）。
        """
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        local = (ROOT.parent / "libtvs-local/static/js/h3-canvas.js").read_text(encoding="utf-8")
        for text, label in ((js, "3200"), (local, "3100")):
            self.assertIn("function refConvertOn", text, "%s 端没有开关" % label)
            self.assertIn("h3.refConvert", text, "%s 端开关没落地储存" % label)
            self.assertIn("function promptForEngine", text, "%s 端缺提交入口" % label)
            self.assertIn("function syncRefConvBtn", text, "%s 端开关不显示状态" % label)
            self.assertIn("function toggleRefConvert", text, "%s 端点不了" % label)
            self.assertIn("promptForEngine(prompt)", text, "%s 端提交没接开关" % label)
            self.assertIn("data-ref-src", text, "%s 端 chip 没留原文" % label)
            self.assertIn("promptTokens(", text, "%s 端没有统一分词" % label)
            # 开关不在工具栏：工具栏单行 nowrap，736px 内容挤在 424px 里，
            # 第 7 颗按钮会被推到横向滚动区外（实测按钮左 1224 > 工具栏右 1219），
            # 用户打开面板根本看不见 —— 这是本轮的实际故障，用断言钉住。
            self.assertNotIn('data-tool="refconv"', text,
                             "%s 端又把开关塞回工具栏了（那一行放不下，会被挤出可视区）" % label)

    def test_paren_style_refs_also_convert(self):
        """圆括号写法 `(Mixed 2)` 也是旧画布引用，必须一样改写。

        2026-11-15 实测：`〔悟空 (Mixed 2)〕浮于半空` 这种写法在画布里真实存在
        （一份画布 20 处、全是圆括号、一个双花括号都没有），
        只认 `{{...}}` 等于把这些引用整段漏掉 —— 模型看到的是 `(Mixed 2)` 这串字。
        全角 `（）` 是中文输入法打出来的，同样要认。
        """
        from app import prompt_refs
        cases = [
            ("〔悟空 (Mixed 2)〕浮于半空", "〔悟空 <Picture 2>〕浮于半空"),
            ("〔悟空 持国（Mixed 3）〕横刀", "〔悟空 持国<Picture 3>〕横刀"),
            ("画面 (Video 1) 接 (Audio 2)", "画面 <Video 1> 接 <Audio 2>"),
            ("(Image 4) 与 (Ref 5) 都是图", "<Picture 4> 与 <Picture 5> 都是图"),
        ]
        for src, want in cases:
            self.assertEqual(prompt_refs.normalize(src), want, src)

        # 白名单之外的圆括号不许动：正文里的 (Shot 2)、(8s)、(1000P) 都是正常写法
        for keep in ("(Shot 2) 特写", "时长 (8s)", "分辨率 (1000P)", "坐标 (x 1) 不动"):
            self.assertEqual(prompt_refs.normalize(keep), keep)
        # 越界编号留住原文，交给上层报错
        self.assertEqual(prompt_refs.normalize("(Mixed 99)"), "(Mixed 99)")

    def test_paren_style_detected_in_both_frontends(self):
        """两端前端的分词/改写/计数都要认圆括号，否则框里不显示 P 图、脚注不报数。"""
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        local = (ROOT.parent / "libtvs-local/static/js/h3-canvas.js").read_text(encoding="utf-8")
        for text, label in ((js, "3200"), (local, "3100")):
            self.assertIn("[（(]", text, "%s 端分词没认圆括号" % label)
            self.assertIn("m[3] || m[5]", text, "%s 端分词分组没兼容圆括号" % label)
            self.assertIn("text.indexOf('（') < 0", text, "%s 端快速通道会把圆括号文本直接放行" % label)

    def test_switch_sits_on_prompt_foot_in_both_apps(self):
        """开关必须挂在提示词脚注上，且是静态 HTML 里真实存在的按钮。

        放脚注的理由：紧贴提示词框、永远可见、不受工具栏宽度影响；
        而且它切的就是「这段提示词的引用怎么处理」，语义对得上。
        """
        for base, label in ((ROOT, "3200"), (ROOT.parent / "libtvs-local", "3100")):
            html = (base / "static/h3.html").read_text(encoding="utf-8")
            css = (base / "static/css/h3-canvas.css").read_text(encoding="utf-8")
            foot_start = html.find('class="h3-panel-prompt-foot"')
            self.assertGreater(foot_start, 0, "%s 端找不到提示词脚注" % label)
            foot_end = html.find("</div>", foot_start)
            foot = html[foot_start:foot_end]
            self.assertIn('id="refConvBtn"', foot,
                          "%s 端开关没在提示词脚注里" % label)
            self.assertIn("引用转换", foot, "%s 端按钮文案不对" % label)
            self.assertIn(".h3-refconv{", css, "%s 端按钮没样式" % label)
            self.assertIn(".h3-refconv.on{", css, "%s 端没有「开」态样式" % label)
            tools_start = html.find('id="panelTools"')
            self.assertNotIn("refConvBtn", html[tools_start:tools_start + 200],
                             "%s 端开关不该在工具栏" % label)


    def test_missing_ref_shows_dashed_chip(self):
        """引用了不存在的第 N 份素材：框里给虚线 chip，别让它混成一段裸文本。

        原来 renderPromptEditor 找不到 url 就 esc(raw) 写回，`{{Mixed 5}}` 夹在
        一排缩略图 chip 中间几乎看不出来，脚注也只报「引用 5 处」。
        """
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        css = (ROOT / "static/css/h3-canvas.css").read_text(encoding="utf-8")
        self.assertIn("function refLackCount(", js)
        self.assertIn("data-ref-missing", js)
        self.assertIn("promptChipHtml(tk.ref, tk.idx, '', tk.src, true)", js)
        self.assertIn("缺 ${lack} 处", js)
        self.assertIn(".h3-pchip.is-missing{", css)
        self.assertIn("#promptCount.warn{", css)

    def test_missing_chip_keeps_raw_text(self):
        """缺图 chip 同样靠 data-ref-src 把原文写回：画布上的字一个都不许改。"""
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        start = js.find("if (missing) {")
        self.assertGreater(start, 0, "找不到缺图分支")
        block = js[start:js.find("if (k === 'picture') {", start)]
        self.assertIn("${keep}", block, "缺图分支没带原文回写用的 keep")
        self.assertIn('data-ref-missing="1"', block)

    def test_image_run_blocks_dangling_ref(self):
        """图片节点提交前同视频段一样拦悬空编号，别白跑一次拿错图。"""
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        start = js.index("async function runImage(")
        head = js[start:start + 1500]
        self.assertIn("h3RefIssue(n, prompt)", head)
        self.assertIn("refIssue0.hard", head)
        # 只在「确实接了素材」时拦，空节点上先写编号不该被挡住
        self.assertIn("up0.images.length || up0.videos.length || up0.audios.length", head)

    # ---- 画布上的 dock 提示词框（用户真正打字的地方）也必须有引用反馈 ----
    # 2026-11-15 用户截图实证：右侧面板的 chip 做得再全，用户用的是节点下方那个
    # <textarea class="nd-prompt">，正文里只有 `<Picture 1>` 字面量，看上去
    # 「什么都没生效」。textarea 塞不进 chip，所以改为在框下画一条引用预览条。

    def test_dock_has_ref_preview_bar(self):
        js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")
        self.assertIn('<div class="nd-refbar" hidden></div>', js,
                      "dock 模板里没有引用预览条")
        self.assertIn("function paintRefBar(", js)
        self.assertIn('data-nd="refhit"', js, "引用条上的 chip 点不了")
        self.assertIn('data-nd="refconv"', js, "引用条上没有 libtv 开关")
        self.assertIn("libtv 转换", js)
        for sel in (".nd-refbar {", ".nd-refbar[hidden]", ".nd-rb {",
                    ".nd-rb.is-missing", ".nd-rb-conv.on", ".nd-count.warn"):
            self.assertIn(sel, css, "缺样式：%s" % sel)

    def test_dock_ref_bar_follows_text_and_switch(self):
        js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        # 输入即刷（不等 650ms 存盘），换宿主也刷
        self.assertIn("paintCount(n, text);", js)
        self.assertGreaterEqual(js.count("paintCount(n, sig);"), 2)
        self.assertIn("paintRefBar(n, (ta && ta.value) || promptSig(n));", js)
        self.assertIn("lastBarSig = null;", js, "换宿主没重置引用条签名")
        # 开关走 __h3 同一份 localStorage 键，不另存一份
        start = js.index("else if (act === 'refconv')")
        block = js[start:start + 700]
        self.assertIn("setRefConvert", block)
        self.assertIn("refConvertOn", block)
        # 缺素材时脚注要能说出来
        self.assertIn("` · 缺 ${u.lack} 份`", js)

    def test_dock_borrows_panel_tokenizer(self):
        """分词与开关状态只有一份实现：dock 从这里取，别再抄一遍正则。"""
        dock_js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        canvas_js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        start = dock_js.index("function refUsage(")
        block = dock_js[start:dock_js.index("function paintRefBar(")]
        self.assertIn("H.promptTokens", block)
        self.assertIn("H.promptRefUrls", block)
        for name in ("promptTokens", "refConvertOn", "setRefConvert", "promptRefUrls"):
            self.assertRegex(canvas_js, r"(?m)^\s*[\w, ]*\b%s\b[\w, ]*,?$" % name,
                             "__h3 没把 %s 暴露给 dock" % name)


class ImageModelPickTests(unittest.TestCase):
    """图片节点选「内置/本地工具」只能有一条执行链。

    2026-11-22 用户实测：画布写「一个时尚美女」，出来是模板默认的老汉、16:9 2K
    退成 1024×1024。原因是选模型时写了 customModel（接入模型），节点上的
    imageModel 还是上一套模板：compose 按旧模板把参数组装到 500.value，
    补丁层又按新模板的契约（6.text / 8.width）翻译，对不上的全被静默过滤。
    这里钉住三处，防止以后又把两条链拆开。
    """

    def test_pick_local_image_tool_writes_image_model(self):
        js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
        start = js.index("function pickModel(")
        block = js[start:js.index("state.renderedFor = ''", start)]
        self.assertIn("imageModelKeyOf(id)", block, "换图片工具没按目录 key 写回节点")
        self.assertIn("node.imageModel = imageModelKeyOf(id)", block,
                      "图片内置工具不该写 customModel")
        self.assertIn("delete node.customModel", block,
                      "换成本地工具后必须摘掉接入模型，否则两条链各说各话")
        # 短名映射只有一份：从 __h3.imageModels 比对 catalogId，别在前端另抄规则
        self.assertIn("function imageModelKeyOf(", js)
        self.assertIn("h3.imageModels", js)

    def test_dock_model_switch_drops_stale_custom_model(self):
        js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        start = js.index("function ndSetImage(")
        block = js[start:js.index("function ndParamsCard", start) if "function ndParamsCard" in js[start:] else start + 900]
        self.assertIn("n.imageModel = patch.model", block)
        self.assertIn("delete n.customModel", block,
                      "dock 里换画布工具后还留着接入模型，参数会按另一套契约翻译")

    def test_compose_uses_the_model_that_will_actually_run(self):
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        # 窗口取「整个函数」，不数字数：以前写死前 2200 字，函数里加一段注释就把
        # 后面的断言挤出窗口，测试变成「锁函数长度」而不是锁行为（2026-11-29 实测）。
        start = js.index("async function buildImageBody(")
        end = js.index("function withStyle(", start)
        block = js[start:end]
        self.assertIn("customModel", block, "组装时没看节点上真正执行的模型")
        self.assertIn("toolId", block)
        self.assertIn("/^(builtin|imported|local)\\//", block,
                      "只该对本地工具改口，外部模型的 provider 不变")
        self.assertIn("res.body.filled = res.filled", block,
                      "没把语义名回执带给补丁层，它只能按节点号猜")

    def test_image_edit_sends_every_upstream_pic_through_refs(self):
        """上游连了几张图就送几张：落哪个槽由契约的 request.refs 决定。

        2026-11-29 实测：以前只把第 1 张当 values.source 送，模板里其余图片槽
        （431/447）永远留着模板自带样图，提示词里的 <image2> 指着一张样图，
        「人物替换怎么都不生效」。这里钉住结构性质：① 上游图整体取，不截断；
        ② 组装时走 refs 通道（不是再发明一个字段）；③ 不按模型名分流。
        """
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        start = js.index("async function runImage(")
        nxt = re.search(r"\n(?:async\s+)?function\s", js[start + 10:])
        end = start + 10 + nxt.start()
        run = js[start:end]
        self.assertRegex(run, r"refPics\s*=\s*up0\.images\.map",
                         "上游图被截断了（只取第 1 张就会让多图编辑失效）")
        self.assertNotRegex(run, r"up\.images\[0\]",
                            "别再按「第 1 张」取上游图")
        bstart = js.index("async function buildImageBody(")
        bend = js.index("function withStyle(", bstart)
        body = js[bstart:bend]
        self.assertIn("compose.refs = refs", body,
                      "上游素材没走 refs 通道，服务端无从按契约铺满槽位")

    def test_rewrite_prefers_filled_receipt(self):
        js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
        start = js.index("function promptOfBody(")
        block = js[start:start + 700]
        self.assertIn("filled.prompt", block, "提示词没走 compose 回执，仍按节点号猜")
        rewrite = js[js.index("function rewrite(input, init)"):]
        self.assertIn("sameTool", rewrite, "同一工具时应原样带 params")
        self.assertIn("JSON.parse(JSON.stringify(bodyParams))", rewrite,
                      "同一工具的节点补丁要原样带上，不能重新翻译")


class MentionPickerTests(unittest.TestCase):
    """dock 的「@ 选素材」：候选是上游实际接到的素材，带预览图，插入即引用写法。

    用户口径（2026-11-15）：「@ 会自动可选资源，并且里面有预览图」。
    这套断言钉住三件事，防止以后重构把它拆没：
      1) 输入 @ 真的会挂出弹层（input 里接了 mentionSync）；
      2) 编号口径与提交同一份（候选来自 refListOf，不是另算一套）；
      3) 插入的写法跟「libtv 转换」开关一致（开 {{Mixed N}} / 关 <Picture N>）。
    """

    def _dock_js(self):
        return (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")

    def test_typing_at_opens_picker(self):
        js = self._dock_js()
        self.assertIn("function mentionSync(", js)
        self.assertIn("mentionSync(n);", js, "input 事件里没接 mentionSync，@ 不会弹层")
        # 全角 @ 也要认：中文输入法下很容易打出来
        self.assertIn("ch === '＠'", js, "全角 ＠ 不认，中文输入法下弹不出来")
        # Esc 关掉后同一处不能自己弹回来，否则永远关不掉
        self.assertIn("mention.dismissed === found", js)
        # 弹层开着时 Enter 不能变成换行、Esc 不能漏给画布（会关掉整个 dock）
        self.assertIn("if (mention.open) {", js)
        self.assertIn("closeMention(mention.start)", js)

    def test_picker_rows_carry_thumbnail_and_token(self):
        js = self._dock_js()
        self.assertIn("data-mention-pick", js, "候选行没有可点击标记")
        self.assertIn("nd-mi-th", js, "候选行没有缩略图容器")
        self.assertIn("thumbUrl(it.url, 96)", js, "图片候选没走缩略图，原图会把列表拉爆")
        self.assertIn("nd-mi-tok", js, "候选行没显示将被插入的写法")

    def test_picker_numbers_match_submit_order(self):
        js = self._dock_js()
        start = js.index("function mentionPool(")
        block = js[start:js.index("function mentionMatch(", start)]
        # 候选编号必须来自 refListOf（与 <Picture N> 同一份排序），不能自己再 indexOf 一遍
        self.assertIn("refListOf(n.id)", block)

    def test_insert_keeps_native_undo(self):
        js = self._dock_js()
        # 插入通道抽成 insertAtCaret 后 @ 选中与引用条点击共用，断言跟着搬过去
        start = js.index("function insertAtCaret(")
        block = js[start:js.index("function insertRefToPrompt(", start)]
        self.assertIn("execCommand('insertText'", block, "插引用没走原生插入，Ctrl+Z 会失效")
        self.assertIn("if (!done || ta.value === text)", block, "原生插入失败时要有赋值兜底")
        pick = js[js.index("function pickMention("):]
        pick = pick[:pick.index("/* 站内深色确认框", 0)] if "/* 站内深色确认框" in pick else pick[:900]
        self.assertIn("insertAtCaret(ta, n, it.token, it.code)", pick, "@ 选中没走同一条插入通道")

    def test_token_follows_convert_switch(self):
        js = self._dock_js()
        start = js.index("function refTokenOf(")
        block = js[start:js.index("function mentionPool(", start)]
        # 关：原文即最终文本；开：写 libtv 的 {{Mixed N}}，提交前再改写
        self.assertIn("`<${tag} ${idx}>`", block)
        self.assertIn("{{Mixed ${idx}}}", block)

    def test_picker_style_exists(self):
        css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")
        for sel in (".nd-mention {", ".nd-mi.sel", ".nd-mi-th img", ".nd-mf"):
            self.assertIn(sel, css, "弹层样式缺 %s" % sel)
        # 浅色/深色两套主题都靠变量走，别写死底色
        self.assertIn("background: var(--h3-panel", css)


class PromptChipOverlayTests(unittest.TestCase):
    """正文里的引用胶囊：textarea 放不了图，用覆盖层把 {{Mixed 3}} 盖成「缩略图 + P3」。

    用户口径（2026-11-15 截图）：「为什么增加了没有缩略图」——插了引用却只看到一串
    花括号文字。这套断言钉住实现方式：镜像量位置 → 覆盖层画胶囊 → 原文一个字不动。
    """

    def _js(self):
        return (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")

    def _css(self):
        return (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")

    def test_layer_sits_on_textarea_and_does_not_eat_clicks(self):
        js, css = self._js(), self._css()
        self.assertIn('<div class="nd-ovl"', js, "模板里没有覆盖层容器")
        self.assertIn("pointer-events: none", css, "覆盖层会挡住输入/选中")
        # 原文必须原样保留：覆盖层只是画图，绝不能把 textarea 的 value 改掉
        start = js.index("function paintPromptChips(")
        block = js[start:js.index("function schedulePromptChips(", start)]
        self.assertNotIn("ta.value =", block, "覆盖层改了正文——用户原文会被吞掉")

    def test_position_measured_by_mirror(self):
        js = self._js()
        start = js.index("function paintPromptChips(")
        block = js[start:js.index("function schedulePromptChips(", start)]
        for piece in ("ovlMirror", "getClientRects", "ta.clientWidth", "scrollTop"):
            self.assertIn(piece, block, "量位置缺 %s：折行/滚动后胶囊会漂" % piece)
        # 字体必须从 textarea 现场抄，改过 dock 样式也不会量偏
        self.assertIn("getComputedStyle(ta)", block)
        # 镜像拿 clientWidth 当宽度：必须与 textarea 同为 border-box，
        # content-box 会再吃一次 padding，折行错位、胶囊盖不住原文。
        css = self._css()
        mirror = css[css.index(".nd-ovl-mirror {"):]
        mirror = mirror[:mirror.index("\n}")]
        self.assertIn("box-sizing: border-box", mirror,
                      "镜像盒模型与 textarea 不一致，折行量出来的是另一套")

    def test_wrapped_token_is_painted_per_segment(self):
        """2026-11-29 口径：有缩略图就不许露出 <Picture N> 原文。
        旧实现跨行直接跳过，那一处只剩文字没有图；现在逐段各画一枚。"""
        js = self._js()
        start = js.index("function paintPromptChips(")
        block = js[start:js.index("function schedulePromptChips(", start)]
        self.assertIn("if (!rects.length) return;", block,
                      "只有量不到矩形才跳过；有矩形必须画，不能按段数挑着画")
        self.assertIn("[...rects].forEach", block, "跨行引用没有逐段画胶囊")
        self.assertIn("seg ? '' :", block, "跨行续段会重复贴同一个编号")

    def test_chip_covers_full_token_rect(self):
        """胶囊必须盖住整段原文：镜像与 textarea 有边框/字形差，不能量多少画多少。"""
        js = self._js()
        start = js.index("function paintPromptChips(")
        block = js[start:js.index("function schedulePromptChips(", start)]
        self.assertIn("borderX", block, "没补 textarea 边框，胶囊整体偏 1px")
        self.assertIn("borderY", block, "没补 textarea 上边框，胶囊整体上移")
        self.assertRegex(block, r"const w = r\.width \+ bleed \* 2",
                         "胶囊没比原文宽，字形差会让 <Picture N> 从边上露出来")
        self.assertIn("height:${r.height.toFixed(1)}px", block,
                      "胶囊高度没按行高走，原文会从上下露出来")

    def test_repaint_on_input_scroll_resize(self):
        js = self._js()
        self.assertIn("schedulePromptChips(n, s);", js, "paintCount 没触发重画，打字时胶囊不跟手")
        self.assertIn("addEventListener('scroll', () => { hideZoom(); schedulePromptChips(); })", js,
                      "滚动不重画，胶囊会飘（滚完还得收掉悬停放大，因为位置全变了）")
        self.assertIn("if (mention.open) placeMention(); schedulePromptChips();", js)

    def test_chips_use_same_refs_and_flag_missing(self):
        js = self._js()
        start = js.index("function paintPromptChips(")
        block = js[start:js.index("function schedulePromptChips(", start)]
        self.assertIn("promptRefUrls(n, t.ref)", block, "胶囊没按提交口径取图")
        self.assertIn("is-missing", block, "缺素材的引用没有虚线标记")
        self.assertIn("thumbUrl(url, 48)", block, "图片胶囊没走缩略图")


class RefBarInsertTests(unittest.TestCase):
    """引用条（`引用 P3 ×2 P4 ×1`）的点击语义。

    用户口径（2026-11-15）：「点击这个引用图片的时候没有快速引用到框里」——
    原来点 chip 只是在正文里选中那处引用，看着像「点了没反应」。
    现在：点击 = 插到光标处，Shift+点击 = 定位正文，缺素材那颗仍然是定位。
    """

    def _js(self):
        return (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")

    def _refhit(self):
        js = self._js()
        start = js.index("else if (act === 'refhit') {")
        return js[start:js.index("else if (act === 'refconv')", start)]

    def test_click_inserts_shift_locates(self):
        blk = self._refhit()
        self.assertIn("insertRefToPrompt(n, b.dataset.kind", blk, "点 chip 没插入引用")
        self.assertIn("focusRefInPrompt(n, b.dataset.kind", blk, "Shift+点击的定位入口丢了")
        self.assertIn("e.shiftKey", blk)
        self.assertIn("is-missing", blk, "缺素材那颗点下去会插一条没图的引用")

    def test_insert_follows_convert_switch_and_kind_names(self):
        js = self._js()
        start = js.index("function insertRefToPrompt(")
        block = js[start:js.index("/* ----------------- 完整面板", start)]
        # 写法必须跟 @ 选素材同一份：开 {{Mixed N}} / 关 <Picture N>
        self.assertIn("refTokenOf(k, idx)", block, "引用条插入的写法和 @ 选素材分叉了")
        self.assertIn("kind === 'picture' ? 'image' : kind", block,
                      "引用条的 picture 没映射成 refListOf 的 image，会插成 <Video N>")

    def test_targets_caret_and_keeps_undo(self):
        js = self._js()
        start = js.index("function insertRefToPrompt(")
        block = js[start:js.index("/* ----------------- 完整面板", start)]
        self.assertIn("ndState.taTouched", block, "没碰过光标时会插到正文第一句前面")
        self.assertIn("insertAtCaret(ta, n, refTokenOf(k, idx), code)", block)
        self.assertIn("ta.addEventListener('focus', () => { ndState.taTouched = true; });", js)
        # 换节点要重新算光标，别沿用上一个框的位置
        self.assertIn("ndState.taTouched = false;   // 换节点", js)

    def test_chip_tooltip_states_both_actions(self):
        js = self._js()
        self.assertIn("点击插入到光标处 · Shift+点击在正文里定位", js)


class HoverZoomTests(unittest.TestCase):
    """悬停放大参考图（用户 2026-11-15：「鼠标放到图片的时候有放大效果」）。

    三处缩略图都只有 13–14px，同一场景连拍根本分不出是哪张。做法是共用一个
    fixed 浮层：正文胶囊靠坐标命中（覆盖层 pointer-events:none 收不到 hover），
    引用条 / 候选行靠事件委托。这里钉住「不挡输入、用原图、贴边会翻边」三件事。
    """

    def _js(self):
        return (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")

    def _css(self):
        return (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")

    def test_zoom_layer_never_eats_input(self):
        css = self._css()
        start = css.index(".nd-zoom {")
        block = css[start:css.index(".nd-zoom-tag", start)]
        self.assertIn("position: fixed", block)
        self.assertIn("pointer-events: none", block, "浮层会挡住输入/选中/点击")
        self.assertGreaterEqual(int(re.search(r"z-index:\s*(\d+)", block).group(1)), 1000,
                                "浮层会被画布节点盖住")
        self.assertIn("max-width: 260px", block)
        self.assertIn("max-height: 220px", block)

    def test_chip_hits_recorded_and_hit_tested(self):
        js = self._js()
        start = js.index("function paintPromptChips(")
        block = js[start:js.index("function schedulePromptChips(", start)]
        self.assertRegex(block, r"hits\.push\(\{ left, top, w, h: r\.height,",
                         "没按实际胶囊矩形记录命中区，hover 会判错（跨行尤其）")
        self.assertIn("ndChipHits = hits;", block)
        self.assertIn("ndChipHits = [];", block, "重画时不清旧矩形，会命中到已消失的胶囊")
        self.assertIn("hideZoom();", block, "重画/清空时没收浮层，会留一张孤儿图")
        # 命中测试必须实时取 textarea 的 rect：dock 拖动/画布缩放后坐标就变了
        hz = js[js.index("function chipAt("):]
        hz = hz[:hz.index("\n  }\n")]
        for piece in ("getBoundingClientRect", "clientLeft", "clientTop", "ta.clientWidth"):
            self.assertIn(piece, hz, "命中测试缺 %s：拖动 dock 后会判错图" % piece)

    def test_three_places_share_one_zoom_layer(self):
        js = self._js()
        # ① 正文胶囊：textarea 上的 mousemove + 离开即收
        self.assertIn("ta.addEventListener('mousemove', e => {", js)
        self.assertIn("const hit = chipAt(e.clientX, e.clientY);", js)
        self.assertIn("ta.addEventListener('mouseleave', () => hideZoom());", js)
        # ② 引用条 / 参考素材条：dock 上委托（capture 先跑，遇到 textarea 让开）
        self.assertIn("e.target.closest('.nd-rb, .nd-mi, .nd-ref')", js)
        self.assertIn("if (e.target === ta) return;", js, "capture 里没让开 textarea，悬浮框会被反复关掉")
        self.assertIn("}, true);", js)
        # ③ @ 候选行弹层挂在 body 上，不在 dock 委托范围内，单独绑一次
        mi = js[js.index("function mentionEnsure("):]
        mi = mi[:mi.index("function mentionRowsHtml(")]
        self.assertIn("mentionEl.addEventListener('mousemove'", mi)

    def test_zoom_uses_full_image_and_flips_at_edges(self):
        js = self._js()
        sz = js[js.index("function showZoom("):]
        sz = sz[:sz.index("function chipAt(")]
        self.assertIn("img.src = url;", sz, "浮层没换成原图，放大了还是那张 13px 的糊图")
        self.assertNotIn("thumbUrl(", sz, "浮层不该走缩略图接口")
        pz = js[js.index("function placeZoom("):]
        pz = pz[:pz.index("function hideZoom(")]
        self.assertIn("px + W > vw - 8", pz, "右边贴边没翻到左侧，浮层会被截掉")
        self.assertIn("py + H > vh - 8", pz, "下边贴边没往上收，浮层会出屏")

    def test_hover_state_on_chip_and_version(self):
        css = self._css()
        self.assertIn(".nd-oc.is-hover {", css, "悬停时胶囊没有视觉反馈")
        self.assertIn(".nd-rb:hover img", css)
        self.assertIn(".nd-mi:hover img", css)
        html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
        # 版本号统一由出口注入（AGENTS 8.1）：html 与 js 里都不许再写死，
        # 否则一改 dock 就要同步两处，漏一处就是「新 HTML 配旧 CSS」。
        self.assertNotIn("?v=", html, "h3.html 又写死版本号了")
        self.assertIn("canvas-node-dock.css?v=' + (window.__ASSET_V__", self._js(),
                      "dock 注入的 css 没读统一版本戳")


class DockTitlePlacementTests(unittest.TestCase):
    """用户 2026-11-15：「最下面的文字占用了参数的位置」——节点标题原来在底栏，
    把「参数 (6)」挤到左边、自己占掉右半行。现在挪到顶部工具行右端，
    并且空间不够时先省略，不许把上传/模板/工具按钮挤变形。
    """

    def test_title_lives_in_tool_row(self):
        js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        tools = js[js.index('<div class="nd-tools">'):]
        tools = tools[:tools.index('<div class="nd-prompt-wrap">')]
        self.assertIn('<span class="nd-title"></span>', tools, "标题不在第一行工具行")
        foot = js[js.index('<div class="nd-foot">'):]
        foot = foot[:foot.index("document.body.appendChild(dock)")]
        self.assertNotIn("nd-title", foot, "标题又回到任务栏，会把「参数」挤走")

    def test_title_shrinks_instead_of_pushing_buttons(self):
        css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")
        block = css[css.index(".nd-title {"):]
        block = block[:block.index("}")]
        self.assertIn("margin-left: auto", block, "标题没顶到工具行右端")
        self.assertIn("min-width: 0", block, "flex 里缺 min-width:0，省略号不生效会撑破工具行")
        self.assertIn("text-overflow: ellipsis", block)


class ClientDisconnectNoiseTests(unittest.TestCase):
    """用户 2026-11-15 贴的服务端日志：播 / seek 视频时满屏
    「Exception in callback _ProactorBasePipeTransport._call_connection_lost()
     ConnectionResetError: [WinError 10054]」。

    这是浏览器自己 RESET 掉 206 分片连接，服务端无事可做，不是故障。loop 的
    异常处理器只静默这一类，别的异常必须照常打出来（别把真问题一起吞掉）。
    """

    @classmethod
    def setUpClass(cls):
        import importlib.util

        spec = importlib.util.spec_from_file_location("_serve_quiet_test", ROOT / "serve.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cls.m = mod

    def test_recognizes_only_client_disconnects(self):
        m = self.m
        self.assertTrue(m.is_client_disconnect(ConnectionResetError(10054, "reset")))
        self.assertTrue(m.is_client_disconnect(ConnectionAbortedError(10053, "aborted")))
        e = OSError("reset by peer")
        e.winerror = 10054
        self.assertTrue(m.is_client_disconnect(e))
        self.assertFalse(m.is_client_disconnect(ValueError("boom")))
        self.assertFalse(m.is_client_disconnect(None))

    def test_handler_silences_reset_but_keeps_real_errors(self):
        m = self.m
        seen = []

        class FakeLoop:
            def default_exception_handler(self, ctx):
                seen.append(ctx.get("message"))

        loop = FakeLoop()
        m.quiet_loop_exceptions(loop, {"exception": ConnectionResetError(10054, "x")})
        self.assertEqual(seen, [], "客户端断连还是被当异常打了出来")
        m.quiet_loop_exceptions(loop, {"exception": RuntimeError("真的有问题")})
        self.assertEqual(len(seen), 1, "别的异常也被吞了，真故障会看不见")

    def test_entry_builds_its_own_loop(self):
        src = (ROOT / "serve.py").read_text(encoding="utf-8")
        self.assertIn("loop.set_exception_handler(quiet_loop_exceptions)", src)
        self.assertIn("asyncio.run(serve_forever(", src, "又走回 uvicorn.run()，异常过滤装不上")
        self.assertNotIn("uvicorn.run(app,", src)


class VideoDurationRangeTests(unittest.TestCase):
    """视频时长：标准档 5 / 10 / 15，自定义 1–30s（用户 2026-11-28 截图）。

    三份数据源必须同口径：`canvas_ui.json` 给画布弹层，`param_standard.json` 给标准面，
    `video_gen_standard.json` 给对外契约。漏改一处就是「面板能选 15s，提交按 10s 走」。
    前端的兜底常量（h3-canvas.js 的 DURATION_UI、dock 的档位与边界）也一并锁住——
    接口没回来时它们才是实际口径。
    """

    SPEC = ROOT / "workflows/_spec"

    def _json(self, name):
        return json.loads((self.SPEC / name).read_text(encoding="utf-8"))

    def test_canvas_ui_matches(self):
        d = self._json("canvas_ui.json")["video"]["duration"]
        self.assertEqual([int(v) for v in d["options"]], [5, 10, 15])
        self.assertEqual((int(d["min"]), int(d["max"])), (1, 30))
        self.assertEqual([int(v) for v in d["clamp"]], [1, 30])

    def test_param_standard_matches(self):
        facets = self._json("param_standard.json")["kinds"]["video"]["facets"]
        dur = next(f for f in facets if f.get("id") == "duration")
        self.assertEqual([int(v) for v in dur["options"]], [5, 10, 15])
        self.assertEqual((int(dur["min"]), int(dur["max"])), (1, 30))

    def test_contract_matches(self):
        d = self._json("video_gen_standard.json")
        self.assertEqual([int(o["value"]) for o in d["duration_options"]], [5, 10, 15])
        p = d["contract"]["params"]["duration_seconds"]
        self.assertEqual([int(v) for v in p["options"]], [5, 10, 15])
        self.assertEqual((int(p["min"]), int(p["max"])), (1, 30))

    def test_frontend_defaults_match(self):
        dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        self.assertIn("duration || {}).options || [5, 10, 15]", dock,
                      "dock 的时长档兜底还是旧的 5/10")
        h3 = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        self.assertIn("options: [5, 10, 15], clamp: [1, 30]", h3,
                      "h3 面板的时长兜底常量没跟上 1–30s")


class ParamCardTests(unittest.TestCase):
    """参数交互（用户 2026-11-15：「参数优先用这种的交互」+ 截图）。

    参考图是「底栏一颗汇总 pill → 点开一张竖排卡：比例 / 清晰度 / 时长（数量）」，
    选完**不关面板**，可以连着把几项调完；旧交互是一颗 pill 一个弹层、选完就关，
    改三样要点开三次。
    """

    def _js(self):
        return (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")

    def _block(self, head, tail):
        js = self._js()
        start = js.index(head)
        return js[start:js.index(tail, start)]

    def test_single_summary_pill_replaces_per_param_pills(self):
        blk = self._block("function paintParams(", "const paramPop = document.createElement")
        # 三处：视频节点、图片节点、以及「接了内置生图模板」的图片节点
        # （moss-t2i 这类走 customModel，但比例/长边/数量仍是画布在管，不能只剩「参数(N)」）
        self.assertEqual(blk.count("ndAllPill("), 3, "视频 / 图片 / 内置生图模板各要一颗汇总 pill")
        for old in ('data-act="aspect"', 'data-act="mp"', 'data-act="dur"',
                    'data-act="count"', 'data-act="long"'):
            self.assertNotIn(old, blk, f"旧的单项参数 pill（{old}）还在，和合并卡重复")
        self.assertIn("ndMpLabel(p.mp)", blk, "清晰度 pill 没走档位标签（会显示 700P 这种假数）")
        self.assertIn('data-act="all"', self._js(), "汇总 pill 的 data-act 没接上")

    def test_pill_shows_all_values(self):
        blk = self._block("function ndAllPill(", "function ndAspectGrid(")
        self.assertIn("nd-sep", blk, "汇总 pill 没分段，几个值会糊成一句")
        js = self._js()
        video = self._block("} else if (n.type === 'minimax') {", "} else {\n      const p = imageParamsOf(n);")
        self.assertIn("p.aspect", video)
        self.assertIn("mpT", video)
        self.assertIn("p.dur", video)

    def test_card_stacks_every_section(self):
        vid = self._block("function allPopHtml(", "function popFrameAll(")
        for sec in ("比例", "清晰度", "视频时长", "生成数量"):
            self.assertIn(sec, vid, f"合并卡少了「{sec}」区块")
        self.assertIn("data-dur", vid, "合并卡里没有时长滑块")
        self.assertIn("data-dur-num", vid, "合并卡里没有 1–30s 的自定义输入框")
        self.assertIn("ndDurNote(p.dur, n)", vid, "时长下面没写 H3 实际帧数与可自定义范围")
        self.assertIn("data-long", vid, "合并卡里没有图片清晰度档")
        self.assertIn("data-count", vid, "合并卡里没有生成数量")

    def test_card_stays_open_while_adjusting(self):
        blk = self._block("function bindAllPop(", "/* 参数 pill 行：值变了才重建")
        self.assertNotIn("closeParamPop()", blk, "选完就关面板，又变回「改一项开一次」")
        self.assertIn("paintParams(", blk, "改完没刷新底部 pill")
        self.assertIn("popFrameAll(", blk, "pill 重画后没重定位，弹层会停在旧 pill 坐标上")
        self.assertIn("classList.toggle('on'", blk, "选中态没就地刷新，看着像没点上")

    def test_click_opens_card_and_reorients_anchor(self):
        js = self._js()
        click = self._block("if (act2 === 'all') {", "if (paramPop.hidden || paramPop.dataset.act !== act2)")
        self.assertIn("openAllParamPop(pill, n2)", click, "点汇总 pill 没开合并卡")
        frame = self._block("function popFrameAll(", "function openAllParamPop(")
        self.assertIn("dock.getBoundingClientRect().top", frame, "没尝试浮到 dock 之上，会盖住提示词框")

    def test_aspect_icon_keeps_ratio(self):
        blk = self._block("function ndAspectGrid(", "function ndDurBounds(")
        self.assertIn("Math.min(18 / iw, 18 / ih, 1)", blk, "画幅图标被压成正方形，看不出 9:16 / 21:9")



class CustomParamControlsTests(unittest.TestCase):
    """接入模型的参数区（用户 2026-11-15：「这个自定义的也需要和上面类似的」）。

    截图里接的是「视频单采」，参数区还是一排原生控件：画面比例 / 分辨率是
    下拉框，百万像素 / 时长 / 种子是裸输入框，选完不知道还有哪些档位。
    要求跟底栏参数卡同一套：区块标题 + 可选按钮网格（画幅带等比小图标）+ 滑块，
    点一下就地生效、选中描边，留「默认」= 不显式传参数。
    """

    def _js(self):
        return (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")

    def _css(self):
        return (ROOT / "static/css/canvas-model-menu.css").read_text(encoding="utf-8")

    def _block(self, head, tail):
        js = self._js()
        start = js.index(head)
        return js[start:js.index(tail, start)]

    def test_enum_rendered_as_button_grid_not_select(self):
        js = self._js()
        self.assertNotIn("<select data-cp=", js, "枚举参数还是原生下拉框，选完看不到其它档位")
        blk = self._block("function cpEnumHtml(", "function cpBoolHtml(")
        self.assertIn("data-cp-btn", blk, "枚举参数没渲染成可点按钮")
        self.assertIn("cp-grid", blk, "枚举参数没排成网格")
        self.assertIn("data-cp-val=\"\"", blk, "网格里缺「默认」那颗（不显式传参数）")
        self.assertIn("cp-opt", blk)

    def test_ratio_options_carry_proportional_icon(self):
        blk = self._block("function cpEnumHtml(", "function cpBoolHtml(")
        self.assertIn("ratioIcon(", blk, "画幅按钮没画等比小图标")
        icon = self._block("function ratioIcon(", "function declDefault(")
        self.assertIn("Math.max(5, Math.round(18 / r))", icon, "横图被压成方块")
        self.assertIn("Math.max(5, Math.round(18 * r))", icon, "竖图被压成方块")

    def test_resolution_prefers_pixel_size_as_label(self):
        blk = self._block("function optParts(", "function ratioIcon(")
        self.assertIn("dm[1] + '×' + dm[2]", blk, "分辨率档位没把像素尺寸提成主文")
        self.assertIn("ratio: ratio", blk, "换主文后没保留比值，图标会丢")
        self.assertIn("/^[\\x20-\\x7e]*$/.test(sub)", blk, "英文括注没滤掉，网格会被挤成两列")

    def test_resolution_splits_into_aspect_and_tier(self):
        """比例与清晰度分两组（用户 2026-11-16：「比例和分辨率分开」）。

        一条 resolution 网格把「16:9」和「1376×768」焊在同一个按钮上，同比例换
        清晰度要翻遍 18 个格子。拆开后换比例不动清晰度、换清晰度不动比例，选出来
        的组合仍合成同一个 resolution 值，提交协议一个字没改。
        """
        blk = self._block("function sizeFieldHtml(", "function refreshTierField(")
        self.assertIn("data-cp-aspect", blk, "比例没单独成组")
        self.assertIn("sizeTierGridHtml", blk, "清晰度网格没按当前比例生成")
        tier = self._block("function sizeTierGridHtml(", "function sizeFieldHtml(")
        self.assertIn("data-cp-btn", tier, "清晰度没沿用统一写入通道的按钮")
        self.assertIn("data-cp-val", tier, "清晰度按钮没带可提交的档位值")
        pick = self._block("function pickAspect(", "/* 面板重绘后把值写回控件")
        self.assertIn("applyParam(node, 'resolution'", pick, "选比例绕开了唯一写入通道")
        self.assertIn("refreshTierField", pick, "换比例后清晰度网格没跟着变")
        self.assertNotIn("renderParamsBlock()", pick, "换比例整块重绘会把滚动位置弹回顶部")
        groups = self._block("function sizeGroupsOfDecl(", "function sizeGroupOfTier(")
        self.assertIn("aspect_value", groups, "后端没给 groups 时不会按档位自带的比例归组")

    def test_long_option_labels_wrap_instead_of_clip(self):
        blk = self._block("function cpEnumHtml(", "function cpBoolHtml(")
        self.assertIn("is-prose", blk, "整句式选项没走整行布局，长文字会被截断")
        css = self._css()
        self.assertIn(".cp-grid.g1", css)
        self.assertIn("white-space: normal", css, "整行选项没允许换行")

    def test_bounded_number_gets_slider_and_default_chip(self):
        blk = self._block("function cpNumHtml(", "function cpTextHtml(")
        self.assertIn("data-cp-range", blk, "有上下界的数值没给滑块")
        self.assertIn("data-cp-def", blk, "滑块行缺「默认」回退入口")
        self.assertIn("(max - min) <= 5000", blk, "种子那种超大跨度也会出滑块，拖不动")
        self.assertIn("cp-numbox", blk, "滑块旁没有精确输入框，0.75 这种值调不准")

    def test_one_write_path_normalizes_types(self):
        blk = self._block("function applyParam(", "function onParamInput(")
        self.assertIn("numeric", blk, "数值没有按 number 落库，会和字符串混在 customParams 里")
        self.assertIn("delete node.customParams[name]", blk, "清空没回到「跟模板默认」")
        self.assertIn("syncResolution(", blk, "改尺寸没走分辨率联动")
        js = self._js()
        # 网格 / 滑块 / 数字框 / 随机 / 选比例 / 自定义宽高：六个入口，一条写入通道。
        # 比例是 2026-11-16 从 resolution 里拆出来的第二维，自定义宽高是 11-23 加的
        # 档位之外口子，两者多一个调用点但都没开新路。
        # 2026-11-28 第七个入口：外部 API 的参数条卡（比例/清晰度合值 + 画质 + 张数），
        # 三格在 setVirtualSize 里合成一次调用，仍然只走 applyParam。
        self.assertEqual(js.count("applyParam(node,"), 9,
                         "网格 / 滑块 / 数字框 / 随机 / 比例 / 自定义宽高 应共用同一条写入通道")

    def test_grid_click_repaints_without_rebuild(self):
        blk = self._block("function onParamClick(", "/* ------------------------- 请求改写")
        self.assertIn("paintParamsValues(node)", blk, "点完没就地刷选中态，看着像没点上")
        self.assertNotIn("renderParamsBlock()", blk.split("data-cp-reset")[1].split("return;")[1],
                         "每次点档位都整块重建，滚动位置会跳回顶部")
        paint = self._block("function paintParamsValues(", "function applyParam(")
        self.assertIn("classList.toggle('on'", paint, "按钮选中态没跟着值刷")
        self.assertIn("data-cp-range", paint, "滑块位置没跟着值刷")

    def test_sync_resolution_no_longer_writes_dom(self):
        blk = self._block("function syncResolution(", "function onParamClick(")
        self.assertNotIn("querySelector('#cmmParams [data-cp", blk,
                         "联动还在直接写 DOM，网格按钮不会被刷新")
        self.assertIn("node.customParams[key]", blk, "联动没把展开值写进 customParams")

    def test_panel_scrolls_but_keeps_header(self):
        css = self._css()
        self.assertIn("max-height: min(52vh, 520px)", css, "参数区没有上限，长参数会把面板顶爆")
        self.assertIn("overflow-y: auto", css)


class VirtualSizePillTests(unittest.TestCase):
    """外部 API 的尺寸参数要摆上参数条，不能藏在「参数 (N)」里点开才调。

    用户 2026-11-28 截图：选了 a2afans 的 Image 2，菜单写「开放 4 个参数」，
    参数条只有一颗 ×1，要调清晰度得点开「参数 (3)」；而且那颗 ×1 写的是画布的
    imgCount，提交链路只认 customParams，改它根本不发出去（假旋钮）。

    三条约死：① 虚拟 resolution（options 带 aspect_value/tier）识别成「比例 +
    清晰度」两颗 pill；② resolution/quality/n 由参数条那张卡独占，参数区不再
    重复；③ 菜单的项数口径与底部一致（不再数 prompt）。
    """

    def _js(self):
        return (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")

    def _dock(self):
        return (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")

    def _block(self, head, tail, src=None):
        text = src if src is not None else self._js()
        start = text.index(head)
        return text[start:text.index(tail, start)]

    def test_virtual_resolution_is_detected_from_options(self):
        blk = self._block("function virtualSizeOf(", "/* 参数条那几颗档位")
        self.assertIn("sizeGroupsOfDecl", blk,
                      "没有复用比例/清晰度分组，等于另抄一份规则")
        self.assertIn("resolution", blk, "没从 resolution 参数里取分组")
        # 识别依据：分组来自 options 的 aspect_value（不是按参数名硬编码厂商）
        groups = self._block("function sizeGroupsOfDecl(", "function sizeGroupOfTier(")
        self.assertIn("aspect_value", groups, "分组没看 aspect_value，虚拟尺寸识别不出来")

    def test_pills_and_owned_names_cover_resolution_quality_n(self):
        vis = self._block("function pillVisible(", "function pillOwnedNames(")
        self.assertIn("vsize: true", vis, "虚拟尺寸没有标记，比例/清晰度两颗摆不出来")
        owned = self._block("function pillOwnedNames(", "function writableDecls(")
        for name in ("'resolution'", "'quality'", "'n'"):
            self.assertIn(name, owned, "参数条独占的 %s 没被收走，参数区会再摆一套" % name)
        self.assertIn("v.vsize", owned, "收走这三项的条件没用 vsize 判定，普通模型会被误伤")

    def test_menu_count_matches_dock(self):
        js = self._js()
        self.assertIn("function adjustableOf(", js, "没有和参数区同口径的项数计算")
        blk = self._block("function adjustableOf(", "/* ------------------------- 模型目录")
        self.assertIn("row.name === 'prompt'", blk, "prompt 又被算进可调项了（菜单 4、底部 3）")
        self.assertNotIn("Object.keys(model.params || {}).length", js,
                         "菜单还在数声明总数，和底部「参数 (N)」两个口径")

    def test_dock_renders_four_sections_from_declaration(self):
        dock = self._dock()
        blk = self._block("function virtualAllPopHtml(", "function allPopHtml(", src=dock)
        for attr in ("data-vaspect", "data-vtier", "data-vquality", "data-vcount"):
            self.assertIn(attr, blk, "参数卡缺 %s 这一块" % attr)
        self.assertIn("vs.groups", blk, "比例档没取自模型声明（会摆出模型不支持的画幅）")
        self.assertIn("vs.qualityOptions", blk, "画质档没取自模型声明（Image 2 只有 high/max）")
        # 参数条上的值必须来自 customParams（info.size），不能再读画布的 imgLong/imgCount
        pa = self._block("function paintParams(", "} else if (n.type === 'minimax')", src=dock)
        self.assertIn("info.size", pa, "参数条没读虚拟尺寸，接外部模型时显示的是画布旧值")
        self.assertIn("vs.count", pa, "张数没读 customParams.n，那颗 ×N 又成了假旋钮")

    def test_write_path_and_reset(self):
        blk = self._block("function setVirtualSize(", "/* 给 dock 用的统一入口")
        self.assertIn("applyParam(node, row[0]", blk, "虚拟尺寸没走统一写入通道")
        self.assertIn("delete custom.resolution", blk, "「恢复默认」没清掉显式值")
        for name in ("quality", "n"):
            self.assertIn("delete custom." + name, blk, "恢复默认漏了 %s" % name)
        # 换比例要保住当前档：4K 上调比例不该静默掉回 1K
        self.assertIn("patch.tier ? String(patch.tier) : curTier", blk,
                      "换比例没沿用当前清晰度档，会静默改档位（等于悄悄涨价/降画质）")


class ModelAppResolutionSubmitTests(unittest.TestCase):
    """应用页分辨率档必须在「联动没跑过」时依然生效（用户 2026-11-15 截图）。

    真实现场：浏览器刷新恢复了下拉的 1024×1024，但没派发 change，下面的
    画幅/百万像素仍是模板默认 16:9 / 0.7；后端 expand() 是显式同名参数优先，
    于是任务成功、快照 vars 却是旧值，出图 1136×640。提交前必须按档位重写。
    """
    JS = ROOT / "static/js/model-app.js"

    def test_render_and_submit_both_normalize(self):
        js = self.JS.read_text(encoding="utf-8")
        render = js[js.index("function renderParams("):js.index("function paramEditLink(")]
        self.assertIn("syncFromResolution();", render,
                      "参数区重画后没补联动，浏览器恢复的表单值会留下旧尺寸")
        submit = js[js.index("function collectPayload("):js.index("async function run(")]
        self.assertIn("selectedResolutionVars()", submit,
                      "提交前没按档位归一化，旧默认值会静默盖掉用户选的尺寸")
        self.assertIn("params[name] = resVars[name]", submit)

    def test_stale_default_values_cannot_silently_win(self):
        if not shutil.which("node"):
            self.skipTest("本机没有 node")
        script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { collectPayload, setState: (s) => { state = s; } };\n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');
    const prompt = { value: '时尚美女' };
    const resSel = { value: '1024x1024' };
    const controls = [
      { dataset: { param: 'resolution' }, value: '1024x1024' },
      { dataset: { param: 'aspect_ratio' }, value: '16:9 (Widescreen)' },
      { dataset: { param: 'megapixels' }, value: '0.7' }
    ];
    const stub = { addEventListener() {}, hidden: false, innerHTML: '', value: '',
      classList: { add() {}, remove() {} }, querySelectorAll() { return []; } };
    const sandbox = { window: {},
      document: {
        querySelector(sel) {
          if (sel === '#promptInput') return prompt;
          if (sel === 'select[data-param="resolution"]') return resSel;
          return stub;
        },
        querySelectorAll(sel) { return sel === '[data-param]' ? controls : []; }
      }, console, setTimeout, clearTimeout };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modelApp;
    api.setState({
      model: { id: 'custom/mj-krea', slots: {},
        params: { resolution: { options: [
          { value: '1024x1024',
            vars: { aspect_ratio: '1:1 (Square)', megapixels: 1.05 } }
        ] } } },
      slots: {}, running: false, lastRun: null });
    // 没派发 change：下面的控件还停在模板默认值
    let payload = JSON.parse(JSON.stringify(api.collectPayload()));
    assert.strictEqual(payload.params.resolution, '1024x1024');
    assert.strictEqual(payload.params.aspect_ratio, '1:1 (Square)', payload.params);
    assert.strictEqual(payload.params.megapixels, 1.05, payload.params);
    // 手改下面 → 下拉被清空，档位不覆盖手填值
    resSel.value = '';
    controls[0].value = '';
    controls[1].value = '9:16 (Portrait Widescreen)';
    controls[2].value = '0.9';
    payload = JSON.parse(JSON.stringify(api.collectPayload()));
    assert.strictEqual(payload.params.aspect_ratio, '9:16 (Portrait Widescreen)');
    assert.strictEqual(payload.params.megapixels, 0.9);
    assert.strictEqual(payload.params.resolution, undefined);
    console.log('model-app 分辨率提交归一化 OK');
    """
        proc = subprocess.run(
            ["node", "-e", script, str(self.JS)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class ImageGenStandardTests(unittest.TestCase):
    """标准生图模式（image-gen-standard/v1）：本地固定标准画质，只摆比例/分辨率/数量。

    规范、demo、自动改造工具三件必须齐；应用页胶囊只做皮肤，内核下拉与提交链路不动。
    """
    ROOT = ROOT

    def test_spec_demo_and_tool_present(self):
        spec = json.loads((self.ROOT / "workflows/_spec/image_gen_standard.json").read_text(encoding="utf-8"))
        self.assertEqual(spec["schema"], "image-gen-standard/v1")
        self.assertEqual(spec["ui"]["expose"], ["ratio", "resolution", "count"])
        self.assertIn("quality", spec["ui"]["hide"])
        demo = json.loads((self.ROOT / "examples/image-gen-standard-demo.json").read_text(encoding="utf-8"))
        self.assertIn("batch_size", demo["params"])
        self.assertNotIn("quality", demo["params"])
        self.assertIn("width", demo["panel"]["hidden"])
        self.assertEqual(demo["standard_mode"]["quality_fixed"], "standard")
        md = (self.ROOT / "workflows/_spec/IMAGE_GEN_STANDARD.md").read_text(encoding="utf-8")
        self.assertIn("image_gen_standardize.py", md)
        self.assertTrue((self.ROOT / "scripts/image_gen_standardize.py").exists())

    def test_capsule_skin_keeps_kernel_and_submit(self):
        js = (self.ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
        for token in ("function isStandardImageMode", "function standardSizeHtml",
                      "data-gpill=\"ratio\"", "data-gpill=\"tier\"", "data-gpill=\"count\"",
                      "data-gp-summary", "gpSummarySvg"):
            self.assertIn(token, js, f"标准生图胶囊缺 {token}")
        # 内核下拉与提交归一化仍在，胶囊没另起一套协议
        self.assertIn("select[data-param=\"resolution\"]", js)
        self.assertIn("selectedResolutionVars()", js)
        # 画质在标准模式被过滤，不摆给用户
        self.assertIn("name === 'quality'", js)
        # 多图友好展示：网格 + 序号 + 放大灯箱
        self.assertIn("res-index", js)
        self.assertIn("function openLightbox", js)

    def test_number_batch_size_still_yields_count_pills(self):
        """回归：本地 batch_size 是 number（只有 min/max，没有 options）。

        CDP 真机验证发现：直接 paramOptions 会得到空数组，数量胶囊和内核
        select 一起空掉，提交丢了 batch_size。countOptionsOf 必须按 min/max
        推导出 1/2/4 档，且不能臆造区间外的值。
        """
        js = (self.ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
        self.assertIn("function countOptionsOf", js)
        # 数量胶囊与内核下拉都改用 countOptionsOf（两处都要，缺一仍会丢提交）
        self.assertIn("var countOpts = countName ? countOptionsOf(", js)
        self.assertIn("countOpts.map(function (o)", js)
        # 未选比例时也渲染一档分辨率预览；点分辨率会先补选比例
        self.assertIn("allGroups.length ? allGroups[0] : null", js)
        self.assertIn("kind === 'tier'", js)

    def test_stylesheet_included_both_pages(self):
        app = (self.ROOT / "static/model-app.html").read_text(encoding="utf-8")
        self.assertIn("gen-pills.css", app)
        css = (self.ROOT / "static/css/gen-pills.css").read_text(encoding="utf-8")
        for token in (".gp-pill", ".gp-summary", ".gp-aspect"):
            self.assertIn(token, css)

    def test_adapt_tool_makes_config_compliant(self):
        import importlib.util
        path = self.ROOT / "scripts/image_gen_standardize.py"
        spec = importlib.util.spec_from_file_location("imgstd", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        raw = json.loads((self.ROOT / "workflows/imported/e2e-simple-image.config.json").read_text(encoding="utf-8"))
        before = mod.inspect(raw)
        after = mod.inspect(mod.adapt(raw))
        self.assertFalse(before["ok"], "改造前本应不合规（宽高框还在）")
        self.assertTrue(after["ok"], f"改造后应全过：{after['checks']}")
        adapted = mod.adapt(raw)
        self.assertIn("image_standard", adapted)
        self.assertNotIn("quality", {n for n, _ in mod.iter_vars(adapted, "fields")})


class VideoGenStandardTests(unittest.TestCase):
    """标准生视频模式（video-gen-standard/v1）：本地画质固定，只摆比例/分辨率/时长（+可选数量）。"""

    ROOT = ROOT

    def test_spec_demo_and_tool_present(self):
        spec = json.loads((self.ROOT / "workflows/_spec/video_gen_standard.json").read_text(encoding="utf-8"))
        self.assertEqual(spec["schema"], "video-gen-standard/v1")
        self.assertEqual(spec["ui"]["expose"], ["ratio", "resolution", "duration", "count"])
        self.assertIn("quality", spec["ui"]["hide"])
        demo = json.loads((self.ROOT / "examples/video-gen-standard-demo.json").read_text(encoding="utf-8"))
        self.assertIn("duration_seconds", demo["params"])
        self.assertIn("batch_size", demo["params"])
        self.assertNotIn("quality", demo["params"])
        self.assertIn("total_frames", demo["panel"]["hidden"])
        md = (self.ROOT / "workflows/_spec/VIDEO_GEN_STANDARD.md").read_text(encoding="utf-8")
        self.assertIn("video_gen_standardize.py", md)
        self.assertTrue((self.ROOT / "scripts/video_gen_standardize.py").exists())
        self.assertTrue((self.ROOT / "examples/video-gen-standard-adapted.json").exists())

    def test_capsule_skin_keeps_kernel_and_submit(self):
        js = (self.ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
        for token in ("function isStandardVideoMode", "function standardVideoSizeHtml",
                      "function durationOptionsOf", "data-gpill=\"duration\"",
                      "data-std-kind=\"video\"", "data-gp-summary"):
            self.assertIn(token, js, f"标准生视频胶囊缺 {token}")
        self.assertIn("select[data-param=\"resolution\"]", js)
        self.assertIn("[data-param=\"duration_seconds\"]", js)
        # 多视频友好展示
        self.assertIn("video-grid", js)
        self.assertIn("res-video-card", js)
        self.assertIn("gen-lb-video", js)

    def test_tier_mapping_is_data_driven(self):
        from app import gen_presets, gen_standard
        self.assertEqual(gen_standard.video_tier_of(0.7), "720p")
        self.assertEqual(gen_standard.video_tier_of(1.0), "720p+")
        self.assertEqual(gen_standard.video_tier_of(1.5), "1080p")
        rows = gen_presets.video_presets()
        self.assertTrue(rows and all(row.get("tier") for row in rows))
        canvas_ui = json.loads((self.ROOT / "workflows/_spec/canvas_ui.json").read_text(encoding="utf-8"))
        labels = [o["label"] for o in canvas_ui["video"]["megapixels"]]
        self.assertIn("720p · 0.7MP", labels)
        self.assertIn("1080p · 1.5MP", labels)
        self.assertIn(5, canvas_ui["video"]["duration"]["options"])

    def test_adapt_tool_makes_config_compliant(self):
        import importlib.util
        path = self.ROOT / "scripts/video_gen_standardize.py"
        spec = importlib.util.spec_from_file_location("vidstd", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        raw = json.loads((self.ROOT / "workflows/canvas/H3-02_通用模板_单采.config.json").read_text(encoding="utf-8"))
        before = mod.inspect(raw)
        after = mod.inspect(mod.adapt(raw))
        self.assertFalse(before["ok"], "改造前本应不合规（时长档未固定）")
        self.assertTrue(after["ok"], f"改造后应全过：{after['checks']}")
        adapted = mod.adapt(raw)
        self.assertEqual(adapted["video_standard"]["schema"], "video-gen-standard/v1")
        self.assertEqual(adapted["video_standard"]["duration_options"], [5, 10, 15])
        self.assertNotIn("quality", {n for n, _ in mod.iter_vars(adapted, "fields")})


class ModelAppImageDimTests(unittest.TestCase):
    """图片效果必须有分辨率角标（用户 2026-11-15 截图）。

    标签写文件真实像素（naturalWidth × naturalHeight），不写档位标称值：
    ResolutionSelector 会把 1024×1024 档按 32 倍数网格跑成 1056×1056。
    覆盖「效果示例」大图与「本次运行结果」缩略图两处。
    """
    HTML = ROOT / "static/model-app.html"
    CSS = ROOT / "static/css/model-app.css"
    JS = ROOT / "static/js/model-app.js"

    def test_both_image_surfaces_have_a_tag(self):
        html = self.HTML.read_text(encoding="utf-8")
        css = self.CSS.read_text(encoding="utf-8")
        js = self.JS.read_text(encoding="utf-8")
        self.assertIn('id="showDim"', html, "效果示例大图没放分辨率角标")
        self.assertIn("position: relative", css, "角标绝对定位没有参照容器")
        self.assertIn(".show-dim", css)
        self.assertIn(".show-result .res-thumb", css)
        self.assertIn(".show-result .res-dim", css)
        self.assertIn("bindDimTag($('#coverImg'), $('#showDim'))", js,
                      "封面换了图没重新量像素")
        self.assertIn('class="res-thumb"', js, "运行结果缩略图没包角标容器")
        self.assertIn("body.querySelectorAll('.res-thumb img')", js,
                      "结果区没给缩略图绑角标")

    def test_tag_writes_real_pixels_and_binds_once(self):
        if not shutil.which("node"):
            self.skipTest("本机没有 node")
        script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { bindDimTag, resultGroupHtml };\n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');
    const stub = { addEventListener() {}, classList: { add() {}, remove() {}, toggle() {} },
      querySelectorAll() { return []; }, hidden: false };
    const sandbox = { window: {}, document: { querySelector() { return stub; } },
      console, setTimeout, clearTimeout };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modelApp;
    const listeners = {};
    const img = { naturalWidth: 1056, naturalHeight: 1056,
      addEventListener(type, fn) { listeners[type] = fn; } };
    const tag = { textContent: '', hidden: true };
    api.bindDimTag(img, tag);
    assert.strictEqual(tag.textContent, '1056 × 1056', tag.textContent);
    assert.strictEqual(tag.hidden, false);
    // 同一元素换 src 后 load 再量一次，且不会重复叠加监听器
    let added = 0;
    img.addEventListener = function () { added += 1; };
    img.naturalWidth = 1136; img.naturalHeight = 640;
    listeners.load();
    assert.strictEqual(tag.textContent, '1136 × 640');
    api.bindDimTag(img, tag);
    assert.strictEqual(added, 0, '重复渲染叠了监听器');
    const out = api.resultGroupHtml({ key: 'images', label: '图片' }, ['/assets/output/a.png']);
    assert(out.indexOf('class="res-thumb"') >= 0, out);
    assert(out.indexOf('class="res-dim"') >= 0, out);
    assert(out.indexOf('data-cover="/assets/output/a.png"') >= 0, out);
    console.log('model-app 图片分辨率角标 OK');
    """
        proc = subprocess.run(
            ["node", "-e", script, str(self.JS)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class TaskCenterOutputActionsTests(unittest.TestCase):
    """任务详情的出参：每张缩略图都要有显式的「预览 / 下载」入口。

    旧版整块是 <a target="_blank">，只能点开新标签，桌面版里既不直观也
    没法直接落盘。这里用 node vm 直接跑 outputsBlock 验 DOM 串，
    比只查源码 token 更能挡住「按钮没渲染」这类回归。
    """

    JS = ROOT / "static/js/task-center.js"

    def test_outputs_block_renders_preview_and_download(self):
        if not shutil.which("node"):
            self.skipTest("本机没有 node")
        script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/bind\(\);\s*load\(\);\s*\}\)\(\);\s*$/,
      'window.__tc = { outputsBlock };\n})();');
    if (cut === src) throw new Error('task-center.js 结尾结构变了，测试钩子要同步');
    const sandbox = { window: {}, document: {}, console, setTimeout, clearTimeout,
      fetch() {}, navigator: {} };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const render = sandbox.window.__tc.outputsBlock;
    const out = render([
      { url: '/assets/output/a.png', kind: 'image', name: 'a.png' },
      { url: '/assets/output/b.mp4', kind: 'video', name: 'b.mp4' },
      { url: '/assets/output/c.wav', kind: 'audio', name: 'c.wav' },
      { url: '/assets/output/d.txt', kind: 'text', name: 'd.txt' },
      { url: '/assets/output/e.bin', kind: 'file', name: 'e.bin' }
    ], ['/assets/output/a.png', '/assets/output/subs.txt']);
    assert.strictEqual((out.match(/data-act="preview"/g) || []).length, 6,
      '每个出参都要有预览按钮，且 outputs 里的文本不能丢：' + out);
    assert.strictEqual((out.match(/\sdownload="/g) || []).length, 6,
      '每个出参都要有下载链接：' + out);
    assert.strictEqual((out.match(/download="a\.png"/g) || []).length, 1,
      'items 与 outputs 重复指向同一文件，不能渲染两张卡：' + out);
    assert(out.indexOf('subs.txt') >= 0, 'outputs 里的文本产物不能丢：' + out);
    for (const kind of ['image', 'video', 'audio', 'text', 'file']) {
      assert(out.indexOf('data-kind="' + kind + '"') >= 0, '缺 ' + kind + ' 分型：' + out);
    }
    assert(out.indexOf('tc-out-acts') >= 0 && out.indexOf('下载') >= 0, out);
    // 老记录只有 outputs URL 数组时也要有同样两个入口，且文件名能解出来
    const plain = render([], ['/assets/output/f%20g.png']);
    assert.strictEqual((plain.match(/data-act="preview"/g) || []).length, 1, plain);
    assert(plain.indexOf('download="f g.png"') >= 0, plain);
    // 降级记录走 /api/view?filename=...，文件名要从查询串里取，不再是 "view"
    const legacy = render([], ['/api/view?filename=old%20clip.mp4&type=output&subfolder=']);
    assert(legacy.indexOf('download="old clip.mp4"') >= 0, legacy);
    assert(legacy.indexOf('data-kind="video"') >= 0, legacy);
    console.log('task-center 出参预览/下载 OK');
    """
        proc = subprocess.run(
            ["node", "-e", script, str(self.JS)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_empty_outputs_keep_hint(self):
        js = self.JS.read_text(encoding="utf-8")
        self.assertIn("没有产物（失败或还在跑）。", js)

    def test_preview_lightbox_handles_every_media_kind(self):
        if not shutil.which("node"):
            self.skipTest("本机没有 node")
        script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/bind\(\);\s*load\(\);\s*\}\)\(\);\s*$/,
      'window.__tc = { openPreview, closePreview };\n})();');
    if (cut === src) throw new Error('task-center.js 结尾结构变了，测试钩子要同步');
    const nodes = {};
    function el(key) {
      return nodes[key] || (nodes[key] = { hidden: true, textContent: '', src: '', href: '',
        attrs: {}, addEventListener() {}, pause() {}, removeAttribute(k) { this.src = ''; },
        setAttribute(k, v) { this.attrs[k] = v; } });
    }
    const box = { hidden: true, innerHTML: '', addEventListener() {},
      querySelector(sel) { return el(sel); } };
    const sandbox = { window: {}, console, setTimeout, clearTimeout,
      document: { createElement() { return box; }, appendChild() {}, getElementById() { return box; } },
      fetch() { return Promise.resolve({ ok: true, text() { return Promise.resolve('字幕正文'); } }); } };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__tc;
    for (const kind of ['image', 'video', 'audio', 'text', 'file']) {
      api.openPreview('/assets/output/x', kind, 'x');
      assert.strictEqual(box.hidden, false, kind + ' 没打开灯箱');
      assert.strictEqual(el('.tc-preview-dl').attrs.download, 'x', kind + ' 下载名没带上');
      const shown = { image: 'img', video: 'video', audio: 'audio', text: 'text', file: 'other' }[kind];
      assert.strictEqual(el('.tc-preview-' + shown).hidden, false,
        kind + ' 没显示对应播放器');
    }
    api.closePreview();
    assert.strictEqual(box.hidden, true, '灯箱没关掉');
    assert.strictEqual(el('.tc-preview-video').src, '', '关灯箱没停掉视频');
    console.log('task-center 出参灯箱 OK');
    """
        proc = subprocess.run(
            ["node", "-e", script, str(self.JS)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class SimpleImportFaces(unittest.TestCase):
    """极简导入（AGENTS 10.2）：按类型只留关键参数，视频分参考/文字生成。

    这里只测不落盘的纯函数；真接口与落盘由 e2e c166 覆盖（那边有独立临时数据目录）。
    """
    @staticmethod
    def _design():
        names = ("prompt", "width", "height", "seed", "steps", "cfg",
                 "negative_prompt", "duration_seconds", "ref_image_1",
                 "input_image", "total_frames", "ref_audio_1", "source_audio")
        fields = {v: {"mode": "open", "var": v, "derived": False} for v in names}
        return {"fields": fields, "order": list(fields), "groups": []}

    @staticmethod
    def _open_vars(design):
        return {row["var"] for row in design["fields"].values() if row["mode"] == "open"}

    def test_image_only_keeps_prompt_and_size(self):
        from app import routes_import_simple as s
        design, cut = s._narrow(self._design(), "image", "")
        self.assertEqual(self._open_vars(design), {"prompt", "width", "height"})
        self.assertEqual(cut, 10)
        self.assertIn("极简导入", design["fields"]["seed"]["reason"])
        self.assertEqual(design["fields"]["seed"]["mode"], "fixed")

    def test_video_text_vs_reference(self):
        from app import routes_import_simple as s
        text, _ = s._narrow(self._design(), "video", "text")
        ref, _ = s._narrow(self._design(), "video", "reference")
        self.assertNotIn("ref_image_1", self._open_vars(text))
        self.assertIn("ref_image_1", self._open_vars(ref))
        self.assertIn("input_image", self._open_vars(ref))
        self.assertIn("duration_seconds", self._open_vars(text))
        self.assertNotIn("seed", self._open_vars(text))

    def test_audio_keeps_only_audio_references(self):
        from app import routes_import_simple as s
        design, _ = s._narrow(self._design(), "audio", "")
        self.assertIn("ref_audio_1", self._open_vars(design))
        self.assertIn("source_audio", self._open_vars(design))
        self.assertNotIn("ref_image_1", self._open_vars(design))
        self.assertNotIn("width", self._open_vars(design))

    def test_bad_kind_or_subtype_is_rejected_before_any_write(self):
        from fastapi import HTTPException
        from app import routes_import_simple as s
        fake = {"workflow": {"1": {"class_type": "SaveImage", "inputs": {}}}}
        for bad in ({}, {"kind": "text"}, {"kind": "video"},
                    {"kind": "image", "subtype": "text"},
                    {"kind": "video", "subtype": "nope"}):
            with self.assertRaises(HTTPException):
                s.import_simple(dict(fake, **bad))


class AppsDeepLinkTests(unittest.TestCase):
    """/apps?id=custom%2Fh3 必须真的选中 H3（用户 2026-11-15）。

    注释一直写着「先认 URL 里的 ?id / ?focus」，实现却只读 ?focus=，
    于是带上 ?id= 的链接静默落到列表第一项 mj-krea，看起来像「点错了应用」。
    """
    JS = ROOT / "static/js/apps.js"

    def test_render_reads_both_deep_link_keys(self):
        js = self.JS.read_text(encoding="utf-8")
        render = js[js.index("function render() "):js.index("function visibleApps(")]
        self.assertIn("qs.get('id')", render, "?id= 没被读取，深链会落到第一个应用")
        self.assertIn("qs.get('focus')", render, "?focus= 不能被改坏")
        self.assertLess(render.index("qs.get('focus')"), render.index("qs.get('id')"),
                        "两个参数都在时以显式 focus 为准")
        self.assertIn("state.sel = focus", render)


class CloudWorkflowConvertTests(unittest.TestCase):
    """云端 UI 图 → API 图：不依赖本机 object_info（RunningHub 专有节点装不上）。"""

    # 取真实云端导出的形状：控件名在 inputs[].widget 上，widgets_values 可能是字典
    UI = {"nodes": [
        {"id": 28, "type": "CR Prompt Text",
         "inputs": [{"widget": {"name": "prompt"}, "name": "prompt", "type": "STRING"}],
         "widgets_values": ["原来的提示词"]},
        {"id": 27, "type": "PrimitiveFloat",
         "inputs": [{"widget": {"name": "value"}, "name": "value", "type": "FLOAT"}],
         "widgets_values": [15]},
        {"id": 66, "type": "LoadImage",
         "inputs": [{"widget": {"name": "image"}, "name": "image", "type": "COMBO"},
                    {"widget": {"name": "upload"}, "name": "upload", "type": "IMAGEUPLOAD"}],
         "widgets_values": ["example.png", "image"]},
        {"id": 21, "type": "VHS_VideoCombine",
         "inputs": [{"name": "images", "type": "IMAGE"},
                    {"widget": {"name": "frame_rate"}, "name": "frame_rate", "type": "FLOAT"},
                    {"widget": {"name": "save_output"}, "name": "save_output", "type": "BOOLEAN"}],
         "widgets_values": {"frame_rate": 24, "save_output": True,
                            "videopreview": {"params": {"cos_url": "https://x/y.mp4"}}}},
        {"id": 9, "type": "RandomExecutionNode", "widgets_values": []},
    ], "links": []}

    def test_converts_without_object_info(self):
        from app import workflow_ui
        graph, notes = workflow_ui.to_api(self.UI, {})
        self.assertEqual(graph["28"]["inputs"]["prompt"], "原来的提示词")
        self.assertEqual(graph["27"]["inputs"]["value"], 15)
        self.assertEqual(graph["66"]["inputs"]["image"], "example.png")
        self.assertNotIn("upload", graph["66"]["inputs"], "上传控件是前端的，不该进 API")
        self.assertNotIn("videopreview", graph["21"]["inputs"], "运行态字段不该进 API")
        self.assertEqual(graph["21"]["inputs"]["save_output"], True)
        self.assertIn("9", graph, "没有控件的云端专有节点也要保留")
        self.assertEqual(notes, [])

    def test_missing_definition_but_has_values_still_raises(self):
        from app import workflow_ui
        broken = {"nodes": [{"id": 1, "type": "MysteryNode", "widgets_values": ["x"]}],
                  "links": []}
        with self.assertRaises(workflow_ui.UIError):
            workflow_ui.to_api(broken, {})

    def test_combo_label_restored_to_option(self):
        """云端下拉框存的是「值 — 中文说明」，服务端只认枚举值。"""
        from app import workflow_ui
        ui = {"nodes": [
            {"id": 95, "type": "MiniMaxH3AudioConditioningT8",
             "inputs": [{"widget": {"name": "task_type"}, "name": "task_type", "type": "COMBO"},
                        {"widget": {"name": "preset_prompt"}, "name": "preset_prompt",
                         "type": "COMBO"}],
             "widgets_values": ["Ref2VA — 参考生音视频", "Normal - Describe"]},
        ], "links": []}
        graph, _ = workflow_ui.to_api(ui, {})
        self.assertEqual(graph["95"]["inputs"]["task_type"], "Ref2VA")
        self.assertEqual(graph["95"]["inputs"]["preset_prompt"], "Normal - Describe",
                         "英文选项本身带连字符，不能被切开")

    def test_ksampler_widgets_align_with_or_without_control_slot(self):
        """KSampler 控件对齐：老导出带 `randomize`，新导出不带，两种都必须对。

        现场（2026-11-22 用户导入 MOSS API 图后跑挂）：老前端在 seed 后面多存一个
        control_after_generate，新前端（1.16+）不存了，而 `input_order` / 节点自带
        widget 名仍然声明着它。以前无条件跳两格，遇到新导出就整体左移一位：
        `steps=2.5、cfg="er_sde"、sampler_name="simple"、scheduler=1`，ComfyUI 回
        一串「Value not in list」，看着像模型文件不认，其实是控件错位。
        """
        from app import workflow_ui

        def ui(values, with_control_input=True):
            inputs = [{"widget": {"name": n}, "name": n, "type": t}
                      for n, t in (("seed", "INT"), ("steps", "INT"), ("cfg", "FLOAT"),
                                   ("sampler_name", "COMBO"), ("scheduler", "COMBO"),
                                   ("denoise", "FLOAT"))]
            if with_control_input:
                inputs.insert(1, {"widget": {"name": "control_after_generate"},
                                  "name": "control_after_generate", "type": "COMBO"})
            return {"nodes": [{"id": 9, "type": "KSampler", "inputs": inputs,
                               "widgets_values": values}], "links": []}

        want = {"seed": 1024, "steps": 25, "cfg": 2.5, "sampler_name": "er_sde",
                "scheduler": "simple", "denoise": 1.0}
        # 新导出：没有 control 那一格
        graph, _ = workflow_ui.to_api(
            ui([1024, 25, 2.5, "er_sde", "simple", 1.0]), {})
        self.assertEqual(graph["9"]["inputs"], want, "新导出的控件被整体左移了")
        # 老导出：seed 后面跟 "randomize"，跳过它
        graph, _ = workflow_ui.to_api(
            ui([1024, "randomize", 25, 2.5, "er_sde", "simple", 1.0]), {})
        self.assertEqual(graph["9"]["inputs"], want, "老导出的 control 值没被跳过")

    def test_numeric_widget_with_text_raises_instead_of_shipping(self):
        """数值控件拿到文本 = 控件错位：导入时就报错，别等到 ComfyUI 一串 value not in list。"""
        from app import workflow_ui
        ui = {"nodes": [{"id": 9, "type": "KSampler",
                         "inputs": [{"widget": {"name": n}, "name": n, "type": t}
                                    for n, t in (("seed", "INT"), ("steps", "INT"),
                                                 ("cfg", "FLOAT"), ("sampler_name", "COMBO"),
                                                 ("scheduler", "COMBO"), ("denoise", "FLOAT"))],
                         "widgets_values": [1024, 25, "er_sde", "simple", 1.0, 1.0]}],
              "links": []}
        with self.assertRaises(workflow_ui.UIError) as ctx:
            workflow_ui.to_api(ui, {})
        self.assertIn("cfg=", str(ctx.exception))
        self.assertIn("API Format", str(ctx.exception))

    def test_set_node_passes_through_to_upstream(self):
        """下游直连 SetNode（不是 GetNode）时，要还原成它的上游，不能留悬空连线。"""
        from app import workflow_ui
        ui = {"nodes": [
            {"id": 129, "type": "RandomExecutionNode", "widgets_values": []},
            {"id": 131, "type": "SetNode", "widgets_values": ["*"],
             "inputs": [{"name": "*", "type": "*", "link": 107}]},
            {"id": 130, "type": "Load3D", "widgets_values": ["none"],
             "inputs": [{"widget": {"name": "model_file"}, "name": "model_file",
                         "type": "COMBO", "link": 106}]},
        ], "links": [[107, 129, 0, 131, 0, "*"], [106, 131, 0, 130, 0, "COMBO"]]}
        graph, _ = workflow_ui.to_api(ui, {})
        self.assertEqual(graph["130"]["inputs"]["model_file"], ["129", 0])
        self.assertNotIn("131", graph, "SetNode 本身不执行")

    def test_prune_to_product_output(self):
        """只留能到产物节点的子图：演示支线不该拖垮整单。"""
        from app import workflow_ui
        graph = {
            "58": {"class_type": "LoadImage", "inputs": {"image": "a.jpg"}},
            "21": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["58", 0]}},
            "130": {"class_type": "Load3D", "inputs": {"model_file": "x.glb"}},
            "136": {"class_type": "SaveImage", "inputs": {"images": ["130", 0]}},
        }
        kept, dropped = workflow_ui.prune_to(graph, ["21"])
        self.assertEqual(sorted(kept), ["21", "58"])
        self.assertEqual(dropped, ["130", "136"])
        same, none = workflow_ui.prune_to(graph, ["404"])
        self.assertEqual(len(same), 4, "产物节点不在图里时不要乱剪")
        self.assertEqual(none, [])


class ApiFormatWidgetGuardTests(unittest.TestCase):
    """已是 API 格式的工作流也要过控件体检：错位值不能一路走到 ComfyUI。"""

    def _sampler(self, **overrides):
        inputs = {"seed": 1024, "steps": 25, "cfg": 2.5, "sampler_name": "er_sde",
                  "scheduler": "simple", "denoise": 1.0}
        inputs.update(overrides)
        return {"4": {"class_type": "KSampler", "inputs": inputs}}

    def test_shifted_api_workflow_rejected_at_parse(self):
        """现场那套错位值（cfg 拿到采样器名、scheduler 拿到 1）在导入期就拦下。"""
        from app import workflow_import

        broken = self._sampler(steps=2.5, cfg="er_sde", sampler_name="simple", scheduler=1)
        with self.assertRaises(workflow_import.ImportFailure) as ctx:
            workflow_import.parse_document(broken)
        text = str(ctx.exception)
        self.assertIn("控件值错位", text)
        self.assertIn("节点 4", text)
        self.assertIn("cfg=", text)
        self.assertIn("scheduler=", text)
        self.assertIn("API Format", text)

    def test_valid_api_workflow_passes_through(self):
        """正常 API 图原样返回，不误伤（采样器名单不写死，换采样器照样过）。"""
        from app import workflow_import

        ok = self._sampler(sampler_name="dpmpp_2m_sde", scheduler="karras")
        graph, notes = workflow_import.parse_document(ok)
        self.assertIs(graph, ok)
        self.assertEqual(notes, [])

    def test_links_and_none_not_flagged(self):
        """连线（list）与 None 不是错位：自定义节点可能把控件接到上游或留空。"""
        from app import workflow_import

        ok = self._sampler(cfg=["7", 0], scheduler=None, sampler_name=["8", 0])
        graph, _ = workflow_import.parse_document(ok)
        self.assertEqual(graph["4"]["inputs"]["cfg"], ["7", 0])

    def test_extra_sampler_keys_ignored(self):
        """只认同时带 sampler_name + scheduler 的采样器族，其他同名输入不误伤。"""
        from app import workflow_ui

        workflow_ui.check_api_widgets({"1": {"class_type": "Mystery", "inputs": {"cfg": "x"}}})


class RequiredInputFillTests(unittest.TestCase):
    """节点版本长出新必填控件：旧图里没有这个键，提交前按声明默认值补齐。

    现场：`MiniMaxH3ReferenceToVideo` 后来加了 `ref_image_size`，在那之前导出/保存
    的工作流 JSON 里根本没有它，一提交就是整图校验失败「Required input is missing」。
    """

    INFO = {
        "MiniMaxH3ReferenceToVideo": {"input": {
            "required": {
                "clip": ["CLIP", {}],
                "prompt": ["STRING", {}],
                "width": ["INT", {"default": 1344, "min": 32}],
                "height": ["INT", {"default": 768, "min": 32}],
                "length": ["INT", {"default": 124}],
                "ref_image_size": ["COMBO", {"options": ["match", "max"],
                                             "default": "match"}],
                # 老式枚举声明（候选直接放在第 0 位）
                "image": [["a.png", "b.png"], {"default": "a.png"}],
            },
            "optional": {"vae": ["VAE", {}]},
        }},
    }

    def test_fills_only_missing_required_with_default(self):
        from app import comfy

        wf = {"136": {"class_type": "MiniMaxH3ReferenceToVideo",
                      "inputs": {"prompt": "hi", "width": 768, "height": 1344}}}
        filled = comfy.fill_required_defaults(wf, self.INFO)
        self.assertEqual({row["input"]: row["value"] for row in filled},
                         {"length": 124, "ref_image_size": "match", "image": "a.png"})
        inputs = wf["136"]["inputs"]
        # 用户填过的值一个不动：宽度还是 768，不是声明默认值 1344
        self.assertEqual(inputs["width"], 768)
        self.assertEqual(inputs["ref_image_size"], "match")

    def test_model_and_link_inputs_untouched(self):
        """没有默认值的（模型类）不补：补不了就别猜，让 ComfyUI 自己报。"""
        from app import comfy

        wf = {"136": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {}}}
        filled = comfy.fill_required_defaults(wf, self.INFO)
        names = {row["input"] for row in filled}
        self.assertNotIn("clip", names)
        self.assertNotIn("vae", names, "可选输入不该被补")
        self.assertNotIn("clip", wf["136"]["inputs"])

    def test_idempotent_and_unknown_class(self):
        from app import comfy

        wf = {"136": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {}},
              "9": {"class_type": "NotInstalled", "inputs": {}}}
        self.assertTrue(comfy.fill_required_defaults(wf, self.INFO))
        self.assertEqual(comfy.fill_required_defaults(wf, self.INFO), [], "补齐后应无事可做")
        self.assertEqual(wf["9"]["inputs"], {}, "不认识的节点类不碰")

    def test_offline_is_not_fatal(self):
        """查不到节点表就跳过：不能因为问不到 schema 让整单生成失败。"""
        from app import comfy

        with mock.patch.object(comfy, "cached_info", return_value={}), \
                mock.patch.object(comfy, "object_info", side_effect=comfy.ComfyError("offline")):
            wf = {"136": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {}}}
            self.assertEqual(comfy.fill_required_defaults(wf), [])
            self.assertEqual(wf["136"]["inputs"], {})


class ExternalRefAdoptTests(unittest.TestCase):
    """库外绝对路径（桌面/剪贴板）要先收编进 assets/input，再交给执行链路。"""

    def setUp(self):
        from app import config, media
        self.media = media
        self.config = config
        self.outside = Path(TEMP_ROOT) / "outside"
        self.outside.mkdir(parents=True, exist_ok=True)
        self.source = self.outside / "jiujianxian.jpg"
        self.source.write_bytes(b"\xff\xd8\xff\xd9")

    def test_adopt_copies_into_input_library(self):
        url = self.media.adopt_file(str(self.source))
        self.assertTrue(url.startswith("/assets/input/adopt_"), url)
        copied = self.media.resolve_local_media(url)
        self.assertIsNotNone(copied, "收编后必须能在库内解析到")
        self.assertEqual(copied.read_bytes(), self.source.read_bytes())

    def test_adopt_keeps_known_refs_and_remote_urls(self):
        self.assertEqual(self.media.adopt_file("https://x.test/a.jpg"), "https://x.test/a.jpg")
        self.assertEqual(self.media.adopt_file(""), "")
        self.assertEqual(self.media.adopt_file("/assets/input/missing.jpg"), "/assets/input/missing.jpg")

    def test_submit_payload_refs_are_rewritten(self):
        from app import gen_api
        payload = gen_api._adopt_refs({"refs": {"images": [str(self.source)], "audios": [],
                                                "videos": [{"url": str(self.source)}]}})
        images = payload["refs"]["images"]
        self.assertTrue(images[0].startswith("/assets/input/"), images)
        self.assertTrue(payload["refs"]["videos"][0]["url"].startswith("/assets/input/"))

    def test_heal_degraded_flips_old_succeeded(self):
        from app import tasks
        stale = {"id": "task_old", "status": "succeeded", "result": {
            "degraded": True, "degraded_reason": "余额不足", "outputs": ["/assets/output/a.mp4"]},
            "events": []}
        with mock.patch.object(tasks, "_persist"):
            fixed = tasks._heal_degraded(stale)
        self.assertEqual(fixed["status"], "failed", "旧的兜底任务不能还显示成功")
        self.assertIn("余额不足", fixed["error"])
        self.assertEqual(fixed["result"]["outputs"], ["/assets/output/a.mp4"], "产物要留着")
        self.assertTrue(any("改判失败" in str(ev.get("note")) for ev in fixed["events"]))

    def test_heal_degraded_ignores_real_success(self):
        from app import tasks
        ok = {"id": "task_ok", "status": "succeeded", "result": {"outputs": ["/assets/output/b.mp4"]}}
        self.assertEqual(tasks._heal_degraded(dict(ok))["status"], "succeeded")


class Qwen21Native2KTests(unittest.TestCase):
    """Qwen2.1 必须能原生出 2K，不能被数据层的上限裁回 1K。

    ComfyUI 的 ResolutionSelector 收 0.1–16MP，工作流契约 def.max 也是 16；
    目录里若把上限写小，2K 档会被标成 over_cap（旧版直接裁掉），推荐档也会漂移
    ——那是数据错误，不是模型能力不足（2026-11-23）。
    """

    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads(
            (ROOT / "workflows" / "_spec" / "builtin_apps.json").read_text(encoding="utf-8"))
        from app import gen_api, gen_resolutions
        cls.gr = gen_resolutions
        cls.gen_api = gen_api

    @staticmethod
    def _find(hay, app_id):
        if isinstance(hay, dict):
            if hay.get("id") == app_id:
                return hay
            for value in hay.values():
                found = Qwen21Native2KTests._find(value, app_id)
                if found:
                    return found
        elif isinstance(hay, list):
            for value in hay:
                found = Qwen21Native2KTests._find(value, app_id)
                if found:
                    return found
        return None

    def test_catalog_ceiling_covers_native_2k(self):
        for app_id in ("builtin/qwen21-turbo-t2i", "builtin/qwen21-turbo-edit"):
            row = self._find(self.catalog, app_id)
            self.assertIsNotNone(row, app_id)
            ceiling = float(row["params"]["megapixels"]["max"])
            # 2048×2048 = 4.19MP（1e6 口径），写 4.0 仍会被 _narrow 裁掉
            self.assertGreaterEqual(ceiling, 4.2, app_id)

    def test_t2i_lists_all_three_tiers(self):
        """图片生成默认列全 1K / 2K / 4K（2026-11-23 用户口径）。

        Qwen 原生 2K，4K 会掉提示词遵循 —— 但不再因此把 4K 藏起来：所有图片
        生成入口统一列三档，超限的档只用 over_cap 标注代价，让应用页、画布、
        自定义宽高三处说法一致。
        """
        row = self._find(self.catalog, "builtin/qwen21-turbo-t2i")
        entries = self.gen_api._spec_entries(row["workflow"])
        self.assertIsNotNone(entries, "工作流契约不该缺失")
        params = self.gr._merge_params(
            self.gr.params_from_entries(entries), row.get("params") or {})
        rows = self.gr.rows_of("image", row["workflow"], params)
        values = [item["value"] for item in rows]
        self.assertIn("2048x2048", values)
        self.assertEqual(sum(1 for item in rows if item["tier"] == "2K"), 7)
        four = [item for item in rows if item["tier"] == "4K"]
        self.assertEqual(len(four), 7, "图片默认列出全部 4K 档，不再按目录上限删除")
        self.assertTrue(all(item.get("over_cap") for item in four),
                        "超出模型声明能力的 4K 要带 over_cap 提示")
        native_2k = [item for item in rows
                     if item["tier"] == "2K" and item["aspect_value"] == "16:9"]
        self.assertFalse(any(item.get("over_cap") for item in native_2k),
                         "原生 2K 档不该被标成超限")

    def test_2k_expands_to_contract_vars(self):
        row = self._find(self.catalog, "builtin/qwen21-turbo-t2i")
        entries = self.gen_api._spec_entries(row["workflow"])
        model = {**row, "provider": "comfy-local"}
        out = self.gr.expand(model, {"resolution": "2048x2048"}, entries)
        self.assertEqual(out, {"aspect_ratio": "1:1 (Square)", "megapixels": 4.0})
        out = self.gr.expand(model, {"resolution": "2048x1152"}, entries)
        self.assertEqual(out, {"aspect_ratio": "16:9 (Widescreen)", "megapixels": 2.25})


class CustomSizeTests(unittest.TestCase):
    """自定义宽高：档位之外原样提交 WxH，不被目录 max 静默夹小。

    2026-11-23 现场：应用页/画布填 3840×2160，落地却是 megapixels=4.2
    （约 2752×1536），任务还报成功——用户以为出了 4K，其实被悄悄缩了。
    目录 max 只该裁「档位下拉」，不该改手填值。
    """

    def setUp(self):
        from app import gen_api, gen_resolutions, workflow_spec
        self.gr = gen_resolutions
        self.gen_api = gen_api
        self.model = {"id": "builtin/qwen21-turbo-t2i", "label": "Q21",
                      "provider": "comfy-local", "workflow": "canvas/IMG-Qwen21Turbo-t2i.json",
                      "params": {"megapixels": {"min": 0.16, "max": 4.2}}}
        self.entries = gen_api._spec_entries(self.model["workflow"])

    def test_manual_size_not_clamped_to_catalog_max(self):
        out = self.gr.expand(self.model, {"resolution": "3840x2160"}, self.entries)
        self.assertEqual(out["megapixels"], 7.9102,
                         "手填 4K 被夹回目录 max，等于填了没用")
        self.assertEqual(out["aspect_ratio"], "16:9 (Widescreen)")
        out = self.gr.expand(self.model, {"resolution": "4096x4096"}, self.entries)
        self.assertEqual(out["megapixels"], 16.0)

    def test_preset_tier_still_exact(self):
        """档位走 submit_mp，不反算也不受上面放开的影响。"""
        out = self.gr.expand(self.model, {"resolution": "2048x2048"}, self.entries)
        self.assertEqual(out["megapixels"], 4.0)

    def test_contract_allows_up_to_comfy_ceiling(self):
        from app.workflow_vars import coerce
        from app import workflow_spec
        spec = workflow_spec.load(self.model["workflow"])
        decl = spec["entries"]["megapixels"]["def"]
        self.assertEqual(float(decl["max"]), 16.0,
                         "契约 max=4 会让画布路径拒掉手填 4K")
        self.assertEqual(coerce(dict(decl), 7.9102), 7.9102)
        with self.assertRaises(Exception):
            coerce(dict(decl), 16.5)   # 超过 ComfyUI ResolutionSelector 上限仍拒

    def test_both_frontends_offer_custom_size(self):
        app_js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
        canvas_js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
        for token in ("customSizeHtml", "data-gp-custom-apply", "applyCustomSize"):
            self.assertIn(token, app_js, "应用页缺自定义宽高 " + token)
        for token in ("data-cp-custom-toggle", "data-cp-custom-apply", "data-cp-cw"):
            self.assertIn(token, canvas_js, "画布缺自定义宽高 " + token)
        # 自定义走 resolution=WxH 的同一条提交链路，不开新的参数名
        self.assertIn("setResolution(w + 'x' + h)", app_js)
        self.assertIn("applyParam(node, 'resolution', w + 'x' + h", canvas_js)


class SizePresetNarrowTests(Base):
    """档位按模板能力裁剪 + 按工作流定制。

    全局表只该是「兜底口径」：契约只认三种比例、清晰度上限 2MP、网格倍数 16 的模板，
    面板上就不该摆出全套 18 档——选到不支持的值要等提交才报错，等于面板在骗人。
    """

    H3_ASPECTS = ["16:9 (Widescreen)", "9:16 (Portrait Widescreen)", "1:1 (Square)",
                  "4:3 (Standard)", "3:4 (Portrait Standard)", "21:9 (Ultrawide)",
                  "2:3 (Portrait Photo)", "3:2 (Photo)"]

    def setUp(self):
        super().setUp()
        from app import config, gen_resolutions
        self.config = config
        self.gr = gen_resolutions
        self.total_video = len(gen_resolutions.presets("video"))
        self.total_image = len(gen_resolutions.presets("image"))

    def test_narrow_keeps_only_declared_aspects(self):
        params = {"aspect_ratio": {"options": self.H3_ASPECTS[:3]}}
        rows = self.gr.rows_of("video", "", params)
        self.assertEqual(len(rows), 9, "三种比例 × 三档清晰度")
        self.assertEqual(sorted({row["aspect_value"] for row in rows}),
                         ["16:9", "1:1", "9:16"])
        # 分组与 options 同源：不裁 groups 就会出现「清晰度里点得到、下拉里没有」
        groups = self.gr.group_aspects("video", rows)
        values = {row["value"] for row in rows}
        self.assertEqual([g["value"] for g in groups], ["16:9", "9:16", "1:1"])
        self.assertTrue(all(tier["value"] in values
                            for group in groups for tier in group["tiers"]))

    def test_image_keeps_all_tiers_but_flags_over_cap(self):
        params = {"megapixels": {"min": 0.1, "max": 4.0},
                  "aspect_ratio": {"options": ["1:1 (Square)"]}}
        rows = self.gr.rows_of("image", "", params)
        self.assertEqual([row["value"] for row in rows],
                         ["1024x1024", "2048x2048", "4096x4096"],
                         "图片不删档：1K / 2K / 4K 三档都要在")
        over = {row["value"]: bool(row.get("over_cap")) for row in rows}
        self.assertFalse(over["1024x1024"])
        # 2K 1:1 = 4.19MP / 4K = 16.8MP，超出 4MP 声明 → 只标注，不删除
        self.assertTrue(over["2048x2048"] and over["4096x4096"])
        # 视频侧 0.7/1.0/1.5 全在范围内，一档不裁
        self.assertEqual(len(self.gr.rows_of("video", "", params)), 3)

    def test_image_pixel_bounds_only_flag_not_drop(self):
        params = {"width": {"min": 64, "max": 1024},
                  "height": {"min": 64, "max": 1024}}
        rows = self.gr.rows_of("image", "", params)
        self.assertEqual(len(rows), 21, "图片七个比例 × 三档全部保留")
        for row in rows:
            long_edge = max(int(x) for x in row["value"].split("x"))
            self.assertEqual(bool(row.get("over_cap")), long_edge > 1024, row["value"])

    def test_image_manual_size_ignores_narrow_catalog_bounds(self):
        """图片手填宽高只受全局 64–4096 约束，不再被目录窄上限拒单。

        2026-11-23 用户口径：所有图片生成默认支持 1K / 2K / 4K + 自定义，四个
        入口说法必须一致。MOSS 目录曾写 512–2048，结果界面能选 4K、提交却 400
        ——「选了没用」比不给按钮更糟。现在图片统一走 64–4096；视频仍按模板声明
        范围校验（H3 这类模板的清晰度上限是硬约束）。
        """
        model = {"id": "builtin/moss-t2i", "label": "MOSS",
                 "provider": "comfy-local",
                 "workflow": "canvas/IMG-Moss-t2i.json",
                 "params": {"width": {"min": 512, "max": 2048},
                            "height": {"min": 512, "max": 2048}}}
        # node_patch：没有契约的老模板路径（entries=None），4K 原样写进节点
        self.assertEqual(self.gr.expand(model, {"resolution": "4096x2304"}, None),
                         {"8": {"width": 4096, "height": 2304}})
        # 全局 64–4096 仍是硬边界
        with self.assertRaises(self.gr.ResolutionError):
            self.gr.expand(model, {"resolution": "8192x2304"}, None)
        # vars：MOSS 真实契约（width/height 两个标准变量）同样放行 4K
        from app import gen_api
        entries = gen_api._spec_entries("canvas/IMG-Moss-t2i.json")
        self.assertEqual(self.gr.describe(model, entries)["mode"], "vars")
        self.assertEqual(self.gr.expand(model, {"resolution": "4096x2304"}, entries),
                         {"width": 4096, "height": 2304})
        # 视频仍按声明的窄边界拦（同一对宽高：图片放行，视频拒绝）
        with self.assertRaises(self.gr.ResolutionError):
            self.gr._check_pixel_bounds(4096, 2304, model["params"], "video")
        self.gr._check_pixel_bounds(4096, 2304, model["params"], "image")

    def test_shipped_image_options_land_exactly(self):
        """目录里摆出来的每个图片档位都必须原样落地（选了就是那个像素）。

        这条盯的是「面板写 1024×672、模板实际出 1024×680」那类对不上的账：
        底图节点的网格（Qwen 的 ResolutionSelector 是 32）与档位矩阵必须同一套
        对齐，展开后写进模板的宽高要逐像素等于用户点的那一项。
        """
        from app import gen_api
        rows = {row["id"]: row for row in gen_api.models()["models"]}
        checked = 0
        for model_id, workflow in (("builtin/moss-t2i", "canvas/IMG-Moss-t2i.json"),
                                   ("builtin/qwen21-turbo-t2i", "canvas/IMG-Qwen21Turbo-t2i.json")):
            model = rows[model_id]
            entries = gen_api._spec_entries(workflow)
            options = ((model.get("params") or {}).get("resolution") or {}).get("options") or []
            self.assertTrue(options, f"{model_id} 没摆分辨率档位")
            for opt in options:
                out = self.gr.expand(model, {"resolution": opt["value"]}, entries)
                for axis, want in (opt.get("vars") or {}).items():
                    if axis in ("width", "height"):
                        self.assertEqual(out.get(axis), want, f"{model_id} {opt['value']}")
                checked += 1
        self.assertGreaterEqual(checked, 20, "档位太少，裁剪写错了？")

    def test_narrow_falls_back_instead_of_emptying(self):
        """全都裁掉（比例写成 2.35:1 这种表里没有的）时退回未裁的列表。"""
        params = {"aspect_ratio": {"options": ["2.35:1"]}}
        rows = self.gr.rows_of("video", "", params)
        self.assertEqual(len(rows), self.total_video)
        # 没声明任何能力时不裁
        self.assertEqual(len(self.gr.rows_of("video", "", {})), self.total_video)
        self.assertEqual(len(self.gr.rows_of("image", "")), self.total_image)

    def _with_override(self, spec: dict):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        root = Path(tempfile.mkdtemp())
        (root / "_spec").mkdir()
        text = spec if isinstance(spec, str) else json.dumps(spec, ensure_ascii=False)
        (root / "_spec" / "presets.json").write_text(text, encoding="utf-8")
        patcher = mock.patch.object(self.config, "WORKFLOW_DIR", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        return root

    def test_override_is_per_workflow(self):
        self._with_override({"workflows": {"imported/wan.json": {
            "ratios": ["16:9"], "tiers": [0.5, 1.0], "multiple": 16}}})
        rows = self.gr.rows_of("video", "imported/wan.json", {})
        # tiers 是「这个模板能跑哪几档」，不是从全局三档里筛：0.5 是新加的一档；
        # 网格 16 的落地像素也和 32 不同（1.0MP 的 16:9 是 1360×768，不是 1376×768）
        self.assertEqual([row["value"] for row in rows], ["960x544", "1360x768"])
        self.assertEqual([row["mp"] for row in rows], [0.5, 1.0])
        # 没写进定制表的模板照旧走全局表
        self.assertEqual(len(self.gr.rows_of("video", "imported/other.json", {})),
                         self.total_video)

    def test_override_multiple_changes_grid(self):
        self._with_override({"workflows": {"imported/wan.json": {
            "ratios": ["16:9"], "tiers": [1.0], "multiple": 16}}})
        rows = self.gr.rows_of("video", "imported/wan.json", {})
        self.assertEqual([row["value"] for row in rows], ["1360x768"])
        from app import gen_presets
        self.assertEqual(gen_presets.selector_size(16, 9, 1.0, 16), (1360, 768))

    def test_override_sizes_whitelist(self):
        self._with_override({"workflows": {"imported/x.json": {"sizes": ["1376x768"]}}})
        self.assertEqual([row["value"] for row in self.gr.rows_of("video", "imported/x.json", {})],
                         ["1376x768"])

    def test_broken_override_file_ignored(self):
        """定制表写坏不该让目录 500：当作没有定制，走全局表。"""
        self._with_override("{ 这不是 json")
        self.assertEqual(len(self.gr.rows_of("video", "imported/wan.json", {})),
                         self.total_video)

    def test_expand_normalizes_aspect_to_declared_wording(self):
        """模板只写 `16:9` 时，别把 H3 的 `16:9 (Widescreen)` 原样提交进去。"""
        entries = {"aspect_ratio": {"def": {"options": ["16:9", "9:16"]}},
                   "megapixels": {"def": {"min": 0.3, "max": 2.0}}}
        model = {"id": "custom/wan", "label": "Wan", "provider": "comfy-local",
                 "output_kind": "video", "workflow": "imported/wan.json", "params": {}}
        got = self.gr.expand(model, {"resolution": "1376x768"}, entries)
        self.assertEqual(got["aspect_ratio"], "16:9")
        self.assertEqual(got["megapixels"], 1.0, "档位 mp 原样带过去，不反算")

    def test_expand_keeps_enum_for_h3(self):
        """H3 的枚举本身就带括号，声明里有它就逐字保留。"""
        entries = {"aspect_ratio": {"def": {"options": self.H3_ASPECTS}},
                   "megapixels": {"def": {"min": 0.1, "max": 4.0}}}
        model = {"id": "custom/h3", "label": "H3", "provider": "h3",
                 "output_kind": "video", "workflow": "", "params": {}}
        got = self.gr.expand(model, {"resolution": "1568x672"}, entries)
        self.assertEqual(got["aspect_ratio"], "21:9 (Ultrawide)")
        self.assertEqual(got["megapixels"], 1.0)


class WorkflowSeedTests(unittest.TestCase):
    """冻结版的工作流落点：内置随包刷新，用户目录只增不改。

    这条规则的本质是「用户的数据不能因为升级而消失」，所以断言都围绕
    「第二次同步之后，属于用户的那部分还在不在」——打包后 ROOT 是安装目录，
    覆盖安装会整棵换成新的，任何写在那里的东西都留不下。
    """

    def setUp(self):
        from app import workflow_seed
        self.seed = workflow_seed
        self.root = Path(tempfile.mkdtemp(prefix="seed_src_"))
        self.home = Path(tempfile.mkdtemp(prefix="seed_home_"))
        src = self.root / "workflows"
        (src / "_spec").mkdir(parents=True)
        (src / "canvas").mkdir()
        (src / "imported").mkdir()
        (src / "_spec" / "builtin_apps.json").write_text('{"v": 1}', encoding="utf-8")
        (src / "canvas" / "a.json").write_text('{"wf": 1}', encoding="utf-8")
        (src / "imported" / "mine.json").write_text('{"user": 1}', encoding="utf-8")
        self.src = src

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.home, ignore_errors=True)

    def test_source_mode_keeps_repo_path(self):
        got = self.seed.resolve(self.root, self.home, False)
        self.assertEqual(got, self.src)
        self.assertFalse((self.home / "workflows").exists(), "源码模式不该往数据根写东西")

    def test_frozen_layout_seeds_internal_and_adopts_user(self):
        got = self.seed.resolve(self.root, self.home, True)
        self.assertEqual(got, self.home / "workflows")
        self.assertTrue((got / "_spec" / "builtin_apps.json").is_file(), "内置契约要铺过来")
        self.assertTrue((got / "canvas" / "a.json").is_file(), "内置模板要铺过来")
        self.assertTrue((got / "imported" / "mine.json").is_file(),
                        "老安装目录里残留的用户模板要捞过来")
        self.assertTrue((self.home / self.seed.MARKER).is_file(), "指纹要落盘，否则每次启动都重铺")

    def test_upgrade_refreshes_builtin_but_never_touches_user_files(self):
        got = self.seed.resolve(self.root, self.home, True)
        # 用户侧：一个自己写的参数目录 + 之后导入的模板
        (got / "_spec" / "custom_params.json").write_text('{"my": 1}', encoding="utf-8")
        (got / "imported" / "later.json").write_text('{"user": 2}', encoding="utf-8")

        # 升级：安装目录里的内置文件换了内容，还多了一条模板
        (self.src / "_spec" / "builtin_apps.json").write_text('{"v": 2}', encoding="utf-8")
        (self.src / "canvas" / "new.json").write_text('{"wf": 2}', encoding="utf-8")

        self.seed.resolve(self.root, self.home, True)
        self.assertEqual(json.loads((got / "_spec" / "builtin_apps.json")
                                    .read_text(encoding="utf-8")), {"v": 2}, "内置要跟着升级")
        self.assertTrue((got / "canvas" / "new.json").is_file(), "新增的内置模板要出现")
        self.assertTrue((got / "_spec" / "custom_params.json").is_file(),
                        "用户自定义参数不能被升级抹掉")
        self.assertTrue((got / "imported" / "later.json").is_file(), "用户导入的模板不能丢")

    def test_fingerprint_match_skips_reseeding(self):
        self.seed.resolve(self.root, self.home, True)
        marker = self.home / self.seed.MARKER
        before = marker.stat().st_mtime_ns
        self.seed.resolve(self.root, self.home, True)
        self.assertEqual(marker.stat().st_mtime_ns, before, "没有变化就不该重写指纹/重铺文件")

    def test_unwritable_home_falls_back_to_install_dir(self):
        blocked = self.home / "not-a-dir"
        blocked.write_text("x", encoding="utf-8")
        got = self.seed.resolve(self.root, blocked, True)
        self.assertEqual(got, self.src, "数据根不可写时退回安装目录：能用优先于正确")

    def _ship_fixture(self, entries: list[dict]) -> None:
        """把清单换成给定内容（模板文件由各用例自己造）。"""
        (self.src / "_spec" / "builtin_apps.json").write_text(
            json.dumps({"apps": entries}, ensure_ascii=False), encoding="utf-8")

    def test_only_shipped_templates_are_seeded(self):
        """ship=false 的模板不进安装包：用户看到的每条都得点开就能跑。"""
        (self.src / "canvas" / "b.json").write_text('{"wf": 2}', encoding="utf-8")
        (self.src / "canvas" / "b.config.json").write_text('{"v": 1}', encoding="utf-8")
        self._ship_fixture([
            {"id": "builtin/a", "workflow": "canvas/a.json", "ship": True},
            {"id": "builtin/b", "workflow": "canvas/b.json", "ship": False},
        ])
        got = self.seed.resolve(self.root, self.home, True)
        self.assertTrue((got / "canvas" / "a.json").is_file())
        self.assertFalse((got / "canvas" / "b.json").exists(),
                         "没标 ship 的模板不能铺给用户")
        self.assertFalse((got / "canvas" / "b.config.json").exists(),
                         "契约要跟着模板一起筛，否则留下没有模板的孤立契约")

    def test_missing_ship_field_keeps_old_full_seed(self):
        """老格式清单（没有 ship 字段）按整目录铺：读不出标记不该让模板全消失。"""
        (self.src / "canvas" / "b.json").write_text('{"wf": 2}', encoding="utf-8")
        self._ship_fixture([{"id": "builtin/a", "workflow": "canvas/a.json"}])
        got = self.seed.resolve(self.root, self.home, True)
        self.assertTrue((got / "canvas" / "a.json").is_file())
        self.assertTrue((got / "canvas" / "b.json").is_file(), "老清单整目录铺")

    def test_broken_spec_falls_back_to_full_seed(self):
        """清单损坏时同样整铺：一次读文件失败不该演变成「应用库空了」。"""
        (self.src / "canvas" / "b.json").write_text('{"wf": 2}', encoding="utf-8")
        (self.src / "_spec" / "builtin_apps.json").write_text("{not json", encoding="utf-8")
        got = self.seed.resolve(self.root, self.home, True)
        self.assertTrue((got / "canvas" / "a.json").is_file())
        self.assertTrue((got / "canvas" / "b.json").is_file())


class DefaultTemplateShipTests(unittest.TestCase):
    """默认模板 = 安装包只带的那批。两个方向都要锁：

    - 该发的：清单 → 模板 → 契约 → git 四者齐全（少一样，装完就少一个玩法）
    - 不该发的：打包收集函数不能按目录收（`_internal` 是用户能翻的目录）
    """

    @classmethod
    def setUpClass(cls):
        from app import workflow_seed

        cls.seed = workflow_seed
        cls.root = Path(__file__).resolve().parents[1]
        raw = json.loads((cls.root / "workflows/_spec/builtin_apps.json")
                         .read_text(encoding="utf-8"))
        cls.apps = raw.get("apps") or []

    def _files_of(self, row: dict) -> tuple[str, str]:
        rel = str(row.get("workflow") or "").replace("\\", "/")
        return rel, rel[:-5] + ".config.json"

    def test_shipped_entries_have_template_and_contract(self):
        """清单里标了 ship 的，模板与同名契约都得在仓库里。"""
        shipped = [row for row in self.apps if row.get("ship")]
        self.assertTrue(shipped, "至少要留一条默认模板，否则装完应用库是空的")
        for row in shipped:
            for rel in self._files_of(row):
                self.assertTrue((self.root / "workflows" / rel).is_file(),
                                f"{row.get('id')} 缺 {rel}")

    def test_shipped_templates_are_tracked_by_git(self):
        """默认模板必须进 git。

        真实事故：5 个 Qwen21 模板（正是现在要当默认的那批）全是 untracked ——
        作者本地跑得好好的，clone 下来仓库里没有它们，装完应用库只剩 H3 那批
        需要私有节点的模板。
        """
        try:
            # -z：中文模板名（H3-01_大闹天宫…）不带 -z 时会被转义成 \345\244…，
            # 断言就永远对不上，而文件其实好好地在仓库里。
            out = subprocess.run(["git", "ls-files", "-z", "workflows/canvas"],
                                 cwd=str(self.root), capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            self.skipTest("没有 git 环境")
        if out.returncode != 0:
            self.skipTest("不是 git 仓库")
        tracked = {name[len("workflows/"):] for name in out.stdout.split("\0") if name}
        for row in self.apps:
            if not row.get("ship"):
                continue
            for rel in self._files_of(row):
                self.assertIn(rel, tracked, f"{row.get('id')} 的 {rel} 没进 git，开源后装不出来")

    def test_package_collects_only_shipped_templates(self):
        """打包收集的文件正好是 ship=true 那批，不多不少。"""
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "build_backend", self.root / "desktop/scripts/build_backend.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        got = {p.name for p in mod.shipped_canvas()}
        want: set[str] = set()
        for row in self.apps:
            if row.get("ship"):
                want.update(name.rsplit("/", 1)[-1] for name in self._files_of(row))
        self.assertEqual(got, want, "打包收的模板要和 ship 标记一致")
        self.assertFalse(any("canvas" in name for name, _ in mod.DATA_DIRS),
                         "DATA_DIRS 不能整目录带 canvas，否则私有模板会一起进安装包")

    def test_release_gate_selfcheck_keeps_repo_clean(self):
        """`release_check --full` 不能往仓库根写东西。

        真实事故：冻结后端自检原本把 `SIMPLE_HOME` 指到仓库根，跑一次 `--full` 就在
        根目录留下 `.workflow-seed.json` 和工作流副本 —— 紧接着 `open_source_check`
        判「根目录多了文件」，门禁把自己的另一道门禁打红。现在自检走临时数据根，
        顺带把「空数据根能不能自举」变成每次发布都验一遍的事。
        """
        import importlib.util

        exe = self.root / "desktop/src-tauri/resources/backend/yunhai-canvas-backend.exe"
        if not exe.is_file():
            self.skipTest("没有冻结包（desktop/scripts/build_backend.py 还没跑）")
        spec = importlib.util.spec_from_file_location(
            "release_check", self.root / "scripts/release_check.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        marker = self.root / ".workflow-seed.json"
        before = marker.read_bytes() if marker.is_file() else None
        res = mod.check_backend(full=True)
        self.assertEqual(res["status"], mod.OK, res)
        want = sum(1 for row in self.apps if row.get("ship"))
        self.assertIn(f"空数据根铺出 {want} 个模板", res.get("detail") or "", res)
        after = marker.read_bytes() if marker.is_file() else None
        self.assertEqual(after, before, "自检往仓库根写了东西：.workflow-seed.json 变了")

    def test_unshipped_templates_are_not_seeded(self):
        """生产清单走一遍 seed：落盘的 canvas 文件正好是默认那批。"""
        import tempfile

        home = Path(tempfile.mkdtemp(prefix="ship_home_"))
        try:
            got = self.seed.resolve(self.root, home, True)
            seeded = {p.name for p in (got / "canvas").glob("*.json")}
        finally:
            shutil.rmtree(home, ignore_errors=True)
        want: set[str] = set()
        for row in self.apps:
            if row.get("ship"):
                want.update(name.rsplit("/", 1)[-1] for name in self._files_of(row))
        self.assertEqual(seeded, want, "落盘只该有默认模板")

    def test_check_ignores_unshipped_templates(self):
        """体检不该拿实验模板去核对节点。

        全扫时，clone 源码的人跑 `--check` 会看到一片「缺 MiniMaxH3* / H3Anchor*」——
        那些模板既不该用也不随安装包走，报出来只会让人以为环境坏了。
        """
        from app import depcheck

        names = {p.name for p in depcheck._workflow_files()}
        for row in self.apps:
            if row.get("ship"):
                continue
            self.assertNotIn(str(row["workflow"]).rsplit("/", 1)[-1], names,
                             f"{row.get('id')} 不随包，不该进节点核对")
        for row in self.apps:
            if row.get("ship"):
                self.assertIn(str(row["workflow"]).rsplit("/", 1)[-1], names,
                              "默认模板必须在核对范围内")

    def test_default_model_map_covers_shipped_placeholders(self):
        """随包默认表必须解掉所有默认模板的占位符。

        真实事故：安装版里没有 `.env`（那是「这台机器」的配置，不该随包发），于是
        每个占位符都没人解，用户第一次点生成就撞「占位符没有映射到真实文件名」，
        而且报错让他去改一个根本不存在的文件。默认表就是为这一步存在的。

        这里只拿默认表（不叠加本机 `.env`）：能解掉，才说明「装完不配也能跑」成立。
        """
        from app import workflow_models, workflows

        table = {name: item["file"] for name, item in workflow_models.defaults().items()
                 if item.get("file")}
        self.assertTrue(table, "默认表读不出来：workflows/_spec/model_map.default.json")
        missing: dict[str, list[str]] = {}
        for row in self.apps:
            if not row.get("ship"):
                continue
            data = workflows.load(str(row["workflow"]))
            left = workflow_models.unresolved(data, table)
            if left:
                missing[row["id"]] = left
        self.assertFalse(missing, f"默认表没覆盖到：{missing}")

    def test_default_model_map_covers_raw_canvas_files(self):
        """绕过本地化，直接对工作流文件里的占位符核默认表。

        上一条用例走 `workflows.load()`，那条路已经按本机 `.env` 把占位符换成了
        真实文件名 —— 本机配过映射时它永远是绿的，测不出「默认表漏配」。真实事故：
        2026-11 整合包发布时才发现 `model-weights-3`（5 个 `ship: true` 的 H3 模板
        都在用）、`model-unet-8` / `model-vae-6`（SeedVR2）根本没进默认表，安装版
        用户第一次点生成就撞「占位符没有映射」，而上一版用例全绿。

        这里只拿默认表、不叠加 `.env`，遍历 `workflows/canvas/` 全部模板（含
        `ship: false` 的 —— 整合包也发它们），等价于「装完不配能不能跑」。
        """
        from app import workflow_models

        table = {name: item["file"] for name, item in workflow_models.defaults().items()
                 if item.get("file")}
        self.assertTrue(table, "默认表读不出来：workflows/_spec/model_map.default.json")
        canvas = self.root / "workflows" / "canvas"
        files = sorted(p for p in canvas.glob("*.json") if not p.name.endswith(".config.json"))
        self.assertTrue(files, "workflows/canvas 下没有模板")
        missing: dict[str, list[str]] = {}
        for path in files:
            data = json.loads(path.read_text(encoding="utf-8"))
            left = workflow_models.unresolved(data, table)
            if left:
                missing[path.name] = left
        self.assertFalse(missing, f"默认表没覆盖到：{missing}")

    def test_default_model_map_values_are_public(self):
        """默认表里的值只能是模型文件名，不能带本机路径 / 私有项目名。

        这份文件会随安装包发出去：写进 `D:\\models\\...` 是泄露目录结构，写进
        作者的微调名是把私有资产公开。子目录（`Qwen\\xxx.safetensors`）是 ComfyUI
        自己的命名方式，允许。
        """
        from app import workflow_models

        private = re.compile(r"mad_bride|groom_red|current_bride|v73_U004A|koubo_v6|"
                             r"context_prev|wukong|ref1_scene|大闹天宫|疯新娘", re.I)
        for placeholder, item in workflow_models.defaults().items():
            value = item["file"]
            self.assertNotIn(":", value, f"{placeholder} 带盘符：{value}")
            self.assertFalse(value.startswith(("/", "\\")), f"{placeholder} 是绝对路径：{value}")
            self.assertIsNone(private.search(value), f"{placeholder} 指向私有素材：{value}")
            self.assertTrue(value.lower().endswith((".safetensors", ".ckpt", ".pt", ".pth",
                                                    ".bin", ".gguf", ".onnx")),
                            f"{placeholder} 不像模型文件：{value}")

    def test_shipped_templates_carry_no_private_samples(self):
        """默认模板里不能留作者的私有样图 / 音频 / 分镜。

        这些默认值会在用户没挂素材时被 `prune_defaults` 当成「模板自带素材」处理；
        就算被摘掉，名字本身也已经把项目资产写进了开源仓库（`F1_mad_bride (2).png`）。
        """
        private = re.compile(r"mad_bride|groom_red|current_bride|v73_U004A|koubo_v6|"
                             r"context_prev|wukong|ref1_scene|ref2_dragon|大闹天宫|赤龙", re.I)
        for row in self.apps:
            if not row.get("ship"):
                continue
            for rel in self._files_of(row):
                text = (self.root / "workflows" / rel).read_text(encoding="utf-8")
                hit = private.search(text)
                self.assertIsNone(hit, f"{rel} 里还有私有素材名：{hit.group(0) if hit else ''}")

    def test_context_video_not_in_video_bucket(self):
        """接续源不能算进「参考视频」的槽位顺序。

        真实错位：`context_video` 既是 videos 桶的单槽、又有自己的 `refs.context`，
        混在同一个顺序表里时，第 1 个参考视频会落到第 2 个槽（实测带槽名发
        `ref_video_1`、落点却是 `ref_videos.ref_video_1`）。它必须被排除，
        「参考视频 N」才和 `<Video N>` 对得上。
        """
        from app import workflow_spec

        spec = workflow_spec.load("canvas/WF-15-h3-anchor-continuation.json")
        order = workflow_spec.slot_order(spec["entries"], "videos")
        self.assertEqual(order, ["ref_video_1", "ref_video_2", "ref_video_3"])
        self.assertIn("context_video", spec["entries"], "接续源槽本身要在契约里")
        audios = workflow_spec.slot_order(spec["entries"], "audios")
        self.assertEqual(audios, ["ref_audio_1", "ref_audio_2", "ref_audio_3"])

    def test_env_file_points_to_data_root(self):
        """用户该改的那份 `.env` 在数据根，不在安装目录。

        安装版 `ROOT` 是 `_internal`（可能装在 Program Files，只读，升级还会整个换掉）。
        报错让人「去改 .env」却没说是哪一份，等于没说。
        """
        from app import config

        self.assertEqual(config.env_file(), Path(config.HOME_ROOT) / ".env")


class PreSubmitDiagnosisTests(unittest.TestCase):
    """没提交就失败时，要在任务上留一条「配置问题」诊断。

    真实体验：安装版缺映射时，失败面板只显示「排队 0s · 耗时 0s」加一句
    「这条执行链路没有留痕报文」——用户以为服务坏了，实际是 `.env` 没配。
    有了 `audit.diagnosis`，前端能直接说「这是配置问题、改完再点一次」。
    """

    TID = "task_preflight_probe"

    def setUp(self):
        from app import tasks as task_store

        self.tasks = task_store
        self.tasks.TASKS[self.TID] = {
            "id": self.TID, "task_id": self.TID, "type": "comfy", "status": "queued",
            "prompt_id": "", "request": {"type": "comfy"}, "events": [],
            "created_at": time.time(), "updated_at": time.time(),
        }

    def tearDown(self):
        self.tasks.TASKS.pop(self.TID, None)

    def _run(self, exc: Exception) -> dict:
        patches = [
            mock.patch.object(self.tasks, "_acquire_gate", return_value=True),
            mock.patch.object(self.tasks, "_release_gate", return_value=None),
            mock.patch.object(self.tasks.exec_pool, "acquire_for", return_value=None),
            mock.patch.object(self.tasks, "_run_local", side_effect=exc),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.tasks._run(self.TID, {"type": "comfy"})
        return self.tasks.TASKS[self.TID]

    def test_config_error_is_marked_as_preflight_diagnosis(self):
        from app.workflow_models import MissingModelMapping

        task = self._run(MissingModelMapping(
            "工作流里的模型占位符没有映射到真实文件名：model-x.safetensors"))
        self.assertEqual(task.get("status"), "failed")
        diag = (task.get("audit") or {}).get("diagnosis") or {}
        self.assertEqual(diag.get("kind"), "config", diag)
        self.assertEqual(diag.get("stage"), "preflight")
        self.assertIn("model-x.safetensors", diag.get("message") or "")

    def test_runtime_error_is_not_dressed_up_as_config(self):
        task = self._run(RuntimeError("CUDA out of memory"))
        self.assertEqual(task.get("status"), "failed")
        self.assertNotIn("diagnosis", task.get("audit") or {},
                         "显存/网络这类跑起来才有的错，不该被说成配置问题")


class ComfyLostTaskTests(unittest.TestCase):
    """ComfyUI 重启会把排队中的任务连任务号一起丢掉。

    只靠 history() 轮询时，这种任务要么等到一小时超时才收尾（期间一直显示 running，
    还占着执行池名额，后面的任务全堵住），要么永远卡住。这里盯两条：
      ① 队列和历史都查不到 → 连续两次就判中断，不等超时；
      ② 队列读不到（unknown）→ 绝不能判死，继续等，最多等到 poll 超时。
    """

    TID = "task_lost_probe"

    def setUp(self):
        from app import tasks as task_store

        self.tasks = task_store
        self.tasks.TASKS[self.TID] = {
            "id": self.TID, "task_id": self.TID, "type": "comfy", "status": "queued",
            "prompt_id": "", "request": {"type": "comfy"}, "events": [],
            "created_at": time.time(), "updated_at": time.time(),
        }
        self.old_every = self.tasks.LOST_CHECK_EVERY
        self.tasks.LOST_CHECK_EVERY = 0.05   # 真跑时是 15 秒，测试里缩到 50 毫秒

    def tearDown(self):
        self.tasks.LOST_CHECK_EVERY = self.old_every
        self.tasks.TASKS.pop(self.TID, None)

    def _execute(self, where, poll=10.0):
        """跑一次 _execute，返回 (抛出的异常, 耗时秒)。

        `where` 可以是字符串（queue_state 固定返回它），也可以是 Mock（用来数调用次数）。
        """
        from app import comfy as comfy_mod

        probe = where if isinstance(where, mock.Mock) else mock.Mock(return_value=where)
        patches = [
            mock.patch.object(self.tasks.workflows, "build_workflow",
                              return_value=({"1": {"class_type": "Probe"}}, {"workflow_name": "probe"})),
            mock.patch.object(self.tasks.workflow_models, "ensure_resolved", return_value=None),
            mock.patch.object(self.tasks.workflow_models, "ensure_known", return_value=None),
            mock.patch.object(self.tasks.snapshots, "capture", return_value={"snapshot_id": ""}),
            mock.patch.object(comfy_mod, "submit", return_value="pid-lost"),
            mock.patch.object(comfy_mod, "mark_submitted", return_value=None),
            mock.patch.object(comfy_mod, "history", return_value=None),
            mock.patch.object(comfy_mod, "queue_state", probe),
            mock.patch.object(comfy_mod, "current_target",
                              return_value={"timeouts": {"poll": poll, "interval": 0.02}}),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        started = time.time()
        try:
            self.tasks._execute(self.TID, {"type": "comfy"}, 1)
        except RuntimeError as exc:
            return exc, time.time() - started, probe
        return None, time.time() - started, probe

    def test_lost_task_fails_fast_instead_of_waiting_for_timeout(self):
        exc, spent, _probe = self._execute("missing", poll=10.0)
        self.assertIsNotNone(exc, "队列和历史都没有，必须判中断而不是悄悄 succeed")
        self.assertIn("重新提交", str(exc))
        self.assertIn("重启", str(exc), "得说清为什么丢的，否则用户只会重试")
        self.assertLess(spent, 5.0, f"不该等到 poll 超时（用了 {spent:.1f}s）")

    def test_unreadable_queue_is_not_a_death_sentence(self):
        exc, _spent, _probe = self._execute("unknown", poll=0.5)
        self.assertIsNotNone(exc)
        self.assertIn("渲染超时", str(exc), "读不到队列只能继续等，不能判成任务丢了")

    def test_queued_task_keeps_waiting(self):
        exc, _spent, probe = self._execute(mock.Mock(return_value="running"), poll=0.5)
        self.assertTrue(probe.called, "历史里没有就该去问队列")
        self.assertIn("渲染超时", str(exc), "队列里还在跑的任务不许被收掉")


class AgentToolContractTests(unittest.TestCase):
    """画布助手的工具契约：四份清单必须对齐。

    背景：工具名以前散落在四个地方——后端 `TOOL_GROUPS`（权限分组）、服务端
    `LABELS` / `BRIEFS`（卡片摘要）、前端 `TOOL_LABEL`（卡片标题）、前端
    `runTool` 的 `case`（执行器）。没有一处强制它们一致，于是漂了：前端标签表
    少 6 个（用户看到 `node.set_params` 这种协议名），而白名单判断还把
    「工具名 → 分组」的形状读反，导致 19 个工具**全部**被判成未支持，
    报错还写死「请改用 node.get」——自我矛盾，模型只能反复重试。

    这里锁两件事：
    1. `TOOL_GROUPS` 里的每个名字，在服务端参数表、前端标签表、执行器分支里都有；
    2. 下发给模型的协议说明真的包含这些名字（否则模型只能猜，猜错就报「不支持」）。
    """

    @classmethod
    def setUpClass(cls):
        from app.agent_store import TOOL_GROUPS, NON_EXECUTABLE_TOOLS
        from app import agent_protocol
        cls.groups = TOOL_GROUPS
        # 确认卡这类工具只渲染、不执行：没有执行分支是设计，不是漏了。
        cls.executable = set(TOOL_GROUPS) - set(NON_EXECUTABLE_TOOLS)
        cls.proto = agent_protocol
        cls.js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")

    def _js_labels(self):
        block = self.js[self.js.index("const TOOL_LABEL"):]
        block = block[:block.index("};")]
        # 名字允许数字：`h3.lint` 这类带版本号的工具名同样是合法的协议名
        return set(re.findall(r"'([a-z0-9_.]+)':\s*'", block))

    def _js_cases(self):
        body = self.js[self.js.index("async function runTool("):]
        return set(re.findall(r"case '([a-z0-9_.]+)':", body))

    def test_frontend_label_covers_every_tool(self):
        missing = sorted(set(self.groups) - self._js_labels())
        self.assertFalse(missing, f"前端标签表缺 {missing}，卡片标题会露出协议名")

    def test_frontend_executor_covers_every_tool(self):
        missing = sorted(self.executable - self._js_cases())
        self.assertFalse(missing, f"执行器没有 {missing} 的分支，工具会被判成未支持")

    def test_protocol_tables_cover_every_tool(self):
        missing = sorted(set(self.groups) - set(self.proto.TOOL_ARGS))
        self.assertFalse(missing, f"参数表缺 {missing}，下发给模型的契约不完整")
        missing = sorted(set(self.groups) - set(self.proto.TOOL_USAGE))
        self.assertFalse(missing, f"用法说明缺 {missing}")
        missing = sorted(set(self.groups) - set(self.proto.LABELS))
        self.assertFalse(missing, f"服务端标签缺 {missing}")

    def test_protocol_doc_lists_every_tool(self):
        doc = self.proto.protocol_doc(self.groups)
        for name in self.groups:
            self.assertIn(name, doc, f"协议说明里没有 {name}，模型只能靠猜")
        self.assertIn("agent-tool", doc, "必须写明用 agent-tool 围栏")
        self.assertIn("不要原样重试", doc, "得明确禁止同名重试，否则会原地打转")

    def test_protocol_doc_skips_tools_without_group(self):
        """没有权限分组的名字不下发：模型看到就会去调，然后被拦。"""
        doc = self.proto.protocol_doc({"node.get": "read"})
        self.assertIn("node.get", doc)
        self.assertNotIn("node.create", doc)


class ProgressHubTests(unittest.TestCase):
    """WS 采样进度合成（preview-hub）。

    不连真 WS：读线程是 IO 的事，单测只验证「计划估算 → 消息合成 → 快照读出」
    这条纯逻辑链，消息直接喂 _dispatch（与读线程收到的解码结果同一形状）。
    """

    def setUp(self):
        from app import progress_hub

        self.hub = progress_hub
        self.hub._reset_for_tests()

    def tearDown(self):
        self.hub._reset_for_tests()
        super().tearDown()

    WF = {
        "1": {"class_type": "KSampler", "inputs": {"steps": 8, "seed": 1}},
        "2": {"class_type": "KSamplerAdvanced", "inputs": {"steps": 4}},
        "3": {"class_type": "VAEDecode", "inputs": {}},
        "4": {"class_type": "SaveImage", "inputs": {}},
    }

    def test_estimate_plan_counts_sampler_steps(self):
        plan = self.hub.estimate_plan(self.WF)
        self.assertEqual(plan["total"], 12, "两个采样器的 steps 加总当分母")
        self.assertEqual(plan["nodes"], {"1": 8, "2": 4})
        self.assertEqual(self.hub.estimate_plan({"1": {"class_type": "SaveImage"}}),
                         {"total": 0, "nodes": {}})

    def test_weighted_synthesis(self):
        # 不走 bind_plan（那会去连 ComfyUI），直接登记计划与状态
        self.hub.PLANS["p1"] = {"base": "", "headers": {}, "total": 12, "nodes": {"1": 8, "2": 4}}
        self.hub.STATES["p1"] = self.hub._new_state()
        # 第一个采样器跑完 4/8 步：总进度 = 4/12
        self.hub._dispatch({"type": "progress_state", "data": {
            "prompt_id": "p1",
            "nodes": {"1": {"value": 4, "max": 8}},
        }})
        snap = self.hub.snapshot("p1")
        self.assertAlmostEqual(snap["percent"], 4 / 12, places=3)
        self.assertEqual(snap["total"], 12)
        self.assertEqual(snap["step"], 4)
        self.assertEqual(snap["state"], "running")
        # 第二个采样器再跑一半：+ 2/12
        self.hub._dispatch({"type": "progress_state", "data": {
            "prompt_id": "p1",
            "nodes": {"2": {"value": 2, "max": 4}},
        }})
        self.assertAlmostEqual(self.hub.snapshot("p1")["percent"], 6 / 12, places=3)

    def test_ratios_only_grow(self):
        """某些节点收尾时 value 会归零：已报过的进度不许回退。"""
        self.hub.PLANS["p1"] = {"base": "", "headers": {}, "total": 8, "nodes": {"1": 8}}
        self.hub.STATES["p1"] = self.hub._new_state()
        self.hub._dispatch({"type": "progress_state", "data": {
            "prompt_id": "p1", "nodes": {"1": {"value": 8, "max": 8}}}})
        self.assertAlmostEqual(self.hub.snapshot("p1")["percent"], 1.0, places=3)
        self.hub._dispatch({"type": "progress_state", "data": {
            "prompt_id": "p1", "nodes": {"1": {"value": 0, "max": 8}}}})
        self.assertAlmostEqual(self.hub.snapshot("p1")["percent"], 1.0, places=3)

    def test_no_plan_falls_back_to_max_node_percent(self):
        self.hub.STATES["p2"] = self.hub._new_state()
        self.hub._dispatch({"type": "progress_state", "data": {
            "prompt_id": "p2",
            "nodes": {"9": {"value": 3, "max": 10}, "7": {"value": 5, "max": 10}},
        }})
        snap = self.hub.snapshot("p2")
        self.assertAlmostEqual(snap["percent"], 0.5, places=3)
        self.assertEqual(snap["total"], 0, "没有计划就不报步数，只报百分比")

    def test_execution_events_finish_state(self):
        self.hub.STATES["p3"] = self.hub._new_state()
        for kind, expect in (("execution_success", "done"),
                             ("execution_error", "error"),
                             ("execution_interrupted", "cancelled")):
            self.hub._dispatch({"type": kind, "data": {"prompt_id": "p3"}})
            self.assertEqual(self.hub.snapshot("p3")["state"], expect)
            self.hub._reset_for_tests()
            self.hub.STATES["p3"] = self.hub._new_state()

    def test_unknown_message_types_are_ignored(self):
        self.hub._dispatch({"type": "status", "data": {"status": {"exec_info": {"queue_remaining": 1}}}})
        self.hub._dispatch({"type": "execution_success"})  # 没有 prompt_id
        self.assertIsNone(self.hub.snapshot("p4"))

    def test_snapshot_expires(self):
        self.hub.STATES["p5"] = dict(self.hub._new_state(), updated_at=time.time() - 3600)
        self.assertIsNone(self.hub.snapshot("p5"), "过期记录要清掉，不能把 1 小时前的进度当真的")

    # ---- 采样预览帧（二进制帧不带 prompt_id，归属靠事件流认领）----

    PNG_FRAME = b"\x00\x00\x00\x01" + b"\x89PNG\r\n\x1a\n" + b"0" * 400

    def test_binary_preview_frame_lands_on_live_prompt(self):
        from app import preview_frames

        base = "http://127.0.0.1:8188"
        self.hub._dispatch({"type": "executing", "data": {"prompt_id": "p6", "node": "3"}}, base)
        self.hub._on_binary(base, self.PNG_FRAME)
        frame = preview_frames.state_of("p6")
        self.assertTrue(frame and frame["seq"] == 1, frame)
        self.assertEqual(self.hub.snapshot("p6")["preview"]["seq"], 1)
        path = preview_frames.path_of("p6")
        self.assertTrue(path and path.is_file(), "帧要真落盘，前端才拉得到")
        preview_frames.drop("p6")

    def test_binary_frame_without_claim_is_dropped(self):
        from app import preview_frames

        # 没认领到 prompt_id 就丢：宁可少一帧，不能把画面贴到别人的任务上
        self.hub._on_binary("http://127.0.0.1:8188", self.PNG_FRAME)
        self.assertEqual(preview_frames.stats()["frames"], 0)

    def test_expired_task_drops_its_preview(self):
        from app import preview_frames

        base = "http://127.0.0.1:8188"
        self.hub._dispatch({"type": "executing", "data": {"prompt_id": "p7", "node": "1"}}, base)
        self.hub._on_binary(base, self.PNG_FRAME)
        path = preview_frames.path_of("p7")
        self.assertTrue(path and path.is_file())
        self.hub.STATES["p7"]["updated_at"] = time.time() - 3600
        self.assertIsNone(self.hub.snapshot("p7"))
        self.assertFalse(path.is_file(), "任务过期后预览图不该留在盘上")


class ErrorHintTests(unittest.TestCase):
    """失败要带「下一步该做什么」，不能只甩一句英文异常。"""

    def setUp(self):
        from app import error_hints

        self.hints = error_hints

    def test_oom_gets_actionable_hint(self):
        text = self.hints.with_hint("CUDA out of memory at step 3")
        self.assertIn("清理显存", text)
        self.assertIn("CUDA out of memory", text, "原文要保留，排障靠它")

    def test_value_not_in_list_points_to_check_script(self):
        text = self.hints.with_hint("Value not in list: lora_name")
        self.assertIn("check_model_map.py", text)

    def test_missing_node_points_to_node_pack(self):
        text = self.hints.with_hint("Node 'Foo' not found")
        self.assertIn("节点包", text)

    def test_plain_error_unchanged(self):
        text = "模板变量 {{Mixed N}} 没有替换"
        self.assertEqual(self.hints.with_hint(text), text)

    def test_is_oom_flag(self):
        self.assertTrue(self.hints.is_oom("OutOfMemoryError"))
        self.assertFalse(self.hints.is_oom("Value not in list"))

    def test_hint_not_duplicated(self):
        # 已经带同样指引的报错不再重复追加（长报错里含指引开头就视为已带）
        long = ("工作流里的模型文件名 ComfyUI 不认：……"
                "（建议：显存不够：先在系统面板「清理显存」）")
        self.assertEqual(self.hints.with_hint(long), long)


class ProgressTextTests(unittest.TestCase):
    """任务进度文案：有采样百分比时报百分比，没有时退回原样。"""

    def test_running_with_percent(self):
        from app import tasks

        text = tasks.progress_text({"status": "running"},
                                   {"state": "running", "queue_position": 0,
                                    "percent": 0.45, "step": 5, "total": 12})
        self.assertIn("45%", text)
        self.assertIn("5/12", text)

    def test_running_with_percent_only(self):
        from app import tasks

        text = tasks.progress_text({"status": "running"},
                                   {"state": "running", "queue_position": 0, "percent": 0.3})
        self.assertIn("30%", text)
        self.assertNotIn("/", text, "没有步骤计划就不报步数")

    def test_running_without_percent(self):
        from app import tasks

        text = tasks.progress_text({"status": "running"},
                                   {"state": "running", "queue_position": 0})
        self.assertEqual(text, "执行中")

    def test_queued_still_reports_queue(self):
        from app import tasks

        text = tasks.progress_text({"status": "queued"},
                                   {"state": "queued", "queue_position": 2, "percent": 0.9})
        self.assertIn("前面还有 2 个", text, "排队任务不报采样百分比")


class ComfyProgressMergeTests(unittest.TestCase):
    """comfy.progress 要把 WS 采样进度合进队列位置状态。"""

    def test_merge_hub_adds_percent(self):
        from app import comfy
        from unittest import mock

        state = {"state": "running", "queue_position": 0, "queue_total": 1}
        with mock.patch("app.progress_hub.snapshot", return_value={
                "percent": 0.5, "step": 6, "total": 12, "state": "running"}):
            merged = comfy._merge_hub(dict(state), "p1")
        self.assertEqual(merged["percent"], 0.5)
        self.assertEqual(merged["step"], 6)

    def test_merge_hub_without_snapshot(self):
        from app import comfy
        from unittest import mock

        state = {"state": "running", "queue_position": 0}
        with mock.patch("app.progress_hub.snapshot", return_value=None):
            merged = comfy._merge_hub(dict(state), "p1")
        self.assertNotIn("percent", merged)


class PreviewFrameRouteTests(unittest.TestCase):
    """预览帧取图接口：没帧 404、脏任务号 400，都不许 500。"""

    PID = "abc123456789"

    def setUp(self):
        from app import preview_frames

        preview_frames.reset_for_tests()
        super().setUp()

    def tearDown(self):
        from app import preview_frames

        preview_frames.drop(self.PID)
        preview_frames.reset_for_tests()
        super().tearDown()

    def test_missing_frame_is_404(self):
        res = client.get(f"/api/gen/preview/{self.PID}")
        self.assertEqual(res.status_code, 404, res.text)

    def test_saved_frame_is_served_without_cache(self):
        from app import preview_frames

        self.assertTrue(preview_frames.save(self.PID, b"\x89PNG\r\n\x1a\n" + b"0" * 400, "png"))
        res = client.get(f"/api/gen/preview/{self.PID}")
        self.assertEqual(res.status_code, 200, res.text)
        # 帧会一直变，任何缓存都会让用户看到上一帧
        self.assertEqual(res.headers.get("cache-control"), "no-store")

    def test_dirty_prompt_id_is_rejected(self):
        res = client.get("/api/gen/preview/..%2F..%2Fetc%2Fpasswd")
        self.assertIn(res.status_code, (400, 404), res.text)


class VideoInterpolateTests(unittest.TestCase):
    """插帧（RIFE）工作流组装：帧率必须跟源视频，音轨必须旁路。"""

    def test_output_fps_follows_source(self):
        from app import video_interpolate as vi

        for fps, mult, expect in ((24.0, 2, 48.0), (30.0, 3, 90.0), (23.976, 2, 47.952)):
            workflow = vi.build_workflow("a.mp4", mult, fps, ckpt="rife49.pth")
            self.assertAlmostEqual(workflow["3"]["inputs"]["frame_rate"], expect, places=3)
            self.assertEqual(workflow["2"]["inputs"]["multiplier"], mult)

    def test_audio_is_passed_through_not_rebuilt(self):
        from app import video_interpolate as vi

        workflow = vi.build_workflow("a.mp4", 2, 24.0)
        # RIFE 只吐图像序列：音轨必须从 LoadVideo 的第 3 路直接接到合流节点
        self.assertEqual(workflow["3"]["inputs"]["audio"], ["1", 2])
        self.assertEqual(workflow["2"]["inputs"]["frames"], ["1", 0])

    def test_bad_multiplier_is_rejected(self):
        from app import video_interpolate as vi

        for bad in (1, 4, 0, -2):
            with self.assertRaises(vi.InterpolateError):
                vi.build_workflow("a.mp4", bad, 24.0)

    def test_unknown_fps_falls_back_to_24(self):
        from app import video_interpolate as vi

        workflow = vi.build_workflow("a.mp4", 2, 0)
        self.assertEqual(workflow["3"]["inputs"]["frame_rate"], 48.0)

    def test_probe_fps_of_missing_file_is_zero(self):
        from app import media_tools

        self.assertEqual(media_tools.probe_fps("no/such/file.mp4"), 0.0)

    def test_has_audio_sees_through_missing_file(self):
        from app import media_tools

        self.assertFalse(media_tools.has_audio("no/such/file.mp4"))

    def test_silent_track_is_appended_when_missing(self):
        """无音轨素材补一条静音轨：画面流 copy，补完 has_audio 必须为真。

        踩过的坑：VHS_LoadVideo 一定要抽 AUDIO 输出，源文件没音轨时它在 ffmpeg
        那层直接失败，前端只能看到一大段启动日志。这里钉住「补得上、不重编码」。
        """
        from app import media_tools

        ff = media_tools.ffmpeg_exe()
        if not ff:
            self.skipTest("本机没有 ffmpeg")
        tmp = Path(tempfile.mkdtemp(prefix="interp_audio_"))
        try:
            src = tmp / "silent.mp4"
            proc = subprocess.run(
                [ff, "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "color=c=black:s=64x64:r=10:d=1",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(src)],
                capture_output=True, timeout=120)
            if proc.returncode != 0 or not src.is_file():
                self.skipTest("生成测试素材失败")
            self.assertFalse(media_tools.has_audio(src), "素材本身不该有音轨")
            out = media_tools.add_silent_audio(src, tmp / "fixed.mp4")
            self.assertIsNotNone(out, "补静音轨要能成功")
            self.assertTrue(media_tools.has_audio(out), "补完必须真的有音轨")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_submit_adds_silent_audio_before_upload(self):
        """submit 上传给 ComfyUI 的那份必须自带音轨（否则 VHS 直接失败）。"""
        from app import media_tools, video_interpolate as vi

        ff = media_tools.ffmpeg_exe()
        if not ff:
            self.skipTest("本机没有 ffmpeg")
        tmp = Path(tempfile.mkdtemp(prefix="interp_submit_"))
        try:
            src = tmp / "silent.mp4"
            subprocess.run(
                [ff, "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "color=c=black:s=64x64:r=10:d=1",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(src)],
                capture_output=True, timeout=120)
            seen = {}

            def fake_upload(name, path, content_type=None):
                seen["has_audio"] = media_tools.has_audio(path)
                seen["suffix"] = Path(path).suffix
                return "uploaded.mp4"

            with mock.patch.object(vi, "source_path", return_value=src), \
                    mock.patch.object(vi.comfy, "upload_path", side_effect=fake_upload), \
                    mock.patch.object(vi, "rife_ckpt", return_value="rife49.pth"), \
                    mock.patch.object(vi.tasks, "submit", return_value={"task_id": "t1"}):
                info = vi.submit("/assets/input/x.mp4", 2)
            self.assertTrue(info.get("silent_added"), "返回里要说清楚补过静音轨")
            self.assertTrue(seen.get("has_audio"), "上传给 ComfyUI 的文件必须自带音轨")
            self.assertEqual(seen.get("suffix"), ".mp4")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_strip_header_reads_both_wire_formats(self):
        from app import preview_frames

        png = b"\x89PNG\r\n\x1a\n" + b"0" * 300
        self.assertEqual(preview_frames.strip_header(b"\x00\x00\x00\x01" + png)[1], "png")
        self.assertEqual(
            preview_frames.strip_header(b"\x00\x00\x00\x01JPEG" + b"\xff\xd8\xff" + b"0" * 300)[1],
            "jpg")
        self.assertIsNone(preview_frames.strip_header(b"\x00\x00\x00\x02" + b"x" * 400))


class PreviewInjectTests(unittest.TestCase):
    """视频工作流补预览出口：解码完就出一帧，别等编码。"""

    VIDEO_WF = {
        "1": {"class_type": "VAEDecode", "inputs": {"samples": ["0", 0], "vae": ["9", 2]}},
        "2": {"class_type": "CreateVideo", "inputs": {"images": ["1", 0], "fps": 24}},
        "3": {"class_type": "SaveVideo", "inputs": {"video": ["2", 0]}},
    }

    def test_video_workflow_gets_preview_node(self):
        from app import preview_inject

        wf = preview_inject.attach(json.loads(json.dumps(self.VIDEO_WF)))
        node = wf.get(preview_inject.PREVIEW_NODE_ID)
        self.assertIsNotNone(node, "视频工作流解码后要挂一个预览节点")
        self.assertEqual(node["class_type"], "PreviewImage")
        self.assertEqual(node["inputs"]["images"], ["1", 0], "预览要接解码节点的图像输出")

    def test_existing_preview_node_is_kept(self):
        from app import preview_inject

        wf = json.loads(json.dumps(self.VIDEO_WF))
        wf["9"] = {"class_type": "PreviewImage", "inputs": {"images": ["1", 0]}}
        before = len(wf)
        wf = preview_inject.attach(wf)
        self.assertEqual(len(wf), before, "用户自己挂了预览就别再加一个")
        self.assertNotIn(preview_inject.PREVIEW_NODE_ID, wf)

    def test_image_workflow_is_untouched(self):
        from app import preview_inject

        wf = {"1": {"class_type": "VAEDecode", "inputs": {}},
              "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}}}
        self.assertNotIn(preview_inject.PREVIEW_NODE_ID, preview_inject.attach(wf))

    def test_audio_decode_is_not_used_as_preview_source(self):
        from app import preview_inject

        wf = {"1": {"class_type": "VAEDecodeAudio", "inputs": {}},
              "2": {"class_type": "CreateVideo", "inputs": {}}}
        self.assertNotIn(preview_inject.PREVIEW_NODE_ID, preview_inject.attach(wf))

    def test_broken_input_never_raises(self):
        from app import preview_inject

        for bad in (None, {}, {"1": "not-a-node"}):
            self.assertIs(preview_inject.attach_quietly(bad), bad)


class ResultDigestTests(unittest.TestCase):
    """工具结果要带数据段回喂模型：模型看不到 node.list 的 id 列表就只能瞎猜。"""

    def test_digest_includes_data_section(self):
        from app import agent_protocol as proto
        results = [{"tool": "node.list", "ok": True, "summary": "共 2 个",
                    "data": {"total": 2, "nodes": [{"id": "vid_1", "name": "雨夜"}]}}]
        text = proto.result_digest(results)
        self.assertIn("列出节点 · 成功", text)
        self.assertIn("返回数据", text)
        # separators 紧凑无空格，id 必须原样可见
        self.assertIn('"id":"vid_1"', text)

    def test_digest_without_data_keeps_old_shape(self):
        from app import agent_protocol as proto
        text = proto.result_digest([{"tool": "prompt.set", "ok": True, "summary": "已覆盖"}])
        self.assertIn("【上一轮工具执行结果】", text)
        self.assertNotIn("返回数据", text)

    def test_digest_truncates_step_data(self):
        from app import agent_protocol as proto
        big = {"blob": "x" * 2000}
        text = proto.result_digest([{"tool": "node.get", "ok": True, "summary": "ok",
                                     "data": big}], step_budget=200)
        self.assertLess(len(text.split("【返回数据】")[0]), 10 ** 6)
        # 数据段被截断到预算内，且标注保留在输出里
        self.assertIn("返回数据", text)
        digest_line = [line for line in text.splitlines() if line.startswith("1.")]
        self.assertTrue(any(len(line) < 400 for line in digest_line))

    def test_digest_skips_oversized_step(self):
        from app import agent_protocol as proto
        results = [{"tool": "node.list", "ok": True, "summary": "ok",
                    "data": {"blob": "y" * 5000}}]
        # step_budget 截出 100 字符，但总预算 50 装不下 → 整步省略并给重查建议
        text = proto.result_digest(results, step_budget=100, data_budget=50)
        self.assertIn("数据过长已省略", text)
        self.assertNotIn("yyyyy", text)

    def test_digest_empty_results(self):
        from app import agent_protocol as proto
        self.assertEqual(proto.result_digest([]), "")


class AgentServerToolsTests(unittest.TestCase):
    """服务端工具层：精选下发、写权限过滤、执行走桥（复用 listening_bridge 工具表）。"""

    def test_available_filters_write_without_capability(self):
        from app import agent_server_tools as st
        read_only = [row["function"]["name"] for row in st.available(False)]
        self.assertIn("task_list", read_only)
        self.assertNotIn("generation_submit", read_only)
        self.assertNotIn("task_cancel", read_only)
        with_write = [row["function"]["name"] for row in st.available(True)]
        self.assertIn("generation_submit", with_write)

    def test_available_shape_is_openai_function(self):
        from app import agent_server_tools as st
        for row in st.available(True):
            self.assertEqual(row["type"], "function")
            self.assertTrue(row["function"]["name"])
            self.assertTrue(row["function"]["description"])
            self.assertIn("parameters", row["function"])

    def test_available_never_lists_canvas_file_tools(self):
        """画布文件态工具绝不下发：和开着画布页的内存态会打架（覆盖未保存改动）。"""
        from app import agent_server_tools as st
        names = {row["function"]["name"] for row in st.available(True)}
        self.assertFalse(names & {"canvas_get", "canvas_create", "node_add",
                                  "node_patch", "node_connect", "canvases_list",
                                  "assets_search"})

    def test_execute_rejects_unknown_and_unpermitted(self):
        from app import agent_server_tools as st
        self.assertFalse(st.execute("canvas_get", {}, True)["ok"])
        self.assertFalse(st.execute("totally_fake_tool", {}, True)["ok"])
        # 没开 write 能力时写类工具直接拒，不碰桥
        self.assertFalse(st.execute("task_cancel", {"task_id": "t"}, False)["ok"])

    def test_execute_calls_bridge(self):
        from app import agent_server_tools as st
        from unittest import mock
        fake = {"content": [{"type": "text",
                             "text": '{"ok": true, "items": [1, 2, 3]}'}],
                "isError": False}
        with mock.patch.object(st.mcp_server, "bridge") as bridge:
            bridge.return_value.TOOLS = [{"name": "task_list",
                                          "description": "x", "inputSchema": {}}]
            bridge.return_value.call_tool.return_value = fake
            out = st.execute("task_list", {"limit": 5}, False,
                             base_url="http://127.0.0.1:1")
        self.assertTrue(out["ok"])
        self.assertIn("3 条任务", out["summary"])
        self.assertEqual(out["data"], {"ok": True, "items": [1, 2, 3]})

    def test_summary_fallbacks(self):
        from app import agent_server_tools as st
        self.assertEqual(st._summary("task_get", {"status": "running"}), "状态：running")
        self.assertEqual(st._summary("nothing_matches", None), "nothing_matches")


class AgentCanvasToolsTests(unittest.TestCase):
    """画布工具的原生 function 形状：让模型调 node.get 而不是编一个 agent-tool。"""

    FULL = {"capabilities": {"read": True, "write": True, "delete": False}}

    def test_lists_canvas_tools_with_openai_shape(self):
        from app import agent_canvas_tools as ct
        from app import agent_protocol as proto
        rows = ct.available(self.FULL)
        names = {row["function"]["name"] for row in rows}
        self.assertIn("node.get", names)
        self.assertIn("flow.batch", names)
        for row in rows:
            self.assertEqual(row["type"], "function")
            self.assertIn(row["function"]["name"], proto.CANVAS_TOOLS)
            self.assertEqual(row["function"]["parameters"]["type"], "object")

    def test_ui_ask_and_delete_are_not_offered(self):
        """ui.ask 不是动作（前端画成确认卡），node.delete 默认关 —— 两个都不下发。"""
        from app import agent_canvas_tools as ct
        names = {row["function"]["name"] for row in ct.available(self.FULL)}
        self.assertNotIn("ui.ask", names)
        self.assertNotIn("node.delete", names)
        with_delete = {"capabilities": {"read": True, "write": True, "delete": True}}
        self.assertIn("node.delete", {row["function"]["name"]
                                      for row in ct.available(with_delete)})

    def test_read_only_agent_gets_no_write_tools(self):
        from app import agent_canvas_tools as ct
        names = {row["function"]["name"]
                 for row in ct.available({"capabilities": {"write": False}})}
        self.assertIn("node.get", names)
        self.assertNotIn("prompt.set", names)

    def test_alternative_params_do_not_leak_into_property_names(self):
        """`node_id? | node_ids!` 必须落成两个属性，不能变成一个叫 `node_id? | node_ids` 的。"""
        from app import agent_canvas_tools as ct
        rows = {row["function"]["name"]: row for row in ct.available(self.FULL)}
        props = rows["node.move"]["function"]["parameters"]["properties"]
        self.assertIn("node_id", props)
        self.assertIn("node_ids", props)
        for key in props:
            self.assertNotIn("|", key)
            self.assertNotIn("?", key)
        # 二选一组里的 ! 不当必填（同时给 node_id 和 node_ids 是满足不了的）
        self.assertNotIn("required", rows["node.move"]["function"]["parameters"])
        self.assertEqual(rows["node.set_params"]["function"]["parameters"]["required"],
                         ["params"])

    def test_native_tools_merges_both_halves(self):
        from app.agent_providers import openai_http as oh
        from app import agent_protocol as proto
        names = [row["function"]["name"] for row in oh.native_tools(self.FULL)]
        self.assertIn("node.get", names)          # 浏览器执行
        self.assertIn("task_list", names)         # 服务端执行
        self.assertTrue(any(proto.is_canvas_tool(n) for n in names))

    def test_fence_name_is_unwrapped_to_real_tool(self):
        """模型把 ```agent-tool 围栏当成函数名时，拆回 {tool, args} 再分派。"""
        from app.agent_providers import openai_http as oh
        name, args = oh._call_of({
            "name": "agent-tool",
            "args": '{"tool": "node.get", "args": {"node_id": "img_1"}}'})
        self.assertEqual(name, "node.get")
        self.assertEqual(args, {"node_id": "img_1"})
        # 正常调用与下划线别名照旧归一
        self.assertEqual(oh._call_of({"name": "node_get", "args": "{}"}), ("node.get", {}))
        self.assertEqual(oh._call_of({"name": "task_list", "args": ""}), ("task_list", {}))

    def test_denied_message_separates_permission_from_typo(self):
        from app.agent_providers import openai_http as oh
        self.assertIn("权限", oh._denied("node.delete", {})["summary"])
        self.assertIn("没有", oh._denied("foo.bar", {})["summary"])
        self.assertIn("agent-tool", oh._denied("agent_tool", {})["summary"])

    def test_output_cut_is_reported_not_silently_stored(self):
        """输出到 max_tokens 时必须说出来。

        现场（2026-11-23）：助手把 4 条分镜提示词一口气写出来，单次输出上限
        2048 直接截断，后两个节点只存进半句提示词。流是 200、字也出来了，
        界面上看起来一切正常——这种「静默的半成品」比报错难查得多。
        """
        from app.agent_providers import openai_http as oh
        note = oh._cut_note(2048)
        self.assertIn("2048", note)
        self.assertIn("拆小", note)
        self.assertIn("输出上限", note)
        # 没设上限（0）时不能说成「2048」，要说跟随模型
        self.assertIn("模型默认", oh._cut_note(0))


class AgentModelChoiceTests(unittest.TestCase):
    """模型自选 + 模态声明：选了要生效，看图能力按接入页的勾选判定。"""

    PROVIDER = {"id": "conn", "label": "连接", "base": "https://api.test.com/v1",
                "enabled": True, "auth": {"mode": "header", "secret_ref": "prov_conn"}}
    TEXT = {"id": "conn/chat", "provider": "conn", "capability": "text",
            "domains": ["text"], "label": "会写字的"}
    VISION = {"id": "conn/vl", "provider": "conn", "capability": "text",
              "domains": ["text", "image"], "label": "能看图的"}

    def _agent(self) -> dict:
        return {"id": "a1", "type": "openai-http", "provider_ref": "conn",
                "model_ref": "conn/chat", "models": []}

    def test_model_of_honors_explicit_choice(self):
        """下拉里换了模型必须真的换（以前任何 wanted 都回关联的那个）。"""
        from unittest import mock
        from app.agent_providers import openai_http as oh
        with mock.patch.object(oh.provider_store, "provider_of", return_value=self.PROVIDER), \
                mock.patch.object(oh.provider_store, "model_of", return_value=self.TEXT), \
                mock.patch.object(oh.provider_store, "models",
                                  return_value=[self.TEXT, self.VISION]):
            self.assertEqual(oh.model_of(self._agent(), "vl"), "vl")
            self.assertEqual(oh.model_of(self._agent(), "conn/vl"), "vl")
            # 别的连接的模型名不认，仍回关联的那个
            self.assertEqual(oh.model_of(self._agent(), "other-model"), "chat")
            self.assertEqual(oh.model_of(self._agent()), "chat")

    def test_models_of_lists_every_chat_model_linked_first(self):
        from unittest import mock
        from app.agent_providers import openai_http as oh
        with mock.patch.object(oh.provider_store, "provider_of", return_value=self.PROVIDER), \
                mock.patch.object(oh.provider_store, "model_of", return_value=self.TEXT), \
                mock.patch.object(oh.provider_store, "models",
                                  return_value=[self.VISION, self.TEXT]):
            self.assertEqual(oh.models_of(self._agent()), ["chat", "vl"])

    def test_supports_images_reads_declared_domains(self):
        """接入页勾了「图片」就算能看图，没勾就走名字启发式。"""
        from unittest import mock
        from app import agent_vision as av
        with mock.patch.object(av, "declared_domains", return_value=["text", "image"]):
            self.assertTrue(av.supports_images(self._agent(), "vl"))
        with mock.patch.object(av, "declared_domains", return_value=["text"]):
            self.assertFalse(av.supports_images(self._agent(), "some-flash"))
        with mock.patch.object(av, "declared_domains", return_value=[]):
            self.assertTrue(av.supports_images(self._agent(), "gpt-4o"))

    def test_declared_domains_reads_the_linked_model_row(self):
        """助手关联了模型接入时，领域声明从那条连接的模型行上读。"""
        from unittest import mock
        from app import agent_vision as av
        with mock.patch.object(av.openai_http, "_linked",
                               return_value=(self.PROVIDER, self.VISION)), \
                mock.patch.object(av.provider_store, "domains_declared_of",
                                  return_value=["text", "image"]) as declared:
            self.assertEqual(av.declared_domains(self._agent()), ["text", "image"])
        declared.assert_called_with("conn", "conn/vl")
        with mock.patch.object(av.openai_http, "_linked", return_value=(None, None)):
            self.assertEqual(av.declared_domains(self._agent()), [])

    def test_declared_domains_resolves_short_name(self):
        from app import provider_store as ps
        from unittest import mock
        with mock.patch.object(ps, "models", return_value=[self.TEXT, self.VISION]):
            self.assertEqual(ps.domains_declared_of("conn", "vl"), ["text", "image"])
            self.assertEqual(ps.domains_declared_of("conn", "conn/vl"), ["text", "image"])
            self.assertEqual(ps.domains_declared_of("conn", "nope"), [])

    def test_model_options_carry_modality_labels(self):
        from unittest import mock
        from app.agent_providers import openai_http as oh
        with mock.patch.object(oh.provider_store, "provider_of", return_value=self.PROVIDER), \
                mock.patch.object(oh.provider_store, "model_of", return_value=self.TEXT), \
                mock.patch.object(oh.provider_store, "models",
                                  return_value=[self.TEXT, self.VISION]):
            rows = oh.model_options(self._agent())
        self.assertEqual([row["name"] for row in rows], ["chat", "vl"])
        self.assertEqual(rows[0]["domains_label"], ["文本"])
        self.assertTrue(rows[1]["vision"])
        self.assertIn("图片", rows[1]["domains_label"])


class EmbedEventTests(unittest.TestCase):
    """私用区信封：服务端工具的卡片事件借文本流透传，正文协议不受影响。"""

    def test_embed_roundtrip(self):
        from app import agent_protocol as proto
        parser = proto.ToolStreamParser()
        events = parser.feed(proto.embed_event(
            {"type": "step_done", "tool": "task_list"})) + parser.close()
        self.assertEqual(events[0]["type"], "step_done")
        self.assertEqual(events[0]["tool"], "task_list")

    def test_plain_text_and_tool_blocks_unaffected(self):
        from app import agent_protocol as proto
        parser = proto.ToolStreamParser()
        events = parser.feed("你好\n\n```agent-tool\n{\"tool\": \"node.get\"}\n```\n")
        events += parser.close()
        self.assertTrue(any(e.get("type") == "text" for e in events))
        self.assertTrue(any(e.get("type") == "step" for e in events))

    def test_embed_with_trailing_text(self):
        from app import agent_protocol as proto
        chunk = proto.embed_event({"type": "step"}) + "后续正文"
        parser = proto.ToolStreamParser()
        events = parser.feed(chunk) + parser.close()
        kinds = [e.get("type") for e in events]
        self.assertIn("step", kinds)
        self.assertIn("text", kinds)

    def test_embed_bad_json_dropped(self):
        from app import agent_protocol as proto
        parser = proto.ToolStreamParser()
        events = parser.feed("\uE000 not json \uE001") + parser.close()
        self.assertEqual([e for e in events if e.get("type") == "step_done"], [])

    def test_embed_unclosed_dropped_on_close(self):
        from app import agent_protocol as proto
        parser = proto.ToolStreamParser()
        events = parser.feed("\uE000 {\"type\": \"step\"}") + parser.close()
        self.assertEqual(events, [])


class ToolCallAccumulatorTests(unittest.TestCase):
    """流式 tool_calls 增量必须拼回去：arguments 是按字符分片的。"""

    def test_accumulate_splits_arguments(self):
        from app.agent_providers import openai_http as oh
        calls: dict = {}
        oh._accumulate_tool_calls({"tool_calls": [
            {"index": 0, "id": "c1",
             "function": {"name": "task_list", "arguments": '{"li'}}]}, calls)
        oh._accumulate_tool_calls({"tool_calls": [
            {"index": 0, "function": {"arguments": 'mit": 5}'}}]}, calls)
        self.assertEqual(calls[0]["name"], "task_list")
        self.assertEqual(calls[0]["id"], "c1")
        self.assertEqual(calls[0]["args"], '{"limit": 5}')

    def test_accumulate_multiple_indices(self):
        from app.agent_providers import openai_http as oh
        calls: dict = {}
        oh._accumulate_tool_calls({"tool_calls": [
            {"index": 1, "id": "b", "function": {"name": "task_get"}},
            {"index": 0, "id": "a", "function": {"name": "models_list"}}]}, calls)
        self.assertEqual(set(calls), {0, 1})

    def test_native_tools_flag(self):
        from app.agent_providers import openai_http as oh
        self.assertEqual(oh.native_tools({"native_tools": False}), [])
        rows = oh.native_tools({"capabilities": {"write": True}})
        self.assertTrue(rows)
        self.assertTrue(all(row["type"] == "function" for row in rows))


class AgentAttachmentTests(Base):
    """附件不只图片（2026-11-23）：文本读正文、视频抽帧、音频按声明走 input_audio。

    核心口径：**怎么送由模型声明的模态决定，送不出去的必须说清楚**。所以每个
    「没发出去」的分支都断言了那句人话，而不是只断言「没报错」。
    """

    def _input(self, name: str, data: bytes, kind: str = "file") -> dict:
        from app import config
        path = config.INPUT_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return {"name": name, "url": f"/assets/input/{name}", "kind": kind,
                "size": len(data)}

    # ---------------------------------------------------------------- 认类型

    def test_kind_of_falls_back_to_suffix(self):
        """上传接口一律给 kind=file，类型得靠后缀认，不然视频连抽帧都不做。"""
        from app import agent_files as af
        self.assertEqual(af.kind_of({"name": "分镜.mp4", "kind": "file"}), "video")
        self.assertEqual(af.kind_of({"name": "配音.mp3", "kind": "file"}), "audio")
        self.assertEqual(af.kind_of({"name": "剧本.txt", "kind": "file"}), "text")
        self.assertEqual(af.kind_of({"name": "a.png", "kind": "file"}), "image")
        # 文档单独一类：既要解正文（docx），也要能对 .doc/.pdf 说实话
        self.assertEqual(af.kind_of({"name": "a.pdf", "kind": "file"}), "doc")
        self.assertEqual(af.kind_of({"name": "提示词合集.docx", "kind": "file"}), "doc")
        self.assertEqual(af.kind_of({"name": "老稿.doc", "kind": "file"}), "doc")
        # 显式 kind 优先：剪贴板粘进来的图可能没有扩展名
        self.assertEqual(af.kind_of({"name": "blob", "kind": "image"}), "image")
        self.assertTrue(af.has_videos([{"name": "x.mov"}]))
        self.assertFalse(af.has_videos(None))

    # ---------------------------------------------------------------- 文本

    def test_text_attachment_reads_body(self):
        from app import agent_files as af
        item = self._input("剧本.txt", "第一场：雨夜，巷口。\n第二场：天台。".encode("utf-8"))
        rows = af.read_texts([item])
        self.assertEqual(len(rows), 1)
        self.assertIn("第一场", rows[0][1])

    def test_text_attachment_reads_gbk(self):
        """Windows 上的中文 txt / srt 常是 GBK：解不开就当二进制跳过，等于白传。"""
        from app import agent_files as af
        item = self._input("字幕.srt", "1\n00:00:01,000 --> 00:00:03,000\n下雨了\n".encode("gb18030"))
        rows = af.read_texts([item])
        self.assertEqual(len(rows), 1)
        self.assertIn("下雨了", rows[0][1])

    def test_text_is_truncated_by_budget(self):
        from app import agent_files as af
        with mock.patch.object(af, "MAX_FILE_CHARS", 10), \
                mock.patch.object(af, "MAX_TOTAL_TEXT_CHARS", 10):
            rows = af.read_texts([self._input("长.txt", ("甲" * 500).encode("utf-8"))])
        self.assertEqual(len(rows), 1)
        body = rows[0][1]
        # 正文按预算裁，但必须留下「后面还有」这句话：模型读半篇剧本当全篇，
        # 排出来的分镜会缺一半镜头，而这种错在成片前看不出来。
        self.assertTrue(body.startswith("甲" * 10))
        self.assertIn("只读到前 10 字", body)

    # ---------------------------------------------------------------- 文档

    def _docx(self, name: str, paragraphs: list[str]) -> dict:
        """造一个最小 docx：docx 就是「zip 里放 word/document.xml」。"""
        import zipfile
        import io as _io
        paras = "".join(
            "<w:p><w:r><w:t>%s</w:t></w:r></w:p>" % p.replace("&", "&amp;").replace("<", "&lt;")
            for p in paragraphs)
        xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
               '<w:body>%s</w:body></w:document>' % paras)
        buf = _io.BytesIO()
        with zipfile.ZipFile(buf, "w") as box:
            box.writestr("word/document.xml", xml)
        return self._input(name, buf.getvalue())

    def test_docx_attachment_reads_paragraphs(self):
        """剧本几乎都是 docx：读不到正文，等于用户白传一份 7000 字的稿子。"""
        from app import agent_files as af
        item = self._docx("剧本.docx", ["# 90秒CG打戏 · 第一段", "0-2秒 开局突袭", "禁止字幕"])
        rows = af.read_texts([item])
        self.assertEqual(len(rows), 1)
        body = rows[0][1]
        # 段落必须各占一行：全糊成一段，模型分不清哪句是时间轴、哪句是负面约束
        self.assertIn("# 90秒CG打戏 · 第一段\n0-2秒 开局突袭\n禁止字幕", body)

    def test_docx_unescapes_entities(self):
        from app import agent_files as af
        item = self._docx("a.docx", ["A & B", "x < y"])
        body = af.read_texts([item])[0][1]
        self.assertIn("A & B", body)
        self.assertIn("x < y", body)

    def test_docx_uses_doc_budget(self):
        """文档预算比纯文本宽：4000 字会把分镜稿的后半段（负面约束）全砍掉。"""
        from app import agent_files as af
        self.assertGreater(af.MAX_DOC_CHARS, af.MAX_FILE_CHARS)
        item = self._docx("长.docx", ["甲" * 6000])
        with mock.patch.object(af, "MAX_DOC_CHARS", 5000):
            body = af.read_texts([item])[0][1]
        self.assertTrue(body.startswith("甲" * 5000))

    def test_doc_and_pdf_say_how_to_fix(self):
        """.doc / .pdf 解不开就得说「另存为 docx」，不能沉默地只给个文件名。"""
        from app import agent_files as af
        items = [self._input("老稿.doc", b"\xd0\xcf\x11\xe0binary"),
                 self._input("说明.pdf", b"%PDF-1.4 binary")]
        rows = af.read_texts(items)
        self.assertEqual(rows, [])
        plan = af.describe(items)
        self.assertIn("另存为", plan["notes"]["老稿.doc"])
        self.assertIn("另存为", plan["notes"]["说明.pdf"])

    def test_broken_docx_is_not_reported_as_read(self):
        from app import agent_files as af
        item = self._input("坏.docx", b"not a zip at all")
        self.assertEqual(af.read_texts([item]), [])
        self.assertIn("解不开", af.describe([item])["notes"]["坏.docx"])

    def test_fit_docs_trims_body_not_the_question(self):
        """预算不够时裁附件正文，绝不裁用户那句提问——裁掉提问等于答非所问。"""
        from app.agent_providers import openai_http as oh
        text = "【附件正文】\n" + ("剧本内容\n" * 2000) + "\n\n帮我按这份稿子排三镜"
        out = oh._fit_docs(text, 3000)
        self.assertLess(len(out), len(text))
        self.assertIn("帮我按这份稿子排三镜", out)
        self.assertIn("字没读", out)
        # 没超预算就一个字都不动
        self.assertEqual(oh._fit_docs("短消息", 3000), "短消息")
        # 没有附件正文段时原样返回，交给 _messages 去报错（不能静默截断提问）
        plain = "问" * 500
        self.assertEqual(oh._fit_docs(plain, 100), plain)

    def test_text_files_are_budget_bound_not_count_bound(self):
        """个数不再拍上限（旧版 4 个）：预算够就全读，一份稿子都不该白传。

        真正该管的是字数——`budget` 给了就按它，没给才用兜底值；文件个数只有一个
        防呆值（一轮传几十个文件本身就反常）。
        """
        from app import agent_files as af
        self.assertGreaterEqual(af.MAX_TEXT_FILES, 12)
        items = [self._input(f"稿{i}.txt", b"abc") for i in range(5)]
        self.assertEqual(len(af.read_texts(items)), 5)

    def test_doc_budget_reads_whole_screenplay_when_model_window_is_big(self):
        """128K 窗口的模型：一份 3 万字的稿子要整份读进去，不能被常量卡在 1.4 万。"""
        from app import agent_files as af
        item = self._docx("长剧本.docx", ["甲" * 30000])
        rows = af.read_texts([item], budget=60000)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0][1]), 30000)          # 一个字都没被裁
        # 预算只够 3000 时按预算裁，并留下「后面还有」的说明
        short = af.read_texts([item], budget=3000)[0][1]
        self.assertLess(len(short), 4000)
        self.assertIn("没进上下文", short)

    # ---------------------------------------------------------------- 视频

    def test_video_without_vision_says_why_no_frames(self):
        from app import agent_files as af
        plan = af.describe([self._input("片段.mp4", b"not-a-real-mp4")], vision=False)
        self.assertEqual(plan["frames"], [])
        self.assertIn("看不了图", plan["notes"]["片段.mp4"])

    def test_video_with_vision_does_not_claim_frames_it_could_not_grab(self):
        """抽帧失败（没 ffmpeg / 文件解不开）也必须明说，不能说「已抽 3 帧」。"""
        from app import agent_files as af
        plan = af.describe([self._input("坏.mp4", b"not-a-real-mp4")], vision=True)
        note = plan["notes"]["坏.mp4"]
        self.assertTrue("抽帧失败" in note or "已抽" in note, note)
        self.assertEqual(len(plan["frames"]), 0)
        self.assertIn("抽帧失败", note)

    # ---------------------------------------------------------------- 音频

    def test_audio_needs_declared_domain(self):
        from app import agent_files as af
        plan = af.describe([self._input("配音.wav", b"RIFF0000")], audio=False)
        self.assertEqual(plan["audios"], [])
        self.assertIn("没勾「音频」", plan["notes"]["配音.wav"])

    def test_audio_unsupported_format_is_explained(self):
        from app import agent_files as af
        plan = af.describe([self._input("配音.m4a", b"0000")], audio=True)
        self.assertEqual(plan["audios"], [])
        self.assertIn("只支持 wav / mp3", plan["notes"]["配音.m4a"])

    def test_audio_part_only_wav_and_mp3(self):
        from app.agent_providers import openai_http as oh
        part = oh._audio_part("data:audio/wav;base64,QUJD")
        self.assertEqual(part["type"], "input_audio")
        self.assertEqual(part["input_audio"], {"data": "QUJD", "format": "wav"})
        self.assertIsNone(oh._audio_part("data:audio/m4a;base64,QUJD"))
        self.assertIsNone(oh._audio_part("data:image/png;base64,QUJD"))
        self.assertIsNone(oh._audio_part(""))

    def test_attach_media_puts_images_before_audio(self):
        from app.agent_providers import openai_http as oh
        messages = [{"role": "user", "content": "看看这段"}]
        ok = oh._attach_media(messages, ["data:image/jpeg;base64,AAA"],
                              ["data:audio/mp3;base64,QUJD"])
        self.assertTrue(ok)
        parts = messages[0]["content"]
        self.assertEqual([p["type"] for p in parts], ["text", "image_url", "input_audio"])
        # 只有认不出的音频时不要改成 parts 形状：改了等于发一个上游必拒的请求
        alone = [{"role": "user", "content": "嗨"}]
        self.assertFalse(oh._attach_media(alone, [], ["data:audio/m4a;base64,QUJD"]))
        self.assertEqual(alone[0]["content"], "嗨")

    def test_detach_media_keeps_text_and_writes_note(self):
        from app.agent_providers import openai_http as oh
        messages = [{"role": "user", "content": "看看这段"}]
        oh._attach_media(messages, ["data:image/jpeg;base64,AAA"], [])
        oh._detach_media(messages, "（这个模型没能接收图片）")
        self.assertIsInstance(messages[0]["content"], str)
        self.assertIn("没能接收图片", messages[0]["content"])
        self.assertIn("看看这段", messages[0]["content"])

    # ---------------------------------------------------------------- 组装

    def test_media_round_labels_every_image_it_sends(self):
        """正文里说「共 N 张」，标签就必须有 N 条：少一条就整体错位。"""
        from PIL import Image
        from app import config
        from app import routes_agent as ra
        item = self._input("参考图.png", b"")
        Image.new("RGB", (64, 36), (10, 20, 30)).save(config.INPUT_DIR / item["name"])
        with mock.patch.object(ra.agent_vision, "supports_images", return_value=True), \
                mock.patch.object(ra.agent_vision, "supports_audio", return_value=False):
            plan = ra._media_round({"id": "a1"}, "", [item], None)
        self.assertEqual(len(plan["images"]), 1)
        self.assertIn("共 1 张图", plan["image_note"])
        self.assertIn("图1 → 附件「参考图.png」", plan["image_note"])

    def test_media_round_reads_text_even_for_text_only_model(self):
        """纯文本模型也该读到剧本正文：文本能力和多模态能力是两件事。"""
        from app import routes_agent as ra
        item = self._input("剧本.txt", "雨夜，巷口，一个人。".encode("utf-8"))
        with mock.patch.object(ra.agent_vision, "supports_images", return_value=False), \
                mock.patch.object(ra.agent_vision, "supports_audio", return_value=False):
            plan = ra._media_round({"id": "a1"}, "", [item], None)
        self.assertEqual(plan["images"], [])
        self.assertEqual(plan["vision_note"], "", "没带图就别提看图的事")
        self.assertEqual(len(plan["plan"]["texts"]), 1)
        text = ra._compose_message("照这个剧本排三镜", [], [item], "", "", "", "",
                                   plan["plan"])
        self.assertIn("【附件正文】", text)
        self.assertIn("雨夜，巷口", text)
        self.assertIn("正文已读入", text, "清单里要说明这个文件的正文读了")
        self.assertIn("照这个剧本排三镜", text)

    def test_media_round_sends_audio_once_declared(self):
        from app import routes_agent as ra
        item = self._input("驱动音.wav", b"RIFF-0000")
        with mock.patch.object(ra.agent_vision, "supports_images", return_value=False), \
                mock.patch.object(ra.agent_vision, "supports_audio", return_value=True):
            plan = ra._media_round({"id": "a1"}, "", [item], None)
        self.assertEqual(len(plan["audios"]), 1)
        self.assertTrue(plan["audios"][0].startswith("data:audio/wav;base64,"))
        self.assertEqual(plan["plan"]["notes"]["驱动音.wav"], "音频已随本条消息附上")

    def test_media_round_switches_model_for_video(self):
        """带视频要按「能不能看图」挑模型：抽出来的帧得有人能看。"""
        from app import routes_agent as ra
        item = self._input("片段.mp4", b"not-a-real-mp4")
        with mock.patch.object(ra.agent_vision, "pick_model", return_value=("vl", "chat")), \
                mock.patch.object(ra.agent_vision, "supports_images", return_value=True):
            plan = ra._media_round({"id": "a1"}, "", [item], None)
        self.assertEqual(plan["model"], "vl")
        self.assertIn("切到 vl", plan["switch_note"])

    def test_use_catalog_matches_model_uses(self):
        """用途词表只有后端一份：漏一个 id，界面上就少一个勾选项还不报错。"""
        from app import provider_store
        self.assertEqual([row["id"] for row in provider_store.use_catalog()],
                         list(provider_store.MODEL_USES))
        for row in provider_store.use_catalog():
            self.assertTrue(row["label"] and row["short"], row)


class AgentContextBudgetTests(Base):
    """上下文预算跟模型官方窗口对齐（2026-11-23）：不再有写死的 2.4 万字上限。

    这组用例守的是三条口径：
      1. 窗口优先取模型行 / 上游目录声明，其次内置型号表，最后才是保守默认值；
      2. 用户手填的预算只能更小，不能大到超过窗口（超了就是一次必然的 400）；
      3. 认不出窗口时必须说清楚「这是估的、去哪儿填」，不能默默按 32K 砍稿子。
    """

    def test_window_prefers_model_row(self):
        from app import agent_context as ac, provider_store
        agent = {"provider_ref": "p1", "model_ref": "p1/m1"}
        with mock.patch.object(provider_store, "models",
                               return_value=[{"id": "p1/m1", "context_window": 200000}]):
            info = ac.window_of(agent, "m1")
        self.assertEqual(info["tokens"], 200000)
        self.assertEqual(info["source"], "model")

    def test_window_falls_back_to_official_table(self):
        """模型行没填就看名字：deepseek / claude / gemini 的官方窗口必须认出来。"""
        from app import agent_context as ac, provider_store
        with mock.patch.object(provider_store, "models", return_value=[]):
            self.assertEqual(ac.window_of({}, "deepseek-chat")["tokens"], 128000)
            self.assertEqual(ac.window_of({}, "claude-sonnet-4")["tokens"], 200000)
            self.assertEqual(ac.window_of({}, "gemini-2.5-pro")["tokens"], 1048576)
            # gpt-4.1 不能被 gpt-4 那条先吃掉（官方窗口 1,047,576）
            self.assertEqual(ac.window_of({}, "gpt-4.1-mini")["tokens"], 1_047_576)
            self.assertEqual(ac.window_of({}, "gpt-4o-mini")["tokens"], 128000)

    def test_unknown_model_is_honest_about_being_a_guess(self):
        from app import agent_context as ac, provider_store
        with mock.patch.object(provider_store, "models", return_value=[]):
            plan = ac.budget({}, "my-own-7b-local")
        self.assertEqual(plan["window"], ac.DEFAULT_WINDOW)
        self.assertEqual(plan["window_source"], "default")
        self.assertIn("模型接入", plan["note"], "认不出就得告诉用户去哪儿填")

    def test_two_screenplays_fit_on_128k_model(self):
        """两份一万多字的稿子 + 128K 窗口：必须整份进上下文。

        这是 2026-11-23 之前的真实故障：合计上限写死 16000 字，第二份稿子被砍到
        只剩开头几千字，助手照着半篇剧本排分镜，用户完全看不出来。
        """
        from app import agent_context as ac, routes_agent as ra
        from app import config
        from app.agent_providers import openai_http as oh

        def txt(name: str, body: str) -> dict:
            path = config.INPUT_DIR / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
            return {"name": name, "url": f"/assets/input/{name}", "kind": "file",
                    "size": len(body)}

        agent = {"id": "a1", "system_prompt": "你是分镜助手。"}
        tail = "最后一场：天台，收在雨里。"
        items = [txt("剧本A.txt", "第一场：雨夜，巷口，一个人推门进来。\n" * 600),
                 txt("剧本B.txt", "0-2秒 开局突袭，禁止字幕。\n" * 600 + tail)]
        plan = ra._media_round(agent, "deepseek-chat", items, None)
        self.assertEqual(len(plan["plan"]["texts"]), 2)
        total = sum(len(body) for _name, body in plan["plan"]["texts"])
        self.assertGreater(total, 20000, "两份稿子都该整份读进来（旧版合计上限 16000）")
        self.assertIn(tail, plan["plan"]["texts"][1][1], "第二份的段尾不能被砍掉")
        message = ra._compose_message("按这两份稿子写三镜", [], items, "", "", "", "",
                                      plan["plan"])
        budget = ac.budget(agent, "deepseek-chat", sample=message)
        self.assertGreater(budget["chars"], 100000, "128K 窗口的预算不该只有两万多字")
        self.assertEqual(oh._fit_docs(message, budget["chars"] - 3000), message,
                         "没超预算就一个字都不该裁")


        """手填 40 万字配 32K 窗口：只能按窗口来，否则发出去必然被上游顶回来。"""
        from app import agent_context as ac, provider_store
        with mock.patch.object(provider_store, "models", return_value=[]):
            free = ac.budget({"max_context_chars": 0}, "my-own-7b-local")
            pinned = ac.budget({"max_context_chars": 400000}, "my-own-7b-local")
            tight = ac.budget({"max_context_chars": 5000}, "my-own-7b-local")
        self.assertEqual(pinned["chars"], free["chars"])
        self.assertEqual(tight["chars"], 5000)

    def test_doc_budget_scales_with_window(self):
        """同一份稿子：128K 的模型能读十几万字，8K 的模型只能读万把字。"""
        from app import agent_context as ac, provider_store
        with mock.patch.object(provider_store, "models", return_value=[]):
            big = ac.doc_chars({}, "deepseek-chat")
            small = ac.doc_chars({}, "gpt-4")
        self.assertGreater(big, 150000)
        self.assertLess(small, 20000)
        self.assertGreaterEqual(small, ac.MIN_DOC_CHARS)

    def test_reserve_never_eats_the_window(self):
        from app import agent_context as ac, provider_store
        with mock.patch.object(provider_store, "models", return_value=[]):
            plan = ac.budget({"max_tokens": 32000}, "gpt-4")     # 8K 窗口却要 32K 输出
        self.assertLess(plan["reserve"], plan["window"])
        self.assertGreater(plan["tokens"], 0)

    def test_estimate_tokens_is_language_aware(self):
        from app import agent_context as ac
        cn = "他推门进来，雨声灌满了整条巷子。" * 6
        en = "He pushed the door open, and the rain filled the alley. " * 2
        # 同样长度的一串中文比英文贵得多：拿 len/2 这种固定系数算，中文必然超
        self.assertGreater(ac.estimate_tokens("甲" * 100),
                           3 * ac.estimate_tokens("a" * 100))
        # 「1 token 等于几个字符」：中文约 1.1，英文约 3.6 —— 方向不能反
        self.assertLess(ac.chars_per_token(cn), ac.chars_per_token(en))

    def test_budget_uses_content_ratio(self):
        """同一份 token 预算，中文能发 1.1 倍字、英文能发 3.6 倍字。

        用固定系数换算会出现两种错：英文稿子白扔一大半窗口，中文稿子直接撑爆
        （发出去被 400 顶回来）。所以预算必须看正文自身的语种比例。
        """
        from app import agent_context as ac, provider_store
        cn = "雨夜，巷口，一个人推门进来。" * 200
        en = "Rain at night. A man pushes the door open. " * 200
        with mock.patch.object(provider_store, "models", return_value=[]):
            a = ac.budget({}, "deepseek-chat", sample=cn)
            b = ac.budget({}, "deepseek-chat", sample=en)
        self.assertLess(a["chars"], b["chars"])
        self.assertLess(a["ratio"], b["ratio"])

    def test_overflow_detection_only_matches_context_errors(self):
        from app.agent_providers import openai_http as oh
        self.assertTrue(oh._is_context_overflow(
            400, '{"error":{"message":"maximum context length is 65536 tokens"}}'))
        self.assertTrue(oh._is_context_overflow(
            413, "request body too many tokens"))
        # Key 不对 / 模型名写错不能当成超限去重试，否则用户连等几次同样的失败
        self.assertFalse(oh._is_context_overflow(401, "invalid api key"))
        self.assertFalse(oh._is_context_overflow(404, "model not found"))
        self.assertFalse(oh._is_context_overflow(400, ""))

    def test_model_meta_reads_vendor_fields(self):
        """目录响应里各家字段名不同（OpenRouter 放 top_provider、vLLM 叫 max_model_len）。"""
        from app import model_protocol as mp
        meta = mp.model_meta({"data": [
            {"id": "a/one", "context_length": 128000, "top_provider": {"max_completion_tokens": 8192}},
            {"id": "b/two", "max_model_len": 32768},
            {"id": "c/three", "name": "three", "limits": {"context_window": 200000}},
            {"id": "d/four"},
        ]})
        self.assertEqual(meta["a/one"]["context_window"], 128000)
        self.assertEqual(meta["a/one"]["max_output"], 8192)
        self.assertEqual(meta["b/two"]["context_window"], 32768)
        self.assertEqual(meta["c/three"]["context_window"], 200000)
        self.assertNotIn("d/four", meta, "没有窗口信息的型号不该造一条空记录")

    def test_upsert_model_stores_window(self):
        """窗口写进模型行之后能被读回、能沿用、非法值收敛。

        这里把 providers.json 指到临时文件：写在共享数据目录里会漏进
        `/api/apps`（登记模型也是应用目录的一份），让后面的用例多数出一个应用。
        """
        from app import provider_store
        box = Path(tempfile.mkdtemp(prefix="ctx_providers_")) / "providers.json"
        with mock.patch.object(provider_store, "path", return_value=box):
            provider_store.upsert_provider({"id": "ctxp", "label": "ctx",
                                            "base": "http://127.0.0.1:9/v1",
                                            "auth": {"mode": "none"}})
            row = provider_store.upsert_model({"provider": "ctxp", "name": "demo",
                                               "context_window": 131072, "max_output": 8192})
            self.assertEqual(row["context_window"], 131072)
            self.assertEqual(row["max_output"], 8192)
            # 不传就是沿用原值；非法值收敛成 0（＝自动），不抛异常
            again = provider_store.upsert_model({"provider": "ctxp", "name": "demo"}, "ctxp/demo")
            self.assertEqual(again["context_window"], 131072)
            bad = provider_store.upsert_model({"provider": "ctxp", "name": "demo",
                                               "context_window": "不是数字"}, "ctxp/demo")
            self.assertEqual(bad["context_window"], 0)


class AgentApprovalTests(unittest.TestCase):
    """写操作审批引擎：三按钮决策 + 会话作用域 + fail-closed 超时。"""

    def setUp(self):
        from app import agent_approval as ap
        self.ap = ap
        ap.reset_for_test()

    def tearDown(self):
        self.ap.reset_for_test()

    def test_request_decide_accept(self):
        p = self.ap.new_request("a1", "generation_submit")
        out = self.ap.decide(p.request_id, self.ap.DECISION_ACCEPT)
        self.assertTrue(out["ok"])
        self.assertEqual(out["tool"], "generation_submit")

    def test_accept_for_session_grants_scope(self):
        p = self.ap.new_request("a1", "task_cancel")
        self.assertFalse(self.ap.is_granted("a1", "task_cancel"))
        self.ap.decide(p.request_id, self.ap.DECISION_ACCEPT_SESSION)
        self.assertTrue(self.ap.is_granted("a1", "task_cancel"))
        self.assertFalse(self.ap.is_granted("a2", "task_cancel"), "授权按助手隔离")

    def test_accept_once_does_not_grant(self):
        p = self.ap.new_request("a1", "generation_submit")
        self.ap.decide(p.request_id, self.ap.DECISION_ACCEPT)
        self.assertFalse(self.ap.is_granted("a1", "generation_submit"))

    def test_decline_is_a_valid_decision(self):
        p = self.ap.new_request("a1", "node_delete")
        out = self.ap.decide(p.request_id, self.ap.DECISION_DECLINE)
        self.assertTrue(out["ok"])
        self.assertFalse(self.ap.is_granted("a1", "node_delete"))

    def test_invalid_and_duplicate_decisions_rejected(self):
        p = self.ap.new_request("a1", "task_cancel")
        self.assertFalse(self.ap.decide(p.request_id, "maybe")["ok"])
        self.assertTrue(self.ap.decide(p.request_id, "accept")["ok"])
        self.assertFalse(self.ap.decide(p.request_id, "decline")["ok"], "不能重复决策")
        self.assertFalse(self.ap.decide("ap-nope", "accept")["ok"])

    def test_wait_fail_closed_on_timeout(self):
        import asyncio
        p = self.ap.new_request("a1", "generation_submit")
        async def run():
            self.ap.bind_event(p)          # Event 必须在 loop 内创建
            return await self.ap.wait_decision(p, timeout=0.01)
        self.assertEqual(asyncio.run(run()), self.ap.DECISION_DECLINE)

    def test_wait_gets_decision(self):
        import asyncio
        p = self.ap.new_request("a1", "task_cancel")
        async def run():
            self.ap.bind_event(p)
            async def decide_later():
                await asyncio.sleep(0.01)
                self.ap.decide(p.request_id, self.ap.DECISION_ACCEPT)
            asyncio.create_task(decide_later())
            return await self.ap.wait_decision(p, timeout=1.0)
        self.assertEqual(asyncio.run(run()), self.ap.DECISION_ACCEPT)

    def test_resolve_endpoint_contract(self):
        self.assertIn("/api/agents/approval", str(app.routes))
        p = self.ap.new_request("a1", "generation_submit")
        r = client.post("/api/agents/approval",
                        json={"request_id": p.request_id, "decision": "acceptForSession"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["ok"])
        self.assertTrue(self.ap.is_granted("a1", "generation_submit"))

    def test_approval_bad_request(self):
        r = client.post("/api/agents/approval", json={"decision": "accept"})
        self.assertEqual(r.status_code, 400)
        r2 = client.post("/api/agents/approval",
                              json={"request_id": "ap-x", "decision": "bogus"})
        self.assertEqual(r2.status_code, 400)

    def test_gate_emits_request_frame_before_waiting(self):
        """回归：approval_request 必须在挂起等决策之前就吐出，否则前端收不到卡、死锁超时。"""
        import asyncio, json
        from app.agent_providers import openai_http as oh
        ap = self.ap

        async def run():
            gen = oh._gate_write("task_cancel", {"task_id": "abc"}, "a1",
                                 {"mode": "request"})
            # 第一帧必须立刻可见（此时没人决策），且是 approval_request。
            ok, frame = await gen.__anext__()
            self.assertFalse(ok)
            self.assertIn('"type": "approval_request"', frame)
            rid = json.loads(frame.strip("\ue000\ue001"))["requestId"]
            # 消费者拿到请求帧后才提交决策，第二帧带最终放行结果。
            out = ap.decide(rid, ap.DECISION_ACCEPT)
            self.assertTrue(out["ok"])
            ok2, frame2 = await gen.__anext__()
            self.assertTrue(ok2)
            self.assertIn('"type": "approval_resolved"', frame2)

        asyncio.run(run())


class PromptAiTaskTests(Base):
    """节点提示词框的 AI 联动后端：任务校验 + 走已配置助手 + 六段式硬校验。"""

    SIX = ("subject_definitions:年轻女子，外貌、发型、服装完全按 <Picture 1>\n"
           "summary:女子在窗边唱歌\n"
           "retention_analysis:前 3 秒侧脸推近\n"
           "detailed_description:她抬手拨开窗帘\n"
           "overall_soundscape:室内混响\n"
           "non_diegetic_music:N/A")

    def _ref_png(self, name: str, size: tuple = (40, 60)) -> dict:
        """在临时 assets/input 里放一张真图，返回前端的 refs 项。"""
        from app import config

        (config.INPUT_DIR / name).write_bytes(png_bytes(size[0], size[1]))
        return {"kind": "picture", "url": "/assets/input/" + name, "name": name}

    def test_expand_sends_reference_pixels_and_facts(self):
        """扩写要把参考图真的送进模型 —— 只给文件名，模型就会照文字编场景。"""
        from app import agent_store, routes_prompt_ai

        aid = "ag-prompt-vision"
        agent_store.upsert({"id": aid, "name": "视觉模型", "type": "openai-http",
                            "base_url": "https://example.invalid/v1",
                            "models": ["m1-flash"]}, aid)
        seen = {}

        async def fake_stream(agent, message, history, model, context,
                              permission=None, images=None):
            seen["images"] = list(images or [])
            seen["context"] = context
            seen["message"] = message
            yield self.SIX

        try:
            with mock.patch.object(routes_prompt_ai.providers, "stream", fake_stream):
                res = client.post("/api/prompt-tasks", json={
                    "task": "expand", "prompt": "女孩唱歌",
                    "refs": [self._ref_png("mat-a.png")],
                    "provider": aid, "model": "m1-flash"})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(len(seen["images"]), 1)
            self.assertTrue(seen["images"][0].startswith("data:image/"), seen["images"][0][:40])
            self.assertIn("参考素材忠实原则", seen["context"])
            self.assertIn("40×60（竖幅）", seen["context"])
            self.assertIn("附图顺序", seen["message"])
            self.assertEqual(res.json()["refs"]["pictures"], 1)
            self.assertEqual(res.json()["warnings"], [])
        finally:
            agent_store.soft_delete(aid)

    def test_extra_instruction_is_sent_as_top_priority(self):
        """额外说明单独成块、声明为最高优先级，且不带时不能凭空出现。"""
        from app import agent_store, routes_prompt_ai

        aid = "ag-prompt-extra"
        agent_store.upsert({"id": aid, "name": "提示词模型", "type": "openai-http",
                            "base_url": "https://example.invalid/v1",
                            "models": ["m1"]}, aid)
        seen = {}

        async def fake_stream(agent, message, history, model, context,
                              permission=None, images=None):
            seen["message"] = message
            seen["context"] = context
            yield self.SIX

        extra = ("严格保留原文的黑色长直发、银色亮片上衣与灰色摄影棚，"
                 "只补镜头和动作，不新增人物、道具或场景")
        try:
            with mock.patch.object(routes_prompt_ai.providers, "stream", fake_stream):
                res = client.post("/api/prompt-tasks", json={
                    "task": "expand", "prompt": "女孩唱歌", "extra": extra,
                    "provider": aid, "model": "m1"})
                self.assertEqual(res.status_code, 200, res.text)
                self.assertIn("【用户额外说明（最高优先级", seen["message"])
                self.assertIn(extra, seen["message"])
                self.assertIn("优先于原文与以下所有默认规则", seen["context"])

                client.post("/api/prompt-tasks", json={
                    "task": "expand", "prompt": "女孩唱歌",
                    "provider": aid, "model": "m1"})
                self.assertNotIn("用户额外说明", seen["message"])

                client.post("/api/prompt-tasks", json={
                    "task": "expand", "prompt": "女孩唱歌", "extra": "约" * 2500,
                    "provider": aid, "model": "m1"})
                self.assertIn("约" * routes_prompt_ai.EXTRA_MAX, seen["message"])
                self.assertNotIn("约" * (routes_prompt_ai.EXTRA_MAX + 1), seen["message"])
        finally:
            agent_store.soft_delete(aid)

    def test_faith_rules_keep_user_scene_over_setting_sheet_backdrop(self):
        """四视图灰底只是展示底板，不能把用户说的「街上」写成摄影棚。"""
        from app import prompt_materials, routes_prompt_ai

        mats = [prompt_materials.Material(kind="picture", index=1, name="sheet.png",
                                          url="/assets/input/sheet.png", seen=True)]
        facts = prompt_materials.Facts(materials=mats, images=["data:image/png;base64,AA"])
        system = routes_prompt_ai._system("expand", "h3", "auto", "auto", facts)
        self.assertIn("角色设定图、四视图", system)
        self.assertIn("用户说街上就写街上", system)
        self.assertNotIn("优先于用户的文字描述", system)

        msg = routes_prompt_ai._user_message({"prompt": "街上自拍"}, "expand", "h3", facts)
        self.assertIn("纯色底板不是场景", msg)
        self.assertNotIn("场景/光线", msg)

    def test_expand_warns_when_model_cannot_see_images(self):
        """纯文本模型：不发明图（省一次 400 往返），但必须让用户知道看不见图。"""
        from app import agent_store, routes_prompt_ai

        aid = "ag-prompt-textonly"
        agent_store.upsert({"id": aid, "name": "纯文本", "type": "openai-http",
                            "base_url": "https://example.invalid/v1",
                            "models": ["plain-chat"]}, aid)
        seen = {}

        async def fake_stream(agent, message, history, model, context,
                              permission=None, images=None):
            seen["images"] = list(images or [])
            yield self.SIX

        try:
            with mock.patch.object(routes_prompt_ai.providers, "stream", fake_stream):
                res = client.post("/api/prompt-tasks", json={
                    "task": "expand", "prompt": "女孩唱歌",
                    "refs": [self._ref_png("mat-b.png")],
                    "provider": aid, "model": "plain-chat"})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(seen["images"], [])
            self.assertTrue(any("看不了图" in w for w in res.json()["warnings"]),
                            res.json()["warnings"])
        finally:
            agent_store.soft_delete(aid)

    def test_expand_retries_when_a_reference_is_unused(self):
        """接了两张图却只写 <Picture 1>：补一句话重来一次。"""
        from app import agent_store, routes_prompt_ai

        aid = "ag-prompt-retry"
        agent_store.upsert({"id": aid, "name": "视觉模型", "type": "openai-http",
                            "base_url": "https://example.invalid/v1",
                            "models": ["m1-flash"]}, aid)
        calls = []

        async def fake_stream(agent, message, history, model, context,
                              permission=None, images=None):
            calls.append(message)
            if len(calls) == 1:
                yield self.SIX
            else:
                yield self.SIX.replace("完全按 <Picture 1>",
                                       "完全按 <Picture 1> 与 <Picture 2>")

        try:
            with mock.patch.object(routes_prompt_ai.providers, "stream", fake_stream):
                res = client.post("/api/prompt-tasks", json={
                    "task": "expand", "prompt": "两人同框",
                    "refs": [self._ref_png("mat-c.png"), self._ref_png("mat-d.png", (50, 50))],
                    "provider": aid, "model": "m1-flash"})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(len(calls), 2)
            self.assertIn("漏掉了这些已接入的素材：P2", calls[1])
            self.assertIn("<Picture 2>", res.json()["text"])
            self.assertEqual(res.json()["warnings"], [])
        finally:
            agent_store.soft_delete(aid)

    def test_degrade_note_is_stripped_not_written_into_prompt(self):
        """上游「看不到图」的旁白必须剥掉，否则会被当成提示词写进框里。"""
        from app import routes_prompt_ai

        raw = ("（这个模型（plain-chat）没能接收图片，这一轮只看得到附件清单。"
               "换成支持视觉的模型（例如 deepseek-flash）就能直接看图。）\n\n" + self.SIX)
        clean, notes = routes_prompt_ai._strip_degrade(raw)
        self.assertEqual(clean, self.SIX)
        self.assertEqual(len(notes), 1)
        self.assertIn("没能接收图片", notes[0])

    def test_material_coverage_names_missing_refs(self):
        from app import prompt_materials

        facts = prompt_materials.collect([
            {"kind": "picture", "url": "/assets/input/a.png"},
            {"kind": "picture", "url": "/assets/input/b.png"},
            {"kind": "audio", "url": "/assets/input/c.wav"},
        ])
        self.assertEqual([m.index for m in facts.materials], [1, 2, 1])
        self.assertEqual(prompt_materials.coverage("主体按 <Picture 1>", facts), ["P2", "A1"])
        self.assertEqual(prompt_materials.coverage(
            "主体按 <Picture 1> 与 <Picture 2>，口型跟 <Audio 1>", facts), [])

    def test_empty_task_is_400(self):
        self.assertEqual(client.post("/api/prompt-tasks", json={}).status_code, 400)
        self.assertEqual(client.post("/api/prompt-tasks",
                                     json={"task": "expand", "prompt": "  "}).status_code, 400)
        self.assertEqual(client.post("/api/prompt-tasks",
                                     json={"task": "unknown", "prompt": "猫"}).status_code, 400)

    def test_expand_uses_configured_agent(self):
        from app import agent_store, routes_prompt_ai

        aid = "ag-prompt-expand"
        agent_store.upsert({"id": aid, "name": "提示词模型", "type": "openai-http",
                            "base_url": "https://example.invalid/v1", "models": ["m1"]}, aid)
        seen = {}

        async def fake_stream(agent, message, history, model, context, permission=None):
            seen["message"] = message
            seen["context"] = context
            seen["model"] = model
            seen["agent"] = agent.get("id")
            yield "一只猫在雨里"

        try:
            with mock.patch.object(routes_prompt_ai.providers, "stream", fake_stream):
                res = client.post("/api/prompt-tasks", json={
                    "task": "expand", "target": "image", "prompt": "猫 雨",
                    "provider": aid, "model": "m1"})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json()["text"], "一只猫在雨里")
            self.assertEqual(seen["agent"], aid)
            self.assertEqual(seen["model"], "m1")
            self.assertIn("原始提示词", seen["message"])
            self.assertIn("<Picture N>", seen["context"])
        finally:
            agent_store.soft_delete(aid)

    def test_expand_keeps_image_and_video_targets_apart(self):
        """图片节点不能收到视频口径（时长/台词/六段式），视频节点也不能收到图片口径。

        现场：图片节点点「AI 扩写」，出来的稿子带对白与镜头时长 —— 因为
        `_user_message` 对两种载体都发了「视频时长 N 秒；台词总量…」。
        """
        from app import agent_store, routes_prompt_ai

        aid = "ag-prompt-split"
        agent_store.upsert({"id": aid, "name": "提示词模型", "type": "openai-http",
                            "base_url": "https://example.invalid/v1", "models": ["m1"]}, aid)
        seen = []

        async def fake_stream(agent, message, history, model, context, permission=None):
            seen.append((context, message))
            # 六段式只对视频口径要：图片节点给一段自然语言就行
            yield self.SIX if routes_prompt_ai.SECTIONS[0] in context else "一只猫在雨里"

        try:
            with mock.patch.object(routes_prompt_ai.providers, "stream", fake_stream):
                img = client.post("/api/prompt-tasks", json={
                    "task": "expand", "target": "image", "prompt": "猫 雨",
                    "seconds": 5, "aspect": "1:1", "provider": aid, "model": "m1"})
                ctx, msg = seen[-1]
                self.assertEqual(img.status_code, 200, img.text)
                self.assertIn("静态画面", ctx)
                self.assertNotIn(routes_prompt_ai.SECTIONS[0], ctx)   # 图片不产六段式
                self.assertNotIn("视频时长", msg)
                self.assertNotIn("台词总量", msg)
                self.assertIn("画幅 1:1", msg)

                vid = client.post("/api/prompt-tasks", json={
                    "task": "expand", "target": "h3", "prompt": "猫 雨",
                    "seconds": 5, "aspect": "1:1", "provider": aid, "model": "m1"})
                ctx2, msg2 = seen[-1]
                self.assertEqual(vid.status_code, 200, vid.text)
                self.assertIn(routes_prompt_ai.SECTIONS[0], ctx2)
                self.assertIn("视频时长 5 秒", msg2)
                self.assertIn("台词总量", msg2)
        finally:
            agent_store.soft_delete(aid)

    def test_image_expand_ignores_audio_and_video_refs(self):
        """图片节点的素材清单只列图片：列着 .wav/.mp4 模型就会写口型与音轨。"""
        from app import agent_store, routes_prompt_ai

        aid = "ag-prompt-imgrefs"
        agent_store.upsert({"id": aid, "name": "提示词模型", "type": "openai-http",
                            "base_url": "https://example.invalid/v1", "models": ["m1"]}, aid)
        seen = {}

        async def fake_stream(agent, message, history, model, context, permission=None):
            seen["context"] = context
            seen["message"] = message
            yield "一只猫在雨里"

        try:
            with mock.patch.object(routes_prompt_ai.providers, "stream", fake_stream):
                res = client.post("/api/prompt-tasks", json={
                    "task": "expand", "target": "image", "prompt": "猫 雨",
                    "refs": [{"kind": "audio", "name": "theme.wav", "url": "/assets/input/theme.wav"},
                             {"kind": "video", "name": "clip.mp4", "url": "/assets/input/clip.mp4"}],
                    "provider": aid, "model": "m1"})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertNotIn("theme.wav", seen["message"])
            self.assertNotIn("clip.mp4", seen["message"])
            self.assertNotIn("theme.wav", seen["context"])
        finally:
            agent_store.soft_delete(aid)

    def test_adapt_forces_six_sections_and_translate_keeps_lang(self):
        from app import agent_store, routes_prompt_ai

        aid = "ag-prompt-adapt"
        agent_store.upsert({"id": aid, "name": "提示词模型", "type": "openai-http",
                            "base_url": "https://example.invalid/v1", "models": ["m1"]}, aid)
        adapted = ("前言不要保留\nsubject_definitions：猫\nsummary：雨中猫\n"
                   "retention_analysis：雨滴特写\ndetailed_description：猫走过水洼\n"
                   "overall_soundscape：雨声\nnon_diegetic_music：钢琴")
        seen = {}

        async def fake_stream(agent, message, history, model, context, permission=None):
            seen["context"] = context
            yield adapted if "六段式" in context else "A cat in the rain"

        try:
            with mock.patch.object(routes_prompt_ai.providers, "stream", fake_stream):
                res = client.post("/api/prompt-tasks", json={
                    "task": "adapt", "prompt": "猫在雨里", "seconds": 5,
                    "provider": aid, "model": "m1"})
            self.assertEqual(res.status_code, 200, res.text)
            text = res.json()["text"]
            self.assertNotIn("前言", text)
            for key in routes_prompt_ai.SECTIONS:
                self.assertIn(key + ":", text, key)

            with mock.patch.object(routes_prompt_ai.providers, "stream", fake_stream):
                res = client.post("/api/prompt-tasks", json={
                    "task": "translate", "prompt": "猫在雨里", "lang": "en",
                    "provider": aid, "model": "m1"})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json()["text"], "A cat in the rain")
            self.assertIn("英文", seen["context"])
        finally:
            agent_store.soft_delete(aid)


class AgentRichChatTests(Base):
    """富媒体会话：附件持久化 + 跨会话搜索 + 附件进模型输入。"""

    def test_thread_keeps_attachment_and_conclusion(self):
        from app import agent_threads

        canvas = "cnv-rich"
        agent = "ag-rich"
        tid = agent_threads.list_threads(canvas, agent)["current"]
        rows = [
            {"role": "user", "text": "看这段驱动音",
             "content": "看这段驱动音\n\n【用户本次上传的附件】\n- drive.wav（audio，12 B）",
             "attachments": [{"name": "drive.wav", "url": "/assets/input/drive.wav",
                              "kind": "audio", "size": 12, "comfy_name": "drive.wav"}]},
            {"role": "assistant", "text": "已经接上了。", "content": "已经接上了。",
             "conclusion": "已经接上了。",
             "steps": [{"tool": "prompt.set", "brief": "写入驱动音", "status": "done"}]},
        ]
        saved = agent_threads.save_messages(canvas, agent, rows, tid)
        self.assertEqual(saved, 2)
        loaded = agent_threads.load_messages(canvas, agent, tid)
        self.assertEqual(loaded[0]["text"], "看这段驱动音")
        self.assertEqual(loaded[0]["attachments"][0]["kind"], "audio")
        self.assertEqual(loaded[1]["conclusion"], "已经接上了。")
        self.assertEqual(loaded[1]["steps"][0]["tool"], "prompt.set")
        row = agent_threads.list_threads(canvas, agent)["threads"][0]
        self.assertIn("驱动音", row["title"], "标题要用用户原文，不是附件说明")

    def test_search_hits_message_and_attachment_name(self):
        from app import agent_threads

        canvas = "cnv-search"
        agent = "ag-search"
        tid = agent_threads.list_threads(canvas, agent)["current"]
        agent_threads.save_messages(canvas, agent, [
            {"role": "user", "text": "把夜景镜头做成 5 秒短片",
             "content": "把夜景镜头做成 5 秒短片"},
            {"role": "user", "text": "用这个参考图",
             "content": "用这个参考图\n\n【用户本次上传的附件】\n- 笑看人生_封面.png（image）",
             "attachments": [{"name": "笑看人生_封面.png", "url": "/assets/input/a.png",
                              "kind": "image", "size": 5}]},
        ], tid)
        by_text = agent_threads.search("夜景镜头")
        self.assertTrue(by_text["items"])
        self.assertEqual(by_text["items"][0]["thread_id"], tid)
        self.assertIn("夜景", by_text["items"][0]["snippet"])
        by_file = agent_threads.search("笑看人生_封面")
        self.assertTrue(by_file["items"])
        self.assertEqual(agent_threads.search("   ")["total"], 0)

    def test_chat_composes_attachment_digest(self):
        from app.routes_agent import _attachment_digest, _compose_message

        text = _compose_message("用这段音", [], [
            {"name": "drive.wav", "kind": "audio", "size": 12,
             "url": "/assets/input/drive.wav", "comfy_name": "drive.wav"}])
        self.assertIn("【用户本次上传的附件】", text)
        self.assertIn("ComfyUI 文件名：drive.wav", text)
        self.assertIn("用这段音", text)
        self.assertEqual(_attachment_digest("bad"), "")

    def test_pdf_upload_is_accepted_as_file(self):
        resp = client.post("/api/upload", files={"files": ("说明.pdf", b"%PDF-1.4 test", "application/pdf")})
        self.assertEqual(resp.status_code, 200, resp.text)
        row = resp.json()["files"][0]
        # 文档单独一类（2026-11-23）：前端据此显示「文档」图标，助手据此去解正文，
        # 而不是当成「读不到的其它文件」只报个文件名。
        self.assertEqual(row["kind"], "doc")
        self.assertTrue(row["url"].startswith("/assets/input/"))
        self.assertFalse(row["comfy_ready"], "文档不该白跑一次 ComfyUI 转投")


class GlobalAgentInjectionTests(Base):
    """全局助手在所有页面挂载，且遵守 R16（版本戳唯一来源）。"""

    def test_all_pages_inject_global_agent(self):
        for path in ("/", "/h3", "/apps", "/settings", "/tasks", "/canvas-list.html"):
            resp = client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertIn("global-agent.js", resp.text, path + " 没注入全局助手")
            self.assertIn("save-file.js", resp.text, path + " 没注入统一另存为模块")

    def test_injected_ref_has_version_stamp(self):
        html = client.get("/").text
        m = re.search(r'/static/js/global-agent\.js\?v=([^"\s]+)', html)
        self.assertIsNotNone(m, "注入的脚本引用缺版本戳")
        self.assertEqual(m.group(1), client.get("/api/edition").json()["asset_version"])
        m2 = re.search(r'/static/js/save-file\.js\?v=([^"\s]+)', html)
        self.assertIsNotNone(m2, "统一另存为脚本缺版本戳")
        self.assertEqual(m2.group(1), m.group(1), "全局脚本戳必须一致")


class UnifiedSaveBehaviorTests(unittest.TestCase):
    """save-file.js 三路分流的真实行为（node 模拟 DOM/bridge，非文本断言）。"""

    JS = ROOT / "static/js/save-file.js"

    def _run(self, setup, body):
        script = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
""" + setup + r"""
vm.runInThisContext(src);
(async () => {""" + body + r"""
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""
        proc = subprocess.run(
            ["node", "-e", script, str(self.JS)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout

    def _base_env(self):
        # 最小 DOM：toast 元素 + addEventListener 收集委托 + FileReader/fetch 桩
        return r"""
const calls = { saveTextAs: [], picker: [], clicks: [], listeners: {} };
global.document = {
  getElementById: () => ({ textContent: '', classList: { toggle(){}, add(){}, remove(){} } }),
  createElement: () => ({ set href(v){ this._h=v; }, get href(){ return this._h; },
                          set download(v){ this._d=v; }, click(){ calls.clicks.push(this._d); }, remove(){} }),
  body: { appendChild(){}, },
  addEventListener: (type, fn, cap) => { calls.listeners[type] = { fn, cap }; }
};
global.window = {
  TingyinSave: undefined,
  __TINGYIN_CANVAS_DESKTOP__: {
    saveTextAs: (o) => { calls.saveTextAs.push(o); return Promise.resolve('C:\\out\\f.json'); }
  }
};
global.FileReader = class {
  readAsDataURL(blob) {
    blob.text().then(t => {
      this.result = 'data:application/octet-stream;base64,' + Buffer.from(t).toString('base64');
      this.onload();
    });
  }
};
global.Blob = class {
  constructor(parts){ this.parts = parts; }
  text(){ return Promise.resolve(this.parts.map(String).join('')); }
};
global.fetch = () => Promise.reject(new Error('不该走 fetch'));
global.URL = { createObjectURL: () => 'blob:x', revokeObjectURL(){} };
"""

    def test_desktop_uses_native_dialog_with_base64(self):
        out = self._run(self._base_env(), r"""
      const b = new Blob(['hello-binary']);
      await window.TingyinSave.blob(b, '图:片?.png');
      assert.strictEqual(calls.saveTextAs.length, 1, '桌面必须调原生另存为');
      const o = calls.saveTextAs[0];
      assert.strictEqual(o.encoding, 'base64');
      assert.strictEqual(o.extension, 'png');
      assert.strictEqual(o.defaultName, '图_片_.png', 'Windows 非法字符要清洗');
      assert.strictEqual(Buffer.from(o.content, 'base64').toString(), 'hello-binary');
      assert.strictEqual(calls.clicks.length, 0, '原生成功不该落兜底下载');
      console.log('OK desktop');
""")
        self.assertIn("OK desktop", out)

    def test_cancel_is_silent(self):
        env = self._base_env().replace(
            "return Promise.resolve('C:\\\\out\\\\f.json');", "return Promise.resolve(null);")
        out = self._run(env, r"""
      await window.TingyinSave.blob(new Blob(['x']), 'a.json');
      assert.strictEqual(calls.saveTextAs.length, 1);
      assert.strictEqual(calls.clicks.length, 0, '用户取消不该偷偷下载');
      console.log('OK cancel');
""")
        self.assertIn("OK cancel", out)

    def test_browser_uses_file_system_access(self):
        env = self._base_env().replace(
            "__TINGYIN_CANVAS_DESKTOP__: {\n    saveTextAs: (o) => { calls.saveTextAs.push(o); return Promise.resolve('C:\\\\out\\\\f.json'); }\n  }",
            "__TINGYIN_CANVAS_DESKTOP__: null")
        env += r"""
global.window.showSaveFilePicker = (o) => {
  calls.picker.push(o);
  return Promise.resolve({ createWritable: async () => ({ write: async (b) => { calls.clicks.push('written:'+await b.text()); }, close: async () => {} }) });
};
"""
        out = self._run(env, r"""
      await window.TingyinSave.text('{"a":1}', 'workflow.json');
      assert.strictEqual(calls.picker.length, 1, '浏览器应弹 File System Access');
      assert.strictEqual(calls.picker[0].suggestedName, 'workflow.json');
      assert.strictEqual(calls.saveTextAs.length, 0, '浏览器不该调桌面命令');
      assert.strictEqual(calls.clicks[0], 'written:{"a":1}');
      console.log('OK browser');
""")
        self.assertIn("OK browser", out)

    def test_delegation_intercepts_anchor_download(self):
        env = self._base_env().replace(
            "global.fetch = () => Promise.reject(new Error('不该走 fetch'));",
            "global.fetch = () => Promise.resolve({ ok: true, blob: async () => new Blob(['img']) });")
        out = self._run(env, r"""
      const handler = calls.listeners.click;
      assert.ok(handler && handler.cap === true, '必须用捕获阶段抢在默认下载前');
      const fake = {
        closest: (sel) => sel === 'a[download]' ? {
          __tySaveHandled: undefined,
          getAttribute: (k) => k === 'href' ? '/api/view?filename=产物%20A.png' : '产物 A.png'
        } : null
      };
      let prevented = false;
      handler.fn({ target: fake, preventDefault: () => { prevented = true; } });
      await new Promise(r => setTimeout(r, 10));
      assert.strictEqual(prevented, true, '要阻止默认静默下载');
      assert.strictEqual(calls.saveTextAs.length, 1, '拦截后走原生另存为');
      assert.strictEqual(calls.saveTextAs[0].defaultName, '产物 A.png');
      console.log('OK delegate');
""")
        self.assertIn("OK delegate", out)


class ModelApplyTests(unittest.TestCase):
    """换模型必须落到生成真正读的字段：workflow / customModel / imageModel。

    只写 customModel 是「二级假成功」：生成只认 workflow，标签换了、实际还跑旧模板。
    实测现场：画布 0559926 的 model=builtin/h3-lipsync-anchor，workflow 仍是 WF-14。
    """

    def _bridge(self):
        import importlib.util

        path = ROOT / "scripts/listening_bridge.py"
        spec = importlib.util.spec_from_file_location("listening_bridge_apply", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _catalog(self):
        return {"presets": {"groups": [{"models": [
            {"id": "builtin/h3-lipsync", "label": "口型贴轨",
             "workflow": "canvas/WF-14-h3-lipsync-canvas.json"},
            {"id": "builtin/h3-lipsync-anchor", "label": "口播锚点",
             "workflow": "canvas/WF-16-h3-lipsync-anchor.json"},
            {"id": "rh-web/123", "label": "云端双采", "workflow": ""},
        ]}]}}

    def test_builtin_model_swaps_workflow_and_drops_custom(self):
        mod = self._bridge()
        node = {"type": "minimax", "workflow": "canvas/WF-14-h3-lipsync-canvas.json",
                "customModel": {"id": "builtin/h3-lipsync", "kind": "video"}}
        with mock.patch.object(mod, "request_json", return_value=self._catalog()):
            mod.apply_model(node, "builtin/h3-lipsync-anchor")
        self.assertEqual(node["workflow"], "canvas/WF-16-h3-lipsync-anchor.json")
        self.assertNotIn("customModel", node, "本地模板写 customModel 会让参数条整排让位")
        self.assertNotIn("model", node, "别把模型写回没人读的 n.model 当「成功」")

    def test_cloud_model_lands_on_custom_model(self):
        mod = self._bridge()
        node = {"type": "minimax", "workflow": "canvas/WF-14-h3-lipsync-canvas.json"}
        with mock.patch.object(mod, "request_json", return_value=self._catalog()):
            mod.apply_model(node, "rh-web/123")
        self.assertEqual(node["customModel"]["id"], "rh-web/123")
        self.assertEqual(node["customModel"]["label"], "云端双采")
        self.assertEqual(node["workflow"], "canvas/WF-14-h3-lipsync-canvas.json",
                         "没有 workflow 的云端模型不该改本地模板")

    def test_image_model_keeps_image_field(self):
        mod = self._bridge()
        node = {"type": "image", "imageModel": "moss-t2i"}
        mod.apply_model(node, "qwen-edit")
        self.assertEqual(node["imageModel"], "qwen-edit")
        self.assertNotIn("workflow", node)


class ExecPoolDeadEndpointTests(Base):
    """探测失败的端点不能被 least_queue 判成「最空闲」。

    线上实测：本机端口写错 + 云端实例未启动时，三个端点全探不到，
    每个都记 0，调度器于是每次挑一台连不上的机器，用户看到
    「ComfyUI 返回 503：您的实例可能正在启动中」和 10061 交替出现。
    """

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def _patch_httpx(self, dead_urls):
        class _Client:
            def __init__(self, base_url="", timeout=None, trust_env=True, **kw):
                self.base_url = base_url

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get(self, path):
                if self.base_url in dead_urls:
                    raise OSError("[WinError 10061] 目标计算机积极拒绝")
                # 健康端点排了 3 条：仍然应该选中它
                return ExecPoolDeadEndpointTests._Resp(
                    {"queue_running": [1], "queue_pending": [1, 2]})

        return mock.patch("app.exec_pool.httpx.Client", _Client)

    def _pool(self):
        from app import exec_pool
        cfg = exec_pool.normalize({
            "enabled": True, "mode": "thread", "load_policy": "least_queue",
            "probe_remote": True,
            "endpoints": [
                {"id": "ep-good", "url": "http://127.0.0.1:8189", "enabled": True},
                {"id": "ep-dead", "url": "http://127.0.0.1:8188", "enabled": True},
            ],
        })
        return exec_pool.Pool("builtin.comfyui", cfg)

    def test_least_queue_skips_unreachable_endpoint(self):
        pool = self._pool()
        with self._patch_httpx({"http://127.0.0.1:8188"}):
            hits = [pool.select()["id"] for _ in range(4)]
        self.assertEqual(hits, ["ep-good"] * 4, hits)

    def test_dead_penalty_beats_local_queue(self):
        from app import exec_pool
        pool = self._pool()
        pool.state["ep-good"]["running"] = 5  # 健康端点很忙，也不该让位给掉线的
        with self._patch_httpx({"http://127.0.0.1:8188"}):
            self.assertEqual(pool.select()["id"], "ep-good")
            self.assertEqual(exec_pool.DEAD_PENALTY, 10 ** 6)


class ComposeAudioTrackTests(unittest.TestCase):
    """合成台的「整片音轨」：声明、解析、前端接线三处必须同时成立。

    回归背景（2026-11-20）：两段视频各自带音轨拼在一起时，接缝处响度会跳
    （第 2 段是模型生成的音频，不是原唱）。解法是让合成台支持整片换成一条
    音轨（母带版）。这类能力最容易「后端加了、声明没加」或「声明加了、
    前端没送」——三处任一漏掉，界面看着有参数、实际还是各段原音轨。
    """

    def test_audio_step_is_a_first_class_op(self):
        from app import routes_canvas_tools as R
        self.assertIn("audio", R.STEP_OPS)
        self.assertEqual(R._parse_step("audio"), {"op": "audio"})
        self.assertEqual(R._parse_step({"op": "audio"})["op"], "audio")
        # 非法 op 仍要被丢掉，别因为加了 audio 就放宽白名单
        self.assertIsNone(R._parse_step("audio|rm -rf"))

    def test_both_declarations_carry_audio_fields_and_step(self):
        """类型目录与工具包配方是两份文件，字段/步骤必须一致。"""
        root = pathlib.Path(__file__).resolve().parent.parent
        decl = json.loads((root / "data/canvas-node-types/local.video-compose.json")
                          .read_text(encoding="utf-8"))["types"][0]
        tool = json.loads((root / "data/canvas-tools/local.video-compose/manifest.json")
                          .read_text(encoding="utf-8"))["node"]
        for item in (decl, tool):
            keys = {f["key"] for f in item["fields"]}
            self.assertTrue({"audio", "audio_from", "audio_mode", "audio_fit"} <= keys, keys)
            self.assertIn("audio", item["ports"]["in"])
            bind = item["runtime"]["bind"]
            for k in ("params.audio", "params.audio_from", "params.audio_mode",
                      "params.audio_fit"):
                self.assertIn(k, bind)
        ops = [s.get("op") if isinstance(s, dict) else s for s in decl["x-compose"]["steps"]]
        self.assertIn("audio", ops)
        self.assertLess(ops.index("join"), ops.index("audio"),
                        "音轨要在拼接之后换：拼接前换会被各段音轨覆盖")

    def test_frontend_sends_audio_and_wired_track(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        js = (root / "static/js/canvas-compose-card.js").read_text(encoding="utf-8")
        self.assertIn("function wiredAudio", js)
        self.assertIn("function audiosOfNode", js)
        for key in ("audio: wiredAudio(n)", "audio_from:", "audio_mode:"):
            self.assertIn(key, js, f"合成请求缺 {key}")
        self.assertIn("wiredAudio(n)", js.split("function composeSig")[1].split("function clipLimitOf")[0],
                      "签名必须含音轨，否则换音轨不会触发重拼")

    def test_compose_has_rerun_guard(self):
        """同一份内容反复提交必须熔断。

        实测（2026-11-20 16:01）：签名不收敛时前端会在 15 秒里连续产出 15 个
        8MB 成片，共 146MB；而且后一次 abort 前一次，节点永远拿不到结果、
        签名永远落定不下来 —— 自己把自己推进死循环。
        """
        root = pathlib.Path(__file__).resolve().parent.parent
        js = (root / "static/js/canvas-compose-card.js").read_text(encoding="utf-8")
        self.assertIn("_ccGuard", js, "重新合成要有熔断计数")
        self.assertIn("guard tripped", js, "熔断要留一条 console 线索")
        self.assertIn("guard.count > 3", js, "要有一个明确的次数闸门")
        self.assertIn("10000", js, "熔断窗口要落在 10 秒量级")

    def test_compose_does_not_resubmit_the_same_content(self):
        """同内容在途时不许再排一次。

        回归背景（2026-11-22 用户）：节点报「同一份素材在 10 秒内重复合成 4 次
        （内容签名没收敛）」。根因不是签名乱跳，是 `_ccComposedSig` 只在上一次
        **成功**后才落定：合成要十几秒，期间任何一次扫描（点一下画布就会扫）
        都判定「签名没算过」，排一轮新的并把在途那次 abort 掉 —— 结果永远回不来，
        签名永远落不定，4 轮/10 秒自己喂自己。熔断只是把死循环停下来，不是修。
        """
        root = pathlib.Path(__file__).resolve().parent.parent
        js = (root / "static/js/canvas-compose-card.js").read_text(encoding="utf-8")
        self.assertIn("function needsCompose", js, "重提闸门要收成一个判定")
        gate = js.split("function needsCompose")[1].split("function retryCompose")[0]
        self.assertIn("f.ctl && f.sig === sig", gate, "同内容在途必须挡住")
        self.assertIn("_ccComposedSig === sig", gate, "已出片的签名不该再排")
        self.assertIn("_ccFail", gate, "同一份内容失败后不该自动撞第二遍")
        # 提交时要把签名记到在途请求上，否则上面那条判断永远为假
        self.assertIn("f.sig = sig", js, "在途请求要带签名")
        # 成功/失败都要落定，失败要留痕（以前失败不留痕 → 扫一次排一次）
        self.assertIn("n.composeOutSig = sig", js, "成功签名要落盘，刷新后不重拼")
        self.assertIn("n._ccFail = { sig: sig", js, "失败要按签名记账")

    def test_removed_clip_stays_removed(self):
        """点 × 剔掉的片段不能又被 syncClips 加回来。

        composeClips 是「连线 + 排序」的结果，× 只删顺序表，下一次 sync 会按连线
        重新补上 —— 用户看到片段删不掉，同时每剔一次都触发一轮重拼。
        """
        root = pathlib.Path(__file__).resolve().parent.parent
        js = (root / "static/js/canvas-compose-card.js").read_text(encoding="utf-8")
        self.assertIn("composeHidden", js, "剔除要记账，否则连线会把它补回来")
        sync = js.split("function syncClips")[1].split("/* 从一条上游连线源节点")[0]
        self.assertIn("hidden[v.url]", sync, "同步时要跳过用户剔除过的片段")

    def test_preview_hands_off_between_two_videos(self):
        """两段之间的顿感来自「换 src → 清画面 → 重解首帧」。

        单块 video 切段必黑一帧到几百毫秒；改成两块叠放轮转：后台先 preload
        并 seek 到 0，前台播到只剩 HANDOFF 时暂停、后台 play() 落地再换前后景。
        """
        root = pathlib.Path(__file__).resolve().parent.parent
        js = (root / "static/js/canvas-compose-card.js").read_text(encoding="utf-8")
        deck = js.split("function buildDeck")[1].split("function startClip")[0]
        self.assertEqual(deck.count('<video class="cc-pv'), 2, "预览要两块 video 才轮得起来")
        self.assertIn("function handoff", js)
        self.assertIn("function primeNext", js, "下一段要提前预解首帧")
        self.assertIn("requestAnimationFrame", js, "接缝要按帧判定，不能等 ended")
        self.assertIn("HANDOFF", js)
        # 后台提前 play 等于偷偷剪掉开头，禁止
        primed = js.split("function primeNext")[1].split("function handoff")[0]
        self.assertNotIn(".play()", primed, "预加载只 load + seek，不许提前播")

    def test_preview_plays_the_finished_output_when_it_is_current(self):
        """成片和当前时间线一致时直接播成片 —— 一条文件，根本没接缝。

        串播器再快也只是「切段不黑屏」，接缝仍要一两帧；成片本身是连续的，
        这才是真「无缝」。只有成片过期（改了顺序/参数）时才退回串播。
        """
        root = pathlib.Path(__file__).resolve().parent.parent
        js = (root / "static/js/canvas-compose-card.js").read_text(encoding="utf-8")
        self.assertIn("function previewList", js)
        seg = js.split("function previewList")[1].split("function listOf")[0]
        self.assertIn("_ccComposedSig === composeSig", seg, "成片必须和当前时间线对得上")
        self.assertIn("_ccMode !== 'seq'", seg, "用户点了某段就留在串播模式")
        self.assertIn("n._ccMode = 'out'", js, "出片成功要切回成片预览")
        self.assertIn("fresh2._ccMode = 'seq'", js, "点时间线某段要切到串播")
        css = (root / "static/css/canvas-compose-card.css").read_text(encoding="utf-8")
        self.assertIn(".cc-pv.on{z-index:2}", css, "前后景只靠 z-index 切")
        self.assertNotIn("opacity:0", css.split(".cc-pv{")[-1].split("}")[0],
                         "后台不能设全透明：会被当遮挡物跳过合成，切过去要重起管线")

    def test_normalize_aligns_clip_length_to_whole_frames(self):
        """时长对齐到整帧：接缝空一格的根在这里。

        实测（2026-11-22）：1.7s（30fps）+ 1.3s 两段转 24fps 拼接，接缝处视频
        帧间隔 75ms 而不是 41.7ms —— 上一段最后半帧被 -shortest 截掉，下一段
        从自己的 0 起算，中间空一格，看起来就是「卡一下」。
        """
        from app import routes_canvas_tools as R
        root = pathlib.Path(__file__).resolve().parent.parent
        probe = root / "tests" / "_ffprobe_stub.mp4"

        class _Stub:
            @staticmethod
            def probe_duration(p):
                return 1.7

        old = R.media_tools.probe_duration
        R.media_tools.probe_duration = _Stub.probe_duration
        try:
            self.assertAlmostEqual(R._aligned_duration(probe, 24), 41 / 24, places=6)
            self.assertAlmostEqual(R._aligned_duration(probe, 30), 51 / 30, places=6)
            self.assertEqual(R._aligned_duration(probe, 0), 41 / 24, "fps 非法按 24 算")
        finally:
            R.media_tools.probe_duration = old

        src = (root / "app/routes_canvas_tools.py").read_text(encoding="utf-8")
        body = src.split("def _normalize")[1].split("def _concat_copy")[0]
        self.assertIn("_aligned_duration", body, "归一化要按整帧收口")
        self.assertIn("apad,atrim=0:", body, "音轨也要收口到同一长度")

    def test_concat_reencodes_so_the_join_has_no_gap(self):
        """硬接改用 concat 滤镜重编码，流拷贝只当兜底。

        concat demuxer + `-c copy` 保留每段自己的时间戳网格：只要某段时长不是
        整帧、或音轨末尾不是 AAC 帧整数倍，接缝就重出一帧/丢一帧（实测视频空
        75ms 一格、音频多一个同 pts 包）。滤镜重编码是一条连续时间轴。
        """
        root = pathlib.Path(__file__).resolve().parent.parent
        src = (root / "app/routes_canvas_tools.py").read_text(encoding="utf-8")
        body = src.split("def _concat(")[1].split("def _xfade")[0]
        self.assertIn("concat=n=", body, "要走 concat 滤镜")
        self.assertIn("_concat_copy", body, "滤镜失败才退回流拷贝")
        self.assertNotIn('"-c", "copy"', body, "主路径不许再做流拷贝")
        # 单段没有接缝，直接搬文件，不白编一遍
        self.assertIn("shutil.copyfile", body.split("if len(norms) == 1")[1])

    def test_mux_keeps_video_length_not_audio_length(self):
        """音频比片短时不能把视频一起截短（-shortest 的经典陷阱）。"""
        root = pathlib.Path(__file__).resolve().parent.parent
        src = (root / "app/routes_canvas_tools.py").read_text(encoding="utf-8")
        body = src.split("def _mux_audio")[1].split("\ndef ")[0]
        self.assertIn("apad", body)
        self.assertIn("atrim", body)
        self.assertIn('"-c:v", "copy"', body, "只换音轨不该重编码视频")

    def test_audio_fit_registry_and_tail_takeover(self):
        """音轨铺不满片长时的四种取舍必须都可达，默认走「原声接管」。

        实测（2026-11-20，笑看人间 25.124s 母带从 8.95s 起只剩 16.174s、片长
        20.759s）：补静音会在 16.2s 处掉到 -120dB；尾段重复会让母带已经衰减到
        -22dB 的结尾重新涨回 -10dB（假结尾）。只有 tail 是：音乐播到尽头，
        再由原片同期声接管，全片都有真实素材。
        """
        from app import routes_canvas_tools as R
        self.assertEqual(set(R.AUDIO_FITS), {"tail", "pad", "extend", "loop"})
        self.assertEqual(R._audio_fit(""), "tail", "没写就按原声接管")
        self.assertEqual(R._audio_fit("tail"), "tail")
        self.assertEqual(R._audio_fit("silence"), "pad", "别名要能落到 pad")
        self.assertEqual(R._audio_fit("fill"), "tail")
        self.assertEqual(R._audio_fit("rm -rf"), "tail", "非法值退回安全默认，别抛")

        root = pathlib.Path(__file__).resolve().parent.parent
        src = (root / "app/routes_canvas_tools.py").read_text(encoding="utf-8")
        body = src.split("def _mux_audio")[1].split("\ndef ")[0]
        self.assertIn("[0:a]atrim=", body, "tail 要取原片自带音轨")
        self.assertIn("acrossfade", body, "交接处必须交叉淡化，不能硬切")
        self.assertIn("_has_audio(merged)", body, "原片没音轨时要退回补静音")
        self.assertIn('fit = "pad"', body, "mix 已混过原声，不能再让原声接管一次")
        step = src.split('elif op == "audio"')[1].split('elif op == "subtitle"')[0]
        self.assertIn("audio_fit", step, "step 解释器要认 body.audio_fit")
        self.assertIn("fit=fit, fade=fade", step)

        js = (root / "static/js/canvas-compose-card.js").read_text(encoding="utf-8")
        self.assertIn("audio_fit: String(param(n, 'audio_fit', 'tail')", js,
                      "合成请求没送 audio_fit")
        self.assertIn("param(n, 'audio_fit', 'tail')", js.split("function composeSig")[1]
                      .split("function clipLimitOf")[0], "签名要含 audio_fit，否则改策略不重拼")


class AudioTrimTests(unittest.TestCase):
    """音频素材的裁剪：入口、后端切法、以及「素材卡不该有提示词面板」。

    回归背景（2026-11-20 用户）：「音频素材怎么还有提示词框，怎么才能裁剪音频」。
    音频卡在画布上就是一条素材（<audio controls>），但当时既没有右键工具，也没有
    裁剪入口——第二段素材是命令行 ffmpeg 切的；而面板一旦在别的节点上开着，
    点音频卡会把面板重渲染成它，于是露出一个「提示词」框。
    """

    def setUp(self):
        self.root = pathlib.Path(__file__).resolve().parent.parent

    def test_trim_route_is_registered(self):
        from app.routes_media import router as media_router
        paths = {(r.path, m) for r in media_router.routes
                 for m in getattr(r, "methods", set())}
        self.assertIn(("/api/media/audio-trim", "POST"), paths)
        # 挂载在 main.py 一次（路由按域拆模块，别只声明不 include）
        main_src = (self.root / "app/main.py").read_text(encoding="utf-8")
        self.assertIn("media_routes.router", main_src)

    def test_trim_does_not_reencode_and_seeks_on_input(self):
        """裁剪必须是「搬采样」而不是重编码：母带经不起二次有损压缩。"""
        src = (self.root / "app/media_tools.py").read_text(encoding="utf-8")
        body = src.split("def trim_audio")[1].split("\ndef ")[0]
        self.assertIn("pcm_s16le", body, "输出必须是 PCM，不能落 aac/mp3")
        self.assertNotIn('"-c:a", "aac"', body)
        self.assertIn('"-ss"', body)
        self.assertLess(body.index('"-ss"'), body.index('"-i"'),
                        "-ss 要放 -i 前做输入侧 seek，否则整段解码一遍")
        self.assertIn('"-t"', body, "时长要用 -t；-ss 前置后 -to 仍按输入时间轴算")
        self.assertNotIn('"-to"', body)

    def test_declaration_and_ui_are_wired(self):
        js = (self.root / "static/js/canvas-audio-tools.js").read_text(encoding="utf-8")
        self.assertIn("/api/media/audio-trim", js, "前端没接裁剪接口")
        self.assertIn("裁剪音频", js, "右键菜单缺裁剪入口")
        self.assertIn("decodeAudioData", js, "波形要靠 WebAudio 解码")
        self.assertIn("window.__mt.derive", js, "产物要走同一条派生通道（新节点+连线）")
        html = (self.root / "static/h3.html").read_text(encoding="utf-8")
        self.assertIn("canvas-audio-tools.js", html, "脚本没挂进画布页")
        # 依赖 __mt.derive：必须排在 canvas-media-tools.js 之后
        self.assertLess(html.index("canvas-media-tools.js"), html.index("canvas-audio-tools.js"))

    def test_asset_panel_never_keeps_prompt_box(self):
        """素材卡（含音频）打开的面板必须收起。

        面板在别的节点上开着时（panelWasOpen=true），点素材卡只会重渲染面板，
        「刚弹开才收」的判定永远不成立 → 音频素材上就会挂一个提示词框。
        """
        js = (self.root / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        body = js.split("function syncPanelTakeover")[1].split("function hostOf")[0]
        self.assertIn("isAssetCard(cur)", body, "素材卡要无条件收面板")
        self.assertLess(body.index("isAssetCard(cur)"), body.index("!panelWasOpen"),
                        "素材卡判定要放在「刚弹开」之前，否则被 panelWasOpen 挡掉")


class AudioSegmentTests(unittest.TestCase):
    """音频自动分段：闭口检测 → 推荐分几段 → 切点落在闭口上。

    背景（2026-11-21 用户）：「有没有音频自动分段工具，方便将一个完整音频分成
    多段生成视频，一般视频最多 15s，如果音频大于 15s 就需要分段，而且分段最好
    要在闭口处，需要波形检测，推荐分段」。

    这里全部用合成信号（正弦 + 静音）喂纯函数，量化断言「切点必须落在闭口里」，
    不依赖任何真实素材——真实素材会变，判据不能跟着变。
    """

    SR = 16000

    # ------------------------------ 夹具 ------------------------------ #

    @classmethod
    def _samples(cls, spec, amp=0.35, noise=40):
        """spec: [('tone'|'sil', 秒)]，返回 s16 采样数组。"""
        import array
        import math
        out = array.array("h")
        for kind, seconds in spec:
            n = int(cls.SR * seconds)
            for i in range(n):
                t = i / cls.SR
                if kind == "tone":
                    v = amp * 32767 * math.sin(2 * math.pi * 220 * t) \
                        + 0.6 * amp * 32767 * math.sin(2 * math.pi * 660 * t)
                else:
                    v = noise * math.sin(2 * math.pi * 50 * t)   # 底噪，不是纯零
                out.append(max(-32768, min(32767, int(v))))
        return out

    def _plan(self, spec, **kw):
        from app import audio_segment as seg
        samples = self._samples(spec)
        db = seg.rms_db(samples)
        stats = seg.noise_stats(db)
        silences = [] if stats["flat"] else seg.find_silences(
            db, threshold_db=stats["threshold_db"])
        total = len(samples) / float(self.SR)
        return seg, total, silences, seg.plan(total, silences, **kw)

    # --------------------------- 闭口检测 --------------------------- #

    def test_sparse_silence_still_gets_a_usable_threshold(self):
        """静音只占 3% 时阈值仍然有效（用 p10 当底噪会失效，实测过）。"""
        from app import audio_segment as seg
        samples = self._samples([("tone", 9.8), ("sil", 0.4), ("tone", 9.6),
                                 ("sil", 0.5), ("tone", 9.7)])
        stats = seg.noise_stats(seg.rms_db(samples))
        self.assertFalse(stats["flat"])
        self.assertLess(stats["threshold_db"], -35,
                        "阈值必须显著低于有声电平，否则找不到闭口")
        self.assertGreater(stats["threshold_db"], stats["floor_db"])

    def test_continuous_tone_is_flat_not_all_silence(self):
        """连续音没有动态范围：不能把整段判成静音。"""
        from app import audio_segment as seg
        stats = seg.noise_stats(seg.rms_db(self._samples([("tone", 20)])))
        self.assertTrue(stats["flat"], "连续音应判 flat")
        self.assertLess(stats["peak_db"] - stats["floor_db"], seg.FLAT_RANGE)

    def test_plosive_gap_is_not_a_cut_point(self):
        """60ms 的闭塞（b/p/t 前的安静）不是气口，切在这里会切碎辅音。"""
        from app import audio_segment as seg
        samples = self._samples([("tone", 3.0), ("sil", 0.06), ("tone", 3.0)])
        db = seg.rms_db(samples)
        stats = seg.noise_stats(db)
        silences = seg.find_silences(db, threshold_db=stats["threshold_db"])
        self.assertEqual(silences, [], "短于 MIN_SILENCE 的安静段不该算闭口")

    def test_close_silence_runs_are_merged(self):
        """被单帧杂音打断的同一处气口要合并，不能算两个闭口。"""
        from app import audio_segment as seg
        samples = self._samples([("tone", 2.0), ("sil", 0.3), ("tone", 0.02),
                                 ("sil", 0.3), ("tone", 2.0)])
        db = seg.rms_db(samples)
        stats = seg.noise_stats(db)
        silences = seg.find_silences(db, threshold_db=stats["threshold_db"])
        self.assertEqual(len(silences), 1, "两个 0.3s 安静段中间只隔 20ms 有声，应合并")
        self.assertGreater(silences[0]["span"], 0.5)

    # --------------------------- 分段规划 --------------------------- #

    def test_three_segments_cut_inside_silences(self):
        """30s / 12s 上限 → 3 段，两刀都落在 0.4s 与 0.5s 的闭口里。"""
        seg, _total, silences, plan = self._plan(
            [("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5), ("tone", 9.7)],
            max_sec=12)
        self.assertEqual(plan["count"], 3)
        self.assertEqual(plan["mode"], "silence")
        self.assertEqual([s["cut_kind"] for s in plan["segments"]],
                         ["silence", "silence", "edge"])
        cuts = [s["end"] for s in plan["segments"][:-1]]
        for cut, sil in zip(cuts, silences):
            self.assertGreaterEqual(cut, sil["start"] - 0.05)
            self.assertLessEqual(cut, sil["end"] + 0.05)
        # 切点必须离字有距离：不能贴在闭口边缘（那是齿音/呼吸的位置）
        for cut, sil in zip(cuts, silences):
            self.assertGreater(cut - sil["start"], 0.01)
            self.assertLess(sil["end"] - cut, sil["span"])

    def test_no_segment_exceeds_the_limit(self):
        cases = [
            ([("tone", 9.8), ("sil", 0.4), ("tone", 8.8)], 12),
            ([("tone", 14.8), ("sil", 0.3), ("tone", 14.9)], 12),
            ([("music", 40)], 12),
            ([("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5),
              ("tone", 9.7)], 15),
        ]
        for spec, limit in cases:
            _seg, _total, _sil, plan = self._plan(spec, max_sec=limit)
            for item in plan["segments"]:
                self.assertLessEqual(item["span"], limit + 1e-6,
                                     f"{spec} @ {limit}s 切出了超长段 {item}")

    def test_short_audio_is_not_split(self):
        _seg, _total, _sil, plan = self._plan([("tone", 10)], max_sec=12)
        self.assertEqual(plan["count"], 1)
        self.assertEqual(plan["mode"], "single")

    def test_relaxed_adds_one_segment_to_land_on_silence(self):
        """30s / 15s 上限：理想两刀在 15s，但闭口在 10s 与 20s → 宁可切三段。"""
        _seg, _total, _sil, plan = self._plan(
            [("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5), ("tone", 9.7)],
            max_sec=15)
        self.assertEqual(plan["count"], 3)
        self.assertEqual(plan["mode"], "relaxed")
        self.assertTrue(any("多切了" in n for n in plan["notes"]))

    def test_target_seconds_changes_segment_count(self):
        """「每段 6 秒」必须真的切成 5 段，而不是只调代价权重（踩过这个坑）。"""
        _seg, _total, _sil, auto = self._plan(
            [("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5), ("tone", 9.7)],
            max_sec=12)
        _seg, _total, _sil, tight = self._plan(
            [("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5), ("tone", 9.7)],
            max_sec=12, target_sec=6)
        self.assertEqual(auto["count"], 3)
        self.assertEqual(tight["count"], 5, "target_sec=6 时 30s 应切 5 段")

    def test_no_silence_falls_back_to_even_split(self):
        _seg, _total, _sil, plan = self._plan([("music", 40)], max_sec=12)
        self.assertEqual(plan["mode"], "hard")
        self.assertEqual(plan["count"], 4)
        spans = [s["span"] for s in plan["segments"]]
        self.assertAlmostEqual(max(spans) - min(spans), 0.0, places=2,
                               msg="没有闭口时应当等分")
        self.assertTrue(plan["notes"])

    def test_hard_split_still_uses_the_silences_it_has(self):
        """闭口不够也不能白扔：能找到的闭口要用上，剩下才等分。"""
        _seg, _total, _sil, plan = self._plan(
            [("tone", 5.0), ("sil", 0.45), ("tone", 20.0)], max_sec=12)
        self.assertEqual(plan["mode"], "hard")
        kinds = [s["cut_kind"] for s in plan["segments"][:-1]]
        self.assertIn("silence", kinds, f"已找到的闭口被丢掉了：{plan['segments']}")
        for item in plan["segments"]:
            self.assertLessEqual(item["span"], 12 + 1e-6)

    # ------------------------- 指定段数（用户先选几段） ------------------------- #

    def test_exact_count_is_honoured_even_when_it_means_hard_cuts(self):
        """指定 5 段就必须是 5 段：闭口只够 2 刀时宁可硬切，也不许多切一段。

        多切一段会让用户数卡片时发现多出来一张，末段的音频也对不上——
        段数在这里是创作决策，不是推荐值。
        """
        _seg, _total, _sil, plan = self._plan(
            [("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5), ("tone", 9.7)],
            max_sec=12, count=5)
        self.assertEqual(plan["count"], 5)
        self.assertTrue(plan.get("fixed"))
        self.assertEqual(len(plan["segments"]), 5)
        self.assertEqual(plan["mode"], "hard", "两处闭口撑不起 4 刀，必然有硬切")
        for item in plan["segments"]:
            self.assertLessEqual(item["span"], 12 + 1e-6)
        kinds = [s["cut_kind"] for s in plan["segments"][:-1]]
        self.assertEqual(kinds.count("silence"), 2, f"已找到的两处闭口要用上：{kinds}")
        self.assertIn("另外", " ".join(plan["notes"]))

    def test_exact_count_still_lands_on_silences_when_possible(self):
        """段数够用闭口时，指定段数与「切在闭口」不冲突。"""
        _seg, _total, _sil, plan = self._plan(
            [("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5), ("tone", 9.7)],
            max_sec=12, count=3)
        self.assertEqual(plan["count"], 3)
        self.assertEqual(plan["mode"], "silence")
        kinds = [s["cut_kind"] for s in plan["segments"][:-1]]
        self.assertEqual(kinds, ["silence", "silence"])
        self.assertIn("全部落在闭口上", " ".join(plan["notes"]))

    def test_exact_count_ignores_target_seconds(self):
        """指定段数时目标段长不再参与：5 段不会因为「每段 6 秒」变 5 段以外的数。"""
        _seg, _total, _sil, plan = self._plan(
            [("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5), ("tone", 9.7)],
            max_sec=12, target_sec=10, count=4)
        self.assertEqual(plan["count"], 4)

    def test_exact_count_below_minimum_is_rejected_with_the_minimum(self):
        """30s / 单段 12s 切成 2 段不可能：要报出「至少 3 段」，不能让用户自己猜。"""
        with self.assertRaises(ValueError) as ctx:
            self._plan([("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5),
                        ("tone", 9.7)], max_sec=12, count=2)
        message = str(ctx.exception)
        self.assertIn("至少要 3 段", message)
        self.assertIn("上限", message)

    def test_exact_count_too_fine_is_rejected(self):
        """切太碎（每段不足一口气）也要说清下限，而不是硬切出一堆 0.7s 的段。"""
        with self.assertRaises(ValueError) as ctx:
            self._plan([("tone", 9.8), ("sil", 0.4), ("tone", 9.6), ("sil", 0.5),
                        ("tone", 9.7)], max_sec=12, count=40)
        self.assertIn("单段下限", str(ctx.exception))

    def test_feasible_counts_bounds_match_the_validation(self):
        """前端生成下拉、后端校验都取这一个区间，边界值必须一头过一头拒。"""
        from app import audio_segment as seg
        lo, hi = seg.feasible_counts(30, max_sec=12)
        self.assertEqual((lo, hi), (3, 16))
        # 下界可切、下界减一被拒
        self._plan([("tone", 30)], max_sec=12, count=lo)
        with self.assertRaises(ValueError):
            self._plan([("tone", 30)], max_sec=12, count=lo - 1)
        # 上界可切、上界加一被拒
        self._plan([("tone", 30)], max_sec=12, count=hi)
        with self.assertRaises(ValueError):
            self._plan([("tone", 30)], max_sec=12, count=hi + 1)

    def test_exact_count_single_segment_for_short_audio(self):
        _seg, _total, _sil, plan = self._plan([("tone", 10)], max_sec=12, count=1)
        self.assertEqual((plan["count"], plan["mode"]), (1, "single"))

    def test_head_and_tail_padding_are_reported(self):
        _seg, _total, _sil, plan = self._plan(
            [("sil", 2.0), ("tone", 9.8), ("sil", 0.4), ("tone", 9.7), ("sil", 1.5)],
            max_sec=12)
        joined = " ".join(plan["notes"])
        self.assertIn("开头", joined)
        self.assertIn("结尾", joined)

    def test_peaks_are_normalised(self):
        from app import audio_segment as seg
        values = seg.peaks(self._samples([("tone", 1.0)]), buckets=120)
        self.assertEqual(len(values), 120)
        self.assertAlmostEqual(max(values), 1.0, places=3)
        self.assertTrue(all(0.0 <= v <= 1.0 for v in values))

    # ----------------------------- 接口 ----------------------------- #

    def test_routes_are_registered(self):
        from app.routes_media import router as media_router
        paths = {(r.path, m) for r in media_router.routes
                 for m in getattr(r, "methods", set())}
        self.assertIn(("/api/media/audio-segment", "POST"), paths)
        self.assertIn(("/api/media/audio-split", "POST"), paths)

    def test_options_are_clamped_not_rejected(self):
        """滑块手滑到 0.3 秒不该报错，而是按 1 秒算——这是推荐工具。"""
        from app import config
        from app.routes_media import _audio_options
        config.INPUT_DIR.mkdir(parents=True, exist_ok=True)
        probe = config.INPUT_DIR / "_seg_probe.wav"
        probe.write_bytes(b"RIFF" + b"\x00" * 64)
        try:
            _path, opts = _audio_options({"url": "/assets/input/_seg_probe.wav",
                                          "max_sec": 0.3, "min_silence": 99})
            self.assertEqual(opts["max_sec"], 1.0)
            self.assertEqual(opts["min_silence"], 2.0)
        finally:
            probe.unlink(missing_ok=True)

    def test_frontend_probe_passes(self):
        """前端探针也进 core 门禁：段边界派生 / 闭口吸附一旦回归，这里就红。

        探针本身只读源码切片、不依赖浏览器，跑一次不到一秒；挂进来是因为
        `tests/probe_*.js` 默认没人自动跑——写了就等于没写。
        """
        node = shutil.which("node")
        if not node:
            self.skipTest("本机没有 node")
        root = pathlib.Path(__file__).resolve().parent.parent
        proc = subprocess.run([node, str(root / "tests/probe_audio_seg.js")],
                              capture_output=True, text=True, timeout=90,
                              cwd=str(root))
        self.assertEqual(proc.returncode, 0, (proc.stderr or "") + (proc.stdout or ""))

    @unittest.skipUnless(shutil.which("ffmpeg"), "没有 ffmpeg，跳过真解码链路")
    def test_end_to_end_segment_and_split(self):
        """真素材走一遍：分析 → 分段 → 真切，产出 N 个不超过上限的 WAV。"""
        import array
        import wave
        from app import config
        name = f"_seg_e2e_{int(time.time())}.wav"
        config.INPUT_DIR.mkdir(parents=True, exist_ok=True)
        path = config.INPUT_DIR / name
        samples = self._samples([("tone", 5.0), ("sil", 0.5), ("tone", 5.0),
                                 ("sil", 0.6), ("tone", 5.0)])
        with wave.open(str(path), "wb") as fh:
            fh.setnchannels(1)
            fh.setsampwidth(2)
            fh.setframerate(self.SR)
            fh.writeframes(array.array("h", samples).tobytes())
        made = []
        try:
            res = client.post("/api/media/audio-segment",
                              json={"url": f"/assets/input/{name}", "max_sec": 6})
            self.assertEqual(res.status_code, 200, res.text)
            data = res.json()
            self.assertAlmostEqual(data["duration"], 16.1, places=1)
            self.assertGreaterEqual(len(data["silences"]), 2)
            self.assertGreaterEqual(data["count"], 3)
            self.assertTrue(data["peaks"])

            res = client.post("/api/media/audio-split",
                              json={"url": f"/assets/input/{name}", "max_sec": 6})
            self.assertEqual(res.status_code, 200, res.text)
            out = res.json()
            self.assertEqual(out["count"], len(out["files"]))
            self.assertGreaterEqual(out["count"], 3)
            for item in out["files"]:
                self.assertEqual(item["kind"], "audio")
                self.assertLessEqual(item["duration"], 6 + 1e-6)
                self.assertRegex(item["filename"], r"_p\d{2}_\d+-\d+ms.*\.wav$")
                made.append(item["filename"])
            # 切出来的文件真的在盘上，且拼回去覆盖全长
            covered = sum(item["duration"] for item in out["files"])
            self.assertAlmostEqual(covered, 16.1, delta=0.2)
        finally:
            path.unlink(missing_ok=True)
            for item in made:
                (path.parent / item).unlink(missing_ok=True)


class NodeFieldActionTests(unittest.TestCase):
    """字段动作按钮：声明 action → 参数区旁边长出按钮 → 动作把结果写回字段。

    背景（2026-11-20 用户「继续」，接上一轮「音轨不足怎么补」）：裁音频以前只能
    「右键素材卡 → 裁剪 → 生成新卡 → 再拖线 → 再改起点」四步，而合成台要的只是
    一条音轨。这里把「裁剪」挂到字段上，一次点完。

    守的重点不是按钮好不好看，而是**声明不被静默吃掉**：node_spec._field 是白名单
    归一化，任何没登记的键都会消失且不报错——这正是之前 ui.groups 的坑。
    """

    def setUp(self):
        self.root = pathlib.Path(__file__).resolve().parent.parent

    def _decls(self):
        import json
        rows = []
        for rel, pick in (("data/canvas-node-types/local.video-compose.json",
                           lambda r: r["types"][0]),
                          ("data/canvas-tools/local.video-compose/manifest.json",
                           lambda r: r["node"])):
            rows.append(pick(json.loads((self.root / rel).read_text(encoding="utf-8"))))
        return rows

    def test_declaration_marks_audio_field_actionable(self):
        for item in self._decls():
            audio = [f for f in item["fields"] if f["key"] == "audio"][0]
            self.assertEqual(audio.get("action"), "audio-trim", "整片音轨没挂裁剪动作")
            self.assertTrue(audio.get("actionLabel"), "没 actionLabel 按钮会显示「…」")

    def test_normalizer_keeps_action_and_rejects_bad_id(self):
        # 测试跑在临时数据目录里（没有扩展声明），所以直接喂声明原文给 _field：
        # 要钉的是「归一化不吞 action」，不是 registry() 能不能找到这份文件。
        from app import node_spec
        raw = [f for f in self._decls()[0]["fields"] if f["key"] == "audio"][0]
        out = node_spec._field(raw, 0)
        self.assertEqual(out.get("action"), "audio-trim", "action 被白名单吃掉")
        self.assertEqual(out.get("actionLabel"), "裁剪")
        self.assertTrue(out.get("actionTitle"))
        with self.assertRaises(node_spec.NodeSpecError):
            node_spec._field({"key": "x", "type": "media", "action": "Trim Audio!"}, 0)

    def test_lint_flags_useless_action(self):
        from app import node_spec
        warns = node_spec.lint({"fields": [
            {"key": "on", "type": "bool", "action": "audio-trim"}   # 开关配动作没意义
        ]})
        self.assertTrue(any(w["scope"] == "action" and w["level"] == "warn" for w in warns), warns)

    def test_fields_module_has_action_registry(self):
        js = (self.root / "static/js/canvas-node-fields.js").read_text(encoding="utf-8")
        self.assertIn("actions: {}", js, "没有动作注册表：加一种动作又要改参数区")
        self.assertIn("data-nf-act=", js, "字段没渲染动作按钮")
        self.assertIn("refresh: refresh", js, "动作写回参数后要刷新控件值")
        body = js.split("function onAction")[1].split("function signature")[0]
        self.assertIn("nf.actions[id]", body)
        self.assertIn("refresh(box)", body, "动作结束不刷新＝界面上还是旧值")

    def test_audio_trim_action_writes_back(self):
        js = (self.root / "static/js/canvas-audio-tools.js").read_text(encoding="utf-8")
        self.assertIn("NF.action('audio-trim'", js, "动作没注册进字段模块")
        body = js.split("function trimForField")[1].split("function registerActions")[0]
        self.assertIn("params.audio = file.url", body)
        self.assertIn("params.audio_from = 0", body,
                      "区间已切进文件，起点必须归零，否则再偏一次")
        self.assertIn("canvas:node-params", body, "写回后要让合成台重算签名")


class DockToolChromeTests(unittest.TestCase):
    """工具型自定义节点（合成台）的坞不该长成「提示词 + 生图档位」。

    回归背景（2026-11-20 用户截图「视频合成节点怎么底下还有生成图片的」）：
    坞的底栏参数是按「图片节点」兜底画的，于是合成台底下顶着
    「这一镜要发生什么…」输入框、Krea2 / 16:9 / 1K / 1× 档位和一排上传/模板按钮。

    判据放在声明里（有 prompt 字段才要提示词），不按 type id 前缀特判：
    以后加导出/批处理节点自动适用。
    """

    def setUp(self):
        self.root = pathlib.Path(__file__).resolve().parent.parent

    def test_ext_nodes_exposes_prompt_semantics(self):
        js = (self.root / "static/js/canvas-ext-nodes.js").read_text(encoding="utf-8")
        self.assertIn("takesPrompt:", js, "没暴露「这个类型要不要提示词」")
        self.assertIn("isTool:", js, "没暴露「工具型节点」判据")
        body = js.split("isTool: function")[1].split("isOff")[0]
        self.assertIn("runtime", body, "工具判据要看有没有 driver")
        self.assertIn("takesPrompt", body, "有 prompt 字段的类型不该被当工具")

    def test_dock_hides_generation_chrome_for_tools(self):
        js = (self.root / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        self.assertIn("function isToolNode", js)
        body = js.split("function paintToolChrome")[1].split("function paintParams")[0]
        for sel in (".nd-prompt-wrap", '[data-nd="upload"]', '[data-nd="template"]',
                    '[data-nd="size"]'):
            self.assertIn(sel, body, "工具节点还留着 " + sel)
        self.assertIn("'运行'", body, "运行按钮该说「运行」而不是「生成」")
        self.assertIn("'生成'", body, "换回生成节点要还原「生成」")
        # 底栏档位（Krea2 / 16:9 / 1K）必须对工具节点关掉，否则又走图片兜底
        params = js.split("function paintParams")[1].split("const cm =")[0]
        self.assertIn("isToolNode(n)", params, "paintParams 没挡工具节点")
        # 两处同步分支都要调用，否则「同一宿主刷新」时外壳不更新
        self.assertEqual(js.count("paintToolChrome(n);"), 2)

    def test_dock_hides_run_button_for_prompt_cards(self):
        """提示词草稿卡（type='prompt'）不参与生成，三处入口都要挡住，
        否则用户看到「生成」却怎么点都没反应。"""
        js = (self.root / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        chrome = js.split("function paintToolChrome")[1].split("function paintParams")[0]
        self.assertIn("n.type === 'prompt'", chrome, "草稿卡没藏起生成按钮")
        self.assertIn("setHidden(run, noGen)", chrome, "生成按钮没按草稿卡口径隐藏")
        prog = js.split("function paintProgress")[1].split("function setLarge")[0]
        self.assertIn("n.type === 'prompt'", prog, "进度收尾时又把按钮放出来了")
        host = js.split("function runHost")[1].split("async function cancelHost")[0]
        self.assertIn("n.type === 'prompt'", host, "Ctrl+Enter 在草稿卡上没给指引")
        css = (self.root / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")
        self.assertIn(".nd-dock button[hidden]", css, "hidden 属性被 CSS 覆盖，按钮藏不住")

    def test_dock_autofills_prompt_from_upstream_card(self):
        """草稿卡的词连到生成节点后，三条生成入口都要先自动带入，
        只写节点数据（不碰 R3 基线），且已有词时尊重原样不覆盖。"""
        js = (self.root / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        self.assertIn("function autofillFromPromptCard", js)
        fn = js.split("function autofillFromPromptCard")[1].split("function runHost")[0]
        self.assertIn("src.type === 'prompt'", fn, "没挑上游草稿卡")
        self.assertIn("c.to !== n.id", fn, "没按连线方向找上游")
        self.assertIn("if (own) return false", fn, "节点已有词时被覆盖了")
        self.assertIn("setPromptOf", fn, "没写回节点数据")
        self.assertIn("scheduleSaveSafe()", fn, "带入后没存盘")
        host = js.split("function runHost")[1].split("async function cancelHost")[0]
        self.assertIn("autofillFromPromptCard(n)", host, "dock 按钮/Ctrl+Enter 没带入")
        self.assertIn("getElementById('runBtn')", js, "完整面板按钮没挂 capture 钩子")
        self.assertIn("getElementById('promptBox')", js, "面板 Ctrl+Enter 没挂 capture 钩子")
        self.assertEqual(js.count("}, true);") >= 5, True, "capture 钩子没挂上")

    def test_fields_mount_wakes_dock_after_growing(self):
        js = (self.root / "static/js/canvas-node-fields.js").read_text(encoding="utf-8")
        body = js.split("function mount")[1]
        self.assertIn("__ndWake", body, "参数区撑高坞后要叫它重排，否则底部溢出屏幕")
        css = (self.root / "static/css/canvas-node-fields.css").read_text(encoding="utf-8")
        self.assertIn(".nd-dock.nd-is-tool .nf-wrap", css, "工具节点参数区要放宽高度上限")


class HomeFuseWallTests(unittest.TestCase):
    """首页「画布 × 灵感」墙的条数必须跟着实际列数走。

    回归背景（2026-11-20 用户截图「画布灵感这个图片没对齐」）：条数写死 12，
    注释按 ≥1400 的 6 列算；实际 1680 视口排 7 列，于是首行 7 张、末行 5 张，
    右边空两格，看起来像「没加载完」。列数是 CSS auto-fill 算的，JS 猜不得。
    """

    def setUp(self):
        self.root = pathlib.Path(__file__).resolve().parent.parent
        self.js = (self.root / "static/js/home.js").read_text(encoding="utf-8")

    def test_count_follows_measured_columns(self):
        self.assertNotIn("slice(0, 12)", self.js, "条数又写死了：列数一变末行就缺格")
        self.assertIn("function fuseCols", self.js)
        cols = self.js.split("function fuseCols")[1].split("function fuseTake")[0]
        self.assertIn("gridTemplateColumns", cols, "要量实际列数，不能按屏宽猜")

    def test_take_rounds_to_whole_rows(self):
        body = self.js.split("function fuseTake")[1].split("let fuseColsSeen")[0]
        self.assertIn("cols * maxRows", body, "两行上限要按列数算")
        self.assertIn("Math.floor(take / cols)", body, "要向下取整行，别留半行")

    def test_filter_rerenders_instead_of_hiding(self):
        """只把不合的 tile 藏起来会留半行空洞，筛选也得重排。"""
        seg = self.js.split("$('#fuseSeg').addEventListener")[1][:600]
        self.assertIn("renderFuse()", seg, "切筛选没重排")
        self.assertNotIn("t.hidden =", self.js, "别再用 hidden 藏 tile 了")

    def test_resize_observer_watches_column_change(self):
        self.assertIn("ResizeObserver", self.js, "拖窗口改列数后会又缺格")
        self.assertIn("fuseCols(grid) !== fuseColsSeen", self.js, "没比列数，尺寸变化就白重排")

    def test_css_no_dead_hidden_rule(self):
        css = (self.root / "static/css/home.css").read_text(encoding="utf-8")
        self.assertNotIn(".fz-tile[hidden]", css, "不留已弃用的隐藏规则")


class MultiImageStackMarkerTests(unittest.TestCase):
    """多图节点「叠片」标记（2026-11-21）。

    用户口径：「让生成一张图，结果出来好几个，这种多图的在节点上最好是有个标记，
    有个多层叠的效果」。成因实测不是连点：一次任务在工作流侧就是 batch>1
    （data/canvases 里 4 张图的 ts 与 seed 完全相同），卡片又只显示最终版，
    其余几张只藏在「N 版」入口后面，看着跟只出了一张没区别。
    """

    def setUp(self):
        self.root = ROOT
        self.js = (self.root / "static/js/canvas-node-stack.js").read_text(encoding="utf-8")
        self.css = (self.root / "static/css/canvas-node-stack.css").read_text(encoding="utf-8")
        self.html = (self.root / "static/h3.html").read_text(encoding="utf-8")

    def test_patch_layer_is_wired_without_version_stamp(self):
        self.assertIn("/static/js/canvas-node-stack.js", self.html, "画布页没引入叠片脚本")
        self.assertIn("/static/css/canvas-node-stack.css", self.html, "画布页没引入叠片样式")
        self.assertNotIn("canvas-node-stack.js?v=", self.html,
                         "版本号由服务端出口注入（R16），源码里不许写死")

    def test_css_hides_layers_in_far_view(self):
        self.assertIn('html[data-h3-far="1"] .h3-node .nstack-layer', self.css,
                      "看全景时 7px 错位会变成一圈毛边，要藏掉")
        for i in ("1", "2"):
            self.assertIn('.nstack-layer[data-i="%s"]' % i, self.css, "两层错位的档位丢了")
        self.assertIn("pointer-events: none", self.css, "叠片只做记号，不能吃点击")

    def test_plan_takes_other_versions_newest_first(self):
        if not shutil.which("node"):
            self.skipTest("本机没有 node")
        script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const noop = () => {};
    const sandbox = {
      window: { __h3: { imageVersions: n => n.__vers || [] } },
      document: {
        readyState: 'loading',                    // 不触发 boot，只取钩子
        addEventListener: noop, getElementById: () => null,
        querySelector: () => null, querySelectorAll: () => [], createElement: () => ({ style: {} })
      },
      requestAnimationFrame: () => 0, setTimeout: noop, console
    };
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const api = sandbox.window.__nstack;
    assert.ok(api && api.planOf && api.thumb, '测试钩子变了，用例要同步');

    const media = { dataset: { full: '/assets/output/cur.png' } };
    const imgCard = { querySelector: sel => (sel.indexOf('img[data-full]') >= 0 ? media : null) };
    const videoCard = { querySelector: () => null };

    // ① 四张同批出的图，卡片显示最新一张 → 后面铺 v3、v2（新的先露，最多两层）
    const four = { __vers: ['a.png', 'b.png', 'c.png', 'cur.png'].map(u => ({ url: '/assets/output/' + u })) };
    let plan = api.planOf(imgCard, four);
    assert.strictEqual(plan.layers.length, api.MAX_LAYERS);
    assert.ok(plan.layers[0].indexOf('c.png') >= 0, '最靠近卡片的那层要放次新的：' + plan.layers[0]);
    assert.ok(plan.layers[1].indexOf('b.png') >= 0, '外面那层放更早的一版：' + plan.layers[1]);
    assert.strictEqual(plan.total, 4, '总数要报真实版本数');

    // ② 用户钉过最终版（不是最新一张）：排的是除它以外最新的两张
    media.dataset.full = '/assets/output/b.png';
    plan = api.planOf(imgCard, four);
    assert.ok(plan.layers[0].indexOf('cur.png') >= 0, '钉过的最终版不参与铺层：' + plan.layers[0]);
    assert.ok(plan.layers[1].indexOf('c.png') >= 0, plan.layers[1]);

    // ③ 只有一张 → 没有叠片；视频/音频卡（没有 img[data-full]）→ 同样不铺
    assert.strictEqual(api.planOf(imgCard, { __vers: [{ url: '/assets/output/only.png' }] }), null);
    assert.strictEqual(api.planOf(videoCard, four), null, '不是图片卡不许铺叠片');
    assert.strictEqual(api.planOf(imgCard, null), null, '没有节点数据时不许炸');

    // ④ 缩略图口径与基线 thumbUrlFor 一致：只给本机资产套 media-preview
    assert.strictEqual(api.thumb('/assets/output/a.png'),
      '/api/media-preview?url=' + encodeURIComponent('/assets/output/a.png') + '&w=' + 280);
    assert.strictEqual(api.thumb('https://example.com/a.png'), 'https://example.com/a.png');
    assert.strictEqual(api.thumb(''), '');
    console.log('canvas-node-stack 叠片判定 OK');
    """
        proc = subprocess.run(
            ["node", "-e", script, str(self.root / "static/js/canvas-node-stack.js")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_badge_chevron_is_not_doubled(self):
        """基线图片角标文字自带「›」，.h3-ver-badge::after 又补一个 —— 补丁层收口。"""
        self.assertIn("›", self.js, "要把基线文字里多出来的那个箭头摘掉")
        self.assertIn("h3-ver-badge", self.css, "角标前面那枚叠片图标丢了")


class QwenTurboSlotTests(unittest.TestCase):
    """Qwen2.1 Turbo 九步整合流：alpha 蒙版底图必须复用同一个 Goohai loader。"""

    def test_goohai_slot_reuses_loader_and_keeps_mask(self):
        from app import workflow_spec

        raw = {
            "spec_version": 2,
            "standard": [{
                "var": "input_image", "node": "118", "input": "image_01",
                "kind": "slot",
                "slot": {"kind": "image", "loader": "LoadImageGoohai",
                         "index": 0, "node_input": "image"},
            }],
            "custom": [],
        }
        spec = workflow_spec.parse(raw)
        wf = {
            "118": {"class_type": "TextEncodeQwenImage21GH",
                    "inputs": {"image_01": ["193", 0], "mask": ["193", 1]}},
            "193": {"class_type": "LoadImageGoohai",
                    "inputs": {"image": "inpaint_mask_input.png"}},
        }
        set_map, _ = workflow_spec.normalize(spec, {"vars": {"input_image": "user.png"}}, wf)
        self.assertEqual(set_map.get(("193", "image")), "user.png",
                         "槽位没改写原来的 loader，蒙版还指向占位图")
        self.assertEqual(wf["118"]["inputs"]["mask"], ["193", 1],
                         "换底图时把 MASK 连线也改丢了")

    def test_real_builtin_graphs_reuse_alpha_loader(self):
        """三种掩码玩法组装后必须把图写回原 loader，不能串出新 LoadImage。

        2026-11-21 真机事故：旧进程里没有 loader 覆盖，组装出
        `LoadImageGoohai.image = [9000, 0]`，ComfyUI 直接 400
        `received_type(IMAGE) mismatch input_type(...)`；用户看到的是「生成失败」。
        这里用真实契约 + 真实图走完整 build_workflow，把这条链路钉死。
        """
        from app import workflows

        for mode, node in (("inpaint", "369"), ("remove", "193"), ("outpaint", "339")):
            request = {
                "model_id": "builtin/qwen21-turbo-" + mode,
                "workflow_json": f"canvas/IMG-Qwen21Turbo-{mode}.json",
                "prompt": "验收",
                "vars": {"seed": 1, "input_image": "user-mask.png", "c_max_size": 2048},
            }
            if mode == "outpaint":
                request["vars"].update({"c_pad_left": 20, "c_pad_top": 30})
            wf, _ = workflows.build_workflow(request)
            self.assertEqual(wf[node]["class_type"], "LoadImageGoohai", mode)
            self.assertEqual(wf[node]["inputs"]["image"], "user-mask.png", mode)
            for other, body in wf.items():
                if other == node:
                    continue
                self.assertNotIn(
                    "user-mask.png", (body.get("inputs") or {}).values(),
                    f"{mode} 在 {other} 又插了一份素材，旧 loader 会读到占位图")
            self.assertNotIn("9000", wf, f"{mode} 串出了一个多余的素材节点")
        out, _ = workflows.build_workflow({
            "model_id": "builtin/qwen21-turbo-outpaint",
            "workflow_json": "canvas/IMG-Qwen21Turbo-outpaint.json",
            "prompt": "验收",
            "vars": {"seed": 1, "input_image": "u.png",
                     "c_pad_left": 20, "c_pad_top": 30},
        })
        self.assertEqual(out["338"]["inputs"]["左"], 20)
        self.assertEqual(out["338"]["inputs"]["上"], 30)

    def test_five_builtin_variants_have_contracts(self):
        raw = json.loads((ROOT / "workflows/_spec/builtin_apps.json").read_text(encoding="utf-8"))
        rows = [row for row in raw["apps"]
                if str(row.get("id") or "").startswith("builtin/qwen21-turbo-")]
        self.assertEqual(len(rows), 5, "五种玩法应各自有目录条目")
        for row in rows:
            wf = ROOT / "workflows" / row["workflow"]
            spec = wf.with_suffix(".config.json")
            self.assertTrue(wf.is_file(), f"缺工作流 {wf}")
            self.assertTrue(spec.is_file(), f"缺契约 {spec}")
            data = json.loads(spec.read_text(encoding="utf-8"))
            self.assertTrue(data.get("standard"), f"{row['id']} 契约没有开放参数")

    def test_edit_variants_declare_image_ref_style(self):
        """有图槽的 qwen 编辑玩法必须声明 `prompt_ref_style=image`。

        2026-11-21 用户实测：「三张图连好了，出来是三个陌生人」。两个原因叠一起——
        画布只送一张底图，且提示词里的 `<Picture N>` 被当正文编码（Qwen 只认
        `<imageN>`）。这条钉住语法声明，别让新加的玩法漏掉。
        """
        raw = json.loads((ROOT / "workflows/_spec/builtin_apps.json").read_text(encoding="utf-8"))
        by_id = {row["id"]: row for row in raw["apps"]}
        for mode in ("edit", "inpaint", "remove", "outpaint"):
            row = by_id["builtin/qwen21-turbo-" + mode]
            self.assertEqual(row.get("prompt_ref_style"), "image", mode)
        self.assertNotIn("prompt_ref_style", by_id["builtin/qwen21-turbo-t2i"],
                         "文生图没有参考图，不该声明引用语法")

    def test_prompt_ref_style_rewrite(self):
        from app import prompt_refs

        text = "<Picture 1> <Picture 2> <Picture 3>三个人物合影"
        self.assertEqual(prompt_refs.to_style(text, "image"),
                         "<image1> <image2> <image3>三个人物合影")
        self.assertEqual(prompt_refs.to_style(text, ""), text, "没声明的模板保持 H3 写法")
        self.assertEqual(prompt_refs.to_style("<image1> 已是对的", "image"), "<image1> 已是对的",
                         "重复提交不能把 <image1> 改成 <imageimage1>")

    def test_multi_edit_keeps_three_images_in_slot_order(self):
        """三图必须各进各的槽，且提示词换成 `<imageN>`。

        P1 → input_image(425)、P2 → ref_image_2(431)、P3 → ref_image_3(447)；
        光靠数组顺序不够：后端 `_contract_slots` 把编号槽排在语义槽前面，
        P1 会掉进 ref_image_2、P3 反而成了主图（真跑过，三张全错位）。
        """
        from app import gen_api, gen_catalog, workflows

        model = gen_catalog.model("builtin/qwen21-turbo-edit")
        refs = [
            {"slot": "input_image", "url": "p1.png"},
            {"slot": "ref_image_2", "url": "p2.png"},
            {"slot": "ref_image_3", "url": "p3.png"},
        ]
        request = gen_api._local_request(model, {
            "model_id": model["id"],
            "prompt": "<Picture 1> <Picture 2> <Picture 3>三个人物集中在天安门广场上合影",
            "refs": {"images": refs},
            "params": {},
        })
        wf, meta = workflows.build_workflow(request)
        self.assertEqual(wf["425"]["inputs"]["image"], "p1.png")
        self.assertEqual(wf["431"]["inputs"]["image"], "p2.png")
        self.assertEqual(wf["447"]["inputs"]["image"], "p3.png")
        self.assertEqual(wf["427"]["inputs"]["value"],
                         "<image1> <image2> <image3>三个人物集中在天安门广场上合影")
        self.assertIn("<image1>", str(meta["spec"]["applied"]["prompt"]["value"]))

    def test_multi_edit_drops_template_sample_when_slot_unused(self):
        """只连两张图时，第三槽的模板样图必须摘干净。

        模板里 ref_image_3 是 `LoadImage(447) → ImageScaleToTotalPixels(455)
        → TextEncode.images.image_3`，预置 krea2edit_src_src36.png。只断第一层
        的话 TextEncode 还连着一个被删掉的节点（整图校验失败），只断不断链则
        样图跟着用户的两张图一起进模型。这条钉住「整条链摘掉」。
        """
        from app import gen_api, gen_catalog, workflows

        model = gen_catalog.model("builtin/qwen21-turbo-edit")
        request = gen_api._local_request(model, {
            "model_id": model["id"],
            "prompt": "<Picture 1> <Picture 2> 两个人合成一张",
            "refs": {"images": [
                {"slot": "input_image", "url": "p1.png"},
                {"slot": "ref_image_2", "url": "p2.png"},
            ]},
            "params": {},
        })
        wf, meta = workflows.build_workflow(request)
        self.assertNotIn("447", wf, "第三张样图的加载节点没摘掉")
        self.assertNotIn("455", wf, "样图的缩放节点还挂着（会连到已删除的节点）")
        self.assertNotIn("images.image_3", wf["430"]["inputs"],
                         "TextEncode 还连着第三张样图")
        self.assertEqual(wf["425"]["inputs"]["image"], "p1.png")
        self.assertEqual(wf["431"]["inputs"]["image"], "p2.png")
        self.assertIn("ref_image_3", meta["spec"].get("pruned_unprovided") or [])

    def test_api_view_query_is_kept_when_resolving(self):
        """/api/view?filename=…&type=input 的查询串是文件名本身，不能先砍掉。

        2026-11-21：`to_comfy` 一律 `split("?", 1)[0]`，把画布上从 ComfyUI 导入的
        素材解析成光秃秃的 `/api/view`，多图编辑直接报「素材文件不存在」。
        """
        from unittest import mock

        from app.h3_engine import refs as h3_refs

        with mock.patch.object(h3_refs.media, "resolve_local_media",
                               return_value=None) as resolve:
            with self.assertRaises(h3_refs.RefError):
                h3_refs.to_comfy("/api/view?filename=a.png&type=input")
        probed = resolve.call_args[0][0]
        self.assertIn("filename=a.png", probed)
        self.assertIn("type=input", probed)


class OutpaintPadContractTests(unittest.TestCase):
    """扩图画板的四边参数：契约里能改、组装时落到节点 338、画布节点值也算数。

    2026-11-21（用户：「把遮罩和蒙版技术都搞到画布来」）：扩图不再是死值，
    左/右/上/下各自可调（百分比语义与孤海外补画板节点一致：左右按宽、上下按高，
    负值向内裁）。锁的是三处口径不能分叉：契约声明、节点落点、画布组装。
    """

    NAME = "canvas/IMG-Qwen21Turbo-outpaint.json"

    def test_four_pads_are_writable_and_land_on_node_338(self):
        from app import workflow_spec, workflows

        spec = workflow_spec.load(self.NAME)
        for key in ("c_pad_left", "c_pad_right", "c_pad_top", "c_pad_bottom"):
            self.assertIn(key, spec["entries"], f"契约没开放 {key}")
        wf = workflows.load(self.NAME)
        set_map, _ = workflow_spec.normalize(
            spec, {"vars": {"input_image": "u.png", "c_pad_left": 45, "c_pad_top": -20}}, wf)
        self.assertEqual(set_map.get(("338", "左")), 45)
        self.assertEqual(set_map.get(("338", "上")), -20)
        # 没传的边保持契约默认，不会被顺手清零
        self.assertEqual(wf["338"]["inputs"]["右"], 20)

    def test_visual_layout_is_cleared(self):
        """视觉布局串会覆盖四边 INT 组件（节点源码里 layout 优先），必须留空。"""
        import json as _json

        wf = _json.loads((ROOT / "workflows" / self.NAME).read_text(encoding="utf-8"))
        self.assertEqual(wf["338"]["inputs"]["gh_visual_layout"], "")

    def test_canvas_custom_params_reach_the_request(self):
        """画布节点的 customParams 走 compose 时以前会被默认值顶掉。"""
        from app import resource_spec

        base = {"prompt": "p", "seed": 1, "width": 512, "height": 512, "source": "s.png"}
        req = resource_spec.build_request(
            "image", "builtin/qwen21-turbo-outpaint", base,
            {"id": "n1", "customParams": {"c_pad_right": -10, "c_pad_top": 60}})
        pads = req["body"]["params"]["338"]
        self.assertEqual(pads["右"], -10)
        self.assertEqual(pads["上"], 60)
        self.assertEqual(pads["左"], 20, "没改过的边应吃契约默认")


class WorkflowSlotMatrixTests(unittest.TestCase):
    """全部工作流的「素材落槽」不变量（2026-11-21 四连事故的回归网）。

    一天里连出四个「某个工作流悄悄跑错」：多图编辑只送一张、数组顺序错位、
    提示词语法不对、没连的槽留着模板样图。四次都是单点复现单点修，没有任何东西
    保证别的模板没有同一个病。这里把四条不变量按真实契约/模板锁住，
    全量矩阵由 `scripts/wf_matrix_test.py` 跑（19 个模板 × 每种素材组合 × 两条通道）。

      · 落槽顺序 = 契约声明顺序（`<Picture N>` / `<imageN>` 的 N 就是它）
      · 每条素材一条对一槽，不覆盖、不丢
      · 没传的槽连同加载链一起摘掉，不留模板样图、不留空壳节点
      · 必填素材缺失 → 明确报错，不提交一张残图
    """

    EDIT = "canvas/IMG-Qwen21Turbo-edit.json"
    ANCHOR = "canvas/WF-15-h3-anchor-continuation.json"

    @classmethod
    def setUpClass(cls):
        from app import config

        cls.dirs = [Path(folder) for folder in config.comfy_media_dirs("input")]
        cls.made = []
        if cls.dirs:
            cls.dirs[0].mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        for path in cls.made:
            try:
                path.unlink()
            except OSError:
                pass

    def _media(self, *names):
        if not self.dirs:
            self.skipTest("ComfyUI input 目录不可达，跳过（远端实例不猜文件）")
        out = []
        for name in names:
            path = self.dirs[0] / name
            if not path.exists():
                path.write_bytes(b"slot-test")
                self.made.append(path)
            out.append(name)
        return out

    def _compose(self, kind, tool, values, refs):
        from app import resource_spec, workflows

        plan = resource_spec.build_request(kind, tool, values=values, refs=refs)
        body = dict(plan["body"])
        body["workflow"] = plan["body"].get("workflow_json") or tool
        wf, _meta = workflows.build_workflow(body)
        return wf, plan

    def _img_slot(self, wf, node_id, field="image"):
        inputs = (wf.get(node_id) or {}).get("inputs") or {}
        value = inputs.get(field)
        if isinstance(value, list) and value:
            loader = wf.get(str(value[0])) or {}
            return (loader.get("inputs") or {}).get("image")
        return value

    def test_slot_order_follows_contract_declaration(self):
        """落槽顺序必须是契约声明顺序，不是「编号槽优先」。"""
        from app import workflow_spec

        entries = workflow_spec.load(self.EDIT)["entries"]
        self.assertEqual(
            workflow_spec.slot_order(entries, "images"),
            ["input_image", "ref_image_2", "ref_image_3"],
            "input_image 在契约里排第一，它就是 P1/`<image1>`")

    def test_bare_ref_array_lands_in_declaration_order(self):
        """窄接口只给一串 URL 时，P1..P3 也必须按契约顺序落槽。"""
        from app import gen_api, gen_catalog

        model = gen_catalog.model("builtin/qwen21-turbo-edit")
        payload = {
            "model_id": "builtin/qwen21-turbo-edit", "prompt": "x", "params": {},
            "refs": {"images": self._media("slot_a.png", "slot_b.png", "slot_c.png")},
            "snapshot": {"canvas_id": "t", "node_id": "n", "label": "t", "seed": 1},
        }
        req = gen_api._local_request(model, payload)
        self.assertEqual(req["vars"].get("input_image"), "slot_a.png")
        self.assertEqual(req["vars"].get("ref_image_2"), "slot_b.png")
        self.assertEqual(req["vars"].get("ref_image_3"), "slot_c.png")

    def test_compose_unwraps_slot_named_refs(self):
        """`{slot, url}` 这种条目必须解成文件名，并按槽名落位（不看数组顺序）。

        窄通道一直认这个格式，compose 以前直接 `str(item)` —— 字典被当成文件名写进
        LoadImage，ComfyUI 只会甩「Invalid image file」。两条通道对同一份报文本该
        同一套语义，所以这里锁住「解包 + 认槽名」两件事。
        """
        a, b, c = self._media("slot_n1.png", "slot_n2.png", "slot_n3.png")
        wf, plan = self._compose(
            "image", self.EDIT, {"prompt": "<image1> <image2> <image3>", "seed": 1},
            {"images": [{"slot": "ref_image_3", "url": c},
                        {"slot": "input_image", "url": a},
                        {"slot": "ref_image_2", "url": b}]})
        self.assertEqual(self._img_slot(wf, "425"), a, "input_image 这条槽说了算，不是数组第 0 条")
        self.assertEqual(self._img_slot(wf, "431"), b)
        self.assertEqual(self._img_slot(wf, "447"), c)
        self.assertEqual(plan["filled"].get("source"), a,
                         "values.source 的兜底也要认槽名，否则主图位和 ref 槽会重复")
        for blob in json.dumps(wf, ensure_ascii=False).split('"'):
            self.assertNotIn("'slot'", blob, "字典被 str() 成文件名了")

    def test_compose_keeps_every_slot_on_its_own_node(self):
        """三张图 → 425/431/447 各就各位。

        首尾帧那半段（136 的 first_frame / last_frame）随 fl2v 模板一起移出了内置集
        —— 它属于本机实验模板，仓库里不再有稳定的模板可供断言。那条语义仍由
        `scripts/wf_matrix_test.py` 在本地模板上覆盖。
        """
        names = self._media("slot_1.png", "slot_2.png", "slot_3.png")
        wf, _ = self._compose(
            "image", self.EDIT,
            {"prompt": "<image1> <image2> <image3>", "seed": 1, "source": names[0]},
            {"images": names})
        self.assertEqual(self._img_slot(wf, "425"), names[0])
        self.assertEqual(self._img_slot(wf, "431"), names[1])
        self.assertEqual(self._img_slot(wf, "447"), names[2])

    def test_slot_on_source_node_is_filename_not_link(self):
        """落点本身是 LoadImage 时写文件名，不能写连线（2026-11-21 真机踩到）。

        qwen 编辑的三张图落在 425/431/447，三个都是 LoadImage —— `image` 是控件，
        不收连线。写成 `[477, 0]` 时 ComfyUI 会把该输入解析成 None，校验报
        `'NoneType' object has no attribute 'endswith'`，而界面上只显示
        「没有可交付的文件输出」，跟真因毫无关系。inpaint 的 369(LoadImageGoohai)/526
        是同一个坑。
        """
        a, b, c = self._media("slot_src1.png", "slot_src2.png", "slot_src3.png")
        wf, plan = self._compose(
            "image", self.EDIT, {"prompt": "<image1> <image2> <image3>", "seed": 1},
            {"images": [a, b, c]})
        for node_id, want in (("425", a), ("431", b), ("447", c)):
            got = self._img_slot(wf, node_id)
            self.assertEqual(got, want, f"{node_id}.image 应该是文件名")
            self.assertIsInstance(got, str, "LoadImage.image 不能是连线")
        for extra in ("477", "478", "479"):
            self.assertNotIn(extra, wf, "落点已经是 LoadImage，不该再另建 loader（会成孤儿节点）")

        # inpaint 的两个槽同样都是 Load 源节点
        m, r = self._media("slot_mask.png", "slot_ref.png")
        wf2, _ = self._compose("image", "builtin/qwen21-turbo-inpaint",
                               {"prompt": "x", "seed": 1}, {"images": [m, r]})
        self.assertEqual(self._img_slot(wf2, "369"), m)
        self.assertEqual(self._img_slot(wf2, "526"), r)

    def test_node_errors_are_surfaced_not_swallowed(self):
        """ComfyUI 回 200 但带 node_errors 时，必须把那句话抛出来。

        它会「部分校验失败也回 200」：坏掉的那一支不执行，任务照旧入队。只看
        status_code 的话，用户最后看到的是「没有可交付的文件输出」。
        """
        from app import comfy

        text = comfy._node_error_text({"431": {
            "class_type": "LoadImage",
            "errors": [{"message": "Exception when validating inner node",
                        "details": "'NoneType' object has no attribute 'endswith'"}]}})
        self.assertIn("LoadImage", text)
        self.assertIn("endswith", text)
        self.assertEqual(comfy._node_error_text({}), "")

    def test_unprovided_slot_chain_is_removed_not_left_as_sample(self):
        """只连一张：431/447 连同缩放节点一起摘掉，模板样图不能进模型。"""
        names = self._media("slot_only.png")
        wf, _ = self._compose(
            "image", self.EDIT,
            {"prompt": "x", "seed": 1, "source": names[0]}, {"images": names})
        self.assertEqual(self._img_slot(wf, "425"), names[0])
        self.assertNotIn("431", wf, "没传的 ref_image_2 应连同 LoadImage 一起摘掉")
        self.assertNotIn("455", wf, "中间缩放节点也要摘，不然留一个没有 image 的空壳")
        self.assertNotIn("447", wf, "没传的 ref_image_3 不能留着模板样图")
        for node in wf.values():
            self.assertNotEqual((node.get("inputs") or {}).get("image"),
                                "krea2edit_src_src36.png")

    def test_missing_required_media_is_a_clear_error(self):
        """接续模板不给源视频：直接说缺什么，不提交一张残图。"""
        from fastapi import HTTPException

        from app import resource_spec, workflows

        plan = resource_spec.build_request("video", self.ANCHOR,
                                           values={"prompt": "x", "seed": 1}, refs={})
        body = dict(plan["body"])
        body["workflow"] = self.ANCHOR
        with self.assertRaises(HTTPException) as ctx:
            workflows.build_workflow(body)
        message = str(ctx.exception.detail)
        self.assertIn("缺少必填", message)
        self.assertIn("context_video", message, "要说清缺哪个变量，接口才改得动")

    def test_catalog_declares_slots_in_contract_order(self):
        """目录 `inputs.images.slots` 是画布映射 P1..Pn 的唯一依据，顺序必须是契约顺序。"""
        from app import gen_catalog

        row = gen_catalog.model("builtin/qwen21-turbo-edit")
        self.assertEqual((row.get("inputs") or {}).get("images", {}).get("slots"),
                         ["input_image", "ref_image_2", "ref_image_3"])

    def test_prompt_ref_style_matches_encoder(self):
        """Qwen 系模板必须声明 image 写法；H3 模板不声明（保持 <Picture N>）。"""
        from app import gen_catalog

        self.assertEqual(gen_catalog.model("builtin/qwen21-turbo-edit").get("prompt_ref_style"),
                         "image")
        self.assertFalse(gen_catalog.model("builtin/h3-lossless").get("prompt_ref_style"))

    def test_contract_targets_must_exist_in_template(self):
        """契约里的节点号对不上模板时必须报错，不能静默丢素材。

        节点号写死在 `.config.json` 里（`"node": "425"`），模板是另一份文件。
        模板改名/替换后 `apply_params` 会 `continue` 跳过，组装照样返回 200，
        用户只看到「参考图没生效」——2026-11-21 实测确认过这个静默。
        """
        from fastapi import HTTPException
        from app import workflow_spec, workflows

        tpl = workflows.load("canvas/IMG-Qwen21Turbo-edit.json")
        spec = workflow_spec.load("canvas/IMG-Qwen21Turbo-edit.json")
        self.assertEqual(workflow_spec.missing_targets(tpl, spec), [],
                         "内置模板与契约必须一一对上")

        broken = json.loads(json.dumps(spec))
        broken["entries"]["prompt"]["node"] = "9999"
        self.assertEqual(len(workflow_spec.missing_targets(tpl, broken)), 1)

        with mock.patch.object(workflow_spec, "load", return_value=broken):
            with self.assertRaises(HTTPException) as caught:
                workflows.build_workflow({
                    "workflow": "canvas/IMG-Qwen21Turbo-edit.json",
                    "params": {"427": {"value": "x"}},
                })
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("契约与模板不匹配", str(caught.exception.detail))


class TaskErrorTextTests(unittest.TestCase):
    """失败面板上的错误文案：dict 型 detail 不许原样 `str()`。

    用户 2026-11-21 贴回来的就是 `400: {'code': 'missing_required', 'message': …}`：
    starlette 的 `HTTPException.__str__` 把 dict detail 直接 repr，中文说明被埋进大括号里，
    既读不懂也看不出该改哪个参数。detail 自己带着 message，取它。
    """

    def test_dict_detail_uses_message(self):
        from fastapi import HTTPException
        from app import error_hints, tasks

        exc = HTTPException(status_code=400, detail={
            "code": "missing_required",
            "message": "缺少必填参数：接续源视频（context_video）",
            "params": ["context_video"]})
        text = tasks._error_text(exc)
        self.assertEqual(text, "缺少必填参数：接续源视频（context_video）（missing_required）", text)
        self.assertNotIn("{", text, "不许把 dict repr 甩给用户")
        # 仍要被认成「配置问题」：失败面板据此说「改完再点一次」，而不是劝重试
        self.assertEqual(error_hints.stage_of(text), "config")

    def test_str_detail_and_plain_exception(self):
        from fastapi import HTTPException
        from app import tasks

        self.assertEqual(tasks._error_text(HTTPException(404, "任务不存在")), "任务不存在")
        self.assertEqual(tasks._error_text(RuntimeError("ComfyUI 超时")), "ComfyUI 超时")

    def test_dict_detail_without_message_falls_back_to_json(self):
        from fastapi import HTTPException
        from app import tasks

        text = tasks._error_text(HTTPException(400, {"failed": [1]}))
        self.assertIn('"failed"', text, "没有 message 就照原样给 JSON，别丢信息")


class VOSR2SeedVR2UpscaleTests(unittest.TestCase):
    """VOSR2 + SeedVR2 高清修复：目录、契约、模板、两条提交通道要对得上。

    这条链是用户从 ComfyUI 里原样搬过来的（放大模块/VOSR2+SEEDVR2极速高清修复），
    搬进画布最容易坏的是三处：① 把「放大倍数 = 目标长边 ÷ 原图长边」这个数学节点
    丢了，长边旋钮变成假旋钮；② 只声明了 input_image，长边参数不在契约里，提交时
    被静默丢掉；③ 画布右键只认 ESRGAN，新模板摆着没人调得动。
    """

    APP = "builtin/upscale-vosr2-seedvr2"
    WF = "canvas/IMG-Upscale-VOSR2-SeedVR2.json"

    def test_app_entry_and_files(self):
        raw = json.loads((ROOT / "workflows/_spec/builtin_apps.json").read_text(encoding="utf-8"))
        by_id = {row["id"]: row for row in raw["apps"]}
        row = by_id[self.APP]
        self.assertEqual(row["kind"], "upscale")
        self.assertEqual(row["tool"], "image", "节点工具，不进选模型下拉")
        self.assertEqual(row["workflow"], self.WF)
        self.assertTrue(row["ship"], "2026-11-26 起随安装包分发：VOSR2/孤海/SeedVR2 权重在 ComfyUI 整合包里带齐")
        self.assertEqual((row["capabilities"]["ref_slots"] or {}).get("image"), 1)
        wf = ROOT / "workflows" / row["workflow"]
        self.assertTrue(wf.is_file())
        self.assertTrue(wf.with_suffix(".config.json").is_file())

    def test_contract_exposes_long_side_only(self):
        spec = json.loads((ROOT / "workflows" / self.WF).with_suffix(".config.json")
                          .read_text(encoding="utf-8"))
        std = {item["var"]: item for item in spec["standard"]}
        self.assertEqual(std["input_image"]["node"], "1", "底图落到 LoadImage")
        custom = {item["id"]: item for item in spec["custom"]}
        self.assertEqual(custom["c_long_side"]["node"], "3", "长边写进滑杆节点")
        self.assertEqual(spec["outputs"]["primary"]["node"], "17")

    def test_template_keeps_the_math_node(self):
        wf = json.loads((ROOT / "workflows" / self.WF).read_text(encoding="utf-8"))
        classes = {body["class_type"] for body in wf.values()}
        for need in ("VOSR2ModelLoader", "VOSR2Upscale", "SeedVR2Conditioning",
                     "SeedVR2PostProcessing", "KSamplerAdvanced"):
            self.assertIn(need, classes, f"模板缺 {need}")
        # 放大倍数必须是算出来的：写死 INT 就等于长边旋钮失效
        up = wf["6"]["inputs"]["upscale"]
        self.assertIsInstance(up, list, "upscale 要接数学节点的输出，不能是常量")
        self.assertEqual(wf[up[0]]["class_type"], "数学运算_孤海")

    def test_build_workflow_lands_both_values(self):
        from app import workflows

        out, rep = workflows.build_workflow({
            "model_id": self.APP, "workflow_json": self.WF,
            "vars": {"input_image": "u.png", "c_long_side": 2048},
        })
        self.assertEqual(out["1"]["inputs"]["image"], "u.png")
        self.assertEqual(out["3"]["inputs"]["值"], 2048)
        applied = rep["spec"]["applied"]
        self.assertIn("c_long_side", applied, "长边没落点就是假旋钮")

    def test_compose_channel_fills_source_and_long_side(self):
        from app import resource_spec

        res = resource_spec.build_request("image", self.APP,
                                         values={"source": "u.png"},
                                         node={"c_long_side": 6144})
        self.assertEqual(res["missing"], [])
        self.assertEqual(res["body"]["params"]["1"]["image"], "u.png")
        self.assertEqual(res["body"]["params"]["3"]["值"], 6144)

    def test_single_output_is_not_labelled_second_pass(self):
        """单输出模板不许被标成「二采精修 / 二次放大」。

        实测：VOSR2+SeedVR2 跑完，任务结果里那一条写着「二采精修」——用户以为跑了
        两遍。原因是 output_routes 在没有第二路输出时把整条链当成了「多出来的那段」，
        链里有 KSampler/Upscale 就命中二采/二次放大的标签。ESRGAN 同样中招。
        """
        from app import workflow_probe, workflows

        for wf in (self.WF, "canvas/IMG-Upscale-ESRGAN.json"):
            routes = workflow_probe.output_routes(workflows.load(wf))
            self.assertEqual(len(routes), 1, wf)
            self.assertEqual(routes[0]["label"], "成片", wf)
            self.assertEqual(routes[0]["stage"], 1, wf)
            self.assertEqual(routes[0]["only"], 0, wf)
            self.assertEqual(workflow_probe.route_modes(routes), [], "单路不给输出路数下拉")

    def test_canvas_menu_can_reach_it(self):
        js = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
        # 2026-11-22 用户：「图片放大放到这个工具中，替换之前的」——
        # 放大归「图片基础操作」（对已有像素做后处理），且两种放大合成一条入口；
        # 「AI 图像工具」只剩会重画画面的局部重绘 / 元素移除 / 扩图。
        self.assertIn("放大图片…", js, "右键基础操作里要有放大入口")
        base = js.split("label: '图片基础操作'")[1].split("label: 'AI 图像工具'")[0]
        self.assertIn("放大图片…", base, "放大要挂在基础操作组里")
        self.assertIn("upscalePick", base, "入口要调放大选档")
        ai = js.split("label: 'AI 图像工具'")[1].split("compareItem(")[0]
        self.assertNotIn("超分放大 4x", ai, "AI 图像工具里不该再留放大")
        self.assertNotIn("放大图片", ai, "放大只留基础操作这一处")
        self.assertNotIn("upscaleHd", js, "旧的「极速高清修复」独入口已并入放大选档")
        # 2026-11-29 起档位不再写死在这里：应用与档位都来自「设置 → 画布工具」的绑定，
        # 用户能换成自己导进来的工作流。
        self.assertIn("__toolLinks", js, "放大入口要按联动配置取应用")
        self.assertIn("image.upscale", js, "放大档位从槽位读")
        self.assertNotIn("builtin/upscale-vosr2-seedvr2", js,
                         "应用 id 只许出现在 tool_links.json，不许再写进右键菜单")
        studio = (ROOT / "static/js/canvas-mask-studio.js").read_text(encoding="utf-8")
        self.assertIn("slot: 'image.inpaint'", studio, "模式表里留槽位 id，不留模型 id")
        self.assertNotIn("'builtin/qwen21-turbo-inpaint'", studio,
                         "局部重绘用哪个应用由联动配置决定（注释里讲历史可以）")

    def test_canvas_channels_reference_live_tool_ids(self):
        """画布的放大通道必须引用目录里活着的条目（2026-11-25 实测翻车）。

        h3-canvas.js 的 submitVosr2 与「极清放大」曾引用 up/vosr2-image /
        up/vosr2-video / up/seedvr2-image —— 这三个 id 在 608d9ab 模板占位化时
        已从目录删除，右键放大一点就是「目录里没有 up/vosr2-image」。这条锁住：
        ① 死 id 不许在 JS 里再出现（注释除外）；② 提交通道引用的 tool id 必须在
        builtin_apps.json 里真实存在；③ 视频没有放大条目，菜单与 agent 通道都要
        如实拒，不给假入口。
        """
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        for dead in ("up/vosr2-image", "up/vosr2-video", "up/seedvr2-image"):
            self.assertNotIn(dead, js, f"目录里已删除的工具 id {dead} 不许再被引用")
        self.assertIn("builtin/upscale-vosr2-seedvr2", js,
                      "放大提交通道要指向现行目录条目")
        self.assertIn("composeUpscaleBody", js, "放大组装要收敛成一份")
        # 目标长边换算：长边 × 倍数按 64 取整夹 1024–8192（目录 params 声明的区间）
        self.assertIn("upscaleLongSide", js)
        self.assertIn("c_long_side", js, "组装请求要带输出长边")
        spec = json.loads((ROOT / "workflows/_spec/builtin_apps.json").read_text(encoding="utf-8"))
        upscales = [row for row in spec["apps"] if row.get("kind") == "upscale"]
        self.assertTrue(upscales)
        for row in upscales:
            self.assertEqual(row.get("tool"), "image",
                             f"{row['id']} 只支持图片：视频放大入口必须撤掉")
        agent_js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
        self.assertIn("视频放大暂无工具", agent_js,
                      "media.upscale 对视频节点要如实拒绝")


class NoAutoUpscaleTests(unittest.TestCase):
    """出图链路里不再有「再放大一遍」这一步（2026-11-29 用户：「去掉默认放大开关，一律不自己放大」）。

    演变：2026-11-28 从「文生图隐式默认开」收成「节点显式开」；今天连开关一起撤掉。
    起因很具体：漏网的旧画布还挂着 `upscale: true`，又拿上一轮的放大产物当底图接回来，
    于是每轮都再 ×2 —— 3072×1728 的出图被放到 6144×3456，编辑端再顶到 4096 上限、
    成片 8192，16GB 卡上必 OOM。
    现在出图就是成品；放大只剩右键「放大图片…」一条手动入口（同一条
    `builtin/upscale-vosr2-seedvr2` 链路），用户当场看着图点才跑。
    """

    def test_generation_path_never_upscales(self):
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        self.assertNotIn("n.upscale", js, "出图链路不许再读节点上的放大字段")
        self.assertNotIn("composeUpscaleBody(u,", js, "出图后不许再补跑一次放大")
        self.assertNotIn("SeedVR2 ${upScale}x", js, "产物名里不该再有放大倍数")
        self.assertNotIn("gen.upscale", js, "跑片快照不再标注放大倍数")
        # 手动入口与它依赖的组装、通道必须原样留着
        self.assertIn("composeUpscaleBody(", js)
        self.assertIn("builtin/upscale-vosr2-seedvr2", js)

    def test_switch_removed_from_image_tools(self):
        js = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
        self.assertNotIn("出图后极清", js, "那条开关已经撤掉，别再挂回右键")
        self.assertNotIn("cycleUpscale", js)
        self.assertNotIn("upscaleItemLabel", js)
        self.assertIn("放大图片…", js, "手动放大入口保留")
        self.assertIn("upscalePick", js)
        basic = js.split("label: '图片基础操作'")[1].split("label: 'AI 图像工具'")[0]
        self.assertIn("放大图片…", basic, "手动放大仍在图片基础操作组里")


class GestureReleaseTests(unittest.TestCase):
    """拖拽/平移的收尾不许只靠 window 的 mouseup（2026-11-29 用户：「画布经常卡死」）。

    mouseup 会丢：Alt+Tab、点开别的窗口、系统弹窗（选文件 / 确认框）、拖到窗口外松手。
    丢一次之后 drag 永远非空 —— 鼠标**不按键**也照样平移画布、拖节点，#board 的
    .panning 也一直挂着。用户看到的就是「画布卡死、自己乱飘、怎么点都不对」，
    刷新才恢复。实测：blur 之后 view 被无键 mousemove 一路拖走（605→865）。

    修法三条，缺一条就还有漏网场景：
      ① 窗口失焦（blur）收尾；
      ② 页面切到后台（visibilitychange → hidden）收尾；
      ③ mousemove 里发现 buttons=0 还挂着拖拽 → 立刻收尾（真拖拽 buttons 必非 0）。
    """

    def test_release_is_one_function_wired_to_all_three_sources(self):
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        self.assertIn("function releaseGestures()", js, "手势收尾要有一个统一入口")
        body = js.split("function releaseGestures()")[1].split("window.addEventListener('blur'")[0]
        self.assertIn("dragWire = null", body, "连线拖拽要一起收")
        self.assertIn("cardResize = null", body, "缩放手柄拖拽要一起收")
        self.assertIn("drag = null", body)
        self.assertIn("classList.remove('panning')", body, "平移态样式要摘掉，否则光标/命中都不对")
        self.assertIn("window.addEventListener('blur', releaseGestures)", js, "失焦必须收尾")
        self.assertIn("visibilitychange", js, "切到后台也要收尾")
        self.assertIn("releaseGestures()", js.split("visibilitychange")[1][:120])
        # 丢 mouseup 的通用兜底：没按键却还挂着拖拽
        self.assertIn("e.buttons === 0) releaseGestures()", js,
                      "mousemove 要能识别「按键已经松了但事件没来」")

    def test_normal_drag_still_saves(self):
        """收尾时若真的移动过，位置要落盘 —— 否则「拖完失焦」等于白拖。"""
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        body = js.split("function releaseGestures()")[1].split("window.addEventListener('blur'")[0]
        self.assertIn("drag.moved", body, "按 moved 判断")
        self.assertIn("scheduleSave()", body, "真移动过就要保存")


class ToolLinksTests(unittest.TestCase):
    """画布工具联动：每个工具入口背后是哪个应用 / 工作流，要在设置里看得见、换得掉。

    2026-11-29 用户原话：「这种界面是联动的配置，比如放大，关联工作流或 AI 应用，
    需要有地方配置，要不然用户也懵，同时用户可以换为自己的，图片高清或视频高清
    工具关联配置」。

    以前「放大图片…」「局部重绘…」背后调哪条模板写死在前端代码里：用户既看不见，
    也没地方换，导入自己的放大工作流之后画布根本不认。现在：
      · 清单只有一处 —— `workflows/_spec/tool_links.json`（前端不许再出现应用 id）；
      · 候选直接问目录（kind + 输入槽），加一个应用不用回来补名单；
      · 用户改动落数据目录，选回出厂那条就删覆盖；
      · 参数只递声明过的（执行器对未知参数是 400，不是忽略）；
      · 视频高清出厂不绑定 —— 没绑就不出现入口，绑了才出现（不给假入口）。
    """

    def _isolated_data(self):
        """把用户覆盖写到临时文件，别污染仓库里那份 data/tool_links.json。

        只换 TOOL_LINKS_FILE、不动 DATA_DIR —— 目录（gen_catalog）还要读仓库里的
        数据，整份换掉会让「候选来自目录」这件事测不出来。
        """
        import pathlib
        import tempfile

        from app import config

        tmp = pathlib.Path(tempfile.mkdtemp(prefix="tool-links-")) / "tool_links.json"
        old = getattr(config, "TOOL_LINKS_FILE", None)
        config.TOOL_LINKS_FILE = tmp
        self.addCleanup(lambda: setattr(config, "TOOL_LINKS_FILE", old))
        return tmp

    def test_spec_is_the_single_list(self):
        import json as _json

        from app import gen_catalog, tool_links

        raw = _json.loads((ROOT / "workflows/_spec/tool_links.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["schema"], tool_links.SCHEMA)
        ids = [row["id"] for row in raw["slots"]]
        self.assertEqual(len(ids), len(set(ids)), "槽位 id 不许重复")
        for row in raw["slots"]:
            self.assertTrue(row.get("label"), row["id"])
            self.assertTrue(row.get("entry"), f"{row['id']} 要写清这个入口在画布哪儿点")
            self.assertIn(row.get("accept"), ("image", "video"))
            default = row.get("default") or ""
            if default:
                found = gen_catalog.model(default)
                self.assertIsNotNone(found, f"{row['id']} 的出厂默认 {default} 在目录里不存在")
        # 应用 id 只在清单里；前端代码不许再把它当字面量写死（注释里讲历史可以）
        for name in ("static/js/canvas-img-context.js", "static/js/canvas-mask-studio.js"):
            js = (ROOT / name).read_text(encoding="utf-8")
            for default in {row.get("default") for row in raw["slots"] if row.get("default")}:
                self.assertNotIn(f"'{default}'", js, f"{name} 里又写死了应用 id {default}")
                self.assertNotIn(f'"{default}"', js, f"{name} 里又写死了应用 id {default}")

    def test_binding_roundtrip_and_reset(self):
        from app import gen_catalog, tool_links

        tmp = self._isolated_data()
        before = [s for s in tool_links.payload()["slots"] if s["id"] == "video.upscale"][0]
        self.assertFalse(before["bound"], "视频高清出厂不绑定：不给假入口")

        # 测试数据目录是空的（自定义应用不在），挑一个随仓库分发的视频应用当「自己的」
        app_id = "builtin/h3-lossless"
        after = [s for s in tool_links.set_binding("video.upscale", app_id)["slots"]
                 if s["id"] == "video.upscale"][0]
        self.assertTrue(after["bound"])
        self.assertEqual(after["source"], "user")
        roles = (gen_catalog.model(app_id) or {}).get("capabilities", {}).get("roles") or {}
        self.assertIn(after["ref_slot"], roles.get("video") or [],
                      "素材要落进应用声明的视频槽（槽名可能只写在能力画像里）")
        self.assertTrue(tmp.is_file(), "改动要落到数据目录的 tool_links.json")

        back = [s for s in tool_links.set_binding("video.upscale", "")["slots"]
                if s["id"] == "video.upscale"][0]
        self.assertFalse(back["bound"])
        self.assertEqual(back["source"], "default", "选回出厂那条要删覆盖，不是记成「用户改过」")

    def test_validation_is_honest(self):
        from fastapi import HTTPException

        from app import tool_links

        self._isolated_data()
        with self.assertRaises(HTTPException) as bad_kind:
            tool_links.set_binding("image.upscale", "builtin/h3-lossless")
        self.assertEqual(bad_kind.exception.status_code, 400)
        self.assertIn("输出类型不匹配", str(bad_kind.exception.detail))

        with self.assertRaises(HTTPException) as missing:
            tool_links.set_binding("image.inpaint", "custom/does-not-exist")
        self.assertEqual(missing.exception.status_code, 400)

        with self.assertRaises(HTTPException) as no_slot:
            tool_links.set_binding("nope.nope", "")
        self.assertEqual(no_slot.exception.status_code, 404)

    def test_tiers_only_when_app_declares_the_param(self):
        from app import tool_links

        self._isolated_data()
        hd = [s for s in tool_links.payload()["slots"] if s["id"] == "image.upscale"][0]
        self.assertEqual(hd["tiers"], [2048, 4096, 6144])
        self.assertEqual(hd["tiers_param"], "c_long_side")

        # ESRGAN 没有「目标长边」这个参数：换成它就别问档位、也别把参数塞给它
        rows = tool_links.set_binding("image.upscale", "builtin/upscale-esrgan")["slots"]
        esr = [s for s in rows if s["id"] == "image.upscale"][0]
        self.assertEqual(esr["tiers"], [])
        self.assertEqual(esr["tiers_param"], "")

    def test_canvas_and_settings_read_the_bindings(self):
        settings = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
        self.assertIn("id: 'tools'", settings, "设置里要有一栏「画布工具」")
        self.assertIn("/api/tool-links", settings)
        self.assertIn("smToolList", settings)
        self.assertIn("恢复默认", settings)

        client = (ROOT / "static/js/tool-links.js").read_text(encoding="utf-8")
        self.assertIn("/api/tool-links", client)
        self.assertIn("/api/gen/tasks", client, "与蒙版工作室同一条提交通道")
        self.assertIn("__mt.derive", client, "产物落新节点走同一份 derive")

        video = (ROOT / "static/js/canvas-media-tools.js").read_text(encoding="utf-8")
        self.assertIn("video.upscale", video)
        self.assertIn("!b.bound", video, "没绑定就不出现入口")
        self.assertIn("runVideoUpscale", video)

        html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
        self.assertIn("tool-links.js", html, "画布页要挂联动客户端")


class ChannelPopTwoColumnTests(unittest.TestCase):
    """执行渠道弹层是「左列渠道厂商 / 右列机器范围」两栏（2026-11-28 用户：
    「左侧还是做成相当于渠道厂商，选择后右边的范围变小」）。

    原来是一条长列表（跟随全局 → 随机可用 → 各家渠道），选谁都得上下翻，而且
    「这一家下面有几台机器、哪台在线」根本没地方看。现在左列只放清单，右列只显示
    选中的那一家。**点左列只切右列，不落盘**——换执行端是整条链路的事，
    必须点右栏底部那颗按钮（或双击左列）才写 node.channelId。
    """

    def setUp(self):
        self.js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        self.css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")
        self.pop = self.js.split("function openChannelPop")[1].split("function paintParams")[0]

    def test_two_columns_markup(self):
        self.assertIn("'<div class=\"ndch\">'", self.pop, "弹层要分左右两栏")
        self.assertIn("ndch-cats", self.pop, "左栏是渠道清单")
        self.assertIn("ndch-detail", self.pop, "右栏是选中那一家的详情")
        self.assertIn("detailHtml", self.pop, "右栏内容要按选中项单独渲染")
        # 宽度 / 两栏比例挂在 data-act 上：别的弹层（比例、参数、历史）不继承这套宽度
        self.assertIn('paramPop.dataset.act = \'channel\'', self.pop)
        self.assertIn('.nd-param-pop[data-act="channel"]', self.css)
        cats = self.css.split(".ndch-cats {")[1].split("}")[0]
        self.assertIn("width: 148px", cats, "左栏定宽，右栏才收得窄")
        det = self.css.split(".ndch-detail {")[1].split("}")[0]
        self.assertIn("flex: 1 1 auto", det, "右栏吃剩余宽度")

    def test_left_click_only_previews(self):
        handler = self.pop.split(".ndch-cat[data-ch]")[1].split("ondblclick")[0]
        self.assertIn("selId = id", handler, "点左栏只切选中项")
        self.assertNotIn("n.channelId", handler, "点左栏不许直接落盘")
        self.assertNotIn("commit(", handler, "点左栏不提交")
        # 提交只有一条路径：右栏那颗按钮（双击是快捷方式，仍走同一个 commit）
        self.assertIn("data-use=", self.pop, "右栏要有一颗「用这个渠道」")
        self.assertIn("commit(selId)", self.pop, "按钮走唯一提交函数")
        commit = self.pop.split("const commit = (id) => {")[1].split("const draw =")[0]
        self.assertIn("if (id) n.channelId = id; else delete n.channelId;", commit,
                      "空 = 删键（跟随全局靠「没有这个键」表达）")

    def test_dead_channel_readable_but_not_selectable(self):
        self.assertIn("const dead = Array.isArray(c.live_nodes) && c.live_nodes.length === 0",
                      self.pop)
        # 左栏仍可点开看原因（不 disabled），但右栏按钮置灰
        self.assertIn("label = '节点全停用，用不了'; disabled = true;", self.pop,
                      "全停用的渠道不能提交，但仍能点开看原因")
        self.assertIn("(disabled ? ' disabled' : '')", self.pop)
        self.assertIn("if (!ent || ent.dead) return;", self.pop,
                      "双击也要挡住已停用的渠道")

    def test_external_vendor_listed_but_never_pinned(self):
        """模型接入的厂商（A2A Fans）要出现在同一份清单里，但不能被钉成渠道。

        2026-11-28 用户：「还有刚刚新增的 a2a 厂商呢」—— 渠道弹层只列 ComfyUI
        渠道（protocol='comfyui'），模型接入里刚接的 A2A Fans 根本不出现。它是
        providers.json 里的连接（/api/model-providers），不是执行端。
        """
        # 数据源：exec-channels 之外再拉模型接入；两边的外部厂商按 base 去重
        self.assertIn("'/api/model-providers'", self.js)
        self.assertIn("function vendorRows", self.js)
        self.assertIn("function mergeVendors", self.js)
        self.assertIn("chState.extChannels = all.filter(c => c.protocol === 'external')", self.js)
        self.assertIn("all.filter(c => c.protocol === 'comfyui')", self.js,
                      "外部厂商不许混进 ComfyUI 渠道列表与「随机可用」口径")
        # 左栏第三组
        self.assertIn("外部 API 厂商", self.pop, "左栏要有外部 API 厂商分组")
        self.assertIn("kind: 'ext'", self.pop)
        # 节点用的正是这一家的模型 → pill 改写厂商名（以前固定写节点 channelId）
        pill = self.js.split("function channelPill")[1].split("function openChannelPop")[0]
        self.assertIn("const ext = extVendorOf(n);", pill)
        self.assertIn("'执行厂商：'", pill)
        label = self.js.split("function channelLabel")[1].split("function channelPill")[0]
        self.assertIn("if (ext) return ext.name;", label)
        # 钉不上渠道：提交函数对 ext 与「外部模型节点」都直接返回
        self.assertIn("if (id && extRows().some(c => c.id === id)) return;", self.pop)
        self.assertIn("if (mine) return;", self.pop)
        # 外部模型节点：ComfyUI 那三档按钮改成「换回本地模板并用这家」，
        # 点了清模型 + 钉渠道（渠道与模型联动，不再是一颗死掉的灰按钮）
        self.assertIn("const backToLocal = !!(mine && e.kind !== 'ext');", self.pop)
        self.assertIn("'换回本地模板并用「'", self.pop)
        self.assertIn("const switchBack = (ent) =>", self.pop)
        self.assertIn("if (mine) switchBack(ent);", self.pop)
        # 厂商清单是异步拉的：mine 每次 draw 重算，不能在开放时算一次就冻住；
        # 名单回来时连「执行厂商」那一栏也要纠正到外部 API
        self.assertIn("const syncMine = () =>", self.pop)
        self.assertIn("if (!picked && mine) { vendorTab = 'external'; selId = mine.id; }", self.pop)

    def test_machine_list_is_shown_in_right_column(self):
        self.assertIn("machinesHtml", self.pop, "右栏要列出这一家的机器")
        self.assertIn("live_nodes", self.pop, "渠道的机器清单取 live_nodes")
        self.assertIn("available", self.pop, "随机可用取在线节点清单")
        # 名字与地址相同时不重复写两遍（有些节点 label 就是 host）
        row = self.pop.split("const machineRow =")[1].split("const machinesHtml")[0]
        self.assertIn("sub !== name", row)

    def test_endpoint_config_is_spelled_out(self):
        """「明确 comfyui 配置」（2026-11-28 用户）：右栏每个端点要写出
        地址 / 并发 / 要不要 Token。只看渠道名（本机 ComfyUI、仙云宫-1）分不清
        连的到底是哪个 ComfyUI，云端那台尤其只能靠猜。"""
        self.assertIn("const endpointRow = (it) =>", self.pop)
        self.assertIn("const epText = (it) =>", self.pop)
        ep = self.pop.split("const epText = (it) =>")[1].split("const endpointRow")[0]
        for key in ("it.url", "'并发 '", "需 Token", "免 Token"):
            self.assertIn(key, ep, "端点配置行缺 %s" % key)
        # 机器行专用 endpointRow（不是给外部模型用的 machineRow）
        self.assertIn("list.map(endpointRow)", self.pop)
        # label 就是 host 时不重复写名字（否则上面截断一行、下面完整一行，同一件事两遍）
        self.assertIn("label !== host", self.pop)
        # 左栏分组写明这是 ComfyUI 执行端，不是笼统的「渠道厂商」
        self.assertIn("ComfyUI 执行端", self.pop)


class ChannelModelLinkTests(unittest.TestCase):
    """执行渠道与模型必须联动（2026-11-28 用户：「执行渠道和模型要有联动」）。

    以前两边各说各话：渠道弹层把外部厂商的模型当只读清单摆着，底部按钮写
    「由模型决定」死灰一片；模型菜单不知道节点钉了哪条渠道，外部模型的醒目标签
    也只是笼统的「外部 API」。现在两条路都通：

    * 渠道 → 模型：右栏列出的厂商模型可点（点一行就换成它），ComfyUI 渠道那颗
      按钮改成「换回本地模板并用这家」（清模型 + 钉渠道，一步到位）；
    * 模型 → 渠道：菜单头写「执行：xxx」，外部模型行标厂商名而不是「外部 API」，
      节点钉着 ComfyUI 渠道时在悬停里说清「选它会改执行厂商」。
    """

    @classmethod
    def setUpClass(cls):
        cls.dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        cls.menu = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
        cls.pop = cls.dock.split("function openChannelPop")[1].split("function paintParams")[0]
        cls.css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")

    def test_vendor_models_are_clickable_and_route_through_one_writer(self):
        self.assertIn("data-extmodel=", self.pop, "外部厂商的模型行要可点")
        self.assertIn("const applyModel = (mid, vendorName) =>", self.pop)
        # 换模型只有一条写路径：模型菜单的 pickModel（customModel/workflow/params 的规则只有一份）
        self.assertIn("window.__cmm.pick(mid, target)", self.pop)
        self.assertNotIn("n.customModel = {", self.pop,
                         "渠道弹层不许自己拼 customModel，否则两处规则会漂")
        # 产物兼容复用菜单那份判定，别在 dock 里再写一套
        self.assertIn("window.__cmm.fits", self.pop)
        self.assertIn("ndch-mp", self.css, "可点的模型行要有自己的样式")

    def test_vendor_without_compatible_models_says_so(self):
        self.assertIn("这一家没有能用于", self.pop, "没有该产物模型时要说明，不是灰着不说")
        self.assertIn("这一家没有' + kindWord + '模型", self.pop)

    def test_comfy_channel_button_switches_back_to_local_template(self):
        self.assertIn("const switchBack = (ent) =>", self.pop)
        self.assertIn("window.__cmm.pick('', target)", self.pop, "清模型也要走唯一写入口")
        self.assertIn("target.channelId = ent.id", self.pop)
        self.assertIn("'换回本地模板并用「'", self.pop)
        self.assertIn("'换回本地模板并跟随全局'", self.pop)

    def test_model_menu_exposes_pick_for_other_entry_points(self):
        self.assertIn("function pickModel(id, forNode)", self.menu)
        self.assertIn("var node = forNode || currentNode();", self.menu)
        self.assertIn("pick: pickModel,", self.menu, "__cmm 要暴露唯一写入口")

    def test_model_menu_names_the_execution_side(self):
        # 外部模型标厂商名（A2A Fans），不是笼统的「外部 API」
        self.assertIn("state.vendorOf[vm]", self.menu)
        self.assertIn("function loadVendors", self.menu)
        # 菜单头写「执行：xxx」，节点钉的渠道与全局默认要分开说
        self.assertIn("' · 执行：' + exec.label", self.menu)
        self.assertIn("function execOf(node)", self.menu)
        self.assertIn("state.channelNames[cid] || cid", self.menu, "钉的渠道要写名字，不是裸 id")
        # 钉了 ComfyUI 渠道却选外部模型：不挡，但要说清会改执行厂商
        self.assertIn("选它会把这个节点的执行厂商换成", self.menu)


class VendorPolicyTests(unittest.TestCase):
    """执行厂商是第一层（2026-11-28 用户：「执行厂商：comfyui 或 外部API，当选 comfyui
    的时候可以设置 是跟随全局 或 随机可用 或指定。然后根据这个策略再进一步筛选可用模型」）。

    * 弹层顶部是厂商开关（ComfyUI / 外部 API），左栏只列当前厂商的第二层：
      ComfyUI → 跟随全局 / 随机可用 / 执行端；外部 API → 哪一家；
    * 切厂商只换栏、不落盘；写 `node.vendor` 只在真正提交时（选渠道 / 点模型）；
    * 模型菜单按 vendor 收窄候选集，被挡掉的个数写在脚注里，不让人以为模型丢了。
    """

    @classmethod
    def setUpClass(cls):
        cls.dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
        cls.menu = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
        cls.pop = cls.dock.split("function openChannelPop")[1].split("function paintParams")[0]
        cls.css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")

    def test_vendor_switch_is_the_first_level(self):
        self.assertIn('data-vendor="comfyui"', self.pop)
        self.assertIn('data-vendor="external"', self.pop)
        self.assertIn("let vendorTab = vendorOf(n);", self.pop, "打开时停在节点现在那一类厂商上")
        self.assertIn("function vendorOf(n)", self.dock)
        # 顶部开关 + 下面两栏：一条横条不能塞进左栏，否则又变成「同级清单」
        self.assertIn("'<div class=\"ndch-main\">'", self.pop)
        self.assertIn(".ndch-vendor", self.css)
        self.assertIn(".ndch-main", self.css)

    def test_switching_vendor_only_previews(self):
        seg = self.pop.split("querySelectorAll('[data-vendor]')")[1] \
            .split("querySelectorAll('.ndch-cat[data-ch]')")[0]
        self.assertIn("vendorTab = v;", seg)
        self.assertNotIn("n.vendor", seg, "切栏只是预览，不能写节点")
        commit = self.pop.split("const commit = (id) =>")[1].split("const draw")[0]
        self.assertIn("n.vendor = 'comfyui';", commit, "ComfyUI 这一栏提交时把厂商一并钉住")

    def test_pill_says_external_when_vendor_is_external(self):
        # 厂商切到外部 API、还没挑模型：pill 不能继续挂渠道名
        self.assertIn("if (vendorOf(n) === 'external') return '外部 API';", self.dock)
        self.assertIn("执行厂商：外部 API", self.dock)

    def test_model_menu_filters_by_vendor(self):
        self.assertIn("function vendorOfNode(node)", self.menu)
        self.assertIn("var vd = vendorOfNode(node);", self.menu)
        self.assertIn("(vd === 'external') !== isExt", self.menu,
                      "ComfyUI 与外部 API 的模型集必须互斥")
        self.assertIn("hiddenByVendor", self.menu)
        self.assertIn("模型按这个策略已隐藏", self.menu)
        self.assertIn("cmm-foot-dim", self.menu)
        # pickModel 是唯一写入口：选模型时厂商跟着写
        pick = self.menu.split("function pickModel(id, forNode)")[1].split("state.renderedFor = ''")[0]
        self.assertIn("node.vendor = 'comfyui';", pick)
        self.assertIn("? 'external' : 'comfyui'", pick)


class DistributionConfigTests(unittest.TestCase):
    """安装包分发配置（app/distribution.py）。

    这里的断言都在防同一类事故：**页面上的下载入口指向一个过期的包**。
    配置是给用户手改的，所以「改坏 / 缺字段 / 塞个 javascript:」都必须降级而不是崩。
    """

    def setUp(self):
        from app import distribution
        self.d = distribution

    def test_default_matches_current_version(self):
        """默认配置里的最新版本必须等于代码版本 —— 否则新装机器第一眼就是错的。"""
        from app import __version__
        latest = self.d.DEFAULTS["windows"]["latest"]
        self.assertEqual(latest["version"], __version__)
        self.assertIn(latest["version"], latest["file"])

    def test_override_deep_merges_and_replaces_lists(self):
        """用户文件逐键覆盖；列表整体替换（删掉的旧包不能又被默认值补回来）。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "distribution.json"
            target.write_text(json.dumps({
                "windows": {
                    "passcode": "abcd",
                    "latest": {"version": "9.9.9"},
                    "archive": [],
                }
            }, ensure_ascii=False), encoding="utf-8")
            cfg = self.d.load(target)
        win = cfg["windows"]
        self.assertEqual(win["passcode"], "abcd")
        self.assertEqual(win["latest"]["version"], "9.9.9")
        # 没写的键保留默认值（深合并），否则改一个字段会把整块配置弄丢
        self.assertTrue(win["latest"]["file"])
        self.assertTrue(win["share_url"])
        self.assertEqual(win["archive"], [])

    def test_broken_file_falls_back_to_defaults(self):
        """坏 JSON 不能让下载入口消失：退回默认值，不抛异常。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "distribution.json"
            target.write_text("{ 这不是 JSON", encoding="utf-8")
            cfg = self.d.load(target)
        self.assertEqual(cfg["windows"]["latest"]["version"],
                         self.d.DEFAULTS["windows"]["latest"]["version"])

    def test_link_carries_passcode_and_rejects_js_url(self):
        """链接要带提取码；非 http(s) 一律拒绝（它会变成前端可点的 href）。"""
        self.assertEqual(
            self.d.build_link({"share_url": "https://pan.quark.cn/s/abc", "passcode": "abcd"}),
            "https://pan.quark.cn/s/abc?pwd=abcd")
        self.assertEqual(
            self.d.build_link({"share_url": "https://pan.quark.cn/s/abc?pwd=abcd", "passcode": "abcd"}),
            "https://pan.quark.cn/s/abc?pwd=abcd")
        self.assertEqual(self.d.build_link({"share_url": "https://pan.quark.cn/s/abc"}) ,
                         "https://pan.quark.cn/s/abc")
        self.assertEqual(self.d.build_link({"share_url": "javascript:alert(1)", "passcode": "x"}), "")

    def test_status_flags_stale_package(self):
        """包比代码旧要标 stale：那几乎总是「发了版忘了传包」。"""
        from app import __version__
        win = self.d.DEFAULTS["windows"]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "distribution.json"
            target.write_text(json.dumps({"windows": {"latest": {"version": "0.0.1"}}}),
                              encoding="utf-8")
            with mock.patch.object(self.d, "path", return_value=target):
                stale = self.d.status()
            target.write_text(json.dumps({"windows": {"latest": {"version": __version__}}}),
                              encoding="utf-8")
            with mock.patch.object(self.d, "path", return_value=target):
                same = self.d.status()
        self.assertTrue(stale["stale"])
        self.assertFalse(stale["windows"]["latest"]["version"] == __version__)
        self.assertFalse(same["stale"])
        self.assertTrue(same["windows"]["link"].startswith("https://"))


class HomeMoveTests(unittest.TestCase):
    """数据根搬家（app/home_move.py）。

    这一组只防一种事故：**换目录之后用户的画布不见了**。所以要盯的既不是「复制
    成功」本身，而是三处边界：不能复制到自己、不能把空目录当成搬完了、索引库
    必须是完整的一代（SQLite 在线备份，而不是拷主文件）。
    """

    def setUp(self):
        from app import home_move
        self.hm = home_move
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="hm-home-"))
        self.home = self.root / "home"
        (self.home / "data" / "canvases").mkdir(parents=True)
        (self.home / "data" / "canvases" / "c1.json").write_text('{"id":"c1"}', encoding="utf-8")
        (self.home / "data" / "library.db").parent.mkdir(parents=True, exist_ok=True)
        # 真的建一个库并写一行，才能验证 backup 搬的是数据而不只是空文件。
        with sqlite3.connect(str(self.home / "data" / "library.db")) as conn:
            conn.execute("CREATE TABLE assets (id TEXT PRIMARY KEY)")
            conn.execute("INSERT INTO assets (id) VALUES ('a1')")
        (self.home / "assets" / "2026").mkdir(parents=True)
        (self.home / "assets" / "2026" / "x.png").write_bytes(b"png")
        (self.home / "data" / "tmp").mkdir(parents=True)
        (self.home / "data" / "tmp" / "huge.bin").write_bytes(b"0" * 1024)
        (self.home / "logs").mkdir()
        (self.home / "logs" / "a.log").write_text("x", encoding="utf-8")
        (self.home / "workflows").mkdir()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _target(self, name="newhome"):
        return self.root / name

    def test_rejects_self_and_nested_targets(self):
        """写到自己 / 自己内部 / 自己的上级都必须拒 —— 后者是 copytree 的无限递归。"""
        with self.assertRaises(self.hm.MoveError):
            self.hm.check_target(self.home, self.home)
        with self.assertRaises(self.hm.MoveError):
            self.hm.check_target(self.home, self.home / "assets" / "moved")
        with self.assertRaises(self.hm.MoveError):
            self.hm.check_target(self.home, self.home / "data")

    def test_plan_only_does_not_touch_disk(self):
        """migrate=False 只报数，不能建目录 —— 用户还没点确认。"""
        dst = self._target()
        out = self.hm.run(self.home, dst, migrate=False)
        self.assertFalse(dst.exists())
        self.assertTrue(out["empty"])
        self.assertGreaterEqual(out["files"], 2)
        self.assertFalse(out["migrated"])

    def test_copy_keeps_canvas_assets_and_db_data(self):
        dst = self._target()
        out = self.hm.run(self.home, dst, migrate=True)
        self.assertTrue(out["migrated"])
        self.assertTrue((dst / "data" / "canvases" / "c1.json").is_file())
        self.assertTrue((dst / "assets" / "2026" / "x.png").is_file())
        self.assertEqual(out["db"], "copied")
        with sqlite3.connect(str(dst / "data" / "library.db")) as conn:
            rows = conn.execute("SELECT id FROM assets").fetchall()
        self.assertEqual(rows, [("a1",)], "索引库必须是完整快照，不是空库或半截文件")

    def test_skips_tmp_and_logs(self):
        """tmp 可能几个 GB、logs 属于旧机器的排障记录，都不该跟着搬。"""
        dst = self._target()
        self.hm.run(self.home, dst, migrate=True)
        self.assertFalse((dst / "data" / "tmp" / "huge.bin").exists())
        self.assertFalse((dst / "logs").exists())
        self.assertFalse((dst / "data" / "library.db-wal").exists())

    def test_reports_non_empty_target(self):
        """目标里已经有人家的东西时必须如实说，前端据此提示「会被覆盖」。"""
        dst = self._target()
        dst.mkdir()
        (dst / "keep.txt").write_text("x", encoding="utf-8")
        out = self.hm.run(self.home, dst, migrate=False)
        self.assertFalse(out["empty"])
        self.assertTrue(out["existing"])

    def test_empty_home_is_not_an_error(self):
        """新装机器上一个空数据根也能「搬家」，只复制到 0 个文件。"""
        empty = self.root / "empty-home"
        empty.mkdir()
        out = self.hm.run(empty, self._target("empty-dst"), migrate=True)
        self.assertEqual(out["files"], 0)
        self.assertTrue(out["migrated"])


class DesktopHomeDefaultTests(unittest.TestCase):
    """安装器与壳的「默认数据根」必须逐字一致 —— 跨语言常量，编译器帮不上忙。

    两处各自演进过：安装器默认 `%LOCALAPPDATA%\\com.yunhai.canvas`（隐藏目录），
    壳默认 `app_local_data_dir`（同一个地方）。0.2.5 改成用户可见的
    `%USERPROFILE%\\YunHaiCanvasData`，最怕的就是只改一边：装完落在 A、直接跑 exe
    落在 B，用户会看到两套画布。0.2.6 起默认根是「安装目录下的一层」。

    第二个主题是**交互**：0.2.5/0.2.6 在点「安装」之后弹一个选文件夹的框，用户读成
    报错提示，也看不到安装目录。0.2.7 换成向导里的「选择安装位置」页（模板
    `nsis/installer.nsi` 替换掉上游的 MUI_PAGE_DIRECTORY），两个目录并排改。
    """

    @classmethod
    def setUpClass(cls):
        root = pathlib.Path(__file__).resolve().parents[1]
        cls.root = root
        cls.nsh = (root / "desktop" / "src-tauri" / "installer-hooks.nsh").read_text(
            encoding="utf-8-sig")
        cls.rs = (root / "desktop" / "src-tauri" / "src" / "home.rs").read_text(
            encoding="utf-8")
        cls.tpl = (root / "desktop" / "src-tauri" / "nsis" / "installer.nsi").read_text(
            encoding="utf-8-sig")

    def test_default_dir_name_matches_both_sides(self):
        """默认数据根 = 安装目录里的一层，两边必须同一个名字。

        0.2.6 起默认值从 `%USERPROFILE%\\YunHaiCanvasData` 改成
        `$INSTDIR\\YunHaiCanvasData`（安装目录下的一层子目录），壳侧对应
        「主程序所在目录 + 同名子目录」。名字写错一边，装完落在 A、直接跑 exe
        落在 B，用户就会看到两套画布。
        """
        m = re.search(r'DATA_DIR_NAME:\s*&str\s*=\s*"([^"]+)"', self.rs)
        self.assertIsNotNone(m, "home.rs 里找不到 DATA_DIR_NAME")
        name = m.group(1)
        self.assertEqual(name, "YunHaiCanvasData")
        # 安装器：默认值从 $INSTDIR 派生（$PROFILE 只是 $INSTDIR 为空时的兜底）
        self.assertIn(f'StrCpy $TYC_DATA_DIR "$INSTDIR\\{name}"', self.nsh)
        # 壳：默认根取主程序所在目录，而不是用户目录
        self.assertIn("std::env::current_exe()", self.rs)
        self.assertIn("dir.join(DATA_DIR_NAME)", self.rs)

    def test_data_dir_is_a_wizard_page_not_a_popup(self):
        """数据目录在向导里选，不在点「安装」之后弹框问。

        安装阶段（NSIS_HOOK_PREINSTALL）里**一句 SelectFolderDialog 都不该有**：
        那是 0.2.5/0.2.6 的做法，用户把突然弹出的文件夹框读成错误提示。
        页面本身来自自定义模板，所以断言模板里那一页在、上游的目录页已撤掉。
        """
        start = self.nsh.index("!macro NSIS_HOOK_PREINSTALL")
        body = self.nsh[start:self.nsh.index("!macroend", start)]
        self.assertNotIn("SelectFolderDialog", body)
        # 静默安装会永久卡在一个看不见的确认框上（0.2.4 实测过），注释里提到可以，
        # 真调用不行
        self.assertNotIn("MessageBox MB_", body)

        self.assertIn("Page custom TauriLocPageCreate TauriLocPageLeave", self.tpl)
        self.assertNotIn("!insertmacro MUI_PAGE_DIRECTORY", self.tpl)

    def test_page_carries_both_directories(self):
        """一页里两个目录：安装目录 + 数据目录，都带浏览按钮。"""
        page = self.nsh[self.nsh.index("Function TauriLocPageCreate"):
                        self.nsh.index("FunctionEnd", self.nsh.index("Function TauriLocPageCreate"))]
        self.assertEqual(page.count("${NSD_CreateText}"), 2)
        self.assertIn("$INSTDIR", page)
        self.assertIn("$TYC_DATA_DIR", page)
        self.assertEqual(page.count("${NSD_OnClick}"), 2)

    def test_uninstall_keeps_data_unless_asked(self):
        """卸载默认保留数据，只有勾了「删除应用数据」才清掉。

        默认根就在 $INSTDIR 里，模板只做非递归 `RMDir "$INSTDIR"`，所以数据本来
        就活下来 —— 这是要的（重装能接上）。反过来，勾了删除还留着几百 MB 画布，
        那句「删除应用数据」就是一句谎话。断言两件事：删除被复选框挡住，且只删
        $INSTDIR 里的那份（用户改到别处的目录不碰）。
        """
        start = self.nsh.index("!macro NSIS_HOOK_PREUNINSTALL")
        body = self.nsh[start:self.nsh.index("!macroend", start)]
        self.assertIn('StrCmp $DeleteAppDataCheckboxState "1"', body)
        self.assertIn('StrCmp $UpdateMode "1"', body)
        self.assertIn('RMDir /r "$INSTDIR\\YunHaiCanvasData"', body)
        # 只出现这一条 RMDir /r：没有对其它路径的递归删除
        self.assertEqual(body.count("RMDir /r"), 1)

    def test_upgrade_prefills_previous_choice(self):
        """有指针 = 预填上次的数据目录，用户直接「下一步」就是沿用原配置。

        改页面不等于放松这条：升级吃到空目录对用户就是「画布全没了」。所以指针值
        必须直接进 $TYC_DATA_DIR（也就是页面输入框的初值），副标题还要明说「已沿用」。
        """
        self.assertIn('StrCpy $TYC_HAS_POINTER "1"', self.nsh)
        self.assertIn('StrCpy $TYC_DATA_DIR "$1"', self.nsh)
        self.assertIn("已沿用上次的数据位置", self.nsh)

    def test_page_leaves_install_dir_with_data_following(self):
        """改了安装目录、数据目录没单独指定过 → 数据跟着走。

        OnChange 在真实键盘输入时实时更新；程序化改文本不触发 EN_CHANGE（自动化里
        复现过），所以离开页面时再判一次，保证结果不依赖那个通知。
        """
        leave = self.nsh[self.nsh.index("Function TauriLocPageLeave"):
                         self.nsh.index("FunctionEnd", self.nsh.index("Function TauriLocPageLeave"))]
        self.assertIn('StrCmp $1 "$TauriPrevInstall\\YunHaiCanvasData"', leave)
        self.assertIn('StrCpy $1 "$0\\YunHaiCanvasData"', leave)
        self.assertIn('StrCpy $INSTDIR "$0"', leave)

    def test_custom_template_is_wired_in_config(self):
        """自定义模板必须在 tauri.conf.json 里显式接上，否则改的是死文件。"""
        conf = json.loads((self.root / "desktop" / "src-tauri" / "tauri.conf.json").read_text(
            encoding="utf-8"))
        self.assertEqual(conf["bundle"]["windows"]["nsis"]["template"], "nsis/installer.nsi")
        self.assertTrue((self.root / "desktop" / "src-tauri" / "nsis" / "installer.nsi").is_file())

    def test_pointer_encoding_matches_shell(self):
        """指针文件两处都写 UTF-16LE 带 BOM，否则升级读成乱码会重置用户的选择。"""
        self.assertIn("FileWriteUTF16LE /BOM", self.nsh)
        self.assertIn("0xFF, 0xFE", self.rs)


class ImageSizeToAspectTests(unittest.TestCase):
    """画布只递宽高、模板却只认「画幅 + 清晰度」时，比例必须真的落进工作流。

    真实事故（2026-11-22）：`Qwen2.1 Turbo 九步｜生图` 的 request.params 只有
    `aspect_ratio` / `megapixels`，画布图片节点一直递 width/height。宽高被静默
    丢掉，画幅停在模板原值 9:16 —— 用户选 4:3 + 1K，出来是 768×1376 的竖图，
    节点框也跟着按竖版吸附成 443 高，用户看到的就是「分辨率不对」。
    """

    WORKFLOW = "canvas/IMG-Qwen21Turbo-t2i.json"
    TOOL = "builtin/qwen21-turbo-t2i"

    def _entries(self):
        from app import workflow_spec

        return workflow_spec.load(self.WORKFLOW).get("entries") or {}

    def test_landscape_size_maps_to_template_enum(self):
        from app import gen_resolutions

        got = gen_resolutions.vars_from_size(self._entries(), {}, 1024, 768)
        self.assertEqual(got.get("aspect_ratio"), "4:3 (Standard)")
        # 1024×768 ÷ 1024² = 0.75：ResolutionSelector 的 total 是 mp × 1024²，
        # 按 /1e6 算会得 0.79 → 落地 1056×792，比用户选的尺寸大一档。
        self.assertAlmostEqual(float(got.get("megapixels")), 0.75, places=4)
        # 这一对（画幅 + MP）交回 ResolutionSelector 算，落地必须正好是 1024×768：
        # 用户选的 4:3 不能靠「看起来差不多」蒙对。
        from app.gen_presets import selector_size

        self.assertEqual(selector_size(4, 3, float(got["megapixels"])), (1024, 768))

    def test_portrait_size_keeps_portrait(self):
        from app import gen_resolutions

        got = gen_resolutions.vars_from_size(self._entries(), {}, 576, 1024)
        self.assertEqual(got.get("aspect_ratio"), "9:16 (Portrait Widescreen)")
        self.assertAlmostEqual(float(got.get("megapixels")), 0.5625, places=4)

    def test_megapixels_respects_contract_limits(self):
        """模板声明 min/max 时按声明夹住：写超限值会在 coerce 阶段整单拒掉。

        Qwen 原生 2K，但 ComfyUI ResolutionSelector 本身收 0.1–16MP；
        契约上限是 16（2026-11-23 从 4 放开，让画布手填 4K 不被静默夹小）。
        这里断言「不越过契约声明」，不写死具体数字——契约改了这条仍成立。
        """
        from app import gen_resolutions

        decl = (self._entries().get("megapixels") or {}).get("def") or {}
        ceiling = float(decl.get("max") or 16)
        got = gen_resolutions.vars_from_size(self._entries(), {}, 4096, 4096)
        self.assertLessEqual(float(got.get("megapixels")), ceiling)
        # 再大一圈（超 4096）也只夹到契约上限，不会越界到节点拒单
        got = gen_resolutions.vars_from_size(self._entries(), {}, 8192, 8192)
        self.assertLessEqual(float(got.get("megapixels")), ceiling)

    def test_build_request_writes_ratio_for_builtin_t2i(self):
        """走真实目录条目：4:3 必须写成 498.aspect_ratio，而不是消失。"""
        from app import resource_spec

        out = resource_spec.build_request(
            "image", self.TOOL, {"prompt": "一只黑猫", "seed": 7,
                                 "width": 1024, "height": 768})
        patch = out["body"]["params"]
        self.assertEqual(patch["498"]["aspect_ratio"], "4:3 (Standard)")
        self.assertAlmostEqual(float(patch["498"]["megapixels"]), 0.75, places=4)
        # 502 的宽高是 ResolutionSelector 的连线驱动的，写进去也不生效；
        # 但它确实是 batch_size 的落点，缺省 1 会写进来，不能把这两件事混为一谈。
        self.assertEqual(patch.get("502"), {"batch_size": 1})

    def test_build_request_writes_custom_size_for_builtin_edit(self):
        """2026-11-24：多图编辑的比例必须落到输出 latent，不再跟着参考图走。

        现场（2026-11-24）：参考图 928×1241、画布选 16:9 + 1K，产出仍是
        896×1184 的竖图。根因是编辑契约没有画幅落点，426 开关又走 430 那条
        按参考图尺寸生成的 latent。现在宽高直写 445，开关改为 on_true。
        """
        from app import resource_spec, workflows

        out = resource_spec.build_request(
            "image", "builtin/qwen21-turbo-edit",
            {"prompt": "测试", "seed": 7, "width": 1024, "height": 576,
             "source": "ref.png", "megapixels": 0.5625})
        patch = out["body"]["params"]
        self.assertEqual(patch["445"]["width"], 1024)
        self.assertEqual(patch["445"]["height"], 576)
        workflow, _ = workflows.build_workflow(out["body"])
        self.assertTrue(workflow["426"]["inputs"]["switch"])
        self.assertEqual(workflow["445"]["inputs"]["width"], 1024)
        self.assertEqual(workflow["445"]["inputs"]["height"], 576)
        # 参考图缩放仍只改总像素，不拿画布比例去裁素材本身
        self.assertAlmostEqual(float(patch["448"]["megapixels"]), 0.5625, places=4)

    def test_edit_model_exposes_size_capability(self):
        """目录能力必须跟着契约走：宽高可落地，就不该再挂「不锁画幅」的说明。"""
        from app import gen_catalog, gen_resolutions, workflow_spec

        row = gen_catalog.model("builtin/qwen21-turbo-edit")
        entries = workflow_spec.load(row["workflow"]).get("entries") or {}
        info = gen_resolutions.describe(row, entries)
        self.assertEqual(info["targets"], ["width", "height"])
        self.assertNotIn("跟随参考图", info["note"])

    def test_template_that_accepts_width_height_is_untouched(self):
        """认宽高的模板原样递下去（krea2 / moss / fx-image 这条链路本来就对）。"""
        from app import resource_spec

        values = {"prompt": "猫", "width": 1024, "height": 768}
        self.assertEqual(
            resource_spec._size_from_wh({"width": "601.width", "height": "601.height"},
                                        {}, {}, dict(values)),
            values)
        # 连尺寸变量都没有的模板（分辨率固定）也不许瞎换算
        self.assertEqual(
            resource_spec._size_from_wh({"prompt": "500.value"}, {}, {}, dict(values)),
            values)

    def test_explicit_aspect_wins_over_conversion(self):
        """调用方自己给了画幅就别改：换算只补空缺。"""
        from app import resource_spec

        out = resource_spec.build_request(
            "image", self.TOOL, {"prompt": "猫", "seed": 1, "width": 1024, "height": 768,
                                 "aspect_ratio": "16:9"})
        self.assertEqual(out["body"]["params"]["498"]["aspect_ratio"], "16:9 (Widescreen)")


class H3AudioMuteExplicitTests(unittest.TestCase):
    """静音出片是显式开关：不声明就一律保留模型音轨，让提示词里的音效/配乐能出声。

    无参考音频 ≠ 没声音：H3 音画同出，hybrid 基座按提示词生成 soundscape/music。
    早先的「无音频自动静音」会把这条正常路径一起干掉，已撤销。
    """

    def _workflow(self, model_audio=True):
        source = "121" if model_audio else "182"
        return {
            "121": {"class_type": "VAEDecodeAudio",
                    "inputs": {"samples": ["125", 0], "vae": ["235", 0]}},
            "182": {"class_type": "LoadAudio", "inputs": {"audio": "user.wav"}},
            "136": {"class_type": "MiniMaxH3ReferenceToVideo",
                    "inputs": {"prompt": "x"}},
            "148": {"class_type": "VHS_VideoCombine",
                    "inputs": {"images": ["122", 0], "audio": [source, 0],
                               "format": "video/h264-mp4"}},
        }

    def _build(self, workflow, **kwargs):
        from app import workflows
        return workflows.build_workflow({"workflow_json": workflow, **kwargs})

    def test_no_declaration_keeps_track(self):
        """回归：什么都没声明时必须保留音轨，否则按提示词生成的配乐会被误删。"""
        built, meta = self._build(self._workflow())
        self.assertIn("audio", built["148"]["inputs"])
        self.assertNotIn("mute_audio", meta.get("spec", {}))

    def test_no_audio_ref_still_keeps_track(self):
        """没给参考音频也不能自动静音——这正是提示词出声的路径。"""
        built, meta = self._build(
            self._workflow(),
            params={"136": {"ref_audios.ref_audio_0": None}})
        self.assertIn("audio", built["148"]["inputs"])
        self.assertNotIn("mute_audio", meta.get("spec", {}))

    def test_explicit_false_keeps_track(self):
        """显式关掉静音保留音轨。"""
        built, meta = self._build(self._workflow(), mute_audio=False)
        self.assertIn("audio", built["148"]["inputs"])
        self.assertNotIn("mute_audio", meta.get("spec", {}))

    def test_explicit_true_mutes(self):
        built, meta = self._build(self._workflow(), mute_audio=True)
        self.assertNotIn("audio", built["148"]["inputs"])
        self.assertEqual(meta["spec"]["mute_audio"], ["148"])

    def test_explicit_true_in_params_mutes(self):
        """params 里的虚拟参数也能触发显式静音（应用页/外部脚本）。"""
        built, meta = self._build(self._workflow(), params={"mute_audio": True})
        self.assertNotIn("audio", built["148"]["inputs"])
        self.assertEqual(meta["spec"]["mute_audio"], ["148"])

    def test_non_model_audio_only_muted_when_explicit(self):
        """插帧/拼接的原片音轨：只有显式静音才摘。"""
        built, meta = self._build(self._workflow(model_audio=False))
        self.assertIn("audio", built["148"]["inputs"])
        built, meta = self._build(self._workflow(model_audio=False), mute_audio=True)
        self.assertNotIn("audio", built["148"]["inputs"])


class CanvasImageBatchCountTests(unittest.TestCase):
    """画布张数要真落到工作流 latent，不是「前端循环 N 次 + 工作流固定 batch」。"""

    def _contract_request(self, rel: str) -> dict:
        from app import workflow_import, workflows

        cfg = json.loads((ROOT / "workflows" / rel).read_text(encoding="utf-8"))
        wf_rel = rel[: -len(".config.json")] + ".json"
        return workflow_import.request_of(cfg, workflows.load(wf_rel))

    def test_batch_size_is_a_canvas_standard_value(self):
        from app import workflow_import, workflow_builtin

        self.assertEqual(workflow_import.CANVAS_INPUT_ALIASES.get("batch_size"),
                         ("batch_size",))
        self.assertIn(("batch_size", "batch_size"), workflow_builtin._CANVAS_VARS)

    def test_qwen_t2i_batch_size_lands_on_latent(self):
        req = self._contract_request("canvas/IMG-Qwen21Turbo-t2i.config.json")
        self.assertEqual(req["params"].get("batch_size"),
                         {"at": "502.batch_size", "default": 1})
        graph = json.loads((ROOT / "workflows/canvas/IMG-Qwen21Turbo-t2i.json")
                           .read_text(encoding="utf-8"))
        self.assertEqual(graph["502"]["class_type"], "EmptyLatentImage")
        self.assertIsInstance(graph["502"]["inputs"]["batch_size"], int)

    def test_krea2_batch_size_lands_on_latent_and_returns_one_route(self):
        from app import workflow_import

        # imported/ 是用户数据（gitignore），仓库测试不能读真文件；用同一形状的最小
        # 契约断言：标准 batch_size 落 261，且不再是 c_batch_size 这种自定义名。
        cfg = {"standard": [{"var": "batch_size", "node": "261", "input": "batch_size"}],
               "custom": [], "outputs": {"routes": [{"node": "285", "role": "primary"}]}}
        graph = {"261": {"class_type": "EmptyLatentImage",
                         "inputs": {"batch_size": 1}}}
        req = workflow_import.request_of(cfg, graph)
        self.assertEqual(req["params"].get("batch_size"),
                         {"at": "261.batch_size", "default": 1})
        self.assertNotIn("c_batch_size", req["params"])
        self.assertEqual([row["node"] for row in cfg["outputs"]["routes"]], ["285"])

    def test_h3_canvas_submits_real_count_once(self):
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        for needle in (
            "batchSupported: !!r.batch_supported",
            "const runs = batchInWorkflow ? 1 : count;",
            "count: batchInWorkflow ? count : 1",
            "batch_size: clamp(Number(count || 1), 1, 4)",
            "if (batchInWorkflow) imgs = imgs.slice(0, count);",
        ):
            self.assertIn(needle, js, needle)


class DependencyCheckTests(unittest.TestCase):
    """依赖清单：提取 + 跨目录去重 + 账本关联 + 导入接口随包返回。"""

    def setUp(self):
        from app import dependency_check as dc
        self.dc = dc
        self.old_dirs = list(config.COMFY_MODEL_DIRS)
        self.old_ledger = dc.read_ledger()
        dc._write_ledger({})
        self.tmp = Path(tempfile.mkdtemp(prefix="depcheck_test_"))

    def tearDown(self):
        config.COMFY_MODEL_DIRS = self.old_dirs
        self.dc._write_ledger(self.old_ledger)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _workflow(self, *model_names, classes=("LoraLoader",)):
        wf = {}
        for index, name in enumerate(model_names):
            wf[str(index)] = {"class_type": classes[0],
                              "inputs": {"lora_name": name}}
        return wf

    def test_extract_models_and_nodes(self):
        wf = {"1": {"class_type": "CheckpointLoaderSimple",
                    "inputs": {"ckpt_name": "base.safetensors"}},
              "2": {"class_type": "Reroute", "inputs": {}}}
        deps = self.dc.extract(wf)
        self.assertEqual(len(deps["models"]), 1)
        self.assertEqual(deps["models"][0]["role"], "checkpoint")
        # Reroute 是内置连线节点，不算依赖；真正的 loader 节点要列出
        node_types = {row["class_type"] for row in deps["nodes"]}
        self.assertIn("CheckpointLoaderSimple", node_types)
        self.assertNotIn("Reroute", node_types)

    def test_cross_dir_hit_marks_elsewhere_not_missing(self):
        main = self.tmp / "main"
        other = self.tmp / "other"
        (main / "loras").mkdir(parents=True)
        (other / "loras").mkdir(parents=True)
        (main / "loras" / "in_main.safetensors").write_bytes(b"x" * 64)
        (other / "loras" / "in_other.safetensors").write_bytes(b"x" * 64)
        config.COMFY_MODEL_DIRS = [main, other]
        wf = self._workflow("in_main.safetensors", "in_other.safetensors", "nope.safetensors")
        report = self.dc.check(wf, None, {"LoraLoader"})
        by_file = {row["file"]: row["status"] for row in report["models"]}
        self.assertEqual(by_file["in_main.safetensors"], "ready")
        self.assertEqual(by_file["in_other.safetensors"], "elsewhere")
        self.assertEqual(by_file["nope.safetensors"], "missing")
        self.assertEqual(report["summary"]["models_missing"], 1)

    def test_relink_writes_ledger_and_skips_next_check(self):
        (self.tmp / "loras").mkdir()
        hit = self.tmp / "loras" / "far.safetensors"
        hit.write_bytes(b"x" * 32)
        config.COMFY_MODEL_DIRS = [self.tmp / "empty-root"]
        wf = self._workflow("far.safetensors")
        before = self.dc.check(wf, None, set())["models"][0]["status"]
        self.assertEqual(before, "missing")
        self.dc.relink("far.safetensors", "lora", str(hit))
        after = self.dc.check(wf, None, set())["models"][0]
        self.assertEqual(after["status"], "linked")
        self.assertEqual(after["found"], str(hit.resolve()))

    def test_offline_nodes_marked_unknown(self):
        from app import comfy
        wf = {"1": {"class_type": "SomeUnknownNode", "inputs": {}}}
        with mock.patch.object(comfy, "object_info", side_effect=OSError("offline")):
            report = self.dc.safe_check(wf)
        self.assertFalse(report["nodes_checked"])
        self.assertEqual(report["nodes"][0]["status"], "unknown")

    def test_ui_properties_models_carry_download_url(self):
        """ComfyUI 官方约定：UI 节点的 properties.models 带 url/directory。"""
        ui = {"nodes": [{"type": "DualCLIPLoader", "properties": {"models": [
            {"name": "clip_l.safetensors",
             "url": "https://huggingface.co/x/clip_l.safetensors",
             "directory": "text_encoders"}]}}]}
        api = {"1": {"class_type": "DualCLIPLoader",
                     "inputs": {"clip_name1": "clip_l.safetensors"}}}
        report = self.dc.check(api, None, {"DualCLIPLoader"}, ui)
        row = report["models"][0]
        # API 格式先抽、UI 格式补 url：先到的空值不能把后到的下载地址冲掉
        self.assertEqual(row["role"], "clip")
        self.assertEqual(row["dir"], "text_encoders/clip_l.safetensors")
        self.assertEqual(row["url"], "https://huggingface.co/x/clip_l.safetensors")

    def test_import_returns_dependencies(self):
        import io
        import zipfile
        wf = {"1": {"class_type": "CheckpointLoaderSimple",
                    "inputs": {"ckpt_name": "smoke_dep.safetensors"}}}
        manifest = {"schema": "libtvs-app/1", "app": {
            "id": "custom/dep-check-test", "label": "依赖测试",
            "provider": "comfy-local", "kind": "image"},
            "workflow": "workflow.json", "contract": "", "cover": ""}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("app.json", json.dumps(manifest, ensure_ascii=False))
            archive.writestr("workflow.json", json.dumps(wf, ensure_ascii=False))
            archive.writestr("README.txt", "test")
        response = client.post(
            "/api/apps/package",
            files={"file": ("dep-check.libapp", buf.getvalue(), "application/zip")})
        self.assertEqual(response.status_code, 200)
        deps = response.json().get("dependencies") or {}
        self.assertEqual(deps.get("models", [{}])[0].get("file"), "smoke_dep.safetensors")


class ModelFetchTests(unittest.TestCase):
    """模型下载：来源白名单、落到清单目录、不覆盖、断点续传、校验失败清理。

    起一个本机 HTTP 服务当源，全程不连外网——测的是「把声明里的 url 安全落盘」
    这套逻辑，不是 HuggingFace 今天通不通。
    """

    def setUp(self):
        import functools
        import http.server
        import socketserver
        import threading
        from app import model_fetch as mf
        self.mf = mf
        self.old_dirs = list(config.COMFY_MODEL_DIRS)
        self.old_hosts = list(config.COMFY_MODEL_HOSTS)
        self.root = Path(tempfile.mkdtemp(prefix="modelfetch_test_"))
        (self.root / "loras").mkdir()
        config.COMFY_MODEL_DIRS = [self.root]
        config.COMFY_MODEL_HOSTS = ["127.0.0.1"]
        self.src = Path(tempfile.mkdtemp(prefix="modelfetch_src_"))
        self.payload = b"A" * 40960
        (self.src / "toy.safetensors").write_bytes(self.payload)

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):      # 测试输出别被访问日志刷屏
                pass

        handler = functools.partial(Quiet, directory=str(self.src))
        self.httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.port}/toy.safetensors"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        config.COMFY_MODEL_DIRS = self.old_dirs
        config.COMFY_MODEL_HOSTS = self.old_hosts
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.src, ignore_errors=True)

    def _wait(self, job_id, seconds=10.0):
        deadline = time.time() + seconds
        while time.time() < deadline:
            job = self.mf.get(job_id)
            if job and job["state"] in ("done", "failed", "cancelled"):
                return job
            time.sleep(0.05)
        self.fail("下载任务没有在预期时间内结束")

    def test_download_lands_in_declared_dir(self):
        job = self.mf.start("toy.safetensors", "lora", self.url, "loras")
        done = self._wait(job["id"])
        self.assertEqual(done["state"], "done", done.get("error"))
        landed = self.root / "loras" / "toy.safetensors"
        self.assertTrue(landed.is_file())
        self.assertEqual(landed.read_bytes(), self.payload)
        # 中途文件必须清掉，否则下次会误判成「可续传」
        self.assertEqual(list((self.root / "loras").glob("*.part")), [])

    def test_refuses_overwrite_and_bad_source(self):
        (self.root / "loras" / "toy.safetensors").write_bytes(b"keep")
        with self.assertRaises(ValueError):
            self.mf.start("toy.safetensors", "lora", self.url, "loras")
        with self.assertRaises(ValueError):
            self.mf.start("toy.safetensors", "lora",
                          "https://evil.example.com/toy.safetensors", "loras")
        with self.assertRaises(ValueError):
            self.mf.start("toy.exe", "lora", self.url, "loras")
        # 已有文件一个字节都没被改动
        self.assertEqual((self.root / "loras" / "toy.safetensors").read_bytes(), b"keep")

    def test_overwrite_and_backup_on_same_name(self):
        target = self.root / "loras" / "toy.safetensors"
        target.write_bytes(b"old")
        # 覆盖：新文件顶掉旧的
        done = self._wait(self.mf.start(
            "toy.safetensors", "lora", self.url, "loras",
            on_conflict="overwrite")["id"])
        self.assertEqual(done["state"], "done", done.get("error"))
        self.assertEqual(target.read_bytes(), self.payload)

        # 改名备份：旧文件挪到 `toy (1).safetensors`，新文件仍用原名
        # （工作流里写的文件名不变，不然「备份」等于让应用找不到权重）
        target.write_bytes(b"old2")
        job = self.mf.start("toy.safetensors", "lora", self.url, "loras",
                            on_conflict="backup")
        done = self._wait(job["id"])
        self.assertEqual(done["state"], "done", done.get("error"))
        self.assertEqual(target.read_bytes(), self.payload)
        backup = self.root / "loras" / "toy (1).safetensors"
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), b"old2")
        self.assertTrue(str(done["backup"]).endswith("toy (1).safetensors"))

    def test_resume_from_part_and_hash_mismatch_cleans_up(self):
        part = self.root / "loras" / "toy.safetensors.part"
        part.write_bytes(self.payload[:10000])
        self.assertEqual(self.mf.pending_size("toy.safetensors", "lora", "loras"), 10000)
        done = self._wait(self.mf.start("toy.safetensors", "lora", self.url, "loras")["id"])
        self.assertEqual(done["state"], "done", done.get("error"))
        self.assertEqual((self.root / "loras" / "toy.safetensors").read_bytes(), self.payload)

        # 声明了 sha256 但内容对不上：任务失败，且不留下半个权重
        # （换个目标文件名，否则会被「不覆盖」先拦下，测不到校验分支）
        bad = self.mf.start("copy.safetensors", "lora", self.url, "loras",
                            sha256="0" * 64)
        failed = self._wait(bad["id"])
        self.assertEqual(failed["state"], "failed")
        self.assertIn("sha256", failed["error"])
        self.assertFalse((self.root / "loras" / "copy.safetensors").exists())
        self.assertFalse((self.root / "loras" / "copy.safetensors.part").exists())


class AnchorStyleAnchorTests(unittest.TestCase):
    """风格锚（2026-11-28）：接续段零参考时，抽源片尾帧补一张参考图。

    锚点只保证动作连续 —— 那 22 帧生成完就被 920 裁掉，画风一个像素都继承不到。
    用户 11-28 反馈「段间衔接变日漫」时，两个 H3 节点的 `segments[].refs` 都是空，
    等于每段都在零参考下重抽一次画风。这一组锁住兜底边界：

      · 只在本段一张参考图都没有时补（用户挂了图就完全不动，不替他做选择）；
      · 补的是接续源**尾帧**（接着演的那一画面，带着上一段的真实影调）；
      · 抽帧/上传失败绝不能挡住出片；
      · 补丁形态与完整节点形态两种 params 都要能写进去。
    """

    ANCHOR = "canvas/WF-15-h3-anchor-continuation.json"
    BOTH = "canvas/WF-16-h3-lipsync-anchor.json"
    LIPSYNC = "canvas/WF-14-h3-lipsync-canvas.json"

    def setUp(self):
        work = TEMP_ROOT / "style_anchor"
        work.mkdir(parents=True, exist_ok=True)
        self.work = work
        self.ctx = work / "ctx.mp4"
        self.ctx.write_bytes(b"fake-video")
        self.png = work / "tail.png"
        self.png.write_bytes(b"\x89PNG" + b"x" * 3000)
        self.target = work / "anchor_style_x.png"
        if self.target.exists():
            self.target.unlink()

    def _run(self, params, frame="auto", upload="anchor_style_x.png"):
        from app import anchor_overlap as ao, comfy

        png = self.png if frame == "auto" else frame
        req = {"params": json.loads(json.dumps(params))}
        with mock.patch.object(ao, "_local_path", return_value=self.ctx), \
                mock.patch.object(ao.media_tools, "extract_frame", return_value=png), \
                mock.patch.object(ao.media, "media_path_for_save", return_value=self.target), \
                mock.patch.object(comfy, "upload_path", return_value=upload):
            return ao.compensate(self.ANCHOR, req)

    def _loaders(self, params):
        return {k: v for k, v in params.items()
                if isinstance(v, dict) and v.get("class_type") == "LoadImage"}

    def test_fills_the_first_ref_when_nothing_is_attached(self):
        out = self._run({"900": {"file": "ctx.mp4"},
                         "132": {"value": 8.0},
                         "136": {"ref_images.ref_image_0": None}})
        params = out["params"]
        self.assertEqual(out["anchor_window"]["style_anchor"], "anchor_style_x.png")
        loaders = self._loaders(params)
        self.assertEqual(len(loaders), 1, "只补一张，不能把 9 个槽填满")
        node_id = next(iter(loaders))
        self.assertEqual(loaders[node_id]["inputs"]["image"], "anchor_style_x.png")
        self.assertEqual(params["136"]["ref_images.ref_image_0"], [node_id, 0])
        # 补图不能影响时长补偿：两件事都要发生（WF-15 有 quantize：D=8 → 落点写网格总长 9.416667）
        self.assertAlmostEqual(params["132"]["value"], 9.416667, delta=5e-4)

    def test_full_node_params_are_written_into_inputs(self):
        """模板自带锚点链 / 外部直连给的是完整节点：值在 inputs 下，不能写到顶层。"""
        out = self._run({"900": {"class_type": "LoadVideo", "inputs": {"file": "ctx.mp4"}},
                         "132": {"class_type": "PrimitiveFloat", "inputs": {"value": 8.0}},
                         "136": {"class_type": "MiniMaxH3ReferenceToVideo",
                                 "inputs": {"ref_images.ref_image_0": None}}})
        params = out["params"]
        self.assertAlmostEqual(params["132"]["inputs"]["value"], 9.416667, delta=5e-4,
                               msg="完整节点形态下时长补偿曾静默跳过")
        ref = params["136"]["inputs"]["ref_images.ref_image_0"]
        self.assertIsInstance(ref, list)
        self.assertEqual(self._loaders(params)[ref[0]]["class_type"], "LoadImage")

    def test_user_refs_are_left_alone(self):
        out = self._run({"900": {"file": "ctx.mp4"},
                         "132": {"value": 8.0},
                         "136": {"ref_images.ref_image_0": ["199", 0]}})
        self.assertEqual(out["anchor_window"]["style_anchor"], "")
        self.assertEqual(len(self._loaders(out["params"])), 0, "用户挂了图就不许再插一张")
        self.assertEqual(out["params"]["136"]["ref_images.ref_image_0"], ["199", 0])

    def test_extract_failure_degrades_quietly(self):
        out = self._run({"900": {"file": "ctx.mp4"},
                         "132": {"value": 8.0},
                         "136": {"ref_images.ref_image_0": None}}, frame=None)
        self.assertEqual(out["anchor_window"]["style_anchor"], "")
        self.assertAlmostEqual(out["params"]["132"]["value"], 9.416667, delta=5e-4,
                               msg="补图失败只该少一张参考图，不该连时长补偿一起丢")

    def test_no_context_no_style_anchor(self):
        out = self._run({"132": {"value": 8.0}, "136": {"ref_images.ref_image_0": None}})
        self.assertEqual(out["anchor_window"]["style_anchor"], "")
        self.assertEqual(len(self._loaders(out["params"])), 0)

    def test_missing_patch_node_is_created(self):
        """没挂参考图时 resource_spec 根本不给 136 留补丁键 —— 风格锚要能自己建。

        真机 compose 的 params 只有 138/129/115/132/145，136 整条缺席；
        早先「节点不存在就放弃」会让风格锚在**最常见的场景**（没挂图）里永远不生效。
        """
        out = self._run({"900": {"file": "ctx.mp4"}, "132": {"value": 8.0}})
        self.assertEqual(out["anchor_window"]["style_anchor"], "anchor_style_x.png")
        patch = out["params"].get("136") or {}
        ref = patch.get("ref_images.ref_image_0")
        self.assertIsInstance(ref, list, "要自己建出 136 的补丁键")
        self.assertEqual(self._loaders(out["params"])[ref[0]]["class_type"], "LoadImage")

    def test_declared_only_on_anchor_templates(self):
        from app import anchor_overlap as ao

        self.assertTrue(ao.window_of(self.ANCHOR)["style_anchor"])
        self.assertTrue(ao.window_of(self.BOTH)["style_anchor"])
        self.assertIsNone(ao.window_of(self.LIPSYNC))


class AnchorWindowTests(unittest.TestCase):
    """锚点窗补偿（2026-11-25）：时长 +0.9167、音轨直取源、重叠音频。

    这一组锁的是「接续段不再整体晚 0.9167s」的三根支柱，断一根就退回 11-24 那次
    「第二段口型全错」：
      · 成片音轨取自条件节点的 `mux_audio`（源音原样），不再是 VAEDecodeAudio；
      · `920` 把画面和这条源音按同一个 trim_frames 一起裁；
      · 请求时长 = 用户填的段长 + 锚点窗，驱动音前接一段上一段尾音。
    """

    LIPSYNC = "canvas/WF-14-h3-lipsync-canvas.json"
    ANCHOR = "canvas/WF-15-h3-anchor-continuation.json"
    BOTH = "canvas/WF-16-h3-lipsync-anchor.json"

    def _build(self, workflow, variables):
        from app import workflows

        body = {"workflow_json": workflow, "vars": dict(variables), "params": {}}
        wf, _meta = workflows.build_workflow(body)
        return wf

    def test_window_declared_only_on_anchor_templates(self):
        from app import anchor_overlap as ao

        self.assertIsNone(ao.window_of(self.LIPSYNC))
        plain = ao.window_of(self.ANCHOR)
        both = ao.window_of(self.BOTH)
        self.assertEqual(plain["frames"], 22)
        self.assertAlmostEqual(plain["seconds"], 22 / 24, places=5)
        self.assertFalse(plain["overlap_audio"])
        self.assertTrue(both["overlap_audio"])

    def test_template_wiring_matches_window(self):
        from app import anchor_overlap as ao, workflow_spec

        for name in (self.ANCHOR, self.BOTH):
            win = ao.window_of(name)
            entries = workflow_spec.load(name)["entries"]
            variables = {"prompt": "x", "context_video": "ctx.mp4"}
            if "drive_audio" in entries:
                variables["drive_audio"] = "d.wav"
            wf = self._build(name, variables)
            self.assertEqual(int(wf["910"]["inputs"]["context_length"]), win["frames"], name)
            self.assertEqual(wf["920"]["inputs"]["trim_frames"], ["910", 1], name)
            self.assertEqual(wf["148"]["inputs"]["images"], ["920", 0], name)
            self.assertEqual(wf["148"]["inputs"]["audio"], ["920", 1], name)

    def test_audio_comes_from_mux_not_from_vae_decode(self):
        """mux_audio 才是原样源音；VAEDecodeAudio 出来的不是逐采样一致（T8 包自己的口径）。"""
        wf14 = self._build(self.LIPSYNC, {"prompt": "x", "drive_audio": "d.wav"})
        self.assertEqual(wf14["148"]["inputs"]["audio"], ["136", 2])
        wf16 = self._build(self.BOTH, {"prompt": "x", "drive_audio": "d.wav",
                                       "context_video": "ctx.mp4"})
        self.assertEqual(wf16["920"]["inputs"]["audio"], ["136", 2])

    def test_duration_compensated_for_video_only_anchor(self):
        from app import anchor_overlap as ao

        req = {"vars": {"duration_seconds": 8.0}, "params": {}}
        out = ao.compensate(self.ANCHOR, req)
        self.assertAlmostEqual(out["vars"]["duration_seconds"], 9.416667, delta=5e-4)
        self.assertFalse(out["anchor_window"]["overlap_audio"])
        # quantize 对齐：窗长恒 22 帧，网格差额由驱动音尾部补静音补齐（总长 9.416667）
        self.assertAlmostEqual(out["anchor_window"]["seconds"], 22 / 24, delta=5e-4)
        self.assertAlmostEqual(out["anchor_window"]["quantize"]["total"], 9.416667, delta=5e-4)

    def test_duration_not_compensated_when_overlap_missing(self):
        """没有接续源就绝不加时长：只加时长等于把音轨往后推，重演旧错位。"""
        from app import anchor_overlap as ao

        req = {"vars": {"duration_seconds": 8.0, "drive_audio": "d.wav"}, "params": {}}
        out = ao.compensate(self.BOTH, req)
        self.assertEqual(out["vars"]["duration_seconds"], 8.0)
        self.assertFalse(out["anchor_window"]["overlap_audio"])

    # ---- 以下真跑 ffmpeg（缺失则跳过）：重叠音频的时长必须精确等于一个锚点窗

    def _media(self):
        from app import media_tools

        ff = media_tools.ffmpeg_exe()
        if not ff:
            self.skipTest("没有 ffmpeg，跳过重叠音频实测")
        work = TEMP_ROOT / "anchor_media"
        work.mkdir(parents=True, exist_ok=True)
        ctx = work / "ctx.mp4"
        drive = work / "drive.wav"
        silent = work / "silent.mp4"
        if not ctx.is_file():
            subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "color=c=navy:s=160x120:d=2.5",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", str(ctx)], check=True)
            subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "sine=frequency=880:duration=1.5",
                            "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le",
                            str(drive)], check=True)
            subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", "color=c=red:s=160x120:d=1.2",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(silent)],
                           check=True)
        return ctx, drive, silent

    def test_overlap_length_is_exactly_one_window(self):
        from app import anchor_overlap as ao, media_tools

        ctx, drive, _silent = self._media()
        seconds = 22 / 24
        rate, channels = ao._probe_audio(drive)
        tail = ao._tail_audio(ctx, seconds, rate, channels)
        self.assertIsNotNone(tail)
        joined = ao._concat(tail, drive, rate, channels, seconds)
        self.assertIsNotNone(joined)
        # 驱动音 1.5s + 一个锚点窗：AAC 尾段解码会短 10~20ms，所以这里必须靠
        # atrim+apad 补平，不允许「大概齐」
        self.assertAlmostEqual(media_tools.probe_duration(joined), seconds + 1.5, delta=0.02)

    def test_context_without_audio_falls_back_to_silence(self):
        from app import anchor_overlap as ao, media_tools

        _ctx, drive, silent = self._media()
        seconds = 22 / 24
        rate, channels = ao._probe_audio(drive)
        tail = ao._tail_audio(silent, seconds, rate, channels)
        self.assertIsNotNone(tail)
        self.assertAlmostEqual(media_tools.probe_duration(tail), seconds, delta=0.03)

    def test_submit_hook_hands_overlap_to_the_runner(self):
        """提交链要真的走到补偿：漏挂这一行，模板改得再对也不会生效。"""
        from app import comfy, config, gen_api, media_tools, tasks

        ctx, drive, _silent = self._media()
        config.INPUT_DIR.mkdir(parents=True, exist_ok=True)
        for src in (ctx, drive):
            (config.INPUT_DIR / src.name).write_bytes(src.read_bytes())

        seen = {}
        uploads = []

        def fake_submit(request):
            seen.update(request)
            return {"task_id": "task_anchor_probe", "status": "queued"}

        def fake_upload(name, path, content_type="application/octet-stream"):
            uploads.append(Path(path).name)
            return name

        payload = {
            "model_id": "builtin/h3-lipsync-anchor",
            "prompt": "test",
            "params": {"duration_seconds": 8.0},
            "refs": {"context_video": ctx.name, "drive_audio": drive.name},
            "snapshot": {},
        }
        with mock.patch.object(tasks, "submit", fake_submit), \
                mock.patch.object(comfy, "upload_path", fake_upload):
            gen_api.submit(payload)

        variables = seen.get("vars") or {}
        self.assertEqual(seen.get("workflow_json"), self.BOTH)
        self.assertAlmostEqual(float(variables.get("duration_seconds")), 9.416667, delta=5e-4)
        merged = str(variables.get("drive_audio") or "")
        self.assertTrue(merged.startswith("anchor_"), merged)
        self.assertIn(merged, uploads)
        target = config.INPUT_DIR / merged
        self.assertTrue(target.is_file(), merged)
        self.assertAlmostEqual(media_tools.probe_duration(target), 9.416667, delta=0.02,
                               msg="quantize 语义：尾音 0.916667 + 驱动音尾部补静音到网格总长 9.416667")

    def test_legacy_canvas_channel_compensates_params_landing(self):
        """画布提交走旧契约通道：没有 model_id，参数落在 params（节点号）。

        2026-11-25 实测发现的漏洞：这条通道在 submit 里直接 `tasks.submit` 提前返回，
        补偿一行都没走 —— 画布上点生成永远整体晚 0.9167s，而接口 200、日志干净、
        只有成片口型对不上。这里同时锁两件事：**通道别提前返回**，以及
        **params 落点也要认**（早先 compensate 只读 vars，一样会静默跳过）。
        """
        from app import comfy, config, gen_api, media_tools, tasks

        ctx, drive, _silent = self._media()
        config.INPUT_DIR.mkdir(parents=True, exist_ok=True)
        for src in (ctx, drive):
            (config.INPUT_DIR / src.name).write_bytes(src.read_bytes())

        seen = {}
        uploads = []

        def fake_submit(request):
            seen.update(request)
            return {"task_id": "task_anchor_legacy", "status": "queued"}

        def fake_upload(name, path, content_type="application/octet-stream"):
            uploads.append(Path(path).name)
            return name

        with mock.patch.object(tasks, "submit", fake_submit), \
                mock.patch.object(comfy, "upload_path", fake_upload):
            gen_api.submit({
                "workflow_json": self.BOTH,
                "type": "builtin/h3-lipsync-anchor",
                "params": {
                    "132": {"value": 8.0},
                    "136": {"drive_audio": ["9110", 0], "drive_audio_note": "引用式落点"},
                    "9110": {"class_type": "LoadAudio", "inputs": {"audio": drive.name}},
                    "900": {"file": ctx.name},
                },
            })

        params = seen.get("params") or {}
        self.assertAlmostEqual(float(params["132"]["value"]), 9.416667, delta=5e-4)
        merged = str(params["9110"]["inputs"]["audio"])
        self.assertTrue(merged.startswith("anchor_"), merged)
        self.assertIn(merged, uploads)
        self.assertEqual(seen.get("model_id"), "template/builtin/h3-lipsync-anchor")
        self.assertAlmostEqual(media_tools.probe_duration(config.INPUT_DIR / merged),
                               9.416667, delta=0.02,
                               msg="quantize 语义：尾音 0.916667 + 驱动音尾部补静音到网格总长 9.416667")

    def test_params_without_context_leaves_duration_alone(self):
        """params 通道同样守「没有重叠音就不加时长」。"""
        from app import anchor_overlap as ao

        req = {"params": {"132": {"value": 8.0},
                          "136": {"drive_audio": ["9110", 0]},
                          "9110": {"class_type": "LoadAudio", "inputs": {"audio": "d.wav"}}},
               "workflow_json": self.BOTH}
        out = ao.compensate(self.BOTH, req)
        self.assertEqual(out["params"]["132"]["value"], 8.0)
        self.assertFalse(out["anchor_window"]["overlap_audio"])

    def test_drive_slot_prefers_contract_over_guess(self):
        """有契约时按 standard 表找驱动音，不瞎认整张图里唯一的 LoadAudio。"""
        from app import anchor_overlap as ao

        req = {"params": {
            "132": {"value": 8.0},
            "136": {"drive_audio": ["9110", 0]},
            "9110": {"class_type": "LoadAudio", "inputs": {"audio": "real.wav"}},
            "900": {"file": "ctx.mp4"},
        }}
        slot = ao._drive_slot(req, self.BOTH)
        self.assertEqual(slot["name"], "real.wav")
        # 引用断了就退回「唯一一台 LoadAudio」，仍然能找到
        req["params"]["136"] = {"drive_audio": None}
        self.assertEqual(ao._drive_slot(req, self.BOTH)["name"], "real.wav")

    def test_quantized_window_matches_generated_frames(self):
        """quantize 契约（2026-11-30）：音频窗总长必须等于生成网格时长。

        请求+锚点窗不落在 17k+5 网格上时，模板表达式会向上凑格，生成比旧补偿
        窗长 0.17~0.46s，多出的空档由模型自行消化 → 口型整体漂移（实测 S8 前
        2s 唇动超前 400ms）。锁的结构性质：写进模板的时长经同一网格换算后，
        必须与音频窗（尾音+驱动+补静音）长度相等 —— 两边同源，不许各算各的。
        """
        from app import anchor_overlap as ao

        work = TEMP_ROOT / "anchor_quant"
        work.mkdir(parents=True, exist_ok=True)
        ctx = work / "ctx_q.mp4"
        ctx.write_bytes(b"fake-video")
        for user_d in (3.88, 5.92, 6.92, 8.0):
            req = {"vars": {"duration_seconds": user_d,
                            "drive_audio": "d.wav", "context_video": ctx.name}}
            tail = work / "tail_q.wav"
            tail.write_bytes(b"fake-tail")
            with mock.patch.object(ao, "_local_path", return_value=ctx), \
                    mock.patch.object(ao, "_probe_audio", return_value=(44100, 1)), \
                    mock.patch.object(ao, "_tail_audio", return_value=tail), \
                    mock.patch.object(ao, "_concat", return_value=tail), \
                    mock.patch.object(ao.media, "media_path_for_save", return_value=ctx), \
                    mock.patch("app.comfy.upload_path", side_effect=lambda n, p, c="": n):
                out = ao.compensate(self.BOTH, req)
            note = out["anchor_window"]
            total = note["quantize"]["total"]
            written = float(out["vars"]["duration_seconds"])
            # 写进模板的时长落网格：经 224 表达式换算帧数不变（幂等）
            frames = round(written * 24)
            frames += (5 - frames % 17) % 17
            self.assertAlmostEqual(frames / 24, total, delta=5e-4,
                                   msg=f"D={user_d}: 模板时长 {written} 换算 {frames} 帧 != 契约总长 {total}")
            # 窗长恒为 22 帧（910/920 固定裁契约帧数，窗不许被拉长 —— 一版实测
            # 拉长窗后多出的尾音留在出片开头，口型提前 200~500ms）；
            # 网格差额由驱动音尾部补静音补齐，音频窗总长 = total。
            self.assertAlmostEqual(note["seconds"], 22 / 24, delta=5e-4)

    def test_quantize_falls_back_without_context(self):
        """没有接续源（拼不出重叠音频）就不做网格对齐：窗被拉长而音频没跟上，
        音画照样错位 —— 宁可回到 +0.9167 老行为。"""
        from app import anchor_overlap as ao

        req = {"vars": {"duration_seconds": 3.88, "drive_audio": "d.wav"}}
        out = ao.compensate(self.BOTH, req)
        note = out["anchor_window"]
        self.assertAlmostEqual(note["seconds"], 22 / 24, delta=5e-4)
        self.assertIsNone(note.get("quantize"))
        self.assertAlmostEqual(out["vars"]["duration_seconds"], 3.88, delta=5e-4)

    def test_quantize_declared_on_anchor_templates_only(self):
        from app import anchor_overlap as ao

        for name in (self.ANCHOR, self.BOTH):
            quant = ao.window_of(name)["quantize"]
            self.assertEqual(quant["mod"], 17, name)
            self.assertEqual(quant["offset"], 5, name)
        self.assertIsNone(ao.window_of(self.LIPSYNC))


class DesktopWindowSizeTests(unittest.TestCase):
    """设置 → 外观 → 应用窗口大小：跨三层的契约，编译器管不到的部分靠这里钉。

    为什么要有这条：这个设置横跨「页面（settings-modal.js）→ bridge → 壳命令
    （commands.rs）→ 命令登记（build.rs）→ 开窗优先级（lib.rs）」。任何一层漏改
    都不报错，只是行为悄悄回退——最常见的是「页面点了没反应」或「选了下次不生效」。

    2026-11-26 用户口径：「外观里面增加窗口大小设置，当前默认打开窗口太大了」。
    默认首窗从 1440×900 收到 1280×800，并把选择权交给这一块。
    """

    @classmethod
    def setUpClass(cls):
        root = ROOT
        cls.js = (root / "static/js/settings-modal.js").read_text(encoding="utf-8")
        cls.css = (root / "static/css/settings.css").read_text(encoding="utf-8")
        cls.bridge = (root / "desktop/bridge/desktop-bridge.js").read_text(encoding="utf-8")
        src = root / "desktop/src-tauri/src"
        cls.commands = (src / "commands.rs").read_text(encoding="utf-8")
        cls.lib = (src / "lib.rs").read_text(encoding="utf-8")
        cls.win_size = (src / "window_size.rs").read_text(encoding="utf-8")
        cls.build = (root / "desktop/src-tauri/build.rs").read_text(encoding="utf-8")
        cls.caps = json.loads((root / "desktop/capabilities.json").read_text(encoding="utf-8"))

    def test_appearance_section_exists_in_both_places(self):
        """外观里要有这一块，且样式跟着走（画布页打开设置时没有 shell.css）。"""
        self.assertIn("应用窗口大小", self.js)
        self.assertIn('id="smWinSec"', self.js)
        self.assertIn("data-win-size", self.js)
        self.assertIn("data-win-ratio", self.js)
        self.assertIn(".sm-wsize", self.css)
        self.assertIn(".sm-wratio", self.css)
        # 配色走令牌，不能写死：六套主题下都要成立
        self.assertNotIn(".sm-wstep { background: #", self.css)

    def test_page_hides_block_without_shell(self):
        """浏览器里不出现这一块——页面改不了也记不住窗口尺寸，给入口就是假的。"""
        start = self.js.index("function loadWinSize(")
        block = self.js[start:self.js.index("async function applyWinSize(", start)]
        self.assertIn("sec.hidden = true", block)
        self.assertIn("typeof bridge.windowSize !== 'function'", block)

    def test_bridge_and_command_names_match(self):
        """bridge 的命令名、Rust 命令、build.rs 登记三处必须同名同参。"""
        self.assertIn("windowSize: function", self.bridge)
        self.assertIn("call('desktop_window_size'", self.bridge)
        self.assertIn("req: o ?", self.bridge)
        self.assertIn("pub async fn desktop_window_size", self.commands)
        self.assertIn('"desktop_window_size"', self.build)
        self.assertIn("commands::desktop_window_size", self.lib)

    def test_capability_table_stays_in_sync(self):
        """能力契约表（前端据此判断有没有这条命令）不能落后于实现。"""
        entry = self.caps["commands"]["windowSize"]
        self.assertEqual(entry["tauriCommand"], "desktop_window_size")
        self.assertIn("targetWidth", entry["returns"])
        self.assertIn("hidden", entry["webFallback"])

    def test_prefs_beat_last_window_size_on_startup(self):
        """开窗顺序：用户选的档位 > 首次默认档 > 上次关窗的样子 > 屏幕收敛。

        反了就会被当成「设置没保存」：用户点了紧凑，下次打开还是上次拖大的窗口。
        """
        start = self.lib.index("if let Some(prefs) = window_size::load(")
        block = self.lib[start:self.lib.index("// 安装器建桌面", start)]
        self.assertIn("window_size::apply", block)
        self.assertLess(block.index("window_size::apply"),
                        block.index("window_size::default_applied"))
        self.assertLess(block.index("window_size::default_applied"),
                        block.index("window_state::restore"))
        # 没有 prefs 才轮到默认档，再轮到上次尺寸，再没有才收敛
        self.assertIn("else if !window_state::restore(&win)", block)
        self.assertIn("fit_to_monitor(&win)", block)

    def test_default_applies_once_for_old_window_state(self):
        """老用户 window-state 里的旧尺寸不能盖住新默认档，且只能生效一次。

        现场证据：0.2.30 之前 window-state.json 里是 2022×1319，用户升级后仍抱怨
        「太大」——只改 inner_size 是看不到效果的。标记文件与 prefs 同目录，
        不新开配置路径；用户选过档也不再按默认档覆盖。
        """
        self.assertIn("pub fn default_applied(", self.win_size)
        self.assertIn("pub fn mark_default_applied(", self.win_size)
        self.assertIn("window-default.stamp", self.win_size)
        self.assertIn("pub const DEFAULT_W: u32 = 1280;", self.win_size)
        self.assertIn("pub const DEFAULT_H: u32 = 800;", self.win_size)
        # 设置页选过档也要打标记，否则手动删 prefs 后会再被默认档覆盖一次
        start = self.win_size.index("pub fn save(")
        save_block = self.win_size[start:self.win_size.index("pub fn apply(", start)]
        self.assertIn("mark_default_applied(app)", save_block)
        # 标记不能落在安装目录或数据目录里，必须跟 prefs 同一个 app_config_dir
        self.assertIn("app_config_dir()", self.win_size)

    def test_default_window_is_smaller_and_shared_clamp(self):
        """默认首窗 1280×800；屏幕收敛只有一处实现，设置与默认共用一个口径。"""
        self.assertIn(".inner_size(1280.0, 800.0)", self.lib)
        self.assertNotIn(".inner_size(1440.0, 900.0)", self.lib)
        # fit_to_monitor 复用 window_size::clamp，不再各写一份 94%/90%
        self.assertIn("window_size::clamp(win", self.lib)
        self.assertIn("pub fn clamp(", self.win_size)
        self.assertIn("0.94", self.win_size)
        self.assertIn("0.90", self.win_size)

    def test_prefs_file_is_written_atomically(self):
        """偏好文件不能直接覆盖写：半截 JSON 会让下次启动读空（R2 的同一套做法）。"""
        start = self.win_size.index("pub fn save(")
        block = self.win_size[start:self.win_size.index("pub fn apply(", start)]
        self.assertIn("with_extension(\"json.tmp\")", block)
        self.assertIn("std::fs::rename", block)
        # 坏文件当「没选过」，不能把启动卡死
        self.assertIn("Ok(prefs) if prefs.sane() => Some(prefs)", self.win_size)

    def test_window_change_is_dispatched_to_main_thread(self):
        """改窗口不能在命令线程直接调 —— 会和 WebView2 的消息循环互等，界面冻结。

        0.2.31 现场：点 16:10 后 `Responding=False`，事件日志只有一条
        `AppHangTransient`（不是崩溃退出），window-prefs.json 却写成功了 ——
        说明命令跑到了落盘、卡死在窗口 API。修法：async 命令 + run_on_main_thread
        派发 + channel 回传；页面侧再加 4 秒超时，壳偶发不返回时也能脱身。
        """
        self.assertIn("pub async fn desktop_window_size", self.commands)
        self.assertIn("fn apply_on_main(", self.commands)
        self.assertIn("run_on_main_thread", self.commands)
        self.assertIn("recv_timeout", self.commands)
        start = self.commands.index("pub async fn desktop_window_size")
        block = self.commands[start:self.commands.index("fn apply_on_main(", start)]
        # 命令块里不能再出现直接改窗那一行（正是 0.2.31 冻结的地方）
        self.assertNotIn("window_size::apply(&win", block)
        self.assertIn("Promise.race", self.js)
        self.assertIn("改窗口超时", self.js)


class DesktopExternalLinkTests(unittest.TestCase):
    """桌面壳里点外链：新窗请求必须被接住，否则「点了没反应」。

    2026-11-26 用户口径：「添加厂商，厂商链接打开没反应，这个是没关联浏览器吗」。

    真相与浏览器关联无关：wry 在没设 new_window 处理器时，对 WebView2 的
    NewWindowRequested 直接 `SetHandled(true)` —— 请求连系统浏览器都没到，
    `<a target="_blank">` 就成了死链接。本机默认浏览器是 ChromeHTML，关联正常。

    修法写在 lib.rs 的 `route_new_window`：同源 → 当前窗打开；外链 → 系统浏览器。
    下面钉住的就是这条分界，以及「只有一份外部打开实现」。
    """

    @classmethod
    def setUpClass(cls):
        root = ROOT
        src = root / "desktop/src-tauri/src"
        cls.lib = (src / "lib.rs").read_text(encoding="utf-8")
        cls.commands = (src / "commands.rs").read_text(encoding="utf-8")
        cls.wizard = (root / "static/js/provider-wizard.js").read_text(encoding="utf-8")

    def test_main_window_handles_new_window(self):
        """主窗必须挂 on_new_window，否则 target=_blank 在壳里是死的。"""
        self.assertIn(".on_new_window(move |url, _features| {", self.lib)
        handler = self.lib[self.lib.index(".on_new_window("):]
        handler = handler[: handler.index(".build()?")]
        self.assertIn("route_new_window(", handler)
        # Deny：不是「让 WebView2 自己开一个没有桥接的空窗」
        self.assertIn("NewWindowResponse::Deny", handler)

    def test_route_splits_internal_and_external(self):
        """同源留应用内、外链交给系统浏览器——判错就是把页面甩进浏览器。"""
        start = self.lib.index("fn route_new_window(")
        block = self.lib[start : self.lib.index("fn same_origin(", start)]
        self.assertIn("same_origin(", block)
        self.assertIn("commands::open_external_url", block)
        # 同源那支不能直接 navigate：会撞 WebView2 的 NewWindowRequested 重入
        self.assertIn("run_on_main_thread", block)
        # 非 http(s)（file:、javascript:、about:）一律不开
        self.assertIn('"http" | "https"', block)

    def test_single_implementation_of_open_external(self):
        """命令与新窗拦截共用一份实现，白名单不可能两处漂移。"""
        cmd_start = self.commands.index("pub fn open_external(url: String)")
        cmd_block = self.commands[cmd_start : cmd_start + 200]
        self.assertIn("open_external_url(&url)", cmd_block)
        # 全文件只允许一处真正拉起协议处理器（注释里提到不算）
        self.assertEqual(self.commands.count('.arg("url.dll,FileProtocolHandler")'), 1)
        helper = self.commands[self.commands.index("pub fn open_external_url") :]
        self.assertIn('url.starts_with("https://")', helper)
        self.assertIn('url.starts_with("http://")', helper)

    def test_vendor_links_are_plain_anchors(self):
        """厂商链接仍是普通 <a target=_blank>：浏览器里原生生效，壳里由新窗钩子接管。

        页面不该为「桌面壳打不开」自己补一套桥接调用——那是壳的职责，
        补在页面上会漏掉其它二十多处同类链接（见 static/js 里的 target=_blank）。
        """
        self.assertIn('esc(v.console) + \'" target="_blank"', self.wizard)
        self.assertIn('esc(v.docs) + \'" target="_blank"', self.wizard)



class AuthGuardTests(unittest.TestCase):
    """访问鉴权（设置 → 常规）：默认关闭、密码只存派生值、Basic 校验不放水。"""

    def setUp(self):
        import base64                                    # 只有这个类用得上
        from app import auth_guard
        self.ag = auth_guard
        self.base64 = base64
        self.dir = Path(tempfile.mkdtemp(prefix="ty-auth-"))
        self._orig_path = auth_guard.path
        auth_guard.path = lambda: self.dir / "auth.json"
        os.environ.pop("SIMPLE_AUTH_DISABLED", None)

    def tearDown(self):
        self.ag.path = self._orig_path
        os.environ.pop("SIMPLE_AUTH_DISABLED", None)
        shutil.rmtree(self.dir, ignore_errors=True)

    def _basic(self, user: str, password: str) -> str:
        raw = ("%s:%s" % (user, password)).encode("utf-8")
        return "Basic " + self.base64.b64encode(raw).decode()

    def test_default_is_off(self):
        """装上就有开关，但不许默认开启：没有 auth.json 时一律放行。"""
        self.assertFalse(self.ag.enabled())
        view = self.ag.view()
        self.assertFalse(view["enabled"])
        self.assertFalse(view["has_password"])
        self.assertFalse(self.ag.path().exists(), "没配过就不该落盘")

    def test_enable_needs_password(self):
        """不允许「空密码也算鉴权」——那等于没开。"""
        with self.assertRaises(self.ag.ConfigError):
            self.ag.update({"enabled": True})
        with self.assertRaises(self.ag.ConfigError):
            self.ag.update({"username": "admin", "password": "ab"})

    def test_password_is_derived_and_basic_checked(self):
        self.ag.update({"enabled": True, "username": "admin", "password": "secret123"})
        text = self.ag.path().read_text(encoding="utf-8")
        self.assertNotIn("secret123", text, "配置文件里存了明文密码")
        self.assertTrue(self.ag.enabled())
        self.assertTrue(self.ag.check(self._basic("admin", "secret123")))
        self.assertFalse(self.ag.check(self._basic("admin", "wrong")))
        self.assertFalse(self.ag.check(self._basic("root", "secret123")))
        # 头部残缺 / 编码坏掉都按不通过
        self.assertFalse(self.ag.check(""))
        self.assertFalse(self.ag.check("Bearer x"))
        self.assertFalse(self.ag.check("Basic !!!not-base64!!!"))
        # 视图不回传密码或派生值
        view = self.ag.view()
        for key in ("hash", "salt", "password"):
            self.assertNotIn(key, view)

    def test_rename_keeps_password_and_env_can_force_off(self):
        self.ag.update({"enabled": True, "username": "admin", "password": "secret123"})
        # 密码框留空 = 不改密码
        self.ag.update({"username": "boss"})
        self.assertTrue(self.ag.check(self._basic("boss", "secret123")))
        # 忘了密码：环境变量强制关闭，不用改文件也能进来
        os.environ["SIMPLE_AUTH_DISABLED"] = "1"
        self.assertFalse(self.ag.enabled())
        self.assertTrue(self.ag.view()["forced_off"])
        self.assertTrue(self.ag.view()["saved_enabled"])
        os.environ.pop("SIMPLE_AUTH_DISABLED", None)
        self.assertTrue(self.ag.enabled(), "去掉环境变量后应恢复文件里的开关")


class NetConfigTests(unittest.TestCase):
    """服务监听（设置 → 常规）：默认回环、不许无鉴权对外、端口要校验。"""

    def setUp(self):
        import socket
        from app import auth_guard, net_config
        self.nc = net_config
        self.ag = auth_guard
        self.socket = socket
        self.dir = Path(tempfile.mkdtemp(prefix="ty-net-"))
        self._orig_net = net_config.path
        self._orig_auth = auth_guard.path
        net_config.path = lambda: self.dir / "network.json"
        auth_guard.path = lambda: self.dir / "auth.json"
        self._env = {k: os.environ.pop(k, None) for k in ("SIMPLE_HOST", "SIMPLE_PORT")}
        net_config.set_override_port(None)
        net_config._RUNNING = None
        net_config._CACHE.update(key=None, data=None)

    def tearDown(self):
        self.nc.path = self._orig_net
        self.ag.path = self._orig_auth
        self.nc.set_override_port(None)
        self.nc._RUNNING = None
        self.nc._CACHE.update(key=None, data=None)
        for key, value in self._env.items():
            if value is not None:
                os.environ[key] = value
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_default_listens_on_loopback(self):
        """没配过 = 127.0.0.1:3200；装完默认不能对外，这是 R6 的底线。"""
        self.assertEqual(self.nc.effective(), ("127.0.0.1", 3200))
        view = self.nc.view()
        self.assertFalse(view["saved"])
        self.assertFalse(view["external"])
        self.assertFalse(self.nc.path().exists(), "没配过就不该落盘")

    def test_rejects_bad_host_and_port(self):
        for bad in ({"port": 0}, {"port": 70000}, {"port": "abc"},
                    {"host": ""}, {"host": "example.com"}):
            with self.assertRaises(self.nc.ConfigError, msg=repr(bad)):
                self.nc.update(bad)

    def test_external_host_needs_auth_first(self):
        """对外监听前必须先开鉴权：这是保存时唯一的硬门槛。"""
        with self.assertRaises(self.nc.ConfigError):
            self.nc.update({"host": "0.0.0.0", "port": 3311})
        self.ag.update({"username": "u", "password": "pass1234", "enabled": True})
        view = self.nc.update({"host": "0.0.0.0", "port": 3311})
        self.assertTrue(view["external"])
        self.assertTrue(view["wildcard"])
        self.assertTrue(self.nc.external_listen(), "对外监听要放行 Host 闸")

    def _free_port(self) -> int:
        sock = self.socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def test_saved_values_win_over_env_and_need_restart(self):
        """文件比环境变量强（桌面版会注入 SIMPLE_PORT），且 pending 要能算出来。"""
        os.environ["SIMPLE_PORT"] = "3400"
        self.assertEqual(self.nc.effective()[1], 3400, "没有文件时环境变量仍然生效")
        want = self._free_port()
        view = self.nc.update({"host": "127.0.0.1", "port": want})
        self.assertEqual((view["host"], view["port"]), ("127.0.0.1", want))
        self.assertEqual(self.nc.effective(), ("127.0.0.1", want))
        # 进程实际还在老端口 → 界面要显示「待重启」
        self.nc.mark_running("127.0.0.1", 3400)
        view = self.nc.view()
        self.assertTrue(view["pending"])
        self.assertEqual(view["running_port"], 3400)
        # 命令行 --port 只影响本次进程
        self.nc.set_override_port(3499)
        self.assertEqual(self.nc.effective()[1], 3499)
        self.nc.set_override_port(None)
        self.assertEqual(self.nc.effective()[1], want)

    def test_busy_port_rejected(self):
        """端口被别的程序占着时先说清楚，别等重启完才发现起不来。"""
        sock = self.socket.socket()
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            busy = sock.getsockname()[1]
            with self.assertRaises(self.nc.ConfigError):
                self.nc.update({"host": "127.0.0.1", "port": busy})
            # 目标就是当前端口时不查（那当然被自己占着）
            self.nc.mark_running("127.0.0.1", busy)
            self.nc.update({"host": "127.0.0.1", "port": busy})
        finally:
            sock.close()

    def test_reset_returns_to_default(self):
        self.nc.update({"host": "127.0.0.1", "port": self._free_port()})
        self.assertTrue(self.nc.path().exists())
        self.nc.reset()
        self.assertFalse(self.nc.view()["saved"])
        self.assertEqual(self.nc.effective(), ("127.0.0.1", 3200))


class DistCheckTests(unittest.TestCase):
    """发版脚本里「同名包残留」的判定（2026-11-28 踩过：夸克同名上传存成 `(1)`）。"""

    def setUp(self):
        import importlib.util
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        spec = importlib.util.spec_from_file_location(
            "dist_check_mod", root / "scripts" / "dist_check.py")
        self.dc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.dc)

    def test_dupe_suffix_detected(self):
        name = "YunHaiCanvas_0.2.38_x64-setup.exe"
        self.assertTrue(self.dc._is_dupe_name(name, "YunHaiCanvas_0.2.38_x64-setup(1).exe"))
        self.assertTrue(self.dc._is_dupe_name(name, "YunHaiCanvas_0.2.38_x64-setup(12).exe"))

    def test_other_versions_and_odd_suffixes_are_not_dupes(self):
        name = "YunHaiCanvas_0.2.38_x64-setup.exe"
        for other in ("YunHaiCanvas_0.2.38_x64-setup.exe",          # 正主不算残留
                      "YunHaiCanvas_0.2.37_x64-setup(1).exe",       # 别的版本的重名
                      "YunHaiCanvas_0.2.38_x64-setup-x.exe",        # 后缀不是数字
                      "YunHaiCanvas_0.2.38_x64-setup(1).zip"):
            self.assertFalse(self.dc._is_dupe_name(name, other), other)


class DocsContractTests(unittest.TestCase):
    """契约与日志分离：AGENTS.md 只留规矩，日志在 docs/history（§6 / §26）。"""

    EXT = {'.py', '.js', '.html', '.css', '.md', '.txt', '.json'}
    SKIP_PARTS = {'node_modules', '.git', 'data', '.workbuddy', '__pycache__', 'target', 'build'}

    def _sections(self):
        text = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')
        return {m.group(1) for m in re.finditer(r'^#{2,3} (\d+(?:\.\d+)?)', text, re.M)}

    def test_agents_refs_resolve(self):
        """代码注释里的 AGENTS 9.5 / AGENTS 26 必须真的存在：重排章节忘了改引用就红。"""
        secs = self._sections()
        self.assertIn('26', secs, 'AGENTS.md 少了旧编号索引（§26）')
        pat = re.compile(r'AGENTS\s+(\d+(?:\.\d+)?)')
        bad = []
        for path in ROOT.rglob('*'):
            if not path.is_file() or path.suffix.lower() not in self.EXT:
                continue
            rel = path.relative_to(ROOT)
            if any(part in self.SKIP_PARTS for part in rel.parts):
                continue
            if 'src-tauri' in rel.parts and 'resources' in rel.parts:
                continue  # 冻结产物里的旧副本，不跟着改
            name = rel.as_posix()
            if name == 'AGENTS.md' or name.startswith(('docs/history/', 'docs/share/')):
                continue
            try:
                text = path.read_text(encoding='utf-8')
            except (UnicodeDecodeError, OSError):
                continue
            for m in pat.finditer(text):
                if m.group(1) not in secs:
                    bad.append('%s: AGENTS %s' % (name, m.group(1)))
        self.assertEqual([], bad, '引用了不存在的 AGENTS 小节：' + '；'.join(bad[:8]))

    def test_worklog_lives_in_history(self):
        """归档日志是本机私有文件：存在时校验内容，干净 clone 没有也正常。"""
        agents = len((ROOT / 'AGENTS.md').read_text(encoding='utf-8').split('\n'))
        self.assertLess(agents, 3000, 'AGENTS.md 又膨胀了：超过 3000 行就该再拆一轮')
        files = sorted((ROOT / 'docs' / 'history').glob('*.md'))
        if not files:
            return
        lines = sum(len(f.read_text(encoding='utf-8').split('\n')) for f in files)
        self.assertGreater(lines, 3000, '归档文件不像装过日志')

    def test_history_is_reachable_from_agents(self):
        """§26 必须给出 history 的路径，否则旧号无从查起。"""
        text = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')
        self.assertIn('docs/history/2026-11.md', text)
        self.assertIn('0.1→2', text, '§26 少了旧号对照（0.1→2）')
        self.assertIn('→26#4.4', text, '§26 没标出已归档的旧 §4.4')


class ThirdPartyWorkflowTests(unittest.TestCase):
    """第三方（不是本项目内置模板）工作流导入：名单同源、提示词别名、子图与离线话术。

    2026-11-29 审计：这几处以前各自写死一份名单/一句提示，第三方模板导进来会出现
    「视频模型被标成图片」「提示词槽消失」「在线却说离线」「子图静默转出坏图」。
    """

    def test_save_node_types_single_source(self):
        """保存节点名单只有一份：comfy.save_nodes 与 output_kind_of 读同一个集合。"""
        from app import comfy, workflow_probe
        for name in ("SaveWEBM", "DecodeAndSaveVideo", "easy imageSave",
                     "SaveAnimatedWEBP", "VHS_VideoCombine", "SaveImageKJ"):
            self.assertIn(name, comfy.SAVE_NODE_TYPES)
            self.assertIs(comfy.SAVE_NODE_TYPES, workflow_probe.SAVE_NODE_TYPES)
        self.assertEqual("video", workflow_probe.output_kind_of("SaveWEBM"))
        self.assertEqual("video", workflow_probe.output_kind_of("DecodeAndSaveVideo"))
        self.assertEqual("video", workflow_probe.output_kind_of("VHS_VideoCombine"))
        self.assertEqual("image", workflow_probe.output_kind_of("SaveAnimatedWEBP"))
        self.assertEqual("image", workflow_probe.output_kind_of("easy imageSave"))
        # 名单外的变体仍按前缀兜底；普通节点不能当输出
        self.assertEqual("image", workflow_probe.output_kind_of("SaveImageToPath"))
        self.assertEqual("", workflow_probe.output_kind_of("VAEDecode"))

    def test_video_save_node_makes_video_contract(self):
        """SaveWEBM 的模板要判成视频：以前 outputs 为空、目录按图片登记。"""
        from app import comfy, workflow_import
        wf = {
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "一段视频", "clip": ["2", 1]}},
            "2": {"class_type": "CheckpointLoaderSimple",
                  "inputs": {"ckpt_name": "wan.safetensors"}},
            "3": {"class_type": "KSampler", "inputs": {
                "model": ["2", 0], "seed": 1, "steps": 20, "cfg": 6.0,
                "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
                "positive": ["1", 0], "negative": ["1", 0], "latent_image": ["4", 0]}},
            "4": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": 832, "height": 1216, "batch_size": 1}},
            "5": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["2", 2]}},
            "6": {"class_type": "SaveWEBM",
                  "inputs": {"images": ["5", 0], "filename_prefix": "out"}},
        }
        with mock.patch.object(comfy, "object_info", lambda force=False: {}):
            out = workflow_import.preview(wf, title="第三方视频")
        primary = (out.get("contract") or {}).get("outputs", {}).get("primary") or {}
        self.assertEqual("video", primary.get("kind"))
        self.assertEqual("video-generic",
                         workflow_import.catalog_entry("custom/x", "x", "x",
                                                       out["contract"], wf)["kind"])

    def test_wan_video_prompts_are_recognised(self):
        """`positive_prompt` / `negative_prompt` 也要认：WanVideo 系模板只改不了词等于废。"""
        from app import comfy, workflow_import
        wf = {
            "1": {"class_type": "WanVideoModelLoader",
                  "inputs": {"model": "wan.safetensors", "base_precision": "bf16"}},
            "2": {"class_type": "WanVideoTextEncode",
                  "inputs": {"positive_prompt": "一只猫", "negative_prompt": "模糊"}},
            "3": {"class_type": "WanVideoSampler",
                  "inputs": {"model": ["1", 0], "image_embeds": ["2", 0],
                             "steps": 30, "cfg": 6.0, "seed": 7}},
            "4": {"class_type": "SaveVideo",
                  "inputs": {"video": ["3", 0], "filename_prefix": "wan"}},
        }
        with mock.patch.object(comfy, "object_info", lambda force=False: {}):
            out = workflow_import.preview(wf, title="wan")
        self.assertIn("prompt", out["params"])
        self.assertIn("negative_prompt", out["params"])
        self.assertEqual("一只猫", out["params"]["prompt"]["default"])
        self.assertEqual("模糊", out["params"]["negative_prompt"]["default"])

    def test_shared_text_node_keeps_prompt(self):
        """正负提示词接同一个文本节点时，正向槽不能消失（否则用户改不了词）。"""
        from app import comfy, workflow_import
        wf = {
            "1": {"class_type": "CLIPTextEncode",
                  "inputs": {"text": "一只猫", "clip": ["2", 1]}},
            "2": {"class_type": "CheckpointLoaderSimple",
                  "inputs": {"ckpt_name": "m.safetensors"}},
            "3": {"class_type": "KSampler", "inputs": {
                "model": ["2", 0], "seed": 1, "steps": 20, "cfg": 6.0,
                "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
                "positive": ["1", 0], "negative": ["1", 0], "latent_image": ["4", 0]}},
            "4": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": 832, "height": 1216, "batch_size": 1}},
            "5": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["2", 2]}},
            "6": {"class_type": "SaveImage",
                  "inputs": {"images": ["5", 0], "filename_prefix": "o"}},
        }
        with mock.patch.object(comfy, "object_info", lambda force=False: {}):
            out = workflow_import.preview(wf, title="同节点正负")
        self.assertIn("prompt", out["params"])
        self.assertEqual("一只猫", out["params"]["prompt"]["default"])

    def test_ui_missing_widget_names_two_causes(self):
        """缺控件名有两种原因：没连上 ComfyUI ≠ 本机没装那个节点，话术必须分开。"""
        from app import workflow_ui
        node = {"id": 7, "type": "VendorFilterNode", "widgets_values": [0.5, True]}
        with self.assertRaises(workflow_ui.UIError) as offline:
            workflow_ui._widget_values(node, {})
        self.assertIn("还没连上 ComfyUI", str(offline.exception))
        with self.assertRaises(workflow_ui.UIError) as missing:
            workflow_ui._widget_values(node, {"SaveImage": {"input": {}}})
        self.assertIn("没有 VendorFilterNode 这个节点类", str(missing.exception))
        self.assertNotIn("联网", str(missing.exception))

    def test_subgraph_is_rejected_with_way_out(self):
        """子图（definitions.subgraphs）不能静默转成一张 class_type=UUID 的图。"""
        from app import workflow_import
        ui = {"nodes": [{"id": 3, "type": "a1b2-uuid", "inputs": []}],
              "links": [],
              "definitions": {"subgraphs": [{"id": "a1b2-uuid", "nodes": [], "links": []}]}}
        with self.assertRaises(workflow_import.ImportFailure) as ctx:
            workflow_import.preview(ui, title="子图模板")
        self.assertIn("子图", str(ctx.exception))
        self.assertIn("API 格式", str(ctx.exception))

    def test_ui_with_widget_names_survives_offline(self):
        """新版前端导出自带控件名：ComfyUI 没开也能导，别按「类名不在节点表」拦。"""
        from app import workflow_import, workflow_ui
        ui = {
            "nodes": [
                {"id": 1, "type": "CheckpointLoaderSimple",
                 "widgets_values_named": {"ckpt_name": "m.safetensors"}, "inputs": []},
                {"id": 2, "type": "CLIPTextEncode",
                 "widgets_values_named": {"text": "a cat"},
                 "inputs": [{"name": "clip", "type": "CLIP", "link": 1}]},
                {"id": 3, "type": "SaveImage",
                 "widgets_values_named": {"filename_prefix": "x"},
                 "inputs": [{"name": "images", "type": "IMAGE", "link": 2}]},
            ],
            "links": [[1, 1, 1, 2, 0, "CLIP"], [2, 2, 0, 3, 0, "IMAGE"]],
        }
        with mock.patch.object(workflow_ui, "_safe_info", lambda: {}):
            out = workflow_import.preview(ui, title="离线导入")
        self.assertEqual(["prompt"], list(out["params"]))

    def test_api_export_with_metadata_still_detected(self):
        """API 导出夹了 definitions/extra 也算 API 格式，别判成「缺 nodes 数组」。"""
        from app import workflow_probe
        data = {"1": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}},
                "2": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
                "definitions": {"subgraphs": []}, "extra": {"ds": {}}, "version": 0.4}
        self.assertTrue(workflow_probe.is_api_format(data))
        self.assertEqual({"1", "2"}, set(workflow_probe.strip_meta(data)))


class WorkflowHealthTests(unittest.TestCase):
    """工作流体检（2026-11-29）：点生成之前就说清「能不能跑、缺什么、怎么补」。

    锁住四条口径，改判定时别破坏：

      · 缺节点/缺模型/缺必填/占位符四类各成一项，逐条带节点号与目标目录；
      · 执行端连不上时**只报 executor_down**，不把「问不到」当「全缺」（不猜）；
      · 内置模板不写文件（提交前自动补），只有导入的工作流才给「一键修复」；
      · 文件或执行端变了，上次的 ok 结论要判过期，不能一直绿灯。
    """

    def _row(self, wf="imported/demo.json"):
        return {"id": "custom/demo", "label": "演示", "workflow": wf, "source_kind": "imported"}

    def _info(self):
        return {
            "UNETLoader": {"input": {"required": {"unet_name": [["ok.safetensors"], {}]}}},
            "CLIPTextEncode": {"input": {"required": {"text": ["STRING", {}]}}},
            "EmptyLatentImage": {"input": {"required": {
                "width": ["INT", {"default": 512}], "height": ["INT", {"default": 512}]}}},
        }

    def _graph(self):
        return {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "ok.safetensors"}},
                "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "hi"}},
                "3": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}}}

    def _run(self, graph=None, info=None, row=None, reachable=True, path=None):
        from app import comfy as comfy_mod, workflow_health as wh, workflow_models as wm_mod
        info = self._info() if info is None else info
        graph = self._graph() if graph is None else graph
        executor = {"base": "http://127.0.0.1:8188", "id": "", "reachable": reachable,
                    "nodes": len(info) if reachable else 0,
                    "error": "" if reachable else "ConnectError: 拒绝连接"}
        with mock.patch.object(gen_catalog, "model", return_value=row or self._row()), \
                mock.patch.object(wh, "_load_raw",
                                  return_value=(graph, path or (TEMP_ROOT / "demo.json"))), \
                mock.patch.object(wh, "_probe", return_value=(executor, info if reachable else {})), \
                mock.patch.object(wh, "_last_run", return_value=None), \
                mock.patch.object(wh, "_cache_write"), \
                mock.patch.object(wm_mod, "mapping", return_value={}):
            return wh.check("custom/demo", save=False)

    def _codes(self, report):
        return [row["code"] for row in report["items"]]

    def test_all_ok_when_nodes_and_models_present(self):
        report = self._run()
        self.assertEqual(report["level"], "ok", report)
        self.assertIn("all_ok", self._codes(report))

    def test_missing_node_reported_with_workflow_path(self):
        graph = self._graph()
        graph["9"] = {"class_type": "SomeCustomNode", "inputs": {}}
        report = self._run(graph=graph)
        row = next(r for r in report["items"] if r["code"] == "node_missing")
        self.assertEqual(row["level"], "error")
        self.assertIn("SomeCustomNode", row["detail"])
        self.assertIn("custom_nodes", " ".join(row["paths"]))
        self.assertIn("SomeCustomNode", row["ai_prompt"])

    def test_missing_model_reported_with_target_dir(self):
        graph = self._graph()
        graph["1"]["inputs"]["unet_name"] = "Moss\\gone.safetensors"
        report = self._run(graph=graph)
        row = next(r for r in report["items"] if r["code"] == "model_missing")
        self.assertIn("1.unet_name", row["detail"])
        self.assertIn("models/diffusion_models", " ".join(row["paths"]))

    def test_executor_down_does_not_guess(self):
        graph = self._graph()
        graph["9"] = {"class_type": "SomeCustomNode", "inputs": {}}
        report = self._run(graph=graph, reachable=False)
        self.assertEqual(self._codes(report), ["executor_down"])
        self.assertEqual(report["level"], "warn")

    def test_placeholder_names_the_env_key(self):
        graph = self._graph()
        graph["1"]["inputs"]["unet_name"] = "h3-base-model.safetensors"
        report = self._run(graph=graph)
        row = next(r for r in report["items"] if r["code"] == "placeholder_unmapped")
        self.assertIn("SIMPLE_MODEL_H3_UNET", row["detail"])

    def test_required_missing_is_auto_fixable_only_for_imported(self):
        info = self._info()
        # CLIPTextEncode 的 text 去掉默认值后仍算「必填且无默认」；图里删掉它就报
        graph = self._graph()
        del graph["2"]["inputs"]["text"]
        report = self._run(graph=graph, info=info)
        row = next(r for r in report["items"] if r["code"] == "required_missing")
        self.assertTrue(row["fixable"])
        self.assertEqual(row["fix_kind"], "auto")
        # 内置模板：同一个问题给步骤，不给自动修复（不改仓库里的模板文件）
        builtin = self._run(graph=graph, info=info, row=self._row("canvas/WF-13-x.json"))
        row2 = next(r for r in builtin["items"] if r["code"] == "required_missing")
        self.assertFalse(row2["fixable"])
        self.assertEqual(row2["fix_kind"], "none")

    def test_ok_report_goes_stale_when_file_changes(self):
        from app import workflow_health as wh
        path = TEMP_ROOT / "stale_demo.json"
        path.write_text("{}", encoding="utf-8")
        report = self._run(path=path)
        self.assertFalse(wh._is_stale(report))
        path.write_text('{"1": {}}', encoding="utf-8")
        self.assertTrue(wh._is_stale(report))

    def test_repair_fill_defaults_writes_back_and_keeps_backup(self):
        from app import comfy as comfy_mod, workflow_health as wh
        work = TEMP_ROOT / "wfhealth_repair" / "imported"
        work.mkdir(parents=True, exist_ok=True)
        target = work / "demo.json"
        graph = {"4": {"class_type": "EmptyLatentImage", "inputs": {}}}
        target.write_text(json.dumps(graph), encoding="utf-8")
        info = self._info()
        with mock.patch.object(wh, "_load_raw", return_value=(graph, target)), \
                mock.patch.object(comfy_mod, "object_info", return_value=info):
            changes = wh._fill_defaults("imported/demo.json")
        self.assertTrue(changes and "必填" in changes[0])
        saved = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(saved["4"]["inputs"]["width"], 512)
        backups = list((work / ".trash").glob("demo.*.json"))
        self.assertEqual(len(backups), 1)

    def test_unknown_model_is_reported_not_raised(self):
        from app import workflow_health as wh
        with mock.patch.object(gen_catalog, "model", return_value=None), \
                mock.patch.object(wh, "_save", side_effect=lambda r: r):
            report = wh.check("custom/nope", save=False)
        self.assertEqual(report["level"], "error")
        self.assertEqual(report["items"][0]["code"], "unknown_model")


class ImportedPassthroughTests(unittest.TestCase):
    """第三方导入的图原样直通：不裁节点，素材改在原链上（AGENTS §17.14）。

    背景：`prune_unprovided` 是给自家模板准备的（模板里塞的示例素材对用户不可见，
    留着会混进结果）。导入的图正相反——里面的默认素材是原作者的设计，
    而且槽位往往挂在 `LoadImage → ImageScaleToTotalPixels → TextEncode` 这种
    预处理链末端，直接另插一个 loader 会把作者的缩放/裁切绕过去。
    """

    WF = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "m.safetensors"}},
        "10": {"class_type": "LoadImage", "inputs": {"image": "orig_a.png"}},
        "11": {"class_type": "LoadImage", "inputs": {"image": "orig_b.png"}},
        "20": {"class_type": "ImageScaleToTotalPixels",
               "inputs": {"image": ["10", 0], "upscale_method": "nearest-exact",
                          "megapixels": 1.0}},
        "30": {"class_type": "TextEncodeQwenImageEdit",
               "inputs": {"image_1": ["20", 0], "image_2": ["11", 0],
                          "clip": ["1", 1], "prompt": "x"}},
        "40": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
    }

    def _spec(self):
        def slot(name, node, inp):
            return {"name": name, "kind": "slot", "node": node, "input": inp,
                    "scale": None, "def": {"id": name, "slot": {"kind": "image"}}}
        return {"version": 1, "locked": [],
                "entries": {"ref_image_1": slot("ref_image_1", "30", "image_1"),
                            "ref_image_2": slot("ref_image_2", "30", "image_2")}}

    def _build(self, name, wf=None, spec=None):
        import copy
        from unittest import mock
        from app import workflows
        with mock.patch.object(workflows, "load",
                               lambda _n: copy.deepcopy(wf if wf is not None else self.WF)), \
                mock.patch.object(workflows, "_load_spec",
                                  lambda _n, _w, _s: (copy.deepcopy(
                                      spec if spec is not None else self._spec()), "")), \
                mock.patch.object(workflows.workflow_slots, "repair_media_loaders",
                                  lambda _w: []):
            return workflows.build_workflow(
                {"workflow": name, "vars": {"ref_image_1": "new.png"}})

    def test_imported_workflow_keeps_every_node(self):
        """传了一张图，模板里另外那条素材支路必须还在。"""
        out, meta = self._build("imported/t.json")
        self.assertIn("11", out, "导入的图被摘了节点：模板自带的素材支路不该删")
        self.assertTrue((meta.get("spec") or {}).get("passthrough"))
        self.assertEqual(["ref_image_2"], (meta.get("spec") or {}).get("kept_default_slots"))

    def test_imported_workflow_rewrites_loader_on_original_chain(self):
        """素材要改在原链的 LoadImage 上，别另插节点把作者的缩放绕过去。"""
        out, _meta = self._build("imported/t.json")
        self.assertEqual("new.png", (out["10"]["inputs"] or {}).get("image"))
        self.assertEqual(["20", 0], out["30"]["inputs"]["image_1"])
        self.assertNotIn("9000", out)

    def test_builtin_workflow_still_prunes(self):
        """内置模板的既有行为不变：没传的槽照样摘、素材照样另插节点。"""
        out, meta = self._build("canvas/t.json")
        self.assertNotIn("11", out)
        self.assertNotIn("passthrough", meta.get("spec") or {})
        self.assertEqual(["9000", 0], out["30"]["inputs"]["image_1"])

    def test_aggrow_dotted_key_counts_as_kept(self):
        """API 导出的 autogrow 是**字面量**点分键，kept 也要按它认。

        `"ref_images.ref_image_0": ["137", 0]` 这种不是嵌套 dict；按嵌套取会永远取不到，
        `kept_default_slots` 就全空，用户看不到「模板里那张参考图还在」。
        """
        wf = {
            "9": {"class_type": "MiniMaxH3", "inputs": {
                "ref_images.ref_image_0": ["7", 0],
                "ref_images.ref_image_1": ["8", 0]}},
            "7": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
            "8": {"class_type": "LoadImage", "inputs": {"image": "b.png"}},
            "5": {"class_type": "SaveImage", "inputs": {"images": ["8", 0]}},
        }

        def slot(name, inp):
            return {"name": name, "kind": "slot", "node": "9", "input": inp,
                    "scale": None, "def": {"id": name, "slot": {"kind": "image"}}}

        spec = {"version": 1, "locked": [], "entries": {
            "ref_image_1": slot("ref_image_1", "ref_images.ref_image_0"),
            "ref_image_2": slot("ref_image_2", "ref_images.ref_image_1")}}
        out, meta = self._build("imported/aggrow.json", wf=wf, spec=spec)
        self.assertEqual(["ref_image_2"],
                         (meta.get("spec") or {}).get("kept_default_slots"))
        self.assertEqual(["7", 0], out["9"]["inputs"]["ref_images.ref_image_0"])
        self.assertEqual("new.png", out["7"]["inputs"]["image"])
        # 点分键必须保持扁平：写成嵌套 dict ComfyUI 认不出来，第 2 张图会静默丢失
        self.assertNotIn("ref_images", out["9"]["inputs"])


class WorkflowToUITests(unittest.TestCase):
    """API 图 → ComfyUI 编辑器能打开的保存格式（AGENTS §17.15）。

    平台内部用 API 格式（喂 /prompt），编辑器用保存格式（坐标 + 控件数组）。两份 JSON
    字段几乎不重叠，只能按 object_info 重新推。这里用一份手写的最小定义表，不依赖
    ComfyUI 在线 —— 转换逻辑本身不该因为连不上执行端就没法验证。
    """

    INFO = {
        "CheckpointLoaderSimple": {
            "input": {"required": {"ckpt_name": [["m.safetensors"]]}},
            "input_order": {"required": ["ckpt_name"]},
            "output": ["MODEL", "CLIP", "VAE"],
            "output_name": ["MODEL", "CLIP", "VAE"],
        },
        "CLIPTextEncode": {
            "input": {"required": {"text": ["STRING", {"default": ""}],
                                   "clip": ["CLIP"]}},
            "input_order": {"required": ["text", "clip"]},
            "output": ["CONDITIONING"],
            "output_name": ["CONDITIONING"],
        },
        "EmptyLatentImage": {
            "input": {"required": {"width": ["INT", {"default": 512}],
                                   "height": ["INT", {"default": 512}],
                                   "batch_size": ["INT", {"default": 1}]}},
            "input_order": {"required": ["width", "height", "batch_size"]},
            "output": ["LATENT"],
            "output_name": ["LATENT"],
        },
        "KSampler": {
            "input": {"required": {
                "model": ["MODEL"], "seed": ["INT", {"default": 0}],
                "steps": ["INT", {"default": 20}], "cfg": ["FLOAT", {"default": 7.0}],
                # 新版 ComfyUI 把下拉从「选项数组」改成了 COMBO + options，这条必须覆盖
                "sampler_name": ["COMBO", {"options": ["euler", "dpmpp_2m"]}],
                "scheduler": ["COMBO", {"options": ["normal", "karras"]}],
                "denoise": ["FLOAT", {"default": 1.0}],
                "positive": ["CONDITIONING"], "negative": ["CONDITIONING"],
                "latent_image": ["LATENT"]}},
            "input_order": {"required": ["model", "seed", "steps", "cfg", "sampler_name",
                                         "scheduler", "denoise", "positive", "negative",
                                         "latent_image"]},
            "output": ["LATENT"],
            "output_name": ["LATENT"],
        },
        "VAEDecode": {
            "input": {"required": {"samples": ["LATENT"], "vae": ["VAE"]}},
            "input_order": {"required": ["samples", "vae"]},
            "output": ["IMAGE"],
            "output_name": ["IMAGE"],
        },
        "SaveImage": {
            "input": {"required": {"images": ["IMAGE"],
                                   "filename_prefix": ["STRING", {"default": "ComfyUI"}]}},
            "input_order": {"required": ["images", "filename_prefix"]},
            "output": [],
            "output_name": [],
        },
    }

    def _workflow(self):
        return {
            "1": {"class_type": "CheckpointLoaderSimple",
                  "inputs": {"ckpt_name": "m.safetensors"}},
            "2": {"class_type": "CLIPTextEncode",
                  "inputs": {"text": "a cat", "clip": ["1", 1]}},
            "3": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": 832, "height": 1216, "batch_size": 1}},
            "4": {"class_type": "KSampler",
                  "inputs": {"model": ["1", 0], "seed": 12345, "steps": 20, "cfg": 7.0,
                             "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
                             "positive": ["2", 0], "negative": ["2", 0],
                             "latent_image": ["3", 0]}},
            "5": {"class_type": "VAEDecode", "inputs": {"samples": ["4", 0], "vae": ["1", 2]}},
            "6": {"class_type": "SaveImage",
                  "inputs": {"images": ["5", 0], "filename_prefix": "out"}},
        }

    def _to_ui(self):
        from app import workflow_to_ui
        return workflow_to_ui.to_ui(self._workflow(), info=self.INFO, title="t")

    def test_graph_shape(self):
        ui, notes = self._to_ui()
        self.assertEqual(6, len(ui["nodes"]))
        self.assertEqual(8, len(ui["links"]))
        self.assertEqual(0.4, ui["version"])
        self.assertEqual(6, ui["last_node_id"])
        self.assertEqual([], notes)
        # 每个节点都要有前端画图必需的字段
        for node in ui["nodes"]:
            for key in ("id", "type", "pos", "size", "order", "mode", "inputs",
                        "outputs", "properties", "widgets_values"):
                self.assertIn(key, node)
            self.assertEqual(node["type"], node["properties"]["Node name for S&R"])

    def test_inputs_only_carry_wired_links(self):
        """控件不进 inputs 数组 —— 进去前端会多画一个连线孔。"""
        ui, _ = self._to_ui()
        ksampler = [n for n in ui["nodes"] if n["type"] == "KSampler"][0]
        self.assertEqual(["model", "positive", "negative", "latent_image"],
                         [row["name"] for row in ksampler["inputs"]])

    def test_seed_keeps_its_control_slot(self):
        """seed 后面必须多一格 control_after_generate，否则 steps/cfg 整体左移。"""
        ui, _ = self._to_ui()
        ksampler = [n for n in ui["nodes"] if n["type"] == "KSampler"][0]
        self.assertEqual(7, len(ksampler["widgets_values"]))
        self.assertEqual([12345, "fixed", 20, 7.0, "euler", "normal", 1.0],
                         ksampler["widgets_values"])
        self.assertEqual("euler", ksampler["widgets_values_named"]["sampler_name"])

    def test_round_trip_keeps_every_value(self):
        """UI → API 转回来必须还是那份图（补默认值的差异不算：语义相同）。"""
        from app import workflow_ui
        ui, _ = self._to_ui()
        back, notes = workflow_ui.to_api(ui, self.INFO)
        self.assertEqual([], notes)
        original = self._workflow()
        for node_id, body in original.items():
            for key, value in body["inputs"].items():
                self.assertEqual(value, back[node_id]["inputs"].get(key),
                                 f"{node_id}.{key} 往返后变了")

    def test_no_graph_raises(self):
        from app import workflow_to_ui
        with self.assertRaises(workflow_to_ui.ToUIError):
            workflow_to_ui.to_ui({"version": 0.4, "nodes": []})
        with self.assertRaises(workflow_to_ui.ToUIError):
            workflow_to_ui.to_ui({})

    def test_comfy_file_name_is_stable_and_prefixed(self):
        from app import workflow_bridge
        self.assertEqual("LTV_MOSS.json", workflow_bridge.comfy_name("canvas/MOSS.json"))
        # 只取文件名最后一段：ComfyUI 的 workflows 目录是平铺的
        self.assertEqual("LTV_b.json", workflow_bridge.comfy_name("imported/a/b.json"))


class ComfyLocateTests(unittest.TestCase):
    """「写进 ComfyUI 之后怎么一眼找到它」的两处约定。

    ComfyUI 1.59 的前端不读 URL 的 query/hash（`?workflow=` 认不认在它），工作流的
    「下次打开还在」靠浏览器 localStorage，所以没有「按名字打开某个工作流」的深链。
    能把它放到用户第一眼位置的只有侧栏的 Bookmarks（收藏）—— 前端每次启动都从
    `workflows/.index.json` 的 favorites 读，写这个文件才有效。
    """

    BASE = "http://127.0.0.1:8188/"

    def _client(self, index_doc, saved):
        """假的 httpx 客户端：GET 返回索引文件，POST 把落盘内容记下来。"""
        from app import comfy_userdata

        client = mock.MagicMock()
        client.base_url = self.BASE
        client.__enter__.return_value = client
        client.__exit__.return_value = False

        resp = mock.MagicMock()
        resp.status_code = 200 if index_doc is not None else 404
        resp.json.return_value = index_doc if index_doc is not None else {}
        client.get.return_value = resp

        def _post(path, content=None, headers=None, **kwargs):
            saved["path"] = path
            saved["body"] = json.loads(content.decode("utf-8")) if content else None
            ok = mock.MagicMock()
            ok.status_code = 200
            return ok

        client.post.side_effect = _post
        self.assertEqual("workflows/.index.json", comfy_userdata._path(comfy_userdata.INDEX)
                         .replace("%2F", "/").replace("/api/userdata/", ""))
        return client

    def test_editor_url_carries_workflow_ahead_of_compat(self):
        """根地址照旧；给了文件名就带上 `?workflow=`。

        这个参数当前的前端不认（未匹配路由只认路径，多一个 query 没有副作用），
        但它是「哪天前端支持就自动生效」的那一半，别在重构时顺手删掉。
        """
        from app import comfy, comfy_userdata
        client = self._client(None, {})
        with mock.patch.object(comfy, "_client", return_value=client):
            self.assertEqual(self.BASE, comfy_userdata.editor_url())
            self.assertEqual(self.BASE + "?workflow=workflows%2FLTV_a.json",
                             comfy_userdata.editor_url("LTV_a.json"))
            # 带目录前缀的名字只取最后一段，和写入时的文件名一致
            self.assertEqual(self.BASE + "?workflow=workflows%2FLTV_a.json",
                             comfy_userdata.editor_url("canvas/LTV_a.json"))

    def test_bookmark_keeps_others_and_jumps_to_front(self):
        """收藏要保留别人的，我们这份挪到最前 —— 排在末尾等于还得往下翻。"""
        from app import comfy, comfy_userdata
        saved = {}
        client = self._client({"favorites": ["workflows/别人的.json", "workflows/LTV_a.json"]},
                              saved)
        with mock.patch.object(comfy, "_client", return_value=client):
            self.assertTrue(comfy_userdata.add_bookmark("LTV_a.json"))
        self.assertEqual("workflows/LTV_a.json", saved["body"]["favorites"][0])
        self.assertIn("workflows/别人的.json", saved["body"]["favorites"])
        self.assertEqual(2, len(saved["body"]["favorites"]))
        self.assertEqual("/api/userdata/workflows%2F.index.json", saved["path"])

    def test_bookmark_creates_index_when_absent(self):
        """还没收藏过任何东西时（索引 404）也要能建起来，不是报错退出。"""
        from app import comfy, comfy_userdata
        saved = {}
        client = self._client(None, saved)
        with mock.patch.object(comfy, "_client", return_value=client):
            comfy_userdata.add_bookmark("LTV_b.json")
        self.assertEqual({"favorites": ["workflows/LTV_b.json"]}, saved["body"])


class ModelLookupTests(Base):
    """节点上的模型 id 查不到时只能如实报，不许换成清单里的另一个。

    2026-11-29 实测：存量画布里有节点存着 `krea2-2`，目录里早就没有这条了。
    服务端一直在报 tool_unknown，是前端按 id 查不到就回退到 `IMAGE_MODELS[0]`，
    点「生成」静默跑成 qwen21-turbo-t2i，产物上写着错的 modelKey —— 界面说 A、
    执行做 B，事后从产物都查不出来。所以两件事都要锁住：
      ① 服务端必须把「目录里没有这个 id」报成 error，且报的是节点上那个原值；
      ② 前端按 id 查目录只走一个入口（modelByKey → pickImageModel），
         这个入口不许回退，否则换一个模型名就行、锁不住。
    """

    def test_unknown_model_is_reported_with_original_id(self):
        from app import resource_spec

        out = resource_spec.resolve_canvas([{"id": "n1", "type": "image",
                                             "imageModel": "no-such-model-xyz"}])
        row = out["resources"]["n1"]
        codes = [c.get("code") for c in row["conflicts"]]
        self.assertIn("tool_unknown", codes, "目录里没有的 id 没被报出来")
        self.assertTrue(any(c.get("level") == "error" for c in row["conflicts"]),
                        "报是报了，但不是 error 级，卡片上不会红")
        self.assertIn("no-such-model-xyz", str(row["tool"].get("reason") or ""),
                      "报的原因里没有原始 id，用户不知道该换哪个")
        self.assertEqual(1, out["summary"]["errors"])

    def test_no_model_chosen_is_not_an_unknown_model(self):
        """「没选模型」与「选了但目录里没有」是两回事，别混成一个错。"""
        from app import resource_spec

        out = resource_spec.resolve_canvas([{"id": "n2", "type": "image"}])
        codes = [c.get("code") for c in out["resources"]["n2"]["conflicts"]]
        self.assertNotIn("tool_unknown", codes)

    def test_frontend_looks_up_models_through_one_helper(self):
        src = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")

        def body_of(name: str) -> str:
            at = src.index(f"function {name}(")
            return src[at:at + 400]

        self.assertIn("function modelByKey(", src, "按 id 查目录的单一入口没了")
        self.assertIn("return pickImageModel(", body_of("imageModelOf"),
                      "取节点模型没走统一入口，又多出一条解析路径")
        for name in ("imageModelOf", "pickImageModel"):
            self.assertNotIn("IMAGE_MODELS[0]", body_of(name),
                             f"{name} 又把「查不到」换成了清单首项")


class PortPlusMagnetTests(unittest.TestCase):
    """节点两侧 + 号（2026-11-29 参考 liblib.tv）：贴边吸附 + 磁吸反馈 + 滚动跟随。

    旧实现圆钮离节点边缘 21px、像飘在旁边；滚轮惯性阶段只跟 2 帧就睡，
    按钮落在半路。这组只锁结果特征，不锁用哪个变量名：
      · 圆钮贴边（<=20px），热区仍留在边缘外，不截原生端口拖线；
      · 磁吸只写 CSS 变量，不碰 rAF 管的 left/top；
      · wheel 唤醒帧数覆盖惯性滚动；
      · 端口菜单候选超出高度时自身可滚动。
    """

    def _js(self):
        return (ROOT / "static/js/canvas-asset-bridge.js").read_text(encoding="utf-8")

    def _css(self):
        return (ROOT / "static/css/canvas-asset-bridge.css").read_text(encoding="utf-8")

    def test_button_hugs_edge_but_hotzone_stays_outside_port(self):
        js = self._js()
        edge = re.search(r"PLUS_EDGE\s*=\s*(\d+)", js)
        self.assertTrue(edge, "没有圆钮贴边距离声明，又回到飘在节点旁边")
        self.assertLessEqual(int(edge.group(1)), 20, "圆钮离节点太远，没有吸附感")
        hot = re.search(r"const lx = r\.left - (\d+), rx = r\.right \+ (\d+)", js)
        self.assertTrue(hot, "热区中心声明丢了")
        # 热区 44px 见方，内缘到节点边缘至少留 8px 才不截 .h3-port
        self.assertGreaterEqual(int(hot.group(1)) - 22, 8, "热区盖住原生端口，会吃掉拖线")
        self.assertIn("pointer-events: none", self._css(), "圆钮会挡住点击/选中")

    def test_magnet_writes_only_css_vars(self):
        js, css = self._js(), self._css()
        self.assertIn("--ab-mx", js)
        self.assertIn("--ab-my", js)
        self.assertIn("translate(var(--ab-mx", css, "磁吸变量没接到 transform 上")
        start = js.index("function applyMagnet(")
        block = js[start:js.index("let lastLinkedSig", start)]
        self.assertNotIn("putAt(", block, "磁吸改了 left/top，会和 rAF 定位互相覆盖")

    def test_wheel_wake_covers_inertia(self):
        js = self._js()
        self.assertIn("'wheel'", js, "wheel 没进唤醒事件列表")
        m = re.search(r"wakePlus\(t === 'wheel' \? (\d+)", js)
        self.assertTrue(m, "wheel 没有独立唤醒帧数")
        self.assertGreaterEqual(int(m.group(1)), 8, "惯性滚动阶段 + 号会从节点上掉队")

    def test_port_menu_can_scroll(self):
        css = self._css()
        start = css.index(".ab-menu-grid {")
        block = css[start:css.index("}", start)]
        self.assertIn("max-height", block, "候选变多后菜单会长到屏幕外")
        self.assertIn("overflow-y: auto", block, "菜单内容超出时不能滚动")


class MediaFitBackdropTests(unittest.TestCase):
    """竖图黑边（2026-11-29 用户「竖版的怎么都有大黑边」）。

    三档时 9:16 塞进按 3:4 定的 443 高框，contain 后两侧各露 41px #08080a。
    先做「同图放大模糊铺底 + 主体完整 contain」兜住观感；同日用户要常用比例
    零留白，规范扩成比例清单，9:16 已有自己的 590 高档——模糊层保留，作为
    清单外比例（如 3:2、2.35:1）落档后的兜底。不裁图、不多拉一张大图。
    """

    def _js(self):
        return (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")

    def _css(self):
        return (ROOT / "static/css/h3-canvas.css").read_text(encoding="utf-8")

    def test_backdrop_layer_uses_same_thumbnail_url(self):
        js = self._js()
        self.assertIn('class="h3-fit-bg"', js, "媒体卡没铺模糊底")
        # 图片与视频两条分支都要铺；背景层必须复用缩略图，不能用原图再拉一张
        for anchor in ("data-full=", "loop playsinline"):
            at = js.index(anchor)
            start = js.rfind('class="h3-fit-bg"', 0, at)
            self.assertGreater(start, 0, f"{anchor} 所在卡片没铺模糊底")
            block = js[start:at]
            self.assertIn("thumbUrlFor" if anchor == "data-full=" else "poster", block,
                          "模糊底用了原图，会多下一张大图")

    def test_image_background_transparent_and_blurred(self):
        css = self._css()
        rule = re.search(r"\.h3-media img,\.h3-media video\{[^}]*\}", css)
        self.assertTrue(rule, "媒体元素样式丢了")
        self.assertIn("background:transparent", rule.group(0),
                      "图片自带黑底，会盖住模糊铺底")
        self.assertIn("object-fit:contain", rule.group(0), "主体被裁切了")
        bg = re.search(r"\.h3-fit-bg\{[^}]*\}", css)
        self.assertTrue(bg, "模糊铺底样式丢了")
        self.assertIn("filter:blur", bg.group(0))
        self.assertIn("background-size:cover", bg.group(0))

    def test_overlays_stay_above_image(self):
        css = self._css()
        for cls in (".h3-tag{", ".h3-playbar{"):
            rule = re.search(re.escape(cls) + r"[^}]*\}", css)
            self.assertTrue(rule, f"{cls} 样式丢了")
            self.assertIn("z-index:2", rule.group(0),
                          f"{cls} 被 z-index:1 的图片盖住，角标/播放条点不到")

    def test_common_ratio_spec_supported(self):
        """整齐口径保留（宽恒 332、尺寸唯一来源），档位扩成常用比例清单。"""
        fit = (ROOT / "static/js/canvas-media-fit.js").read_text(encoding="utf-8")
        self.assertIn("var RATIOS = [", fit, "常用比例清单丢了")
        self.assertIn("ratios: RATIOS", fit, "清单没对外暴露")
        self.assertIn("Math.round(SPEC.w / r.ar)", fit, "档高没按 332/ar 派生")
        for gone in ("SPEC.wide", "SPEC.square", "SPEC.tall"):
            self.assertNotIn(gone, fit, "写死的三档阈值又回来了")


class RevealFileTests(unittest.TestCase):
    """画布「打开文件夹」（2026-11-29 用户「生成节点以及素材增加下载或打开文件夹」）。

    浏览器不能开本机目录，服务端接 /api/reveal 用平台命令选中文件。
    锁行为：只认本地白名单 URL、拒绝穿越/远程/不存在、命令列表不含 shell 拼接。
    """

    def setUp(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        try:
            from app import routes_reveal
        finally:
            sys.path.pop(0)
        self.mod = routes_reveal

    def test_command_uses_list_and_select_flag(self):
        path = ROOT / "assets" / "output" / "x y.png"
        cmd = self.mod.reveal_command(path)
        self.assertIsInstance(cmd, list)
        self.assertTrue(any(str(path) in arg for arg in cmd),
                        "路径整体当一个参数传，不许拆开拼命令")
        if self.mod.IS_WINDOWS:
            self.assertEqual(cmd, ["explorer", "/select," + str(path)])
        elif self.mod.IS_MACOS:
            self.assertEqual(cmd, ["open", "-R", str(path)])
        else:
            self.assertEqual(cmd, ["xdg-open", str(path.parent)])

    def test_rejects_remote_traversal_and_missing(self):
        from fastapi import HTTPException
        cases = ["", "http://evil/x.png", "//evil/x", "/assets/../etc/passwd",
                 "/assets/evil/x.png", "/assets/output/not-exist.png"]
        for bad in cases:
            with self.subTest(bad=bad):
                with self.assertRaises(HTTPException):
                    self.mod.reveal_file(bad)

    def test_local_asset_reveals_without_shell(self):
        from unittest.mock import patch
        from app import config
        sample = config.OUTPUT_DIR / "reveal_probe.png"
        sample.parent.mkdir(parents=True, exist_ok=True)
        sample.write_bytes(b"\x89PNG\r\n\x1a\n")
        try:
            with patch.object(self.mod.subprocess, "Popen") as popen:
                res = self.mod.reveal_file("/assets/output/" + sample.name)
                self.assertTrue(res["ok"])
                self.assertEqual(res["name"], sample.name)
                popen.assert_called_once()
                self.assertFalse(popen.call_args.kwargs.get("shell", False),
                                 "不许 shell=True，路径会被当命令解析")
        finally:
            sample.unlink(missing_ok=True)


class RevealMenuEntryTests(unittest.TestCase):
    """三个入口（生成节点菜单 / 图片右键菜单 / 选中工具条）都要有，且共用 TingyinSave.reveal。"""

    def test_img_context_menu_has_reveal(self):
        js = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
        self.assertIn("label: '打开文件夹'", js)
        self.assertIn("TingyinSave.reveal", js)

    def test_generation_menu_has_download_and_reveal(self):
        js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        at = js.index("function nodeContextMenu")
        block = js[at:js.index("function wireContextMenu", at)]
        self.assertIn("label: '下载素材'", block, "生成节点右键菜单缺下载")
        self.assertIn("label: '打开文件夹'", block, "生成节点右键菜单缺打开文件夹")
        self.assertIn("TingyinSave.reveal", block)

    def test_toolbar_has_folder_button(self):
        js = (ROOT / "static/js/canvas-node-ux.js").read_text(encoding="utf-8")
        self.assertIn('data-nux="folder"', js)
        self.assertIn("act === 'folder'", js)

    def test_save_file_reveal_rejects_cross_origin(self):
        js = (ROOT / "static/js/save-file.js").read_text(encoding="utf-8")
        at = js.index("reveal: function")
        block = js[at:at + 1400]
        self.assertIn("u.origin !== location.origin", block, "异源地址不能发给本机接口")
        self.assertIn("fetch('/api/reveal'", block)


class CliEncodingTests(unittest.TestCase):
    """CI runner 是英文区域，控制台编码是 cp1252，脚本一 print 中文就 UnicodeEncodeError。

    2026-11-29 的 v0.2.40 构建就死在这里：`open_source_check.py` 第一行输出
    「检查 N 个文件」直接把 step 打成 exit 1，后面所有门禁一个都没跑。
    真 runner 借不到，就把控制台降级到 cp1252 在本地复现：入口必须先切 UTF-8，
    再交给 argparse / print。
    """

    SCRIPTS = [
        "scripts/open_source_check.py",
        "scripts/third_party_notices.py",
        "scripts/release_check.py",
        "scripts/make_latest_json.py",
        "desktop/scripts/build_backend.py",
    ]

    def test_ci_scripts_survive_cp1252_console(self):
        env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
        for rel in self.SCRIPTS:
            with self.subTest(script=rel):
                proc = subprocess.run([sys.executable, rel, "--help"], cwd=str(ROOT),
                                      capture_output=True, timeout=120, env=env)
                out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
                self.assertNotIn("UnicodeEncodeError", out, rel)
                self.assertEqual(proc.returncode, 0, out)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        shutil.rmtree(TEMP_ROOT, ignore_errors=True)
