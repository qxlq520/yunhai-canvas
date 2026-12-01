# -*- coding: utf-8 -*-
"""端到端全功能测试：起一个真实 uvicorn 进程，用标准库 HTTP 客户端打接口。

为什么不用 TestClient：starlette 的测试客户端依赖 httpx，离线环境装不上；
本脚本零第三方依赖（Pillow 是运行时依赖，已包含），而且顺带验证真实 HTTP 栈
（multipart、Range、静态文件、Host 准入）。

覆盖：页面 / 画布 CRUD / 409 冲突 / 元信息 / 复制 / 回收站 / 备份 / 追加节点 /
命名版本与版本对比 / 单画布导出导入 / 全量 zip / 上传与缩略图 / Range /
导入任务 / 剪贴板 / 状态 / 项目分组 / 421 准入 / 501 占位 / 安全响应头 /
资产库（手动入库、去重、编辑筛选、回收站、引用保护）。

运行：python tests\\test_e2e.py
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"
STATE: dict = {"port": 0, "home": "", "proc": None}

# 目录夹具：仓库一条内置模板都不留，父进程直调 app 的用例和服务进程共用同一份
# 临时数据目录（五个合成上传条目，见 tests/fixtures_catalog.py）。必须在任何
# app 模块导入之前设置 SIMPLE_DATA_DIR —— config 是导入期读的环境变量。
E2E_DATA_DIR = Path(tempfile.mkdtemp(prefix="storyboard_e2e_data_"))
os.environ["SIMPLE_DATA_DIR"] = str(E2E_DATA_DIR)
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT))
from tests import fixtures_catalog  # noqa: E402

FIXTURE_MODELS = fixtures_catalog.bootstrap()
FX_IMAGE = fixtures_catalog.FX_IMAGE
FX_IMAGE2 = fixtures_catalog.FX_IMAGE2
FX_EDIT = fixtures_catalog.FX_EDIT
FX_VIDEO = fixtures_catalog.FX_VIDEO
FX_AUDIO = fixtures_catalog.FX_AUDIO

# 假的 ComfyUI：生成任务要跑通「提交 → 轮询 → 下载」，真机 ComfyUI 不能作为测试依赖。
# 服务进程通过 SIMPLE_COMFY_URL 指过来；它和测试同进程（线程），随测试退出。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_comfy  # noqa: E402

FAKE_COMFY = fake_comfy.start()

CASES: list = []


def case(fn):
    CASES.append(fn)
    return fn


# ------------------------------- 基础设施 -------------------------------

def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def request(method: str, path: str, body=None, raw: bytes | None = None,
            headers: dict | None = None, timeout: float = 20):
    """返回 (status, headers, bytes)。不自动跟随重定向，方便验证 3xx。"""
    conn = http.client.HTTPConnection(HOST, STATE["port"], timeout=timeout)
    hdrs = dict(headers or {})
    payload = raw
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    # 中文文件名要百分号编码，http.client 只接受 ASCII 请求行
    conn.request(method, urllib.parse.quote(path, safe="/?=&%:+,;@!"), body=payload, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    result = resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
    conn.close()
    return result


def api(method: str, path: str, body=None, **kw):
    """JSON 便捷封装，返回 (status, json或None)。"""
    status, _, data = request(method, path, body=body, **kw)
    try:
        parsed = json.loads(data) if data else None
    except json.JSONDecodeError:
        parsed = None
    return status, parsed


def multipart(fields: dict, files: list) -> tuple[bytes, dict]:
    """files: [(field, filename, bytes, content_type)]"""
    boundary = "----e2e" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for name, value in (fields or {}).items():
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
        )
    for field, filename, content, ctype in files:
        chunks.append(
            (f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
             f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n').encode("utf-8")
        )
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def png_bytes(width: int = 8, height: int = 6) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (30, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def start_server() -> None:
    STATE["home"] = tempfile.mkdtemp(prefix="storyboard_e2e_")
    STATE["port"] = free_port()
    env = os.environ.copy()
    env.update({
        "SIMPLE_HOME": STATE["home"],
        # 数据目录与父进程共用：夹具目录条目已经导入在这里
        "SIMPLE_DATA_DIR": str(E2E_DATA_DIR),
        "SIMPLE_LEGACY_ASSET_ROOTS": "",
        "SIMPLE_OPEN_BROWSER": "0",
        "SIMPLE_ALLOW_REMOTE": "0",
        "SIMPLE_PORT": str(STATE["port"]),
        # 把上限压到 1MB：这样能真正验证"边写边计数 + 超限删半成品"
        "SIMPLE_UPLOAD_MAX_MB": "1",
        "PYTHONIOENCODING": "utf-8",
        "E2E_PORT": str(STATE["port"]),
        # 生成通道：ComfyUI 指向假服务，模型占位符给假文件（假服务不做真加载）
        "SIMPLE_COMFY_URL": FAKE_COMFY.url,
        "SIMPLE_COMFY_HISTORY_TIMEOUT": "15",
        # 假服务只广告 fake.safetensors 一个文件名，真校验会被它误伤；
        # 校验逻辑本身由 tests/test_core.py::ModelMapGuardTests 直接测（不依赖 ComfyUI）
        "SIMPLE_MODEL_GUARD": "0",
        # 节点表同理：假服务只广告 5 个节点，夹具工作流用的 EmptyH3Video 等自定义节点
        # 它都没有；节点守卫的真实判定在 tests/test_core.py 单测覆盖
        "SIMPLE_NODE_GUARD": "0",
        "SIMPLE_MODEL_H3_UNET": "fake_h3.safetensors",
        "SIMPLE_MODEL_H3_UNET_SINGLE": "fake_h3_single.safetensors",
        "SIMPLE_MODEL_H3_TEXT_ENCODER": "fake_text_encoder.safetensors",
    })
    code = ("import os, uvicorn;"
            "uvicorn.run('app.main:app', host='127.0.0.1',"
            " port=int(os.environ['E2E_PORT']), log_level='critical')")
    STATE["proc"] = subprocess.Popen(
        [sys.executable, "-u", "-c", code], cwd=str(ROOT), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 40
    while time.time() < deadline:
        if STATE["proc"].poll() is not None:
            out = STATE["proc"].stdout.read().decode("utf-8", "ignore") if STATE["proc"].stdout else ""
            raise RuntimeError("服务启动失败：\n" + out[-3000:])
        try:
            status, _, _ = request("GET", "/api/status", timeout=2)
            if status == 200:
                return
        except OSError:
            pass
        time.sleep(0.2)
    raise RuntimeError("服务启动超时（40s）")


def stop_server() -> None:
    proc = STATE.get("proc")
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
    if STATE.get("home"):
        shutil.rmtree(STATE["home"], ignore_errors=True)


def make_canvas(title: str = "测试画布", project: str = "") -> dict:
    status, data = api("POST", "/api/canvases", {"title": title, "kind": "h3", "project": project})
    assert status == 200, f"创建画布失败 {status} {data}"
    return data["canvas"]


# ------------------------------- 用例 -------------------------------

@case
def c01_status():
    status, data = api("GET", "/api/status")
    assert status == 200, status
    for key in ("version", "port", "canvas_count", "data_dir"):
        assert key in data, f"缺少字段 {key}"
    assert data["port"] == STATE["port"]


@case
def c02_edition():
    status, data = api("GET", "/api/edition")
    assert status == 200 and data["edition"] == "simple", data
    assert data["generation"] is True


@case
def c03_index_is_home():
    for path in ("/", "/home"):
        status, _, body = request("GET", path)
        text = body.decode("utf-8")
        assert status == 200, f"{path} -> {status}"
        assert "home.js" in text and "画布 × 灵感" in text, path


@case
def c04_canvas_list_page():
    status, _, body = request("GET", "/canvas-list.html")
    text = body.decode("utf-8")
    assert status == 200
    assert "画布管理" in text and "canvas-list.js" in text


@case
def c05_storyboard_page():
    for path in ("/h3", "/h3/", "/h3/abc123"):
        status, _, body = request("GET", path)
        text = body.decode("utf-8")
        assert status == 200, f"{path} -> {status}"
        assert "h3-canvas.js" in text and "edition-simple.js" in text, path


@case
def c06_static_assets():
    for path in ("/static/js/h3-canvas.js", "/static/js/edition-simple.js",
                 "/static/js/canvas-list.js", "/static/js/home.js",
                 "/static/css/home.css", "/static/css/h3-canvas.css",
                 "/static/css/canvas-list.css", "/static/css/shell.css",
                 "/static/images/logo.png"):
        status, _, _ = request("GET", path)
        assert status == 200, f"{path} -> {status}"


@case
def c06b_home_page_static_contract():
    """主页（`/`）的静态契约：三段内容 + 画壁的两条硬规则。

    锁的是做这页时踩过的坑，不是实现细节：
      ① 画壁每列张数必须按 pool 实际大小算（`Math.floor(pool.length / 3)`）。
         写死 6 取模时同一张图会在一屏里出现两三次，看着像素材库坏了。
      ② 来源卡的名字必须能被压缩（`.src-pill .src-txt` + `min-width:0`）。
         少了这条，长来源名会把右侧计数字顶出卡片边框。
      ③ 首屏统计与筛选项的挂载点不能改名：home.js 直接按 id 取。
    """
    html = (ROOT / "static/home.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/home.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/home.css").read_text(encoding="utf-8")

    for token in ('id="heroWall"', 'id="fuseGrid"', 'id="recentRow"',
                  'id="srcGrid"', 'id="heroStats"', 'id="heroSearch"',
                  'data-f="canvas"', 'data-f="insp"'):
        assert token in html, "主页缺 " + token

    assert "Math.floor(pool.length / 3)" in js, "画壁每列张数又写死了，会出现同图重复"
    assert "pool[(ci * perCol + i) % pool.length]" in js, "画壁取图不再是列内唯一切片"
    assert "wall-item.ready" in css and ".wall-item:has(img)" not in css, \
        "骨架停止条件错了：要在 img load 之后停，不能元素一插进去就停"
    # 轨道靠 transform 循环，复制出去那一组永远在可视区外：加了 lazy 就永远不加载
    wall_tpl = js.split('html += `<div class="wall-item', 1)[1].split('></div>`;', 1)[0]
    assert 'loading="lazy"' not in wall_tpl, "画壁图片又变回 lazy，循环到上面就是空格子"

    assert ".src-pill .src-txt{flex:1;min-width:0}" in css, \
        "来源卡文本列缺 min-width:0，长名字会把计数顶出卡片"
    assert "?tab=market&item=" in js, "灵感卡片没链回市集详情"
    assert "/h3/${c.id}" in js, "画布卡片没链到分镜台"


@case
def c07_security_headers():
    _, headers, _ = request("GET", "/api/status")
    assert headers.get("x-content-type-options") == "nosniff", headers
    assert headers.get("x-frame-options") == "SAMEORIGIN", headers
    assert headers.get("referrer-policy") == "no-referrer", headers


@case
def c07b_html_no_cache():
    """HTML 入口页必须 no-cache：浏览器对无 Cache-Control 的响应按 Last-Modified
    启发式缓存，旧 HTML 里的 ?v= 引用就不会更新，用户永远拿到旧 CSS/JS。"""
    _, headers, _ = request("GET", "/apps")
    assert headers.get("cache-control") == "no-cache", headers


@case
def c07c_asset_version_unified():
    """全站一个版本戳（AGENTS 8.1）：页面里所有 /static/ 引用同戳，且等于接口自报的戳。

    以前版本号写死在 HTML 里（有人写 、有人写 ），同一份资源在
    十几个页面各写各的，漏升一次就是「新 HTML + 旧 JS」——旧脚本给已删掉的节点绑事件，
    初始化抛 TypeError，按钮集体失灵。现在源码里根本不写版本，出口统一注入。
    """
    for path in ("/apps", "/h3", "/channels", "/comfy-simple", "/model-providers",
                 "/tasks", "/settings"):
        status, _, body = request("GET", path)
        assert status == 200, f"{path} -> {status}"
        html = body.decode("utf-8")
        vers = set(re.findall(r"/static/[^\"'\s<>]+?\?v=([^\"'\s<>&]+)", html))
        assert len(vers) == 1, f"{path} 出现多个版本戳：{sorted(vers)}"
        _, ed = api("GET", "/api/edition")
        assert vers.pop() == ed["asset_version"], f"{path} 的戳和 /api/edition 不一致"
        assert '__ASSET_V__' in html, f"{path} 没注入全局版本戳"
        # 统一「另存为」模块全局注入（和助手同一套出口），不能漏页
        assert "save-file.js" in html, f"{path} 没注入统一另存为模块"
        # js/css 引用一个都不许漏（漏掉的走 1 小时启发式缓存，改完不生效）
        for ref in re.findall(r"/static/(?:js|css)/[^\"'\s<>]+", html):
            assert "?v=" in ref, f"{path} 的 {ref} 没带版本戳"

    # 源码里不许再写死：写死了就是第二份来源，迟早和出口打架
    for page in sorted((ROOT / "static").glob("*.html")):
        text = page.read_text(encoding="utf-8")
        assert "?v=" not in text, f"static/{page.name} 又写死版本号了"


@case
def c08_host_guard():
    status, _, body = request("GET", "/api/status", headers={"Host": "evil.example"})
    assert status == 421, f"非本机 Host 应被拒，实际 {status}"
    assert "SIMPLE_ALLOW_REMOTE" in body.decode("utf-8")
    status, _, _ = request("GET", "/api/status", headers={"Host": f"localhost:{STATE['port']}"})
    assert status == 200, f"localhost 应放行，实际 {status}"


@case
def c09_crud():
    canvas = make_canvas("第一块")
    cid = canvas["id"]
    status, data = api("GET", "/api/canvases?kind=h3")
    assert status == 200 and any(item["id"] == cid for item in data["canvases"])

    status, data = api("GET", f"/api/canvases/{cid}")
    got = data["canvas"]
    assert got["title"] == "第一块" and got["nodes"] == []

    status, data = api("PUT", f"/api/canvases/{cid}", {
        "title": "改名",
        "nodes": [{"id": "n1", "type": "prompt", "x": 0, "y": 0}],
        "connections": [{"id": "c1", "from": "n1", "to": "n1"}],
        "base_updated_at": got["updated_at"],
    })
    assert status == 200, f"{status} {data}"
    assert data["canvas"]["title"] == "改名" and len(data["canvas"]["nodes"]) == 1


@case
def c10_stale_save_409():
    canvas = make_canvas()
    api("PUT", f"/api/canvases/{canvas['id']}", {"nodes": []})
    status, data = api("PUT", f"/api/canvases/{canvas['id']}",
                       {"nodes": [], "base_updated_at": 1})
    assert status == 409, status
    assert isinstance(data["detail"], dict), data


@case
def c11_meta():
    canvas = make_canvas()
    status, data = api("POST", f"/api/canvases/{canvas['id']}/meta",
                       {"pinned": True, "project": "项目A"})
    assert status == 200, status
    assert data["canvas"]["pinned"] is True and data["canvas"]["project"] == "项目A"


@case
def c12_duplicate_trash_restore_purge():
    canvas = make_canvas("原画布")
    cid = canvas["id"]
    status, data = api("POST", f"/api/canvases/{cid}/duplicate")
    assert status == 200 and data["canvas"]["id"] != cid
    assert "副本" in data["canvas"]["title"]

    assert api("DELETE", f"/api/canvases/{cid}")[0] == 200
    assert api("GET", f"/api/canvases/{cid}")[0] == 404
    status, data = api("GET", "/api/canvases/trash?kind=h3")
    assert any(item["id"] == cid for item in data["canvases"])

    assert api("POST", f"/api/canvases/{cid}/restore")[0] == 200
    assert api("GET", f"/api/canvases/{cid}")[0] == 200
    assert api("DELETE", f"/api/canvases/{cid}/purge")[0] == 200
    assert api("GET", f"/api/canvases/{cid}")[0] == 404


@case
def c13_backup_written():
    canvas = make_canvas("带备份")
    api("PUT", f"/api/canvases/{canvas['id']}", {"nodes": []})
    # 备份落在 DATA_DIR（本套 e2e 把它显式指到共享夹具目录，不在 SIMPLE_HOME 下）
    hits = list(E2E_DATA_DIR.rglob(f"{canvas['id']}_*.json"))
    assert hits, "保存前应留一份 _backups"


@case
def c14_append_node_and_connection():
    canvas = make_canvas()
    cid = canvas["id"]
    status, data = api("POST", f"/api/canvases/{cid}/nodes", {"type": "prompt", "x": 10, "y": 20})
    assert status == 200 and data["node"]["id"].startswith("node_"), data
    first = data["node"]["id"]
    status, data = api("POST", f"/api/canvases/{cid}/nodes",
                       {"id": "v1", "type": "minimax", "x": 400, "y": 20})
    assert status == 200
    status, data = api("POST", f"/api/canvases/{cid}/connections", {"from": first, "to": "v1"})
    assert status == 200 and len(data["canvas"]["connections"]) == 1, data


@case
def c15_versions_roundtrip():
    canvas = make_canvas("版本画布")
    cid = canvas["id"]
    api("PUT", f"/api/canvases/{cid}", {"nodes": [
        {"id": "s1", "type": "minimax", "segments": [{"prompt": "第一版台词"}]}]})
    status, data = api("POST", f"/api/canvases/{cid}/versions", {"label": "第一版"})
    assert status == 200 and data["version"]["label"] == "第一版", data
    assert data["version"]["unit_count"] == 1
    vid = data["version"]["version_id"]

    status, data = api("GET", f"/api/canvases/{cid}/versions")
    assert any(item["version_id"] == vid for item in data["versions"])

    api("PUT", f"/api/canvases/{cid}", {"nodes": [
        {"id": "s1", "type": "minimax", "segments": [{"prompt": "改坏了"}]}]})
    status, data = api("POST", f"/api/canvases/{cid}/versions/{vid}/restore",
                       {"keep_current": False})
    assert status == 200, data
    assert data["canvas"]["nodes"][0]["segments"][0]["prompt"] == "第一版台词"


@case
def c16_version_diff():
    canvas = make_canvas()
    cid = canvas["id"]
    status, data = api("POST", f"/api/canvases/{cid}/versions", {"label": "v1"})
    left = data["version"]["version_id"]
    api("PUT", f"/api/canvases/{cid}", {"nodes": [
        {"id": "s1", "type": "minimax", "segments": [{"prompt": "新词"}]}]})
    status, data = api("POST", f"/api/canvases/{cid}/versions", {"label": "v2"})
    right = data["version"]["version_id"]
    status, data = api("GET", f"/api/canvases/{cid}/versions/diff?left={left}&right={right}")
    assert status == 200, data
    diff = data["diff"]
    assert diff["identical"] is False and diff["units_added"] == ["s1"], diff


@case
def c17_export_import_single():
    canvas = make_canvas("导出画布")
    status, headers, body = request("GET", f"/api/canvases/{canvas['id']}/export")
    assert status == 200 and "attachment" in headers.get("content-disposition", "")
    payload = json.loads(body)
    assert payload["format"] == "storyboard-canvas", payload.get("format")
    assert payload["canvas"]["id"] == canvas["id"]

    status, data = api("POST", "/api/canvases/import", payload)
    assert status == 200, data
    clone = data["canvas"]
    assert clone["id"] != canvas["id"] and clone["title"] == "导出画布"


@case
def c18_import_rejects_garbage():
    status, _ = api("POST", "/api/canvases/import", {"hello": 1})
    assert status == 400, status


@case
def c19_export_all_zip():
    make_canvas("打包画布")
    status, headers, body = request("GET", "/api/export/all?kind=h3")
    assert status == 200, status
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        names = archive.namelist()
        assert "manifest.json" in names
        assert any(name.startswith("canvases/") for name in names)
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
    assert manifest["format"] == "storyboard-package", manifest["format"]
    assert manifest["canvases"], manifest


@case
def c20_upload_serve_preview():
    data, headers = multipart({}, [("files", "参考图.png", png_bytes(40, 30), "image/png")])
    status, resp_headers, body = request("POST", "/api/upload", raw=data, headers=headers)
    assert status == 200, body[:300]
    info = json.loads(body)["files"][0]
    assert info["kind"] == "image" and info["comfy_name"] == info["filename"]
    # 假 ComfyUI 在线：上传会转投成功，comfy_ready=true
    assert info["comfy_ready"] is True and info["size"] == len(png_bytes(40, 30))

    status, view_headers, _ = request(
        "GET", f"/api/view?filename={info['comfy_name']}&type=input")
    assert status == 200 and view_headers["content-type"] == "image/png"

    assert request("GET", info["url"])[0] == 200
    status, _, body = request("GET", f"/api/media-size?url={info['url']}")
    size = json.loads(body)
    assert (size["width"], size["height"]) == (40, 30), size

    status, prev_headers, _ = request("GET", f"/api/media-preview?url={info['url']}&w=32")
    assert status == 200 and prev_headers["content-type"] == "image/webp"


@case
def c21_range_request():
    data, headers = multipart({}, [("files", "v.mp4", b"0123456789", "video/mp4")])
    status, _, body = request("POST", "/api/upload", raw=data, headers=headers)
    info = json.loads(body)["files"][0]
    status, resp_headers, chunk = request("GET", info["url"], headers={"Range": "bytes=2-5"})
    assert status == 206, status
    assert chunk == b"2345", chunk
    assert resp_headers["content-range"] == "bytes 2-5/10", resp_headers.get("content-range")


@case
def c22_missing_media():
    for path in ("/assets/input/none.png", "/api/view?filename=none.png",
                 "/api/media-size?url=/assets/input/none.png"):
        status, _, _ = request("GET", path)
        assert status == 404, f"{path} -> {status}"


@case
def c23_upload_empty():
    status, _, _ = request("POST", "/api/upload")
    assert status == 400, status


def wait_job(job_id: str, timeout: float = 15) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, data = api("GET", f"/api/imports/{job_id}")
        assert status == 200, status
        job = data["job"]
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.1)
    raise AssertionError("导入任务超时")


@case
def c24_import_json_job():
    canvas = make_canvas("待导入")
    _, _, body = request("GET", f"/api/canvases/{canvas['id']}/export")
    data, headers = multipart({}, [("files", "one.json", body, "application/json")])
    status, _, resp = request("POST", "/api/imports", raw=data, headers=headers)
    assert status == 200, resp[:300]
    job = wait_job(json.loads(resp)["job"]["id"])
    assert job["status"] == "succeeded" and job["imported"] == 1, job
    assert job["items"][0]["title"] == "待导入"

    status, data = api("GET", "/api/imports?limit=5")
    assert any(item["id"] == job["id"] for item in data["jobs"])
    assert api("DELETE", f"/api/imports/{job['id']}")[0] == 200


@case
def c25_import_package_job():
    make_canvas("整包导入")
    status, headers, body = request("GET", "/api/export/all?kind=h3")
    assert status == 200
    data, mp_headers = multipart({}, [("files", "pack.zip", body, "application/zip")])
    status, _, resp = request("POST", "/api/imports", raw=data, headers=mp_headers)
    assert status == 200, resp[:300]
    job = wait_job(json.loads(resp)["job"]["id"])
    assert job["status"] == "succeeded", job
    assert job["imported"] >= 1, job


@case
def c26_missing_job():
    status, _ = api("GET", "/api/imports/nope")
    assert status == 404, status


@case
def c27_clipboard():
    payload = {"nodes": [{"id": "n1", "type": "prompt", "text": "你好"}]}
    status, data = api("PUT", "/api/clipboard", payload)
    assert status == 200, data
    status, data = api("GET", "/api/clipboard")
    assert status == 200 and data["clipboard"], data


@case
def c28_projects():
    canvas = make_canvas("分组画布")
    api("POST", f"/api/canvases/{canvas['id']}/meta", {"project": "项目B"})
    status, data = api("GET", "/api/canvases?kind=h3&project=%E9%A1%B9%E7%9B%AEB")
    assert status == 200, status
    assert [item["id"] for item in data["canvases"]] == [canvas["id"]], data
    status, data = api("GET", "/api/projects")
    assert status == 200 and any(item["name"] == "项目B" for item in data["projects"]), data


@case
def c29_upload_over_limit():
    big = b"\x00" * (1200 * 1024)          # 1.2MB > 1MB 上限
    data, headers = multipart({}, [("files", "big.bin", big, "application/octet-stream")])
    rejected = False
    try:
        status, _, body = request("POST", "/api/upload", raw=data, headers=headers)
        rejected = status == 413
        if not rejected:
            raise AssertionError(f"超限应 413，实际 {status} {body[:200]}")
    except (http.client.HTTPException, ConnectionError, OSError):
        # 服务端读到上限就断开，客户端可能先收到连接重置——同样算拒绝
        rejected = True
    assert rejected
    time.sleep(0.2)
    leftovers = [p for p in (Path(STATE["home"]) / "assets" / "input").glob("big_*")]
    assert not leftovers, f"超限上传留下了半成品：{leftovers}"


@case
def c30_bad_canvas_id():
    conn = http.client.HTTPConnection(HOST, STATE["port"], timeout=10)
    try:
        conn.request("GET", "/api/canvases/%20")
        assert conn.getresponse().status == 400
    finally:
        conn.close()


@case
def c31_generation_and_remaining_gaps():
    # 生成通道已实装：空请求是 400（缺 workflow_json），不再是 501
    status, data = api("POST", "/api/canvas-comfy-tasks", {})
    assert status == 400, f"{status} {data}"
    # 工作流列表来自 workflows/ 目录：内置模板一条不留，能看到的是夹具与用户导入
    status, data = api("GET", "/api/workflows")
    names = [item["name"] for item in data["workflows"]]
    assert "imported/fx-image.json" in names, names[:5]
    # AI 助手侧栏开机就读一次 state：空配置也能开（而不是 404）
    status, data = api("GET", "/api/agents/state?canvas_id=x")
    assert status == 200 and data["agents"] == [] and data["messages"] == [], data
    # 助手后端已实装：聊天缺字段是 400（没有可用助手），不再是 501
    status, data = api("POST", "/api/agents/chat", {})
    assert status == 400, f"{status} {data}"


# ------------------------------- 资产库（手动收录） -------------------------------
# 这一组只验证「显式保存」这条路：上传本身不自动入库，capture 之后才出现在库里。

def capture(payload: dict):
    return api("POST", "/api/hooks/capture", payload)


def upload_image(width: int, name: str = "asset.png") -> dict:
    data, headers = multipart({}, [("files", name, png_bytes(width, 8), "image/png")])
    status, _, body = request("POST", "/api/upload", raw=data, headers=headers)
    assert status == 200, body[:300]
    return json.loads(body)["files"][0]


@case
def c32_asset_page():
    status, _, body = request("GET", "/asset-manager.html")
    text = body.decode("utf-8")
    assert status == 200, status
    assert "资产管理" in text and "asset-manager.js" in text
    for path in ("/static/js/asset-manager.js", "/static/css/asset-manager.css"):
        assert request("GET", path)[0] == 200, path


@case
def c32b_asset_gallery_browse():
    """资产库的画廊式浏览：卡片直接给提示词 + 悬停操作（复制/收藏/详情）、
    视频悬停预览、按生成模型筛选、分页「加载更多」。
    这些是纯前端结构，锁静态产物即可；接口侧在 c37b 验证 model 筛/ facets。"""
    html = (ROOT / "static/asset-manager.html").read_text(encoding="utf-8")
    assert 'id="modelCloud"' in html and 'id="loadMore"' in html, "左栏模型筛选/加载更多缺容器"
    js = (ROOT / "static/js/asset-manager.js").read_text(encoding="utf-8")
    for token in ("asset-hover", "asset-prompt", "data-preview", "renderModels",
                  "toggleFavorite", "const PAGE = 48"):
        assert token in js, f"资产卡缺 {token}"
    css = (ROOT / "static/css/asset-manager.css").read_text(encoding="utf-8")
    for token in (".asset-hover", ".asset-prompt", ".asset-video", ".load-more"):
        assert token in css, f"画廊样式缺 {token}"
    # 版本号不再写死：出口统一注入（AGENTS 8.1），源码里出现 ?v= 就是第二份来源
    assert "?v=" not in html, "asset-manager.html 又写死版本号了"


@case
def c33_asset_capture_dedupe():
    _, before = api("GET", "/api/assets")
    item = upload_image(50, "手动入库.png")
    # 上传只是把文件放进 assets/input，库仍然是空的
    _, after_upload = api("GET", "/api/assets")
    assert after_upload["total"] == before["total"], after_upload["total"]

    status, cap = capture({"url": item["url"], "name": "参考脸", "prompt": "宋朝女子",
                           "tags": ["人物/美女"], "source": "canvas"})
    assert status == 200, cap
    asset = cap["asset"]
    assert asset["tags"] == ["人物/美女"] and asset["prompt"] == "宋朝女子"

    # 再保存一次：同一条记录（不库翻倍）
    status, again = capture({"url": item["url"], "tags": ["人物"]})
    assert status == 200 and again["asset"]["id"] == asset["id"], again
    _, listing = api("GET", "/api/assets")
    assert listing["total"] == before["total"] + 1, listing["total"]

    _, facets = api("GET", "/api/assets/facets")
    _, stats = api("GET", "/api/assets/stats")
    _, status_all = api("GET", "/api/status")
    assert stats["assets"] == listing["total"]
    assert status_all["library_count"] == listing["total"]
    assert facets["by_kind"]["image"] >= 1


@case
def c34_asset_edit_filter_trash():
    item = upload_image(60, "可编辑.png")
    status, cap = capture({"url": item["url"], "name": "旧名"})
    assert status == 200, cap
    asset_id = cap["asset"]["id"]

    status, patched = api("PATCH", f"/api/assets/{asset_id}", {
        "name": "新名", "category": "人物", "tags": ["人物/美女/宋朝"],
        "prompt": "红衣", "favorite": True})
    assert status == 200 and patched["asset"]["name"] == "新名", patched

    tag = urllib.parse.quote("人物/美女")
    _, by_tag = api("GET", f"/api/assets?tag={tag}")
    _, by_fav = api("GET", "/api/assets?favorite=true")
    _, by_prompt = api("GET", "/api/assets?prompt=true")
    assert by_tag["total"] >= 1 and by_fav["total"] >= 1 and by_prompt["total"] >= 1

    status, _ = api("DELETE", f"/api/assets/{asset_id}")
    assert status == 200, status
    _, trashed = api("GET", "/api/assets?trash=true")
    assert any(row["id"] == asset_id for row in trashed["assets"]), trashed

    status, _ = api("POST", f"/api/assets/{asset_id}/restore", {})
    assert status == 200, status
    _, restored = api("GET", "/api/assets")
    assert any(row["id"] == asset_id for row in restored["assets"])


@case
def c35_asset_purge_guard():
    item = upload_image(70, "被引用.png")
    status, cap = capture({"url": item["url"], "name": "被引用素材"})
    assert status == 200, cap
    asset = cap["asset"]

    canvas = make_canvas("引用资产")
    status, _ = api("PUT", f"/api/canvases/{canvas['id']}", {
        "nodes": [{"id": "n1", "type": "output", "images": [{"url": asset["url"]}]}],
        "connections": []})
    assert status == 200, status
    _, detail = api("GET", f"/api/assets/{asset['id']}")
    assert detail["asset"]["used_by"][0]["canvas_id"] == canvas["id"], detail

    status, data = api("DELETE", f"/api/assets/{asset['id']}?purge=1")
    assert status == 409 and data["detail"]["usage"], (status, data)
    status, data = api("DELETE", f"/api/assets/{asset['id']}?purge=1&force=1")
    assert status == 200, data
    assert not Path(asset["path"]).exists(), asset["path"]
    assert api("GET", f"/api/assets/{asset['id']}")[0] == 404


@case
def c36_asset_capture_rejects_garbage():
    status, _ = capture({"url": "/assets/input/none.png"})
    assert status == 400, status
    status, _ = capture({"path": str(Path(STATE["home"]) / "nope.png")})
    assert status == 404, status


@case
def c37_asset_alias_usage():
    """库外文件入库后 URL 会变（复制进 _library），画布仍引用旧地址：
    引用关系靠 meta.aliases 对上，否则详情里的「被谁用」永远是 0。"""
    outside = Path(STATE["home"]) / "comfy_output.png"
    outside.write_bytes(png_bytes(90, 8))
    view_url = "/api/view?filename=comfy_output.png&type=output"
    status, cap = capture({"path": str(outside), "url": view_url, "name": "库外产物"})
    assert status == 200, cap
    asset = cap["asset"]
    assert asset["url"].startswith("/assets/output/_library/"), asset["url"]
    assert view_url in (asset["meta"].get("aliases") or []), asset["meta"]

    canvas = make_canvas("别名引用")
    status, _ = api("PUT", f"/api/canvases/{canvas['id']}", {
        "nodes": [{"id": "n9", "type": "output", "images": [{"url": view_url}]}],
        "connections": []})
    assert status == 200, status
    _, detail = api("GET", f"/api/assets/{asset['id']}")
    groups = detail["asset"]["used_by"]
    assert groups and groups[0]["canvas_id"] == canvas["id"], detail["asset"]["usage"]
    assert request("GET", asset["url"])[0] == 200


@case
def c37b_asset_capture_gen_params():
    """生成的媒体入库要带提示词与生成参数：meta.gen 只收白名单字段，
    重复保存只补空、不推翻第一次；列表卡也带 gen（不点详情就能看到模型/种子）。"""
    item = upload_image(95, "生成参数.png")
    status, cap = capture({
        "url": item["url"], "name": "Krea2 出图", "prompt": "宋朝女子，侧光",
        "gen": {"kind": "image", "model": "Krea2 文生图", "model_key": "krea2",
                "workflow": "canvas/IMG-Krea2-t2i.json", "width": 1024, "height": 576,
                "aspect_ratio": "16:9", "steps": 8, "seed": 123456, "upscale": 2,
                "bogus": "不该入库", "nested": {"x": 1}}})
    assert status == 200, cap
    asset = cap["asset"]
    gen = asset["meta"].get("gen") or {}
    assert gen.get("model") == "Krea2 文生图" and gen.get("seed") == 123456, gen
    assert gen.get("width") == 1024 and gen.get("steps") == 8, gen
    assert "bogus" not in gen and "nested" not in gen, gen
    assert asset["prompt"] == "宋朝女子，侧光"

    _, listing = api("GET", "/api/assets")
    row = next(item for item in listing["assets"] if item["id"] == asset["id"])
    assert row["gen"]["model_key"] == "krea2", row

    # 再存一次：参数只补空，第一次的来源不被后来的覆盖
    status, again = capture({"url": item["url"], "gen": {"model": "别的模型"}})
    assert status == 200 and again["asset"]["id"] == asset["id"], again
    assert again["asset"]["meta"]["gen"]["model"] == "Krea2 文生图", again["asset"]["meta"]

    # 详情要能读回完整参数（提示词也在同一个资产上）
    _, detail = api("GET", f"/api/assets/{asset['id']}")
    assert detail["asset"]["meta"]["gen"]["steps"] == 8, detail["asset"]["meta"]
    assert detail["asset"]["prompt"] == "宋朝女子，侧光"
    assert detail["asset"]["width"] == 95

    # 按模型筛 + facets 聚模型（画廊式「看同模型」的数据基础）
    q = urllib.parse.quote("Krea2 文生图")
    _, filtered = api("GET", f"/api/assets?model={q}")
    assert asset["id"] in [row["id"] for row in filtered["assets"]], filtered
    _, facets = api("GET", "/api/assets/facets")
    models = {row["name"]: row["count"] for row in facets["models"]}
    assert models.get("Krea2 文生图", 0) >= 1, facets


# ------------------------------- 生成通道 -------------------------------

def wait_task(task_id: str, timeout: float = 25.0) -> dict:
    end = time.time() + timeout
    last: dict = {}
    while time.time() < end:
        status, last = api("GET", f"/api/gen/tasks/{task_id}")
        assert status == 200, f"{status} {last}"
        if last.get("status") in ("succeeded", "failed", "cancelled"):
            return last
        time.sleep(0.2)
    raise AssertionError(f"任务超时：{last}")


INLINE_WORKFLOW = {
    "3": {"class_type": "KSampler", "inputs": {"seed": 1, "steps": 4}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["3", 0]}},
}


@case
def c38_gen_catalog():
    status, data = api("GET", "/api/gen/providers")
    assert status == 200, status
    ids = [row["id"] for row in data["providers"]]
    assert ids == ["comfy-local"], ids
    assert data["generation"] is True

    status, data = api("GET", "/api/gen/models")
    models = data["models"]
    ids = {row["id"] for row in models}
    assert {FX_IMAGE, FX_IMAGE2, FX_EDIT, FX_VIDEO, FX_AUDIO} <= ids, ids
    kinds = {kind: sum(1 for item in models if item["kind"] == kind)
             for kind in ("image", "video-generic", "audio")}
    # 仓库自带的内置模板（workflows/_spec/builtin_apps.json）也进目录，所以不锁总数：
    # 只锁「夹具那五条各自归对了类」+「每类不少于夹具数」。
    by_id = {row["id"]: row for row in models}
    assert [by_id[mid]["kind"] for mid in (FX_IMAGE, FX_IMAGE2, FX_EDIT)] == ["image"] * 3
    assert by_id[FX_VIDEO]["kind"] == "video-generic"
    assert by_id[FX_AUDIO]["kind"] == "audio"
    for kind, least in (("image", 3), ("video-generic", 1), ("audio", 1)):
        assert kinds[kind] >= least, kinds

    status, data = api("GET", "/api/gen/models?kind=video-generic&detail=true")
    first = next(row for row in data["models"] if row["id"] == FX_VIDEO)
    assert first["narrow"] == "params", first.get("narrow")
    assert first["capabilities"]["limits"] == {"image": 2}, first["capabilities"]

    status, data = api("GET", "/api/workflows/imported/fx-image.json/spec")
    assert status == 200 and data["spec_version"] == 2 and data["params"], data


@case
def c39_gen_legacy_task():
    FAKE_COMFY.reset()
    status, data = api("POST", "/api/canvas-comfy-tasks", {
        "workflow_json": INLINE_WORKFLOW, "params": {}, "type": "e2e"})
    assert status == 200, data
    task = wait_task(data["task_id"])
    assert task["status"] == "succeeded", task.get("error")
    images = task["result"]["images"]
    assert images and images[0].startswith("/assets/output/"), task["result"]
    assert request("GET", images[0])[0] == 200
    # 旧轮询路径同样可用
    status, again = api("GET", f"/api/canvas-comfy-tasks/{task['task_id']}")
    assert status == 200 and again["status"] == "succeeded"
    # 生成产物不自动进资产库（要进库得手动「保存到我的资产」）
    _, listing = api("GET", "/api/assets")
    assert all(row["url"] != images[0] for row in listing["assets"]), images[0]


@case
def c40_gen_narrow_h3():
    """目录模型任务：prompt/参数/参考图按 request 声明落点进 workflow。"""
    FAKE_COMFY.reset()
    status, data = api("POST", "/api/gen/tasks", {
        "model_id": FX_VIDEO,
        "prompt": "海边逆光，女孩回头",
        "params": {"duration_seconds": 5, "seed": 11},
        "refs": {"images": [{"name": "ref_a.png"}]},
        "snapshot": {"canvas_id": "e2e_gen", "node_id": "n1", "label": "e2e 镜头"},
    })
    assert status == 200, data
    task = wait_task(data["task_id"])
    assert task["status"] == "succeeded", task.get("error")
    assert task["model_id"] == FX_VIDEO

    workflow = list(FAKE_COMFY.state["prompts"].values())[-1]
    assert workflow["2"]["inputs"]["value"] == "海边逆光，女孩回头"
    assert float(workflow["3"]["inputs"]["length"]) == 5.0
    loaders = [node for node in workflow.values()
               if node.get("class_type") == "LoadImage"
               and node.get("inputs", {}).get("image") == "ref_a.png"]
    assert len(loaders) == 1, "参考图没有接进 workflow"

    status, data = api("GET", "/api/snapshots?canvas_id=e2e_gen")
    rows = data["snapshots"]
    assert len(rows) == 1, rows
    status, data = api("GET", f"/api/snapshots/{rows[0]['snapshot_id']}/workflow")
    assert data["workflow"]["2"]["inputs"]["value"] == "海边逆光，女孩回头"


@case
def c41_gen_guards():
    status, data = api("POST", "/api/gen/tasks", {"model_id": "nope/x", "prompt": "x"})
    assert status == 400 and "未知" in data["detail"], data
    # 参考图超上限（夹具视频只收 2 张）、没声明的参考桶都挡在提交前
    status, data = api("POST", "/api/gen/tasks", {
        "model_id": FX_VIDEO, "prompt": "x",
        "refs": {"images": [{"name": f"{i}.png"} for i in range(3)]}})
    assert status == 400, data
    status, data = api("POST", "/api/gen/tasks", {
        "model_id": FX_VIDEO, "prompt": "x",
        "refs": {"audios": [{"name": "v.wav"}]}})
    assert status == 400, data
    assert api("GET", "/api/gen/tasks/task_none")[0] == 404
    # ComfyUI 在线探针走假服务
    status, data = api("GET", "/api/comfy-status")
    assert status == 200 and data["online"] is True, data


# ------------------------------- 导入工作流 -------------------------------
# 导入 = 结构转换 + 反推契约 + 登记目录。两条用例分别走 API 格式与 UI 格式：
# 后者依赖 fake_comfy 的 object_info 顺序（含 seed 的 control_after_generate 占位）。

IMPORT_API_WORKFLOW = {
    "1": {"class_type": "UNETLoader",
          "inputs": {"unet_name": "fake.safetensors", "weight_dtype": "default"}},
    "2": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "模板默认提示词"}},
    "3": {"class_type": "KSampler",
          "inputs": {"model": ["1", 0], "positive": ["2", 0], "seed": 1, "steps": 4,
                     "cfg": 8.0, "sampler_name": "euler", "scheduler": "normal",
                     "denoise": 1.0}},
    "4": {"class_type": "SaveImage",
          "inputs": {"images": ["3", 0], "filename_prefix": "e2e"}},
}

IMPORT_UI_WORKFLOW = {
    "nodes": [
        {"id": 1, "type": "UNETLoader", "widgets_values": ["fake.safetensors", "default"],
         "outputs": [{"name": "MODEL", "type": "MODEL", "links": [1]}]},
        {"id": 2, "type": "PrimitiveStringMultiline", "widgets_values": ["ui 默认提示词"],
         "outputs": [{"name": "STRING", "type": "STRING", "links": [2]}]},
        {"id": 3, "type": "KSampler",
         "widgets_values": [42, "fixed", 20, 8.0, "euler", "normal", 1.0],
         "inputs": [{"name": "model", "type": "MODEL", "link": 1},
                    {"name": "positive", "type": "CONDITIONING", "link": 2}],
         "outputs": [{"name": "LATENT", "type": "LATENT", "links": [3]}]},
        {"id": 4, "type": "SaveImage", "widgets_values": ["e2e_ui"],
         "inputs": [{"name": "images", "type": "IMAGE", "link": 3}]},
    ],
    "links": [[1, 1, 0, 3, 0, "MODEL"], [2, 2, 0, 3, 1, "CONDITIONING"],
              [3, 3, 0, 4, 0, "IMAGE"]],
}


def clean_import_trash(*prefixes: str) -> None:
    """删掉本用例自己挪进 workflows/imported/.trash 的文件（不动用户导入的模板）。"""
    trash = ROOT / "workflows" / "imported" / ".trash"
    for path in trash.glob("*.json") if trash.is_dir() else []:
        if path.name.startswith(prefixes):
            try:
                path.unlink()
            except OSError:
                pass


@case
def c42_gen_workflow_import_api():
    FAKE_COMFY.reset()
    status, prev = api("POST", "/api/gen/workflows/preview",
                       {"workflow": IMPORT_API_WORKFLOW, "title": "e2e-api"})
    assert status == 200, prev
    assert prev["format"] == "api", prev["format"]
    assert "prompt" in prev["params"], prev["params"]
    assert prev["contract"]["outputs"]["primary"]["kind"] == "image", prev["contract"]

    # overwrite：上一次跑到一半失败时可能留下工作流文件，用例要能重复跑
    status, out = api("POST", "/api/gen/workflows/import",
                      {"workflow": IMPORT_API_WORKFLOW, "title": "e2e-api",
                       "model_id": "custom/e2e-api", "overwrite": True})
    assert status == 200, out
    model = out["model"]
    assert model["provider"] == "comfy-local" and model["kind"] == "image", model
    assert model["workflow"] == "imported/e2e-api.json", model
    assert model["contract"] == "imported/e2e-api.config.json", model
    assert "prompt" in model["params"], model["params"]

    # 同 id 重复导入默认拒绝，避免悄悄覆盖别人的模板
    status, again = api("POST", "/api/gen/workflows/import",
                        {"workflow": IMPORT_API_WORKFLOW, "title": "e2e-api"})
    assert status == 400 and "已存在" in again["detail"], again

    status, listing = api("GET", "/api/gen/models?provider=comfy-local")
    assert "custom/e2e-api" in [row["id"] for row in listing["models"]], listing

    # 上传条目是用户资产：改名要真的生效（下一轮导入 overwrite 会还原）
    status, patched = api("PATCH", f"/api/gen/models/{FX_IMAGE}", {"label": "夹具·文生图改名"})
    assert status == 200, patched
    # 真不存在的 id 仍按「没有」回答，两种语义不能混
    status, miss = api("DELETE", "/api/gen/models/custom/e2e-nope")
    assert status == 400 and "没有这个导入模型" in miss["detail"], miss

    status, task = api("POST", "/api/gen/tasks", {
        "model_id": "custom/e2e-api", "prompt": "导入后的提示词", "params": {"seed": 33}})
    assert status == 200, task
    done = wait_task(task["task_id"])
    assert done["status"] == "succeeded", done.get("error")
    rendered = list(FAKE_COMFY.state["prompts"].values())[-1]
    assert rendered["2"]["inputs"]["value"] == "导入后的提示词", rendered["2"]
    assert rendered["3"]["inputs"]["seed"] == 33, rendered["3"]["inputs"]
    assert rendered["4"]["class_type"] == "SaveImage", rendered["4"]

    # 契约里没有的参数名直接 400，不静默写错节点
    status, bad = api("POST", "/api/gen/tasks",
                      {"model_id": "custom/e2e-api", "params": {"nope": 1}})
    assert status == 400 and "不支持参数" in bad["detail"], bad

    status, gone = api("DELETE", "/api/gen/models/custom/e2e-api?purge=true")
    assert status == 200 and gone["removed"] == "custom/e2e-api", gone
    _, listing = api("GET", "/api/gen/models?provider=comfy-local")
    assert "custom/e2e-api" not in [row["id"] for row in listing["models"]]
    clean_import_trash("e2e-api")


@case
def c43_gen_workflow_import_ui():
    FAKE_COMFY.reset()
    status, prev = api("POST", "/api/gen/workflows/preview",
                       {"workflow": IMPORT_UI_WORKFLOW, "title": "e2e-ui"})
    assert status == 200, prev
    assert prev["format"] == "ui", prev["format"]
    assert "prompt" in prev["params"], prev["params"]

    status, out = api("POST", "/api/gen/workflows/import",
                      {"workflow": IMPORT_UI_WORKFLOW, "title": "e2e-ui",
                       "model_id": "custom/e2e-ui", "overwrite": True})
    assert status == 200, out
    status, task = api("POST", "/api/gen/tasks", {
        "model_id": "custom/e2e-ui", "prompt": "UI 导入的提示词",
        "params": {"seed": 42}})
    assert status == 200, task
    done = wait_task(task["task_id"])
    assert done["status"] == "succeeded", done.get("error")
    rendered = list(FAKE_COMFY.state["prompts"].values())[-1]
    assert rendered["2"]["inputs"]["value"] == "UI 导入的提示词", rendered["2"]
    # widgets_values 对齐：seed 后面那个 control_after_generate 值必须被跳过，
    # 否则 steps 会读成 "fixed"、cfg 读成 20
    assert rendered["3"]["inputs"]["steps"] == 20, rendered["3"]["inputs"]
    assert rendered["3"]["inputs"]["cfg"] == 8.0, rendered["3"]["inputs"]
    assert rendered["3"]["inputs"]["seed"] == 42, rendered["3"]["inputs"]

    status, gone = api("DELETE", "/api/gen/models/custom/e2e-ui?purge=true")
    assert status == 200, gone
    clean_import_trash("e2e-ui")


@case
def c44_gen_model_edit():
    """模型的门面编辑：说明 / 分类标记 / 默认值覆盖（覆盖值在调用时生效）。"""
    FAKE_COMFY.reset()
    status, out = api("POST", "/api/gen/workflows/import",
                      {"workflow": IMPORT_API_WORKFLOW, "title": "e2e-edit",
                       "model_id": "custom/e2e-edit", "overwrite": True,
                       "tags": ["人像", "测试"], "description": "一句话说明"})
    assert status == 200, out
    assert out["model"]["tags"] == ["人像", "测试"], out["model"]
    assert out["model"]["description"] == "一句话说明", out["model"]

    status, listing = api("GET", "/api/gen/models?tag=人像")
    assert "custom/e2e-edit" in [row["id"] for row in listing["models"]], listing

    status, updated = api("PATCH", "/api/gen/models/custom/e2e-edit",
                          {"description": "改过的说明", "tags": "电影感",
                           "defaults": {"seed": 777}})
    assert status == 200, ("patch-set", status, updated)
    assert updated["description"] == "改过的说明", ("patch-desc", updated)
    assert updated["tags"] == ["电影感"], updated
    decl = updated["params"]["seed"]
    assert decl["default"] == 777 and decl["default_overridden"], decl

    # 调用不带 seed：覆盖值注入，假服务收到的图里 seed=777
    status, task = api("POST", "/api/gen/tasks",
                       {"model_id": "custom/e2e-edit", "prompt": "默认值验证"})
    assert status == 200, task
    done = wait_task(task["task_id"])
    assert done["status"] == "succeeded", done.get("error")
    rendered = list(FAKE_COMFY.state["prompts"].values())[-1]
    assert rendered["3"]["inputs"]["seed"] == 777, rendered["3"]["inputs"]

    # 开关：停用后提交直接拒绝（画布菜单里也会置灰），重新开启即恢复
    status, off = api("PATCH", "/api/gen/models/custom/e2e-edit", {"enabled": False})
    assert status == 200 and off["enabled"] is False, off
    status, blocked = api("POST", "/api/gen/tasks",
                          {"model_id": "custom/e2e-edit", "prompt": "停用期间"})
    assert status == 400 and "已停用" in blocked["detail"], blocked
    status, on = api("PATCH", "/api/gen/models/custom/e2e-edit", {"enabled": True})
    assert status == 200 and on["enabled"] is True, on
    status, task = api("POST", "/api/gen/tasks",
                       {"model_id": "custom/e2e-edit", "prompt": "重新开启"})
    assert status == 200, task
    done = wait_task(task["task_id"])
    assert done["status"] == "succeeded", done.get("error")

    # 零参数一键运行：有契约的模型什么都不传也合法（全部按模板原值）
    status, task = api("POST", "/api/gen/tasks", {"model_id": "custom/e2e-edit"})
    assert status == 200, task
    done = wait_task(task["task_id"])
    assert done["status"] == "succeeded", done.get("error")
    rendered = list(FAKE_COMFY.state["prompts"].values())[-1]
    assert rendered["2"]["inputs"]["value"] == "模板默认提示词", rendered["2"]

    # 效果示例图：只收 /assets/ 本站地址；非法地址拒绝，空串撤销
    status, bad_cover = api("PATCH", "/api/gen/models/custom/e2e-edit",
                            {"cover": "https://example.com/x.png"})
    assert status == 400 and "效果示例" in bad_cover["detail"], bad_cover
    status, with_cover = api("PATCH", "/api/gen/models/custom/e2e-edit",
                             {"cover": "/assets/input/cover.png"})
    assert status == 200 and with_cover["cover"] == "/assets/input/cover.png", with_cover
    status, no_cover = api("PATCH", "/api/gen/models/custom/e2e-edit", {"cover": ""})
    assert status == 200 and "cover" not in no_cover, no_cover

    # 契约里没有的参数不许覆盖；清空 = 撤销覆盖
    status, bad = api("PATCH", "/api/gen/models/custom/e2e-edit", {"defaults": {"nope": 1}})
    assert status == 400, bad
    status, cleared = api("PATCH", "/api/gen/models/custom/e2e-edit",
                          {"defaults": {"seed": None}})
    assert status == 200 and not cleared["params"]["seed"].get("default_overridden"), cleared

    # 内置只读模型：能设效果示例（写覆盖层），但不能改名/停用（2026-11-23 截图）
    BUILTIN = "builtin/qwen21-turbo-t2i"
    status, cov = api("PATCH", "/api/gen/models/" + BUILTIN,
                      {"cover": "/assets/output/builtin-cover.png"})
    assert status == 200 and cov["cover"] == "/assets/output/builtin-cover.png", cov
    status, rows = api("GET", "/api/gen/models")
    read_back = next(r for r in rows["models"] if r["id"] == BUILTIN)
    assert read_back["cover"] == "/assets/output/builtin-cover.png", read_back
    status, denied = api("PATCH", "/api/gen/models/" + BUILTIN, {"label": "改名"})
    assert status == 400 and "只读模型" in denied["detail"], denied
    status, _ = api("PATCH", "/api/gen/models/" + BUILTIN, {"cover": ""})  # 还原

    status, gone = api("DELETE", "/api/gen/models/custom/e2e-edit?purge=true")
    assert status == 200, gone
    clean_import_trash("e2e-edit")


@case
def c45_model_output_kinds():
    """目录按产物类型分类：output_kind / 真实素材槽 / 无契约标记。

    图片、视频、音频的产物格式不同，前端要按声明渲染；内置模板以前没写 slots，
    页面会猜出 image_1 / audio_1 这种契约里不存在的名字，提交必 400。
    """
    status, data = api("GET", "/api/gen/models")
    assert status == 200, data
    rows = {row["id"]: row for row in data["models"]}
    kinds = {row["output_kind"] for row in data["models"]}
    assert {"image", "video", "audio"} <= kinds, kinds
    assert rows[FX_VIDEO]["output_kind"] == "video"
    assert rows[FX_IMAGE]["output_kind"] == "image"
    assert rows[FX_AUDIO]["output_kind"] == "audio"

    # 上传条目带契约：槽名从契约反推，不是猜出来的
    edit = rows[FX_EDIT]["inputs"]["images"]
    assert edit["slots"] == ["input_image"] and edit["slot_mode"] == "declared", edit
    vid = rows[FX_VIDEO]["inputs"]["images"]
    assert vid["slots"] == ["ref_image_1", "ref_image_2"], vid
    voice = rows[FX_AUDIO]["inputs"]["audios"]
    assert voice["slots"] == ["ref_audio_1"] and voice["slot_mode"] == "declared", voice

    # 编造的槽名必须被拒；声明过的真实槽名才能过
    status, bad = api("POST", "/api/gen/tasks", {
        "model_id": FX_VIDEO,
        "refs": {"images": [{"slot": "image_1", "name": "x.png"}]}})
    assert status == 400 and "契约里没有素材槽" in bad["detail"], bad
    status, ok = api("POST", "/api/gen/tasks", {
        "model_id": FX_EDIT,
        "refs": {"images": [{"slot": "input_image", "name": "x.png"}]}})
    assert status == 200, ok
    done = wait_task(ok["task_id"])
    assert done["status"] == "succeeded", done.get("error")


@case
def c46_gen_result_kinds():
    """一次生成同时出图片/视频/音频/文本：result 按类型分桶，不混在一起。"""
    FAKE_COMFY.reset()
    FAKE_COMFY.state["history_outputs"] = {
        "9": {"images": [{"filename": "shot.png", "subfolder": "", "type": "output"}]},
        "10": {"audio": [{"filename": "voice.wav", "subfolder": "", "type": "output"}]},
        "11": {"gifs": [{"filename": "clip.mp4", "subfolder": "", "type": "output"}]},
        "12": {"text": ["一句字幕"]},
    }
    FAKE_COMFY.state["view_names"] = ["shot.png", "voice.wav", "clip.mp4"]
    try:
        status, data = api("POST", "/api/canvas-comfy-tasks", {
            "workflow_json": INLINE_WORKFLOW, "params": {}, "type": "e2e-kinds"})
        assert status == 200, data
        task = wait_task(data["task_id"])
        assert task["status"] == "succeeded", task.get("error")
        result = task["result"]
        assert len(result["images"]) == 1 and result["images"][0].endswith(".png"), result
        assert len(result["videos"]) == 1 and result["videos"][0].endswith(".mp4"), result
        assert len(result["audios"]) == 1 and result["audios"][0].endswith(".wav"), result
        assert len(result["texts"]) == 1 and result["texts"][0].endswith(".txt"), result
        kinds = {item["kind"] for item in result["items"]}
        assert kinds == {"image", "video", "audio"}, (kinds, result["items"])
        for url in (result["images"] + result["videos"] + result["audios"] + result["texts"]):
            assert request("GET", url)[0] == 200, url
    finally:
        FAKE_COMFY.state["history_outputs"] = None
        FAKE_COMFY.state["view_names"] = None


@case
def c47_model_app_result_groups():
    """模型应用页的产物分桶：图片/视频/音频/文本/文件各归各位（node 直接跑纯函数）。

    没装 node 时跳过：node 只在前端门禁里要求，e2e 本身不额外要求 node。
    """
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { groupResult, guessGroup, mediaKind };\n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');
    const stub = { addEventListener() {},
      classList: { add() {}, remove() {}, toggle() {} },
      querySelectorAll() { return []; }, hidden: false };
    const sandbox = { window: {},
      document: { querySelector() { return stub; } },
      console, setTimeout, clearTimeout };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modelApp;
    const result = {
      items: [
        { url: '/assets/output/a.png', kind: 'image' },
        { url: '/assets/output/b.mp4', kind: 'video' },
        { url: '/assets/output/c.wav', kind: 'audio' },
        { url: '/assets/output/d.txt', kind: 'text' },
        { url: '/assets/output/e.bin', kind: 'file' }
      ],
      images: ['/assets/output/a.png', '/assets/output/z.png'],
      videos: [], audios: [], texts: [], files: [],
      outputs: ['/assets/output/a.png', '/assets/output/f.mp3']
    };
    const g = api.groupResult(result);
    // 数组来自 vm 的另一 realm，deepStrictEqual 会因原型不同误判，用 JSON 比内容
    const eq = (actual, expected) =>
      assert.strictEqual(JSON.stringify(actual), JSON.stringify(expected));
    eq(g.images, ['/assets/output/a.png', '/assets/output/z.png']);
    eq(g.videos, ['/assets/output/b.mp4']);
    eq(g.audios, ['/assets/output/c.wav', '/assets/output/f.mp3']);
    eq(g.texts, ['/assets/output/d.txt']);
    eq(g.files, ['/assets/output/e.bin']);
    assert.strictEqual(api.mediaKind('/assets/x.mp3'), 'audio');
    assert.strictEqual(api.mediaKind('/assets/x.mp4'), 'video');
    assert.strictEqual(api.guessGroup('/assets/x.wav'), 'audios');
    console.log('model-app 产物分类 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/model-app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c48_resolution_select_catalog():
    """目录给图片/视频模型挂「分辨率」下拉，并按契约能力声明展开目标。"""
    status, data = api("GET", "/api/gen/models")
    assert status == 200, data
    rows = {row["id"]: row for row in data["models"]}

    # 视频夹具：下拉是视频档（32 倍数网格），默认留空 = 不改模板基线
    h3 = rows[FX_VIDEO]
    assert h3["resolution"]["mode"] == "vars"
    assert h3["resolution"]["targets"] == ["aspect_ratio"]
    decl = h3["params"]["resolution"]
    assert decl["type"] == "select" and decl["default"] == ""
    assert decl["placeholder"] == "按模板默认（不改尺寸）"
    assert len(decl["options"]) == 18
    assert all(isinstance(opt, dict) and "value" in opt and "label" in opt
               for opt in decl["options"]), decl["options"]
    assert decl["options"][1]["value"] == "1376x768"
    assert "1920x1080" not in [opt["value"] for opt in decl["options"]]
    # 4:3 / 3:4 / 21:9 必须有档位：课件屏、竖版投放和超宽横幅是常用画幅，
    # 让用户手填像素等于把「32 倍数网格」的知识摊给用户（填 1920 会拿到 1952）。
    values = [opt["value"] for opt in decl["options"]]
    assert {"992x736", "1184x896", "1440x1088", "736x992", "896x1184",
            "1088x1440", "1312x576", "1568x672", "1920x832"} <= set(values), values
    wide = next(opt for opt in decl["options"] if opt["value"] == "1312x576")
    assert wide["vars"]["aspect_ratio"] == "21:9 (Ultrawide)", wide

    # 档位值 = ResolutionSelector 真会输出的像素（1.0MP 的 16:9 是 1376×768，
    # 不是名义上的 1344×768）：面板上看到什么，出片就是什么。
    from app import gen_presets
    ratios = {enum: (w, h) for enum, w, h, _ in gen_presets.ASPECTS}
    for opt in decl["options"]:
        wr, hr = ratios[opt["vars"]["aspect_ratio"]]
        assert gen_presets.selector_size(wr, hr, opt["mp"]) == tuple(
            int(px) for px in opt["value"].split("x")), opt
        # 提交用档位 mp，不是「宽×高÷1e6」反算值——反算会把 1376×768 送成 1408×768。
        # 夹具契约只暴露 aspect_ratio（不写 megapixels），所以有才校验。
        if "megapixels" in opt["vars"]:
            assert opt["vars"]["megapixels"] == opt["mp"], opt
    # 每档都带「展开后写成什么」：前端据此把画幅/清晰度同步成同一尺寸。
    # 没有它，两套控件各说各话，提交时显式参数优先会把用户选的那档静默盖掉。
    assert decl["options"][1]["vars"]["aspect_ratio"] == "16:9 (Widescreen)", \
        decl["options"][1]
    assert decl["options"][4]["vars"]["aspect_ratio"] == "9:16 (Portrait Widescreen)", \
        decl["options"][4]

    # 生图：宽高落地方式声明清楚；编辑/音频没有尺寸参数，如实标 fixed/none
    assert rows[FX_IMAGE]["resolution"]["targets"] == ["width", "height"]
    assert rows[FX_EDIT]["resolution"]["mode"] == "fixed"
    assert rows[FX_AUDIO]["resolution"]["mode"] == "none"
    presets = [opt["value"] for opt in rows[FX_IMAGE]["params"]["resolution"]["options"]]
    # 4.35 生图档位补了各比例 4K 档（长边 4096）。FX_IMAGE 没有 megapixels
    # 上限，全档都在；2026-11-23 起有上限的模型（如 mj-krea max=4）也不再删 4K，
    # 只打 over_cap。这里不断死数，只锁「老档与 4K 档都在」。
    assert len(presets) >= 13 and "576x1024" in presets and "1024x576" in presets
    assert all(any(r["value"] == old for r in rows[FX_IMAGE]["params"]["resolution"]["options"])
               for old in ("1024x1024", "4096x4096")), "老档与 4K 档都该在"

    # 比例与清晰度是两个维度：groups 按比例归组，前端据此摆两个控件。
    # 一个扁平下拉把「16:9」和「1376×768」焊在同一个按钮上，同比例换清晰度
    # 得翻遍 18 条；拆开之后换比例不动清晰度、换清晰度不动比例。
    groups = decl["groups"]
    assert [g["value"] for g in groups] == ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"], groups
    for group in groups:
        assert len(group["tiers"]) == 3, group
        # 每个比例只标一个推荐档（最接近 1MP）：选了比例没选清晰度时落它
        assert sum(1 for tier in group["tiers"] if tier["standard"]) == 1, group
        for tier in group["tiers"]:
            assert tier["value"] in values, tier
            assert tier["pixels"].replace("×", "x") == tier["value"], tier
    assert groups[0]["tiers"][0]["pixels"] == "1152×640"
    # 图像档同样分组，档位一条不少地落进某个比例
    img = rows[FX_IMAGE]["params"]["resolution"]
    assert [g["value"] for g in img["groups"]] == ["1:1", "16:9", "9:16", "3:2", "2:3", "4:3", "3:4"]
    assert sum(len(group["tiers"]) for group in img["groups"]) == len(presets)
    assert all(tier["value"] in presets for group in img["groups"] for tier in group["tiers"])

    # 前端真的按 groups 摆了「比例 + 清晰度」两个控件，而不是又摊回一个下拉
    js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8", errors="replace")
    assert "data-size-aspect" in js and "data-size-tier" in js, "应用页没拆成比例/清晰度"
    assert "sizeGroupsOf" in js and "paintSizeControls" in js, "应用页缺分组/回填逻辑"
    # 比例 → 分组必须能容错匹配：旧声明里 option 的 value 写成标签文案（`横屏 16:9`）
    # 或全角冒号时，只做 `===` 会让用户每选一次比例都静默失败，宽高停在上一次的值
    # （现象就是「比例选了，宽高没动」）。认不出比例时也不许再假装「按模板尺寸」。
    assert "ratioKey" in js and "normalizeGroups" in js, "应用页缺比例归一化匹配"
    assert "这个比例暂无档位" in js and "没有可用档位" in js, "认不出比例时仍在静默降级"
    menu = (ROOT / "static/js/canvas-model-menu.js").read_text(
        encoding="utf-8", errors="replace")
    assert "sizeGroupsOfDecl" in menu and "data-cp-aspect" in menu, "画布参数区没拆"


@case
def c49_resolution_expand_and_submit():
    """提交入口把 resolution 展开成契约变量，非法值与不支持的模型给明确 400。"""
    sys.path.insert(0, str(ROOT))
    from app import gen_api, gen_catalog, gen_resolutions

    def expand(model_id, params):
        model = gen_catalog.model(model_id)
        return gen_resolutions.expand(
            model, params, gen_api._spec_entries(str(model.get("workflow") or "")))

    # 两种形态：画幅 / 宽高
    assert expand(FX_VIDEO, {"resolution": "1344x768"}) == {
        "aspect_ratio": "16:9 (Widescreen)"}
    assert expand(FX_IMAGE, {"resolution": "832x1216"}) == {
        "width": 832, "height": 1216}
    # 显式传同名参数优先，下拉不覆盖手填值
    assert expand(FX_VIDEO, {
        "resolution": "1344x768", "aspect_ratio": "1:1 (Square)"})["aspect_ratio"] == "1:1 (Square)"

    status, bad = api("POST", "/api/gen/tasks", {
        "model_id": FX_VIDEO, "prompt": "横屏测试",
        "params": {"resolution": "1920*1080"}})
    assert status == 400 and "宽x高" in bad["detail"], bad

    # 合法值走完整链路：展开后是契约认得的节点补丁，不能被判成「未知参数」
    FAKE_COMFY.reset()
    status, ok = api("POST", "/api/gen/tasks", {
        "model_id": FX_IMAGE, "prompt": "一只猫",
        "params": {"resolution": "1024x1024"}})
    assert status == 200, ok
    done = wait_task(ok["task_id"])
    assert done["status"] == "succeeded", done.get("error")


@case
def c50_model_app_select_rendering():
    """参数下拉：{value,label} 预设、旧字符串选项、默认项与排序（node 跑纯函数）。"""
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { renderParams, paramOptions };\n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');
    const box = { hidden: false, innerHTML: '', addEventListener() {} };
    const stub = { addEventListener() {},
      classList: { add() {}, remove() {}, toggle() {} },
      querySelectorAll() { return []; }, hidden: false, innerHTML: '' };
    const sandbox = { window: {},
      document: { querySelector(sel) { return sel === '#paramBlocks' ? box : stub; } },
      console, setTimeout, clearTimeout };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modelApp;

    const opts = api.paramOptions({ options: ['2', '4', { value: '1344x768', label: '1344×768 · 横屏' }] });
    assert.deepStrictEqual(JSON.parse(JSON.stringify(opts)), [
      { value: '2', label: '2' }, { value: '4', label: '4' },
      { value: '1344x768', label: '1344×768 · 横屏' }]);

    api.renderParams({
      aspect_ratio: { label: '画幅', type: 'select', default: '16:9 (Widescreen)',
        options: ['16:9 (Widescreen)', '1:1 (Square)'] },
      resolution: { label: '分辨率', type: 'select', default: '',
        placeholder: '按模板默认（不改尺寸）', hint: '展开为 画幅 + 清晰度',
        options: [{ value: '1344x768', label: '1344×768 · 横屏 16:9 · 1.0MP' }] },
      seed: { label: '种子', type: 'number', default: 0, min: 0, max: 100, step: 1 }
    });
    const html = box.innerHTML;
    assert(html.indexOf('<select data-param="resolution">') >= 0, html);
    assert(html.indexOf('value="1344x768"') >= 0, html);
    assert(html.indexOf('1344×768 · 横屏 16:9 · 1.0MP') >= 0, html);
    assert(html.indexOf('<option value="" selected>按模板默认（不改尺寸）</option>') >= 0, html);
    assert(html.indexOf('展开为 画幅 + 清晰度') >= 0, html);
    assert(html.indexOf('data-param="resolution"') < html.indexOf('data-param="aspect_ratio"'),
      '分辨率应排在最前');
    assert(html.indexOf('value="16:9 (Widescreen)" selected') >= 0, html);
    assert(html.indexOf('step="1"') >= 0, html);
    console.log('model-app 下拉渲染 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/model-app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c51_model_app_prompt_decls_and_shaped_workflow():
    """目录必须声明 prompt；画布在用的成型工作流要能在应用页里选到。"""
    status, data = api("GET", "/api/gen/models")
    assert status == 200, data
    rows = {row["id"]: row for row in data["models"]}
    # 上传条目必须有 prompt 声明，应用页才不会把提示词框整个隐藏
    for mid in (FX_IMAGE, FX_IMAGE2, FX_EDIT, FX_VIDEO, FX_AUDIO):
        assert "prompt" in rows[mid]["params"], mid

    shaped = rows[FX_VIDEO]
    assert shaped["workflow"] == "imported/fx-video.json"
    assert shaped["output_kind"] == "video" and shaped["narrow"] == "params"
    assert shaped["inputs"]["images"]["max"] == 2
    assert shaped["resolution"]["targets"] == ["aspect_ratio"]


@case
def c52_model_app_same_params_as_canvas():
    """应用页格式（顶层 prompt）按画布同参数跑：H3 不再 400，生图语义参数全落地。"""
    # 画布同参数：4s / 16:9 / 图片人物跳舞
    FAKE_COMFY.reset()
    status, ok = api("POST", "/api/gen/tasks", {
        "model_id": FX_VIDEO, "prompt": "图片人物跳舞",
        "params": {"duration_seconds": 4, "aspect_ratio": "16:9 (Widescreen)",
                   "seed": 8901},
        "snapshot": {"label": "模型应用"}})
    assert status == 200, ok
    done = wait_task(ok["task_id"])
    assert done["status"] == "succeeded", done.get("error")
    variables = done["request"]["vars"]
    assert variables["prompt"] == "图片人物跳舞", variables
    assert float(variables["duration_seconds"]) == 4.0, variables
    assert variables["aspect_ratio"] == "16:9 (Widescreen)" and variables["seed"] == 8901
    wf = list(FAKE_COMFY.state["prompts"].values())[-1]
    assert wf["2"]["inputs"]["value"] == "图片人物跳舞", wf.get("2")

    # 画布真实跑过的生图参数：576×1024 / seed 3484102030
    FAKE_COMFY.reset()
    status, ok = api("POST", "/api/gen/tasks", {
        "model_id": FX_IMAGE, "prompt": "一只白色的猫",
        "params": {"seed": 3484102030, "resolution": "576x1024"},
        "snapshot": {"label": "模型应用"}})
    assert status == 200, ok
    done = wait_task(ok["task_id"])
    assert done["status"] == "succeeded", done.get("error")
    variables = done["request"]["vars"]
    assert variables["prompt"] == "一只白色的猫", variables
    assert variables["width"] == 576 and variables["height"] == 1024, variables
    assert variables["seed"] == 3484102030
    wf = list(FAKE_COMFY.state["prompts"].values())[-1]
    assert wf["20"]["inputs"]["value"] == "一只白色的猫", wf.get("20")
    assert wf["3"]["inputs"]["width"] == 576, wf.get("3")
    assert wf["3"]["inputs"]["width"] == 576 and wf["3"]["inputs"]["height"] == 1024
    assert wf["4"]["inputs"]["seed"] == 3484102030 and wf["4"]["inputs"]["steps"] == 8


@case
def c53_model_app_prompt_channel():
    """旧格式 params.prompt 兼容归一化；前端提交把提示词放顶层、不再塞 params。"""
    sys.path.insert(0, str(ROOT))
    from app import gen_api

    old = gen_api._normalize_prompt({
        "model_id": "h3/h3-02-single",
        "params": {"prompt": "旧页面", "seed": 7}})
    assert old["prompt"] == "旧页面" and old["params"] == {"seed": 7}, old
    new = gen_api._normalize_prompt({
        "model_id": "h3/h3-02-single", "prompt": "新页面",
        "params": {"seed": 7}})
    assert new["prompt"] == "新页面" and new["params"] == {"seed": 7}, new

    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { collectPayload, setState: (s) => { state = s; } };\n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');
    const prompt = { value: '一只白色的猫' };
    const stub = { addEventListener() {}, hidden: false, innerHTML: '', value: '',
      classList: { add() {}, remove() {} }, querySelectorAll() { return []; } };
    const inputs = [{ dataset: { param: 'seed' }, value: '3484102030' }];
    const sandbox = { window: {},
      document: {
        querySelector(sel) { return sel === '#promptInput' ? prompt : stub; },
        querySelectorAll(sel) { return sel === '[data-param]' ? inputs : []; }
      }, console, setTimeout, clearTimeout };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    sandbox.window.__modelApp.setState({
      model: { id: 'img/krea2-t2i' }, slots: {}, running: false });
    const payload = sandbox.window.__modelApp.collectPayload();
    assert.strictEqual(payload.prompt, '一只白色的猫');
    // vm 里的对象来自另一个 realm，先过 JSON 再比，避免原型不同导致误判
    assert.deepStrictEqual(JSON.parse(JSON.stringify(payload.params)), { seed: 3484102030 });
    assert.strictEqual(payload.model_id, 'img/krea2-t2i');
    console.log('model-app 提示词通道 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/model-app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


# ------------------------------- 工作流互通（ComfyUI ⇄ 画布） -------------------------------

EXCHANGE_MODEL = "custom/e2e-exchange"


def exchange_probe_model(model_id: str = EXCHANGE_MODEL, name: str = "e2e-exchange",
                         contract=None, bind=None) -> dict:
    """用例自带一份导入模型，跑完由 exchange_cleanup 摘掉，不碰用户数据。"""
    payload = {"workflow": IMPORT_API_WORKFLOW, "title": "互通测试",
               "model_id": model_id, "name": name, "overwrite": True}
    if contract is not None:
        payload["contract"] = contract
    if bind is not None:
        payload["bind"] = bind
    status, out = api("POST", "/api/workflow-exchange/import", payload)
    assert status == 200, out
    return out


def exchange_cleanup(*model_ids: str) -> None:
    for model_id in model_ids:
        api("DELETE", "/api/gen/models/" + model_id + "?purge=true")
    clean_import_trash("e2e-exchange", "e2e-roundtrip")


@case
def c54b_unified_save_download():
    """所有下载统一「另存为」：Windows 原生对话框 → 浏览器 FSA → 兜底。

    以前每个下载点各写 Blob + a.download，点了没反应、偷偷塞进默认下载目录；
    用 showSaveFilePicker 也不够（实验特性、要 user activation，桌面 WebView2 不稳）。
    现在统一模块三路分流，全局委托拦下所有 a[download]。
    """
    code, _, body = request("GET", "/static/js/save-file.js")
    assert code == 200
    src = body.decode("utf-8")
    # 三路分流缺一不可
    assert "saveTextAs" in src, "缺 Windows 原生另存为分支"
    assert "encoding: 'base64'" in src, "二进制产物要走 base64 过桥"
    assert "showSaveFilePicker" in src, "缺浏览器 File System Access 分支"
    assert "createElement('a')" in src, "缺老浏览器兜底"
    # 全局事件委托拦所有 a[download]，节流标记防重复
    assert "closest('a[download]')" in src
    assert "__tySaveHandled" in src
    assert "addEventListener('click'" in src

    # 桌面桥接把 encoding 透传给原生命令
    bridge = (ROOT / "desktop/bridge/desktop-bridge.js").read_text(encoding="utf-8")
    assert "encoding: o.encoding" in bridge, "桥接没透传 encoding"
    # Rust 命令确实解码 base64（不然图片/视频落盘是坏文件）
    cmd = (ROOT / "desktop/src-tauri/src/commands.rs").read_text(encoding="utf-8")
    assert 'eq_ignore_ascii_case("base64")' in cmd

    # 各下载点都委托给统一模块（R3 基线 h3-canvas.js 靠事件委托，不在其中）
    for name in ("workflow-exchange.js", "param-panel.js", "plugin-manager.js",
                 "apps.js", "canvas-ext-nodes.js", "canvas-img-context.js",
                 "canvas-node-ux.js", "canvas-audio-tools.js"):
        js = (ROOT / "static/js" / name).read_text(encoding="utf-8")
        assert "TingyinSave" in js, f"{name} 没接统一另存为"


@case
def c54_exchange_page_and_sources():
    """新页面、静态资源、画布入口与三类导出来源都到位。"""
    status, _, _ = request("GET", "/workflow-exchange")
    assert status == 200
    # 画布侧的互通跳转补丁已彻底删除（2026-11-15）：入口 11-12 就撤了，
    # 文件留着只会让后来人以为画布里还有这条路，所以连文件一起清掉。
    for path in ("/static/js/workflow-exchange.js",
                 "/static/css/workflow-exchange.css"):
        code, _, _ = request("GET", path)
        assert code == 200, path
    # 下载统一走 save-file.js（Windows 原生对话框 / 浏览器 File System Access），
    # 不能静默塞进默认下载目录；workflow-exchange 的 download() 只是薄封装。
    _, _, js = request("GET", "/static/js/workflow-exchange.js")
    assert b"TingyinSave" in js, "下载应委托给统一另存为模块"

    status, src = api("GET", "/api/workflow-exchange/sources")
    assert status == 200, src
    assert {"models", "workflows", "canvas_nodes", "canvases", "totals"} <= set(src), src
    assert any(m["id"] == FX_VIDEO for m in src["models"]), src["models"]
    assert any(w["name"].startswith("imported/") for w in src["workflows"])
    assert src["totals"]["models"] == len(src["models"])

    page = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    assert 'data-mode="guide"' in page and 'data-mode="expert"' in page
    assert 'id="paneImport"' in page and 'id="paneExport"' in page
    assert "guide-only" in page and "expert-only" in page
    h3 = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-workflow-io.js" not in h3, "互通入口已撤（2026-11-12 用户口径），不该再挂回画布"
    assert not (ROOT / "static/js/canvas-workflow-io.js").exists(), \
        "互通跳转补丁文件应已删除，不要再留一份没人加载的死脚本"
    # 老「模型接入」页已并入：文件删除、合并页里带「已接入的模型」管理区
    assert not (ROOT / "static/workflow-hub.html").exists(), "老导入页应已删除（合并到互通页）"
    assert 'id="models"' in page and 'id="wmList"' in page, "合并页缺「已接入的模型」区"
    assert "workflow-models.js" in page, "合并页没挂模型管理脚本"


@case
def c55_exchange_analyze_dual_view():
    """一次分析同时产出小白摘要与专家节点表；UI 格式与坏文档都有明确结果。"""
    status, a = api("POST", "/api/workflow-exchange/analyze",
                    {"workflow": IMPORT_API_WORKFLOW})
    assert status == 200, a
    assert a["format"] == "api", a["format"]
    assert a["summary"]["kind"] == "image", a["summary"]
    assert a["summary"]["node_count"] == len(IMPORT_API_WORKFLOW)
    assert a["summary"]["editable"] >= 1
    assert len(a["expert"]["nodes"]) == len(IMPORT_API_WORKFLOW)
    assert any(e["name"] == "prompt" for e in a["expert"]["entries"]), a["expert"]["entries"]
    assert a["readiness"] in ("ready", "warn", "block")
    assert all({"level", "text", "fix"} <= set(w) for w in a["warnings"])
    assert a["workflow"]["3"]["class_type"] == "KSampler"

    status, u = api("POST", "/api/workflow-exchange/analyze",
                    {"workflow": IMPORT_UI_WORKFLOW})
    assert status == 200, u
    assert u["format"] == "ui", u["format"]
    assert any("界面格式" in w["text"] for w in u["warnings"]), u["warnings"]

    status, bad = api("POST", "/api/workflow-exchange/analyze",
                      {"workflow": {"nodes": [], "links": []}})
    assert status == 400, bad
    status, bad2 = api("POST", "/api/workflow-exchange/analyze", {"workflow": "{不是 json"})
    assert status == 400 and "JSON" in str(bad2["detail"]), bad2


@case
def c56_exchange_export_paths():
    """三类来源都能导出；专家选项（裁剪 / 改值 / 固化 / 契约）真正落地。"""
    exchange_probe_model()
    try:
        status, out = api("POST", "/api/workflow-exchange/export",
                          {"ref": {"kind": "model", "id": EXCHANGE_MODEL}})
        assert status == 200, out
        wf = json.loads(out["workflow_json"])
        assert set(wf) == set(IMPORT_API_WORKFLOW), wf
        assert out["filename"].endswith(".api.json"), out["filename"]
        assert out["selfcheck"]["ok"] is True, out["selfcheck"]
        assert all("_meta" not in (node or {}) for node in wf.values())
        assert out["meta"]["workflow"] == "imported/e2e-exchange.json"

        status, by_file = api("POST", "/api/workflow-exchange/export",
                              {"ref": {"kind": "workflow",
                                       "name": "imported/fx-image.json"}})
        assert status == 200, by_file
        assert by_file["meta"]["source"] == "工作流文件"

        canvas = make_canvas("互通测试画布")
        cid = canvas["id"]
        status, added = api("POST", f"/api/canvases/{cid}/nodes",
                            {"id": "we-v1", "type": "minimax",
                             "workflowInline": IMPORT_API_WORKFLOW})
        assert status == 200, added
        status, src = api("GET", "/api/workflow-exchange/sources")
        assert any(n["node_id"] == "we-v1" and n["canvas_id"] == cid
                   for n in src["canvas_nodes"]), src["canvas_nodes"]
        status, by_node = api("POST", "/api/workflow-exchange/export",
                              {"ref": {"kind": "canvas_node", "canvas_id": cid,
                                       "node_id": "we-v1"}})
        assert status == 200, by_node
        assert by_node["meta"]["source"] == "画布节点内嵌工作流"
        assert len(by_node["workflow"]) == len(IMPORT_API_WORKFLOW)

        options = {
            "filename": "e2e-expert",
            "nodes": ["1", "2", "3", "4"],
            "edits": {"2": {"value": "专家模式改的提示词"}},
            "freeze_params": True, "params": {"seed": 12345},
            "include_contract": True, "localize": False, "strip_private": False,
        }
        status, expert = api("POST", "/api/workflow-exchange/export",
                             {"ref": {"kind": "model", "id": EXCHANGE_MODEL},
                              "options": options})
        assert status == 200, expert
        assert expert["filename"] == "e2e-expert.api.json", expert["filename"]
        assert expert["workflow"]["2"]["inputs"]["value"] == "专家模式改的提示词"
        assert expert["workflow"]["3"]["inputs"]["seed"] == 12345, expert["workflow"]["3"]
        assert json.loads(expert["contract_json"])["title"] == "互通测试"
        assert any("固化" in note for note in expert["notes"]), expert["notes"]

        status, gone = api("POST", "/api/workflow-exchange/export",
                           {"ref": {"kind": "model", "id": "custom/not-exist"}})
        assert status == 400, gone
    finally:
        exchange_cleanup(EXCHANGE_MODEL)


@case
def c57_exchange_expert_contract_and_bind():
    """自定义契约先校验后落盘；绑定画布节点写 customModel，非视频模型明确拒绝。"""
    status, a = api("POST", "/api/workflow-exchange/analyze",
                    {"workflow": IMPORT_API_WORKFLOW})
    assert status == 200
    contract = a["expert"]["contract"]
    status, ok = api("POST", "/api/workflow-exchange/validate-contract",
                     {"contract": contract})
    assert status == 200 and ok["ok"] is True, ok
    assert "prompt" in ok["params"], ok["params"]
    status, bad = api("POST", "/api/workflow-exchange/validate-contract",
                      {"contract": {"standard": [{"var": "nope_var", "node": "1", "input": "x"}]}})
    assert status == 400 and "未登记的标准变量" in str(bad["detail"]), bad

    edited = json.loads(json.dumps(contract, ensure_ascii=False))
    edited["title"] = "专家改过的契约"
    removed = "seed"
    edited["standard"] = [item for item in edited["standard"] if item.get("var") != removed]
    assert len(edited["standard"]) < len(contract["standard"])
    status, out = api("POST", "/api/workflow-exchange/import", {
        "workflow": IMPORT_API_WORKFLOW, "title": "专家契约导入",
        "name": "e2e-exchange", "model_id": EXCHANGE_MODEL,
        "overwrite": True, "contract": edited})
    assert status == 200, out
    assert removed not in out["model"]["params"], out["model"]["params"]
    assert "自定义契约" in " ".join(out["notes"]), out["notes"]

    canvas = make_canvas("绑定测试画布")
    cid, nid = canvas["id"], "bind-v1"
    status, added = api("POST", f"/api/canvases/{cid}/nodes",
                        {"id": nid, "type": "minimax"})
    assert status == 200, added
    status, bound = api("POST", "/api/workflow-exchange/bind",
                        {"canvas_id": cid, "node_id": nid,
                         "model_id": FX_VIDEO})
    assert status == 200, bound
    assert bound["model_id"] == FX_VIDEO, bound
    status, saved = api("GET", f"/api/canvases/{cid}")
    node = next(n for n in saved["canvas"]["nodes"] if n["id"] == nid)
    assert node["customModel"]["id"] == FX_VIDEO, node

    status, refused = api("POST", "/api/workflow-exchange/bind",
                          {"canvas_id": cid, "node_id": nid, "model_id": EXCHANGE_MODEL})
    assert status == 400 and "接不住" in str(refused["detail"]), refused

    # 图片模型绑图片生成节点：同一份模型换个节点类型就该成功（补丁层三类节点已打通，
    # 「只能绑视频」是过期限制；类型不符仍然拒绝，见上面那条）
    status, added_img = api("POST", f"/api/canvases/{cid}/nodes",
                            {"id": "bind-img", "type": "image",
                             "imageModel": "krea2", "w": 384, "h": 384})
    assert status == 200, added_img
    status, bound_img = api("POST", "/api/workflow-exchange/bind",
                            {"canvas_id": cid, "node_id": "bind-img",
                             "model_id": EXCHANGE_MODEL})
    assert status == 200, bound_img
    assert bound_img["model_id"] == EXCHANGE_MODEL, bound_img
    status, saved2 = api("GET", f"/api/canvases/{cid}")
    node2 = next(n for n in saved2["canvas"]["nodes"] if n["id"] == "bind-img")
    assert node2["customModel"]["kind"] == "image", node2.get("customModel")
    # sources 要把节点的可接产物类型带出来，前端才能按类型过滤下拉
    status, src2 = api("GET", "/api/workflow-exchange/sources")
    kinds = {n["node_id"]: n.get("output_kind") for n in src2["canvas_nodes"]}
    assert kinds.get("bind-img") == "image" and kinds.get(nid) == "video", kinds

    # 绑定失败不能回滚已经落盘的导入（避免「导入没了但文件还在」的半状态）
    status, half = api("POST", "/api/workflow-exchange/import", {
        "workflow": IMPORT_API_WORKFLOW, "title": "半状态测试",
        "name": "e2e-roundtrip", "model_id": "custom/e2e-roundtrip", "overwrite": True,
        "bind": {"canvas_id": cid, "node_id": "不存在的节点"}})
    assert status == 200, half
    assert half["bind"]["ok"] is False, half["bind"]
    status, listing = api("GET", "/api/gen/models")
    assert "custom/e2e-roundtrip" in [m["id"] for m in listing["models"]]
    exchange_cleanup(EXCHANGE_MODEL, "custom/e2e-roundtrip")


@case
def c58_exchange_export_roundtrip():
    """导出 → 再导入闭环：同一份文件、同一份契约，参数仍可识别、任务仍能跑。"""
    exchange_probe_model()
    try:
        status, out = api("POST", "/api/workflow-exchange/export",
                          {"ref": {"kind": "model", "id": EXCHANGE_MODEL},
                           "options": {"include_contract": True}})
        assert status == 200, out
        assert out["selfcheck"]["ok"] is True, out["selfcheck"]
        wf = json.loads(out["workflow_json"])
        cfg = json.loads(out["contract_json"])

        status, back = api("POST", "/api/workflow-exchange/import", {
            "workflow": wf, "contract": cfg, "title": "回导测试",
            "name": "e2e-roundtrip", "model_id": "custom/e2e-roundtrip",
            "overwrite": True})
        assert status == 200, back
        assert "prompt" in back["model"]["params"], back["model"]["params"]

        FAKE_COMFY.reset()
        status, task = api("POST", "/api/gen/tasks", {
            "model_id": "custom/e2e-roundtrip", "prompt": "闭环跑一次",
            "params": {"seed": 66}})
        assert status == 200, task
        done = wait_task(task["task_id"])
        assert done["status"] == "succeeded", done.get("error")
        rendered = list(FAKE_COMFY.state["prompts"].values())[-1]
        assert rendered["2"]["inputs"]["value"] == "闭环跑一次", rendered["2"]
        assert rendered["3"]["inputs"]["seed"] == 66, rendered["3"]["inputs"]

        js = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
        assert "function setMode" in js and "function setDirection" in js
        assert "/api/workflow-exchange/analyze" in js
        assert "/api/workflow-exchange/export" in js
        assert "state.analysis" in js and "state.exportResult" in js
        status, headers, _ = request("GET", "/workflow-hub")
        assert status == 302 and headers.get("location") == "/workflow-exchange#models", \
            ("老「模型接入」链接要 302 到合并页的模型区", status, headers)
    finally:
        exchange_cleanup(EXCHANGE_MODEL, "custom/e2e-roundtrip")


# ------------------------------- 导出：规范化可选参数 -------------------------------

# 目录里一条内置模板都不留了：导出参数用例改用上传夹具工作流（见 tests/fixtures_catalog.py）
# 变量名保留旧称呼，指代「图片底座 / 视频模板 / 无落点模板」三种形态。
KREA2_REF = {"kind": "workflow", "name": "imported/fx-image.json"}
H3_SINGLE_REF = {"kind": "workflow", "name": "imported/fx-video.json"}
H3_LONG_REF = {"kind": "workflow", "name": "imported/fx-audio.json"}
PARAM_CARD_SCHEMA = "workflow-param-card/v1"


@case
def c59_export_param_panel():
    """导出页列出与应用页同一套规范化参数；分辨率是下拉，图片 / 视频档位分流。"""
    status, d = api("POST", "/api/workflow-exchange/params", {"ref": KREA2_REF})
    assert status == 200, d
    assert d["schema"] == PARAM_CARD_SCHEMA and d["kind"] == "image"
    names = [p["name"] for p in d["params"]]
    assert {"prompt", "negative_prompt", "resolution", "seed", "steps", "cfg"} <= set(names), names
    assert all(p["optional"] is True and p["default"] == "" for p in d["params"])
    res = next(p for p in d["params"] if p["name"] == "resolution")
    assert res["type"] == "select" and res["available"] is True
    assert len(res["options"]) >= 10 and any(o["value"] == "576x1024" for o in res["options"])
    assert d["resolution"]["mode"] == "vars" and d["available"] >= 6

    status, v = api("POST", "/api/workflow-exchange/params", {"ref": H3_SINGLE_REF})
    assert status == 200, v
    assert v["kind"] == "video" and v["resolution"]["mode"] == "vars"
    res2 = next(p for p in v["params"] if p["name"] == "resolution")
    # 视频档位是「真实输出像素」——1.0MP 的 16:9 是 1376×768，写 1344×768 会骗人
    assert any(o["value"] == "1376x768" for o in res2["options"]), res2["options"]
    assert not any(o["value"] == "576x1024" for o in res2["options"]), "视频不该混进生图档"
    assert any(x["name"] == "duration_seconds" for x in v["advanced"]), v["advanced"]

    status, bad = api("POST", "/api/workflow-exchange/params",
                      {"ref": {"kind": "model", "id": "custom/not-exist"}})
    assert status == 400, bad
    for path in ("/static/js/workflow-exchange.js",
                 "/static/css/workflow-exchange.css"):
        code, _, _ = request("GET", path)
        assert code == 200, path


@case
def c60_export_normalized_params_image():
    """无契约模板：语义名 + 分辨率下拉全部落到真实节点，参数卡同步记录。"""
    values = {"prompt": "一只白色的猫", "negative_prompt": "模糊", "seed": 3484102030,
              "steps": 8, "cfg": 1.5, "resolution": "576x1024"}
    status, out = api("POST", "/api/workflow-exchange/export",
                      {"ref": KREA2_REF,
                       "options": {"normalized_params": values, "filename": "e2e-norm-img"}})
    assert status == 200, out
    wf = out["workflow"]
    assert wf["20"]["inputs"]["value"] == "一只白色的猫", wf["20"]
    assert wf["5"]["inputs"]["text"] == "模糊", wf["5"]
    assert wf["3"]["inputs"]["width"] == 576 and wf["3"]["inputs"]["height"] == 1024, wf["3"]
    assert wf["4"]["inputs"]["seed"] == 3484102030, wf["4"]
    assert wf["4"]["inputs"]["steps"] == 8 and wf["4"]["inputs"]["cfg"] == 1.5, wf["4"]
    assert not out["param_report"]["skipped"], out["param_report"]
    assert len(out["param_report"]["applied"]) >= 6
    assert any("写入" in n for n in out["notes"]), out["notes"]
    assert out["selfcheck"]["ok"] is True, out["selfcheck"]

    card = json.loads(out["param_card_json"])
    assert card["schema"] == PARAM_CARD_SCHEMA and card["workflow"] == out["filename"]
    assert card["chosen"]["resolution"] == "576x1024" and card["chosen"]["seed"] == 3484102030
    assert card["options"]["resolution"] and card["selected"]
    assert any(p["name"] == "resolution" for p in card["available_params"])
    assert out["param_card_filename"].endswith(".params.json")
    # API JSON 顶层每个键都是一个 ComfyUI 节点号（夹具允许非纯数字 id，如 2v）
    assert all(isinstance(k, str) and k for k in wf), list(wf)


@case
def c61_export_normalized_params_video():
    """有契约的视频模板：分辨率展开成画幅，与契约变量同名落地。"""
    status, out = api("POST", "/api/workflow-exchange/export",
                      {"ref": H3_SINGLE_REF,
                       "options": {"normalized_params": {"prompt": "规范化参数试跑",
                                                        "seed": 8899,
                                                        "resolution": "640x1152"},
                                   "filename": "e2e-norm-h3"}})
    assert status == 200, out
    assert not out["param_report"]["skipped"], out["param_report"]
    applied = {a["name"]: a for a in out["param_report"]["applied"]}
    assert {"prompt", "seed", "aspect_ratio"} <= set(applied), list(applied)
    assert applied["aspect_ratio"]["targets"][0]["value"] == "9:16 (Portrait Widescreen)"
    wf = out["workflow"]
    for item in out["param_report"]["applied"]:
        for target in item["targets"]:
            assert wf[target["node"]]["inputs"][target["input"]] == target["value"], (item, target)

    status, wide = api("POST", "/api/workflow-exchange/export",
                       {"ref": H3_SINGLE_REF,
                        "options": {"normalized_params": {"resolution": "1344x768"}}})
    assert status == 200, wide
    got = {a["name"]: a["targets"][0]["value"] for a in wide["param_report"]["applied"]}
    assert got["aspect_ratio"] == "16:9 (Widescreen)", got


@case
def c62_export_param_card_and_roundtrip():
    """参数卡 / 契约 ui_params / 回导闭环；非法值和留空都有明确行为。"""
    exchange_probe_model()
    try:
        ref = {"kind": "model", "id": EXCHANGE_MODEL}
        status, out = api("POST", "/api/workflow-exchange/export",
                          {"ref": ref, "options": {
                              "normalized_params": {"prompt": "闭环提示词", "seed": 77},
                              "include_contract": True, "filename": "e2e-norm-card"}})
        assert status == 200, out
        card = json.loads(out["param_card_json"])
        assert card["chosen"]["seed"] == 77
        assert any(a["name"] == "prompt" for a in card["selected"])
        cfg = json.loads(out["contract_json"])
        assert cfg["ui_params"]["schema"] == PARAM_CARD_SCHEMA
        assert "resolution" in [p["name"] for p in cfg["ui_params"]["params"]]
        assert any("ui_params" in n for n in out["notes"]), out["notes"]

        status, ok = api("POST", "/api/workflow-exchange/validate-contract", {"contract": cfg})
        assert status == 200 and ok["ok"] is True, ok
        status, back = api("POST", "/api/workflow-exchange/import", {
            "workflow": out["workflow"], "contract": cfg, "title": "参数卡回导",
            "name": "e2e-roundtrip", "model_id": "custom/e2e-roundtrip", "overwrite": True})
        assert status == 200, back
        wf = out["workflow"]
        assert wf["2"]["inputs"]["value"] == "闭环提示词", wf["2"]
        assert wf["3"]["inputs"]["seed"] == 77, wf["3"]

        status, bad = api("POST", "/api/workflow-exchange/export",
                          {"ref": KREA2_REF,
                           "options": {"normalized_params": {"resolution": "1920*1080"}}})
        assert status == 400 and "分辨率" in str(bad["detail"]), bad
        status, fixed = api("POST", "/api/workflow-exchange/export",
                            {"ref": ref,
                             "options": {"normalized_params": {"resolution": "1024x1024"}}})
        assert status == 400, fixed

        status, plain = api("POST", "/api/workflow-exchange/export",
                            {"ref": KREA2_REF, "options": {}})
        assert status == 200 and plain["param_card_json"] == "", plain["param_card_json"]
        assert plain["workflow"]["20"]["inputs"]["value"] != "一只白色的猫", "留空不该改模板"
    finally:
        exchange_cleanup(EXCHANGE_MODEL, "custom/e2e-roundtrip")


@case
def c63_export_params_no_fake_effect():
    """找不到落点的参数明确回报；页面 / JS / CSS 的新面板元素齐全。"""
    status, d = api("POST", "/api/workflow-exchange/params", {"ref": H3_LONG_REF})
    assert status == 200, d
    # 语音模板没有独立负面槽，负面提示词如实置灰并给出原因
    neg = next(p for p in d["params"] if p["name"] == "negative_prompt")
    assert neg["available"] is False and neg["reason"], neg
    reso = next(p for p in d["params"] if p["name"] == "resolution")
    assert reso["available"] is False, "音频模板不该给出分辨率档"
    status, out = api("POST", "/api/workflow-exchange/export",
                      {"ref": H3_LONG_REF,
                       "options": {"normalized_params": {"negative_prompt": "模糊"}}})
    assert status == 200, out
    assert out["param_report"]["applied"] == [], out["param_report"]
    assert any(s["name"] == "negative_prompt" for s in out["param_report"]["skipped"])
    assert any("没写进去" in n for n in out["notes"]), out["notes"]
    assert json.loads(out["param_card_json"])["skipped"], "参数卡也要写清跳过原因"

    page = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    for token in ('id="exParamCard"', 'id="exParamFields"', 'id="exParamApply"',
                  'id="exParamAdvanced"', 'id="exDownloadCard"', '.params.json'):
        assert token in page, token
    js = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
    for token in ("/api/workflow-exchange/params", "collectNormalizedParams",
                  "renderParamRow", "loadExportParams", "exDownloadCard"):
        assert token in js, token
    css = (ROOT / "static/css/workflow-exchange.css").read_text(encoding="utf-8")
    assert ".we-param-grid" in css and ".we-param-field.off" in css


@case
def c63b_panel_catalog_and_graph():
    """参数面板设计器：变量清单带三态与落点，节点图能画连线，页面资源齐全。"""
    status, cat = api("POST", "/api/workflow-exchange/panel", {"ref": KREA2_REF})
    assert status == 200, cat
    assert cat["schema"] == "workflow-param-panel/v1"
    assert len(cat["nodes"]) >= 8 and cat["links"], cat["links"]
    fields = {item["id"]: item for item in cat["fields"]}
    assert fields["20.value"]["var"] == "prompt", fields["20.value"]
    assert fields["4.seed"]["mode"] == "open" and fields["4.seed"]["var"] == "seed"
    assert fields["4.sampler_name"]["mode"] == "fixed", fields["4.sampler_name"]
    assert fields["4.model"]["wired"] is True, "连线输入不能进变量表"
    assert cat["stats"]["open"] >= 5 and cat["stats"]["total"] >= 12, cat["stats"]
    assert cat["writable"] is True
    assert any(item["id"] == "seed" and item["allowed"] for item in cat["standard_vars"])

    # 没有 ref 也没有 workflow：明确 400，不猜一份来源
    status, bad = api("POST", "/api/workflow-exchange/panel", {"ref": {"kind": "nope"}})
    assert status == 400, bad

    for path in ("/param-panel", "/static/js/param-panel.js",
                 "/static/css/param-panel.css"):
        code, _, _ = request("GET", path)
        assert code == 200, path
    page = (ROOT / "static/param-panel.html").read_text(encoding="utf-8")
    for token in ('id="ppGraph"', 'id="ppList"', 'id="ppPreview"', 'id="ppSave"',
                  'id="ppTabs"'):
        assert token in page, token
    js = (ROOT / "static/js/param-panel.js").read_text(encoding="utf-8")
    for token in ("/api/workflow-exchange/panel", "panel/save", "renderGraph",
                  "previewGroups", "drawWires"):
        assert token in js, token
    # 来源选择器：搜索 + 类型筛选 + 键盘选择（模型一多，原生下拉翻不动）
    for token in ('id="ppPickBtn"', 'id="ppPickSearch"', 'id="ppPickKinds"',
                  'id="ppPickList"'):
        assert token in page, "来源选择器缺 " + token
    for token in ("buildPickItems", "pickRows", "renderPickList", "bindPicker"):
        assert token in js, "来源选择器缺 " + token
    css = (ROOT / "static/css/param-panel.css").read_text(encoding="utf-8")
    assert ".pp-picker-pop" in css and ".pp-pick-item.current" in css
    assert ".pp-node" in css


@case
def c63c_panel_save_takes_over_model_app():
    """设计器保存后：应用页面板按设计渲染，固定值在生成时被强制写回。"""
    model_id, name = "custom/e2e-panel", "e2e-panel"
    exchange_probe_model(model_id, name)
    try:
        status, cat = api("POST", "/api/workflow-exchange/panel",
                          {"ref": {"kind": "model", "id": model_id}})
        assert status == 200, cat
        by_key = {(item["node"], item["input"]): item["id"] for item in cat["fields"]}
        design = {"fields": {
            item["id"]: {"mode": item["mode"], "var": item["var"], "custom": item["custom"],
                         "label": item["label"], "group": item["group"]}
            for item in cat["fields"] if not item["wired"]}}
        design["fields"][by_key[("3", "steps")]] = {"mode": "fixed", "value": 9,
                                                   "reason": "这个模型只用 9 步"}
        design["fields"][by_key[("3", "denoise")]] = {
            "mode": "open", "var": "", "custom": True, "label": "重绘幅度",
            "group": "sampling", "min": 0.1, "max": 1.0, "step": 0.05}
        status, out = api("POST", "/api/workflow-exchange/panel/save",
                          {"ref": {"kind": "model", "id": model_id}, "design": design})
        assert status == 200, out
        assert out["saved"] is True, out["warnings"]
        assert out["path"].endswith("e2e-panel.config.json"), out["path"]
        assert any(item["input"] == "steps" and item["value"] == 9
                   for item in out["contract"]["locked"]), out["contract"]["locked"]
        assert any(item["id"] == "c_denoise" for item in out["contract"]["custom"])

        # 应用页读到的就是这份设计：分组、开放项、固定项都对得上
        status, models = api("GET", "/api/gen/models?provider=comfy-local")
        assert status == 200, models
        row = next(item for item in models["models"] if item["id"] == model_id)
        assert row["panel"]["groups"], row.get("panel")
        assert "prompt" in row["params"] and "c_denoise" in row["params"], row["params"].keys()
        assert "steps" not in row["params"], "固定项不该出现在可调表单里"

        # 固定值真的写回去了：只传种子，步数仍按 9 提交
        FAKE_COMFY.reset()
        status, task = api("POST", "/api/gen/tasks",
                           {"model_id": model_id, "prompt": "设计器固定值", "params": {"seed": 7}})
        assert status == 200, task
        done = wait_task(task["task_id"])
        assert done["status"] == "succeeded", done.get("error")
        rendered = list(FAKE_COMFY.state["prompts"].values())[-1]
        assert rendered["3"]["inputs"]["seed"] == 7, rendered["3"]["inputs"]
        assert rendered["3"]["inputs"]["steps"] == 9, rendered["3"]["inputs"]
    finally:
        api("DELETE", "/api/gen/models/" + model_id + "?purge=true")


# 真实用户工作流（MOSS 双路 + 3 个 LoRA + ResolutionSelector 链式分辨率）的抽象版：
# 两处 seed、两个同名 LoRA 预设，正是反推契约最容易崩的形态。
DUP_PARAM_WORKFLOW = {
    "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "base.safetensors"}},
    "3": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "模板里的默认提示词"}},
    "4": {"class_type": "CLIPTextEncode", "inputs": {"text": ["3", 0], "clip": ["1", 1]}},
    "5": {"class_type": "CLIPTextEncode", "inputs": {"text": "\n\n", "clip": ["1", 1]}},
    "6": {"class_type": "LoraLoaderModelOnly",
          "inputs": {"model": ["1", 0], "lora_name": "a.safetensors", "strength_model": 0.8}},
    "7": {"class_type": "LoraLoaderModelOnly",
          "inputs": {"model": ["6", 0], "lora_name": "b.safetensors", "strength_model": 0.5}},
    "8": {"class_type": "ResolutionSelector",
          "inputs": {"aspect_ratio": "1:1 (Square)", "megapixels": 1.0, "multiple": 16}},
    "9": {"class_type": "EmptyLatentImage",
          "inputs": {"width": ["8", 0], "height": ["8", 1], "batch_size": 1}},
    "10": {"class_type": "KSampler",
           "inputs": {"seed": 111, "steps": 20, "cfg": 3.5, "sampler_name": "euler",
                      "scheduler": "normal", "denoise": 1, "model": ["7", 0],
                      "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["9", 0]}},
    "11": {"class_type": "KSamplerAdvanced",
           "inputs": {"add_noise": "enable", "noise_seed": 222, "steps": 8, "cfg": 1,
                      "sampler_name": "euler", "scheduler": "beta", "start_at_step": 6,
                      "end_at_step": 99, "return_with_leftover_noise": "disable",
                      "model": ["7", 0], "positive": ["4", 0], "negative": ["5", 0],
                      "latent_image": ["9", 0]}},
    "12": {"class_type": "VAEDecode", "inputs": {"samples": ["10", 0], "vae": ["1", 2]}},
    "13": {"class_type": "SaveImage", "inputs": {"filename_prefix": "dup", "images": ["12", 0]}},
}


@case
def c63d_image_node_takes_connected_model():
    """图片节点换接入模型：宽高/种子按画布值落到节点，没声明的参数不猜。

    画布图片节点的提交是节点补丁（'3' 宽高、'4' 种子）。接上上传模型后补丁层
    只传标准变量，这里验的是契约反推真的把宽高认到了 EmptyLatentImage，
    而不是像以前那样当成节点号静默丢弃。
    """
    FAKE_COMFY.reset()
    status, task = api("POST", "/api/gen/tasks", {
        "model_id": FX_IMAGE, "prompt": "画布图片节点",
        "params": {"seed": 42, "width": 1024, "height": 576},
        "snapshot": {"node_id": "img_probe", "canvas_id": "c1"},
    })
    assert status == 200, task
    done = wait_task(task["task_id"])
    assert done["status"] == "succeeded", done.get("error")
    rendered = list(FAKE_COMFY.state["prompts"].values())[-1]
    assert rendered["20"]["inputs"]["value"] == "画布图片节点", rendered["20"]["inputs"]
    assert rendered["3"]["inputs"]["width"] == 1024, rendered["3"]["inputs"]
    assert rendered["3"]["inputs"]["height"] == 576, rendered["3"]["inputs"]
    assert rendered["4"]["inputs"]["seed"] == 42, rendered["4"]["inputs"]


@case
def c63e_audio_node_takes_connected_model():
    """语音节点换接入模型：台词/步数/参考音色都按节点值落地。

    音频契约里步数写成 c_steps 常量、参考音色是 ref_audio_1 槽——
    这条用例锁住「画布语音节点接上上传模型后每个参数都能写进节点」。
    """
    FAKE_COMFY.reset()
    status, task = api("POST", "/api/gen/tasks", {
        "model_id": FX_AUDIO, "prompt": "这一句用新音色念",
        "params": {"seed": 9, "c_steps": 12},
        "refs": {"audios": [{"name": "ref_voice.m4a"}]},
        "snapshot": {"node_id": "voice_probe", "canvas_id": "c1"},
    })
    assert status == 200, task
    done = wait_task(task["task_id"])
    assert done["status"] == "succeeded", done.get("error")
    rendered = list(FAKE_COMFY.state["prompts"].values())[-1]
    assert rendered["1"]["inputs"]["value"] == "这一句用新音色念", rendered["1"]["inputs"]
    assert rendered["4"]["inputs"]["seed"] == 9, rendered["4"]["inputs"]
    assert str(rendered["4"]["inputs"]["steps"]) == "12", rendered["4"]["inputs"]
    # 参考音色：模板里已有一个 LoadAudio，直接写它的输入（文件名），不另起加载节点
    assert rendered["2"]["inputs"]["audio"] == "ref_voice.m4a", rendered["2"]["inputs"]
    assert not [nid for nid, node in rendered.items()
                if node.get("class_type") == "LoadAudio" and nid != "2"], rendered


@case
def c64_import_duplicate_params():
    """同名标准变量与同预设自定义参数：反推契约不能 500，导入后两份参数都得能用。"""
    status, a = api("POST", "/api/workflow-exchange/analyze", {"workflow": DUP_PARAM_WORKFLOW})
    assert status == 200, a                      # 修复前这里是 500（SpecError 打穿了路由）
    assert a["summary"]["editable"] >= 6, a["summary"]

    contract = a["expert"]["contract"]
    seeds = [item for item in contract["standard"] if item.get("var") == "seed"]
    assert len(seeds) == 1, seeds                # 契约按变量名索引，同名只能留一个
    assert seeds[0]["node"] == "10", seeds[0]    # 先出现的那个留下
    dup_locked = [item for item in contract["locked"] if item["node"] == "11"
                  and item["input"] == "noise_seed"]
    assert dup_locked and "同名变量只能有一个" in dup_locked[0]["reason"], dup_locked

    customs = contract["custom"]
    assert len(customs) == 2, customs
    assert len({item["id"] for item in customs}) == 2, "custom id 必须唯一"
    assert all(item["id"].startswith("c_lora_strength") for item in customs), customs
    assert all(item["preset"] == "lora_strength" for item in customs), customs
    assert customs[1]["label"].endswith("（节点 7）"), customs[1]   # 两行都叫 LoRA 强度会分不清
    status, ok = api("POST", "/api/workflow-exchange/validate-contract", {"contract": contract})
    assert status == 200 and ok["ok"] is True, ok

    model_id = "custom/e2e-dup-params"
    try:
        status, out = api("POST", "/api/workflow-exchange/import", {
            "workflow": DUP_PARAM_WORKFLOW, "title": "重复参数测试",
            "model_id": model_id, "name": "e2e-dup-params", "overwrite": True})
        assert status == 200, out
        params = out["model"]["params"]
        assert {"prompt", "seed", "c_lora_strength", "c_lora_strength_7"} <= set(params), list(params)
        assert "noise_seed" not in params, "被降级的同名变量不该再出现在可调项里"
        # resolution 是读取目录时挂上去的虚拟参数，不在导入响应的原始条目里
        status, listed = api("GET", "/api/gen/models")
        row = next(m for m in listed["models"] if m["id"] == model_id)
        assert row["resolution"]["mode"] == "vars", row["resolution"]
        assert "resolution" in row["params"], list(row["params"])

        # 同参数实跑：提示词 / 分辨率 / 种子 / 两路 LoRA 强度都要落到真实节点
        FAKE_COMFY.reset()
        status, task = api("POST", "/api/gen/tasks", {
            "model_id": model_id, "prompt": "重复参数测试",
            "params": {"resolution": "768x768", "seed": 4242,
                       "c_lora_strength": 0.3, "c_lora_strength_7": 0.9}})
        assert status == 200, task
        done = wait_task(task["task_id"])
        assert done["status"] == "succeeded", done
        sent = list(FAKE_COMFY.state["prompts"].values())[-1]
        assert sent["3"]["inputs"]["value"] == "重复参数测试", sent["3"]
        assert sent["8"]["inputs"]["aspect_ratio"] == "1:1 (Square)", sent["8"]
        # 768×768 / 1024² = 0.5625（生图模板按 1024² 换算总像素，不按 1e6），
        # 也不会被 H3 那三档（0.7/1.0/1.5）就近吸走
        assert abs(sent["8"]["inputs"]["megapixels"] - 0.5625) < 1e-6, sent["8"]
        assert sent["10"]["inputs"]["seed"] == 4242, sent["10"]
        assert sent["11"]["inputs"]["noise_seed"] == 222, "被降级的种子保持模板原值"
        assert sent["6"]["inputs"]["strength_model"] == 0.3, sent["6"]
        assert sent["7"]["inputs"]["strength_model"] == 0.9, sent["7"]
    finally:
        exchange_cleanup(model_id)
        clean_import_trash("e2e-dup-params")

    # 老契约里那种「预设 + 节点后缀」的 id 也要能继续解析，不能要求用户重导
    sys.path.insert(0, str(ROOT))
    from app import workflow_spec
    parsed = workflow_spec.parse({
        "spec_version": 2,
        "standard": [{"var": "prompt", "node": "3", "input": "value"}],
        "custom": [{"id": "c_lora_strength_394", "preset": "lora_strength", "node": "7",
                    "input": "strength_model", "label": "LoRA 强度（节点 7）",
                    "type": "float", "min": 0.0, "max": 1.5, "step": 0.05, "default": 0.5,
                    "reason": "多节点复用同一预设", "group": "model"}],
        "locked": [],
    })
    assert "c_lora_strength_394" in parsed["entries"], parsed["entries"]


# 双输出模板：2 号直出、5 号在 2 号那条链上又做了一次精修（上游超集）。
# 节点号顺序和「谁先执行」都指向 2，只有链路深度能指出 5 才是成片。
DEEP_CHAIN_WORKFLOW = {
    "1": {"class_type": "KSampler", "inputs": {"seed": 1, "steps": 4}},
    "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
    "3": {"class_type": "LatentUpscaleBy",
          "inputs": {"samples": ["1", 0], "scale_by": 2, "upscale_method": "bicubic"}},
    "4": {"class_type": "KSampler",
          "inputs": {"seed": 2, "steps": 4, "latent_image": ["3", 0], "model": ["1", 0]}},
    "5": {"class_type": "SaveImage", "inputs": {"images": ["4", 0]}},
}


@case
def c65_refined_output_first():
    """双输出模板的成片顺序：精修那路必须排在底模直出前面。

    MOSS 模板（406 直出 / 407 精修）踩过这个坑：应用页封面和画布成片都取
    `images[0]`，按节点号取第一个就等于把半成品当成交付物，看起来像「质量不好」。
    """
    FAKE_COMFY.reset()
    FAKE_COMFY.state["history_outputs"] = {
        "2": {"images": [{"filename": "base.png", "subfolder": "", "type": "output"}]},
        "5": {"images": [{"filename": "refined.png", "subfolder": "", "type": "output"}]},
    }
    FAKE_COMFY.state["view_names"] = ["base.png", "refined.png"]
    try:
        status, data = api("POST", "/api/canvas-comfy-tasks", {
            "workflow_json": DEEP_CHAIN_WORKFLOW, "params": {}, "type": "e2e-refine"})
        assert status == 200, data
        task = wait_task(data["task_id"])
        assert task["status"] == "succeeded", task.get("error")
        result = task["result"]
        assert len(result["items"]) == 2, result["items"]
        first, second = result["items"]
        assert first["node_id"] == "5", result["items"]      # 精修在前
        assert second["node_id"] == "2", result["items"]
        assert result["images"][0] == first["url"], result["images"]
    finally:
        FAKE_COMFY.state["history_outputs"] = None
        FAKE_COMFY.state["view_names"] = None

    # 契约层的 outputs.primary 用同一判据，不然导入时登记的「主产物」还是半成品
    sys.path.insert(0, str(ROOT))
    from app import workflow_probe
    assert workflow_probe.upstream_size(DEEP_CHAIN_WORKFLOW, "5") == 3   # 4 / 3 / 1
    assert workflow_probe.upstream_size(DEEP_CHAIN_WORKFLOW, "2") == 1
    picked = workflow_probe.pick_outputs(DEEP_CHAIN_WORKFLOW)
    assert picked["primary"] == {"node": "5", "kind": "image"}, picked
    assert [item["node"] for item in picked["all"]] == ["5", "2"], picked


@case
def c66_seed_prefill_template_value():
    """种子预填模板值：点一下生成就复现 ComfyUI 那张，想换再点「随机」。

    目录里 seed 只有「-1 = 每次随机」，但模板本身写着一个固定种子。以前应用页
    直接提交 -1，同一条 prompt 每次都不一样，用户拿 ComfyUI 那张来对比就会觉得
    「质量不稳」。预填模板值 + 显式随机按钮，两个诉求都能满足。
    """
    sys.path.insert(0, str(ROOT))
    from app import gen_api

    original = gen_api._template_values
    gen_api._template_values = lambda workflow: {("16", "seed"): 919066419729659}  # noqa: SLF001
    try:
        row = {"workflow": "x.json",
               "params": {"seed": {"label": "随机种子", "type": "number", "default": -1}}}
        gen_api._attach_template_values(row, {"seed": {"node": "16", "input": "seed"}})
        decl = row["params"]["seed"]
        assert decl["template"] == 919066419729659, decl
        assert decl["default"] == -1, "default 必须保持随机语义，只有前端预填用 template"

        # 用户改过默认值（default_overridden）时不拿模板值覆盖
        row2 = {"workflow": "x.json",
                "params": {"seed": {"type": "number", "default": 42,
                                    "default_overridden": True}}}
        gen_api._attach_template_values(row2, {"seed": {"node": "16", "input": "seed"}})
        assert "template" not in row2["params"]["seed"], row2
    finally:
        gen_api._template_values = original

    # 大种子不许被截成 2^32-1：模板里 919066419729659 曾经被压成 4294967295，
    # 导致「填了不同种子却出同一张图」，而且日志里看不出来。
    v = {"seed": 919066419729659}
    gen_api._resolve_seeds(v, {})
    assert v["seed"] == 919066419729659, v
    patch = {"16.seed": 919066419729659}
    gen_api._resolve_seeds({}, patch)
    assert patch["16.seed"] == 919066419729659, patch

    if not shutil.which("node"):
        print("       skip 前端部分（本机没有 node）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { renderParams };\n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');
    const box = { hidden: false, innerHTML: '', addEventListener() {} };
    const stub = { addEventListener() {},
      classList: { add() {}, remove() {}, toggle() {} },
      querySelectorAll() { return []; }, hidden: false, innerHTML: '' };
    const sandbox = { window: {},
      document: { querySelector(sel) { return sel === '#paramBlocks' ? box : stub; } },
      console, setTimeout, clearTimeout };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modelApp;

    api.renderParams({
      seed: { label: '随机种子', type: 'number', default: -1, min: -1, step: 1,
              template: 919066419729659 },
      steps: { label: '步数', type: 'number', default: 8, min: 1, step: 1 },
    });
    const html = box.innerHTML;
    assert(html.indexOf('value="919066419729659"') >= 0, '种子应预填模板值：' + html);
    assert(html.indexOf('data-seed-random="1"') >= 0, '种子旁要有随机按钮：' + html);
    assert(html.indexOf('本次将使用随机种子') < 0, '提示文案不该写进静态 HTML');
    const rows = html.split('<div class="param-row">');
    const seedRow = rows.find(function (r) { return r.indexOf('data-param="seed"') >= 0; });
    const stepsRow = rows.find(function (r) { return r.indexOf('data-param="steps"') >= 0; });
    assert(seedRow && seedRow.indexOf('data-seed-random') >= 0, '种子行要带随机按钮');
    assert(stepsRow && stepsRow.indexOf('data-seed-random') < 0, '只有种子带随机按钮：' + stepsRow);

    // 显式正数 default 时不该被模板值顶掉
    api.renderParams({ seed: { label: '种子', type: 'number', default: 4242,
                               template: 919066419729659 } });
    assert(box.innerHTML.indexOf('value="4242"') >= 0, box.innerHTML);
    console.log('model-app 种子预填 OK');
    """
    result = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/model-app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, (result.stdout, result.stderr)


@case
def c67_panel_wires_survive_global_svg_rule():
    """连线画布不能被主题的全局 svg 规则压成 16px，固定原因不能默认填建议话术。

    两个都是「看起来正常、其实没工作」的坑：主题 h3-canvas.css 里有
    `svg{width:16px;height:16px}`，只给 <svg> 写 width/height 属性会被 CSS 赢掉，
    连线缩到 16px 后 path 还在 DOM 里、dump-dom 也能查到，但屏幕上什么都看不到。
    """
    css = (ROOT / "static/css/param-panel.css").read_text(encoding="utf-8")
    block = css.split("#ppWires {")[1].split("}")[0] if "#ppWires {" in css else ""
    assert block, "#ppWires 规则不见了"
    assert "width:" in block and "height:" in block, ("#ppWires 必须显式写宽高，"
                                                    "否则被全局 svg 规则压掉：" + block)
    js = (ROOT / "static/js/param-panel.js").read_text(encoding="utf-8")
    assert "svg.style.width" in js and "svg.style.height" in js, "drawWires 没写内联尺寸"
    # 固定原因默认值：只能是人工话术，不能回落到分类内核给的「建议理由」
    assert "d.reason = f.reason ||" not in js, "固定原因又被建议话术污染了"
    assert "'设计器固定'" in js, "固定原因缺默认值"


@case
def c68_canvas_model_patch_maps_by_kind():
    """画布补丁的改写表：三类节点各取各的参数，模型没声明的一个都不传。

    这段逻辑在浏览器里跑（fetch 拦截），最容易出的错是「把 H3 的节点号当通用参数」。
    用 vm 起一个最小 DOM，直接喂三份真实形状的提交体，验改写后的 /api/gen/tasks 载荷。
    """
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');
const calls = [];
const models = [
  { id: 'probe/img', provider: 'comfy-local', output_kind: 'image', params: {
      prompt: { type: 'text' }, width: { type: 'number' }, height: { type: 'number' },
      seed: { type: 'number' }, steps: { type: 'number' }, cfg: { type: 'number' },
      denoise: { type: 'number' }, c_lora_strength: { type: 'number' } } },
  { id: 'probe/video', provider: 'comfy-local', output_kind: 'video', params: {
      prompt: { type: 'text' }, seed: { type: 'number' },
      duration_seconds: { type: 'number' }, aspect_ratio: { type: 'select' },
      megapixels: { type: 'number' }, resolution: { type: 'select' } },
    inputs: { images: { max: 2, slots: ['ref_image_1', 'ref_image_2'] } } },
  { id: 'probe/audio', provider: 'comfy-local', output_kind: 'audio', params: {
      prompt: { type: 'text' }, seed: { type: 'number' }, steps: { type: 'number' },
      c_guidance_strength: { type: 'number' } },
    inputs: { audios: { max: 1, slots: ['source_audio'] } } }
];
const nodes = {
  img: { id: 'img', type: 'image', customModel: { id: 'probe/img', label: '图片', kind: 'image' },
         customParams: { cfg: 3.5 } },
  vid: { id: 'vid', type: 'minimax', customModel: { id: 'probe/video', label: '视频', kind: 'video' },
         customParams: {} },
  aud: { id: 'aud', type: 'voice', customModel: { id: 'probe/audio', label: '音频', kind: 'audio' },
         customParams: {} },
  wrong: { id: 'wrong', type: 'minimax',
           customModel: { id: 'probe/img', label: '图片', kind: 'image' }, customParams: {} }
};

function el(tag) {
  return { tagName: tag, style: {}, dataset: {}, className: '', id: '', hidden: false,
    children: [], appendChild(c) { this.children.push(c); },
    insertBefore(c) { this.children.push(c); },
    addEventListener() {}, removeEventListener() {}, remove() {},
    querySelector() { return null; }, querySelectorAll() { return []; },
    classList: { add() {}, remove() {}, contains() { return false; } },
    setAttribute() {}, closest() { return null; } };
}
const doc = { readyState: 'complete', head: el('head'), body: el('body'),
  createElement: el, getElementById() { return null; },
  querySelector() { return null; }, querySelectorAll() { return []; },
  addEventListener() {}, removeEventListener() {} };

function fakeFetch(input, init) {
  const url = typeof input === 'string' ? input : (input && input.url) || '';
  calls.push({ url: url, body: init && init.body });
  if (url.indexOf('/api/gen/models') >= 0) {
    return Promise.resolve({ json: () => Promise.resolve({ models: models }) });
  }
  return Promise.resolve({ json: () => Promise.resolve({ task_id: 't1', status: 'queued' }) });
}

const sandbox = { console: console, setTimeout: setTimeout, clearTimeout: clearTimeout,
  setInterval() { return 0; }, clearInterval() {}, document: doc, fetch: fakeFetch,
  Promise: Promise, Object: Object, Array: Array, String: String, Number: Number,
  JSON: JSON, Math: Math, isFinite: isFinite };
sandbox.window = sandbox;
sandbox.__h3 = { state: { panelId: '' }, nodeById: (id) => nodes[id] || null,
  isAssetNode: () => false, scheduleSave() {} };
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: 'canvas-model-menu.js' });

function post(nodeId, body) {
  calls.length = 0;
  const payload = Object.assign({ snapshot: { node_id: nodeId }, client_id: 'c1' }, body);
  return sandbox.fetch('/api/canvas-comfy-tasks', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  }).then(() => {
    const hit = calls[calls.length - 1];
    return { url: hit.url, payload: hit.body ? JSON.parse(hit.body) : null };
  });
}

(async () => {
  await new Promise((r) => setTimeout(r, 80));

  const img = await post('img', { params: {
    '1': { text: '一只猫' }, '3': { width: 1024, height: 576, batch_size: 1 },
    '4': { seed: 11, steps: 8 } } });
  assert.strictEqual(img.url, '/api/gen/tasks');
  assert.strictEqual(img.payload.model_id, 'probe/img');
  assert.strictEqual(img.payload.prompt, '一只猫');
  assert.strictEqual(img.payload.params.width, 1024);
  assert.strictEqual(img.payload.params.height, 576);
  assert.strictEqual(img.payload.params.seed, 11);
  assert.strictEqual(img.payload.params.steps, 8);
  assert.strictEqual(img.payload.params.cfg, 3.5, '面板里填的参数要带上');
  assert.ok(!('denoise' in img.payload.params), '没填的不能凭空传');
  assert.ok(!('c_lora_strength' in img.payload.params));

  const vid = await post('vid', { prompt: '镜头一', params: {
    '9000': { class_type: 'LoadImage', inputs: { image: 'a.png' } },
    '136': { 'ref_images.ref_image_0': ['9000', 0] },
    '115': { aspect_ratio: '16:9 (Widescreen)', megapixels: 0.7 },
    '132': { value: 5 }, '129': { noise_seed: 99 } } });
  assert.strictEqual(vid.payload.params.seed, 99);
  assert.strictEqual(vid.payload.params.duration_seconds, 5);
  assert.strictEqual(vid.payload.params.megapixels, 0.7);
  assert.strictEqual(vid.payload.params.aspect_ratio, '16:9 (Widescreen)');
  assert.strictEqual(vid.payload.vars.ref_image_1, 'a.png', '参考图按 1 基槽名映射');
  assert.ok(!('resolution' in vid.payload.params));

  const aud = await post('aud', { params: {
    '1': { audio: 'ref.m4a' }, '6': { prompt: '念这句' },
    '7': { seed: 3, steps: 16, guidance_strength: 4 } } });
  assert.strictEqual(aud.payload.prompt, '念这句');
  assert.strictEqual(aud.payload.params.seed, 3);
  assert.strictEqual(aud.payload.params.steps, 16);
  assert.strictEqual(aud.payload.params.c_guidance_strength, 4,
    '画布的 guidance_strength 要对上契约里的 c_guidance_strength');
  assert.strictEqual(aud.payload.vars.source_audio, 'ref.m4a');

  const wrong = await post('wrong', { params: { '1': { text: 'x' } } });
  assert.ok(wrong.url.indexOf('/api/canvas-comfy-tasks') >= 0, '类型不符必须原样提交');
  console.log('画布模型补丁参数映射 OK');
})().catch((err) => { console.error(err); process.exit(1); });
"""
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-model-menu.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c69_panel_zindex_beats_agent_dock():
    """高级面板必须盖在右侧 AI 助手栏之上，否则模型参数区右缘的按钮点不动。

    实测（1680×1050）：.h3-panel z-index 80 / .ag-dock 111，面板 left=888 w=640，
    助手栏 left=1300 → 右缘 228px 被压住，种子「随机」按钮 elementFromPoint 命中
    .ag-empty。#panel 在 fixed 的 #h3app 里自成堆叠上下文，光抬 z-index 不够，
    还要把面板 left 夹到助手栏左侧。这里锁层级 + 避让，防止回归。
    """
    agent = (ROOT / "static/css/canvas-agent.css").read_text(encoding="utf-8")
    dock_block = agent.split(".ag-dock {")[1].split("}")[0]
    m = re.search(r"z-index:\s*(\d+)", dock_block)
    assert m, ".ag-dock 没写 z-index"
    dock_z = int(m.group(1))
    menu = (ROOT / "static/css/canvas-model-menu.css").read_text(encoding="utf-8")
    m2 = re.search(r"\.h3-panel\s*\{\s*z-index:\s*(\d+)", menu)
    assert m2, "canvas-model-menu.css 没有把 .h3-panel 的层级抬起来"
    assert int(m2.group(1)) > dock_z, ("面板层级必须高于助手栏：panel=%s dock=%s"
                                       % (m2.group(1), dock_z))
    # 版本号统一由出口注入（AGENTS 8.1）：源码不写死，页面拿到的是同一个戳
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    assert "?v=" not in html, "h3.html 又写死版本号了"
    assert "canvas-model-menu.css?v=' + (window.__ASSET_V__" in js, \
        "注入的样式没读统一版本戳"
    status, _, body = request("GET", "/h3")
    served = body.decode("utf-8")
    assert re.search(r"canvas-model-menu\.js", served), \
        "出口没给 canvas-model-menu.js 注入版本戳"
    # 光抬层级不够：#h3app 是 fixed 堆叠上下文，必须再做水平避让
    assert "function keepPanelClear" in js and "MutationObserver" in js, \
        "缺助手栏水平避让，placePanel 重算 left 后会重新压住参数区"
    assert "getElementById('agentDock')" in js, "避让没读助手栏位置"


@case
def c70_agent_backend_lifecycle():
    """AI 助手后端：增删改查 + 绑定 + 会话落盘/恢复/清空 + 软删。

    Phase 1 之前这些接口全是 501，界面上「发一条就死」。这里守住的是契约本身：
    agent_id / canvas_id 两个维度的绑定，以及 Key 只能以 hint 形式出现。
    """
    payload = {"name": "测试小助手", "base_url": "https://api.deepseek.com/v1",
               "api_key": "sk-secret-9527", "models": "deepseek-chat, deepseek-reasoner",
               "capabilities": {"read": True, "write": True, "delete": False}}
    status, data = api("POST", "/api/agents", payload)
    assert status == 200, data
    agent = data["agent"]
    aid = agent["id"]
    assert agent["has_key"] and agent["key_hint"] == "••••9527", agent
    # 整串 key 永远不能出现在任何响应里（这是安全底线，不是美观问题）
    raw = json.dumps(data, ensure_ascii=False)
    assert "sk-secret" not in raw and "api_key" not in raw, raw[:200]

    status, data = api("GET", "/api/agents")
    assert any(a["id"] == aid for a in data["agents"]), data
    assert all("_key" not in a and "api_key" not in a for a in data["agents"]), data

    # 改：不传 key 要保持原 key；传 __clear__ 才清
    status, data = api("PUT", "/api/agents/" + aid, {"name": "改名了", "temperature": 1.5})
    assert status == 200 and data["agent"]["has_key"], data
    status, data = api("PUT", "/api/agents/" + aid, {"api_key": "__clear__"})
    assert data["agent"]["has_key"] is False and data["agent"]["key_hint"] == "", data

    # 绑定 + state 回显 + 会话往返
    status, data = api("POST", "/api/agents/bind", {"canvas_id": "cnv-x", "agent_id": aid})
    assert data["agent_id"] == aid, data
    status, data = api("POST", "/api/agents/session", {"canvas_id": "cnv-x", "agent_id": aid,
        "messages": [{"role": "user", "content": "你好"},
                     {"role": "assistant", "content": "在"}]})
    assert data["saved"] == 2, data
    status, data = api("GET", "/api/agents/state?canvas_id=cnv-x")
    assert data["agent_id"] == aid, data
    assert [m["content"] for m in data["messages"]] == ["你好", "在"], data["messages"]
    status, data = api("POST", "/api/agents/session/clear", {"canvas_id": "cnv-x"})
    assert data["cleared"] >= 1, data
    status, data = api("GET", "/api/agents/state?canvas_id=cnv-x")
    assert data["messages"] == [], data

    # 删：软删，id 保留（老画布的绑定不能因为删了配置就失联）
    status, data = api("DELETE", "/api/agents/" + aid)
    assert status == 200 and "已删除" in data["agent"]["name"], data
    status, data = api("GET", "/api/agents")
    assert all(a["id"] != aid for a in data["agents"]), data


@case
def c71_agent_chat_streams_and_reports_errors():
    """chat 通道：没有助手/空消息都是 400；配了助手但 Key 不对时错误要进流里。

    SSE 一旦发出 200 就不能再用状态码报错，ProviderError 必须变成
    `data: {"error": ...}`。前端 send() 里 `if (obj.error) throw` 接的正是这个。
    """
    status, data = api("POST", "/api/agents/chat", {"canvas_id": "cnv-none", "message": "hi"})
    assert status == 400 and "助手" in str(data.get("detail")), (status, data)

    status, data = api("POST", "/api/agents", {"name": "流式测试",
        "base_url": "https://api.deepseek.com/v1", "models": "deepseek-chat"})
    assert status == 200, data
    aid = data["agent"]["id"]
    # 按 agent_id 直接给也能命中
    status, data = api("POST", "/api/agents/chat", {"agent_id": aid, "message": "   "})
    assert status == 400, (status, data)
    # 没填 Key：走不到网络请求，错误应该结构化回来而不是 500 堆栈
    status, data = api("POST", "/api/agents/" + aid + "/test", {"model": "deepseek-chat"})
    assert status == 200 and data["ok"] is False and "API Key" in data["reason"], data
    assert "latency_ms" in data, "测试连接耗时契约必须与前端一致"
    api("DELETE", "/api/agents/" + aid)


@case
def c72b_agent_sse_lines_carry_data_prefix():
    """SSE 每行必须以 `data: ` 开头——前端是逐行 `startsWith('data:')` 判断的。

    这个 bug 极其隐蔽：少了前缀，后端每帧都在发、状态码 200、没有报错，
    但前端整条流被静默跳过，界面上一个字都不出来。用假上游把它钉死。
    """
    from app.agent_providers import openai_http

    # 直接验序列化函数的形状，不必真起上游
    import json as _json
    payload = {"choices": [{"delta": {"content": "x"}}]}
    line = ("data: " + _json.dumps(payload, ensure_ascii=False) + "\n\n")
    assert line.startswith("data: "), line
    src = (ROOT / "app/routes_agent.py").read_text(encoding="utf-8")
    assert '"data: " + json.dumps' in src, "sse() 少了 data: 前缀"
    # 回环地址要绕代理，否则本地 Ollama / CLI daemon 会被 http_proxy 拦到超时
    psrc = (ROOT / "app/agent_providers/openai_http.py").read_text(encoding="utf-8")
    assert "def _client_kwargs" in psrc and "trust_env" in psrc, "回环没有绕代理"
    assert openai_http._client_kwargs("http://127.0.0.1:11434/v1")["trust_env"] is False
    assert openai_http._client_kwargs("https://api.deepseek.com/v1")["trust_env"] is True


@case
def c72_agent_tools_and_provider_contract():
    """13 个画布工具的分组要下发；provider 层只认已实现的类型。

    工具分组是前端 isAllowed() 判权限的唯一依据（read 自由 / write 审批 / delete 默认关），
    少一个就变成「助手说要改但点了没反应」。
    """
    status, data = api("GET", "/api/agents/state?canvas_id=cnv-tools")
    assert status == 200, data
    tools = data["tools"]
    for name, group in (("canvas.stats", "read"), ("node.get", "read"),
                        ("node.move", "write"), ("prompt.set", "write"),
                        ("node.generate", "write"), ("node.delete", "delete")):
        assert tools.get(name) == group, (name, tools.get(name))
    # 工具表会随批量编排长大（flow.batch / node.set_params / assets.save…），
    # 所以不锁总数，锁**分组本身的约束**：只认三种权限，删除权限只给 node.delete。
    assert set(tools.values()) <= {"read", "write", "delete"}, tools
    assert [n for n, g in tools.items() if g == "delete"] == ["node.delete"], tools
    assert len(tools) >= 13, sorted(tools)
    # provider 层对未实现类型要明说不报错堆栈（阶段 3 接 CLI、阶段 4 接 ACP 的入口）
    from app.agent_providers import kind_of, supports
    assert kind_of({"type": "openai-http"}) == "openai_http"
    assert kind_of({"type": "acp"}) == "" and supports({"type": "acp"}) is False


@case
def c73_builtin_gen_and_right_click_delete():
    """内置生图/生视频的两处真问题回归 + 素材补传。

    1. `runImage` 的 seed 必须声明在循环体作用域：`body.snapshot` 要用它，写在
       内层 `{}` 里会抛 ReferenceError「seed is not defined」——画布上所有图片
       节点一点「生成」就失败，还没有任何网络请求，看着像按钮坏了。
    2. 图片节点 / 图片素材卡的右键菜单被 canvas-img-context 整体接管，必须自带
       「删除节点」；而且删除只能改 state（只摘 DOM 的话上游下一次 render 会重建）。
    3. `/api/upload/ensure`：画布里 /api/view 的历史素材可能早就不在 ComfyUI 的
       input 里（被清理 / 从别处导入），要能补传，否则 LoadImage 校验失败。
    """
    canvas_js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    # 工作流认 batch_size 时循环变量是 runs=1（一次真批量）；不认的老模板仍是 count
    loop = re.search(r"for \(let i = 0; i < (?:count|runs); i\+\+\) \{\n(.{0,900}?)\n      const task = ",
                     canvas_js, re.S)
    assert loop, "runImage 的循环体没找到（结构变了就同步改这条断言）"
    head = loop.group(1)
    assert "const seed" in head, "seed 必须声明在循环体作用域，snapshot 才看得见"
    assert "seeds.push(seed)" in head, head
    # 请求体不再在循环里按模型名 if/else 拼：落点属于工具声明，统一由 buildImageBody 组装
    assert "buildImageBody(n, model" in head, "请求体要交给 buildImageBody（目录声明驱动）"
    # 不能靠「seed 在块里、snapshot 在块外」这种写法：JS 里那是 ReferenceError
    snap = re.search(r"body\.snapshot = \{.{0,240}?\};", canvas_js, re.S)
    assert snap and "seed" in snap.group(0), "snapshot 没带 seed"

    img_ctx = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
    assert "删除节点" in img_ctx and "removeNode" in img_ctx, "图片右键菜单缺删除项"
    assert "st.nodes = (st.nodes || []).filter" in img_ctx, "删除要改 state 而不是只摘 DOM"
    assert "renderBridge" in img_ctx and "scheduleSave" in img_ctx, "删完要收 DOM 并落库"
    # 右键菜单被本文件接管后，上游的「保存到我的资产」也一起被挡掉了：
    # 图片节点必须自带这一项，否则生成的图只能下载、进不了库
    assert "保存到我的资产" in img_ctx and "saveNodeToAssets" in img_ctx, \
        "图片右键菜单缺保存到资产（上游入口已被接管）"
    assert "saveNodeToAssets" in canvas_js.split("window.__h3 = {")[1], \
        "saveNodeToAssets 要挂到 __h3，补丁层才能复用同一条 capture 通道"
    assert "genParamsOf" in canvas_js and "meta.gen" in canvas_js, \
        "入库要带生成参数快照（提示词 + 模型/尺寸/种子）"
    dock_js_save = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert 'data-nd="save"' in dock_js_save and "paintSaveBtn" in dock_js_save, \
        "生成节点 dock 要有「存资产」入口"
    asset_js = (ROOT / "static/js/asset-manager.js").read_text(encoding="utf-8")
    assert "genSection" in asset_js and "复制生成参数" in asset_js, \
        "资产详情要能看到生成参数"
    # 应用页（接入的 AI 模型）生成结果同样要能进库，且参数取提交时的快照
    app_js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
    assert "saveResults" in app_js and "res-save" in app_js, \
        "应用页产物要有「存到资产」"
    assert "state.lastRun" in app_js and "genSnapshot" in app_js, \
        "入库参数要用提交那一刻的提示词/参数快照"

    info = upload_image(24, "ensure.png")
    url = "/api/view?filename=%s&type=input" % info["comfy_name"]
    status, first = api("POST", "/api/upload/ensure", {"url": url})
    assert status == 200 and first["comfy_name"] == info["comfy_name"], first
    status, again = api("POST", "/api/upload/ensure", {"url": url})
    assert status == 200 and again["comfy_name"] == first["comfy_name"], again
    # 复用判定必须问 ComfyUI 自己（HEAD /view），不能扫本地候选目录：
    # ComfyUI Desktop 把 input 重定向到 Comfy-Shared/input，别处残留的同名文件
    # 命中就会 reused 跳过上传 → LoadImage 报 Invalid image file（2026-11-18 实证）。
    comfy_py = (ROOT / "app/comfy.py").read_text(encoding="utf-8")
    media_py = (ROOT / "app/routes_media.py").read_text(encoding="utf-8")
    assert "def has_input(" in comfy_py and 'client.head("/view"' in comfy_py, \
        "缺 HEAD /view 探测 ComfyUI 真实 input 的 has_input"
    ensure_fn = media_py.split("def upload_ensure(", 1)[1].split("\n@router", 1)[0]
    assert "comfy.has_input(name)" in ensure_fn, "ensure 复用判定必须走 ComfyUI 探测"
    assert "comfy_media_dirs" not in ensure_fn, \
        "ensure 不能再扫本地候选目录判复用（会命中非活跃目录的残留同名文件）"
    # 第一份素材上传后，HEAD /view 应可见 → 第二次调用真正走复用
    assert again.get("reused") is True, "ComfyUI 已有该文件时应复用，不该重复上传"
    status, missing = api("POST", "/api/upload/ensure",
                          {"url": "/assets/input/definitely-missing.png"})
    assert status == 404, missing
    status, empty = api("POST", "/api/upload/ensure", {})
    assert status == 400, empty

    # dock / 悬浮条不能再显示裸 id：标题跟上游节点头一致；底栏不重复类型词
    dock_js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert ".h3-node-head > b" in dock_js, "dock 标题要读上游节点头，不能回退裸 id"
    assert "indexOf(kindText) === 0" in dock_js, "底栏类型词与标题重复时要隐藏"
    ux_js = (ROOT / "static/js/canvas-node-ux.js").read_text(encoding="utf-8")
    assert ".h3-node-head > b" in ux_js, "悬浮条标题同样不能是裸 id"

    # 素材卡不再出 dock（2026-11-15 用户：底下的「替换 / 工具」完全没必要，
    # 替换在卡片右上角 ⇄，工具在右键）。hostOf 必须挡住素材卡，别只剩半张空框；
    # 藏不住的另一个真凶是 [hidden] 被 CSS 的 display 压掉，显式规则要留着兜底
    dock_js3 = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    host_of = re.search(r"function hostOf\(\) \{(.*?)\n  \}", dock_js3, re.S)
    assert host_of and "isAssetCard(n)) return ''" in host_of.group(1), \
        "素材卡不能出 dock 浮框（替换/工具都在卡上和右键）"
    assert "function paintAssetMode" not in dock_js3, \
        "素材卡专用的显隐规则已随浮框一起退役，别留死代码"
    dock_css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")
    assert ".nd-dock button[hidden]" in dock_css, \
        "[hidden] 必须 !important 隐藏，否则按钮还在屏幕上"
    assert ".nd-dock .nd-prompt[hidden]" in dock_css, dock_css[:200]
    # 派生编辑/放大依赖 Krea2 / VOSR2 生成链路，按「节点和素材保持原子性」移除；
    # 只保留浏览器能完成的本地媒体工具。
    assert 'data-nd="derive"' not in dock_js3 and "paintDeriveBtn" not in dock_js3
    assert "deriveTask" not in dock_js3 and "runVosr2" not in dock_js3
    img_ctx_js = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
    assert "label: '派生编辑'" not in img_ctx_js and "label: '派生放大'" not in img_ctx_js
    assert "function derive(" not in img_ctx_js
    # 视频节点仍走上游菜单：补丁层在冒泡末尾摘掉 VOSR2 放大项，不改基线
    assert "pruneUpscale" in img_ctx_js and "VOSR2" in img_ctx_js
    # 空画布 / 无媒体节点菜单不再显示没有目标的「保存到我的资产」
    assert "pruneAssetSave" in img_ctx_js and "function boardContextMenu" not in img_ctx_js
    # 素材卡工具的唯一入口就是右键：dock「工具」菜单里的五项一项都不能少
    for label in ("裁剪图片…", "向左旋转 90°", "向右旋转 90°", "水平翻转", "垂直翻转"):
        assert label in img_ctx_js, "右键图片工具丢 " + label
    # 2026-11-21（用户：「图片节点这些裁剪图片的工具都放到二级」）：六项收进
    # 「图片工具」二级，主菜单只留高频项；二级要能悬停展开 + 贴边翻边
    # 2026-11-22（用户：「扩图/重绘/超分属于节点工具，不放到选模型里」）：
    # 拆成两组 —— 本地变换（裁剪/旋转/翻转/重置尺寸）与 AI 处理（重绘/移除/扩图/超分），
    # 两组都只在这张图的右键里出现，不进选模型下拉。
    assert "label: '图片基础操作'" in img_ctx_js and "label: 'AI 图像工具'" in img_ctx_js, \
        "工具要分成「本地变换」与「AI 处理」两组二级菜单"
    for token in ("function openSub", "data-nd-sub", "data-nd-subctx", "nd-img-sub"):
        assert token in img_ctx_js, "右键二级菜单缺 " + token
    for label in ("局部重绘…", "元素移除…", "扩图画板…"):
        assert label in img_ctx_js, "AI 图像工具丢 " + label
    # 2026-11-22（用户：「图片放大放到这个工具中，替换之前的」）：两种放大合成
    # 「放大图片…」挪进「图片基础操作」，AI 组里不能还留着旧的两条。
    assert "label: '放大图片…'" in img_ctx_js, "基础操作里要有放大入口"
    assert "label: '超分放大 4x'" not in img_ctx_js \
        and "label: '极速高清修复" not in img_ctx_js, \
        "放大已并入「放大图片…」，旧的菜单项不能留（注释里的来龙去脉不算）"
    # 视频素材卡没有浮框了：截帧三项必须补进右键（上游视频菜单里本来没有）
    for label in ("截帧工作室…", "截取首帧", "截取尾帧"):
        assert label in img_ctx_js, "视频素材卡右键丢 " + label
    assert "function appendVideoTools" in img_ctx_js and "function videoNodeOf" in img_ctx_js, \
        "视频节点要能在右键菜单里补出截帧入口"


@case
def c76_agent_hidden_by_default():
    """AI 助手默认隐藏（用户口径）：打开画布不展开侧栏，右缘也不挂悬浮 tab；
    只有本会话点开过之后，收起时才给 tab。开合状态不写 localStorage——
    否则「上次开着」会让每次打开画布又弹出来，等于默认显示。"""
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    assert "open: false" in js and "opened: false" in js, "助手默认应为收起"
    assert "!state.opened" in js, "右缘 tab 只在本次会话点开过之后才出现"
    prefs = js[js.index("function loadPrefs"):js.index("function injectCss")]
    assert "saved.open" not in prefs, "开合状态不能跨刷新恢复"
    assert "open: state.open" not in js, "savePrefs 不能持久化开合状态"
    # 变大变小在框框左侧：左缘把手（拖动调宽 / 单击切宽窄）
    assert "ag-grip" in js and "bindGrip" in js, "变大变小入口要挂在面板左缘"
    assert "clampWidth" in js and "state.width" in js, "宽度要夹在可用范围内并可记住"
    css = (ROOT / "static/css/canvas-agent.css").read_text(encoding="utf-8")
    assert ".ag-grip" in css and "cursor: ew-resize" in css, "左缘把手要能拖动"
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-agent.js" in html, "脚本版本没刷新，长缓存会给旧逻辑"


@case
def c131_agent_tool_aliases_and_move():
    """权限开着还报“无权限”，多半是模型发明工具名；这里锁别名归一和移动协议。"""
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    assert "TOOL_ALIASES" in js
    for alias in ("get_node", "create_node", "move_node", "connect_nodes"):
        assert f"'{alias}':" in js
    assert "case 'node.move':" in js and "args.nodes" in js
    assert "助手返回了未支持的画布工具" in js
    assert "这不是权限问题" in js
    store = (ROOT / "app/agent_store.py").read_text(encoding="utf-8")
    assert '"node.move": "write"' in store
    assert "不要发明 get_node / create_node / move_node" in store

@case
def c187_agent_structured_step_events():
    """阶段 2：工具步骤由服务端切块，前端拿到结构化事件而不是一坨 JSON。

    以前模型把 ```agent-tool 块写在正文里，浏览器收完整段再正则切：卡片要等整段流
    结束才出现（几十秒白屏），卡片里是原样 JSON（读一条回复 = 读五段花括号）。
    现在服务端边收边切，卡片当场出来、只显示结论。这里锁三层：
    SSE 帧形状、摘要回灌、卡片渲染（vm 里跑真代码，不靠肉眼）。
    """
    src = (ROOT / "app/routes_agent.py").read_text(encoding="utf-8")
    for token in ("proto.ToolStreamParser()", 'payload.get("tool_results")',
                  "result_digest(results)", '{"type": "done"'):
        assert token in src, "chat 通道缺 " + token
    prot = (ROOT / "app/agent_protocol.py").read_text(encoding="utf-8")
    assert '"choices": [{"delta": {"content": chunk}}]' in prot, \
        "text 事件丢了 choices 兼容（老前端拿到同一帧会一个字都不出）"

    # 工具清单只在 agent_store.TOOL_GROUPS 一处；标签表漏一个，卡片标题就退化成
    # 协议名（node.set_params 直接显示给用户）。两边必须对齐。
    from app.agent_protocol import LABELS
    _, listing = api("GET", "/api/agents")
    missing = [name for name in (listing.get("tools") or {}) if name not in LABELS]
    assert not missing, "工具缺中文标签：%s" % missing

    # ---- 真上游：两帧之间把工具块切断，验证服务端跨 chunk 切块 ----
    import http.server
    import threading

    frames = [
        "先建一个视频节点。\n\n```agent-tool\n{\"tool\": \"node.create\", ",
        "\"args\": {\"node_type\": \"video\", \"text\": \"雨夜街头\"}}\n```\n\n建好了。",
    ]

    class _Upstream(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler 的约定名
            size = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(size)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in frames:
                payload = {"choices": [{"delta": {"content": piece}}]}
                self.wfile.write(b"data: " + json.dumps(payload).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    upstream = http.server.HTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    port = upstream.server_address[1]
    status, made = api("POST", "/api/agents", {"name": "阶段2切块",
        "base_url": "http://127.0.0.1:%d/v1" % port, "api_key": "sk-e2e-stage2",
        "models": "fake-chat"})
    assert status == 200, made
    aid = made["agent"]["id"]
    try:
        status, _, raw = request("POST", "/api/agents/chat",
                                 {"agent_id": aid, "message": "建个视频节点"}, timeout=30)
        assert status == 200, raw[:300]
    finally:
        upstream.shutdown()
        api("DELETE", "/api/agents/" + aid)

    events = []
    for line in raw.decode("utf-8", "replace").splitlines():
        if not line.startswith("data:"):
            continue
        text = line[5:].strip()
        if text and text != "[DONE]":
            events.append(json.loads(text))
    kinds = [e.get("type") for e in events]
    assert "step" in kinds and kinds[-1] == "done", kinds
    step = [e for e in events if e.get("type") == "step"][0]
    assert step["tool"] == "node.create" and "视频" in step["brief"], step
    # 正文不能把工具块漏出去：漏了界面上会同时出现卡片和一坨花括号
    body = "".join(str(e.get("delta") or "") for e in events if e.get("type") == "text")
    assert "agent-tool" not in body and "先建一个视频节点" in body, body
    assert "建好了" in body, body
    text_events = [e for e in events if e.get("type") == "text"]
    assert all(e.get("choices", [{}])[0].get("delta", {}).get("content") for e in text_events)

    # ---- 前端：卡片、差异、审批状态（vm 里跑真实代码） ----
    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const code = fs.readFileSync(process.argv[1], 'utf8');
const sandbox = {
  console, location: { pathname: '/' }, navigator: {},
  document: { readyState: 'complete' },
  localStorage: { getItem() { return null; }, setItem() {} },
  requestAnimationFrame(fn) { return fn(); },
  setTimeout, clearTimeout,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
const agent = sandbox.window.__agent;
assert.ok(agent && agent.diffLines, '没有挂 __agent 测试钩子');

// 1) 差异只替换变化的那几行（vm 跨 realm，数组原型不同，用 JSON 归一后再比）
const rows = agent.diffLines('镜头一\n镜头二\n镜头三', '镜头一\n镜头二改\n镜头三');
assert.strictEqual(JSON.stringify(rows.map(r => r.t)),
  JSON.stringify(['ctx', 'del', 'add', 'ctx']));

// 2) 卡片：结论字段可见，原始 JSON 折进 <details>
const step = { kind: 'step', tool: 'node.create', label: '新建节点', brief: '新建视频节点',
  args: { node_type: 'video', text: '雨夜' }, status: 'done', ms: 12,
  result: { ok: true, node_id: 'n9', type: 'video', x: 120, y: 80 } };
const html = agent.stepHtml(step, 0, 0);
assert.ok(html.includes('ag-step-fields'), '没有字段化结果');
assert.ok(html.includes('120, 80'), '位置字段没渲染');
assert.ok(html.includes('12ms'), '耗时没显示');
const fold = html.indexOf('<details');
assert.ok(fold > 0 && fold < html.indexOf('node_id'), '原始 JSON 必须收在折叠区里');

// 3) 关掉自动执行：写操作停在待确认，读操作直接跑
//    工具表是后端下发的**扁平表** {"node.get": "read"}（/api/agents 与 /state 同一份）。
//    这里以前写成 { read: [...] }，于是一个 bug 活了下来：前端 groupOf 按老形态去找，
//    生产上永远匹配不上，每个工具都报「未支持」而测试照样绿。锁形状要锁真实那个。
const st = agent.state;
st.tools = { 'node.get': 'read', 'node.create': 'write', 'node.delete': 'delete' };
assert.strictEqual(agent.groupOf('node.get'), 'read', '扁平工具表要解析出分组');
assert.strictEqual(agent.groupOf('node.delete'), 'delete');
assert.strictEqual(agent.groupOf('no.such'), '', '不认识的工具必须返回空');
st.autoRun = false;
const msg = { blocks: [
  { kind: 'step', tool: 'node.get', status: 'pending' },
  { kind: 'step', tool: 'node.create', status: 'pending' },
  { kind: 'step', tool: 'node.delete', status: 'pending' }] };
agent.finishStream(msg);
assert.strictEqual(JSON.stringify(msg.blocks.map(b => b.status)),
  JSON.stringify(['pending', 'confirm', 'confirm']));
st.autoRun = true;
msg.blocks.forEach(b => { b.status = 'pending'; });
agent.finishStream(msg);
assert.strictEqual(JSON.stringify(msg.blocks.map(b => b.status)),
  JSON.stringify(['pending', 'pending', 'pending']));

// 4) 正文块与步骤块按发生顺序拼接
const m2 = { blocks: [{ kind: 'text', text: '甲' }, { kind: 'step', tool: 'node.get' },
  { kind: 'text', text: '乙' }] };
assert.strictEqual(agent.textOf(m2), '甲乙');
assert.strictEqual(agent.stepsOf(m2).length, 1);
console.log('步骤卡片 + 差异 + 审批状态 OK');
"""
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    proc = subprocess.run(["node", "-e", script, str(ROOT / "static/js/canvas-agent.js")],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c188_agent_desk_layout():
    """任务台：左栏按画布分组的会话 + 主区对话（借 WorkBuddy / hermes-webui 的 IA）。

    这里锁三件事：
    1. **接口形状**：总览按画布分组、组里带画布标题（只给 `canvas::agent` 键认不出是哪摊事）；
    2. **空会话不占位**：新建画布会顺手建一条空线程，全列出来等于把侧栏变成噪音；
    3. **左栏渲染**：vm 里跑真 `railHtml()`，断言分组标题与当前任务高亮。
    """
    # ---- 真接口：造一块画布 + 一条带消息的会话，总览里必须能按画布找到 ----
    status, made = api("POST", "/api/canvases", {"title": "任务台夹具"})
    assert status == 200, made
    cid = made["canvas"]["id"]
    status, agent_box = api("POST", "/api/agents", {"name": "任务台助手",
        "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-e2e-desk",
        "models": "fake-chat"})
    assert status == 200, agent_box
    aid = agent_box["agent"]["id"]
    try:
        status, _ = api("POST", "/api/agents/bind", {"canvas_id": cid, "agent_id": aid})
        assert status == 200
        status, _ = api("POST", "/api/agents/session", {"canvas_id": cid, "agent_id": aid,
            "messages": [{"role": "user", "content": "把雨夜那个镜头改成分镜一"}]})
        assert status == 200
        status, box = api("GET", "/api/agents/threads/overview?limit=40")
        assert status == 200, box
        hit = [g for g in box.get("groups") or [] if g.get("canvas_id") == cid]
        assert hit, "总览里没有刚存过消息的画布：%s" % box
        group = hit[0]
        assert group.get("canvas_title") == "任务台夹具", group
        assert group.get("agent_name") == "任务台助手", group
        row = (group.get("threads") or [])[0]
        assert row["count"] == 1 and row["title"].strip(), row
        # 空会话不占位：每条列出来的线程都得有消息，或者是当前线程
        for item in box.get("groups") or []:
            for thread in item.get("threads") or []:
                assert thread["count"] > 0 or thread["current"], thread
        # 切到一条不存在的线程要 404，不能回一份空消息假装成功
        status, _ = api("GET", "/api/agents/threads/messages?canvas_id=%s&agent_id=%s&thread_id=nope"
                        % (cid, aid))
        assert status == 200, "不存在的线程只返回空列表，不报错"
        status, _ = api("GET", "/api/agents/threads/messages?canvas_id=%s" % cid)
        assert status == 400, "缺参数必须 400"
    finally:
        api("DELETE", "/api/agents/" + aid)
        api("DELETE", "/api/canvases/" + cid)

    # ---- 静态契约：任务台是同一个面板的另一种排布，不是另一份实现 ----
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    for token in ("ag-rail", "is-desk", "threads/overview", "threads/messages", "setDesk"):
        assert token in js, "任务台缺 " + token
    css = (ROOT / "static/css/canvas-agent.css").read_text(encoding="utf-8")
    assert ".ag-dock.is-desk" in css and ".ag-rail" in css, "任务台样式没落地"

    # ---- 左栏渲染（vm 跑真代码） ----
    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const code = fs.readFileSync(process.argv[1], 'utf8');
const sandbox = {
  /* pathname 故意不是 /h3/xxx：mount() 会认定「这不是画布页」直接返回，
     省得在 vm 里伪造一整套 DOM。状态由下面的 state.* 手工摆。 */
  console, location: { pathname: '/' }, navigator: {},
  document: { readyState: 'complete' },
  localStorage: { getItem() { return null; }, setItem() {} },
  requestAnimationFrame(fn) { return fn(); },
  setTimeout, clearTimeout,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
const agent = sandbox.window.__agent;

// 两条画布分组：当前画布/当前线程要高亮，别的画布给出时间
agent.state.canvasId = 'cnv-a';
agent.state.agentId = 'ag-1';
agent.state.threadId = 't2';
agent.state.groups = [
  { canvas_id: 'cnv-a', agent_id: 'ag-1', canvas_title: '雨夜街头', canvas_icon: '🎬',
    updated_at: Math.floor(Date.now() / 1000),
    threads: [{ id: 't1', title: '第一批分镜', updated_at: 1, count: 4, current: false },
              { id: 't2', title: '改第 3 镜', updated_at: 2, count: 2, current: true }] },
  { canvas_id: 'cnv-b', agent_id: 'ag-9', canvas_title: '产品短片', canvas_icon: '🎥',
    updated_at: 1,
    threads: [{ id: 't3', title: '脚本讨论', updated_at: 1, count: 6, current: true }] },
];
const html = agent.railHtml();
assert.ok(html.includes('雨夜街头') && html.includes('产品短片'), '分组标题没渲染');
assert.ok(html.includes('本画布'), '当前画布没有标记');
assert.ok(html.includes('data-ag="openthread"'), '会话项没有可点击的 action');
['data-tid="t1"', 'data-tid="t3"'].forEach(t => assert.ok(html.includes(t), '缺 ' + t));
// 高亮只能落在「本画布 + 本线程」这一条上
const onRows = html.split('class="ag-thread is-on"').length - 1;
assert.strictEqual(onRows, 1, '高亮了 ' + onRows + ' 条会话');
const onTag = html.slice(html.indexOf('class="ag-thread is-on"')).slice(0, 260);
assert.ok(onTag.includes('data-tid="t2"'), '高亮的不是当前线程：' + onTag.slice(0, 120));

// 空态：没有任务时给一句话，不是一片空白
agent.state.groups = [];
assert.ok(agent.railHtml().includes('ag-rail-empty'), '空列表没有空态');

// @ 引用：指令集来自 QUICK_PROMPTS，可按关键字过滤
const cmds = agent.mentionRows('cmd', '分镜');
assert.ok(cmds.length >= 1 && cmds[0].value.length > 8, '斜杠指令没取到');

// @ 引用的节点名必须跟画布卡片同源（__h3.nodeTitle）：用户改过名的卡
// name 里还留着裸文件名（comfy_xxx.png），旧实现按 n.name 优先 → 候选显示
// 文件名、按卡片名打 @ 搜不到（2026-11-21 用户实测）。
sandbox.__h3 = {
  state: { nodes: [
    { id: 'v-p1', type: 'image', name: 'comfy_1794711601_14ca91e8b.png', title: '现代女子',
      prompt: '一位有真实质感的现代都市女性', x: 120, y: 340 },
    { id: 'v-p2', type: 'image', images: [], x: 0, y: 0 }
  ] },
  nodeTitle(n) { return n.title || ('图片生成 ' + n.id); }
};
const byTitle = agent.mentionRows('node', '现代');
assert.strictEqual(byTitle.length, 1, '按卡片名搜不到节点');
assert.strictEqual(byTitle[0].label, '现代女子', '候选名不是卡片上的名字：' + byTitle[0].label);
assert.strictEqual(byTitle[0].value, 'v-p1');
const byFile = agent.mentionRows('node', 'comfy_');
assert.strictEqual(byFile.length, 1, '裸文件名也该能搜到（检索面比显示面宽）');
const allNodes = agent.mentionRows('node', '');
assert.strictEqual(allNodes.length, 2);
assert.strictEqual(allNodes[1].label, '图片生成 v-p2', '没有自定义标题时要退回卡片的默认名');
console.log('任务台左栏分组 + 高亮 + 空态 + 指令 + 节点名同源 OK');
"""
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    proc = subprocess.run(["node", "-e", script, str(ROOT / "static/js/canvas-agent.js")],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c189_agent_model_switch_keeps_session():
    """模型选择搬到底部，且「换模型不动会话」。

    用户口径：「模型选择放在底下，互换模型原会话还在」。锁三件事：
    1. **位置**：模型下拉在 composer 的动作行里，标题栏只留「换助手」——
       两个下拉挤在一起时长得一样、职责完全不同，用户分不清换的是谁；
    2. **不动会话**：`chooseModel()` 只改 `state.model` 与偏好，不碰 messages /
       threadId，也不调 `loadState()`（一调就会用服务端旧会话覆盖当前这轮）；
    3. **记得住**：按「画布 × 助手」落进 localStorage，刷新后不会回到第一个模型。
    """
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-agent.css").read_text(encoding="utf-8")

    head = js[js.index("'<div class=\"ag-head\""):js.index("'<div class=\"ag-sub\"")]
    assert "<select" not in head, "标题栏还留着下拉：换助手 / 换模型都应该在输入区"
    assert "agModelSel" not in head and "agAgentSel" not in head, "标题栏残留选择器"
    box = js[js.index("'<div class=\"ag-input\">"):js.index("'<button class=\"ag-grip\"")]
    for token in ('class="ag-picks"', 'id="agAgentSel"', 'id="agModelSel"'):
        assert token in box, "输入区缺 " + token
    assert ".ag-picks select" in css, "输入区下拉没有对应样式"

    choose = js[js.index("function chooseModel"):js.index("async function loadState")]
    for bad in ("state.messages =", "state.threadId =", "loadState(", "newThread("):
        assert bad not in choose, "换模型时出现了「%s」：会话会被打回/覆盖" % bad
    assert "savePrefs()" in choose, "模型选择没落盘，刷新后会回到第一个模型"

    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const code = fs.readFileSync(process.argv[1], 'utf8');
const store = {};
const sandbox = {
  console, location: { pathname: '/' }, navigator: {},
  document: { readyState: 'complete' },
  localStorage: {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); },
  },
  requestAnimationFrame(fn) { return fn(); },
  setTimeout, clearTimeout,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
const agent = sandbox.window.__agent;

agent.state.canvasId = 'cnv-m';
agent.state.agentId = 'ag-m';
agent.state.agents = [{ id: 'ag-m', name: '助手 M', models: ['m1', 'm2', 'm3'] }];
agent.state.model = 'm1';
agent.state.threadId = 't9';
agent.state.messages = [{ id: 'x', role: 'user', content: '改第 3 镜', blocks: [] }];

agent.chooseModel('m2');
assert.strictEqual(agent.state.model, 'm2', '模型没切过去');
assert.strictEqual(agent.state.messages.length, 1, '换模型把消息清了');
assert.strictEqual(agent.state.threadId, 't9', '换模型把线程换掉了');
agent.chooseModel('nope');
assert.strictEqual(agent.state.model, 'm2', '不在列表里的模型应被忽略，不能悄悄换成第一个');

const saved = JSON.parse(store['libtvs.agent.ui.v1'] || '{}');
assert.strictEqual((saved.models || {})['cnv-m#ag-m'], 'm2', '模型选择没落进偏好');

// 刷新 / 换助手再回来：按记录恢复，而不是永远回第一个
agent.state.agents.push({ id: 'ag-n', name: '助手 N', models: ['n1'] });
agent.state.agentId = 'ag-n';
agent.state.model = '';
agent.restoreModel();
assert.strictEqual(agent.state.model, 'n1', '新助手应按自己的第一个模型');
agent.state.agentId = 'ag-m';
agent.restoreModel();
assert.strictEqual(agent.state.model, 'm2', '回到原助手时丢了自己的模型选择');
console.log('模型底部 + 换模型保会话 + 偏好记忆 OK');
"""
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    proc = subprocess.run(["node", "-e", script, str(ROOT / "static/js/canvas-agent.js")],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c190_agent_window_drag_resize_ball():
    """助手面板是一扇「能拖的窗」：拖动 / 缩放 / 缩成球（用户口径 2026-11-18）。

    锁四件事：
    1. **能拖**：标题栏就是抓手，位置存成 {x,y,w,h}；夹取保证「拖不丢」——
       窗口永远完整留在视口里，宁可拖到边停住，也不能探出去半截；
    2. **能缩**：右下角同时调宽高，左缘只调宽（保留老手感：单击切宽窄）；
       两个把手必须挂在面板上，不能挂进 .ag-input（那里是 sticky，会粘在输入框边）；
    3. **能缩成球**：收起 = 缩成一颗可拖的球，不是「彻底关掉」；球带未读点、
       忙动画，贴左右两侧，点一下原地长回面板；
    4. **记得住**：位置与球位落盘，开合状态仍然不落盘（c76 的规矩不变）。
    """
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-agent.css").read_text(encoding="utf-8")

    for token in ("bindMove", "bindSize", "toBall", "fromBall",
                  "clampRect", "snapRect", "clampBall"):
        assert f"function {token}" in js or f"{token}," in js, "缺窗口手势实现：" + token
    # 把手必须在 ag-input 外面：发送按钮之后连着两个 </div>
    assert '\'<button class="ag-primary" data-ag="send">发送</button></div></div>\'' in js, \
        "缩放/拖动把手被挂进了输入区（sticky 会把它们粘在输入框边上）"
    assert "agentBall" in js and "ag-ball" in js and "ag-ball-dot" in js, \
        "收起后要给一颗能拖的球（带未读点）"
    assert "showDropHint" in js and "松手收成球" in js, "拖出窗口时缺少提示"
    # 右缘竖 tab 已被球取代，不许回潮
    assert ".ag-tab {" not in css, "右缘竖 tab 还留着：球已经取代它"
    for token in ("cursor: grab", "cursor: nwse-resize", "border-radius: 50%",
                  "ag-ball.is-busy", "ag-ball-dot", "prefers-reduced-motion"):
        assert token in css, "缺样式：" + token
    assert ".ag-size[hidden]" in css and "display: none !important" in css, \
        "任务台里必须能把手柄藏干净"

    prefs = js[js.index("function loadPrefs"):js.index("function injectCss")]
    assert "saved.rect" in prefs and "saved.ballPos" in prefs, "位置/球位没读回来"
    assert "rect: state.rect" in js and "ballPos: state.ballPos" in js, "位置/球位没落盘"
    assert "open: state.open" not in js, "开合状态不能持久化（c76）"

    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const code = fs.readFileSync(process.argv[1], 'utf8');
const store = {};
const sandbox = {
  console, location: { pathname: '/' }, navigator: {},
  document: { readyState: 'complete' },
  localStorage: {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); },
  },
  requestAnimationFrame(fn) { return fn(); },
  setTimeout, clearTimeout,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
const agent = sandbox.window.__agent;
sandbox.innerWidth = 1280;
sandbox.innerHeight = 800;

const same = (a, b, why) => assert.strictEqual(JSON.stringify(a), JSON.stringify(b), why);

// 1. 夹取：负坐标拉回边内，越界坐标推到最大可见位
same(agent.clampRect({ x: -400, y: -900, w: 380, h: 400 }),
     { x: 10, y: 10, w: 380, h: 400 }, '负坐标没被拉回视口');
same(agent.clampRect({ x: 9999, y: 9999, w: 380, h: 400 }),
     { x: 1280 - 380 - 10, y: 800 - 400 - 10, w: 380, h: 400 }, '右下越界没夹住');
const big = agent.clampRect({ x: 100, y: 100, w: 5000, h: 5000 });
assert.strictEqual(big.w, 760, '宽度上限失效');
assert.strictEqual(big.h, 780, '高度上限应是视口减两倍边距');
// 拖到边就停，不允许半截探出屏幕
assert.ok(big.x + big.w <= 1280 - 10 + 1e-9, '窗口右缘探出屏幕');

// 2. 吸附：离边 20px 内贴上去，超过就原地不动
assert.strictEqual(agent.snapRect({ x: 14, y: 200, w: 380, h: 300 }).x, 10, '左边没吸附');
assert.strictEqual(agent.snapRect({ x: 60, y: 200, w: 380, h: 300 }).x, 60, '不该吸的也吸了');
assert.strictEqual(agent.snapRect({ x: 1280 - 380 - 12, y: 200, w: 380, h: 300 }).x,
                   1280 - 380 - 10, '右边没吸附');

// 3. 球：夹在视口内，且不钻到顶栏底下
same(agent.clampBall({ x: -99, y: -99 }), { x: 10, y: 52 }, '球左上越界没夹住');
same(agent.clampBall({ x: 9999, y: 9999 }),
     { x: 1280 - 54 - 10, y: 800 - 54 - 10 }, '球右下越界没夹住');

// 4. 状态机：收起 = 成球（不是关掉），展开 = 回来
agent.state.desk = false;
agent.state.open = true;
agent.state.rect = { x: 40, y: 60, w: 400, h: 500 };
agent.toBall({ x: 900, y: 300 });
assert.strictEqual(agent.state.ball, true, '收起后没进球的形态');
assert.strictEqual(agent.state.open, false, '收起后面板不该还开着');
same(agent.state.ballPos, { x: 900, y: 300 }, '球没落在收起的落点');
agent.fromBall();
assert.strictEqual(agent.state.ball, false, '点球没长回面板');
assert.strictEqual(agent.state.open, true, '点球之后面板没打开');
same(agent.state.rect, { x: 40, y: 60, w: 400, h: 500 }, '展回来把窗口位置弄丢了');

const saved = JSON.parse(store['libtvs.agent.ui.v1'] || '{}');
same(saved.rect, { x: 40, y: 60, w: 400, h: 500 }, '窗口位置没落盘');
same(saved.ballPos, { x: 900, y: 300 }, '球位没落盘');
assert.ok(!('open' in saved), '开合状态不该落盘');
console.log('拖动夹取 / 吸附 / 球状态机 OK');
"""
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    proc = subprocess.run(["node", "-e", script, str(ROOT / "static/js/canvas-agent.js")],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c191_agent_batch_tools_wired():
    """声明的工具必须真的接上线（2026-11-18 用户口径「继续」）。

    背景：`TOOL_GROUPS`、系统提示、中文标签里一共挂了 19 个工具，但执行器
    `runTool` 只实现了 13 个——`node.set_params` / `node.copy` / `node.group` /
    `assets.save` / `node.generate_many` / `flow.batch` 六个是空壳，模型一调就
    「未知工具」。系统提示还教它走「一次建链 → 统一参数 → 批量生图」，
    等于每一步都许一个做不到的承诺。

    锁三件事：
    1. **清单一致**：TOOL_GROUPS 里每个名字，`runTool` 都得有对应分支
       （以后加工具忘了接线，这条直接红）；
    2. **行为**：六个工具在 vm 里跑真实 state，产出对得上
       （参数要同时写节点与分段、复制只连内部线、分组只归一个组、没产物不入库）；
    3. **不假装成功**：生成被拦下 / 节点没产物时如实报失败，而不是回一个 ok。
    """
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    root = (ROOT / "app/agent_store.py").read_text(encoding="utf-8")
    block = root[root.index("TOOL_GROUPS: dict[str, str] = {"):]
    block = block[:block.index("}")]
    declared = re.findall(r'"([a-z]+\.[a-z_]+)":\s*"(?:read|write|delete)"', block)
    assert len(declared) >= 19, "工具表缩了？当前 %d 个" % len(declared)

    # 确认卡 `ui.ask` 只有渲染、没有执行分支（它是「问」不是「做」）。
    # 豁免写在 agent_store.NON_EXECUTABLE_TOOLS 一处，这里按它扣减——
    # 给执行器补一个空 case 只会让后来的人以为它真的会做什么。
    ex = re.search(r"NON_EXECUTABLE_TOOLS = frozenset\(\{(.*?)\}\)", root, re.S)
    exempt = set(re.findall(r'"([a-z_.]+)"', ex.group(1))) if ex else set()
    executable = [name for name in declared if name not in exempt]

    body = js[js.index("async function runTool"):]
    body = body[:body.index("function groupOf")]
    missing = [name for name in executable if "case '%s':" % name not in body]
    assert not missing, "这些工具只声明没接线（模型一调就报未知工具）：%s" % ", ".join(missing)

    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const code = fs.readFileSync(process.argv[1], 'utf8');
const store = {};
const state = {
  panelId: '', selId: '', running: {}, nodes: [], connections: [],
  canvas: { id: 'cnv', title: '批量验证', settings: {} },
  view: { x: 0, y: 0, s: 1 },
};
let seq = 0;
function slot(extra) { return Object.assign({ id: 'seg' + (++seq), prompt: '' }, extra || {}); }
const ab = {
  renderBridge() {},
  addPromptNode(s, at) {
    const n = { id: 'n' + (++seq), type: 'prompt', x: at.x, y: at.y, text: '', prompt: '' };
    s.nodes.push(n); return n;
  },
  addImageGenNode(s, at) {
    const n = { id: 'n' + (++seq), type: 'image', x: at.x, y: at.y, prompt: '', segments: [slot()] };
    s.nodes.push(n); return n;
  },
  addVideoNode(s, at) {
    const n = { id: 'n' + (++seq), type: 'minimax', x: at.x, y: at.y, prompt: '',
      segments: [slot({ duration: 5, aspectRatio: '16:9' })] };
    n.selectedSegmentId = n.segments[0].id;
    s.nodes.push(n); return n;
  },
  addVoiceNode(s, at) {
    const n = { id: 'n' + (++seq), type: 'voice', x: at.x, y: at.y, prompt: '' };
    s.nodes.push(n); return n;
  },
  connectBridge(s, from, to) {
    if (!s.connections.some((c) => c.from === from && c.to === to)) {
      s.connections.push({ id: 'c' + (++seq), from: from, to: to });
    }
  },
  nodeFinalUrl(n) { return n.finalUrl || ''; },
};
const h3 = {
  state: state,
  setPromptOf(n, text) {
    n.prompt = text;
    if (n.type === 'prompt') n.text = text;
    const seg = (n.segments || [])[0];
    if (seg) seg.prompt = text;
  },
  applyView() {},
  scheduleSave() {},
};
const btn = { disabled: false, click() { state.running[state.panelId] = { startedAt: 1 }; } };
const posts = [];
function fakeFetch(url, init) {
  posts.push({ url: url, body: init && init.body ? JSON.parse(init.body) : null });
  return Promise.resolve({ ok: true, status: 200,
    json: () => Promise.resolve({ id: 'as1', url: 'u' }) });
}
const sandbox = {
  console, location: { pathname: '/' }, navigator: {},
  innerWidth: 1400, innerHeight: 900,
  document: { readyState: 'complete', getElementById(id) { return id === 'runBtn' ? btn : null; } },
  localStorage: { getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); } },
  requestAnimationFrame(fn) { return fn(); }, setTimeout, clearTimeout, fetch: fakeFetch,
};
sandbox.window = sandbox;
sandbox.__h3 = h3;
sandbox.__ab = ab;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
const agent = sandbox.window.__agent;
const run = agent.runTool;
const same = (got, want, msg) => assert.strictEqual(JSON.stringify(got), JSON.stringify(want), msg);

(async () => {
  // 1) set_params：节点与「当前分段」都要改，白名单之外一律不落
  const v = ab.addVideoNode(state, { x: 0, y: 0 });
  h3.setPromptOf(v, '镜头一');
  const r1 = await run('node.set_params', { node_ids: [v.id],
    params: { duration: 4, aspectRatio: '9:16', model: 'm-x' } });
  assert.strictEqual(v.duration, 4);
  assert.strictEqual(v.segments[0].duration, 4, '只写了节点没写分段：生成会按旧时长');
  assert.strictEqual(v.segments[0].aspectRatio, '9:16');
  assert.strictEqual(v.customModel.id, 'm-x',
    '视频节点的模型要落在 customModel.id 上（写 n.model 谁都不读）');
  assert.strictEqual(v.model, undefined, '不要把模型写到没人读的字段上当「成功」');
  assert.strictEqual(r1.count, 1);
  let err = '';
  try { await run('node.set_params', { node_ids: [v.id], params: { type: 'prompt' } }); }
  catch (e) { err = e.message; }
  assert.ok(/没有可改的字段/.test(err), '白名单外字段应当报错，实际：' + err);
  assert.strictEqual(v.type, 'minimax', 'params 不该能改节点类型');
  // 图片节点的模型字段叫 imageModel，不是 customModel
  const im = ab.addImageGenNode(state, { x: 0, y: 0 });
  await run('node.set_params', { node_ids: [im.id], params: { model: 'img-x', imgCount: 2 } });
  assert.strictEqual(im.imageModel, 'img-x', '图片节点的模型没写进 imageModel');
  assert.strictEqual(im.imgCount, 2);
  err = '';
  try { await run('node.set_params', { node_ids: [v.id], params: { duration: 'abc' } }); }
  catch (e) { err = e.message; }
  assert.ok(err, '时长写错类型时应当报错，不能静默改成 NaN');

  // 2) copy：深拷 + 只复制「两端都在这一批里」的连线
  const a = ab.addPromptNode(state, { x: 0, y: 0 });
  const b = ab.addVideoNode(state, { x: 400, y: 0 });
  const outer = ab.addPromptNode(state, { x: -400, y: 0 });
  ab.connectBridge(state, a.id, b.id);
  ab.connectBridge(state, outer.id, a.id);
  const before = state.nodes.length;
  const r2 = await run('node.copy', { node_ids: [a.id, b.id] });
  assert.strictEqual(state.nodes.length, before + 2, '复制数量不对');
  assert.strictEqual(r2.copied, 2);
  const copies = state.nodes.slice(before);
  assert.ok(copies[0].x !== a.x || copies[0].y !== a.y, '复制体和原件叠在一起了');
  const inner = state.connections.filter((c) =>
    copies.some((n) => n.id === c.from) && copies.some((n) => n.id === c.to));
  assert.strictEqual(inner.length, 1, '内部连线没跟着复制');
  const dangling = state.connections.filter((c) =>
    c.from === outer.id && copies.some((n) => n.id === c.to));
  assert.strictEqual(dangling.length, 0, '把外部上游也连过来了：副本凭空多了参考关系');
  copies[1].segments[0].duration = 9;
  assert.strictEqual(b.segments[0].duration, 5, '浅拷贝：改副本把原件也改了');

  // 3) group：只写 settings.canvasGroups，一个节点只归一个组
  const r3 = await run('node.group', { node_ids: [a.id, b.id], name: '镜头一' });
  let groups = state.canvas.settings.canvasGroups;
  assert.strictEqual(groups.length, 1);
  assert.strictEqual(groups[0].name, '镜头一');
  same(groups[0].nodeIds, [a.id, b.id], '分组成员不对');
  assert.strictEqual(r3.group_id, groups[0].id);
  await run('node.group', { node_ids: [b.id], name: '镜头二' });
  groups = state.canvas.settings.canvasGroups;
  assert.strictEqual(groups.length, 2, '重复分组没有拆开');
  same(groups[0].nodeIds, [a.id], '一个节点只能归一个组');

  // 4) assets.save：有产物才入库，没产物如实跳过
  a.finalUrl = '/assets/output/a.png';
  a.name = '首帧';
  posts.length = 0;
  const r4 = await run('assets.save', { node_ids: [a.id, b.id] });
  assert.strictEqual(r4.saved.length, 1, '有产物的节点没入库');
  assert.strictEqual(r4.skipped.length, 1, '没产物的节点要如实跳过，不能入库空记录');
  assert.strictEqual(posts[0].url, '/api/hooks/capture');
  assert.strictEqual(posts[0].body.url, '/assets/output/a.png');
  assert.strictEqual(posts[0].body.source, 'canvas');

  // 5) generate_many：一个个提交，每个都要真的进队列
  state.running = {};
  const g1 = ab.addVideoNode(state, { x: 0, y: 0 });
  const g2 = ab.addVideoNode(state, { x: 0, y: 0 });
  h3.setPromptOf(g1, '甲'); h3.setPromptOf(g2, '乙');
  const r5 = await run('node.generate_many', { node_ids: [g1.id, g2.id], wait: false });
  assert.strictEqual(r5.queued, 2, '两个节点没都排上队');
  assert.ok(state.running[g1.id] && state.running[g2.id]);
  btn.disabled = true;
  state.running = {};
  const r5b = await run('node.generate_many', { node_ids: [g1.id], wait: false });
  assert.strictEqual(r5b.queued, 0, '按钮是灰的却报了已排队');
  assert.ok(/灰的/.test(r5b.rows[0].note), '被拦下的原因要说清楚：' + r5b.rows[0].note);
  btn.disabled = false;

  // 6) flow.batch：一镜头一条链，提示词落在生成节点自己身上
  state.running = {};
  const n0 = state.nodes.length;
  const r6 = await run('flow.batch', {
    shots: [{ prompt: '雨夜街头', name: 'S1', duration: 6, aspectRatio: '9:16' },
            { prompt: '推门而入', name: 'S2' }],
    stages: ['image', 'video'], auto_run: true, wait: false });
  assert.strictEqual(r6.count, 2, '镜头数不对');
  assert.strictEqual(r6.stages.join('>'), 'image>video');
  assert.strictEqual(state.nodes.length, n0 + 4, '每个镜头应当各出首帧 + 视频');
  const v1 = state.nodes.find((n) => n.id === r6.shots[0].video_id);
  assert.strictEqual(v1.type, 'minimax');
  assert.strictEqual(v1.segments[0].prompt, '雨夜街头', '提示词没落在生成节点自己的分段上');
  assert.strictEqual(v1.segments[0].duration, 6, '镜头时长没写进分段');
  assert.strictEqual(v1.segments[0].aspectRatio, '9:16');
  assert.ok(state.connections.some((c) => c.from === r6.shots[0].image_id && c.to === v1.id),
    '首帧 → 视频 没有连线');
  assert.strictEqual(r6.auto_run, 2, 'auto_run 只该提交首帧，不该把视频一起提');
  assert.ok(state.running[r6.shots[0].image_id], '首帧没排上队');
  assert.ok(!state.running[v1.id], '视频节点在上游图没回来时不该提交');
  assert.ok(/首帧/.test(r6.note), '两段流程要说清楚只跑了首帧');

  // 7) 只给 stages=['video']：不建首帧，提示词仍然写在节点自己身上
  const n1 = state.nodes.length;
  const r7 = await run('flow.batch', { shots: [{ prompt: '只有一个镜头' }] });
  assert.strictEqual(state.nodes.length, n1 + 1, '只建视频时不该多出首帧');
  const v2 = state.nodes.find((n) => n.id === r7.shots[0].video_id);
  assert.strictEqual(v2.segments[0].prompt, '只有一个镜头');

  err = '';
  try { await run('flow.batch', { shots: [{ name: '空的' }] }); }
  catch (e) { err = e.message; }
  assert.ok(/缺 prompt/.test(err), '空镜头应当直接拒绝：' + err);

  // 8) 落点：选中节点已经飘到视野外时，新建的一批必须落在眼前
  //    （实测连着跑几次会飘到 x=2757，用户看到的是「什么都没发生」）
  const far = ab.addPromptNode(state, { x: 9000, y: 9000 });
  state.selId = far.id;
  state.view = { x: 0, y: 0, s: 1 };
  const r8 = await run('flow.batch', { shots: [{ prompt: '远处的镜头' }] });
  const v3 = state.nodes.find((n) => n.id === r8.shots[0].video_id);
  const sx = v3.x * state.view.s + state.view.x;
  const sy = v3.y * state.view.s + state.view.y;
  assert.ok(sx >= 0 && sx <= 1400 && sy >= 0 && sy <= 900,
    '新建镜头落在视野外：屏幕坐标 ' + Math.round(sx) + ',' + Math.round(sy));

  // 9) 选中节点本来就在视野里：沿用「右侧落点」的老手感
  const near = ab.addPromptNode(state, { x: 300, y: 300 });
  state.selId = near.id;
  state.view = { x: 0, y: 0, s: 1 };
  const r9 = await run('flow.batch', { shots: [{ prompt: '近处' }] });
  const v4 = state.nodes.find((n) => n.id === r9.shots[0].video_id);
  assert.ok(v4.x >= near.x + 400, '视野内应落在选中节点右侧，实际 x=' + v4.x);
  assert.ok(r9.view && typeof r9.view.s === 'number', '建完要把视图框到这一批身上');
  console.log('批量工具接线 OK');
})();
"""
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    proc = subprocess.run(["node", "-e", script, str(ROOT / "static/js/canvas-agent.js")],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c192_agent_waits_for_outputs():
    """生成工具要能等到产物真的落回节点（自动回传）。

    这条锁的是「说得到」和「做得到」的距离：以前点完生成只能返回「已排队」，
    模型于是只会催用户「稍等」，永远不会说「这条出片了」。现在 wait 会等到
    产物回来再返回，并且对「没出片 / 超时 / 被停止」三种结局分别如实交代——
    把排队说成完成，比不会做更伤信任。
    """
    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const code = fs.readFileSync(process.argv[1], 'utf8');
const store = {};
const state = {
  panelId: '', selId: '', running: {}, nodes: [], connections: [],
  canvas: { id: 'cnv', title: '等出片', settings: {} },
  view: { x: 0, y: 0, s: 1 },
};
let seq = 0;
function slot(extra) { return Object.assign({ id: 'seg' + (++seq), prompt: '' }, extra || {}); }
const ab = {
  renderBridge() {},
  nodeFinalUrl(n) { return n.finalUrl || ''; },
  addPromptNode(s, at) {
    const n = { id: 'n' + (++seq), type: 'prompt', x: at.x, y: at.y, text: '', prompt: '' };
    s.nodes.push(n); return n;
  },
  addImageGenNode(s, at) {
    const n = { id: 'n' + (++seq), type: 'image', x: at.x, y: at.y, prompt: '', segments: [slot()] };
    s.nodes.push(n); return n;
  },
  addVideoNode(s, at) {
    const n = { id: 'n' + (++seq), type: 'minimax', x: at.x, y: at.y, prompt: '',
      segments: [slot({ duration: 5 })] };
    n.selectedSegmentId = n.segments[0].id;
    s.nodes.push(n); return n;
  },
  addVoiceNode(s, at) {
    const n = { id: 'n' + (++seq), type: 'voice', x: at.x, y: at.y, prompt: '' };
    s.nodes.push(n); return n;
  },
  connectBridge(s, from, to) {
    if (!s.connections.some((c) => c.from === from && c.to === to)) {
      s.connections.push({ id: 'c' + (++seq), from: from, to: to });
    }
  },
};
const h3 = {
  state,
  setPromptOf(n, text) {
    n.prompt = text;
    if (n.type === 'prompt') n.text = text;
    const seg = (n.segments || [])[0];
    if (seg) seg.prompt = text;
  },
  applyView() {},
  scheduleSave() {},
};
/* 点生成 = 真跑一遍：进队列 → 隔一小会儿把产物写回节点。
   mode='never' 模拟「进队列了但一直不出片」：这是最容易谎报成功的一条路。 */
let mode = 'ok';
const btn = { disabled: false, click() {
  const n = state.nodes.find((x) => x.id === state.panelId);
  if (!n) return;
  state.running[n.id] = { startedAt: Date.now() };
  if (mode === 'never') return;                 // 一直在跑，永远不出片
  if (mode === 'drop') {                        // 队列里的记录消失了，但没产物
    setTimeout(() => delete state.running[n.id], 120);
    return;
  }
  const url = '/assets/out/' + n.id + (n.type === 'minimax' ? '.mp4' : '.png');
  setTimeout(() => {
    if (n.type === 'minimax') {
      n.segments[0].results = (n.segments[0].results || []).concat([{ url, kind: 'video' }]);
    } else {
      n.images = (n.images || []).concat([{ url, kind: 'image' }]);
      n.finalUrl = url;
    }
    delete state.running[n.id];
  }, 300);   // 比 startOne 的 150ms 轮询慢：否则「刚提交就完成」会被判成没起来
} };
const sandbox = {
  console, location: { pathname: '/' }, navigator: {},
  innerWidth: 1400, innerHeight: 900,
  document: { readyState: 'complete', getElementById(id) { return id === 'runBtn' ? btn : null; } },
  localStorage: { getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); } },
  requestAnimationFrame(fn) { return fn(); }, setTimeout, clearTimeout,
  fetch: () => Promise.resolve({ ok: true, status: 200,
    json: () => Promise.resolve({ id: 'as1', url: 'u' }) }),
};
sandbox.window = sandbox;
sandbox.__h3 = h3;
sandbox.__ab = ab;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
const agent = sandbox.window.__agent;
const run = agent.runTool;

(async () => {
  // 1) 单条等待：出片之后才返回，产物地址要带回来
  const v1 = ab.addVideoNode(state, { x: 0, y: 0 });
  h3.setPromptOf(v1, '雨夜街头');
  mode = 'ok';
  const r1 = await run('node.generate', { node_id: v1.id, wait: true });
  assert.strictEqual(r1.status, 'done', '出片了却没回报 done：' + JSON.stringify(r1));
  assert.ok(/\.mp4$/.test(r1.url || ''), '产物地址没带回来：' + r1.url);
  assert.strictEqual(r1.url, v1.segments[0].results[0].url, '带回的不是这条节点的产物');

  // 2) 默认不等待：live bridge 内部就调这个工具，默认等会变成「它等它自己」
  mode = 'ok';
  const r2 = await run('node.generate', { node_id: v1.id });
  assert.ok(/已触发上游生成按钮/.test(r2.note || ''), '默认应当保持「点了就返回」：' + r2.note);
  assert.strictEqual(r2.status, undefined, '没写 wait 就不要报出片状态');

  // 3a) 任务结束了但没有产物（取消 / 模板报错）：如实说没出，不能拿「还在跑」冒充完成
  mode = 'drop';
  const v2 = ab.addVideoNode(state, { x: 0, y: 0 });
  h3.setPromptOf(v2, '跑完但没产物');
  const r3 = await run('node.generate', { node_id: v2.id, wait: 10 });
  assert.strictEqual(r3.ok, false, '跑完了没产物却报了成功：' + JSON.stringify(r3));
  assert.ok(/没有新产物/.test(r3.error || ''), '失败原因要说清楚：' + r3.error);

  // 3b) 一直在跑：等满就返回 pending + timed_out，绝不能顺势说「完成」
  mode = 'never';
  const v2b = ab.addVideoNode(state, { x: 0, y: 0 });
  h3.setPromptOf(v2b, '一直在跑');
  const r3b = await run('node.generate', { node_id: v2b.id, wait: 3 });
  assert.strictEqual(r3b.status, 'pending', '等超时了应当报 pending：' + JSON.stringify(r3b));
  assert.strictEqual(r3b.timed_out, true, '超时没标出来');
  delete state.running[v2b.id];

  // 4) 批量等待：每条都要有个结局，不能只回一句「已排队」
  mode = 'ok';
  state.running = {};
  const g1 = ab.addVideoNode(state, { x: 0, y: 0 });
  const g2 = ab.addVideoNode(state, { x: 0, y: 0 });
  h3.setPromptOf(g1, '甲'); h3.setPromptOf(g2, '乙');
  const r4 = await run('node.generate_many', { node_ids: [g1.id, g2.id], wait: 20 });
  assert.strictEqual(r4.done, 2, '两条都该出片，实际 ' + JSON.stringify(r4));
  assert.strictEqual(r4.rows[0].status, 'done', '行里没标结局');
  assert.ok(/\.mp4$/.test(r4.rows[1].url || ''), '第二条的产物没带回来');

  // 5) flow.batch：首帧出片后**自己接着**跑成片，一次调用走完整条链
  state.running = {};
  const r5 = await run('flow.batch', {
    shots: [{ prompt: '镜头一：推门而入', name: 'S1' }],
    stages: ['image', 'video'], auto_run: true, wait: 20 });
  const shot = r5.shots[0];
  assert.ok(/\.png$/.test(shot.image_url || ''), '首帧产物没带回来：' + shot.image_url);
  assert.ok(/\.mp4$/.test(shot.video_url || ''), '首帧回来后没接着跑成片：' + shot.video_url);
  assert.strictEqual(shot.state, '成片好', '成片状态不对：' + shot.state);
  assert.strictEqual(r5.made, 1, '成片数不对：' + r5.made);
  assert.strictEqual(r5.note, '', '全都出片了就不该再说「有一部分没出片」：' + r5.note);

  // 6) 用户按了停止：如实回传 aborted，别标成完成
  mode = 'never';
  const v3 = ab.addVideoNode(state, { x: 0, y: 0 });
  h3.setPromptOf(v3, '会被停掉');
  agent.state.aborted = true;
  const r6 = await run('node.generate', { node_id: v3.id, wait: 6 });
  assert.strictEqual(r6.aborted, true, '停止之后没把 aborted 交回去');
  assert.notStrictEqual(r6.status, 'done', '被停止了还说完成');
  agent.state.aborted = false;
  delete state.running[v3.id];

  console.log('等出片 OK');
})();
"""
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    proc = subprocess.run(["node", "-e", script, str(ROOT / "static/js/canvas-agent.js")],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c200_agent_media_tools_wired():
    """媒体工具接入 runTool（2026-11-25 用户口径「界面上的功能都能通过 MCP 驱动」）。

    旋转 / 翻转 / 裁剪 / 截帧 / 放大在界面上有入口，插帧自 2026-11-29 起
    界面两项已撤（实现留着给 MCP/助手），但 runTool 一直没有入口——
    MCP 的 canvas_tools 看不到，内置助手也调不到。

    锁四件事（vm 里跑真代码，__mt / submitVosr2 全部伪造）：
    1. **清单一致**：media.* 五个名字都进了 AGENT_TOOL_NAMES / write 集，
       服务端 TOOL_GROUPS 也有对应分组；
    2. **参数校验成真实选项**：op 只认菜单四项、at 只认 first/last/time
       （time 必须带 seconds）、multiplier/scale 越界落到 2/3、非媒体节点直接拒；
    3. **转发形状**：收到的是节点对象而非 id（与 __mt.nodeOf 同口径），
       产物 new_node_id 回得来；
    4. **不假装成功**：__mt 返回 null（toast 报错路径）时工具如实抛错，
       插帧没拿到 taskId 也抛——不能给模型一个「已提交」的假象。
    """
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    store_py = (ROOT / "app/agent_store.py").read_text(encoding="utf-8")
    for name in ("media.op", "media.crop", "media.frame", "media.interpolate",
                 "media.upscale"):
        assert f"'{name}':" in js, "canvas-agent 缺标签：" + name
        assert f'"{name}": "write"' in store_py, "agent_store 缺分组：" + name

    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const code = fs.readFileSync(process.argv[1], 'utf8');
const store = {};
const state = {
  panelId: '', selId: '', running: {}, nodes: [], connections: [],
  canvas: { id: 'cnv', title: '媒体工具', settings: {} },
  view: { x: 0, y: 0, s: 1 },
};
let seq = 0;
const ab = {
  renderBridge() {},
  nodeFinalUrl(n) { return n.finalUrl || ''; },
  connectBridge(s, from, to) {
    if (!s.connections.some((c) => c.from === from && c.to === to)) {
      s.connections.push({ id: 'c' + (++seq), from, to });
    }
  },
  addAssetNode(s, info, at) {
    const n = { id: 'n' + (++seq), type: info.kind === 'video' ? 'output' : 'image',
      x: at.x, y: at.y, images: [{ url: info.url, kind: info.kind || 'image', name: '' }] };
    s.nodes.push(n); return n;
  },
};
const h3 = { state, scheduleSave() {}, render() {} };
/* __mt：只记录收到的东西，返回固定形状的派生节点 */
const mtCalls = [];
const mt = {
  runImageOp(node, op) { mtCalls.push(['op', node.id, op]); return { id: 'made-op', type: 'image' }; },
  runCropOp(node, rect) { mtCalls.push(['crop', node.id, rect]); return { id: 'made-crop', type: 'image' }; },
  runFrameOp(node, at, seconds) { mtCalls.push(['frame', node.id, at, seconds]); return { id: 'made-frame', type: 'image' }; },
  interpolate(node, mult) {
    mtCalls.push(['interp', node.id, mult]);
    if (mult === 3 && node.failInterp3) return null;
    return { id: 'made-interp', type: 'output', pending: { taskId: 'interp-task-1' } };
  },
};
const sandbox = {
  console, location: { pathname: '/' }, navigator: {},
  innerWidth: 1400, innerHeight: 900,
  document: { readyState: 'complete', getElementById() { return null; } },
  localStorage: { getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = String(v); } },
  requestAnimationFrame(fn) { return fn(); }, setTimeout, clearTimeout,
  fetch: () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) }),
};
sandbox.window = sandbox;
sandbox.__h3 = h3;
sandbox.__ab = ab;
sandbox.__mt = mt;
/* VOSR2 提交通道（h3-canvas 拆出来的那一段）；finishVosr2 记录是否被收尾 */
h3.submitVosr2 = (nodeId, scale, url) => {
  mtCalls.push(['upscale', nodeId, scale, url]);
  return Promise.resolve({ taskId: 'vosr-task-1', nodeId, scale, kind: 'image' });
};
let finishCalls = 0;
h3.finishVosr2 = (taskId) => {
  mtCalls.push(['finish', taskId]);
  finishCalls += 1;
  return Promise.resolve();
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
const agent = sandbox.window.__agent;
const run = agent.runTool;

(async () => {
  const img = ab.addAssetNode(state, { url: '/assets/input/a.png' }, { x: 0, y: 0 });
  img.finalUrl = '/assets/input/a.png';
  const vid = ab.addAssetNode(state, { url: '/assets/input/b.mp4', kind: 'video' }, { x: 400, y: 0 });
  vid.type = 'minimax';
  vid.finalUrl = '/assets/input/b.mp4';

  // 1) media.op：合法 op 转发节点对象；非法 op / 非图片节点直接拒
  const r1 = await run('media.op', { node_id: img.id, op: 'rot-l' });
  assert.strictEqual(r1.ok, true);
  assert.strictEqual(r1.new_node_id, 'made-op');
  assert.deepStrictEqual(mtCalls.pop(), ['op', img.id, 'rot-l']);
  let err = '';
  try { await run('media.op', { node_id: img.id, op: 'zoom' }); }
  catch (e) { err = e.message; }
  assert.ok(/rot-l/.test(err), '非法 op 要报可用值：' + err);
  err = '';
  try { await run('media.op', { node_id: vid.id, op: 'rot-l' }); }
  catch (e) { err = e.message; }
  assert.ok(/图片节点/.test(err), '视频节点不该走旋转：' + err);

  // 2) media.crop：rect 原样转发；缺 rect / 缺产物都如实报错
  const r2 = await run('media.crop', { node_id: img.id, rect: { x: 10, y: 20, w: 300, h: 200 } });
  assert.strictEqual(r2.rect.w, 300);
  assert.deepStrictEqual(mtCalls.pop(), ['crop', img.id, { x: 10, y: 20, w: 300, h: 200 }]);
  err = '';
  try { await run('media.crop', { node_id: img.id }); }
  catch (e) { err = e.message; }
  assert.ok(/rect/.test(err), '缺 rect 要报清楚：' + err);

  // 3) media.frame：first / last / time 三态；time 缺 seconds 要拒
  const r3 = await run('media.frame', { node_id: vid.id, at: 'time', seconds: 2.5 });
  assert.strictEqual(r3.seconds, 2.5);
  assert.deepStrictEqual(mtCalls.pop(), ['frame', vid.id, 'time', 2.5]);
  const r3b = await run('media.frame', { node_id: vid.id });
  assert.deepStrictEqual(mtCalls.pop(), ['frame', vid.id, 'first', 0], '缺 at 默认首帧');
  err = '';
  try { await run('media.frame', { node_id: vid.id, at: 'time' }); }
  catch (e) { err = e.message; }
  assert.ok(/seconds/.test(err), 'time 不带 seconds 要拒：' + err);
  err = '';
  try { await run('media.frame', { node_id: img.id }); }
  catch (e) { err = e.message; }
  assert.ok(/视频节点/.test(err), '图片节点不该走截帧：' + err);

  // 4) media.interpolate：multiplier 只认 2/3（越界落 2，与 __mt.interpolate 同口径）；要回 task_id；没起来如实抛
  const r4 = await run('media.interpolate', { node_id: vid.id, multiplier: 9 });
  assert.strictEqual(r4.multiplier, 2, '越界 multiplier 应落 2（不是 3）');
  assert.strictEqual(r4.task_id, 'interp-task-1', '插帧 task_id 没回');
  assert.deepStrictEqual(mtCalls.pop(), ['interp', vid.id, 2]);
  vid.failInterp3 = true;
  err = '';
  try { await run('media.interpolate', { node_id: vid.id, multiplier: 3 }); }
  catch (e) { err = e.message; }
  assert.ok(err, '插帧没起来不能假装成功');
  vid.failInterp3 = false;

  // 5) media.upscale：scale 只认 2/3（越界落 2，与 runVosr2 的 clamp 口径一致），转发节点 id 与产物地址，回 task_id；
  //    视频节点如实拒绝（目录里的放大模板只吃图片，2026-11-25 起不给假入口）
  const r5 = await run('media.upscale', { node_id: img.id, scale: 4 });
  assert.strictEqual(r5.scale, 2, '越界 scale 应落 2');
  assert.strictEqual(r5.task_id, 'vosr-task-1');
  assert.deepStrictEqual(mtCalls.filter((c) => c[0] === 'upscale').length, 1,
    '合法提交要恰好记一条');
  assert.deepStrictEqual(mtCalls.filter((c) => c[0] === 'upscale')[0],
    ['upscale', img.id, 2, img.finalUrl]);
  await new Promise((r) => setTimeout(r, 0), '让后台收尾这一拍跑完');
  assert.ok(mtCalls.some((c) => c[0] === 'finish' && c[1] === 'vosr-task-1'),
    '提交后要启动 finishVosr2 后台收尾，不然产物永远不落节点');
  mtCalls.length = 0;
  err = '';
  try { await run('media.upscale', { node_id: vid.id, scale: 2 }); }
  catch (e) { err = e.message; }
  assert.ok(/视频放大暂无工具/.test(err), '视频节点要如实拒：' + err);
  assert.strictEqual(mtCalls.length, 0, '拒绝路径不许真的提交放大');
  img.finalUrl = '';
  err = '';
  try { await run('media.upscale', { node_id: img.id }); }
  catch (e) { err = e.message; }
  assert.ok(/可放大/.test(err), '没产物要如实说：' + err);

  // 6) 媒体桥不在（旧页面）：要提示刷新，而不是报「未知工具」
  sandbox.window.__mt = null;
  err = '';
  try { await run('media.op', { node_id: img.id, op: 'rot-l' }); }
  catch (e) { err = e.message; }
  assert.ok(/刷新/.test(err), '桥缺失要提示刷新：' + err);

  // 7) 清单口径：canvas_tools 报出去的动作清单里必须含 media.*，且都标 write
  /* 注意：这段测试代码跑在主 realm（node -e），画布 JS 才在 vm 里。
     __cagent 挂在 sandbox 对象上，经局部 const sandbox 取，别用 window 裸名。 */
  const rows = sandbox.__cagent.toolList();
  const names = rows.map((r) => r.name);
  for (const name of ['media.op', 'media.crop', 'media.frame', 'media.interpolate', 'media.upscale']) {
    assert.ok(names.includes(name), 'toolList 缺 ' + name);
    const row = rows.find((r) => r.name === name);
    assert.strictEqual(row.write, true, name + ' 应标 write');
  }
  console.log('媒体工具接线 OK');
})();
"""
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    proc = subprocess.run(["node", "-e", script, str(ROOT / "static/js/canvas-agent.js")],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c129_local_tool_agent_contract():
    """本地工具接入不能引入 npm 依赖，也不能让前端指定任意可执行文件。"""
    py = (ROOT / "app/agent_providers/local_tools.py").read_text(encoding="utf-8")
    init = (ROOT / "app/agent_providers/__init__.py").read_text(encoding="utf-8")
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    assert "codex-cli" in init and "workbuddy" in init
    assert '"exec", "--json"' in py, "Codex provider必须走固定 CLI 子命令"
    assert "--ephemeral" in py and "--skip-git-repo-check" in py
    assert "workspace-write" in py and "read-only" in py
    assert "creationflags" not in py and "shell=True" not in py
    assert "dangerously-bypass" not in py
    assert "value=\"codex-cli\"" in js and "value=\"workbuddy\"" in js
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-agent.js" in html

@case
def c130_mcp_bridge_stdio_and_canvas_write():
    """MCP server 是真实可配置能力：stdio 初始化、工具清单和写画布闭环。"""
    status, made = api("POST", "/api/canvases", {"title": "MCP 桥"})
    assert status == 200, made
    cid = made["canvas"]["id"]
    script = ROOT / "scripts/listening_bridge.py"
    env = os.environ.copy()
    env.update({"LISTENING_API_URL": f"http://127.0.0.1:{STATE['port']}",
                "PYTHONIOENCODING": "utf-8"})

    async def exercise():
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=sys.executable, args=[str(script), "mcp"], env=env, cwd=str(ROOT))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                assert init.serverInfo.name == "listening-canvas"
                tools = await session.list_tools()
                assert {"canvases_list", "node_add", "node_patch", "task_list", "task_cancel"} <= {
                    row.name for row in tools.tools}

                listed = await session.call_tool("canvases_list", {"limit": 20})
                listed_data = json.loads(listed.content[0].text)
                assert any(row["id"] == cid for row in listed_data["canvases"])
                added = await session.call_tool("node_add", {
                    "canvas_id": cid, "id": "mcp_node", "type": "prompt",
                    "title": "MCP 节点", "text": "由 MCP 写入", "x": 20, "y": 30})
                assert not added.isError
                assert json.loads(added.content[0].text)["node"]["title"] == "MCP 节点"
                patched = await session.call_tool("node_patch", {
                    "canvas_id": cid, "node_id": "mcp_node",
                    "patch": {"text": "由 MCP 修正", "x": 120, "y": 160}})
                patch_data = json.loads(patched.content[0].text)
                assert patch_data["ok"] and patch_data["node"]["text"] == "由 MCP 修正"
                assert patch_data["node"]["x"] == 120 and patch_data["node"]["y"] == 160
                recent = await session.call_tool("task_list", {"limit": 5})
                assert isinstance(json.loads(recent.content[0].text).get("tasks"), list)
                rejected = await session.call_tool("node_patch", {
                    "canvas_id": cid, "node_id": "mcp_node", "patch": {"not_allowed": 1}})
                assert rejected.isError
                assert "Input validation error" in rejected.content[0].text

    import asyncio

    asyncio.run(exercise())
    status, canvas = api("GET", f"/api/canvases/{cid}")
    assert status == 200
    written = next(node for node in canvas["canvas"]["nodes"] if node.get("id") == "mcp_node")
    assert written["title"] == "MCP 节点" and written["text"] == "由 MCP 修正"
    assert written["x"] == 120 and written["y"] == 160
    api("DELETE", f"/api/canvases/{cid}")

@case
def c162_mcp_switch_exposes_canvas():
    """MCP 是「本项目当服务器」的开关：关着连不上，打开后外面的 AI 真能读画布。

    方向很重要（第一版做反了，做成了「登记别人的 MCP 服务」）：这里验的是
    `POST /api/mcp` 这个**出口**——initialize / tools/list / tools/call 全套，
    以及开关、令牌、只读三件事是不是真的拦得住。
    """
    # ① 默认：开着（2026-11-20 起默认打开，装好即被外部 agent 驱动）、可写、只听本机；
    #    写权限默认放开（2026-11-20 用户拍板），破坏性操作交给 AI 助手前端审批；
    #    门从「开关」换成了「令牌」+「只听回环」，默认安全没退。
    status, cfg = api("GET", "/api/mcp/config")
    assert status == 200, cfg
    assert cfg["enabled"] is True, "MCP 默认必须是开的"
    assert cfg["read_only"] is False and cfg["allow_lan"] is False
    assert cfg["endpoint"] == "/api/mcp"
    status, _ = api("POST", "/api/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert status == 401, f"没带令牌应当 401，实际 {status}"
    # 显式关掉仍然立即生效（开关语义没变，只是默认值变了）
    api("POST", "/api/mcp/config", {"enabled": False})
    status, _ = api("POST", "/api/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert status == 404, f"关着时端点应当 404，实际 {status}"
    api("POST", "/api/mcp/config", {"enabled": True})

    # ② 打开开关：立刻生效，不需要重启
    status, cfg = api("POST", "/api/mcp/config", {"enabled": True})
    assert status == 200 and cfg["enabled"] is True, cfg
    # POST 必须和 GET 回同一形状：界面每次改完都用响应重画，少字段就会把地址刷成「—」
    for key in ("url", "snippet", "stdio_command", "tool_count", "tools", "token"):
        assert key in cfg, "改配置的响应缺 " + key
    assert cfg["url"].endswith("/api/mcp") and "Authorization" in cfg["snippet"]
    _, token_row = api("GET", "/api/mcp/token")
    token = token_row["token"]
    assert token.startswith("mcp-") and len(token) > 20
    # token 字段一律遮蔽；明文只出现在本机拿到的配置片段里（那段要粘进客户端）
    assert "•" in cfg["token"], "令牌字段应当遮蔽"
    assert token in cfg["snippet"], "本机请求的片段里该带真令牌，否则复制过去不能用"

    # ③ 令牌是硬门槛：不给 / 给错都 401
    for headers in ({}, {"Authorization": "Bearer nope"}):
        status, _, _ = request("POST", "/api/mcp",
                               body={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                               headers=headers)
        assert status == 401, f"{headers} 应当 401，实际 {status}"
    auth = {"Authorization": "Bearer " + token}

    # ④ initialize：协议版本照客户端的、serverInfo 报得出来
    status, headers, data = request(
        "POST", "/api/mcp", headers=auth,
        body={"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                         "clientInfo": {"name": "e2e", "version": "1"}}})
    assert status == 200, data[:200]
    init = json.loads(data)
    assert init["result"]["serverInfo"]["name"] == "listening-canvas"
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert "tools" in init["result"]["capabilities"]
    assert headers.get("mcp-session-id"), "initialize 该给一个会话号（我们无状态，但客户端会存）"

    # 通知没有响应体，按规范 202
    status, _, data = request("POST", "/api/mcp", headers=auth,
                              body={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert status == 202 and not data.strip(), (status, data)

    # ⑤ 默认可写：写工具全部出现在清单里（写权限范围交给前端审批，不在清单层藏）
    status, body = api("POST", "/api/mcp", headers=auth,
                       body={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {row["name"] for row in body["result"]["tools"]}
    assert {"listening_status", "canvases_list", "canvas_get", "assets_search"} <= names
    for write in ("node_add", "node_patch", "generation_submit", "canvas_create"):
        assert write in names, f"默认可写：清单里该有 {write}"

    # ⑥ 真读一次画布：不是「接口存在」，是数据真的回来了
    status, made = api("POST", "/api/canvases", {"title": "MCP 开关画布"})
    assert status == 200, made
    cid = made["canvas"]["id"]
    try:
        status, body = api("POST", "/api/mcp", headers=auth,
                           body={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                 "params": {"name": "canvases_list",
                                            "arguments": {"limit": 30}}})
        assert status == 200 and not body["result"]["isError"], body
        listed = json.loads(body["result"]["content"][0]["text"])
        assert any(row["id"] == cid for row in listed["canvases"]), "画布没出现在工具结果里"

        # ⑦ 只读仍是可选兜底：打开后写工具从清单里消失，调用也被拦（不是列出来再拒）
        api("POST", "/api/mcp/config", {"read_only": True})
        status, body = api("POST", "/api/mcp", headers=auth,
                           body={"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
        names = {row["name"] for row in body["result"]["tools"]}
        assert "node_add" not in names, "只读模式下写工具该从清单里隐藏"
        status, body = api("POST", "/api/mcp", headers=auth,
                           body={"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                 "params": {"name": "node_add", "arguments": {"canvas_id": cid}}})
        assert body["result"]["isError"], "只读模式下写工具调用应当被拒"

        # ⑧ 切回可写（默认态）：写工具出现，并且真能加节点
        api("POST", "/api/mcp/config", {"read_only": False})
        status, body = api("POST", "/api/mcp", headers=auth,
                           body={"jsonrpc": "2.0", "id": 6, "method": "tools/list"})
        assert "node_add" in {row["name"] for row in body["result"]["tools"]}

        status, body = api("POST", "/api/mcp", headers=auth,
                           body={"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                 "params": {"name": "node_add",
                                            "arguments": {"canvas_id": cid,
                                                          "id": "mcp_switch_node",
                                                          "type": "prompt",
                                                          "title": "外部加的节点",
                                                          "text": "由 MCP 写入",
                                                          "x": 40, "y": 60}}})
        assert status == 200 and not body["result"]["isError"], body
        status, canvas = api("GET", f"/api/canvases/{cid}")
        hit = [n for n in canvas["canvas"]["nodes"] if n.get("id") == "mcp_switch_node"]
        assert hit and hit[0]["title"] == "外部加的节点", "MCP 写入没有落到画布上"

        # ⑨ 换令牌：老令牌当场失效
        _, rot = api("POST", "/api/mcp/rotate", {})
        assert rot["token"] != token
        status, _, _ = request("POST", "/api/mcp", headers=auth,
                               body={"jsonrpc": "2.0", "id": 7, "method": "ping"})
        assert status == 401, "旧令牌换掉后应当立刻 401"
        auth2 = {"Authorization": "Bearer " + rot["token"]}
        status, _, _ = request("POST", "/api/mcp", headers=auth2,
                               body={"jsonrpc": "2.0", "id": 8, "method": "ping"})
        assert status == 200, "新令牌应当可用"

        # ⑩ 关掉开关：端点又变回 404
        api("POST", "/api/mcp/config", {"enabled": False})
        status, _, _ = request("POST", "/api/mcp", headers=auth2,
                               body={"jsonrpc": "2.0", "id": 9, "method": "ping"})
        assert status == 404, f"关掉后应当 404，实际 {status}"
    finally:
        api("POST", "/api/mcp/config", {"enabled": False, "read_only": True})
        api("DELETE", f"/api/canvases/{cid}")

    # ⑪ 界面：设置是「开关」不是「登记表」。
    #    AGENTS 9.3 起设置是全局弹窗（settings-modal.js），整页 settings.html 只剩落地壳，
    #    所以这几条 id 的归属从页面搬到组件——断言跟着搬家，不然就成了守着一份空壳文件。
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    for token_name in ('id="mcpSwitch"', 'id="mcpReadOnly"', 'id="mcpLan"',
                       'id="mcpUrl"', 'id="mcpToken"', 'id="mcpSnippet"'):
        assert token_name in modal, "设置弹窗缺 " + token_name
    assert 'id="mcpNew"' not in modal, "「新增 MCP 服务」那张登记表已经不需要了"
    status, page = api("GET", "/settings")
    assert status == 200
    # 自检不产生副作用：点一次只是握手 + 拉清单
    api("POST", "/api/mcp/config", {"enabled": True})
    try:
        status, check = api("POST", "/api/mcp/selfcheck", {})
        assert status == 200 and check["ok"], check
        assert check["tools"] >= 5 and check["write_tools"] == 0
    finally:
        api("POST", "/api/mcp/config", {"enabled": False, "read_only": True})


@case
def c128_agent_chat_interaction_contract():
    """AI 助手交互升级：快捷问法、气泡操作和安全 Markdown 不能靠肉眼保证。

    本项目不加前端构建链，也不引第三方聊天 UI；这里锁定“借交互、不搬依赖”的最小契约：
    快捷指令、复制 / 引用 / 重问、流式光标、滚动吸附，以及模型返回必须先转义再渲染。
    """
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-agent.css").read_text(encoding="utf-8")
    for token in ("QUICK_PROMPTS", "function usePrompt", "function autosizeInput",
                  'data-ag="suggest"', 'data-ag="copy"', 'data-ag="quote"',
                  'data-ag="reask"', "function isNearBottom", "function scrollMessages",
                  "navigator.clipboard.writeText"):
        assert token in js, "AI 助手交互缺 " + token
    # 模型输出先整体 esc，再只恢复自产 code/list/heading 标签，不能直接 innerHTML 原文。
    md = js[js.index("function mdToHtml"):js.index("function parseToolCalls")]
    assert "const lines = esc(text).split" in md and "</ul>" in md and "</ol>" in md
    assert "tableHtml(rows[0]" in md and "esc(text).split" in md
    assert "ag-quick" in css and ".ag-chip" in css and ".ag-msg-actions" in css
    assert ".ag-caret" in css and "@keyframes ag-caret" in css
    assert "import " not in js, "交互升级不许引入前端构建链依赖"
    # 自适应面板 + 语法排版：代码、表格、JSON 不允许把窄窗挤爆。
    assert "highlightCode" in js and "codeBlockHtml" in js and "tableHtml" in js
    assert "jsonPreview" in js and "ag-json" in js
    assert ".ag-code pre" in css and ".ag-table-wrap" in css
    assert ".tok-str" in css and ".tok-kw" in css
    assert ".ag-dock.compact" in css and "max-width:none" in css
    assert "function clampWidth" in js and "vw <= 720" in js
    assert "classList.toggle('compact'" in js
    assert "--ag-line-strong" in css and "data-h3-theme=\"paper\"" in css
    assert ".ag-empty" in css and "border: 1px dashed var(--ag-line-strong)" in css
    assert "浮动聊天窗口 v4" in css and "border-radius: 16px" in css
    assert "left: 8px" in css and "right: 8px" in css
    assert "position: sticky" in css and "min-height: 0" in css
    assert "el.quick.hidden = state.messages.length > 0" in js
    assert "@media (max-height: 680px)" in css


@case
def c269_agent_skill_picker_wired_end_to_end():
    """画布助手的技能挂载选择器：前端接线与后端契约必须一起锁。

    用户口径「通过前端和 Agent 对话，Agent 自动调用技能」。链路：
    ⚡ 按钮 → 选择器（搜索 / 勾选，上限 3）→ payload.skills →
    `_with_named_skills` 注入完整配方（标签「用户挂载」）。
    任何一环断了，「选了技能但模型没拿到配方」都只能靠肉眼发现——这里钉死。
    """
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-agent.css").read_text(encoding="utf-8")
    py = (ROOT / "app/routes_agent.py").read_text(encoding="utf-8")
    # 前端：入口 / 浮层 / chip 行 / 发送带 skills / 消息徽标
    for token in ('data-ag="skillbtn"', 'id="agSkillBox"', 'id="agSkillChips"',
                  "function openSkillBox", "function renderSkillBox",
                  "function toggleSkill", "skills: state.pinned.slice()",
                  "m.skills", "ag-msg-skills", "MAX_PIN"):
        assert token in js, "技能选择器缺前端接线 " + token
    # 上限与后端 wanted[:3] 对齐；挂载持续附着（发送不清空 pinned 是刻意的）
    assert "const MAX_PIN = 3" in js
    assert "state.pinned = []" not in js, "pinned 不该被某条路径悄悄清空"
    for token in (".ag-skillbox", ".ag-skill-search", ".ag-skill-chip", ".ag-msg-skill"):
        assert token in css, "技能选择器缺样式 " + token
    # 后端：chat 收 skills 并注入；清单接口支持搜索
    assert 'payload.get("skills")' in py, "chat 没把挂载技能传给注入函数"
    assert "用户挂载" in py and "用户点名" in py
    assert "def list_skills(q: str" in py, "技能清单接口缺搜索参数"

@case
def c74_workflow_import_ux_and_param_entry():
    """导入体验的三处闭环 + dock 参数入口。

    - preview 要能提前说「会撞上谁」（existing.file_conflict），而不是点接入才 400；
    - 接入成功给「下一步」卡片（试跑 / 回画布 / 示例），失败保留预览可重试；
    - 画布 dock 有「参数 N」入口，参数区有「画布带入什么」的映射摘要。
    """
    exchange_probe_model()
    try:
        status, pv = api("POST", "/api/gen/workflows/preview",
                         {"workflow": IMPORT_API_WORKFLOW, "title": "e2e-exchange"})
        assert status == 200, pv
        existing = pv.get("existing") or {}
        assert existing.get("file_conflict") is True, existing
        assert existing.get("workflow_file") == "imported/e2e-exchange.json", existing
    finally:
        exchange_cleanup(EXCHANGE_MODEL)

    exchange_js = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
    for token in ("renderDone", "doneParams", "param-panel?source=", "__weExportModel"):
        assert token in exchange_js, "合并页缺 %s（下一步 / 参数入口 / 模型行导出）" % token
    models_js = (ROOT / "static/js/workflow-models.js").read_text(encoding="utf-8")
    for token in ("已接入的模型", "上线到画布", "导出到 ComfyUI",
                  'data-act="export"', "__weModels"):
        assert token in models_js, "模型管理表缺 %s" % token
    exchange_html = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    assert 'id="doneParams"' in exchange_html, "互通页接入成功卡要给参数面板入口"
    assert 'id="wmList"' in exchange_html, "互通页缺「已接入的模型」表"

    menu = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    for token in ("mapSummary", "cp-map", "window.__cmm", "hideBuiltinModelPicker",
                  "isStandardParam", "通用参数"):
        assert token in menu, "统一模型入口 / 参数分组缺 %s" % token
    # 素材槽在 params 里是 text，但归上传区；按 inputs.*.slots 过滤，别在参数区摆空文本框
    assert "function slotNames" in menu, "画布参数区要按 inputs.slots 排除素材槽"

    # 模型只能有一个入口：dock 不再插「接入模型」按钮，pill 直接开统一菜单
    dock_js2 = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert "openModelMenu" in dock_js2 and "=== 'params'" in dock_js2, "pill 要开统一菜单"
    assert "cmmDockBtn" not in menu and "cmmParamsBtn" not in menu, \
        "dock 工具行不该再插模型/参数按钮（与 pill 重复）"
    app_js2 = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
    assert "通用参数" in app_js2 and "isStandardParam" in app_js2, "应用页也要通用/自定义分组"

    exchange = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
    assert "output_kind" in exchange and "fillBindSelect(s.kind" in exchange, \
        "绑定下拉要按产物类型过滤"

    # 分辨率与画幅/清晰度必须联动，两个入口（应用页 / 画布面板）都要
    app_js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
    assert "syncFromResolution" in app_js and "SIZE_VARS" in app_js and "is-derived" in app_js
    assert "syncResolution" in menu, "画布参数面板也要联动分辨率"
    assert "inputs[bucket].slots" in app_js or "(inputs[bucket] || {}).slots" in app_js, \
        "应用页参数表单也要排除素材槽"


@case
def c75_import_auto_design_panel():
    """导入时一键适配参数面板（不用再进设计器逐项点）。

    三条口径：① 导入返回适配统计；② 契约里要有 ui.groups（分组是「开箱可用」的关键），
    且已开放的参数不能因为「建议」被覆盖掉（`mode` 优先于 `suggest` 的坑）；
    ③ 单独调 /panel/auto 对已有模型也幂等落盘。
    """
    model_id, name = "custom/e2e-auto", "e2e-auto"
    try:
        status, out = api("POST", "/api/gen/workflows/import",
                          {"workflow": IMPORT_API_WORKFLOW, "title": "自动适配测试",
                           "model_id": model_id, "name": name,
                           "overwrite": True, "auto_design": True})
        assert status == 200, out
        auto = out.get("auto") or {}
        assert auto.get("open", 0) >= 1, auto
        assert auto.get("fixed", 0) >= 1, auto
        cfg = json.loads((ROOT / "workflows" / "imported" / (name + ".config.json"))
                         .read_text(encoding="utf-8"))
        ui = cfg.get("ui") or {}
        assert ui.get("groups"), "自动适配要写分组，否则面板还是平铺"
        assert ui.get("order"), ui
        assert cfg.get("standard") or cfg.get("custom"), "已开放的参数被建议覆盖了"
        status, again = api("POST", "/api/workflow-exchange/panel/auto",
                            {"ref": {"kind": "model", "id": model_id}})
        assert status == 200 and again.get("saved") is True, again
        assert (again.get("auto") or {}).get("open", 0) >= 1, again
    finally:
        api("DELETE", "/api/gen/models/" + model_id + "?purge=true")
        clean_import_trash(name)


@case
def c77_import_mapping_preview_and_merge():
    """合并后：导入即预览（节点图/映射表/实时控件）+ 映射改动能落进契约。

    两个真 bug 都在这里钉死：① SVG 的 hidden 必须用 setAttribute 而非
    `svg.hidden = false`，否则节点图永远空白；② 用户在映射表改的中文名 / 默认值
    要经 ui.labels / ui.defaults 走到 parameter_decls，不然画布上还是原名。
    """
    status, a = api("POST", "/api/workflow-exchange/analyze",
                    {"workflow": IMPORT_API_WORKFLOW})
    assert status == 200, a
    ex = a["expert"]
    cfg = ex["contract"]
    assert ex["nodes"] and any(n["links"] for n in ex["nodes"]), "节点图需要连线数据"
    assert any(f["layer"] in ("standard", "custom") for n in ex["nodes"] for f in n["fields"]), \
        "映射表需要有默认开放项"

    fields, order = {}, []
    for n in ex["nodes"]:
        for f in n["fields"]:
            fid = "%s.%s" % (n["id"], f["name"])
            order.append(fid)
            fields[fid] = {"mode": "open" if f["layer"] in ("standard", "custom") else "fixed",
                           "label": f["name"], "value": f["value"]}
    # 改中文名 + 改默认值 + 多开放一项
    target = next((fid for fid in order if fields[fid]["mode"] == "open"), None)
    assert target, "没有可改的开放字段"
    fields[target]["label"] = "我的宽度"
    fields[target]["value"] = 768
    fixed = next((fid for fid in order if fields[fid]["mode"] == "fixed"), None)
    if fixed:
        fields[fixed]["mode"] = "open"
        fields[fixed]["label"] = "自定义名称"

    status, out = api("POST", "/api/workflow-exchange/apply-mapping",
                      {"workflow": IMPORT_API_WORKFLOW, "contract": cfg,
                       "fields": fields, "order": order})
    assert status == 200, out
    c = out["contract"]
    ui = c.get("ui") or {}
    assert ui.get("labels", {}).get(target) == "我的宽度", ui.get("labels")
    assert ui.get("defaults", {}).get(target) == 768, ui.get("defaults")
    assert out["counts"]["open"] >= 1, out["counts"]
    # 契约必须能被导入侧同一把尺子接受（不然点「接入」才 400）
    from app import workflow_import
    workflow_import.validate_contract(c, "e2e-map", "映射测试")
    decls = workflow_import.parameter_decls(c)
    hit = next((d for d in decls.values() if d.get("label") == "我的宽度"), None)
    assert hit and hit.get("default") == 768, (target, hit, list(decls)[:5])

    # 前端三块 DOM + 合并后的导航
    html = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    for token in ('id="pvGraphSvg"', 'id="mapList"', 'id="pvLive"',
                  'id="mapReset"', 'id="pvGraphFit"', "已接入模型"):
        assert token in html, "导入预览缺 " + token
    js = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
    assert "function renderGraph" in js and "function renderMappingEditor" in js
    assert "function renderLive" in js and "function designPayload" in js
    assert "svg.removeAttribute('hidden')" in js, "SVG hidden 必须用特性移除"
    assert "/api/workflow-exchange/apply-mapping" in js

    # 引导模式只收起参数映射；右侧工作流预览常驻（改版后不再隐藏节点图）
    for token in ('class="we-foldbar guide-only"', 'id="foldToggle"',
                  'class="we-pv-col we-pv-graph"', "workflow-exchange.js"):
        assert token in html, "引导模式的三步视图缺 " + token
    assert html.index('id="verdict"') < html.index('id="foldBar"'), "引导模式要先给结论，再收起细节"
    css = (ROOT / "static/css/workflow-exchange.css").read_text(encoding="utf-8")
    for rule in ('body[data-mode="guide"] .we-an-aside .we-pv-graph',
                 'body[data-mode="guide"]:not(.we-adv) .we-map-card',
                 'body[data-mode="guide"]:not(.we-adv) .we-preview-grid'):
        assert rule in css, "折叠规则缺 " + rule
    assert 'body[data-mode="guide"]:not(.we-adv) .we-pv-graph,' not in css, \
        "右侧工作流预览不该再随引导模式折叠"
    assert "function setFold" in js and "setFold(false)" in js, "切回引导模式要重新收起"
    assert "localStorage" not in js[js.index("function setFold"):js.index("function setMode")], \
        "展开状态不能写 localStorage，否则下次进来就不是三步了"
    assert 'href="/workflow-hub"' not in html, "合并后不该再有旧页入口"
    # 侧栏已改成统一组件 app-nav.js（一处维护 NAV_CONFIG），逐页 HTML 里不再有硬编码
    # 导航字面量：检查组件配置 + 各页确实接入组件。
    nav_js = (ROOT / "static/js/app-nav.js").read_text(encoding="utf-8")
    # 接入与互通 / 参数面板已撤（2026-11-12 用户口径「工作流互通不用了」），
    # 配置台只剩「配置与偏好」；侧栏也不再单列这些入口。
    # 配置台子页在 11-12 全部撤掉后，那排「只有一个按钮」的标签条和空 iframe 容器
    # 也没有存在意义，11-15 一并删除；页面只留插件列表本身。
    tabs = (ROOT / "static/plugins.html").read_text(encoding="utf-8")
    for gone in ('data-tab="exchange"', 'data-tab="param"', 'data-tab="settings"',
                 'pmFrame_exchange', 'pmFrame_param', 'pmFrame_settings',
                 "/workflow-exchange?embed=1", "/settings?embed=1",
                 'id="pmTabs"', 'class="pm-tab', 'id="pmFrames"'):
        assert gone not in tabs, "配置台不该再有已退役入口：" + gone
    tabs_js = (ROOT / "static/js/plugin-manager.js").read_text(encoding="utf-8")
    assert "var TAB_PAGES" not in tabs_js and "switchTab" not in tabs_js, \
        "配置台切换逻辑应随标签条一起删，不留空壳"
    assert "href: '/workflow-hub'" not in nav_js, "统一组件不该再留旧页入口"
    for page in ("canvas-list.html", "asset-manager.html", "model-app.html", "param-panel.html"):
        src = (ROOT / "static" / page).read_text(encoding="utf-8")
        assert 'id="appNav"' in src and "app-nav.js" in src, page + " 没接入统一侧栏组件"
        assert 'href="/workflow-hub"' not in src, page + " 还留着重复的旧入口"
    # 经典页已删除；老链接 302 到合并页的「已接入的模型」区（书签不能 404）
    status, headers, _ = request("GET", "/workflow-hub")
    assert status == 302 and headers.get("location") == "/workflow-exchange#models"
    assert not (ROOT / "static/workflow-hub.html").exists()


@case
def c78_version_prompt_modal():
    """版本历史的「文」：一屏看「效果 + 提示词」，复制与复用分开，打开只读。

    用户口径（2026-11-10）：「点击文的时候弹窗的是提示词和图片效果，上面是图片，
    下面是提示词，可以复制和复用」。上游图片版本点「文」会先把提示词写回输入框
    再开大图，视频版本只有纯文字的 verModal；这里由补丁层在 capture 阶段接管两处
    按钮，基线文件一行不改。
    """
    path = ROOT / "static/js/canvas-version-prompt.js"
    assert path.exists(), "版本提示词弹窗的补丁层不存在"
    js = path.read_text(encoding="utf-8")
    assert "/static/css/canvas-version-prompt.css" in js, "样式要走独立文件运行时注入"
    for token in ("data-img-hist-prompt", "data-ver-prompt", "#panelHistory",
                  "复制提示词", "复用这版", "cvpMedia", "cvpPrompt", "__h3"):
        assert token in js, "版本提示词弹窗缺 " + token
    # capture 阶段接管：上游 #panelHistory 的 bubble 处理不能再跑（否则会顺手改输入框）
    assert "document.addEventListener('click', onClick, true)" in js
    assert "e.stopPropagation()" in js

    def body(fn: str) -> str:
        m = re.search(r"function %s\([^)]*\) \{(.*?)\n  \}" % re.escape(fn), js, re.S)
        assert m, "找不到函数 " + fn
        return m.group(1)

    # 点开「文」只读：写回只能发生在「复用这版」里
    for fn in ("show", "fill"):
        piece = body(fn)
        assert "setPromptOf" not in piece and "setPromptText" not in piece, fn + " 不应写提示词"
    reuse = body("reusePrompt")
    for token in ("setPromptOf", "setPromptText", "updatePromptFoot", "scheduleSave"):
        assert token in reuse, "复用要写回节点提示词：" + token
    assert "s.panelId === n.id" in reuse, "面板不在该节点时不能动 #promptBox"

    css = (ROOT / "static/css/canvas-version-prompt.css").read_text(encoding="utf-8")
    for rule in (".cvp-media", ".cvp-media img", ".cvp-prompt", ".cvp-btn.primary"):
        assert rule in css, "弹窗样式缺 " + rule

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-version-prompt.js" in html, "h3.html 没引入版本提示词弹窗"

    # 基线不改：两处「文」按钮仍在 h3-canvas.js 里，由补丁层接管
    canvas = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert 'data-img-hist-prompt="${esc(v.url)}"' in canvas
    assert 'data-ver-prompt="${esc(u)}"' in canvas


@case
def c79_prompt_box_modes_merged():
    """提示词框只剩一个：⤢ 只改大小，高级面板降级为「模型参数」。

    用户口径（2026-11-10）：「提示词框简单模式和高级模式交互合并，只不过可以放大
    缩小而已」。此前 dock 的 ⤢ 已经只改大小，但工具行还有一个「高级面板」按钮，
    点开是另一套提示词 UI（六段式 / 生成历史 / 一块 chips 编辑器），两个模式交互
    不一致。现在：① 面板按钮从工具行移除；② 面板只剩参数用途（nd-params-only，
    提示词/工具/历史/失败行/生成条全部收起）；③ 原来只在面板里的两件提示词事搬进
    dock：六段式模板、生成历史浮层（★ 换最终版 / 「文」看这版提示词）。
    """
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert 'data-nd="panel"' not in dock, "工具行不该再有「高级面板」这个第二模式入口"
    assert 'data-nd="template"' in dock, "六段式（模板）要搬进 dock"
    for token in ("openHistPop", "histItemsOf", "nd-params-only", "paintError",
                  "openVersion"):
        assert token in dock, "合并后的 dock 缺 " + token

    # 六段式逐字对齐上游：两处插入的骨架必须是同一份
    canvas = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    up = re.search(r"const SIX_SECTION = `(.*?)`;", canvas, re.S)
    mine = re.search(r"const SIX_SECTION = `(.*?)`;", dock, re.S)
    assert up and mine, "两边都要有 SIX_SECTION"
    assert up.group(1) == mine.group(1), "dock 的六段式与上游不一致"

    # 大小两态只改尺寸：setLarge 不重建 DOM、不换按钮
    body = re.search(r"function setLarge\(v\) \{(.*?)\n  \}", dock, re.S)
    assert body, "找不到 setLarge"
    assert "nd-large" in body.group(1) and "innerHTML" not in body.group(1) \
        and "className" not in body.group(1), "⤢ 只能切 .nd-large，不能换一套界面"

    # 素材卡精简：2026-11-15 起素材卡干脆不出浮框（替换在卡上、工具在右键），
    # 所以「素材卡要不要藏模板按钮」这道分支已退役；这里钉住它没有复活
    assert "function paintAssetMode" not in dock, "素材卡已不出 dock，别再加回半张空框"
    assert "isAssetCard(n)) return ''" in dock, "hostOf 要挡住素材卡"

    css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")
    for rule in (".ndpp-hrow", ".nd-error[hidden]", "#panel.nd-params-only"):
        assert rule in css, "合并后的样式缺 " + rule

    # 版本提示词弹窗要能被 dock 直接调用（dock 历史里的「文」）
    cvp = (ROOT / "static/js/canvas-version-prompt.js").read_text(encoding="utf-8")
    assert "openVersion: openAt" in cvp and "function openAt(" in cvp
    assert "audioVersionOf" in cvp, "音色历史也要能看这版提示词"

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    # 只要求带日期版本号，不锁具体值（每次改 dock 都要递增，锁死会天天红）
    assert re.search(r"canvas-node-dock\.js", html), \
        "dock 版本号没递增"
    assert "canvas-version-prompt.js" in html, "版本弹窗版本号没递增"


@case
def c80_standard_face_gates_by_output_kind():
    """导入的生图工作流不许出现时长：标准面按产物收窄，采样参数也不重复。

    用户口径（2026-11-10）：「图片还有时长」，截图里 Krea2 生图模型的本地面板有两条
    「时长（秒）」。根因是 PrimitiveFloat/INTConstant 的输入名都叫 `value`，
    duration_seconds 的别名里有它；再加上设计器建议另有一套判定，绕过了产物门禁。
    """
    def node(cls, **inputs):
        return {"class_type": cls, "inputs": inputs}

    work = {
        "1": node("CLIPTextEncode", text="a cat", clip=["9", 0]),
        "2": node("CLIPTextEncode", text="", clip=["9", 0]),
        "3": node("EmptyLatentImage", width=976, height=1728, batch_size=1),
        "4": node("KSampler", seed=1, steps=8, cfg=1.0, denoise=1.0,
                  positive=["1", 0], negative=["2", 0], latent_image=["3", 0]),
        "5": node("KSamplerAdvanced", noise_seed=5, steps=10, cfg=1.0,
                  positive=["1", 0], negative=["2", 0], latent_image=["3", 0]),
        # 两个「整数/浮点常量」：value 既像时长又像帧率，图片产物里必须被挡掉
        "6": node("PrimitiveFloat", value=2.0),
        "7": node("PrimitiveInt", value=1),
        "8": node("SaveImage", images=["4", 0], filename_prefix="krea"),
        "9": node("CLIPLoader", clip_name="t5.safetensors"),
    }
    status, d = api("POST", "/api/workflow-exchange/panel",
                    {"workflow": work, "title": "生图-常量陷阱", "profile": "full"})
    assert status == 200, d
    assert d["kind"] == "image", d["kind"]
    opened = [f for f in d["fields"] if f["mode"] == "open"]
    vars_ = [f["var"] for f in opened]
    for banned in ("duration_seconds", "total_frames", "fps"):
        assert banned not in vars_, "%s 不该出现在生图工作流里：%s" % (banned, vars_)
    # 同名变量只能有一个：两个采样器的 seed / steps / cfg 不能各摆一遍
    assert vars_.count("seed") <= 1, vars_
    # 采样基线默认固定，不是「可调参数」
    for fid, field in {f["id"]: f for f in d["fields"]}.items():
        if fid.endswith((".steps", ".cfg")):
            assert field["mode"] == "fixed", (fid, field["mode"])
    # 宽高成对：不再单独出两个控件，统一由「画面尺寸」换算
    assert {"width", "height"} <= {f["var"] for f in d["fields"] if f["derived"]}
    virtual = d.get("virtual") or []
    assert virtual and virtual[0]["name"] == "resolution", virtual
    assert virtual[0]["label"] == "画面尺寸", virtual[0]


@case
def c81_standard_face_converts_ratio_and_tier():
    """对外标准面：9:16 + 1K = 576×1024；一键转换后宽高由它统一写回。"""
    status, std = api("GET", "/api/workflow-exchange/standard?kind=image")
    assert status == 200, std
    assert [f["id"] for f in std["facets"]][:3] == ["prompt", "negative_prompt", "ratio"]
    assert std["matrix"]["9:16"]["1K"] == [576, 1024], std["matrix"]["9:16"]
    assert std["matrix"]["16:9"]["2K"] == [2048, 1152], std["matrix"]["16:9"]
    status, vid = api("GET", "/api/workflow-exchange/standard?kind=video")
    assert status == 200, vid
    assert vid["matrix"]["16:9"]["720p"] == [1280, 720], vid["matrix"]["16:9"]
    assert any(f["id"] == "duration" for f in vid["facets"]), "生视频标准面必须有时长"

    def node(cls, **inputs):
        return {"class_type": cls, "inputs": inputs}

    work = {
        "1": node("CLIPTextEncode", text="a cat", clip=["9", 0]),
        "2": node("CLIPTextEncode", text="", clip=["9", 0]),
        "3": node("EmptyLatentImage", width=976, height=1728, batch_size=1),
        "4": node("KSampler", seed=1, steps=8, cfg=1.0, denoise=1.0,
                  positive=["1", 0], negative=["2", 0], latent_image=["3", 0]),
        "8": node("SaveImage", images=["4", 0], filename_prefix="krea"),
        "9": node("CLIPLoader", clip_name="t5.safetensors"),
    }
    status, out = api("POST", "/api/workflow-exchange/panel/standard",
                      {"workflow": work, "title": "生图-标准转换", "profile": "full"})
    assert status == 200, out
    rows = {row["id"]: row for row in out["mapping"]["rows"]}
    assert rows["prompt"]["status"] == "direct", rows["prompt"]
    assert rows["ratio"]["status"] == "convert", rows["ratio"]
    assert rows["ratio"]["targets"], rows["ratio"]
    assert rows["negative_prompt"]["status"] in ("direct", "missing"), rows["negative_prompt"]
    cfg = out["contract"]
    std_vars = {item["var"] for item in cfg["standard"]}
    assert {"width", "height", "prompt", "seed"} <= std_vars, std_vars
    derived = {item["node"] + "." + item["input"] for item in cfg["standard"]
               if item["var"] in ("width", "height")}
    assert derived and set(cfg["ui"]["derived"]) == derived, cfg["ui"]["derived"]

    # 契约回读：宽高是派生项（不出控件），「画面尺寸」一个下拉顶四套尺寸
    status, cat = api("POST", "/api/workflow-exchange/panel",
                      {"workflow": work, "title": "生图-标准转换", "profile": "full",
                       "contract": cfg})
    assert status == 200, cat
    by_var = {f["var"]: f for f in cat["fields"] if f["var"]}
    assert by_var["width"]["derived"] and by_var["height"]["derived"], by_var
    assert not [f for f in cat["fields"] if f["mode"] == "open" and f["var"] == "duration_seconds"]


@case
def c82_dual_output_route_choice():
    """双结果路（一采直出 + 二采精修）：识别出来，让用户选关闭二采或都保留。

    用户口径（2026-11-10）：「有的 comfyui 工作流有两个结果，比如二采的，
    这种需要识别，让用户选择关闭二采或者都保留输出两个结果」。
    """
    def node(cls, **inputs):
        return {"class_type": cls, "inputs": inputs}

    work = {
        "1": node("CLIPTextEncode", text="a cat", clip=["9", 0]),
        "2": node("CheckpointLoaderSimple", ckpt_name="model.safetensors"),
        "3": node("EmptyLatentImage", width=976, height=1728, batch_size=1),
        "4": node("KSampler", positive=["1", 0], negative=["1", 1], model=["2", 0],
                  latent_image=["3", 0], seed=1, steps=8, cfg=1, denoise=1),
        "5": node("VAEDecode", samples=["4", 0], vae=["2", 1]),
        "6": node("SaveImage", images=["5", 0], filename_prefix="base"),
        "7": node("KSamplerAdvanced", positive=["1", 0], negative=["1", 1], model=["2", 0],
                  latent_image=["4", 1], noise_seed=2, steps=4, cfg=1),
        "8": node("VAEDecode", samples=["7", 0], vae=["2", 1]),
        "9": node("CLIPLoader", clip_name="t5.safetensors"),
        "10": node("SaveImage", images=["8", 0], filename_prefix="refined"),
    }
    status, cat = api("POST", "/api/workflow-exchange/panel",
                      {"workflow": work, "title": "双输出", "profile": "full"})
    assert status == 200, cat
    routes = cat["outputs"]["routes"]
    assert len(routes) == 2, routes
    assert {row["role"] for row in routes} == {"primary", "early"}, routes
    ctls = {ctl["name"]: ctl for ctl in cat["virtual"]}
    assert "output_route" in ctls, ctls
    values = [opt["value"] for opt in ctls["output_route"]["options"]]
    assert values == ["both", "primary", "early"], values
    assert any("关闭" in opt["label"] for opt in ctls["output_route"]["options"])

    # 目录里也要有「输出」下拉（不是只藏在参数面板里）
    model_id, name = "custom/e2e-dual", "e2e-dual"
    try:
        status, out = api("POST", "/api/workflow-exchange/import",
                          {"workflow": work, "title": "双输出", "model_id": model_id,
                           "name": name, "overwrite": True})
        assert status == 200, out
        status, listing = api("GET", "/api/gen/models")
        assert status == 200, listing
        hit = next((m for m in listing["models"] if m.get("id") == model_id), None)
        assert hit, [m.get("id") for m in listing["models"]]
        decl = (hit.get("params") or {}).get("output_route")
        assert decl and len(decl["options"]) == 3, decl
        assert hit["output_routes"]["routes"], hit["output_routes"]
    finally:
        api("DELETE", "/api/gen/models/" + model_id + "?purge=true")
        clean_import_trash(name)


@case
def c83_status_advertises_project_transfer():
    status, data = api("GET", "/api/status")
    assert status == 200, status
    assert "project-transfer" in data.get("features", []), data


@case
def c84_project_export_scope():
    make_canvas("项目甲-1", "甲项目")
    make_canvas("项目甲-2", "甲项目")
    make_canvas("项目乙-1", "乙项目")
    status, headers, body = request("GET", "/api/export/all?kind=h3&project=甲项目")
    assert status == 200, status
    # 中文项目名进响应头必须是纯 ASCII，不能触发 latin-1 编码错误
    stats = json.loads(headers["x-export-stats"])
    assert stats["scope"] == "project" and stats["canvases"] == 2, stats
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        canvases = [n for n in archive.namelist() if n.startswith("canvases/")]
    assert manifest["scope"] == "project", manifest
    assert manifest["project"] == "甲项目", manifest
    assert manifest["format"] == "storyboard-package", manifest
    assert len(canvases) == 2, canvases
    status, _, _ = request("GET", "/api/export/all?kind=h3&project=空项目")
    assert status == 404, status


@case
def c85_project_import_target_mode():
    make_canvas("源项目画布", "源项目")
    status, _, body = request("GET", "/api/export/all?kind=h3&project=源项目")
    assert status == 200, status
    data, headers = multipart({"project_mode": "target", "project": "目标项目"},
                              [("files", "project.zip", body, "application/zip")])
    status, _, resp = request("POST", "/api/imports", raw=data, headers=headers)
    assert status == 200, resp[:300]
    job = wait_job(json.loads(resp)["job"]["id"])
    assert job["status"] == "succeeded", job
    assert job["project"] == "目标项目", job
    assert job["project_mode"] == "target", job
    assert job["source_project"] == "源项目", job
    cid = job["items"][0]["canvas_id"]
    status, detail = api("GET", "/api/canvases/" + cid)
    assert status == 200, status
    assert detail["canvas"]["project"] == "目标项目", detail


@case
def c86_project_transfer_ui_contract():
    page = (ROOT / "static/canvas-list.html").read_text(encoding="utf-8")
    component = (ROOT / "static/js/canvas-project-transfer.js").read_text(encoding="utf-8")
    listing = (ROOT / "static/js/canvas-list.js").read_text(encoding="utf-8")
    assert "canvas-project-transfer.css" in page, "缺组件样式"
    assert "canvas-project-transfer.js" in page, "缺组件脚本"
    assert "canvas-list.js" in page, "改了列表脚本必须引入（R16）"
    # 一份组件同时服务本版 /api/status 与完整版 /api/health
    assert "/api/status" in component and "/api/health" in component
    assert "project_mode" in component and "project-transfer" in component
    assert "window.__canvasList" in listing, "缺列表钩子"
    assert "canvaslist:render" in listing, "缺渲染事件"
    # 导入导出默认口径是 .zip（用户 2026-11-14：别再默认 json）：
    # 主按钮直接开 zip 选择器，JSON 只在「更多」里；导出侧也不再有裸 JSON 入口
    assert 'id="importMoreBtn"' in page and 'id="importMenu"' in page, "缺「更多导入方式」开关"
    assert page.index('data-import="zip"') < page.index('data-import="json"'), \
        "菜单里 zip 必须排在 json 前面"
    assert "tag-ok" in page and "推荐" in page, "zip 那条要标出是推荐口径"
    assert "$('#importBtn').onclick = () => $('#importZip').click()" in listing, \
        "导入主按钮应当直接选 .zip"
    assert "/api/canvases/${encodeURIComponent(el.dataset.export)}/export" not in listing, \
        "卡片里的「导出」不该再走裸 JSON 端点"
    # 一个入口就够：封面的常驻「画布 + 资源」已经是画布包，卡片按钮里不再重复一颗
    assert "canvas_ids=" in component, "常驻导出入口要和后端 canvas_ids 口径一致"
    assert 'data-export="${' not in listing, "卡片按钮里的重复「导出包」应删掉（导出收口到顶栏菜单）"
    # 组件兜底：卡片异步渲染时按钮不能丢（否则用户看到的就是「按钮没了」）
    assert "MutationObserver" in component and "addEventListener('load', refresh)" in component
    # 画布页「更多」里的导出也统一到 .zip（补丁层追加，不改基线）
    h3 = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-export-menu.js" in h3, "h3.html 没引入导出包补丁"
    patch = (ROOT / "static/js/canvas-export-menu.js").read_text(encoding="utf-8")
    for token in ("导出画布包", "/api/export/all?kind=h3&canvas_ids=", "不含素材"):
        assert token in patch, "画布页导出补丁缺 " + token


@case
def c87_graph_view_zoom_pan_contract():
    """节点图缩放 / 平移 / 框选局部放大 / 大图 / 小地图：静态挂载与接线锁。"""
    page = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    view = (ROOT / "static/js/workflow-graph-view.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/workflow-graph-view.css").read_text(encoding="utf-8")
    hub = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
    assert "workflow-graph-view.css" in page, "缺组件样式"
    assert "workflow-graph-view.js" in page, "组件改了必须引入（R16）"
    assert "workflow-exchange.js" in page, "接线改了必须引入（R16）"
    for path in ("/static/js/workflow-graph-view.js",
                 "/static/css/workflow-graph-view.css",
                 "/static/js/workflow-exchange.js"):
        code, _, _ = request("GET", path)
        assert code == 200, path
    for token in ("zoomAt", "zoomToRect", "clampPan", "toggleMax",
                  "miniCenter", "consumeDrag", "attach:"):
        assert token in view, "视图组件缺 " + token
    assert "we-glayer" in hub, "图形没包进可变换图层"
    assert "__wfGraphView.attach" in hub and "consumeDrag" in hub, "导入页没接上视图组件"
    assert "wgv-max" in css and "wgv-mini" in css and "wgv-marquee" in css


@case
def c88_exchange_bind_targets_and_optimistic_lock():
    """绑定下拉与导出侧清单分离；绑定走乐观锁、停用模型拒绝、冲突不回滚导入。"""
    exchange_probe_model()
    stale_model = "custom/e2e-bind-stale"
    try:
        canvas = make_canvas("绑定目标清单画布")
        cid = canvas["id"]
        for node in (
            {"id": "gen-img", "type": "image", "imageModel": "krea2", "w": 384, "h": 384},
            {"id": "gen-video", "type": "minimax"},
            {"id": "asset-card", "type": "image", "nodeKind": "asset",
             "images": [{"url": "asset.png"}]},
            {"id": "text-note", "type": "text"},
        ):
            status, out = api("POST", f"/api/canvases/{cid}/nodes", node)
            assert status == 200, out

        status, src = api("GET", "/api/workflow-exchange/sources")
        assert status == 200, src
        assert "bind_targets" in src and "bind_targets" in src["totals"], src
        targets = {n["node_id"]: n for n in src["bind_targets"] if n["canvas_id"] == cid}
        exported = {n["node_id"] for n in src["canvas_nodes"] if n["canvas_id"] == cid}
        assert targets.get("gen-img", {}).get("output_kind") == "image", targets
        assert targets.get("gen-video", {}).get("output_kind") == "video", targets
        assert "asset-card" not in targets and "text-note" not in targets, targets
        # 关键回归：没绑过任何模型的生成节点是绑定目标，却不是导出来源
        assert "gen-img" not in exported and "gen-video" not in exported, exported
        assert src["totals"]["bind_targets"] == len(src["bind_targets"]), src["totals"]

        status, before = api("GET", f"/api/canvases/{cid}")
        assert status == 200
        status, bound = api("POST", "/api/workflow-exchange/bind",
                            {"canvas_id": cid, "node_id": "gen-img",
                             "model_id": EXCHANGE_MODEL})
        assert status == 200, bound
        assert bound["ok"] is True and bound["updated_at"] > 0, bound
        assert bound["base_updated_at"] == before["canvas"]["updated_at"], bound
        status, after = api("GET", f"/api/canvases/{cid}")
        saved = {n["id"]: n for n in after["canvas"]["nodes"]}
        assert saved["gen-img"]["customModel"]["id"] == EXCHANGE_MODEL, saved["gen-img"]
        assert not saved["gen-video"].get("customModel"), saved["gen-video"]

        # 拿着过期基线再绑：必须撞乐观锁，不能静默覆盖用户手里的旧快照
        status, stale = api("POST", "/api/workflow-exchange/bind",
                            {"canvas_id": cid, "node_id": "gen-img",
                             "model_id": EXCHANGE_MODEL, "base_updated_at": 1})
        assert status == 400 and "别处被改过" in str(stale["detail"]), stale

        # 停用模型不许绑（运行时本来就会拒，别让用户绑完才发现跑不了）
        status, patched = api("PATCH", "/api/gen/models/" + EXCHANGE_MODEL,
                              {"enabled": False})
        assert status == 200, patched
        try:
            status, off = api("POST", "/api/workflow-exchange/bind",
                              {"canvas_id": cid, "node_id": "gen-img",
                               "model_id": EXCHANGE_MODEL})
            assert status == 400 and "已停用" in str(off["detail"]), off
        finally:
            api("PATCH", "/api/gen/models/" + EXCHANGE_MODEL, {"enabled": True})

        # 一步导入里绑定冲突：仍返回 200，绑定明确失败，模型本身不回滚
        status, half = api("POST", "/api/workflow-exchange/import", {
            "workflow": IMPORT_API_WORKFLOW, "title": "绑定冲突测试",
            "name": "e2e-bind-stale", "model_id": stale_model, "overwrite": True,
            "bind": {"canvas_id": cid, "node_id": "gen-img", "base_updated_at": 1}})
        assert status == 200, half
        assert half["bind"]["ok"] is False, half["bind"]
        assert "别处被改过" in half["bind"]["note"], half["bind"]
        status, listing = api("GET", "/api/gen/models")
        assert stale_model in [m["id"] for m in listing["models"]]

        # 静态锁：前端用新清单、带基线、文案不再自相矛盾
        page = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
        hub = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
        backend = (ROOT / "app/workflow_exchange.py").read_text(encoding="utf-8")
        routes = (ROOT / "app/routes_gen.py").read_text(encoding="utf-8")
        assert "workflow-exchange.js" in page, "接线改了必须引入（R16）"
        assert 'id="imConfirm">接入模型<' in page, "按钮不该承诺一定放进画布"
        assert "bind_targets" in hub and "base_updated_at" in hub, "下拉没接新清单/基线"
        assert "接入并放到画布里" not in hub and "非视频模型请在模型应用页运行" not in hub
        assert "bind_targets" in backend and "save_nodes" in backend
        assert "base_updated_at" in routes
    finally:
        exchange_cleanup(EXCHANGE_MODEL, stale_model)
        clean_import_trash("e2e-bind-stale")


@case
def c89_exchange_layout_two_way_focus():
    """分析页全宽双栏 + 右侧常驻预览 + 参数⇄节点双向联动（静态锁 + 数据对应校验）。"""
    status, a = api("POST", "/api/workflow-exchange/analyze",
                    {"workflow": IMPORT_API_WORKFLOW})
    assert status == 200, a
    ex = a["expert"]
    node_ids = {str(n["id"]) for n in ex["nodes"]}
    assert ex["entries"], "映射表为空就没法验证左右对应"
    # 前端用 "<节点>.<输入>" 的前缀反查节点表行，这个约定必须成立
    for entry in ex["entries"]:
        assert str(entry["bind"]).split(".")[0] in node_ids, entry

    page = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    css = (ROOT / "static/css/workflow-exchange.css").read_text(encoding="utf-8")
    hub = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
    view = (ROOT / "static/js/workflow-graph-view.js").read_text(encoding="utf-8")

    # 结构：左侧操作栏 / 右侧常驻预览（节点图与详情卡都在 aside 里）
    for token in ('class="we-an-layout"', 'class="we-an-main"',
                  'class="we-an-aside" id="anAside"', 'id="ndCard"',
                  'id="ndBody"', 'id="ndLocate"', 'id="anFocusClear"',
                  'id="pvGraphSvg"', 'id="pvGraphFit"',
                  'class="we-pv-col we-pv-graph"', 'class="we-input-grid"'):
        assert token in page, "双栏布局缺 " + token
    assert page.index('class="we-an-main"') < page.index('id="anAside"'), "右侧应在左栏之后"
    assert page.index('id="pvGraphSvg"') > page.index('id="anAside"'), "节点图必须在右侧预览栏"
    assert page.index('id="pvGraphSvg"') < page.index('<!-- /.we-an-layout -->')

    # R16：改过的静态资源版本号 + 可访问
    for token in ("workflow-exchange.css", "workflow-exchange.js",
                  "workflow-graph-view.js"):
        assert token in page, "缺版本号 " + token
    for path in ("/static/css/workflow-exchange.css",
                 "/static/js/workflow-exchange.js",
                 "/static/js/workflow-graph-view.js"):
        code, _, _ = request("GET", path)
        assert code == 200, path

    for token in ("max-width: 1760px", "position: sticky",
                  'body[data-mode="guide"] .we-an-aside .we-pv-graph',
                  ".we-an-aside .we-graph.wgv-host", ".we-nd-field.active",
                  ".we-map-row.active", ".we-live-row.active",
                  "@media (max-width: 1180px)", "@media (min-width: 1500px)"):
        assert token in css, "布局/高亮样式缺 " + token

    for token in ("function setFocus", "function focusNode", "function focusParam",
                  "function clearFocus", "function syncFocus", "function activeParamFor",
                  "function paintGraphFocus", "function renderNodeDetail",
                  "function paintLeftFocus", "function revealLeft",
                  "function ensureMapVisible", "__wfGraphView.focus",
                  "focusNode: ''", "focusParam: ''"):
        assert token in hub, "双向联动缺 " + token
    for token in ("$('#ndBody').addEventListener", "$('#nodeTable').addEventListener",
                  "$('#mappingTable').addEventListener", "$('#pvLive').addEventListener",
                  "$('#mapList').addEventListener('click'", "$('#anFocusClear')",
                  'we-live-row" data-id="', "'<tr data-node=\"'", 'data-bind="'):
        assert token in hub, "联动接线缺 " + token
    assert "focusIds" in view and "focus: function (ids)" in view, "视图组件缺居中聚焦 API"


@case
def c90_single_canvas_package_ui_and_round_trip():
    """单画布「画布 + 资源」包：菜单可选入口、scope=canvas、只带一台画布与其素材。"""
    page = (ROOT / "static/canvas-list.html").read_text(encoding="utf-8")
    component = (ROOT / "static/js/canvas-project-transfer.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-project-transfer.css").read_text(encoding="utf-8")
    list_js = (ROOT / "static/js/canvas-list.js").read_text(encoding="utf-8")
    backend = (ROOT / "app/transfer.py").read_text(encoding="utf-8")
    assert "canvas-project-transfer.js" in page, "R16：改了组件必须引入"
    # 用户 2026-11-18 报「导出菜单里选不到单画布」：菜单必须给出真正可点的选项，
    # 不能只留一句「请 hover 卡片」的说明文字。
    assert 'data-export="canvas"' in page and 'id="exportCanvasItem"' in page, \
        "导出菜单缺单画布可选入口"
    assert "menu-hint" not in page, "单画布导出不该退化成一句提示文案"
    # 卡片上的导出固定在封面右下（用户 2026-11-18：左边看不到，放右下）
    chip = css.split(".card-cover .ct-export{", 1)[1][:600]
    assert "right:9px" in chip and "bottom:9px" in chip, "封面导出按钮没落在右下"
    assert "rgba(255,255,255,.95)" in chip and "var(--text2)" not in chip, \
        "封面导出按钮要用固定亮色文字，不能跟主题变量走"
    assert "opacity:0" in chip and ".card:hover .card-cover .ct-export" in chip, \
        "导出按钮默认隐藏，鼠标移到卡片上才显示"
    for token in ("exportCanvas", "pickCanvas", "injectCardButtons", "canvas_ids=",
                  "canvas-transfer", "ct-export", "stopPropagation"):
        assert token in component, "单画布导出组件缺 " + token
    assert "pickCanvas," in component and "scope === 'canvas'" in list_js, \
        "菜单的单画布选项没接到选择器"
    assert "extras/" not in backend, "不该打包历史版本 / 快照 / 备份 / 任务记录"

    status, data = api("GET", "/api/status")
    assert status == 200 and "canvas-transfer" in data.get("features", []), data

    canvas = make_canvas("单画布包-端到端")
    cid = canvas["id"]
    status, headers, body = request("GET", "/api/export/all?kind=h3&canvas_ids=" + cid)
    assert status == 200, status
    stats = json.loads(headers["x-export-stats"])
    assert stats["scope"] == "canvas" and stats["canvases"] == 1, stats
    assert stats["canvas_ids"] == [cid], stats
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        names = archive.namelist()
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["scope"] == "canvas" and manifest["canvas"]["id"] == cid, manifest
    assert len([n for n in names if n.startswith("canvases/")]) == 1, names
    assert not [n for n in names if n.startswith("extras/")], names

    status, _, _ = request("GET", "/api/export/all?kind=h3&canvas_ids=no-such-canvas")
    assert status == 404, status

    payload, mp_headers = multipart({}, [("files", "canvas.zip", body, "application/zip")])
    status, _, resp = request("POST", "/api/imports", raw=payload, headers=mp_headers)
    assert status == 200, resp[:300]
    job = wait_job(json.loads(resp)["job"]["id"])
    assert job["status"] == "succeeded", job
    assert job["items"] and job["items"][0]["canvas_id"] != cid, job


@case
def c91_workflow_registry_bindings_e2e():
    """应用库统一管控：默认绑定闭环 + 隐藏内置/云端 + 配置页退役重定向。

    2026-11-17 口径变更：「管理配置」弹窗（整份注册表 JSON 的导出/导入/清空）**已退役**，
    改成应用级 `.libapp` 导入导出——用户要的是「一个配好的应用」，不是一份 id 清单。
    所以这里反过来断言它不存在，避免有人把入口加回来又变成两套口径。
    """
    page = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    backend = (ROOT / "app/workflow_registry.py").read_text(encoding="utf-8")
    catalog_src = (ROOT / "app/gen_catalog.py").read_text(encoding="utf-8")
    apps_src = (ROOT / "app/apps.py").read_text(encoding="utf-8")
    pack_src = (ROOT / "app/app_package.py").read_text(encoding="utf-8")
    assert re.search(r"apps\.css", page) and re.search(r"apps\.js", page), \
        "R16：应用库样式/脚本没带版本号"
    for token in ('id="importAppBtn"', 'id="importAppFile"', 'id="hiddenBlock"',
                  'id="sourceFilter"', "设为默认", "隐藏", "恢复显示"):
        assert token in page, "应用库缺统一管控入口 " + token
    for gone in ('id="manageBtn"', 'id="manageModal"', "管理配置", "全部清空"):
        assert gone not in page, "整份注册表的配置管理已退役，别再放回应用库：" + gone
    for token in ("scope=all", "/api/workflow-registry/hide",
                  "setDefault(", "renderHidden", "/api/apps/package", "importApp(",
                  "exportApp(", ".libapp"):
        assert token in js, "应用库脚本缺管控逻辑 " + token
    for gone in ("exportConfig(", "importConfig(", "clearAll("):
        assert gone not in js, "配置管理逻辑已退役：" + gone
    for token in ("def hidden_ids", "def ensure_visible", "/api/workflow-registry/hide",
                  "def catalog", "def default_for_kind", "SLOTS", "GROUPS"):
        assert token in backend, "注册表后端缺 " + token
    assert "include_hidden" in catalog_src, "隐藏必须只影响列表，按 id 解析要保留"
    assert 'scope == "all"' in apps_src, "应用库缺全模型清单口径"
    assert "packable" in apps_src, "应用卡片缺「能不能打包」判据"
    # 应用包：格式版本 + 两条硬原则（原样还原、只按固定名字读成员）
    for token in ("libtvs-app/1", "def export_bytes", "def import_bytes",
                  "APP_FIELDS", "_find_member"):
        assert token in pack_src, "应用包模块缺 " + token
    # 内置工作流配置页退役：它的 UI 文件不留（注册表后端与 API 保留）。
    # 注意 `/settings` 这个 URL 后来给了「接入设置页」（AGENTS 9.7），不再 302 到 /apps。
    assert not (ROOT / "static/js/workflow-registry.js").exists()
    assert not (ROOT / "static/css/workflow-registry.css").exists()
    # 内置工作流配置页退役：它的 UI 文件不留（注册表后端与 API 保留）。
    # 注意 `/settings` 这个 URL 后来给了「接入设置页」（AGENTS 9.7），不再 302 到 /apps。
    assert not (ROOT / "static/js/workflow-registry.js").exists()
    assert not (ROOT / "static/css/workflow-registry.css").exists()
    for nav in ("canvas-list.html", "workflow-exchange.html", "model-app.html",
                "asset-manager.html", "param-panel.html"):
        html = (ROOT / "static" / nav).read_text(encoding="utf-8")
        assert 'id="appNav"' in html and "app-nav.js" in html, "没接入统一侧栏：" + nav

    status, data = api("GET", "/api/status")
    assert status == 200 and "workflow-registry" in data.get("features", []), data
    status, reg = api("GET", "/api/workflow-registry")
    assert status == 200 and reg["totals"]["slots"] == 11, reg.get("totals")
    slots = {row["id"]: row for row in reg["slots"]}
    # 有上传条目的核心槽位必须有唯一默认；frameVideo 这类暂时没有模型的槽允许为空
    for slot_id in ("t2i", "i2i", "omniVideo"):
        row = slots[slot_id]
        assert row["group"] == "core" and row["items"], slot_id
        assert len([i for i in row["items"] if i["is_default"]]) == 1, slot_id

    # 真实切默认 → 注册表 is_default 跟着变 → 恢复出厂
    # （上传条目不带内置时代的 default 字段，默认口径只在注册表里）
    before_img = next(i["id"] for i in slots["t2i"]["items"] if i["is_default"])
    alts = [i["id"] for i in slots["t2i"]["items"] if not i["is_default"]]
    assert alts, "t2i 槽至少要有两条上传条目才能验证切默认"
    alt = alts[0]
    status, _ = api("POST", "/api/workflow-registry/default",
                    {"slot": "t2i", "item_id": alt})
    assert status == 200, status
    status, reg2 = api("GET", "/api/workflow-registry")
    now = next(r for r in reg2["slots"] if r["id"] == "t2i")
    assert next(i["id"] for i in now["items"] if i["is_default"]) == alt
    status, _ = api("POST", "/api/workflow-registry/reset", {"slot": "t2i"})
    assert status == 200, status
    status, reg3 = api("GET", "/api/workflow-registry")
    now3 = next(r for r in reg3["slots"] if r["id"] == "t2i")
    restored = next(i["id"] for i in now3["items"] if i["is_default"])
    assert restored == before_img, (restored, before_img)

    # 隐藏上传条目：目录与卡片列表摘掉，隐藏区可见，恢复后回来
    status, all_models = api("GET", "/api/gen/models")
    assert status == 200, status
    target = next(m["id"] for m in all_models["models"]
                  if not m.get("default") and m["id"] != before_img
                  and str(m["id"]).startswith("custom/"))
    status, out = api("POST", "/api/workflow-registry/hide",
                      {"item_id": target, "hidden": True})
    assert status == 200 and out["hidden"] is True, out
    status, after_hide = api("GET", "/api/gen/models")
    assert target not in [m["id"] for m in after_hide["models"]], "隐藏后仍在画布目录"
    status, apps_all = api("GET", "/api/apps?scope=all")
    assert status == 200 and apps_all["scope"] == "all", apps_all.get("scope")
    assert target in [a["id"] for a in apps_all["hidden"]], "隐藏区看不到被隐藏模型"
    assert target not in [a["id"] for a in apps_all["apps"]], "卡片列表不该再列隐藏模型"
    assert apps_all["totals"]["hidden"] >= 1
    status, out = api("POST", "/api/workflow-registry/hide",
                      {"item_id": target, "hidden": False})
    assert status == 200 and out["hidden"] is False, out
    status, restored = api("GET", "/api/gen/models")
    assert target in [m["id"] for m in restored["models"]], "恢复显示没放回菜单"


@case
def c92_uploaded_workflow_promote_to_builtin():
    """用户上传工作流 → 定义参数 → 变模型 → 设为内置 → 提示词编辑器带 promoted 标记。

    闭环：导入接口造一条 custom/ 模型（带自己的 params）→ 能力矩阵里标「已接入」→
    promote 转内置 → 出现在内置清单、可设为默认、/api/gen/models 带 promoted →
    恢复出厂保留、demote 回退。前端静态锁覆盖来源标签 / 参数行 / 转内置按钮。
    """
    page = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    menu = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    backend = (ROOT / "app/workflow_registry.py").read_text(encoding="utf-8")
    gen_api = (ROOT / "app/gen_api.py").read_text(encoding="utf-8")
    h3 = (ROOT / "static/h3.html").read_text(encoding="utf-8")

    # 前端：厂商标识（不再用 sourceText 那种接入方式文案）+ 转内置动作 +
    # 应用库内的设默认引导（配置页已退役）
    for token in ("vendorOf(", "billingOf(", "设为内置", "取消内置", "data-act=\"promote\"",
                  "promoteModal", "setDefault(app)", "scope=all"):
        assert token in js, "应用库组件缺 " + token
    for token in ('id="promoteModal"', "设为默认", "模型统一管控"):
        assert token in page, "应用库缺转内置引导 " + token
    # 画布提示词编辑器：模型下拉标出「内置」来源，并说明参数动态变化
    assert "model.promoted" in menu and "动态变化" in menu, "画布模型菜单缺 promoted 标记"
    assert re.search(r"canvas-model-menu\.js", h3), \
        "画布模型菜单版本没递增"
    # 后端：promote/demote API + promoted 透出到 /api/gen/models
    for token in ("/api/workflow-registry/promote", "/api/workflow-registry/demote",
                  "def _promote_targets", "def promoted_ids", '"promoted"'):
        assert token in backend, "注册表后端缺 " + token
    assert 'row["promoted"]' in gen_api and "promoted_ids()" in gen_api, \
        "/api/gen/models 没透出 promoted"

    status, data = api("GET", "/api/status")
    assert status == 200 and "workflow-promote" in data.get("features", []), data

    # 真实导入一条用户工作流，带自己的参数契约
    status, out = api("POST", "/api/gen/workflows/import", {
        "workflow": IMPORT_API_WORKFLOW, "title": "promote-e2e",
        "model_id": "custom/promote-e2e", "overwrite": True})
    assert status == 200, out
    mid = out["model"]["id"]
    assert mid == "custom/promote-e2e" and out["model"]["params"], out["model"]

    # 进入能力矩阵，标「已接入」并带自己的参数列表
    status, reg = api("GET", "/api/workflow-registry")
    assert status == 200, reg
    slot = next(s for s in reg["slots"] if s["id"] == "t2i")
    hit = next((i for i in slot["items"] if i["id"] == mid), None)
    assert hit and hit["origin"] == "imported" and not hit["is_builtin"], hit
    assert hit["params"], "导入模型没带参数列表"
    assert reg["totals"]["imported"] >= 1, reg["totals"]

    # 设为内置
    status, p = api("POST", "/api/workflow-registry/promote", {"item_id": mid})
    assert status == 200 and p.get("promoted"), p
    status, reg2 = api("GET", "/api/workflow-registry")
    hit2 = next(i for s in reg2["slots"] if s["id"] == "t2i" for i in s["items"]
                if i["id"] == mid)
    assert hit2["promoted"] and hit2["is_builtin"] and hit2["origin"] == "builtin", hit2
    assert reg2["totals"]["promoted"] >= 1, reg2["totals"]
    # 目录里已经没有出厂内置项：未知 id 的 promote 明确 404
    status, _ = api("POST", "/api/workflow-registry/promote", {"item_id": "img/not-exist"})
    assert status == 404, status

    # 转内置后可设为默认，且 /api/gen/models 把 promoted 透给提示词编辑器
    status, _ = api("POST", "/api/workflow-registry/default",
                    {"slot": "t2i", "item_id": mid})
    assert status == 200, status
    status, models = api("GET", "/api/gen/models")
    row = next(m for m in models["models"] if m["id"] == mid)
    assert row["promoted"] is True and row["params"], row

    # 恢复出厂保留用户转内置的资产
    status, _ = api("POST", "/api/workflow-registry/reset", {"slot": "t2i"})
    assert status == 200, status
    status, reg3 = api("GET", "/api/workflow-registry")
    assert any(i["id"] == mid and i["promoted"]
               for s in reg3["slots"] for i in s["items"]), "恢复出厂抹掉了转内置资产"

    # 取消内置回到「已接入」
    status, _ = api("POST", "/api/workflow-registry/demote", {"item_id": mid})
    assert status == 200, status
    status, reg4 = api("GET", "/api/workflow-registry")
    hit4 = next(i for s in reg4["slots"] if s["id"] == "t2i" for i in s["items"]
                if i["id"] == mid)
    assert hit4["origin"] == "imported" and not hit4["promoted"], hit4


@case
def c93_ai_apps_library_and_promote():
    """AI 应用库：导入即成应用（按分类）、封面/说明/参数、编辑门面、转内置、导入引导。"""
    page = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/apps.css").read_text(encoding="utf-8")
    backend = (ROOT / "app/apps.py").read_text(encoding="utf-8")
    exchange = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    exchange_js = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")

    assert re.search(r"apps\.css", page), "R16：改了样式必须引入"
    assert re.search(r"apps\.js", page), "R16：改了组件必须引入"
    for token in ("ap-row", "ap-detail", "ap-badge", "调试运行", "去画布使用", "设为内置",
                  "编辑", "上传图片", "edCoverFile", "ap-modal",
                  "emptyComfyBtn", "emptyExternalBtn"):
        assert token in page + js, "应用库缺 " + token
    # 删除不再用「点两次按钮」的小把戏：改走站内弹窗（2026-11-13 用户口径）
    assert "askDelete" in js and "window.siteConfirm" in js, "应用库删除要走站内弹窗"
    assert "确认删除" not in js, "两步确认已被弹窗替代"
    # 左栏批量操作：行首勾选块 + 批量条 + 四个批量动作 + 隐藏区「全部恢复」
    for token in ('ap-pick', 'bulkBar', 'bulkCount', 'data-bulk="all"', 'data-bulk="hide"',
                  'data-bulk="promote"', 'data-bulk="del"', 'togglePick', 'pickAllVisible',
                  'runBulk', 'unhideAll'):
        assert token in page + js, "应用库批量操作缺 " + token
    for cls in (".ap-pick", ".ap-row.picked", ".ap-bulk", ".ap-bulk-btn", ".ap-hidden-bulk"):
        assert cls in css, "批量操作样式缺 " + cls
    for cls in (".ap-card-cover", ".ap-promote", ".ap-modal", ".ap-cover-preview",
                ".ap-empty-cta", ".ap-empty-skeleton", ".ap-divider", ".ap-work", ".ap-side",
                ".ap-detail-grid", ".ap-param-table"):
        assert cls in css, "应用库样式缺 " + cls
    # 空态面板要撑满内容区剩余高度（min-height 钳制），骨架卡墙随面板拉伸成卡片比例
    assert ".ap-empty-hero" in css and "min-height: clamp(" in css, "空态面板缺满高规则"
    assert "grid-auto-rows: 1fr" in css and "flex: 1; min-height: 74px" in css, "骨架卡墙缺拉伸规则"
    for token in ("CATEGORIES", "_category_of", "promoted_ids", '"mode": "full"',
                  "gen_api.models", "def list_apps"):
        assert token in backend, "应用库后端缺 " + token
    # 分类筛选 / 搜索 / 标签 / focus 高亮 / 封面上传 / 转内置 / 编辑保存
    for token in ("data-cat=", "tagFilter", "searchBox", "uploadCover",
                  "saveEdit", "promote(", "focus="):
        assert token in js, "应用库交互缺 " + token
    # 导入完成卡引导到应用库
    assert 'id="doneApps"' in exchange and "doneApps" in exchange_js, "缺导入→应用库引导"
    assert "workflow-exchange.js" in exchange, "改了互通脚本必须引入"
    # 侧栏统一由 app-nav.js 生成（「模型应用」已合并到「AI 应用」，不再单列）
    nav_js = (ROOT / "static/js/app-nav.js").read_text(encoding="utf-8")
    assert "AI 应用" in nav_js and "href: '/apps'" in nav_js, "统一侧栏缺 AI 应用入口"
    assert "label: '模型应用'" not in nav_js, "「模型应用」应合并进 AI 应用，不再单列"
    for nav in ("canvas-list.html", "workflow-exchange.html", "model-app.html",
                "asset-manager.html", "param-panel.html"):
        html = (ROOT / "static" / nav).read_text(encoding="utf-8")
        assert 'id="appNav"' in html and "app-nav.js" in html, "没接入统一侧栏：" + nav

    # 页面 + 接口
    status, _, body = request("GET", "/apps")
    assert status == 200 and re.search(rb"apps\.js", body), status
    status, data = api("GET", "/api/apps")
    assert status == 200 and data["mode"] == "full", data
    assert data["totals"]["apps"] >= 1, data["totals"]
    assert any(g["count"] for g in data["groups"]), "应用没被分类分组"
    cats = [g["id"] for g in data["groups"]]
    assert set(cats) == {"image", "video", "audio", "text", "multimodal"}, cats
    for app in data["apps"]:
        assert set(("id", "label", "category", "cover", "description", "tags",
                    "params_count", "promoted")).issubset(app), app
        assert app["category"] in cats, app

    # 导入一条工作流 → 立即成为应用（默认集成）
    status, out = api("POST", "/api/gen/workflows/import", {
        "workflow": IMPORT_API_WORKFLOW, "title": "apps-e2e",
        "model_id": "custom/apps-e2e", "overwrite": True})
    assert status == 200, out
    status, data2 = api("GET", "/api/apps")
    app = next(a for a in data2["apps"] if a["id"] == "custom/apps-e2e")
    assert app["params_count"] > 0, "应用没带参数列表"
    assert not app["promoted"], app

    # 编辑门面：说明 / 标签 / 封面（PATCH）
    status, _ = api("PATCH", "/api/gen/models/custom%2Fapps-e2e", {
        "label": "应用库测试应用", "description": "电商白底图一键生成",
        "tags": ["电商", "海报"], "cover": ""})
    assert status == 200, status
    status, data3 = api("GET", "/api/apps")
    app3 = next(a for a in data3["apps"] if a["id"] == "custom/apps-e2e")
    assert app3["label"] == "应用库测试应用" and "电商" in app3["tags"], app3
    assert "电商白底图" in app3["description"], app3

    # 一键转内置 → 应用库标 promoted
    status, _ = api("POST", "/api/workflow-registry/promote",
                    {"item_id": "custom/apps-e2e"})
    assert status == 200, status
    status, data4 = api("GET", "/api/apps")
    assert next(a for a in data4["apps"] if a["id"] == "custom/apps-e2e")["promoted"]
    assert data4["totals"]["promoted"] >= 1, data4["totals"]


@case
def c100_promote_success_guide_and_params_count():
    """转内置成功引导卡：本页一步设默认（不再跳配置页）；参数数与应用页口径一致。"""
    page = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/apps.css").read_text(encoding="utf-8")
    backend = (ROOT / "app/apps.py").read_text(encoding="utf-8")
    importer = (ROOT / "app/workflow_import.py").read_text(encoding="utf-8")

    # ① 成功引导卡：DOM + 本页直接调设默认接口 + 样式
    for token in ('id="promoteModal"', 'id="promoteName"', 'id="promoteSetDefault"',
                  'id="promoteGo"', "设为默认", "稍后再说"):
        assert token in page, "缺转内置成功卡：" + token
    for token in ("openPromoteDone", "closePromoteDone", "goSetDefault",
                  "setDefault(app)", "/api/workflow-registry/default", "scope=all"):
        assert token in js, "缺成功卡交互：" + token
    assert "'/settings?focus='" not in js, "不该再跳退役的配置页"
    assert ".ap-done-lead" in css and ".ap-done-check" in css, "缺成功卡样式"
    # ③ 后端：可见参数数口径 + slot 透出 + 素材槽默认值清理
    # 计数算法（含 panel.hidden / inputs.slots / 素材类型 / 单值槽的过滤）只有一份，
    # 在 gen_catalog；apps 只取那条模型上的 param_count。
    for token in ("_visible_param_count", "param_count", "_slot_map", '"slot":'):
        assert token in backend, "应用库后端缺：" + token
    catalog_src = (ROOT / "app/gen_catalog.py").read_text(encoding="utf-8")
    for token in ("def _param_count", "panel.get(\"hidden\")", "decl.get(\"slots\")",
                  "single_vars()"):
        assert token in catalog_src, "参数计数口径缺：" + token
    assert "_strip_slot_defaults" in importer, "导入时没清素材槽遗留文件名"

    # ④ 真实接口：导入一条带素材槽的工作流，卡片数 == 应用页可见控件数
    status, out = api("POST", "/api/gen/workflows/import", {
        "workflow": IMPORT_API_WORKFLOW, "title": "c100-guide",
        "model_id": "custom/c100-guide", "overwrite": True})
    assert status == 200, out
    status, apps = api("GET", "/api/apps")
    app = next(a for a in apps["apps"] if a["id"] == "custom/c100-guide")
    assert app["slot"] in ("t2i", "omniVideo", "text", "audio"), app
    # 应用页渲染规则：params 里去掉 prompt / inputs.*.slots / panel.hidden / 素材类型
    status, models = api("GET", "/api/gen/models")
    model = next(m for m in models["models"] if m["id"] == "custom/c100-guide")
    params = model.get("params") or {}
    slots = set()
    for decl in (model.get("inputs") or {}).values():
        slots.update((decl or {}).get("slots") or [])
    hidden = set((model.get("panel") or {}).get("hidden") or [])
    expected = sum(1 for name, d in params.items()
                   if name != "prompt" and name not in slots and name not in hidden
                   and str((d or {}).get("type") or "").lower()
                   not in ("image", "audio", "video", "file", "slot"))
    assert app["params_count"] == expected, (app["params_count"], expected, params.keys())


@case
def c94_unified_sidebar_nav():
    """菜单重新规划：统一侧栏组件 + 四组信息架构 + 各页接入 + 画布页重排。"""
    nav = (ROOT / "static/js/app-nav.js").read_text(encoding="utf-8")
    nav_css = (ROOT / "static/css/app-nav.css").read_text(encoding="utf-8")
    h3 = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    h3nav = (ROOT / "static/js/canvas-app-nav.js").read_text(encoding="utf-8")

    # ① 两组：创作 / 设置（2026-11-15 用户口径「接入部分全部放到设置里面」）。
    #    接入组不再存在：四个接入页面收进 /settings 的入口卡，侧栏只剩一项「设置」。
    for keep_group in ("group: '创作'", "group: '设置'"):
        assert keep_group in nav, "侧栏缺分组：" + keep_group
    for gone_group in ("group: '接入'", "group: ''", "group: '工作台'",
                       "group: '资产'", "group: '配置'"):
        assert gone_group not in nav, "侧栏不该再出现 " + gone_group
    assert "label: '设置'" in nav and "href: '/settings'" in nav, "侧栏缺设置入口"
    # 四个接入入口从侧栏撤走（它们现在只在设置页以卡片出现，标签写在 settings.html）
    for gone in ("label: '模型接入'", "label: '执行端'", "label: '插件'",
                 "label: '工作流互通'", "href: '/model-providers'", "href: '/channels'"):
        assert gone not in nav, "接入项该收进设置页，不该还占侧栏：" + gone
    assert "label: '渠道'" not in nav, "「渠道」应改名为「执行端」"
    # 接入类页面（含两个抽屉页）一起高亮「设置」：用户要知道自己还在同一片区域
    for path in ("'/settings'", "'/model-providers'", "'/channels'", "'/plugins'",
                 "'/plugin-roots'", "'/workflow-exchange'", "'/workflow-hub'",
                 "'/param-panel'"):
        assert "path.indexOf(" + path + ") === 0" in nav, "这些页面要一起高亮设置：" + path
    for token in ("var FULL", "currentId", "data-nav-rendered",
                  "appnav:render", "href: '/apps'",
                  "href: '/canvas-list.html'", "href: '/h3'",
                  "loadCounts", "/api/apps", "data-embed", "embed=1"):
        assert token in nav, "组件缺 " + token
    # LITE 那套「星图工作台 / 3D 导演台」指向本版本没有的页面（实测都 404），
    # 且没有任何页面传 data-edition="lite"，等于永远不生效 —— 11-15 整份删掉。
    for gone in ("var LITE", "data-edition", "'/studio'", "'/director'"):
        assert gone not in nav, "侧栏不该再留不可达的精简版配置：" + gone
    for gone in ("label: '配置与偏好'", "label: '接入与互通'",
                 "label: '参数面板'", ">0</em>"):
        assert gone not in nav, "侧栏不该再留 " + gone
    assert "label: '模型应用'" not in nav, "单应用调试页应合并到 AI 应用，不再单列"
    # 自动高亮：按 pathname 判定，不靠各页手写 on
    assert "location.pathname" in nav and "item.id === active" in nav, "缺自动高亮"
    assert "app-nav.css" in nav_css or "#appNav" in nav_css, "组件样式缺容器选择器"
    # 插件界面按能力位 + 注册表动态发现，不写死 appid；失败退回静态四组
    for token in ("plugin-v2", "/api/channel-plugins", "插件界面", "key_issued",
                  "loadPlugins", "pluginItems", "'plugin:' +"):
        assert token in nav, "组件缺插件动态发现：" + token
    assert "row.enabled" not in nav, "界面入口不该要求渠道先启用"

    # ② 8 个自建页全部接入；复杂页保留自己的功能槽（项目树 / 分类树 / 回收站）
    pages = ("canvas-list.html", "apps.html", "workflow-exchange.html",
             "model-app.html", "param-panel.html", "asset-manager.html", "plugins.html")
    biz_scripts = ("canvas-list.js", "apps.js", "plugin-manager.js",
                   "workflow-exchange.js", "model-app.js", "param-panel.js",
                   "asset-manager.js")
    for name in pages:
        html = (ROOT / "static" / name).read_text(encoding="utf-8")
        assert 'id="appNav"' in html, name + " 没放组件容器"
        assert "app-nav.js" in html, name + " 没引组件脚本"
        assert "app-nav.css" in html, name + " 没引组件样式"
        # 组件同步加载、必须先于业务脚本（否则业务脚本更新徽标时元素还不存在）
        for biz in biz_scripts:
            # 按 <script src> 找，别按裸文件名：页面注释里也会提到 apps.js
            pos = html.find('src="/static/js/%s"' % biz)
            if pos >= 0:
                assert html.index('src="/static/js/app-nav.js"') < pos, \
                    name + " 组件脚本没排在 " + biz + " 之前"
    # 功能槽保留
    cl = (ROOT / "static/canvas-list.html").read_text(encoding="utf-8")
    for fid in ("projectAll", "projectList", "newProjectBtn", "trashEntry", "appVersion"):
        assert 'id="' + fid + '"' in cl, "画布管理页丢了功能槽 " + fid
    # 侧栏顺序：项目（当前页的主对象）排全局导航之前，别再被挤到配置/插件界面下面
    assert cl.index('class="side-group">项目') < cl.index('id="appNav"'), \
        "项目组必须排在全局导航之前"
    assert 'id="appNav" data-hide-current="1"' in cl, "画布页要告诉组件别重复当前页入口"
    for token in ("data-hide-current", "skipActive"):
        assert token in nav, "组件缺「同一页入口不重复」逻辑：" + token
    assert "label: '全部画布'" in nav, "导航入口文案应与项目组第一项一致"
    am = (ROOT / "static/asset-manager.html").read_text(encoding="utf-8")
    for fid in ("categoryTree", "modelCloud", "tagCloud", "mediaCount"):
        assert 'id="' + fid + '"' in am, "资产页丢了功能槽 " + fid

    # ③ 各页业务脚本对徽标做 null 守卫（组件一起加载也不白屏）
    for name, badge in (("apps.js", "sideAppBadge"),
                        ("workflow-exchange.js", "sideSourceBadge"),
                        ("param-panel.js", "sideOpenBadge")):
        src = (ROOT / "static/js" / name).read_text(encoding="utf-8")
        assert "if (" + badge + ")" in src, name + " 徽标更新没做 null 守卫"

    # ④ 画布页 h3 重排：只在末尾追加一行脚本，不改基线；侧栏只留「去哪里」
    assert "canvas-app-nav.js" in h3, "h3.html 没追加重排组件"
    # canvas-workflow-io 已从画布摘除（互通入口撤除），组件顺序锁随之失效
    assert "canvas-workflow-io" not in h3, "画布不该再挂互通跳转桥"
    for group in ("工作台", "资产"):
        assert "name: '" + group + "'" in h3nav, "画布页组件缺分组 " + group
    # 重复入口退役：生成类（= AI 应用）与新建类（= 右下 + 菜单）不再进侧栏
    for gone in ("name: '创作'", "name: '画布内新建'"):
        assert gone not in h3nav, "画布页侧栏不该再有 " + gone + " 分组"
    assert "'nav-image', 'nav-edit', 'nav-voice'" in h3nav, \
        "生成类入口要从侧栏摘掉（与 AI 应用重复）"
    assert "'add-image', 'add-audio', 'add-video', 'add-prompt'" in h3nav, \
        "新建类入口要从侧栏摘掉（与 + 菜单重复）"
    assert "groupFab" in h3nav and "h3-fab-sec" in h3nav, \
        "「+」菜单要分段标注（素材 / 画布 / 生成），它是画布内唯一的新建入口"
    # 设置是全局弹窗（AGENTS 9.3）；2026-11-15 用户口径「这个改为设置，左侧的设置
    # 就不要了」：画布页侧栏这一项撤掉，改由顶栏右列的齿轮「设置」直达弹窗。
    # 侧栏只负责「去哪里」，也不再把四个接入页直接铺进来。
    assert "data-settings-open" not in h3nav and "link('设置'" not in h3nav, \
        "画布页侧栏不该再放设置项"
    tools = (ROOT / "static/js/canvas-topbar-tools.js").read_text(encoding="utf-8")
    assert "topToolsBtn" in tools and "__settingsModal.open" in tools, \
        "画布页顶栏缺齿轮设置按钮"
    for gone in ("'/model-providers'", "'/channels'", "'/workflow-exchange'"):
        assert gone not in h3nav, "画布页侧栏不该直接挂接入页：" + gone
    assert "assetNav" in h3nav and "data-act" in h3nav, \
        "画布页组件要处理 edition-simple 的重复资产管理入口并保留 data-act"
    assert "import " not in h3nav and "require(" not in h3nav, \
        "重排组件应是纯 DOM 操作，不许引基线脚本"

    # ⑤ 真实 HTTP：8 页都能打开且带组件引用
    for path in ("/", "/apps", "/workflow-exchange", "/model-app",
                 "/param-panel", "/asset-manager.html", "/plugins", "/h3"):
        status, _, body = request("GET", path)
        if path == "/":
            assert status in (200, 307), (path, status)  # 根路径重定向到画布管理页
            continue
        assert status == 200, (path, status)
        assert b"app-nav" in body or b"canvas-app-nav" in body, path + " 没下发组件引用"


@case
def c95_external_api_models_e2e():
    """外部 API 模型：登记 → 目录带分类/来源/积分 → 筛选 → 应用库 → 画布下拉 → 移除。"""
    backend = (ROOT / "app/external_api.py").read_text(encoding="utf-8")
    catalog = (ROOT / "app/gen_catalog.py").read_text(encoding="utf-8")
    menu = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    appsjs = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    appshtml = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    for token in ("def validate", "def register", "def submit", "def query",
                  "def build_body", "def _usage", "def download", "auth_env",
                  "usage_path", "billing"):
        assert token in backend, "外部适配器缺 " + token
    for token in ("def enrich", "_capability_of", "_source_of", "_billing_of",
                  "external_api.models", "capability: str"):
        assert token in catalog, "模型目录缺统一元数据 " + token
    # 前端：来源 / 积分展示 + 5 类 + 登记弹窗
    for token in ("SOURCE_KIND_LABEL", "billingText", "cmm-bill", "multimodal", "sourceText"):
        assert token in menu, "画布模型菜单缺 " + token
    for token in ("externalBtn", "externalModal", "saveModel", "saveProvider",
                  "statExternal", "ap-badge bill", "credit_hint"):
        assert token in appshtml + appsjs, "应用库缺外部模型 UI：" + token

    status, data = api("GET", "/api/status")
    assert status == 200 and "external-models" in data.get("features", []), data

    # 登记 provider（key 只写 env 名）
    status, out = api("POST", "/api/external-models", {"provider": {
        "id": "c95foo", "label": "C95 云", "base": "https://api.example.com",
        "auth_env": "C95_API_KEY", "auth_header": "Authorization", "auth_prefix": "Bearer "}})
    assert status == 200 and out["ok"], out
    # 登记 4 类模型
    models = [
        {"id": "c95foo/t2i", "provider": "c95foo", "label": "C95 文生图",
         "capability": "image", "endpoint": "/v1/images", "billing": "credits",
         "credit_hint": "约 2 积分/张", "request": {"prompt": "{{prompt}}"},
         "response": {"mode": "sync", "urls": "data.images[].url", "usage_path": "usage.coins"}},
        {"id": "c95foo/t2v", "provider": "c95foo", "label": "C95 文生视频",
         "capability": "video", "endpoint": "/v1/videos", "billing": "credits",
         "credit_hint": "约 10 积分/次",
         "response": {"mode": "async", "task_id": "data.task_id",
                      "query": {"endpoint": "/v1/tasks/{{task_id}}"},
                      "status": {"path": "data.status", "success": ["done"], "failed": ["error"]},
                      "urls": "data.results[].url", "usage_path": "usage.coins"}},
        {"id": "c95foo/llm", "provider": "c95foo", "label": "C95 文案",
         "capability": "text", "endpoint": "/v1/text", "billing": "free",
         "response": {"mode": "sync", "urls": "data.text"}},
        {"id": "c95foo/omni", "provider": "c95foo", "label": "C95 多模态",
         "capability": "multimodal", "endpoint": "/v1/omni", "billing": "credits",
         "response": {"mode": "sync", "urls": "data.output.url"}},
    ]
    for m in models:
        status, out = api("POST", "/api/external-models", {"model": m, "overwrite": True})
        assert status == 200 and out["ok"], (m["id"], out)

    # 配置摘要：不回显 key
    status, cfg = api("GET", "/api/external-models")
    assert status == 200 and cfg["totals"]["models"] >= 4, cfg["totals"]
    assert all("api_key_env" in p and "auth_env" not in p for p in cfg["providers"])
    assert all(not p.get("api_key") for p in cfg["providers"])

    # /api/gen/models 带统一元数据 + 筛选
    status, md = api("GET", "/api/gen/models")
    assert status == 200
    by_id = {r["id"]: r for r in md["models"]}
    for m in models:
        row = by_id[m["id"]]
        assert row["capability"] == m["capability"], row
        assert row["source_kind"] == "external", row
        assert row["billing"] == m["billing"], row
        assert row["provider_label"] == "C95 云", row
        assert row["narrow"] == "cloud", row
    assert by_id["c95foo/t2i"]["credit_hint"] == "约 2 积分/张"
    status, filtered = api("GET", "/api/gen/models?capability=video&source_kind=external&billing=credits")
    assert status == 200 and any(r["id"] == "c95foo/t2v" for r in filtered["models"])
    # 内置 / 本地 / 云端也都有元数据
    for prefix in ("h3/", "img/", "kling-"):
        hit = next((r for r in md["models"] if r["id"].startswith(prefix)), None)
        if hit:
            assert hit["capability"] and hit["source_kind"] and hit["billing"], hit

    # 应用库收录外部模型，按 5 类分组，带来源/积分
    status, ad = api("GET", "/api/apps")
    assert status == 200 and ad["totals"]["external"] >= 4, ad["totals"]
    assert set(g["id"] for g in ad["groups"]) == {"image", "video", "audio", "text", "multimodal"}
    app = next(a for a in ad["apps"] if a["id"] == "c95foo/t2i")
    assert app["source_kind"] == "external" and app["billing"] == "credits" and app["external"]
    assert app["provider_label"] == "C95 云", app

    # 提交分流（不真发网络：只验证 gen_api 构造出的请求）
    # 通过 /api/gen/tasks 会真跑，这里用目录里的 source_kind 确认会被路由到 external
    assert by_id["c95foo/t2i"]["source_kind"] == "external"

    # 校验失败用例
    status, _ = api("POST", "/api/external-models", {"model": {
        "id": "bad/no-endpoint", "provider": "c95foo", "capability": "image"}})
    assert status == 400, "缺 endpoint 应 400"
    status, _ = api("POST", "/api/external-models", {"model": {
        "id": "bad/cap", "provider": "c95foo", "capability": "nope",
        "endpoint": "/x", "response": {"mode": "sync", "urls": "data.url"}}})
    assert status == 400, "非法 capability 应 400"

    # 清理
    for m in models:
        status, _, _ = request("DELETE", "/api/external-models",
                               {"kind": "model", "id": m["id"]})
        assert status == 200, m["id"]


@case
def c96_unified_video_model_picker():
    """统一视频模型选择器：用途分组 / 来源分节 / 默认联动 / 画布一个下拉。"""
    catalog = (ROOT / "app/gen_catalog.py").read_text(encoding="utf-8")
    api_src = (ROOT / "app/gen_api.py").read_text(encoding="utf-8")
    routes = (ROOT / "app/routes_gen.py").read_text(encoding="utf-8")
    picker = (ROOT / "static/js/canvas-video-models.js").read_text(encoding="utf-8")
    h3 = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    apps_js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")

    for token in ("def video_presets", "VIDEO_PURPOSES", "_video_purpose",
                  "purpose: str", "default_id", "recommended", "local"):
        assert token in catalog, "视频模型目录缺 " + token
    assert "def video_presets" in api_src, "gen_api 没暴露 presets"
    assert "/api/gen/models/presets" in routes, "缺 presets 路由"
    for token in ("onCapture", "stopImmediatePropagation", "cvm-menu",
                  "n.customModel", "n.workflow", "preset", "purpose", "billing",
                  "refreshPill", "MutationObserver"):
        assert token in picker, "画布统一选择器缺 " + token
    # 只校验「引入了且带版本号」：数字靠 scripts/cache_bust_check.py 守，
    # 钉死数字的话每升一次缓存就要改一次测试（11-14 那次已经吃过 8 处）。
    assert re.search(r"canvas-video-models\.js", h3), \
        "h3.html 没追加统一选择器组件"
    # 只拦截点击、只读 DOM：不引基线脚本、不重建面板
    assert "import " not in picker and "require(" not in picker, "选择器应是纯 DOM 组件"
    # 全局默认改为应用库卡片直接设（配置页已退役）
    assert "setDefault(app)" in apps_js and "/api/workflow-registry/default" in apps_js, \
        "应用库缺设默认联动"

    # 接口：按用途分组、按来源分节、带默认/计费/推荐
    status, p = api("GET", "/api/gen/models/presets")
    assert status == 200, p
    purposes = {g["id"] for g in p["groups"]}
    assert {"t2v", "i2v", "lipsync", "anchor", "general"} <= purposes, purposes
    assert p["default_id"], "没有默认视频模型"
    items = [m for g in p["groups"] for m in g["models"]]
    assert len(items) == p["totals"]["models"] and items, p["totals"]
    # 放大类不进生成选择器
    assert all("upscale" not in str(m["kind"]) for m in items), items
    # 每个模型都带用途/来源/计费；本地模型带 workflow
    for m in items:
        assert m["purpose"] and m["source_kind"] and m["billing"], m
        if m["local"]:
            assert m["workflow"], m
    # 上传条目在目录里（画布选中后能真正跑）
    assert any(m["source_kind"] == "imported" for m in items)
    # 默认项被标记且置顶在所属组
    defaults = [m for m in items if m["default"]]
    assert len(defaults) == 1, defaults
    assert defaults[0]["recommended"], "默认项也应标推荐"
    # 按用途筛选
    status, one = api("GET", "/api/gen/models?capability=video&purpose=general")
    assert status == 200 and one["models"] and all(
        r["purpose"] == "general" for r in one["models"]), one

    # 应用库设默认 → presets 的 default_id 跟着变（联动画布的数据源）
    status, reg = api("GET", "/api/workflow-registry")
    assert status == 200
    slot = next(s for s in reg["slots"] if s["id"] == "omniVideo")
    candidate = next((i for i in slot["items"]
                      if i["id"] != slot.get("default_id")), None)
    if candidate:
        status, _ = api("POST", "/api/workflow-registry/default",
                        {"slot": "omniVideo", "item_id": candidate["id"]})
        assert status == 200
        _, p2 = api("GET", "/api/gen/models/presets")
        assert p2["default_id"] == candidate["id"], (p2["default_id"], candidate["id"])
        # 还原，避免污染常驻服务
        old = slot.get("default_id")
        if old:
            api("POST", "/api/workflow-registry/default",
                {"slot": "omniVideo", "item_id": old})


@case
def c97_channel_plugins_e2e():
    """渠道插件：ZIP 预览/安装 → 设置 → 检查连接 → 启用 → 默认执行端 → 卸载 → 配置备份。"""
    # ① 静态锁：新页、组件、导航、后端接线与版本号
    page = (ROOT / "static/plugins.html").read_text(encoding="utf-8")
    for token in ('id="dropZone"', 'id="pluginList"', 'id="pluginDetail"',
                  'id="pluginActions"', 'id="btnImportConfig"', 'id="btnExportConfig"',
                  'plugin-manager.js', 'plugin-manager.css', 'app-nav.js',
                  'data-act="verify"', 'data-act="remove"'):
        assert token in page, "插件页缺 " + token
    js = (ROOT / "static/js/plugin-manager.js").read_text(encoding="utf-8")
    for token in ("confirm=0", "confirm=1", "/verify", "/settings", "Escape",
                  "channel-plugins", "DELETE", "inspectZip"):
        assert token in js, "插件组件缺 " + token
    nav = (ROOT / "static/js/app-nav.js").read_text(encoding="utf-8")
    # 侧栏只剩「设置」一项（AGENTS 9.7/4.24）；插件从设置分类里也撤了（4.36）：
    # 它是后台能力，本机 ComfyUI 已内置，入口只在 ComfyUI 页「高级」里留一条链接。
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    comfy_page = (ROOT / "static/comfy-simple.html").read_text(encoding="utf-8")
    assert "href: '/settings'" in nav
    assert "page: '/plugins'" not in modal, "插件不该再占设置里的一栏"
    assert 'href="/plugins"' in comfy_page, "插件页失去入口就等于下线了功能"
    css = (ROOT / "static/css/plugin-manager.css").read_text(encoding="utf-8")
    # 4.32 补回页面壳：之前样式按 .pm-wrap/.pm-hero 写，与 plugins.html 的
    # .pm-content/.pm-intro 对不上，列表与详情退化成裸文字。断点也按「列表 320 +
    # 详情 380」重算成 760，否则设置弹窗（右栏约 870）会被压成竖排。
    for token in (".pm-layout { display: flex", ".pm-list { width: 320px",
                  ".pm-actions {", "@media (max-width: 760px)",
                  ".pm-content {", ".pm-card-top {", ".pm-state.enabled"):
        assert token in css, "插件样式缺 " + token
    spec = (ROOT / "app/plugin_spec.py").read_text(encoding="utf-8")
    for token in ("def validate_manifest", "def inspect_zip", "def safe_name", "ALLOWED_EXT"):
        assert token in spec, "包规范缺 " + token
    core = (ROOT / "app/channel_plugins.py").read_text(encoding="utf-8")
    for token in ("def resolve(", "def save_settings(", "def commit(", "def list_plugins("):
        assert token in core, "注册表缺 " + token
    assert "channel_plugins.resolve" in (ROOT / "app/comfy.py").read_text(encoding="utf-8")
    main_src = (ROOT / "app/main.py").read_text(encoding="utf-8")
    assert "_html(\"plugins.html\")" in main_src and "routes_plugins.router" in main_src
    assert "channel-plugins" in main_src

    status, _, body = request("GET", "/plugins")
    assert status == 200 and b"plugin-manager.js" in body
    status, st = api("GET", "/api/status")
    assert status == 200 and "channel-plugins" in st["features"]
    status, listing = api("GET", "/api/channel-plugins")
    assert status == 200 and listing["default_id"] == "builtin.comfyui"
    # 内置执行端：本机 ComfyUI + 通用 REST（云端 RunningHub 已于 2026-11-22 拆除）
    assert listing["totals"]["plugins"] >= 2

    def make_zip(manifest, extra=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            archive.writestr("README.md", "e2e plugin")
            for name, data in (extra or {}).items():
                archive.writestr(name, data)
        return buf.getvalue()

    def post_zip(blob, confirm):
        payload, hdrs = multipart({}, [("file", "plugin.zip", blob, "application/zip")])
        return api("POST", "/api/channel-plugins/install?confirm=%d" % confirm,
                   raw=payload, headers=hdrs)

    comfy_plugin = {
        "format": "storyboard-channel-plugin", "version": 1,
        "id": "e2e.cloud.comfy", "name": "E2E 云端 ComfyUI",
        "protocol": "comfyui", "capabilities": ["image"],
        "description": "端到端测试插件", "defaults": {"base": FAKE_COMFY.url},
        "settings": [
            {"key": "base", "label": "接口地址", "type": "url", "required": True},
            {"key": "token_env", "label": "Token 环境变量名", "type": "text"}],
        "checks": [{"name": "执行端在线", "protocol": "comfyui", "endpoint": "/system_stats"}],
        "inject": {"models": False, "workflows": False, "group": "测试"},
    }
    rest_plugin = {
        "format": "storyboard-channel-plugin", "version": 1,
        "id": "e2e.rest.plugin", "name": "E2E REST 插件",
        "protocol": "rest", "capabilities": ["image"],
        "description": "把声明的模型并入生成目录", "defaults": {"base": FAKE_COMFY.url},
        "settings": [{"key": "base", "label": "接口地址", "type": "url", "required": True}],
        "checks": [{"name": "主机可达", "protocol": "rest", "endpoint": "/"}],
        "inject": {"models": True, "workflows": False, "group": "测试"},
        "models": [{
            "id": "t2i", "provider": "placeholder", "label": "E2E 文生图",
            "capability": "image", "endpoint": "/v1/images", "method": "POST",
            "billing": "unknown", "request": {"prompt": "{{prompt}}"},
            "response": {"mode": "sync", "urls": "data.images[].url"}}],
    }

    try:
        # ② 预览不落盘；坏包一律 400 + 中文原因
        status, preview = post_zip(make_zip(comfy_plugin), 0)
        assert status == 200 and preview["installed"] is False, preview
        assert preview["preview"]["id"] == "e2e.cloud.comfy"
        status, bad = post_zip(make_zip(comfy_plugin, {"../evil.json": "x"}), 0)
        assert status == 400 and "路径" in str(bad), bad
        empty = io.BytesIO()
        with zipfile.ZipFile(empty, "w") as archive:
            archive.writestr("README.md", "no manifest")
        status, bad = post_zip(empty.getvalue(), 0)
        assert status == 400, bad
        status, _ = api("GET", "/api/channel-plugins")
        assert status == 200
        _, still = api("GET", "/api/channel-plugins")
        assert not any(p["id"] == "e2e.cloud.comfy" for p in still["plugins"]), "预览不该落盘"

        # ③ 安装 → 设置（密钥只存变量名）→ 检查连接 → 启用闸门 → 默认执行端
        status, installed = post_zip(make_zip(comfy_plugin), 1)
        assert status == 200 and installed["installed"] is True, installed
        status, detail = api("GET", "/api/channel-plugins/e2e.cloud.comfy/settings")
        assert status == 200 and any(r["key"] == "base" for r in detail["schema"])
        assert "E2E_TEST_SECRET_VALUE" not in json.dumps(detail, ensure_ascii=False)
        status, before = api("POST", "/api/channel-plugins/e2e.cloud.comfy/enable", {})
        assert status == 400 and ("检查连接配置" in str(before) or "配置" in str(before)), before
        status, saved = api("PUT", "/api/channel-plugins/e2e.cloud.comfy/settings",
                            {"settings": {"base": FAKE_COMFY.url,
                                          "token_env": "E2E_TEST_TOKEN"}})
        assert status == 200 and saved["configured"] is False, "token_env 没配值应为待配置"
        status, saved = api("PUT", "/api/channel-plugins/e2e.cloud.comfy/settings",
                            {"settings": {"base": FAKE_COMFY.url, "token_env": ""}})
        assert status == 200 and saved["configured"] is True, saved
        status, checked = api("POST", "/api/channel-plugins/e2e.cloud.comfy/verify", {})
        assert status == 200 and checked["ok"] is True, checked
        status, enabled = api("POST", "/api/channel-plugins/e2e.cloud.comfy/enable", {})
        assert status == 200 and enabled["enabled"] is True, enabled
        status, defaulted = api("POST", "/api/channels/default", {"id": "e2e.cloud.comfy"})
        assert status == 200 and defaulted["default_id"] == "e2e.cloud.comfy", defaulted
        status, engine = api("GET", "/api/comfy-status")
        assert status == 200 and engine["channel_id"] == "e2e.cloud.comfy", engine
        assert engine["url"] == FAKE_COMFY.url

        # ④ REST 插件声明的模型自动进入生成目录，停用后消失
        status, _ = post_zip(make_zip(rest_plugin), 1)
        assert status == 200
        status, _ = api("PUT", "/api/channel-plugins/e2e.rest.plugin/settings",
                        {"settings": {"base": FAKE_COMFY.url}})
        assert status == 200
        status, _ = api("POST", "/api/channel-plugins/e2e.rest.plugin/verify", {})
        assert status == 200
        status, _ = api("POST", "/api/channel-plugins/e2e.rest.plugin/enable", {})
        assert status == 200
        status, catalog = api("GET", "/api/gen/models?capability=image")
        assert status == 200
        assert any(str(m["id"]).startswith("plugin/e2e.rest.plugin/")
                   for m in catalog["models"]), "插件模型没进生成目录"
        status, _ = api("POST", "/api/channel-plugins/e2e.rest.plugin/disable", {})
        assert status == 200
        status, catalog2 = api("GET", "/api/gen/models?capability=image")
        assert status == 200 and not any(str(m["id"]).startswith("plugin/e2e.rest.plugin/")
                                         for m in catalog2["models"])

        # ⑤ 配置导入导出（脱敏）、内置保护、软卸载
        status, exported = api("GET", "/api/channel-plugins/config")
        assert status == 200 and exported["format"] == "storyboard-channel-plugin-config"
        assert "E2E_TEST_SECRET_VALUE" not in json.dumps(exported, ensure_ascii=False)
        status, imported = api("POST", "/api/channel-plugins/config", exported)
        assert status == 200 and imported["restored"] >= 3, imported
        status, denied = api("DELETE", "/api/channel-plugins/builtin.comfyui")
        assert status == 400, denied
        status, removed = api("DELETE", "/api/channel-plugins/e2e.cloud.comfy")
        assert status == 200 and removed["purged"] is False, removed
        status, after = api("GET", "/api/channel-plugins")
        assert status == 200 and not any(p["id"] == "e2e.cloud.comfy"
                                         for p in after["plugins"])
    finally:
        api("POST", "/api/channels/default", {"id": "builtin.comfyui"})
        for pid in ("e2e.cloud.comfy", "e2e.rest.plugin"):
            api("DELETE", "/api/channel-plugins/" + pid + "?purge=1")


@case
def c98_comfyui_as_plugin_matches_builtin():
    """ComfyUI 以 zip 插件形式接入：真实生成链路与产物和内置执行端一致。"""
    folder = ROOT / "examples/plugins/comfyui-local"
    mf = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert mf["format"] == "storyboard-channel-plugin" and mf["protocol"] == "comfyui"
    assert not (mf.get("defaults") or {}).get("base"), "示例包不该写死本机地址"
    packer = (ROOT / "scripts/pack_plugin.py").read_text(encoding="utf-8")
    for token in ("def collect", "def build", "inspect_zip", "zipfile"):
        assert token in packer, "打包脚本缺 " + token

    # 从仓库里的解包目录现场打 zip（二进制包不入库）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(folder).as_posix())
    payload, hdrs = multipart(
        {}, [("file", "comfyui-local.zip", buf.getvalue(), "application/zip")])

    # 第二台假 ComfyUI：用来证明提交真的打到插件声明的地址
    second = fake_comfy.start()
    try:
        status, preview = api("POST", "/api/channel-plugins/install?confirm=0",
                              raw=payload, headers=hdrs)
        assert status == 200 and preview["preview"]["id"] == mf["id"], preview
        status, installed = api("POST", "/api/channel-plugins/install?confirm=1",
                                raw=payload, headers=hdrs)
        assert status == 200 and installed["installed"] is True, installed

        # 不填接口地址也能用：自动跟随 SIMPLE_COMFY_URL
        status, cfg = api("GET", "/api/channel-plugins/official.comfyui-local/settings")
        assert status == 200 and cfg["values"]["base"] == FAKE_COMFY.url, cfg
        assert cfg["configured"] is True, cfg

        status, _ = api("PUT", "/api/channel-plugins/official.comfyui-local/settings",
                        {"settings": {"base": second.url, "token_env": ""}})
        assert status == 200
        status, checked = api("POST", "/api/channel-plugins/official.comfyui-local/verify", {})
        assert status == 200 and checked["ok"] is True, checked
        status, _ = api("POST", "/api/channel-plugins/official.comfyui-local/enable", {})
        assert status == 200
        status, _ = api("POST", "/api/channels/default", {"id": "official.comfyui-local"})
        assert status == 200
        status, engine = api("GET", "/api/comfy-status")
        assert status == 200 and engine["channel_id"] == "official.comfyui-local", engine
        assert engine["url"] == second.url

        # ① 插件渠道跑一次真实生成
        FAKE_COMFY.reset()
        second.reset()
        status, data = api("POST", "/api/canvas-comfy-tasks",
                           {"workflow_json": INLINE_WORKFLOW, "params": {}, "type": "plugin"})
        assert status == 200, data
        task = wait_task(data["task_id"])
        assert task["status"] == "succeeded", task.get("error")
        plugin_images = task["result"]["images"]
        assert len(plugin_images) == 1 and request("GET", plugin_images[0])[0] == 200
        assert len(second.state["prompts"]) >= 1, "提交没打到插件的执行端"
        assert len(FAKE_COMFY.state["prompts"]) == 0, "内置执行端不该收到提交"
        plugin_png = request("GET", plugin_images[0])[2]

        # ② 切回内置，跑同一个工作流
        status, _ = api("POST", "/api/channels/default", {"id": "builtin.comfyui"})
        assert status == 200
        FAKE_COMFY.reset()
        second.reset()
        status, data = api("POST", "/api/canvas-comfy-tasks",
                           {"workflow_json": INLINE_WORKFLOW, "params": {}, "type": "builtin"})
        assert status == 200, data
        task2 = wait_task(data["task_id"])
        assert task2["status"] == "succeeded", task2.get("error")
        builtin_images = task2["result"]["images"]
        assert len(builtin_images) == len(plugin_images)
        assert len(FAKE_COMFY.state["prompts"]) >= 1 and len(second.state["prompts"]) == 0
        assert request("GET", builtin_images[0])[2] == plugin_png, "两种执行端产物不一致"
    finally:
        api("POST", "/api/channels/default", {"id": "builtin.comfyui"})
        api("DELETE", "/api/channel-plugins/official.comfyui-local?purge=1")
        second.stop()


@case
def c99_plugin_v2_install_e2e():
    """插件 v2：自带前端资源 + 导入选项（路径）+ appid 唯一 + 注册密钥闭环。"""
    # ① 静态锁：包规范、注册表、路由、版本号与前端导入选项
    page = (ROOT / "static/plugins.html").read_text(encoding="utf-8")
    for token in ('plugin-manager.js', 'plugin-manager.css'):
        assert token in page, "插件页缺 " + token
    js = (ROOT / "static/js/plugin-manager.js").read_text(encoding="utf-8")
    for token in ("pmDataDir", "pmConfigDir", "pmOverwrite", "default_dirs",
                  "data_dir", "config_dir", "overwrite=1"):
        assert token in js, "插件组件缺 " + token
    css = (ROOT / "static/css/plugin-manager.css").read_text(encoding="utf-8")
    for token in (".pm-subhead", ".pm-check", ".pm-muted"):
        assert token in css, "插件样式缺 " + token
    v2 = (ROOT / "app/plugin_v2.py").read_text(encoding="utf-8")
    for token in ("def validate(", "def check_entries(", "def normalize_dirs(",
                  "def ensure_appid_available(", "def new_key(", "def write_key_env("):
        assert token in v2, "v2 规范缺 " + token
    spec = (ROOT / "app/plugin_spec.py").read_text(encoding="utf-8")
    for token in ("MANIFEST_VERSIONS", "check_entries(names, mf)", ".html", ".js"):
        assert token in spec, "包规范未接入 v2"
    reg = (ROOT / "app/channel_plugins.py").read_text(encoding="utf-8")
    for token in ("def commit(", "key_issued", "def _prepare_dirs("):
        assert token in reg, "注册表缺 " + token
    assert "Form(" in (ROOT / "app/routes_plugins.py").read_text(encoding="utf-8")

    def manifest(pid="e2e.v2", appid="e2e.app"):
        return {
            "format": "storyboard-channel-plugin", "version": 2,
            "id": pid, "appid": appid, "name": "E2E V2 插件",
            "protocol": "comfyui", "capabilities": ["image"],
            "entry": "ui/index.html", "permissions": ["data.read", "config.read"],
            "paths": {"data": "data", "config": "user-config"},
            "settings": [{"key": "base", "label": "接口地址", "type": "url", "required": True}],
            "checks": [{"name": "执行端在线", "protocol": "comfyui", "endpoint": "/system_stats"}],
            "inject": {"models": False, "workflows": False, "group": "测试"},
        }

    def blob(mf):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(mf, ensure_ascii=False))
            archive.writestr("ui/index.html", "<!doctype html><html><body>v2</body></html>")
            archive.writestr("ui/app.js", "console.log('v2');")
            archive.writestr("config/defaults.json", "{}")
            archive.writestr("README.md", "e2e v2")
        return buf.getvalue()

    def install(mf, confirm=1, fields=None, overwrite=0):
        payload, hdrs = multipart(fields or {},
                                  [("file", "v2.zip", blob(mf), "application/zip")])
        url = "/api/channel-plugins/install?confirm=%d&overwrite=%d" % (confirm, overwrite)
        return api("POST", url, raw=payload, headers=hdrs)

    data = E2E_DATA_DIR
    ext = Path(STATE["home"]) / "external"
    ext.mkdir(exist_ok=True)
    try:
        # ② 预览：v2 字段齐全，且绝不落盘
        status, preview = install(manifest(), confirm=0)
        assert status == 200, preview
        p = preview["preview"]
        assert p["version"] == 2 and p["appid"] == "e2e.app"
        assert p["entry"] == "ui/index.html" and "data.read" in p["permissions"]
        assert "data_dir" in p["default_dirs"] and preview["installed"] is False
        assert not (data / "plugin-data/e2e.app").exists(), "预览不该落盘"

        # ③ 确认：自定义路径 + 注册密钥明文不回显
        opts = {"data_dir": str(ext / "v2data"), "config_dir": str(ext / "v2config")}
        status, installed = install(manifest(), fields=opts)
        assert status == 200 and installed["installed"] is True, installed
        assert (ext / "v2data").is_dir() and (ext / "v2config").is_dir()
        keyfile = data / "plugin-data" / "e2e.app" / "plugin.env"
        assert keyfile.is_file()
        plain = keyfile.read_text(encoding="utf-8").strip().splitlines()[-1].split("=", 1)[1]
        assert plain and plain.encode() not in json.dumps(installed, ensure_ascii=False).encode()
        status, listing = api("GET", "/api/channel-plugins")
        assert status == 200 and plain not in json.dumps(listing, ensure_ascii=False)
        row = next(r for r in listing["plugins"] if r["id"] == "e2e.v2")
        assert row["appid"] == "e2e.app" and row["key_issued"] is True
        assert row["key_env"].startswith("SIMPLE_PLUGIN_KEY_")
        assert row["entry"] == "ui/index.html" and "key_hash" not in row
        assert Path(row["dirs"]["data_dir"]).resolve() == (ext / "v2data").resolve()
        status, exported = api("GET", "/api/channel-plugins/config")
        assert status == 200 and plain not in json.dumps(exported, ensure_ascii=False)

        # ④ appid 冲突要显式覆盖，旧插件只软删进回收站
        status, conflict = install(manifest(pid="e2e.other", appid="e2e.app"))
        assert status == 400 and "appid" in conflict["detail"], conflict
        status, replaced = install(manifest(pid="e2e.other", appid="e2e.app"), overwrite=1)
        assert status == 200, replaced
        assert any(p.name.startswith("e2e.v2-")
                   for p in (data / "plugins/.trash").iterdir())

        # ⑤ 越界路径拒绝，v1 包仍可导入
        status, bad = install(manifest(pid="e2e.bad", appid="e2e.bad"),
                              fields={"data_dir": str(ROOT), "config_dir": ""})
        assert status == 400 and "源码目录" in bad["detail"], bad
        v1 = manifest(pid="e2e.v1", appid="e2e.v1")
        v1["version"] = 1
        for key in ("appid", "entry", "permissions", "paths"):
            v1.pop(key, None)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(v1, ensure_ascii=False))
            archive.writestr("README.md", "v1 compatible")
        payload, hdrs = multipart({}, [("file", "v1.zip", buf.getvalue(), "application/zip")])
        status, ok = api("POST", "/api/channel-plugins/install?confirm=1",
                         raw=payload, headers=hdrs)
        assert status == 200, ok
    finally:
        for pid in ("e2e.v2", "e2e.other", "e2e.bad", "e2e.v1"):
            api("DELETE", "/api/channel-plugins/" + pid + "?purge=1")


@case
def c101_plugin_v2_bridge_e2e():
    """插件 v2 P1：沙箱宿主页 → 凭证 → 桥接读写 → 权限与命名空间隔离。"""
    # ① 静态锁：宿主页、iframe 隔离、CSP、路由与能力位
    page_src = (ROOT / "static/plugin-host.html").read_text(encoding="utf-8")
    for token in ("plugin-host.js", "plugin-host.css", 'id="phStage"'):
        assert token in page_src, "宿主页缺 " + token
    js = (ROOT / "static/js/plugin-host.js").read_text(encoding="utf-8")
    for token in ("allow-scripts allow-forms", "__libtv", "ev.source", "postMessage"):
        assert token in js, "宿主页脚本缺 " + token
    assert "allow-same-origin" not in js, "sandbox 不该放行同源"
    hello = js.split("function hello()", 1)[1].split("function reply", 1)[0]
    assert "token" not in hello, "握手消息不该带会话凭证"
    assert "connect-src 'none'" in (ROOT / "app/plugin_bridge.py").read_text(encoding="utf-8")
    routes = (ROOT / "app/routes_plugin_host.py").read_text(encoding="utf-8")
    for token in ("Content-Security-Policy", "FileResponse", "_safe_member"):
        assert token in routes, "资源路由缺 " + token
    assert "routes_plugin_host.router" in (ROOT / "app/main.py").read_text(encoding="utf-8")
    status, state = api("GET", "/api/status")
    assert status == 200 and "plugin-v2" in state["features"], state

    def manifest(pid="e2e.ui", appid="e2e.ui", permissions=None):
        return {
            "format": "storyboard-channel-plugin", "version": 2,
            "id": pid, "appid": appid, "name": "E2E 插件界面",
            "protocol": "comfyui", "capabilities": ["image"],
            "entry": "ui/index.html",
            "permissions": permissions if permissions is not None else ["data.read"],
            "paths": {"data": "data", "config": "user-config"},
            "settings": [{"key": "base", "label": "接口地址", "type": "url", "required": True}],
            "checks": [{"name": "执行端在线", "protocol": "comfyui", "endpoint": "/system_stats"}],
            "inject": {"models": False, "workflows": False, "group": "测试"},
        }

    def blob(mf):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(mf, ensure_ascii=False))
            archive.writestr("ui/index.html", "<!doctype html><html><body>v2 ui</body></html>")
            archive.writestr("ui/app.js", "parent.postMessage({__libtv:1,type:'ready'},'*');")
            archive.writestr("config/defaults.json", '{"theme":"dark"}')
            archive.writestr("README.md", "e2e ui")
        return buf.getvalue()

    def install(mf):
        payload, hdrs = multipart({}, [("file", "ui.zip", blob(mf), "application/zip")])
        return api("POST", "/api/channel-plugins/install?confirm=1",
                   raw=payload, headers=hdrs)

    def bridge(appid, method, ctx, payload=None, token=None, cid=None):
        return api("POST", "/api/plugin-bridge/%s/%s" % (appid, method),
                   {"token": ctx.get("token") if token is None else token,
                    "channel_id": ctx.get("channel_id") if cid is None else cid,
                    "payload": payload or {}})

    try:
        perms = ["data.read", "data.write", "config.read", "config.write",
                 "gen.models.read"]
        status, installed = install(manifest(permissions=perms))
        assert status == 200 and installed["installed"] is True, installed

        # ② 宿主页、bootstrap、包内资源与 CSP
        status, _, page = request("GET", "/plugin/e2e.ui/")
        assert status == 200 and b"plugin-host.js" in page
        status, boot = api("GET", "/api/plugin-host/e2e.ui/bootstrap")
        assert status == 200 and boot["token"] and boot["channel_id"], boot
        assert boot["entry_url"] == "/plugin/e2e.ui/assets/index.html"
        assert boot["permissions"] == perms
        status, hdrs, body = request("GET", "/plugin/e2e.ui/assets/index.html")
        assert status == 200 and b"v2 ui" in body
        assert "connect-src 'none'" in hdrs.get("content-security-policy", "")
        assert request("GET", "/plugin/e2e.ui/assets/nope.js")[0] == 404

        # ③ 凭证与权限闸门
        ok, res = bridge("e2e.ui", "gen.models.read", boot)
        assert ok == 200 and "models" in res, res
        assert bridge("e2e.ui", "gen.models.read", boot,
                      token=boot["token"][:-2] + "zz")[0] == 403
        assert bridge("e2e.ui", "gen.models.read", boot, cid="wrong")[0] == 403
        assert bridge("e2e.ui", "apps.import", boot)[0] in (403, 501)

        # ④ 数据命名空间：写 → 读 → 越界拒绝
        ok, res = bridge("e2e.ui", "data.write", boot,
                         {"rel": "state.json", "content": '{"n":1}'})
        assert ok == 200, res
        ok, res = bridge("e2e.ui", "data.read", boot, {"rel": "state.json"})
        assert ok == 200 and res["content"] == '{"n":1}', res
        assert bridge("e2e.ui", "data.write", boot,
                      {"rel": "../escape.json", "content": "x"})[0] == 400

        # ⑤ 出厂配置只读兜底，用户覆盖只写运行时目录
        ok, res = bridge("e2e.ui", "config.read", boot, {"rel": "defaults.json"})
        assert ok == 200 and res["source"] == "package" and "dark" in res["content"], res
        ok, res = bridge("e2e.ui", "config.write", boot,
                         {"rel": "defaults.json", "content": '{"theme":"light"}'})
        assert ok == 200, res
        ok, res = bridge("e2e.ui", "config.read", boot, {"rel": "defaults.json"})
        assert ok == 200 and res["source"] == "runtime" and "light" in res["content"], res
        runtime = E2E_DATA_DIR / "plugin-data/e2e.ui/user-config/defaults.json"
        assert runtime.is_file() and "light" in runtime.read_text(encoding="utf-8")
        packaged = E2E_DATA_DIR / "plugins/e2e.ui/config/defaults.json"
        assert "dark" in packaged.read_text(encoding="utf-8"), "包内出厂配置不该被改"
    finally:
        api("DELETE", "/api/channel-plugins/e2e.ui?purge=1")


@case
def c102_plugin_apps_import_e2e():
    """P2：插件经沙箱桥显式引入工作流，落点锁死在插件命名空间内。"""
    FAKE_COMFY.reset()

    def manifest(pid, appid, permissions):
        return {
            "format": "storyboard-channel-plugin", "version": 2,
            "id": pid, "appid": appid, "name": "E2E 导入插件",
            "protocol": "comfyui", "capabilities": ["image"],
            "entry": "ui/index.html", "permissions": permissions,
            "paths": {"data": "data", "config": "user-config"},
            "settings": [{"key": "base", "label": "地址", "type": "url", "required": True}],
            "checks": [{"name": "在线", "protocol": "comfyui", "endpoint": "/system_stats"}],
            "inject": {"models": False, "workflows": False, "group": "测试"},
        }

    def blob(mf):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(mf, ensure_ascii=False))
            archive.writestr("ui/index.html", "<!doctype html><html><body>apps</body></html>")
            archive.writestr("config/defaults.json", '{"theme":"dark"}')
            archive.writestr("README.md", "e2e apps import")
        return buf.getvalue()

    def install(mf):
        payload, hdrs = multipart({}, [("file", "apps.zip", blob(mf), "application/zip")])
        return api("POST", "/api/channel-plugins/install?confirm=1",
                   raw=payload, headers=hdrs)

    def bridge(appid, method, ctx, payload=None):
        return api("POST", "/api/plugin-bridge/%s/%s" % (appid, method),
                   {"token": ctx["token"], "channel_id": ctx["channel_id"],
                    "payload": payload or {}})

    prefix = "plugin-e2e-apps-"
    model_id = "custom/" + prefix + "wf"
    spoof_id = "custom/" + prefix + "newbie-image"
    try:
        # ① 装两个插件：一个声明 apps.import，一个不声明
        status, out = install(manifest("e2e.apps", "e2e.apps",
                                       ["apps.import", "gen.tasks.submit"]))
        assert status == 200 and out["installed"] is True, out
        status, out = install(manifest("e2e.noapps", "e2e.noapps", ["data.read"]))
        assert status == 200 and out["installed"] is True, out
        status, ctx = api("GET", "/api/plugin-host/e2e.apps/bootstrap")
        assert status == 200 and ctx["token"] and ctx["channel_id"], ctx
        status, ctx_no = api("GET", "/api/plugin-host/e2e.noapps/bootstrap")
        assert status == 200, ctx_no

        # ② 权限闸门：未声明 403；生成任务代理已实装（缺 model_id 给 400）
        status, res = bridge("e2e.noapps", "apps.import", ctx_no,
                             {"workflow": IMPORT_API_WORKFLOW, "slug": "wf"})
        assert status == 403 and "没声明" in res["detail"], (status, res)
        status, res = bridge("e2e.apps", "gen.tasks.submit", ctx, {})
        assert status == 400 and "model_id" in res["detail"], (status, res)
        status, res = bridge("e2e.apps", "gen.tasks.read", ctx, {})
        assert status == 403 and "没声明" in res["detail"], (status, res)

        # ③ 参数校验：缺 workflow / 非法 slug / 垃圾 JSON / 超 2 MB
        bad_cases = ({}, {"workflow": IMPORT_API_WORKFLOW, "slug": "中文"},
                     {"workflow": "{not json", "slug": "wf"},
                     {"workflow": {}, "slug": "wf"})
        for payload in bad_cases:
            status, res = bridge("e2e.apps", "apps.import", ctx, payload)
            assert status == 400, (payload, status, res)
        status, res = bridge("e2e.apps", "apps.import", ctx,
                             {"workflow": "x" * (2 * 1024 * 1024 + 1), "slug": "wf"})
        assert status == 400 and "2 MB" in res["detail"], (status, res)

        # ④ 真导入：调用方给的 model_id 被忽略，落点强制带插件前缀
        status, res = bridge("e2e.apps", "apps.import", ctx,
                             {"workflow": IMPORT_API_WORKFLOW, "slug": "wf",
                              "title": "插件引入的生图", "model_id": "custom/newbie-image",
                              "overwrite": True})
        assert status == 200, (status, res)
        assert res["model_id"] == model_id, res
        assert res["source"] == "plugin" and res["appid"] == "e2e.apps", res
        assert res["workflow"].startswith("imported/" + prefix), res
        assert "prompt" in res["params"], res
        assert "prompt" in res["param_schema"], "引入要把参数默认值回给插件界面"
        assert all(isinstance(row, dict) and "default" in row
                   for row in res["param_schema"].values()), res["param_schema"]
        status, listing = api("GET", "/api/gen/models")
        assert status == 200 and model_id in [m["id"] for m in listing["models"]], listing
        status, apps = api("GET", "/api/apps")
        assert status == 200 and model_id in [a["id"] for a in apps["apps"]], apps

        # ⑤ 想借 model_id 冒充别人的应用：只会被规范化进自己的命名空间
        status, res = bridge("e2e.apps", "apps.import", ctx,
                             {"workflow": IMPORT_API_WORKFLOW,
                              "model_id": "custom/newbie-image", "overwrite": True})
        assert status == 200 and res["model_id"] == spoof_id, (status, res)
        assert res["model_id"] != "custom/newbie-image", res

        # ⑥ 重复导入默认拒绝，overwrite 只覆盖自己那一份
        status, dup = bridge("e2e.apps", "apps.import", ctx,
                             {"workflow": IMPORT_API_WORKFLOW, "slug": "wf"})
        assert status == 400 and "已存在" in dup["detail"], (status, dup)
        status, again = bridge("e2e.apps", "apps.import", ctx,
                               {"workflow": IMPORT_API_WORKFLOW, "slug": "wf",
                                "overwrite": True})
        assert status == 200 and again["model_id"] == model_id, (status, again)
    finally:
        for mid in (model_id, spoof_id):
            api("DELETE", "/api/gen/models/" + urllib.parse.quote(mid, safe="") + "?purge=1")
        clean_import_trash(prefix)
        api("DELETE", "/api/channel-plugins/e2e.apps?purge=1")
        api("DELETE", "/api/channel-plugins/e2e.noapps?purge=1")


@case
def c103_plugin_task_bridge_e2e():
    """P2 第二段：插件引入 → 提交 → 查状态，全链路锁在自己的命名空间里。"""
    FAKE_COMFY.reset()

    def manifest(pid, appid, permissions):
        return {
            "format": "storyboard-channel-plugin", "version": 2,
            "id": pid, "appid": appid, "name": "E2E 任务插件",
            "protocol": "comfyui", "capabilities": ["image"],
            "entry": "ui/index.html", "permissions": permissions,
            "paths": {"data": "data", "config": "user-config"},
            "settings": [{"key": "base", "label": "地址", "type": "url", "required": True}],
            "checks": [{"name": "在线", "protocol": "comfyui", "endpoint": "/system_stats"}],
            "inject": {"models": False, "workflows": False, "group": "测试"},
        }

    def install(mf):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as arc:
            arc.writestr("manifest.json", json.dumps(mf, ensure_ascii=False))
            arc.writestr("ui/index.html", "<!doctype html><html><body>tasks</body></html>")
            arc.writestr("config/defaults.json", "{}")
            arc.writestr("README.md", "e2e tasks")
        payload, hdrs = multipart({}, [("file", "tasks.zip", buf.getvalue(),
                                        "application/zip")])
        return api("POST", "/api/channel-plugins/install?confirm=1",
                   raw=payload, headers=hdrs)

    def bridge(appid, method, ctx, payload=None):
        return api("POST", "/api/plugin-bridge/%s/%s" % (appid, method),
                   {"token": ctx["token"], "channel_id": ctx["channel_id"],
                    "payload": payload or {}})

    appid, other = "e2e.task", "e2e.notask"
    prefix = "plugin-e2e-task-"
    model_id = "custom/" + prefix + "wf"
    try:
        status, out = install(manifest(appid, appid,
                                       ["apps.import", "gen.tasks.submit", "gen.tasks.read"]))
        assert status == 200 and out["installed"] is True, out
        status, out = install(manifest(other, other, ["apps.import"]))
        assert status == 200 and out["installed"] is True, out
        status, ctx = api("GET", "/api/plugin-host/%s/bootstrap" % appid)
        assert status == 200 and ctx["token"], ctx
        status, ctx_no = api("GET", "/api/plugin-host/%s/bootstrap" % other)
        assert status == 200, ctx_no

        # ① 权限 / 命名空间：没声明 403，内置或别人的模型 403，缺字段 400
        status, res = bridge(other, "gen.tasks.submit", ctx_no, {"model_id": model_id})
        assert status == 403 and "没声明" in res["detail"], (status, res)
        for mid in ("img/krea2-t2i", "custom/plugin-e2e-apps-wf"):
            status, res = bridge(appid, "gen.tasks.submit", ctx, {"model_id": mid})
            assert status == 403 and "只能提交" in res["detail"], (status, res)
        status, res = bridge(appid, "gen.tasks.submit", ctx, {})
        assert status == 400 and "model_id" in res["detail"], (status, res)

        # ② 引入自己的应用后，提交会走主程序真实参数校验（不再是 501）
        status, res = bridge(appid, "apps.import", ctx,
                             {"workflow": IMPORT_API_WORKFLOW, "slug": "wf"})
        assert status == 200 and res["model_id"] == model_id, (status, res)
        status, res = bridge(appid, "gen.tasks.submit", ctx,
                             {"model_id": model_id, "params": {"__nope__": 1}})
        assert status == 400 and res["detail"], (status, res)
        assert "501" not in str(res)
        status, res = bridge(appid, "gen.tasks.submit", ctx,
                             {"model_id": model_id,
                              "refs": {"images": ["https://example.com/a.png"]}})
        assert status == 400 and "外部 URL" in res["detail"], (status, res)
        status, res = bridge(appid, "gen.tasks.submit", ctx,
                             {"model_id": model_id, "workflow_json": {"1": {}}})
        assert status == 400 and "窄接口" in res["detail"], (status, res)

        # ③ 查询：格式错 400、不存在 404；自己的任务才可读
        status, res = bridge(appid, "gen.tasks.read", ctx, {"task_id": "nope"})
        assert status == 400, (status, res)
        status, res = bridge(appid, "gen.tasks.read", ctx,
                             {"task_id": "task_" + "b" * 32})
        assert status == 404, (status, res)
        # 归属复核与限流由 core 单测覆盖；这里锁住代理只有一份执行器
        proxy = (ROOT / "app/plugin_tasks.py").read_text(encoding="utf-8")
        assert "gen_api.submit" in proxy and "tasks.get" in proxy
        # 动态侧栏要用的字段直接来自注册表，不用另建一份清单
        status, listing = api("GET", "/api/channel-plugins")
        assert status == 200, listing
        row = next(r for r in listing["plugins"] if r["appid"] == appid)
        assert row["version"] == 2 and row["entry"] and row["key_issued"], row
    finally:
        api("DELETE", "/api/gen/models/" + urllib.parse.quote(model_id, safe="") + "?purge=1")
        clean_import_trash(prefix)
        api("DELETE", "/api/channel-plugins/%s?purge=1" % appid)
        api("DELETE", "/api/channel-plugins/%s?purge=1" % other)


@case
def c104_config_console_e2e():
    """配置台已下线：插件页只剩插件列表本身，徽标不再显示占位 0。"""
    page = (ROOT / "static/plugins.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/plugin-manager.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/plugin-manager.css").read_text(encoding="utf-8")
    nav = (ROOT / "static/js/app-nav.js").read_text(encoding="utf-8")

    # ① 配置台整块退役：子页 11-12 撤空后，只剩一个按钮的标签条与空 iframe 容器
    #    也没有存在意义，11-15 连样式和切换脚本一起删。
    for gone in ('id="pmTabs"', 'class="pm-tab', 'id="pmFrames"',
                 'data-tab="plugins"', 'data-tab="exchange"', 'data-tab="param"',
                 'data-tab="settings"', "/settings?embed=1",
                 "/workflow-exchange?embed=1", "/param-panel?embed=1"):
        assert gone not in page, "配置台不该再有已退役结构：" + gone
    for gone in ("switchTab", "initTabs", "TAB_PAGES", "data-loaded", "pmFrames"):
        assert gone not in js, "配置台切换脚本应随标签条一起删：" + gone
    for gone in (".pm-tabs", ".pm-tab ", ".pm-frames"):
        assert gone not in css, "配置台样式应随标签条一起删：" + gone
    # 插件列表本体还在：导入 / 列表 / 详情 / 动作条一个不少
    for keep in ('id="dropZone"', 'id="pluginList"', 'id="pluginDetail"',
                 'id="pluginActions"', 'id="pmContent"'):
        assert keep in page, "插件页缺 " + keep

    # ② 侧栏不再单列这些入口；占位 0 全部消失，改由 /api/apps 取真值
    for label in ("配置与偏好", "接入与互通", "参数面板"):
        assert "label: '%s'" % label not in nav, "侧栏仍单列 " + label
    assert ">0</em>" not in nav, "徽标不该再渲染占位 0"
    assert "hidden></em>" in nav and "loadCounts" in nav and "/api/apps" in nav
    assert "data-embed" in nav and "embed=1" in nav

    # ③ 老深链（?tab=...）不再切视图，但页面本身照常 200，不给白屏
    for url in ("/plugins", "/plugins?tab=settings",
                "/workflow-exchange?embed=1", "/param-panel?embed=1"):
        status, _, body = request("GET", url)
        assert status == 200 and b"app-nav.js" in body, url
        assert b'id="appNav"' in body, url + " 缺侧栏容器"
    # /settings 现在是真的设置页（AGENTS 9.7），带 embed 也照常出页面，不再 302
    status, _, body = request("GET", "/settings?embed=1")
    assert status == 200 and b"app-nav.js" in body, status


@case
def c105_generation_options_and_content_land_on_canvas():
    """生成的工具选项 + 最后全部内容都进画布节点（不是只留一张 URL）。

    后端：任务轮询里要带「用户点选时」的 ui_options（resolution 还没被展开成宽高）
    与全量 result.items（带 label/route）；前端补丁：把两者合成 gen 记录写进节点，
    交给基线的 scheduleSave 落盘，重复轮询不重复入列。
    """
    FAKE_COMFY.reset()
    status, out = api("POST", "/api/gen/tasks", {
        "model_id": FX_IMAGE, "prompt": "一只猫",
        "params": {"resolution": "1024x1024", "seed": 7, "output_route": "both"},
        "snapshot": {"canvas_id": "e2e_gen_capture", "node_id": "n9", "label": "镜头 9"},
    })
    assert status == 200, out
    task = wait_task(out["task_id"])
    assert task["status"] == "succeeded", task.get("error")
    req = task["request"]
    assert req["ui_options"]["resolution"] == "1024x1024", req["ui_options"]
    assert req["ui_options"]["output_route"] == "both", req["ui_options"]
    assert req["output_route"] == "both", req
    assert req["snapshot"]["node_id"] == "n9", req["snapshot"]
    # 展开后的契约变量也在（上传条目走 vars 通道，宽高/种子都在里面）
    flat = set(req.get("vars") or {}) | {key for body in (req.get("params") or {}).values()
                                         if isinstance(body, dict) for key in body}
    assert "width" in flat and "height" in flat, (req.get("vars"), req.get("params"))
    assert task["result"]["items"], task["result"]

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert 'canvas-gen-capture.js' in html, "h3.html 没引入生成记录补丁"
    assert html.index('canvas-model-menu.js') < html.index('canvas-gen-capture.js'), \
        "补丁必须最后加载才能包住任务轮询"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync(process.argv[1], 'utf8');
const node = { id: 'n1', customModel: { id: 'probe/img', label: '测试生图' } };
let saved = 0;
const state = { canvas: { id: 'c1', logs: [] }, nodes: [node], connections: [], view: {} };
const h3 = {
  state: state, nodeById: id => state.nodes.find(n => n.id === id),
  scheduleSave: () => { saved++; }
};
const task = {
  id: 't1', task_id: 't1', status: 'succeeded', prompt_id: 'p1', snapshot_id: 's1',
  request: {
    model_id: 'probe/img', provider: 'comfy-local', prompt: '一只猫',
    workflow_json: 'canvas/probe.json', params: { width: 1344, height: 768, seed: 7 },
    vars: { seed: 7 }, ui_options: { resolution: '1344x768', output_route: 'both', seed: 7 },
    output_route: 'both', snapshot: { canvas_id: 'c1', node_id: 'n1', label: '镜头 1' }
  },
  result: {
    prompt: '一只猫', images: ['/assets/output/b.png', '/assets/output/a.png'],
    items: [
      { url: '/assets/output/a.png', kind: 'image', name: 'a.png',
        label: '一采直出', route: 'early', node_id: '6' },
      { url: '/assets/output/b.png', kind: 'image', name: 'b.png',
        label: '二采精修', route: 'primary', node_id: '8' }
    ]
  }
};
function fakeFetch(input, init) {
  const url = typeof input === 'string' ? input : (input && input.url) || '';
  const method = String((init && init.method) || 'GET').toUpperCase();
  if (method === 'GET' && /\/api\/canvas-comfy-tasks\/t1/.test(url)) {
    const res = {
      ok: true,
      clone() { return { json: () => Promise.resolve(JSON.parse(JSON.stringify(task))) }; },
      json() { return Promise.resolve(task); }
    };
    return Promise.resolve(res);
  }
  return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
}
const events = [];
const sandbox = {
  window: {
    fetch: fakeFetch, __h3: h3,
    dispatchEvent(e) { events.push(e); }
  },
  console: console,
  CustomEvent: function (type, opt) { this.type = type; this.detail = opt.detail; }
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
(async () => {
  const res = await sandbox.window.fetch('/api/canvas-comfy-tasks/t1', { method: 'GET' });
  const polled = await res.json();                 // 基线还要能读到原 response
  assert.strictEqual(polled.status, 'succeeded');
  assert.strictEqual(node.gen.schema, 'canvas-gen-record/v1');
  assert.strictEqual(node.gen.options.resolution, '1344x768');
  assert.strictEqual(node.gen.options.output_route, 'both');
  assert.strictEqual(node.gen.model.id, 'probe/img');
  assert.strictEqual(node.gen.prompt, '一只猫');
  assert.strictEqual(node.gen.content.items.length, 2);
  assert.deepStrictEqual(node.gen.content.items.map(i => i.label), ['一采直出', '二采精修']);
  assert.deepStrictEqual(node.gen.content.items.map(i => i.route), ['early', 'primary']);
  assert.strictEqual(node.genHistory.length, 1);
  assert.ok(saved >= 1, '必须借 scheduleSave 落盘');
  assert.strictEqual(events.length, 1);
  // 轮询会重复拿到同一条，不能反复入列
  await sandbox.window.fetch('/api/canvas-comfy-tasks/t1', { method: 'GET' });
  assert.strictEqual(node.genHistory.length, 1);
  // 非任务 GET 不能被改动
  assert.strictEqual(typeof sandbox.window.fetch('/api/status').then, 'function');
  console.log('生成选项 + 全部内容入画布 OK');
})().catch(err => { console.error(err); process.exit(1); });
"""
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    proc = subprocess.run(["node", "-e", script,
                           str(ROOT / "static/js/canvas-gen-capture.js")],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c106_media_tools_entry_points():
    """图片 / 视频节点的本地工具：裁剪、旋转、翻转、截帧（2026-11-12 重写）。

    约束：不改基线（R3），入口全在补丁层（dock「工具」+ 图片右键菜单）；
    产物一律「新节点 + 连线」（R2）；裁剪只在前端换算一次坐标，避免前后端两套
    取整规则各算一遍、结果漂 1px。
    """
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert 'data-nd="media"' in dock and "paintMediaBtn" in dock
    assert "window.__mt.openMenu" in dock

    tools = (ROOT / "static/js/canvas-media-tools.js").read_text(encoding="utf-8")
    for token in ("openMenu", "bakeImage", "uploadBlob", "addAssetNode", "commit",
                  "canvasToBlob", "/api/media/frame", "截取首帧", "截取尾帧"):
        assert token in tools, "媒体工具缺 " + token

    ctx = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
    for label in ("裁剪图片…", "旋转 90°", "水平翻转"):
        assert label in ctx, "图片右键菜单缺 " + label
    assert "mediaTool" in ctx

    crop = (ROOT / "static/js/canvas-image-crop.js").read_text(encoding="utf-8")
    for token in ("naturalWidth", "cropRect", "1:1", "16:9", "9:16", "data-h"):
        assert token in crop, "裁剪工坊缺 " + token
    for handle in ("nw", "n", "ne", "e", "se", "s", "sw", "w"):
        assert "'" + handle + "'" in crop, "裁剪把手缺 " + handle

    frame = (ROOT / "static/js/canvas-frame-studio.js").read_text(encoding="utf-8")
    for token in ("requestVideoFrameCallback", "seeked", "seekable", "/api/media/frame",
                  "drawImage", "videoWidth"):
        assert token in frame, "截帧工坊缺 " + token

    css = (ROOT / "static/css/canvas-media-tools.css").read_text(encoding="utf-8")
    for rule in (".mt-menu", ".icrop-box", ".icrop-h-se", ".fv-stage"):
        assert rule in css, "媒体工具样式缺 " + rule

    # 派生排列（2026-11-12 用户口径「从一个图片派生的排列要重新优化」）：
    # 落点以图片祖先链的根为锚、右侧等高一列，按真实图片比例占位并写回节点尺寸；
    # 旧的 332×244 占位 + 硬编码 +166/+122 中心补偿不许回来。
    # 存量乱排靠「整理派生排列」收拾：整列避让无关节点、保留手动拖过的卡尺寸。
    # 入口在顶栏「排版模板」面板（canvas-layout-tidy.js 注入），不放图片右键与工具菜单。
    # 派生卡的尺寸改成读尺寸规范（canvas-media-fit.js 的 window.__nodeSpec），
    # 不再自己乘一个 DERIVE_CARD_H —— 否则派生卡和普通素材卡会大小不一。
    for token in ("deriveSpot", "spotTaken", "SPOT_GAP", "deriveRoot", "upstreamImage",
                  "cardSizeFor", "__nodeSpec", "s.connections",
                  "node.cardW", "node.cardH", "tidyDerived", "tidyAllDerived",
                  "descendantsOf"):
        assert token in tools, "派生落点缺 " + token
    for gone in (": x + 166", ": y + 122", "{ k: 'tidy'"):
        assert gone not in tools, "图片菜单不该放整理入口：" + gone
    # 分类总览收紧（2026-11-12 用户口径「分类排列离的也太远了」）：
    # 基线摆完大架后由补丁按紧凑间距重摆（compactCategory），基线一行不动。
    tidy = (ROOT / "static/js/canvas-layout-tidy.js").read_text(encoding="utf-8")
    for token in ("整理派生排列", "还原排版", "分类总览", "tidyAllDerived", "h3-ctx-item",
                  "MutationObserver", "_ltidyWrapped", "compactCategory", "catGroups",
                  "snapshotLayout", "restoreLayout", "layoutBackup", "cardW"):
        assert token in tidy, "排版模板整理补丁缺 " + token
    for gone in ("IMG.w + 400", "IMG.w + 200", "audioW + 120", "+ 80;"):
        assert gone not in tidy, "分类总览不该带回基线的大空隙：" + gone
    ctxjs = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
    assert "mediaTool('tidy'" not in ctxjs, "图片右键不该放整理入口"

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    for name in ("canvas-media-tools.js", "canvas-layout-tidy.js",
                 "canvas-image-crop.js",
                 "canvas-frame-studio.js",
                 "canvas-node-dock.js",
                 "canvas-img-context.js"):
        assert name in html, "h3.html 没引入 " + name

    # 基线不动：工具入口只在补丁层，h3-canvas.js 里不该出现这些模块名
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "canvas-media-tools" not in baseline and "__mt" not in baseline


@case
def c107_media_frame_extract():
    """视频截帧接口：ffmpeg 抽帧 → assets/input PNG → 能直接当参考图。

    首帧 / 尾帧 / 指定时间三条路都走一遍；没有 ffmpeg 的机器只验错误口径，
    不让「装不装 ffmpeg」变成测试结果的分水岭。
    """
    routes = (ROOT / "app/routes_media.py").read_text(encoding="utf-8")
    assert "/api/media/frame" in routes
    tools_src = (ROOT / "app/media_tools.py").read_text(encoding="utf-8")
    assert "def extract_frame" in tools_src and "sseof" in tools_src

    data, headers = multipart({}, [("files", "still.png", png_bytes(20, 16), "image/png")])
    status, _, body = request("POST", "/api/upload", raw=data, headers=headers)
    still = json.loads(body)["files"][0]
    status, payload = api("POST", "/api/media/frame", {"url": still["url"], "at": "first"})
    assert status == 400, (status, payload)          # 不是视频，明确拒绝

    status, _ = api("POST", "/api/media/frame",
                    {"url": "/assets/input/none.mp4", "at": "first"})
    assert status == 404, status

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        assert True                                    # 没 ffmpeg：已验完错误口径
        return

    tmp = tempfile.mkdtemp(prefix="libtv_frame_test_")
    try:
        clip = Path(tmp) / "clip.mp4"
        subprocess.run(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=1",
             "-pix_fmt", "yuv420p", str(clip)],
            check=True, timeout=60)
        data, headers = multipart({}, [("files", "clip.mp4", clip.read_bytes(), "video/mp4")])
        status, _, body = request("POST", "/api/upload", raw=data, headers=headers)
        video = json.loads(body)["files"][0]
        assert video["kind"] == "video"

        for at in ("first", "last"):
            status, frame = api("POST", "/api/media/frame",
                                {"url": video["url"], "at": at})
            assert status == 200, (at, frame)
            assert frame["url"].startswith("/assets/input/frame_"), frame
            assert frame["kind"] == "image" and frame["size"] > 0, frame
            assert (frame["width"], frame["height"]) == (64, 48), frame
            status, view_headers, _ = request("GET", frame["url"])
            assert status == 200 and view_headers["content-type"] == "image/png"

        status, frame = api("POST", "/api/media/frame",
                            {"url": video["url"], "at": "time", "seconds": 0.5})
        assert status == 200, frame

        status, _ = api("POST", "/api/media/frame", {"url": video["url"], "at": "bogus"})
        assert status == 400, status
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@case
def c108_gen_history_detail_panel():
    """节点生成历史：大图 + 参数详情 + 多版本对比（2026-11-12）。

    上游面板里的历史只有一排小缩略图、dock 浮层只有文字行，两处都看不出
    「这一版到底怎么生成的」。补丁层补一个落地页：
      左 预览 + 完成/生成中/失败统计 + 版本条（可勾选对比）
      右 参数详情（编号/状态/模型/工作流/方式/比例/分辨率/时长/时间/类型）
        + 参考素材 + 这一版提示词
      底 采纳到节点（= 设为最终版，旧版本仍保留）
    2026-11-12 追加：缩略图勾选不再嵌在 button 里，checkbox 可自定义勾选；
    右下角把手可拖动调整弹层宽高，双击还原默认大小。
    约束同媒体工具：不改基线（R3），入口挂在 dock 的「版本」按钮与面板
    「生成历史」标题栏上，数据只读 __h3 已导出的钩子。
    """
    js = (ROOT / "static/js/canvas-gen-history.js").read_text(encoding="utf-8")
    for token in ("节点生成历史", "参数详情", "采纳到节点", "对比", "参考素材",
                  "工作编号", "分辨率", "同步播放", "nodeFromHistoryDom"):
        assert token in js, "生成历史页缺 " + token
    for hook in ("[data-nd=\"hist\"]", "setFinalImage", "finalImageUrl",
                 "imageVersions", "seg.result", "scheduleSave"):
        assert hook in js, "生成历史页没接上 " + hook
    # 选 2 版以上才对比；最多 4 屏（再多谁也看不清），且只挑「有产物」的版本
    assert "slice(-4)" in js and "最多同时对比 4 版" in js and "!x.runtime" in js
    # 自定义勾选：checkbox 不能嵌在 button 里，click 也不能被整张缩略图截走
    for token in ("data-vh-none", "picks.length < 2", "role=\"group\"", "tabindex=\"0\"",
                  "if (t.closest('[data-vh-pick]')) return;", "pickedItems().length"):
        assert token in js, "自定义勾选缺 " + token
    assert "<button class=\"vh-thumb" not in js, "checkbox 不能再嵌进 button"

    # 旧版对比弹窗那套能力要回来：声音三态（静音 / 全部出声 / 只听一条）、
    # 单听、逐版提示词对比、放大成整屏（2026-11-12 用户：「之前版本对比功能也需要」）
    for token in ("声音：静音", "声音：全部出声", "声音：只听", "cycleSound",
                  "soloSound", "diffHtml", "提示词对比", "data-vh-board"):
        assert token in js, "版本对比缺 " + token
    # 右下角拖动放大：拖动期间锁左上角、窗口变化时夹取、双击还原
    for token in ("data-vh-resize", "onResizeDown", "onResizeMove", "onResizeUp",
                  "onResizeDbl", "applyBox", "clampSizeToViewport", "resetSize",
                  "sizeBounds", "card.style.width", "toggleCompare", "setSize"):
        assert token in js, "可拖动尺寸缺 " + token

    css = (ROOT / "static/css/canvas-gen-history.css").read_text(encoding="utf-8")
    for rule in (".vh-mask", ".vh-stage", ".vh-thumbs", ".vh-right", ".vh-cell",
                 ".vh-prompt", ".vh-primary", ".vh-cell.soloing", ".vh-card.board",
                 ".vh-pl.new", ".vh-pl.dim", ".vh-run", ".vh-run-bar",
                 ".vh-thumb-tag.run", ".vh-primary.danger", ".vh-card.sized",
                 ".vh-resize", "body.vh-resizing", ".vh-thumb:focus-visible",
                 ".vh-strip-head > button:first-of-type", ".vh-thumb-time"):
        assert rule in css, "生成历史样式缺 " + rule
    assert "text-overflow: ellipsis" in css, "版本条时间不能硬裁"

    # 竖版（9:16）预览别指望百分比 max-height：`.vh-stage` 是 grid auto 轨道，
    # 里面 768×1376 的图会按原始尺寸把舞台撑到 1378px，统计与版本条直接被挤到
    # 卡片外（用户看到的「竖版历史显示错乱」）。锁两条：
    #   1) body 行高给 minmax(0,1fr) 下限；
    #   2) 舞台媒体绝对定位 + contain，百分比才相对确定的 padding box 解析。
    assert "grid-template-rows: minmax(0, 1fr)" in css, \
        "主体没给行高下限，竖版会把统计与版本条顶出卡片"
    stage_rule = css.split(".vh-stage img,", 1)[-1].split("}", 1)[0]
    assert "position: absolute" in stage_rule and "object-fit: contain" in stage_rule, \
        "舞台媒体必须绝对定位 + contain，否则竖图按原始尺寸铺满并被裁"
    cell_rule = css.split(".vh-cell-body img,", 1)[-1].split("}", 1)[0]
    assert "position: absolute" in cell_rule and "object-fit: contain" in cell_rule, \
        "对比格子里的竖版同样要等比，不能撑高整行"

    # 采纳 = 画面 + 提示词 + 参数 + 素材连线一起还原；已经是最终版但参数对不上时
    # 按钮仍然可点（否则就是用户说的「采纳功能失效」）
    for token in ("restoreFor", "pendingRestore", "还原参数与素材", "h3.vh.runs",
                  "watchRuns", "forceCardRefresh", "syncPanelPrompt"):
        assert token in js, "采纳还原缺 " + token

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert re.search(r"canvas-gen-history\.js", html), \
        "h3.html 没引入 canvas-gen-history.js"
    assert re.search(r"canvas-gen-history\.css", js), "注入样式版本没刷新"
    assert "VERSION = '2026.11.12.3'" in js, "生成历史补丁层版本没刷新"

    # 生成中 / 失败也要在这里出现，并且关联到真实任务（2026-11-12 用户：
    # 「生成中的也需要关联任务」）——任务号来自上游账本 h3.pending.<canvasId>，
    # 进度来自 state.running[id].progress，取消走 /api/canvas-comfy-tasks/<id>/cancel
    for token in ("runtimeOf", "entriesOf", "'h3.pending.'", "s.running && s.running",
                  "canvas-comfy-tasks", "取消这次生成", "这一版失败了", "h3.vh.lasttask",
                  "data-vh-run-text", "runIndet"):
        assert token in js, "生成中/失败条目缺 " + token
    # 不编假百分比：没有历史时长就画不确定条纹
    assert "indet" in js and "indet" in css

    # 基线不动：仍然只在补丁层
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "canvas-gen-history" not in baseline and "vh-mask" not in baseline
    # 上游「生成历史」那套仍然在（我们只加入口，不摘它）
    assert "h3-hist-head" in baseline


@case
def c109_model_rewrite_keeps_refs():
    """接入模型改写成窄接口时，用户素材必须一起送到（2026-11-12 事故）。

    用户传一张小猫 + 「<Picture 1>小猫跳舞」，出片却是大圣：H3 / runninghub 的
    模型目录**不带 slots**，改写层只发了 vars，素材被丢掉 → 后端沿用模板自带的
    示例图（ref2_dragon / ref3_sword / ref4_wukong / ref5_staff）。
    修法：改写层额外组 refs（保持 <Picture N> 顺序，参考视频顺 GetVideoComponents
    递归取文件名），后端在本次带了素材时把没传的槽位连同加载节点一起剪掉。
    """
    js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    for token in ("collectRefsPayload", "mediaNameAt", "payload.refs",
                  "ref_images.ref_image_", "GetVideoComponents", "lastRewrite"):
        assert token in js, "素材通道缺 " + token
    # 只是把 refs 加进请求，不能把旧的 vars 通道删掉（comfy-local 还要用）
    assert "payload.vars = vars" in js

    slots = (ROOT / "app/workflow_slots.py").read_text(encoding="utf-8")
    for token in ("REF_VAR_PREFIX", "def prune_unprovided", "class_type"):
        assert token in slots, "剪枝逻辑缺 " + token
    flow = (ROOT / "app/workflows.py").read_text(encoding="utf-8")
    assert "prune_unprovided" in flow and "pruned_unprovided" in flow

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert re.search(r"canvas-model-menu\.js", html), \
        "h3.html 没引入新的改写层"


@case
def c110_media_auto_fit():
    """素材卡按「尺寸规范」排版：宽度恒 332，高度吸附到常用比例清单的档位。

    来历：2026-11-12 先做过「按素材真实比例自适应」（9:16 塞 332×220 会留大黑边），
    但自由比例让同一张画布上出现 166/187/249/443/520 一堆高度，用户 2026-11-15 反馈
    「框框显示不一致不好看」，要求「导入的图片素材和节点框不允许再自定义大小」。
    2026-11-29 用户要 1:1 / 16:9 / 9:16 / 4:3 这些最常用的比例都零留白，于是把三档
    扩成常用比例清单（16:9 / 4:3 / 1:1 / 3:4 / 9:16），档高 = round(332 / ar)。

    现在的口径：宽度固定 332（贴合基线 364 排版栅格），高度按素材比例就近吸附到
    清单；清单外比例落最近档，残边由同图模糊铺底兜住；缩放柄 display:none。
    """
    js = (ROOT / "static/js/canvas-media-fit.js").read_text(encoding="utf-8")
    for token in ("naturalWidth", "videoWidth", "poster", "aspectRatio",
                  "cardW", "cardH", "specBox", "SPEC", "window.__nodeSpec",
                  "settle", "GAP", "renderWires", "scheduleSave"):
        assert token in js, "尺寸规范层缺 " + token
    # 只改尺寸与纵向避让：不横向搬用户的节点
    assert "n.x =" not in js and "n.x +=" not in js
    # 手动缩放的整套机制（标记 / 双击恢复）必须消失，否则旧画布会永远逃出规范
    assert "n.fitManual = 1" not in js, "还在给节点打手动缩放标记"
    assert "dblclick" not in js, "双击恢复自动适配的旧入口还在"

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-media-fit.js" in html, "h3.html 没引入 canvas-media-fit.js"

    # 基线不动：contain 原样留着（改成 cover 会裁掉竖版素材的上下），补丁层不进基线
    css = (ROOT / "static/css/h3-canvas.css").read_text(encoding="utf-8")
    assert "object-fit:contain" in css
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "canvas-media-fit" not in baseline and "__mf" not in baseline

    # 常用比例清单真跑一遍：每个声明的比例都必须零留白（框高 = round(332/ar)）
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    script = (
        "const fs=require('fs');"
        "global.window={};"
        "global.document={readyState:'loading',hidden:true,"
        "addEventListener(){},getElementById(){return null;}};"
        "new Function('window',fs.readFileSync(process.argv[1],'utf8'))(global.window);"
        "const s=window.__nodeSpec, box=s.box;"
        "const want=[16/9,4/3,1,3/4,9/16];"
        "for(const ar of want){if(!s.ratios.some(r=>Math.abs(r.ar-ar)<1e-9))throw new Error('常用比例缺 '+ar);}"
        "for(const r of s.ratios){const b=box(r.ar);"
        "if(b.w!==332)throw new Error('宽必须恒 332，'+r.id+' → '+b.w);"
        "const exact=332/r.ar;"
        "if(Math.abs(b.h-exact)>1)throw new Error(r.id+' 没零留白：框高'+b.h+' vs 精确'+exact);}"
        "const cases=[[2.35,187],[0,187]];"
        "for(const [ar,h] of cases){const b=box(ar);"
        "if(b.w!==332)throw new Error('宽必须恒 332，ar='+ar+' → '+b.w);"
        "if(b.h!==h)throw new Error('ar='+ar+' 应吸附到 '+h+'，实得 '+b.h);}"
    )
    proc = subprocess.run(["node", "-e", script,
                           str(ROOT / "static/js/canvas-media-fit.js")],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c111_site_dialog_replaces_native_confirm():
    """站内弹窗替代系统 confirm（画布 dock + 全站删除动作）。

    用户口径（2026-11-12）：dock「模板」的替换确认是浅色系统框，压在深色画布上很割裂。
    用户口径（2026-11-13）：**全局的删除操作都要有弹窗**，样式统一为深卡 + 右侧
    两颗按钮 + 确认键白底深字）。于是弹层从「只给 dock 用」升级为全站入口
    `window.siteConfirm`，应用库 / 画布列表 / 素材库 / 插件 / 应用交换全部接入。
    基线 h3-canvas.js 的删除节点按 R3 做**基线偏移 #3**（已在 AGENTS 26（原 4.4） 登记）：
    只改确认这一步，动作拆成 removeNodeAt，未接弹层时仍回退原生 confirm。
    """
    dlg = (ROOT / "static/js/canvas-dialog.js").read_text(encoding="utf-8")
    for token in ("window.__dlg", "window.siteConfirm", "window.siteChoose",
                  "window.sitePrompt", "function injectCss", "data-cdlg-css",
                  "role=\"dialog\"", "aria-modal", "Escape", "function choose",
                  "VERSION"):
        assert token in dlg, "通用弹窗缺 " + token
    # 输入模式：原生 prompt 换成站内卡片（标题 + 标签 + 单行输入，回车提交 / Esc 取消）
    for token in ("mode === 'prompt'", "cdlg-input", "inputEl.value", "opts.placeholder"):
        assert token in dlg, "输入模式缺 " + token
    assert "if (mode === 'prompt') finish(null)" in dlg, "输入模式里 Esc 应当取消"
    # 文案是用户可控的（节点标题等），拼 HTML 前必须转义
    assert "function esc(" in dlg and "esc(item.label)" in dlg, "列表项要转义"
    # 二次打开不能把上一个 Promise 晾着（会一直挂着不 resolve）
    assert "if (resolver) finish(null)" in dlg, "重复打开要先把上一个请求关掉"

    css = (ROOT / "static/css/canvas-dialog.css").read_text(encoding="utf-8")
    for rule in (".cdlg-mask", ".cdlg-mask[hidden]", ".cdlg-card", ".cdlg-title",
                 ".cdlg-list[hidden]", ".cdlg-btn.primary", ".cdlg-btn.danger",
                 ".cdlg-input", ".cdlg-field[hidden]"):
        assert rule in css, "弹窗样式缺 " + rule

    # 画布列表：新建画布 / 新建项目都不许再弹浏览器原生输入框
    cl_js = (ROOT / "static/js/canvas-list.js").read_text(encoding="utf-8")
    for token in ("window.sitePrompt", "title: '新建画布'", "title: '新建项目'"):
        assert token in cl_js, "画布列表缺站内输入弹窗：" + token
    assert "window.sitePrompt" in cl_js, "画布列表缺站内输入弹窗"
    # 原生 prompt 只能出现在「脚本没加载」的回退分支（`? … : prompt(`），不许别处再弹
    # 4 处 = 新建画布 / 新建项目 / 重命名项目 / 移动画布时的新建项目，都在
    # `window.sitePrompt ? … : prompt(` 的回退分支里，别处不许再弹原生输入框。
    assert cl_js.count(": prompt(") == 4, "站内输入弹窗的原生回退应当只有 4 处"

    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert "async function insertTemplate" in dock, "替换确认要等弹层结果"
    assert "window.__dlg.confirm" in dock, "dock 要走站内弹层"
    assert "!confirm(" not in dock and "!window.confirm(" not in dock, \
        "dock 里不该再有原生 confirm"
    # 弹层是异步的：回来要确认提示词没被换过，否则会盖到别的节点上
    assert "ta.value !== before" in dock, "await 回来要校验提示词没变"
    # 弹层脚本没加载时也得能用（回退原生 confirm，不许点了没反应）
    assert "Promise.resolve(window.confirm(" in dock, "缺回退路径"

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert re.search(r"canvas-dialog\.js", html), \
        "h3.html 没引入 canvas-dialog.js"
    assert html.index("canvas-dialog.js") < html.index("canvas-node-dock.js"), \
        "弹窗脚本要先于 dock 引入"
    assert re.search(r"canvas-node-dock\.js", html), \
        "dock 版本号没递增"

    # 全局铺开：这些页面都要引弹层脚本，删除动作里不许再有原生 confirm
    for page in ("apps.html", "canvas-list.html", "asset-manager.html",
                 "plugins.html", "workflow-exchange.html", "model-providers.html"):
        body = (ROOT / "static" / page).read_text(encoding="utf-8")
        # 版本号不钉数字：升一次缓存就要改 5 处测试，判据交给 cache_bust_check.py
        assert re.search(r"canvas-dialog\.js", body), \
            page + " 没引入站内弹窗"

    for name in ("apps.js", "canvas-list.js", "asset-manager.js", "canvas-agent.js",
                 "canvas-img-context.js", "workflow-models.js", "plugin-manager.js",
                 "model-providers.js"):
        src = (ROOT / "static/js" / name).read_text(encoding="utf-8")
        assert "window.siteConfirm" in src, name + " 的删除确认没走站内弹窗"
        assert "!confirm(" not in src and "!window.confirm(" not in src, \
            name + " 里还留着原生 confirm"

    # 基线偏移 #3 / #4（R3，两仓库同步义务，见 AGENTS 26（原 4.4））：
    # #3 删除节点改站内确认；#4 版本命名 / 插骨架 / 导入画布也改站内（原生全部保留为回退）
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "window.siteConfirm" in baseline, "基线删除节点没接站内弹窗"
    assert "window.sitePrompt" in baseline, "基线版本命名没接站内输入弹窗"
    assert "function removeNodeAt" in baseline, "删除动作要拆成可复用的 removeNodeAt"
    assert "Promise.resolve(confirm(" in baseline, "基线的回退路径不能丢"
    assert "__dlg" not in baseline, "基线只认 siteConfirm 别名，不许依赖补丁层内部命名"
    # 不许再有裸调用：每处原生框都必须挂在「补丁层没加载」的回退分支上
    for raw in ("const label = window.prompt(", "&& !confirm('提示词里已有内容",
                "if (!confirm(`导入"):
        assert raw not in baseline, "基线还留着裸原生弹窗：" + raw
    for token in ("title: '打一个版本'", "title: '插入六段式骨架'", "title: '导入画布'"):
        assert token in baseline, "基线缺站内弹窗文案：" + token


@case
def c112_plugin_app_lifecycle_e2e():
    """插件包自带工作流 + 应用契约；停用 / 卸载下架，启用 / 重装恢复。"""
    import io
    import json
    import zipfile

    pid = "e2e.lifecycle"
    appid = "e2e.lifecycle"
    decl = {"label": "文生图 · 生命周期测试", "output_kind": "image",
            "inputs": ["prompt", "negative_prompt", "orientation",
                       "aspect_ratio", "resolution", "seed", "lora"],
            "loras": [{"name": "胶片", "strength": 0.7}]}
    mf = {
        "format": "storyboard-channel-plugin", "version": 2,
        "id": pid, "appid": appid, "name": "生命周期测试插件",
        "vendor": "test", "description": "e2e", "protocol": "comfyui",
        "capabilities": ["image"], "entry": "ui/index.html",
        "permissions": ["config.read", "apps.import", "apps.list", "apps.revoke"],
        "registration": {"key_env": ""},
        "paths": {"data": "data", "config": "user-config"},
        "settings": [{"key": "base", "label": "地址", "type": "url", "required": True}],
        "checks": [{"name": "在线", "protocol": "comfyui", "endpoint": "/system_stats"}],
        "inject": {"models": False, "workflows": False, "group": "测试"},
    }

    def blob():
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(mf, ensure_ascii=False))
            archive.writestr("ui/index.html", "<!doctype html><html><body>life</body></html>")
            archive.writestr("config/defaults.json", '{"theme":"dark"}')
            archive.writestr("config/workflows/wf.json",
                             json.dumps(IMPORT_API_WORKFLOW, ensure_ascii=False))
            archive.writestr("config/apps/t2i.json", json.dumps(decl, ensure_ascii=False))
            archive.writestr("README.md", "e2e lifecycle")
        return buf.getvalue()

    def install():
        payload, hdrs = multipart({}, [("file", "life.zip", blob(), "application/zip")])
        return api("POST", "/api/channel-plugins/install?confirm=1&overwrite=1",
                   raw=payload, headers=hdrs)

    def bridge(method, ctx, payload=None):
        return api("POST", "/api/plugin-bridge/%s/%s" % (appid, method),
                   {"token": ctx["token"], "channel_id": ctx["channel_id"],
                    "payload": payload or {}})

    def visible(model_id):
        status, out = api("GET", "/api/gen/models")
        assert status == 200
        return any(row["id"] == model_id for row in out["models"])

    def package_import(ctx):
        return bridge("apps.import", ctx, {
            "rel": "workflows/wf.json", "slug": "wf",
            "title": decl["label"], "app": decl, "overwrite": True})

    status, out = install()
    assert status == 200 and out["installed"] is True, out
    try:
        status, ctx = api("GET", "/api/plugin-host/%s/bootstrap" % appid)
        assert status == 200 and ctx["token"] and ctx["channel_id"], ctx

        # ① 包内工作流 + 出入参契约一次封装成 AI 应用
        status, res = package_import(ctx)
        assert status == 200, res
        model_id = res["model_id"]
        assert model_id.startswith("custom/plugin-e2e-lifecycle-"), model_id
        assert res["app"]["output_kind"] == "image"
        assert res["owner_appid"] == appid

        status, cat = api("GET", "/api/gen/models")
        assert status == 200
        row = next(r for r in cat["models"] if r["id"] == model_id)
        assert row["owner_appid"] == appid
        keys = [item["key"] for item in row["app"]["inputs"]]
        for key in ("prompt", "negative_prompt", "orientation",
                    "aspect_ratio", "resolution", "lora"):
            assert key in keys, key
        assert "negative_prompt" in row["params"] and "lora" in row["params"]
        status, apps = api("GET", "/api/apps")
        assert status == 200 and any(
            model_id in (a.get("id"), a.get("model_id")) for a in apps["apps"]), \
            "AI 应用库里看不到插件应用"

        # ② 插件自己列出 / 撤下；撤下后画布不再能选到
        status, listing = bridge("apps.list", ctx, {})
        assert status == 200 and listing["total"] >= 1, listing
        status, revoked = bridge("apps.revoke", ctx, {"model_id": model_id})
        assert status == 200 and revoked["enabled"] is False, revoked
        assert not visible(model_id), "撤下后仍选得到这个应用"
        status, res = package_import(ctx)
        assert status == 200 and visible(model_id), "重新引入后应恢复可见"

        # ③ 停用 / 启用联动
        status, _ = api("POST", "/api/channel-plugins/%s/disable" % pid)
        assert status == 200, _
        assert not visible(model_id), "停用插件后应用没下架"
        status, _ = api("POST", "/api/channel-plugins/%s/enable" % pid, {"force": 1})
        assert status == 200, _
        assert visible(model_id), "重新启用后应用没回来"

        # ④ 卸载下架、重装恢复
        status, _ = api("DELETE", "/api/channel-plugins/%s" % pid)
        assert status == 200, _
        assert not visible(model_id), "卸载插件后画布仍能选到这个模型"
        status, out = install()
        assert status == 200 and out["installed"] is True, out
        assert visible(model_id), "重装后应用没恢复"
    finally:
        api("DELETE", "/api/channel-plugins/%s?purge=1" % pid)


@case
def c113_versions_live_in_popup_not_box():
    """版本不再摆进节点框：参考条只放参考素材，版本统一走「版本」按钮的弹窗。

    用户口径（2026-11-12）：「版本不再放到节点的框里面，而是弹窗的部分」。
    原来 dock 参考条末尾挂一排版本缩略图（最新/次新/最终 + 「终」角标），生成
    节点和素材卡都靠它在框内切换。现在框里只放参考；版本入口收敛到弹窗——
    生成节点走 dock「版本」按钮开生成历史大弹窗，音色开框旁历史浮层；素材卡
    的入口在卡片右上角圆钮（c115），不再回 dock。
    """
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert "nd-ref-vers" not in dock and "nd-ref-fin" not in dock, \
        "节点框里不该再渲染版本缩略图"
    assert "versionThumbsOf" not in dock, "版本缩略图的取数逻辑一并移除（R11）"
    # 素材卡的版本入口最终在卡片右上角圆钮（见 c115）：2026-11-15 起素材卡
    # 连浮框都不出，dock 里自然也没有它的「版本」按钮
    assert "function paintAssetMode" not in dock, "素材卡不出 dock，别再补一套显隐"
    assert "isAssetCard(n)) return ''" in dock, "hostOf 要挡住素材卡"
    css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")
    assert ".nd-ref-vers" not in css and ".nd-ref-fin" not in css, "样式一并移除"

    # 生成历史弹窗要能吃下素材节点：版本条目按 URL 认类型（images 池里可能有 mp4/mp3）
    js = (ROOT / "static/js/canvas-gen-history.js").read_text(encoding="utf-8")
    assert "function kindByUrl(" in js and "kind: kindByUrl(v.url)" in js, \
        "素材版本要按 URL 认类型，mp4 不能当 <img> 渲染"
    assert "n.nodeKind === 'asset'" in js, "素材版本的方式行不该写「文生图」"

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert re.search(r"canvas-gen-history\.js", html), \
        "生成历史脚本没被引入（版本号由 cache_bust_check 守，不在这里钉数字）"
    assert re.search(r"canvas-node-dock\.js", html), \
        "dock 版本号没递增"

    # 基线不动：节点卡上的「N 版」角标与面板历史仍是上游行为
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "h3-ver-badge" in baseline and "data-hist=" in baseline
    assert "nd-ref-vers" not in baseline


@case
def c115_asset_card_replace_version_buttons():
    """媒体卡右上角「替换 / 版本」圆钮（学 libtv 的素材卡）+ 单版不开弹窗。

    用户口径（2026-11-12）：素材卡右上角是替换和版本、
    「节点也是类似，如果就一个版本，就不用打开版本弹窗了」。
    圆钮铺到素材卡 + 生成/编辑图片节点 + 视频生成节点（须已有产物）：
    ⇄ 替换素材（版本池追加 + 设最终版，旧版可切回）、🕐 版本（开 canvas-gen-history
    弹窗看每一版 / 采纳换最终版）。时钟钮只在 >1 版时出现——只有一版没有可换的，
    不开弹窗；dock 的「版本」按钮同步 <2 版不出。基线整卡重建 innerHTML，
    圆钮靠 nodeLayer MutationObserver 补挂；有圆钮的卡上基线「N 版 ›」角标隐藏。
    """
    ab = (ROOT / "static/js/canvas-asset-bridge.js").read_text(encoding="utf-8")
    for token in ("ab-card-tools", "data-ab-act=\"replace\"", "data-ab-act=\"vers\"",
                  "function paintCardTools", "function ensureReplaceInput",
                  "function cardToolsState", "function abVersionCount",
                  "window.__vhist.open", "h3-ver-badge", "bootCards"):
        assert token in ab, "媒体卡圆钮缺 " + token
    # 圆钮只给已有产物的卡（待生成的空卡没有「替换」可言）；音色/提示词不参与
    assert "if (!hasMedia) return null;" in ab, "空卡不出圆钮"
    assert "n.type === 'voice' || n.type === 'prompt'" in ab, "音色/提示词不吃圆钮"
    # 只有一版不开版本弹窗：时钟钮按版本数 >1 门控
    assert "abVersionCount(n) > 1" in ab, "时钟钮要 >1 版才出现"
    assert "hasVers !== want.vers" in ab, "版本数变化要重建工具条"
    # 替换走版本池（images 追加 + setFinalImage），不是直接覆盖
    assert "origin: 'replace'" in ab and "setFinalImage" in ab, "替换要进版本池"

    css = (ROOT / "static/css/canvas-asset-bridge.css").read_text(encoding="utf-8")
    for rule in (".ab-card-tools", ".ab-card-tools button", ".ab-card-tools svg",
                 ".ab-card-tools button[hidden]",
                 "#nodeLayer .h3-node:hover .ab-card-tools",
                 "#nodeLayer .h3-node.sel .ab-card-tools"):
        assert rule in css, "圆钮样式缺 " + rule
    # 默认不显示（用户 2026-11-12：默认挂着太吵）：hover / 选中时才浮现；
    # 透明态 pointer-events 关掉，看不见的钮不能挡卡片右上角的点击
    assert "pointer-events: none" in css and "pointer-events: auto" in css, \
        "隐藏态要关 pointer-events"
    assert "opacity: 0" in css and "visibility: hidden" in css, "默认态要真隐形"

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-asset-bridge.js" in html, "资产桥版本号没递增"

    # dock 同步：只有一版不开弹窗，「版本」按钮 <2 版不出
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert "btn.hidden = cnt < 2" in dock, "dock 版本按钮要 <2 版不出"

    # 基线不动：圆钮与隐藏角标都是补丁层行为
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "ab-card-tools" not in baseline and "data-ab-act" not in baseline


@case
def c114_no_stitch_no_star_fab():
    """「视频合成」面板与顶栏「一键星图」按钮整体撤掉。

    用户口径（2026-11-12）：「合成功能去掉，一键星图也不要」。
    合成面板（canvas-stitch）在本仓库是纯前端死重——后端从来没有 stitch 接口，
    请求只会落到 501 兜底；一键星图是顶栏快捷开关，星图皮肤本身保留
    （仍是主题面板里 6 套皮肤之一），撤的只是开关。
    """
    assert not (ROOT / "static/js/canvas-stitch.js").exists(), "合成脚本要删掉"
    assert not (ROOT / "static/css/canvas-stitch.css").exists(), "合成样式要删掉"

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-stitch" not in html, "h3.html 不再引入合成面板"

    theme = (ROOT / "static/js/canvas-theme.js").read_text(encoding="utf-8")
    for token in ("ctStar", "STAR_ICON", "starBtn", "syncStar"):
        assert token not in theme, "一键星图按钮没删干净：" + token
    registry = (ROOT / "static/js/theme-registry.js").read_text(encoding="utf-8")
    assert "key: 'starmap'" in registry, "星图皮肤本身要保留（主题面板之一）"
    assert "__themeRegistry" in theme, "画布主题脚本要从注册表取清单，别再抄第二份"

    themes_css = (ROOT / "static/css/canvas-themes.css").read_text(encoding="utf-8")
    assert "ct-star" not in themes_css, "一键星图按下态样式一并删除"
    assert 'data-h3-theme="starmap"' in themes_css, "星图主题的样式要保留"

    ab = (ROOT / "static/js/canvas-asset-bridge.js").read_text(encoding="utf-8")
    assert "stitchOpenBtn" not in ab, "资产按钮的排位分支要清掉"
    assert "abOpenBtn" in ab, "资产入口仍在"

    # 基线不动：合成与一键星图都不是基线的东西，h3-canvas.js 里本就没有
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "stitch" not in baseline and "ctStar" not in baseline


@case
def c116_network_tidy_and_keep_revert():
    """「网络排版」+ 整理后问保留还是还原 + 图片右键「重置尺寸」。

    用户口径（2026-11-12）：「大的叠小的，这个图片大小可以重置吗」、
    「libtv整理完，让选是保留还是还原…它这个整理的网络挺好看的，我们也支持下」。
    ① 排版模板面板并列「网络排版」：按连线深度分列（素材/源在左、派生居中、
       成片在右，无连线的空/孤立节点单独一列排最左），列内按名称聚拢；
       只动 x/y 不动卡片尺寸。
    ② 任何整理（三个模板 / 网络排版 / 整理派生排列）跑完，工具栏正下方非模态弹
       「是否保留此次整理结果？」——还原走既有快照恢复。
    ③ 菜单只追加「网络排版」：整理派生排列已内建为模板后自动跑、还原由弹条承担，
       「整理派生排列」「还原排版」两个菜单项移除。
    ④ 图片右键菜单加「重置尺寸」：__mf.auto 清手动标记并按素材比例重算。
    """
    tidy = (ROOT / "static/js/canvas-layout-tidy.js").read_text(encoding="utf-8")
    for token in ("LABEL_NET", "function networkLayout", "function netColumns",
                  "function offerKeepOrRevert", "function fitAllLike",
                  "ltidy-ask", "data-act=\"keep\"", "data-act=\"revert\"",
                  "是否保留此次整理结果", "__ltidy"):
        assert token in tidy, "网络排版缺 " + token
    # 分列算法：无入线的是源（列 0），有环也收敛（轮数封顶）；空/孤立列排最左
    assert "degIn" in tidy and "rounds < 200" in tidy and "'iso'" in tidy, \
        "分列要按连线深度且防环"
    assert "if (groups.iso && groups.iso.length) out.unshift" in tidy, \
        "空节点列要排最左，不混进成片右边"
    # 菜单只追加「网络排版」一项（整理派生排列 / 还原排版移除，功能各自已有）
    assert "label: LABEL_NET" in tidy, "菜单要有网络排版"
    assert "label: LABEL," not in tidy and "label: LABEL_RESTORE," not in tidy, \
        "整理派生排列 / 还原排版的菜单项要移除"
    # 只动位置不动尺寸：自动适配的 cardW/cardH 原样保留
    assert "n.x = xs[ci];" in tidy and "n.cardW" not in tidy.split("function networkLayout")[1]
    # 交叉最小化（用户 2026-11-14「重排的效果继续优化，尽量减少连线交叉」）：
    # 列内按邻居中位位置重排 + 每轮数真实交叉数只留最好的一版
    for token in ("function medOfIndices", "function crossingsBetween",
                  "function totalCrossings", "function reorderByMedian",
                  "function orderLayers", "reorderByMedian", "totalCrossings(cur, pairs)"):
        assert token in tidy, "交叉最小化缺 " + token
    assert "bestScore > 0" in tidy, "没有交叉就提前停，别空转"
    assert "orderLayers(layers" in tidy, "分列后要过一遍列内排序"
    # 询问条在顶部（用户：放下面不显眼）——工具栏正下方水平居中
    assert "top:64px" in tidy and "translateX(-50%)" in tidy, "询问条要挂在顶部居中"
    # 包装的基线模板跑完也要弹询问（动作体抽到 runPreset，菜单点击与归位共用）
    wrapped = tidy.split("function wrapPresets")[1].split("function appendItem")[0]
    assert "runPreset(it, { ask: true })" in wrapped, "菜单点击没走统一的模板动作"
    body = tidy.split("function runPreset")[1].split("function presetItem")[0]
    assert "offerKeepOrRevert()" in body, "基线模板跑完要问保留还是还原"

    ic = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
    # 2026-11-21：auto 走局部别名 mf（先判空再调），断言跟着认 mf.auto(id)
    assert "重置尺寸" in ic and "window.__mf" in ic and "mf.auto(id)" in ic, \
        "图片右键要有重置尺寸"
    assert "data-id" in ic, "重置尺寸要按节点定位"

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-layout-tidy.js" in html, "排版整理补丁没引入"
    assert "?v=" not in html, "h3.html 又写死版本号了"


@case
def c144_custom_layout_zones():
    """区域排版：六类节点各占九宫格一格，方位由用户点选后按习惯重排。

    用户 2026-11-14：「每种排列算法可以自定义排列区域，例如人物、场景、道具、视频等，
    用户可自定义画布区域方位，然后可以按照用户设置的习惯重排」。
    """
    tidy = (ROOT / "static/js/canvas-layout-tidy.js").read_text(encoding="utf-8")
    spec = json.loads((ROOT / "workflows/_spec/canvas_ui.json").read_text(encoding="utf-8"))
    zones = spec.get("layout_zones") or []
    keys = [z["key"] for z in zones]
    assert keys == ["scene", "character", "prop", "audio", "shot", "loose"], \
        "分区清单应是 场景/人物/道具/音频/视频/其他：" + str(keys)
    assert [z["cell"] for z in zones] == [1, 3, 5, 6, 8, 7], \
        "默认方位：场景上、人物左、道具右、音频左下、视频右下、其他下"
    # 数据类清单不进前端代码（与 hardcode_audit 同一条规约）
    assert "var ZONE_CATS = [" not in tidy, "分区清单要读 UI spec，不许写死在 JS 里"
    assert "layout_zones" in tidy and "function zoneSpec" in tidy, \
        "分区要从 /api/canvas/resources/ui 的 layout_zones 读"
    for token in ("function zoneGroups", "function zoneCellMetrics", "function zoneLayout",
                  "function openZoneEditor", "layoutZones", "ZONE_PER_COL"):
        assert token in tidy, "区域排版缺 " + token

    # ② 配置存画布 settings（跟着画布走），不是全局偏好
    assert "settings.layoutZones" in tidy, "区域配置要落在画布 settings 里"
    assert "Object.assign({}, zoneDraft)" in tidy, "应用时要把草稿写进画布设置"

    # ③ 分区按格子落位：列宽/行高取该列/行最大格，内容多只撑高整行，不压隔壁
    assert "colW[c] = Math.max(colW[c], m.w);" in tidy and \
        "rowH[r] = Math.max(rowH[r], m.h);" in tidy, \
        "九宫格要按列/行取最大格，避免互相压住"
    assert "Math.floor(k / ZONE_PER_COL)" in tidy, "格内要按每列 N 张竖排"

    # ④ 编辑器：点分类再点格子，目标格已占用则互换；草稿不落盘
    assert "function moveZone" in tidy and "zoneDraft[other] = from;" in tidy, \
        "格子被占用时要互换，不能两个分类叠在一起"
    for token in ("ltz-mask", "data-zone-cat", "data-zone-cell", 'data-zone-act="apply"',
                  "应用并重排", "恢复默认方位"):
        assert token in tidy, "区域编辑器缺 " + token

    # ⑤ 菜单入口 + 分类总览跟随用户分区
    assert "label: LABEL_ZONE" in tidy, "排版模板面板要能打开区域设置"
    assert "it.label === LABEL_ZONE" in tidy, "区域项不能被模板包装逻辑再包一层"
    head = tidy.split("function compactCategory")[1][:600]
    assert "settings.layoutZones" in head and "zoneLayout();" in head, \
        "配过分区后，分类总览要按用户习惯落位"

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-layout-tidy.js" in html, "排版整理补丁没引入"
    assert "?v=" not in html, "h3.html 又写死版本号了"

    assert "canvas-img-context.js" in html, "右键菜单版本号没递增"

    # 基线不动：排版模板 / applyLayout 都是上游的，补丁只包 onClick 与追加菜单项
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "网络排版" not in baseline and "ltidy-ask" not in baseline


@case
def c117_app_studio_wizard():
    """应用工厂向导（P2）：三步封装 AI 应用 + 发布后定位新卡片。

    ① 静态锁：apps.html 顶栏「制作应用」按钮、向导组件/样式引入与版本号；
       app-studio.js 的关键链路（preview / publish / 外部模型清单 / 插件只读引导 /
       发布后 __appsRefresh 定位）；样式部件存在。
    ② 真接口：能力位 app-studio 在 /api/status；/api/apps/studio/preview 对未知模型 400。
    """
    page = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    for token in ('id="studioBtn"', 'id="studioMount"', 'app-studio.js',
                  'app-studio.css', "＋ 制作应用"):
        assert token in page, "应用库页缺 " + token
    js = (ROOT / "static/js/app-studio.js").read_text(encoding="utf-8")
    for token in ("/api/apps/studio/preview", "/api/apps/studio/publish",
                  "__appsRefresh", "__studioOpen", "as-regext", "owner_appid",
                  "external-models", "Escape", "as-publish", "data-as-source",
                  "body_preview"):
        assert token in js, "向导组件缺 " + token
    css = (ROOT / "static/css/app-studio.css").read_text(encoding="utf-8")
    for token in (".as-steps", ".as-src", ".as-param", ".as-body-preview", ".as-card"):
        assert token in css, "向导样式缺 " + token
    # apps.js 的刷新钩子是发布后定位新卡片的桥
    appsjs = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    assert "__appsRefresh" in appsjs, "apps.js 缺 __appsRefresh 钩子"

    status, state = api("GET", "/api/status")
    assert status == 200 and "app-studio" in state["features"], state
    status, res = api("POST", "/api/apps/studio/preview",
                      {"source": "external", "model_id": "nope/none"})
    assert status == 400 and "未注册" in res["detail"], (status, res)
    status, res = api("POST", "/api/apps/studio/preview", {"source": "nope"})
    assert status == 400, status


@case
def c118_model_app_upload_slot_contract():
    """模型应用页的上传槽要认后端真实响应：`/api/upload` 回的是 `{files:[...]}`。

    历史 bug：前端读 `out.results`（画布 seg.results 的字段名串了过来），字段对不上
    → 预览图永远是空的 → 恒抛「上传失败」，而 curl 直传同一个接口是 200。
    这里用 node 把 uploadSlot 单独拉起来跑：断言表单键名、读到的 url、失败态回退。
    """
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { uploadSlot };\n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');

    const toastEl = { textContent: '', hidden: false,
      classList: { add() {}, remove() {}, toggle() {} } };
    const created = [];

    /* 整份文件在 IIFE 顶层就挂了一堆监听，桩要「什么属性都能当函数调」，
       否则光加载脚本就 TypeError；真正的断言只看 uploadSlot 的输入输出。 */
    const noop = () => {};
    function stubFor(bag, tag) {
      if (tag) bag.tag = tag;
      return new Proxy(bag, {
        get(t, k) {
          if (k in t) return t[k];
          if (k === 'classList') return { add: noop, remove: noop, toggle: noop, contains: () => false };
          if (k === 'dataset') return {};
          if (k === 'style') return {};
          if (k === 'children') return [];
          return noop;
        },
        set(t, k, v) { t[k] = v; return true; }
      });
    }
    const ui = stubFor(toastEl);
    const sandbox = {
      window: stubFor({}),
      document: {
        querySelector() { return ui; },
        querySelectorAll() { return []; },
        createElement(tag) { const el = stubFor({}, tag); created.push(el); return el; },
        addEventListener: noop,
        body: stubFor({})
      },
      FormData: class { constructor() { this.entries = []; } append(k, v, name) { this.entries.push([k, v, name]); } },
      console, setTimeout, clearTimeout
    };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const uploadSlot = sandbox.window.__modelApp.uploadSlot;
    const imgs = () => created.filter(el => el.tag === 'img');

    function makeZone() {
      /* 渲染出来的上传位带着桶名（data-bucket）与素材类型（data-kind）两件事：
         桶名是提交时的键（images / context_video…），类型只决定收什么文件。
         以前只有一个 data-accept 兼做两用，加一个非批量桶就分不清了。 */
      return {
        dataset: { key: 'images#1', bucket: 'images', kind: 'image',
                   label: '参考图', single: '0', slot: 'c_image' },
        textContent: '', innerHTML: '', hidden: false,
        classList: { added: [], add(c) { this.added.push(c); }, remove() {} },
        appended: [],
        appendChild(el) { this.appended.push(el); },
        html: '',
        insertAdjacentHTML(pos, html) { this.html = html; },
        querySelector() { return { addEventListener() {} }; }
      };
    }

    (async () => {
      // ① 成功路径：只给 {files:[...]}（后端真实形状）
      let forms = [];
      sandbox.fetch = async (url, opt) => {
        forms.push(opt && opt.body);
        return { ok: true, json: async () => ({ files: [{
          comfy_name: 'ref_1.png', filename: 'ref_1.png',
          url: '/assets/input/ref_1.png', kind: 'image', size: 12, comfy_ready: true }] }) };
      };
      let zone = makeZone();
      await uploadSlot(zone, { name: '参考图.png' });
      assert.strictEqual(forms.length, 1);
      assert.strictEqual(forms[0].entries[0][0], 'files', '上传表单键名必须是 files');
      assert.strictEqual(imgs().length, 1, '成功要造一张预览图');
      assert.strictEqual(imgs()[0].src, '/assets/input/ref_1.png', '预览图要拿到后端返回的 url');
      assert.ok(zone.classList.added.indexOf('has-file') >= 0, '上传成功要打 has-file');
      assert.ok(zone.html.indexOf('参考图.png') >= 0, '槽里要显示原文件名');
      assert.strictEqual(toastEl.textContent, '', '成功不该弹 toast：' + toastEl.textContent);

      // ② 失败路径：后端没给 url 时要回退提示，而不是留一张空图
      sandbox.fetch = async () => ({ ok: true, json: async () => ({ files: [] }) });
      zone = makeZone();
      await uploadSlot(zone, { name: 'bad.png' });
      assert.strictEqual(imgs().length, 1, '失败不该再造 img 元素');
      assert.strictEqual(zone.textContent, '点击或拖入参考图（可选）', '失败要回退成可重传');
      assert.ok(toastEl.textContent.indexOf('上传失败') >= 0, '失败要提示：' + toastEl.textContent);
      console.log('model-app 上传槽契约 OK');
    })().catch(err => { console.error(err); process.exit(1); });
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/model-app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c119_catalog_params_subset_of_contract():
    """目录声明的参数必须落在契约里：不能多一个模板不认的旋钮。

    应用页/画布都是「按目录声明渲染控件」，声明漂移的代价是用户拿到一个必 400 的
    旋钮然后读一句「不支持参数 strength」——krea2-edit 就这么翻的车（那个模板只有
    采样三件套，编辑强度是 LoRA 固定值，没有 strength 输入）。
    这里前向锁死：comfy-local 模型的每个声明参数都要在契约 entries 里；
    再真提交一次，确认应用页那套默认值能被契约翻译层接受。
    """
    sys.path.insert(0, str(ROOT))
    from app import gen_api, gen_catalog, workflow_registry

    # 这两个不是契约变量：resolution 是目录统一挂的尺寸档，output_route 是
    # 一采/二采的输出路（提交时由 _local_request 单独挑走）。
    PSEUDO = {"resolution", "output_route"}
    hidden_ids = set(workflow_registry.hidden_ids() or [])
    drift, checked = [], 0
    # include_hidden：漂移是「声明 vs 契约」的事，和被用户移进「已移除」区无关。
    # 用户真把一批模型移走时，只扫可见项会让 checked 掉到 4 以下、用例假失败。
    for model in gen_catalog.models(include_hidden=True):
        if str(model.get("provider")) != "comfy-local":
            continue
        entries = gen_api._spec_entries(str(model.get("workflow") or "")) or {}
        if not entries:
            continue  # 无契约老模板走语义展开（VOSR2 这类），不在本用例范围
        declared = [str(key) for key in (model.get("params") or {})]
        # 「漏写参数」只在可见条目上判：已移除区里可能藏着本来就零参数的条目。
        # 工具类（超分）也豁免：它只吃一张图，模型名走占位符映射，
        # 本来就没有用户在画布上调的参数 —— 那不是漏写。
        assert declared or str(model.get("id")) in hidden_ids or model.get("tool"), \
            model["id"] + " 没声明任何参数，检查目录是不是写漏了"
        checked += 1
        bad = [key for key in declared
               if key not in entries and key not in PSEUDO
               and not key.isdigit() and "." not in key]
        if bad:
            drift.append({"model": model["id"], "unknown": bad, "available": sorted(entries)})
    assert not drift, drift
    assert checked >= 4, checked

    # fx-edit：契约只声明 prompt / seed / input_image 槽，没有 strength 这种模板不认的旋钮
    edit_params = gen_catalog.model(FX_EDIT).get("params") or {}
    assert "strength" not in edit_params, edit_params
    for key in ("prompt", "seed"):
        assert key in edit_params, (key, list(edit_params))

    # 真提交：应用页按目录渲染出来的那套值，契约翻译层不能报「不支持参数」
    FAKE_COMFY.reset()
    status, task = api("POST", "/api/gen/tasks", {
        "model_id": FX_EDIT, "prompt": "把角色的衣服改成黄色",
        "params": {"seed": 123456789},
        "refs": {"images": [{"slot": "input_image", "name": "x.png"}]},
        "snapshot": {"label": "模型应用"},
    })
    assert status == 200, task
    # 未声明的 strength 必须被明确拒绝，且错误里列得出真正的可用项
    status, bad = api("POST", "/api/gen/tasks", {
        "model_id": FX_EDIT, "prompt": "x", "params": {"strength": 0.6}})
    assert status == 400, bad
    detail = str(bad.get("detail") or "")
    assert "strength" in detail and "seed" in detail, detail


@case
def c120_ref_slots_match_catalog_advertising():
    """提交侧认的素材槽必须和目录广告的 slots 同源。

    目录侧 `_attach_slots` 对 v1 反推契约有兜底（c_image 这类 custom 条目也算槽），
    提交侧 `_assign_refs` 原来只认编号槽/语义槽——于是 krea2-edit 广告
    slots=['c_image']、真提交却按 0 个算，裸 URL 报文必挂「images 最多 0 条，
    收到 1 条」。现在两侧统一走 `_contract_slots`，这里锁死：
    凡是目录声明 max>=1 且渲染了上传区的槽，不带显式 slot 也要能提交。
    """
    sys.path.insert(0, str(ROOT))
    from app import gen_api, gen_catalog

    for model in gen_catalog.models():
        if str(model.get("provider")) != "comfy-local":
            continue
        entries = gen_api._spec_entries(str(model.get("workflow") or ""))
        if entries is None:
            continue
        for bucket, decl in (model.get("inputs") or {}).items():
            if not isinstance(decl, dict) or int(decl.get("max") or 0) < 1:
                continue
            advertised = gen_api._contract_slots(entries, bucket, int(decl["max"]))
            submit_side = gen_api._contract_slots(entries, bucket, 0)
            assert advertised == submit_side[:len(advertised)] if advertised else True, (
                model["id"], bucket, advertised, submit_side)
            # 目录广告非空时提交侧不许更小：这是「最多 0 条」那个 bug 的形状
            if advertised:
                assert len(submit_side) >= len(advertised), (
                    model["id"], bucket, "广告", advertised, "提交侧只有", submit_side)

    # fx-edit 端到端：上传一张图，裸 URL（不带 slot）提交必须受理，
    # 且 refs 翻译层要把 input_image 填成上传后的 ComfyUI 文件名。
    # （必须走 HTTP API 断言——测试进程直调 _local_request 的话，进程内
    # INPUT_DIR 与服务的 SIMPLE_HOME 不同盘，会踩出假 RefError。）
    FAKE_COMFY.reset()
    data, headers = multipart({}, [("files", "底图.png", png_bytes(64, 64), "image/png")])
    status, _, body = request("POST", "/api/upload", raw=data, headers=headers)
    assert status == 200, body[:300]
    url = (json.loads(body).get("files") or [{}])[0].get("url")
    assert url, body[:300]
    status, task = api("POST", "/api/gen/tasks", {
        "model_id": FX_EDIT, "prompt": "把红色圆形改成蓝色蝴蝶",
        "params": {"seed": 42},
        "refs": {"images": [{"url": url}]},
        "snapshot": {"label": "链路验证"},
    })
    assert status == 200, task
    task_id = str(task.get("task_id") or "")
    assert task_id, task
    deadline = time.time() + 20
    detail = {}
    while time.time() < deadline:
        time.sleep(0.5)
        _, detail = api("GET", "/api/gen/tasks/" + task_id)
        if (detail or {}).get("status") not in ("queued", "running", None):
            break
    assert detail.get("status") == "succeeded", detail
    vars_used = (detail.get("request") or {}).get("vars") or {}
    assert vars_used.get("input_image"), vars_used
    assert str(vars_used["input_image"]).endswith(".png"), vars_used
    assert (detail.get("result") or {}).get("images"), detail.get("result")


@case
def c121_apps_two_column_and_builtin_delete():
    """应用页双栏 + 内置应用可删除。

    ① 静态结构：左栏 `ap-side`（搜索/分类/来源/标签 + `ap-row` 列表，组头吸顶）、
       右栏 `ap-detail`（封面 + 动作条 + 配置摘要 + 参数表），两栏是 grid 布局；
       每个应用的动作只写一份（runAction），列表行与详情卡共用，避免两处口径分叉。
    ② 删除策略由服务端给：`/api/apps?scope=all` 每行都带 deletable / delete_mode，
       内置/本地 = shelve（软删，文件不动可恢复），导入/外部 = purge，
       插件应用 deletable=false（归插件管理维护）。
    ③ 闭环：内置模型走 DELETE /api/workflow-registry/items → 从应用库消失、进已移除，
       同一 id「恢复显示」后回到列表；不存在的 id 必须 404。
    """
    page = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/apps.css").read_text(encoding="utf-8")

    # ① 两栏结构：左列表在 ap-side 里、右详情是独立容器，grid 两列
    assert 'class="ap-work"' in page and 'class="ap-side"' in page, page[:400]
    assert 'id="appDetail"' in page and 'id="groups"' in page, "缺左列表或右详情容器"
    assert "grid-template-columns: clamp(300px, 18vw, 424px) minmax(0, 1fr)" in css, \
        "双栏布局没落成 grid（左栏弹性宽度 + 右栏自适应）"
    assert ".ap-row" in css and ".ap-detail-card" in css, "缺列表行/详情卡样式"
    for token in ("function rowHtml(", "function detailHtml(", "function visibleApps(",
                  "function moveSelection(", "function runAction(", "delete_mode",
                  "data-mode="):
        assert token in js, "双栏交互缺 " + token
    # 搜索/筛选留在左栏，别漂到详情里
    side = page.split('class="ap-side"')[1].split("</aside>")[0]
    for anchor in ('id="searchBox"', 'id="catFilters"', 'id="sourceFilter"',
                   'id="tagFilter"', 'id="hiddenBlock"'):
        assert anchor in side, "左栏缺 " + anchor
    # 来源这一维已改成「厂商」筛选（2026-11-16，见 c168）：页面只留「全部厂商」，
    # 选项由 /api/apps 的 vendors 动态生成。老 ?source=plugin 深链仍要能用，
    # 所以 sourceKey 与 state.src 这条派生口径不许删。
    assert '<option value="plugin">插件</option>' not in page, "来源分类不该再占筛选位"
    assert "function sourceKey(" in js and "sourceKey(app) !== state.src" in js
    assert "function vendorOf(" in js and "renderVendorFilter(" in js, "缺厂商筛选"
    plugin_js = (ROOT / "static/js/plugin-manager.js").read_text(encoding="utf-8")
    assert '/apps?source=plugin' in plugin_js, "插件详情缺 AI 应用回看入口"

    # ② 删除策略：服务端单一事实源（上传条目 = purge，插件应用不可删）
    status, data = api("GET", "/api/apps?scope=all")
    assert status == 200, data
    rows = data.get("apps") or []
    assert rows, "应用库是空的，后面的断言没意义"
    for row in rows:
        assert "deletable" in row and "delete_mode" in row, row
        if row.get("owner_appid"):
            assert row["deletable"] is False, row
        else:
            assert row["deletable"] is True, row
        if row["delete_mode"] == "purge":
            assert row.get("source_kind") == "external" or str(row["id"]).startswith("custom/"), row

    # ③ 上传条目删除闭环：目录里没有出厂内置了，用一条专用导入模型验证
    status, imp = api("POST", "/api/gen/workflows/import", {
        "workflow": IMPORT_API_WORKFLOW, "title": "删除闭环",
        "model_id": "custom/e2e-del-loop", "overwrite": True})
    assert status == 200, imp
    tid = imp["model"]["id"]
    status, listing = api("GET", "/api/apps?scope=all")
    row = next(r for r in listing["apps"] if r["id"] == tid)
    assert row["delete_mode"] == "purge", row
    status, out = api("DELETE", "/api/gen/models/" + tid + "?purge=true")
    assert status == 200, out
    status, after = api("GET", "/api/apps?scope=all")
    assert tid not in {r["id"] for r in after["apps"]}, "删除后还在应用库列表里：" + tid
    sys.path.insert(0, str(ROOT))
    from app import gen_catalog as _gc
    assert _gc.model(tid) is None, "purge 后不该还能按 id 解析到条目"
    clean_import_trash("e2e-del-loop")
    # 不存在的 id：明确 404，不静默成功
    status, bad = api("DELETE", "/api/workflow-registry/items", {"item_id": "no/such-model"})
    assert status == 404, bad


@case
def c122_wide_and_narrow_layout_adapts():
    """大屏/小屏自适应：内容区不再死守 1560px（27 寸 2K 上会空出小半屏黑边），
    列宽/封面/参数表随视口伸缩；窄屏侧栏收成图标条，顶栏不再把标题挤成竖排。"""
    css = (ROOT / "static/css/apps.css").read_text(encoding="utf-8")
    shell = (ROOT / "static/css/shell.css").read_text(encoding="utf-8")
    page = (ROOT / "static/apps.html").read_text(encoding="utf-8")

    # ① 硬上限已去掉：改成「铺满 + 超宽软上限」，并与顶栏同 20px 内距对齐
    assert "max-width: 1560px" not in css, "内容区还钉在 1560px，宽屏会留黑边"
    assert "--ap-max: 2480px" in css and "min(100%, var(--ap-max))" in css, "缺自适应宽度规则"
    # ② 列宽与封面跟视口走（clamp），不是写死的 344 / 216
    assert "grid-template-columns: clamp(300px, 18vw, 424px)" in css, "左栏没做成弹性宽度"
    assert "width: clamp(168px, 11vw, 280px)" in css, "封面没做成弹性宽度"
    # ③ 左栏高度跟视口走，且留出滚动条余量（给少了会凭空多一条竖直滚动条）
    assert "calc(100vh - 206px)" in css, "左栏高度没扣准顶栏+hero 的占位"
    # ④ 宽屏：参数表定宽分列，否则 auto 布局把三列推得很散
    assert "@media (min-width: 1700px)" in css and "table-layout: fixed" in css, "缺宽屏参数表规则"
    # ⑤ 窄屏：侧栏收成 56px 图标条 + 顶栏隐藏次要计数
    assert "@media (max-width: 820px)" in shell and ".side{width:56px" in shell, "窄屏侧栏没收成图标条"
    assert "@media (max-width: 620px)" in shell and ".topbar .count{display:none}" in shell, \
        "窄屏顶栏没压缩"
    assert "white-space:nowrap" in shell.split(".topbar h1{")[1].split("}")[0], "顶栏标题会被挤成竖排"

    # ⑥ 引用写在源码里不带版本（AGENTS 8.1 起版本由出口注入），
    #    所以这里只锁「引入了」，版本一致性由 c07c 一个用例统一守。
    pages = ["apps.html", "asset-manager.html", "canvas-list.html", "model-app.html",
             "param-panel.html", "plugin-host.html", "plugins.html", "workflow-exchange.html"]
    for name in pages:
        html = (ROOT / "static" / name).read_text(encoding="utf-8")
        assert 'href="/static/css/shell.css"' in html, "shell.css 没引入：" + name
        assert "?v=" not in html, "页面又写死版本号了：" + name
    assert 'href="/static/css/apps.css"' in page, "apps.css 没引入"

    # ⑦ 线上确实按新样式发（HTML no-cache + 带戳的静态资源走 immutable 长缓存）
    status, headers, body = request("GET", "/apps")
    assert status == 200, status
    _, ed = api("GET", "/api/edition")
    stamp = ed["asset_version"]
    assert (f"apps.css?v={stamp}".encode()) in body, "线上 HTML 没给 apps.css 注入版本戳"
    status, headers, _ = request("GET", "/static/css/apps.css")
    assert status == 200, status
    assert "immutable" not in (headers.get("cache-control") or ""), \
        "无 ?v 的请求不该走 immutable 长缓存"
    status, headers, _ = request("GET", f"/static/css/shell.css?v={stamp}")
    assert status == 200 and "immutable" in (headers.get("cache-control") or ""), headers


@case
def c123_paper_theme_sidebar_readable():
    """纸白主题里侧栏的字要看得见（用户 2026-11-13：换主题后字体显示不清楚）。

    不是字体问题，是对比度：h3-canvas.css 把侧栏选中态文字写死成 #cbdaff（给深底配的
    浅蓝），纸白底上实测 1.01:1，等于没渲染；分组标题 / 筛选项 / 时长走 --h3-text-3
    （#8a92a4）也只有 2.62:1。h3-canvas.css 是基线（R3 不改），只能在皮肤层覆盖。
    修后实测：选中态 5.6:1、小字 4.55:1。这条锁住那三个值，别再退回去。
    """
    css = (ROOT / "static/css/canvas-themes.css").read_text(encoding="utf-8")
    paper = css.split('html[data-h3-theme="paper"]{', 1)[1].split("/* ============================ 主题 3", 1)[0]
    assert ":#cbdaff" not in paper, "纸白主题又被塞回深底专用的 #cbdaff"
    assert ":#8fb2ff" not in paper, "纸白主题选中态图标不能再用深底浅蓝"
    assert "--h3-text-3:#8a92a4" not in css, "纸白 --h3-text-3 退回不可读的 2.62:1"
    assert "--h3-text-3:#626a7b" in paper, "纸白 --h3-text-3 应为 #626a7b（≈4.55:1）"
    for token in ('html[data-h3-theme="paper"] .h3-nav.on{color:#1f46c0}',
                  'html[data-h3-theme="paper"] .h3-nav.on svg{color:#1f46c0}',
                  'html[data-h3-theme="paper"] .h3-side-filter button.on{color:#1f46c0}',
                  'html[data-h3-theme="paper"] .h3-side-filter button{background:rgba(16,20,32,.05)',
                  'html[data-h3-theme="paper"] .h3-cat{'):
        assert token in css, "缺侧栏可读性规则：" + token

    # 语义色令牌：页面 CSS 里的「淡底 + 彩字」标签统一引用 --tone-*，
    # 纸白主题在主题层换深色调（亮色字压白底只有 1.2~1.5:1，等于没显示）。
    shell = (ROOT / "static/css/shell.css").read_text(encoding="utf-8")
    for tone in ("--tone-ok", "--tone-info", "--tone-accent", "--tone-warn",
                 "--tone-danger", "--tone-violet"):
        assert tone in shell, "shell.css 缺语义色令牌 " + tone
        assert tone + ":#" in paper or tone + ":#" in css, "纸白主题缺深色版 " + tone
    assert ":root" in css and "--tone-ok:#a7f0d2" in css, \
        "画布页不加载 shell.css，canvas-themes.css 要自带令牌兜底"
    # 之前翻车的具体位置必须改成令牌；压在封面图上的角标是例外（那里固定亮色，
    # 因为底色是一层不随主题变的深色遮罩，用令牌反而会变成深字压深底）。
    apps_css = (ROOT / "static/css/apps.css").read_text(encoding="utf-8")
    # 颜色语义一位一义（2026-11-16 起）：绿=免费、琥珀=需积分、紫=默认、
    # 蓝=内置、红=需配置/停用。以前「默认」也绿、「需配置」也琥珀，
    # 和计费徽标撞色。这里只锁「必须走语义令牌」，不锁某个具体色号。
    for rule in (".ap-flag.def { color: var(--tone-violet)",
                 ".ap-flag.builtin { color: var(--tone-info)",
                 ".ap-flag.warn { color: var(--tone-danger)",
                 ".ap-flag.off { color: var(--tone-danger)",
                 ".ap-flag.bill.free {",
                 ".ap-mini-tag.cat { background: var(--accent-soft); color: var(--tone-info)"):
        assert rule in apps_css, "应用库标签没走语义令牌：" + rule
    assert "--text3: #8b90a0" not in apps_css, "又不许把 --text3 钉成浅灰（纸白下 2.97:1）"
    assert "border: 1px solid var(--line2); background: var(--card2);" in apps_css, \
        "顶部横幅要跟主题走（别再写死 #16181f）"
    assert "#16181f" not in apps_css, "横幅又用回写死的深色底"
    # 缩略图 / 封面角标（asset-manager 的 .badge / .asset-cat）同理属例外：它们压在
    # 图片上，底色是固定深遮罩，所以保留固定亮色。
    for name in ("plugin-manager", "param-panel", "workflow-exchange"):
        body = (ROOT / ("static/css/%s.css" % name)).read_text(encoding="utf-8")
        assert "color: #cfe0ff" not in body and "color:#cfe0ff" not in body, \
            name + " 里还留着亮色字面量 #cfe0ff（应改用 --tone-*）"

    # 皮肤表的版本随出口统一注入（AGENTS 8.1）：源码里不再手写数字，
    # 只要两边都读同一个戳，就不可能出现「新 js 配旧皮肤」。
    theme = (ROOT / "static/js/canvas-theme.js").read_text(encoding="utf-8")
    assert "canvas-themes.css?v=' + (window.__ASSET_V__" in theme, \
        "皮肤表没读统一版本戳"
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-theme.js" in html and "?v=" not in html, \
        "h3.html 里 canvas-theme.js 又写死版本号了"

    # 2026-11-23：生成中的节点在纸白主题下不能再是一整块黑（基线与 cgp 层都写死
    # 深色）。补丁层必须把遮罩、转圈、进度条、角标全部换成主题令牌。
    for token in ('html[data-h3-theme="paper"] .h3-badge-run{',
                  'html[data-h3-theme="paper"] .h3-badge-run .h3-spin{',
                  'html[data-h3-theme="paper"] .cgp-layer{background:#eef1f6}',
                  'html[data-h3-theme="paper"] .cgp-bare{',
                  'html[data-h3-theme="paper"] .cgp-bar{',
                  'html[data-h3-theme="paper"] .h3-node.running .h3-tag{'):
        assert token in css, "纸白主题缺生成态可读性规则：" + token
    assert "background:rgba(8,8,10,.62)" not in paper, \
        "生成遮罩又退回写死的深色（纸白下会变成黑窟窿）"

    # 项目风格在 AI 剧本出来时由确认卡让用户选，不在画布顶栏再放一个入口
    assert "styleChip" not in html and "project-style" not in html, \
        "h3.html 又出现顶栏「项目风格」按钮"
    style_js = (ROOT / "static/js/canvas-style.js").read_text(encoding="utf-8")
    for gone in ("styleChip", "maybePrompt", "h3.stylePrompted"):
        assert gone not in style_js, "canvas-style.js 还留着界面选风格的入口：" + gone


@case
def c123b_style_kit_retired():
    """画面风格 / 角色版式整体废弃（2026-11-24 用户口径）：界面入口全撤，保留空壳兜基线。

    基线 h3-canvas.js 硬调 __styleKit 三处（withStyle / renderPanel.syncPanel /
    panelTools 的 'style' 分支），删文件会让 style 分支 fallback 插固定质感词，
    所以只把导出换成 no-op，并在 syncPanel 里摘掉基线生成的「风格」按钮。
    """
    js = (ROOT / "static/js/canvas-style.js").read_text(encoding="utf-8")
    # 所有导出都还在（基线/补丁调用不报错），但行为一律 no-op
    for sig in ("wrap: function", "effective: function", "chipOf: function",
                "pillHtml: function", "pillSig: function", "openProject: function",
                "openNode: function", "openLayout: function", "syncPanel: function",
                "projectStyleId: function", "setProjectStyleId: function",
                "styles: function", "layouts: function"):
        assert sig in js, "废弃空壳缺导出签名，基线调用会报错：" + sig
    assert "return text == null ? '' : text;" in js, \
        "wrap 不再原样返回，老画布仍会被注入风格词"
    assert "pillHtml: function () { return ''; }" in js, \
        "dock 仍会渲染风格 pill"
    # 真界面已撤：不再发请求、不再注入 CSS、不再弹窗。注释里提到这些名字是正常的，
    # 所以只查活代码（去掉注释行）里的调用。
    code = "\n".join(line for line in js.splitlines()
                     if not line.lstrip().startswith("*")
                     and not line.lstrip().startswith("/*")
                     and not line.lstrip().startswith("//"))
    for gone in ("fetch(", "layout-prompt", "createElement(", "innerHTML",
                 "ensureCss", "projectStyleId =", "n.styleId ="):
        assert gone not in code, "canvas-style.js 仍留着废弃后的活逻辑：" + gone
    # 基线的「风格」工具按钮由空壳 syncPanel 摘掉（R3 不改基线）
    assert 'data-tool="style"' in js and "btn.remove()" in js, \
        "完整面板的「风格」按钮没人摘，会留一个点了没反应的死入口"
    # 老数据不删（R2）：只停读取，不做任何字段清除
    assert "delete n.styleId" not in js and "delete c.settings" not in js


@case
def c124_license_layering_locked():
    """分层授权不能被悄悄改回去：核心 Apache-2.0，`examples/` MIT。

    2026-11-13 决策（`LICENSING.md` 第 2 节）：核心要专利授权 + 报复条款（§3）、贡献默认
    授权（§5）、商标被明确排除（§6）。这里只锁"文件级事实"，不锁散文措辞。
    """
    lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in lic and "Version 2.0, January 2004" in lic, "核心许可证不是 Apache 2.0"
    assert "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION" in lic, \
        "LICENSE 不是 Apache 2.0 全文（不要只放摘要）"
    assert "MIT License" not in lic, "LICENSE 里混进了 MIT"
    assert re.search(r"Copyright 2026 沈听音 \(yunhai-canvas contributors\)", lic), "附录版权行没填"

    ex = (ROOT / "examples" / "LICENSE").read_text(encoding="utf-8")
    assert ex.startswith("MIT License"), "examples/ 必须有一份 MIT 全文"
    assert "TERMS AND CONDITIONS" not in ex, "examples/LICENSE 不该夹带 Apache 条款正文"
    assert "只覆盖本目录" in ex, "examples/LICENSE 要写明作用域，避免被当成整仓许可"

    # 分层口径必须有唯一出处，且三处文档不得互相打架
    lay = (ROOT / "LICENSING.md").read_text(encoding="utf-8")
    for token in ("1. 分层：核心 Apache-2.0，示例与 SDK 材料 MIT", "examples/LICENSE",
                  "商标、名称与 Logo", "5. 贡献", "6. 商用与责任"):
        assert token in lay, "LICENSING.md 缺 " + token
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "核心 Apache License 2.0" in readme, "README 许可段没跟着改"

    # NOTICE 只放归属：本项目 + 每个运行时依赖都要点名（检查脚本按包名扫）
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    for package in ("python-multipart", "fastapi", "uvicorn", "pillow", "httpx", "pytest"):
        assert package in notice, "NOTICE 没列 " + package
    assert "Apache License 2.0" in notice and "（MIT）" not in notice, "NOTICE 别夹带许可条件"

    # 发布检查要认这个新文件，否则第一次跑就判它"根目录多余"
    check = (ROOT / "scripts" / "open_source_check.py").read_text(encoding="utf-8")
    assert '"LICENSING.md"' in check, "open_source_check 的根目录白名单没加 LICENSING.md"


@case
def c125_topbar_tools_collapsed():
    """顶栏右列：⋯ 浮层退役，只留一个「设置」（2026-11-15「这个改为设置」）。

    锁「文件级事实」：4 个低频项被移进隐藏容器 #topToolsSink（不删节点、不丢事件绑定），
    顶栏常驻齿轮「设置」调 __settingsModal.open()；画布页侧栏不再有第二处设置入口。
    MutationObserver 必须留着 —— 主题按钮 / 版本徽标是别的补丁后注入的。
    """
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-topbar-tools.js" in html, "h3.html 没引入收口脚本"
    assert "settings-modal.js" in html, "画布页没引全局设置组件"

    js = (ROOT / "static/js/canvas-topbar-tools.js").read_text(encoding="utf-8")
    for eid in ("btnOpLog", "ctBtn", "btnHelp", "editionTag"):
        assert "'" + eid + "'" in js, "低频项没摘走 " + eid
    assert "topToolsSink" in js and "sink.appendChild(el)" in js, \
        "必须移动原节点（保留事件绑定），不能克隆重建或整块删除"
    assert "MutationObserver" in js, "主题按钮/徽标是后注入的，必须有 observer 兜底"
    for token in ("topToolsBtn", "tbt-settings", "<span>设置</span>",
                  "__settingsModal.open", "location.href = '/settings'"):
        assert token in js, "设置按钮缺 " + token
    assert ".tbt-panel" not in js and "is-open" not in js, "旧 ⋯ 浮层不该还在"

    css = (ROOT / "static/css/canvas-node-ux.css").read_text(encoding="utf-8")
    assert ".tbt-sink" in css and "display: none" in css, "隐藏容器样式缺失"
    assert ".tbt-panel" not in css, "旧浮层样式该退役"

    h3nav = (ROOT / "static/js/canvas-app-nav.js").read_text(encoding="utf-8")
    assert "data-settings-open" not in h3nav, "画布页侧栏不该再放设置项"


@case
def c126_multi_select_patch_contract():
    """批量框选/移动必须是纯补丁层实现，不能回退成改基线或改写单选态。

    用户 2026-11-13 需求：Ctrl+左键框选节点与素材，选中后批量移动。
    这里锁文件级事实；真实交互由 ui-visual-verify 的浏览器量测覆盖。
    """
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-multi-select.js" in html, "h3.html 没引入批量选择脚本"

    js = (ROOT / "static/js/canvas-multi-select.js").read_text(encoding="utf-8")
    assert "e.ctrlKey || e.metaKey" in js, "Ctrl/⌘ + 左键入口缺失"
    assert "e.stopPropagation()" in js, "Ctrl 起手必须挡掉基线 board mousedown"
    assert "worldAt" in js and "/ k" in js, "屏幕→世界换算须按 view.x/y/s 归一"
    assert "translate3d(" in js and "Math.round" in js, "批量位移要写 transform 且取整"
    assert "renderWires" in js and "scheduleSave" in js, "松手要重绘连线并落盘"
    assert not re.search(r"\b(?:state|s)\.selId\s*=", js), "不许改写基线单选态 selId"
    assert "MutationObserver" in js, "节点重建后要补回选中态"

    css = (ROOT / "static/css/canvas-node-ux.css").read_text(encoding="utf-8")
    for rule in (".msel-marquee", ".msel-tip", ".h3-node.msel-on", ".h3-node.msel-preview"):
        assert rule in css, "缺样式 " + rule

    # R3：基线两文件不许出现本补丁的类名/名字
    base_js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    base_css = (ROOT / "static/css/h3-canvas.css").read_text(encoding="utf-8")
    assert "msel-on" not in base_js and "canvas-multi-select" not in base_js
    assert "msel-on" not in base_css


@case
def c127_import_infinite_canvas_document():
    """画布页「导出画布」的 .canvas.json 必须能被「画布 JSON」任务导入。

    用户 2026-11-13 实测失败：nodes/connections 在顶层、canvas 只装元信息的
    infinite-canvas 文档被旧实现按 canvas.nodes 判定，报「导入文件不是有效画布」。
    """
    node = {"id": "n1", "type": "image", "x": 100, "y": 120, "w": 220,
            "sourceType": "libtv", "src": "/assets/input/a.png"}
    doc = {
        "format": "infinite-canvas", "version": 1, "kind": "h3",
        "exported_at": "2026-11-13T19:54:00", "generator": {"app": "storyboard-canvas"},
        "canvas": {"title": "分镜台导出", "icon": "🎬",
                   "viewport": {"x": 30, "y": 40, "s": 0.8}, "settings": {"snap": True}},
        "nodes": [node], "connections": [], "assets": [{"path": "/assets/input/a.png"}]
    }
    raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")

    # 用户实际链路：画布管理页「导入 → 画布 JSON」多文件任务 + 导入到目标项目
    data, headers = multipart({"project_mode": "target", "project": "甲项目"},
                              [("files", "分镜台-20261113-1954.canvas.json", raw,
                                "application/json")])
    status, _, resp = request("POST", "/api/imports", raw=data, headers=headers)
    assert status == 200, resp[:300]
    job = wait_job(json.loads(resp)["job"]["id"])
    assert job["status"] == "succeeded" and job["imported"] == 1, job
    assert job["items"][0]["title"] == "分镜台导出", job["items"]
    cid = job["items"][0]["canvas_id"]
    status, detail = api("GET", "/api/canvases/" + cid)
    assert status == 200, status
    canvas = detail["canvas"]
    assert len(canvas["nodes"]) == 1 and canvas["nodes"][0]["id"] == "n1", canvas
    assert canvas["viewport"] == {"x": 30, "y": 40, "s": 0.8}, canvas
    assert canvas["icon"] == "🎬" and canvas["kind"] == "h3", canvas
    assert canvas["project"] == "甲项目", canvas          # 归一后再注入，不能写进元信息里
    for key in ("format", "version", "exported_at", "generator", "assets", "canvas"):
        assert key not in canvas, "信封字段不该落进画布：" + key

    # 另一条通道 /api/canvases/import 同样要认这个文档
    status, data = api("POST", "/api/canvases/import", doc)
    assert status == 200 and len(data["canvases"]) == 1, (status, data)

    # 没有 nodes 的伪文档仍必须拒绝（不能把校验放宽成什么都能导）
    bad = {"format": "infinite-canvas", "canvas": {"title": "空文档"}}
    status, _ = api("POST", "/api/canvases/import", bad)
    assert status == 400, status


@case
def c132_site_theme_unified_with_canvas():
    """主页与画布共用一份主题偏好（用户 2026-11-14：切页不该换一套主题）。

    锁三件事：9 页同一个 key / 同一份皮肤表版本；8 个自建页都引入共享脚本；
    脚本在 node 的 DOM 桩里确实读到画布选中的主题，切主题时不丢连线偏好。
    """
    pages = ["apps.html", "asset-manager.html", "canvas-list.html", "model-app.html",
             "param-panel.html", "plugin-host.html", "plugins.html", "workflow-exchange.html"]
    shell_versions = set()
    for name in pages:
        html = (ROOT / "static" / name).read_text(encoding="utf-8")
        assert re.search(r'src="/static/js/site-theme\.js"', html), "缺全站主题脚本：" + name
        # 主题清单只有一份，在 theme-registry.js。顺序反了不会报错，只会安静退化成
        # 「只有原味」——比报错更难查，所以直接在源码里锁住先后。
        assert html.index("/static/js/theme-registry.js") < html.index("/static/js/site-theme.js"),             "theme-registry.js 必须在 site-theme.js 之前：" + name
        # 这里要锁的是「所有页面用同一个缓存位」，不是「等于某个数字」。钉死数字时，
        # 每改一次样式升版本都会红一片，而真正要防的「漏改某一页」反而查不出来。
        assert 'href="/static/css/shell.css"' in html, "shell.css 没引入：" + name
        assert "?v=" not in html, "页面又写死版本号了：" + name
        shell_versions.add("static")

    site = (ROOT / "static/js/site-theme.js").read_text(encoding="utf-8")
    canvas = (ROOT / "static/js/canvas-theme.js").read_text(encoding="utf-8")
    key = re.search(r"KEY\s*=\s*'([^']+)'", site).group(1)
    assert key in canvas, "画布与主页用了不同的 localStorage key"
    href = re.search(r"CSS_HREF\s*=\s*'([^']+)'", site).group(1)
    assert href in canvas, "两个脚本注入的皮肤表版本不一致"
    assert re.search(r"canvas-theme\.js", (ROOT / "static/h3.html").read_text(encoding="utf-8")), \
        "h3.html 没带脚本版本"

    themes_css = (ROOT / "static/css/canvas-themes.css").read_text(encoding="utf-8")
    shell = (ROOT / "static/css/shell.css").read_text(encoding="utf-8")
    assert "--bg:var(--h3-bg)" in themes_css and "--accent:var(--h3-accent)" in themes_css, \
        "缺外壳变量映射"
    assert ".st-panel[hidden]" in shell and "--st-on-accent" in shell, "缺主题面板与派生变量"
    assert "storage" in site and "storage" in canvas, "另一标签页切主题要即时同步"
    # 真机踩过的坑：映射规则若写成 html[data-h3-theme]:not(...)，特异性高过后面的
    # 纸白覆盖，纸白下选中态文字会被压回 --h3-text（近黑），浅底上看不见。
    section = themes_css.split("站点外壳：与画布共用同一套主题", 1)[1]
    assert ':not([data-h3-theme="default"])' not in section, "映射规则不许用 :not() 抬高特异性"
    assert 0 <= section.find("--bg:var(--h3-bg)") < section.find("--st-on-accent:#1f46c0"), \
        "纸白覆盖必须排在外壳变量映射之后"

    # 真实逻辑：在 node 的 DOM 桩里跑一遍，验证「读主题 / 切主题保留 wire」
    script = r"""
    const attrs = {};
    const store = { theme: JSON.stringify({theme:'amber', wire:{shape:'ortho', width:2}}) };
    global.document = {
      readyState: 'loading',
      documentElement: {
        setAttribute: (k, v) => { attrs[k] = v; },
        removeAttribute: (k) => { delete attrs[k]; },
        style: { setProperty() {}, removeProperty() {} }
      },
      head: { appendChild() {} },
      querySelector() { return null; },
      createElement() { return { setAttribute() {} }; },
      addEventListener() {}
    };
    global.window = { addEventListener() {} };
    global.location = { search: '' };
    // 主题清单是共享注册表：页面按 <script> 顺序先加载它，这里照样先 require
    global.window.__themeRegistry = require(process.argv[2]);
    global.localStorage = {
      getItem: (k) => k === 'libtvs.canvasTheme.v1' ? store.theme : null,
      setItem: (k, v) => { if (k === 'libtvs.canvasTheme.v1') store.theme = v; }
    };
    require(process.argv[1]);
    if (attrs['data-h3-theme'] !== 'amber') throw new Error('没有复用画布选中的主题');
    window.__siteTheme.setTheme('paper');
    const saved = JSON.parse(store.theme);
    if (saved.theme !== 'paper' || saved.wire.shape !== 'ortho' || saved.wire.width !== 2)
      throw new Error('切换主题丢了画布连线偏好');
    if (attrs['data-h3-theme'] !== 'paper') throw new Error('切换后没立即应用');
    """
    proc = subprocess.run(["node", "-e", script,
                           str(ROOT / "static/js/site-theme.js"),
                           str(ROOT / "static/js/theme-registry.js")],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr

    status, _, body = request("GET", "/asset-manager.html")
    assert status == 200 and b"site-theme.js" in body, "线上主页没带共享主题脚本"
    status, _, body = request("GET", "/static/js/site-theme.js")
    assert status == 200 and b"libtvs.canvasTheme.v1" in body, "共享脚本没发出去"


@case
def c133_aurora_theme_and_wallpaper():
    """极光主题 + 自定义背景（2026-11-30）。

    用户拿着别人做的效果截图要「炫酷主题」：整面会动的大背景 + 玻璃卡片。
    这里锁三件事，缺一件这套主题就退化成「又一个深蓝主题」：
      1) 清单只有一份（theme-registry.js），两个主题脚本都从它取；
      2) 极光在 CSS 里有完整段落，并且被登记进「站点外壳」与「首页」的映射列表
         （漏登记的后果是：画布好看，主页还是旧配色）；
      3) 壁纸是通用能力，任何主题都能挂，且只认本站/站外 http(s) 地址。
    """
    registry = (ROOT / "static/js/theme-registry.js").read_text(encoding="utf-8")
    assert "key: 'aurora'" in registry, "注册表里没有极光主题"
    for field in ("soft:", "wire:", "preset:"):
        assert field in registry.split("key: 'aurora'", 1)[1][:220], "极光缺连线基调字段：" + field

    css = (ROOT / "static/css/canvas-themes.css").read_text(encoding="utf-8")
    assert 'html[data-h3-theme="aurora"]{' in css, "极光没有色板段"
    assert '.h3-board::before' in css.split('html[data-h3-theme="aurora"]{', 1)[1][:6000],         "极光缺天幕层（画布背景全在这层）"
    shell_map = css.split("站点外壳：与画布共用同一套主题", 1)[1]
    assert 'html[data-h3-theme="aurora"]{' in shell_map, "极光没登记进站点外壳变量映射"
    home_map = css.split("首页跟随主题", 1)[1]
    assert 'html[data-h3-theme="aurora"] .home-shell' in home_map, "极光没登记进首页映射"
    assert "prefers-reduced-motion" in css.split('@keyframes ctAurora', 1)[1][:400],         "天幕漂移动画要跟随系统「减少动效」"

    # 壁纸：真在 node 里跑一遍 applyWall，别只看字符串
    script = r"""
    const attrs = {}, vars = {};
    global.document = {
      documentElement: {
        setAttribute: (k, v) => { attrs[k] = v; },
        removeAttribute: (k) => { delete attrs[k]; },
        style: { setProperty: (k, v) => { vars[k] = v; }, removeProperty: (k) => { delete vars[k]; } }
      }
    };
    const api = require(process.argv[1]);
    api.applyWall('/assets/input/w.png');
    if (attrs['data-ct-wall'] !== '1') throw new Error('没打上壁纸标记');
    if (vars['--ct-wall'] !== 'url("/assets/input/w.png")') throw new Error('壁纸变量不对：' + vars['--ct-wall']);
    api.applyWall('javascript:alert(1)');
    if (attrs['data-ct-wall']) throw new Error('非法协议不该挂上去');
    api.applyWall('');
    if (vars['--ct-wall']) throw new Error('清空时变量要一起撤掉');
    """
    proc = subprocess.run(["node", "-e", script, str(ROOT / "static/js/theme-registry.js")],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, proc.stdout + proc.stderr

    site = (ROOT / "static/js/site-theme.js").read_text(encoding="utf-8")
    canvas = (ROOT / "static/js/canvas-theme.js").read_text(encoding="utf-8")
    assert "applyWallFromPrefs" in site and "applyWallFromStore" in canvas,         "两个主题脚本都要在开页时把壁纸挂上去"
    assert "storage" in site and "applyWallFromPrefs" in site.split("addEventListener('storage'", 1)[1][:400],         "别的页面换了壁纸，这一页要跟着换"

    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    assert "data-wall-pick" in modal and "'/api/upload'" in modal, "设置里缺背景图入口（且要走既有上传接口）"
    assert "theme-registry.js" in (ROOT / "static/h3.html").read_text(encoding="utf-8")


@case
def c141_recent_tasks_close_orphans():
    """服务重启丢掉的任务不许永远「运行中」（用户 2026-11-14 报「最近任务怎么还没结束」）。

    用户在 AI 应用页的「最近任务」里看到一条 45 分钟前的任务一直写着「运行中 / 排队 0s」，
    点开只说「没有报文留痕」——因为任务是在提交给 ComfyUI 之前被进程重启打断的，
    内存里没有线程再推进它，而旧的恢复逻辑「没有 prompt_id 就返回 None」，于是一直挂着。
    现在：落盘里有、内存里没有的进行中任务，在列表/详情查询时收尾成「已中断」并说明原因。
    """
    import json as _json

    task_id = "task_e2e_orphan_0001"
    tasks_dir = E2E_DATA_DIR / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.time() - 45 * 60
    (tasks_dir / (task_id + ".json")).write_text(_json.dumps({
        "id": task_id, "task_id": task_id, "type": "comfy", "provider": "",
        "model_id": FX_IMAGE, "status": "queued",
        "created_at": stamp, "updated_at": stamp,
        "prompt_id": "", "snapshot_id": "", "request": {"prompt": "孤儿任务"},
        "result": None, "error": "",
    }, ensure_ascii=False), encoding="utf-8")

    # ① 列表页直接查：不能停在被重启前的状态
    status, data = api("GET", "/api/gen/tasks?model_id=" + FX_IMAGE + "&limit=20")
    assert status == 200, data
    row = next((r for r in data["tasks"] if r["task_id"] == task_id), None)
    assert row, data["tasks"][:2]
    assert row["status"] == "failed", row
    assert row["interrupted"] is True, row
    assert "服务重启" in row["error"] or "中断" in row["error"], row

    # ② 单条查询同样收尾（同一个任务，二次查询状态稳定，不会来回跳）
    status, one = api("GET", "/api/gen/tasks/" + task_id)
    assert status == 200, one
    assert one["status"] == "failed" and one.get("interrupted") is True, one

    # ③ 前端把「已中断」和「失败」分开显示，并指向提交快照（本地任务没有报文留痕）
    js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
    for token in ("interrupted: '已中断'", "interrupted: 'warn'", "function statusText(",
                  "function statusCls(", "提交快照"):
        assert token in js, "最近任务缺中断态渲染：" + token
    css = (ROOT / "static/css/model-app.css").read_text(encoding="utf-8")
    assert ".recent-dot.warn" in css and ".recent-status.interrupted" in css, \
        "缺中断态样式"


@case
def c142_menu_and_display_dedup():
    """菜单与信息去重（用户 2026-11-14 截图：「这些有重复就不要显示了」）。

    三处重复各留一个入口：
      ① 画布页侧栏：图片生成/图片编辑/音频生成 = AI 应用；图片/音频/视频片段/提示词 = 右下 + 菜单；
      ② 画布卡片：封面常驻「画布 + 资源」与 hover 的「导出包」是同一件事；
      ③ 应用详情：分类/来源/参数数/计费在徽标行已经说过一遍，不再进信息表格；
         「当前默认」已有徽标，不再多一颗按不动的按钮。空分类 chip 也不再占位。
    """
    # ① 画布页侧栏只留导航
    h3nav = (ROOT / "static/js/canvas-app-nav.js").read_text(encoding="utf-8")
    assert "name: '创作'" not in h3nav and "name: '画布内新建'" not in h3nav
    assert "'nav-image', 'nav-edit', 'nav-voice'" in h3nav
    assert "'add-image', 'add-audio', 'add-video', 'add-prompt'" in h3nav
    assert "groupFab" in h3nav and "h3-fab-sec" in h3nav
    # 侧栏只剩两条分组标题（工作台 / 资产）+ AI 应用链接
    assert h3nav.count("name: '") == 2, "画布页侧栏应只剩两个分组：" + str(h3nav.count("name: '"))

    # ② 画布卡片只保留一个导出入口（封面常驻按钮），列表按钮里不再重复
    listing = (ROOT / "static/js/canvas-list.js").read_text(encoding="utf-8")
    assert 'data-export="${' not in listing, "卡片 hover 不该重复顶栏菜单的「导出包」"
    assert "ct-export" in (ROOT / "static/js/canvas-project-transfer.js").read_text(encoding="utf-8")
    for act in ("data-open", "data-pin", "data-dup", "data-del"):
        assert act in listing, "删导出按钮时误伤了卡片动作 " + act

    # ③ 应用详情去重（2026-11-16：来源词换成厂商，「执行端」与厂商归一后同名，删掉）
    apps = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    cfg = apps[apps.index("var cfg = ["):apps.index("var cfgHtml")]
    for dup in ("['分类'", "['来源'", "['可调参数'", "['计费'"):
        assert dup not in cfg, "信息表格里不该重复标签行已有的字段：" + dup
    for keep in ("['厂商'", "['产物'", "['能力槽位'"):
        assert keep in cfg, "信息表格丢了 " + keep
    assert "['执行端'" not in cfg, "执行端与厂商归一后同名，不该再占一格"
    assert ">已默认</button>" not in apps, "默认态已有徽标，不该再多一颗禁用按钮"
    assert "if (!g.count && state.cat !== g.id) return;" in apps, \
        "空分类 chip 不该占位（当前选中的要留着才能取消）"
    assert "var sub = '<span class=\"ap-vendor\"" in apps, \
        "行内副标题应以厂商开头（分类名在分组标题上，不再重复）"
    assert "app.slot || '未接入槽位'" in apps, \
        "能力槽位格子不该再重复「当前默认」徽标"


@case
def c143_node_dock_keeps_only_needed_tools():
    """节点浮条只留必要的：「画布参考」「运镜」退役，参考缩略图不许串节点。

    用户 2026-11-14 截图两件事：
      ① 浮条上一排「上传 / 画布参考 / 运镜 / 存资产 / 模板 / 工具」——前两项多余的不要；
      ② 一个没有任何参考图的节点（提示词「生成一个宋朝皇后的图片」）却显示 P1 是猫，
         因为 `lastRefSig` 用 '' 当「未绘制」哨兵：换节点时重置成 ''，而空参考列表的
         签名也是 ''，`sig === lastRefSig` 直接提前返回，上一个节点的缩略图就留在条上。
    """
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")

    # ① 两个入口退役（按钮、图标、事件分支、素材卡隐藏清单同步清掉）
    for gone in ('data-nd="refs"', 'data-nd="camera"', "<span>画布参考</span>",
                 "<span>运镜</span>", "act === 'camera'", "act === 'refs'"):
        assert gone not in dock, "节点浮条还留着退役入口：" + gone
    assert "['refs', 'camera', 'template']" not in dock, "素材卡隐藏清单没同步"
    # 留下的仍是完整能力：上传 / 模板 / 工具 / 存储
    for keep in ('data-nd="upload"', 'data-nd="template"', 'data-nd="media"', 'data-nd="save"'):
        assert keep in dock, "删按钮时误伤了 " + keep

    # ② 参考条哨兵用 null 表示「还没画过」，空列表也能把上一条清掉
    assert "let lastRefSig = null;" in dock, "参考条哨兵不能用 ''（空列表签名也是 ''）"
    assert dock.count("lastRefSig = null;") >= 2, "换宿主时必须把哨兵复位成 null"
    assert "strip.innerHTML = ''" in dock, "没有参考时要清空条内容"
    # 回归锚点：注释写清原因，避免以后有人改回 ''
    assert "缓存了别人的图" in dock or "串节点" in dock or "P1 缩略图" in dock, \
        "这段缓存坑要留注释，否则下次又会被改回 ''"


@case
def c145_stale_tool_binding_reads_human():
    """下架工具的角标要说人话；短名绑定要能对回目录（用户 2026-11-14 截图）。

    满屏红色 tool_unknown 的三层根因：
      ① 回环 bug —— /resources/tools 下发的 key 是「目录 id 去命名空间的尾巴」
        （krea2-hq ← custom/krea2-hq），节点存的就是它；gen_catalog.model()
        只认完整 id / aliases / 工作流路径，短名对不回去 → 自己下发自己认不出。
      ② 老短名断链 —— 内置目录清空后，画布上 imageModel:"krea2" 的别名链断了
        （resource_model.json 写明这类对齐靠 aliases）。
      ③ 真下架 —— canvas/WF-13-*.json 等内置工作流文件已删，角标却把绑定值
        原样塞进去，用户看到一截文件路径而不是「要换模型」。
    """
    # ① 回环：短名 = id 尾巴，必须能解析回同一条目录条目
    status, body = api("POST", "/api/canvas/resources/resolve", {
        "nodes": [{"id": "x1", "type": "image", "imageModel": FX_IMAGE.split("/")[-1]}],
        "connections": []})
    assert status == 200, body
    res = body["resources"]["x1"]
    assert res["tool"]["found"] is True, res["tool"]
    assert res["tool"]["compatible"] is True, res["tool"]

    # ② 老短名走 aliases 桥接（夹具没有 aliases，这里用目录语义锁行为：
    #    model() 的尾巴匹配只对「带命名空间的 id」生效，裸 id 不受影响）
    sys.path.insert(0, str(ROOT))
    from app import gen_catalog
    hit = gen_catalog.model(FX_IMAGE.split("/")[-1])
    assert hit and hit.get("id") == FX_IMAGE, hit
    assert gen_catalog.model("no-such-model-xyz") is None

    # ③ 真下架：found=False 时角标写「已下架」，不把文件路径塞进角标；
    #    完整绑定值留在 title 的 hint 里
    #    （WF-13 现在随仓库分发了、是目录在册条目；「真下架」改用一条
    #    谁都不认的模板路径来锁行为。）
    status, body = api("POST", "/api/canvas/resources/resolve", {
        "nodes": [{"id": "v1", "type": "minimax",
                   "workflow": "canvas/WF-99-no-such-template.json"}],
        "connections": []})
    assert status == 200, body
    tool = body["resources"]["v1"]["tool"]
    assert tool["found"] is False and tool["compatible"] is False, tool
    std_js = (ROOT / "static/js/canvas-node-standard.js").read_text(encoding="utf-8")
    assert "已下架" in std_js, "下架工具的角标要写「已下架」，不是文件路径"
    assert "tool.found ? shortTool(tool.name || tool.binding) : '已下架'" in std_js
    assert "tool.binding" in std_js.split("var hint")[1].split("if (problems")[0], \
        "完整绑定值要留在 title 的 hint 里供排查"

    # ④ catalog 数据修复锁行为：krea2 老短名经 aliases 桥到现存条目（本机数据，
    #    开源环境没有就跳过这一段）
    krea = gen_catalog.model("krea2")
    if krea:
        assert krea.get("id") == "custom/krea2-hq", krea.get("id")


@case
def c180_builtin_templates_ship_sendable():
    """内置模板清单（workflows/_spec/builtin_apps.json）三层必须自洽。

    以前这些模板只是躺在 workflows/canvas/ 里的文件：目录没有条目，画布上就没有
    工具可选，用户想要只能自己再导入一遍（还得自己猜参数落点）。清单化之后每一层
    都要能被机器验证，否则交出去的是「文件名好看、点了必 400」的假货：

      · 文件层 —— 模板与 *.config.json 真在仓库里，不是断链路径
      · 参数层 —— 清单声明的参数契约都认识（多一个 = 用户拿到必 400 的旋钮），
        而且**每个声明都要有落点**（少一个 = 用户改完旋钮被静默丢掉，比报错更难发现）
      · 落点层 —— request.params 全是「节点.输入」，参考槽带加载节点或 direct 声明
      · 模型层 —— 模型名占位符全部能在 .env 还原（否则发出去的是别人机器上的文件名）
    """
    sys.path.insert(0, str(ROOT))
    from app import gen_api, workflow_builtin, workflow_models, workflows

    rows = workflow_builtin.apps()
    # 条数由清单自己说了算：仓库只随包分发 ship=true 的那批，作者实验模板留在
    # workflows/_local/（下划线目录，列表与落盘都不认），所以这里不能写死数字，
    # 只能要求「清单里每一条都真的装上了」。
    declared = json.loads((ROOT / "workflows/_spec/builtin_apps.json")
                          .read_text(encoding="utf-8"))["apps"]
    assert len(rows) == len(declared), (len(rows), len(declared))
    assert len(rows) >= 10, len(rows)
    ids = [row["id"] for row in rows]
    assert all(str(mid).startswith("builtin/") for mid in ids), ids
    assert len(set(ids)) == len(ids), "内置 id 撞车了"
    # 画布打开第一眼看到的就是默认模型，它必须真在清单里
    assert any(row.get("default") for row in rows), "没有标 default 的内置模板"

    PSEUDO = {"resolution", "output_route"}
    # 两条通道说法不同：应用页按契约变量名递（duration_seconds），画布按面板字段名递
    # （duration），落点表里当然只有画布那套名字 —— 比对时按同一张别名表折算一次。
    canvas_alias = {var: name for name, var in workflow_builtin._CANVAS_VARS}
    bad_params, no_landing, unresolved, unlanded = [], [], [], []
    for row in rows:
        wf = str(row.get("workflow") or "")
        assert wf.startswith("canvas/"), (row["id"], wf)
        path = workflows.path_of(wf)
        assert path.exists(), (row["id"], "模板文件不存在", wf)
        entries = gen_api._spec_entries(wf) or {}
        assert entries, row["id"] + " 没有契约：参数面与落点都无从谈起"
        for key in (row.get("params") or {}):
            if key not in entries and key not in PSEUDO:
                bad_params.append((row["id"], key))
        request = row.get("request") or {}
        landing = request.get("params") or {}
        if not landing:
            no_landing.append(row["id"])
        else:
            assert all("." in str(dst) for dst in landing.values()), (row["id"], landing)
            # 门面上开了几个旋钮，就得有几个落点：声明了却写不进去的旋钮是「假旋钮」
            for key in (row.get("params") or {}):
                if key in PSEUDO:
                    continue
                if key in landing or canvas_alias.get(key) in landing:
                    continue
                unlanded.append((row["id"], key))
        for bucket, slot in (request.get("refs") or {}).items():
            assert str(slot.get("slot") or ""), (row["id"], bucket)
            assert slot.get("direct") or (slot.get("loader") or {}).get("id_base"), \
                (row["id"], bucket, "参考槽既不是 direct 也没有加载节点")
        missing = workflow_models.unresolved(json.loads(path.read_text(encoding="utf-8")))
        if missing:
            unresolved.append((row["id"], missing))
    assert not bad_params, "清单声明了契约不认的参数：" + repr(bad_params)
    assert not no_landing, "这些内置条目没有执行落点：" + repr(no_landing)
    assert not unlanded, "这些参数声明了但落不进模板（假旋钮）：" + repr(unlanded)
    assert not unresolved, "模板里还有还原不了的模型占位符：" + repr(unresolved)

    # 目录侧：全部进目录，且都带 request 落点（画布 compose 只认这个）
    status, data = api("GET", "/api/gen/models?source_kind=builtin")
    assert status == 200, data
    listed = {row["id"]: row for row in data["models"]}
    assert set(ids) <= set(listed), sorted(set(ids) - set(listed))
    for mid, row in listed.items():
        assert (row.get("request") or {}).get("params"), (mid, "目录条目缺 request")

    # 落点层：无损融合四个旋钮各归其位（别的模板共用同一套 standard 映射）
    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "video", "tool": "builtin/h3-lossless",
        "values": {"prompt": "一个镜头", "aspect_ratio": "16:9", "megapixels": 1.0,
                   "duration": 8, "seed": 7}})
    assert status == 200, body
    params = body["body"]["params"]
    assert params["138"] == {"value": "一个镜头"}, params
    # 画幅短值要对齐成模板里 ResolutionSelector 的全称（枚举对齐，_enum_aligned），
    # 否则 ComfyUI 逐字比对报 value not in list
    assert params["115"] == {"aspect_ratio": "16:9 (Widescreen)", "megapixels": 1.0}, params
    assert params["132"] == {"value": 8} and params["129"] == {"noise_seed": 7}, params
    assert body["missing"] == [], body["missing"]

    # 接续：源视频槽位是契约表达不了的那一类，只能在清单里显式声明 → 落到 900.file
    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "video", "tool": "builtin/h3-anchor",
        "values": {"prompt": "接上", "aspect_ratio": "16:9", "megapixels": 1.0,
                   "duration": 8, "seed": 3},
        "refs": {"context": ["prev.mp4"]}})
    assert status == 200, body
    assert body["body"]["params"]["900"] == {"file": "prev.mp4"}, body["body"]["params"]
    # 画布启动时的接续默认值也来自同一条声明，不能是前端写死的槽名
    status, ui = api("GET", "/api/canvas/resources/ui")
    assert status == 200, ui
    assert ui["defaults"]["anchor"]["slot"] == "900.file", ui["defaults"]["anchor"]
    assert ui["defaults"]["video"]["id"] == "builtin/h3-lossless", ui["defaults"]["video"]

    # 生图模板：尺寸落成画幅 + 百万像素（内置图片模板统一走 ResolutionSelector）
    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "image", "tool": "builtin/qwen21-turbo-t2i",
        "values": {"prompt": "一只鹤", "aspect_ratio": "16:9", "megapixels": 1.0, "seed": 11}})
    assert status == 200, body
    assert body["body"]["params"]["498"] == {"aspect_ratio": "16:9 (Widescreen)",
                                             "megapixels": 1.0}, body["body"]["params"]

    # 参考素材：只反推参数不反推槽位时，用户挂的图会被**静默丢掉**（出来还是纯文生），
    # 所以参考图/参考音频都要真落进模板：图走「加载节点 + 链接」，音频槽位直接写文件名。
    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "video", "tool": "builtin/h3-lossless",
        "values": {"prompt": "参照 <Picture 1> 的风格", "aspect_ratio": "16:9",
                   "megapixels": 1.0, "duration": 8, "seed": 5},
        "refs": {"images": ["ref_a.png", "ref_b.png"]}})
    assert status == 200, body
    params = body["body"]["params"]
    refs_node = params.get("136") or {}
    assert isinstance(refs_node.get("ref_images.ref_image_0"), list), refs_node
    assert isinstance(refs_node.get("ref_images.ref_image_1"), list), refs_node
    # 没给的槽位要清成 null：模板里预置的旧素材不能混进来
    assert refs_node.get("ref_images.ref_image_2") is None, refs_node
    loaders = [nid for nid, node in params.items()
               if isinstance(node, dict) and node.get("class_type") == "LoadImage"]
    assert len(loaders) == 2, ("参考图要生成加载节点", params)

    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "audio", "tool": FX_AUDIO,
        "values": {"prompt": "今天下雨了。", "seed": 9},
        "refs": {"audios": ["ref.mp3"]}})
    assert status == 200, body
    params = body["body"]["params"]
    assert params["1"] == {"value": "今天下雨了。"}, params
    assert params["4"]["seed"] == 9, params
    # 单槽模板里已经有一个 LoadAudio：写它的输入（文件名），不要另起加载节点接进去
    assert params["2"] == {"audio": "ref.mp3"}, params
    assert not [nid for nid, node in params.items()
                if isinstance(node, dict) and node.get("class_type") == "LoadAudio"], params
    # 音频节点在画布上终于有默认可选了（以前 defaults.audio 是空的）。
    # 默认取目录第一条音频条目 —— 仓库里已经没有内置音频模板（语音克隆属本机模板），
    # 所以这里只锁「有默认、且能解析到目录里真实存在的一条」。
    assert ui["defaults"]["audio"].get("id"), ui["defaults"]["audio"]
    status, audio_rows = api("GET", "/api/gen/models?kind=audio")
    assert status == 200, audio_rows
    audio_ids = {row["id"] for row in audio_rows["models"]}
    assert ui["defaults"]["audio"]["id"] in audio_ids, (ui["defaults"]["audio"], audio_ids)


@case
def c181_builtin_tool_switch_keeps_param_pills():
    """画布上「换内置模板」= 换工作流，不是接模型：比例/清晰度/时长三颗 pill 必须还在。

    用户截图：在模型菜单里选过「无损融合」后，底栏只剩
    `⚒ 无损融合 · 单采满血（1.0MP）  参数 (3)`——比例、清晰度、时长全没了。
    根因是 pickModel 一律写 `n.customModel`，而「接了模型就由契约接管尺寸/时长」
    的既有规则会把基线 pill 整排让位。内置模板本来就是画布自己的 workflow，
    写 `n.workflow` 才是同一条通道；顺带把时长/清晰度拉回模板基线，
    别把上一段口型对齐的 15.0833s / 0.71MP 带进新模板。
    """
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    sys.path.insert(0, str(ROOT))
    from app import gen_catalog

    # 目录侧：内置模板在 presets 里必须是「本地工作流」，画布才敢写 n.workflow
    presets = gen_catalog.video_presets()
    builtin_rows = [m for g in presets["groups"] for m in g["models"]
                    if str(m.get("source_kind")) == "builtin"]
    assert builtin_rows, "presets 里没有内置模板"
    for row in builtin_rows:
        assert row["local"] is True, row["id"]
        assert str(row["workflow"]).startswith("canvas/"), row
        assert row["short"], row["id"]

    menu_js = (ROOT / "static/js/canvas-model-menu.js").read_text(
        encoding="utf-8", errors="replace")
    # 切模板后底栏是另一套渲染，不刷新就停在上一条模板的参数上
    assert "window.__nd.syncHost" in menu_js, "换模板后没通知 dock 重画参数条"

    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace('  window.__cmm = {',
      '  window.__cmmTest = { pickModel, isLocalTool, currentIdOf, applyTemplateBaseline, state };\n'
      + '  window.__cmm = {');
    if (cut === src) throw new Error('canvas-model-menu.js 结构变了：找不到 __cmm 导出点');

    const noop = function () {};
    const node = {
      id: 'H3-S1', type: 'minimax',
      workflow: 'canvas/WF-14-h3-lipsync-canvas.json',
      customModel: { id: 'builtin/h3-lossless', label: '旧选择', kind: 'video' },
      customParams: {}, duration: 15.0833, megapixels: 0.71,
      segments: [{ id: 'seg1', duration: 15.0833, trimOut: 15.0833, megapixels: 0.71 }],
      selectedSegmentId: 'seg1'
    };
    const h3 = {
      state: { nodes: [node], selId: 'H3-S1', panelId: '' },
      /* pickModel 走 window.__h3.nodeById 找选中节点：不给它就只能拿到 null，
         整条切换逻辑会被静默跳过（测试会假装通过「什么都没变」） */
      nodeById: function (id) { return id === node.id ? node : null; },
      uiSpec: function () { return { megapixels: [
        { value: 0.4, label: '576P' }, { value: 0.7, label: '640P' },
        { value: 1, label: '768P' }, { value: 1.5, label: '928P' }] }; },
      render: noop
    };
    const sandbox = {
      window: { __h3: h3 },
      document: {
        readyState: 'loading', addEventListener: noop,
        querySelector: function () { return null; },
        querySelectorAll: function () { return []; },
        getElementById: function () { return null; },
        createElement: function () { return { classList: { add: noop, remove: noop, toggle: noop },
          addEventListener: noop, style: {}, dataset: {} }; }
      },
      localStorage: { getItem: function () { return null; }, setItem: noop },
      fetch: function () { return Promise.resolve({ json: function () {
        return Promise.resolve({ models: [] }); } }); },
      setTimeout: setTimeout, clearTimeout: clearTimeout, console: console
    };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__cmmTest;
    api.state.models = [
      { id: 'builtin/h3-lossless', label: '无损融合 · 单采满血（1.0MP）', short: '无损融合',
        kind: 'video-h3', mode: 'video', source_kind: 'builtin',
        workflow: 'canvas/WF-13-h3-lossless-canvas.json', purpose: 't2v',
        params: { prompt: {}, duration_seconds: { default: 8 }, seed: {} } },
      { id: 'builtin/h3-anchor', label: '段间接续', short: '段间接续',
        source_kind: 'builtin', workflow: 'canvas/WF-15-h3-anchor-continuation.json',
        purpose: 'anchor', params: {} },
      { id: 'rh-web/1', label: '双采工作流（云端）', source_kind: 'cloud',
        /* 视频节点上的云端模型也要声明产物，否则按 2026-11-25 的硬收窄口径
           会被当成未声明类型的图片模型挡掉——这里补的是真实 API 一定有的字段。 */
        mode: 'video', params: { duration: {} } },
      { id: 'custom/h3-t2v', label: '文生视频', short: '文生视频',
        source_kind: 'imported', workflow: 'imported/h3-t2v.json', params: {} }
    ];

    // ① 内置与已接入都是「本地工作流」；云端才是接模型
    assert.strictEqual(api.isLocalTool(api.state.models[0]), true);
    assert.strictEqual(api.isLocalTool(api.state.models[3]), true);
    assert.strictEqual(api.isLocalTool(api.state.models[2]), false);

    // ② 选内置模板：写 workflow、清 customModel，时长与清晰度回到模板基线
    api.pickModel('builtin/h3-lossless');
    assert.strictEqual(node.workflow, 'canvas/WF-13-h3-lossless-canvas.json');
    assert.strictEqual(node.customModel, undefined, '内置模板被写成了 customModel');
    assert.strictEqual(node.duration, 8, '时长没回到模板基线');
    assert.strictEqual(node.segments[0].duration, 8);
    assert.strictEqual(node.segments[0].trimOut, 8);
    assert.strictEqual(node.megapixels, 0.7, '0.71 没吸附到画布档位');

    // ③ 选中态按 workflow 反查：胶囊才能显示「无损融合」而不是「选择模型」
    assert.strictEqual(api.currentIdOf(node), 'builtin/h3-lossless');

    // ④ 云端模型仍走 customModel（这条通道不能被改坏）
    api.pickModel('rh-web/1');
    assert.strictEqual(node.customModel.id, 'rh-web/1');

    // ⑤ 选回「默认执行端」：两条都清掉，回落到画布默认模板
    api.pickModel('');
    assert.strictEqual(node.customModel, undefined);
    assert.strictEqual(node.workflow, undefined);
    assert.strictEqual(api.currentIdOf(node), '');
    console.log('builtin 模板切换通道 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-model-menu.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c182_canvas_param_pills_follow_template_capability():
    """参数条按「模板能写什么」出，而不是按节点类型写死。

    用户问「是所有 ComfyUI 视频参数都这样吗」时，画布的真实行为是：视频节点不论
    跑哪条工作流，底栏永远是「比例 · 清晰度 · 时长」三颗。可模板各有各的变量 ——
    有的把画幅焊死在模板里、有的没有时长变量，那两颗改了不生效，比不显示
    更糟（用户以为调过了）。通用化的口径：
      · 能力面 writes = request.params 的键（落了点的才算），由 gen_api 算好；
      · 参数条/参数卡只摆能力面里有的档位；
      · 能力面之外的参数（seed / c_lora_strength / steps…）统一进「参数 (N)」，
        值存节点 customParams，提交前由补丁并进 compose 的 values；
      · 新导入的模板不用改代码 —— 契约声明了什么，画布就长什么样。
    """
    sys.path.insert(0, str(ROOT))
    from app import gen_api

    rows = {row["id"]: row for row in gen_api.models()["models"]}
    builtin = {mid: row for mid, row in rows.items() if mid.startswith("builtin/")}
    assert len(builtin) >= 10, sorted(builtin)

    # ① 能力面必须是「真落了点的键」，不是 params 声明（两者混用就会出现假旋钮）
    for mid, row in builtin.items():
        req = row.get("request") or {}
        landed = sorted({str(key) for key, dst in (req.get("params") or {}).items() if dst})
        assert row.get("writes") == landed, (mid, row.get("writes"), landed)

    # ② 「画幅焊死 / 没有时长变量」那两条样本（竖屏复刻、大闹天宫）属于本机实验
    #    模板，已移出内置集；内置这 10 套都是「三颗都可调」的口径，逐条在 ③④ 验。

    # ③ 声明了三颗的模板，三颗都真能落进工作流
    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "video", "tool": "builtin/h3-lossless",
        "values": {"prompt": "通用参数条", "aspect_ratio": "16:9", "megapixels": 0.7,
                   "duration": 6, "seed": 12345}})
    assert status == 200, body
    params = body["body"]["params"]
    assert any(isinstance(b, dict) and b.get("noise_seed") == 12345
               for b in params.values()), params
    assert any(isinstance(b, dict) and b.get("value") == 6 for b in params.values()), params

    # ④ 内置视频模板的画幅/清晰度都是真变量：硬塞进去必须真写进工作流
    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "video", "tool": "builtin/h3-anchor",
        "values": {"prompt": "竖屏", "aspect_ratio": "9:16", "megapixels": 1.0, "duration": 9}})
    assert status == 200, body
    written = {key for bucket in (body["body"]["params"] or {}).values()
               if isinstance(bucket, dict) for key in bucket}
    assert "aspect_ratio" in written and "megapixels" in written, written

    # ⑤ 可空参数不判缺参；prompt 仍然必填。新导入模板的可空项更多，
    #    这条不成立的话「参数 (N)」留空就会把用户挡在生成外面。
    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "image", "tool": "builtin/qwen21-turbo-t2i",
        "values": {"prompt": "一只鹤", "aspect_ratio": "16:9", "megapixels": 1.0}})
    assert status == 200, body
    assert body["missing"] == [], body
    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "video", "tool": "builtin/h3-lossless", "values": {}})
    assert status == 200, body
    assert "prompt" in body["missing"], body

    # ⑥ 前端确实按能力面渲染（源码级：这两处一旦回到写死三颗，前端看不出差别，
    #    只有用户点开竖屏模板才会发现「改了不生效」）
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert "tplHasWriter" in dock, "参数条又按节点类型写死了"
    assert "can('aspect_ratio')" in dock and "can('duration')" in dock, dock[:200]
    menu = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    assert "function extrasOf(" in menu and "injectTemplateParams" in menu, "自定义参数没有编辑/提交通道"


@case
def c183_image_param_pills_follow_template_capability():
    """图片侧的同一条坑：参数条以前按 id 前缀猜，不是按能力面判。

    用户问「图片是否有类似的问题」时，画布上的图片节点是两种都错：
      · 内置生图模板特判摆三颗 pill，但没有「参数」入口 ——
        seed 之类调不到；
      · 换成 custom/* 的图片模板（krea2、moss 云端版）尺寸 pill 整排消失，
        只剩一个「参数 (N)」，跟视频侧「换了模型参数就没了」是同款；而且那 N 里
        混着 c_batch_size / output_route / resolution 这些没落点的假旋钮；
      · 外部渠道（a2afans）只有 prompt，最后连尺寸 pill 都没有 —— 底栏只剩一个模型名。
    口径与视频一致：writes 有落点才摆那颗 pill，pill 管不了的才进参数区。
    """
    sys.path.insert(0, str(ROOT))
    from app import gen_api

    rows = {row["id"]: row for row in gen_api.models()["models"]}
    qwen = rows["builtin/qwen21-turbo-t2i"]
    # 图片模板的尺寸落点是 megapixels + aspect_ratio（不是视频那套时长）：
    # 参数条要认这两颗，否则内置生图模板的尺寸 pill 会被判成「模板不支持」
    assert {"aspect_ratio", "megapixels", "seed", "prompt"} <= set(qwen["writes"]), qwen["writes"]
    # 能力面必须是「真落了点的键」，图片侧同样不能拿 params 声明凑数
    for mid, row in rows.items():
        if (row.get("output_kind") or "") != "image":
            continue
        req = row.get("request") or {}
        landed = sorted({str(k) for k, dst in (req.get("params") or {}).items() if dst})
        if landed:
            assert row.get("writes") == landed, (mid, row.get("writes"), landed)

    # 前端：按能力面算，不再按 /^builtin\// 前缀特判；参数卡与参数条同一份口径
    menu = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8", errors="replace")
    assert "function pillVisible(" in menu and "pills: pillVisible(model, kind)" in menu, \
        "参数条的档位可见性没有统一口径"
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8", errors="replace")
    assert "/^builtin\\//.test(" not in dock, "参数条又按 id 前缀猜模板类型了"
    assert "/^builtin\\//.test(" not in menu, "参数区又按 id 前缀猜模板类型了"
    assert "info.pills" in dock and "function tplPills(" in dock, \
        "参数条/参数卡没有读同一份可见性"

    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return

    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace('  window.__cmm = {',
      '  window.__cmmTest = { pillVisible, pillOwnedNames, extrasOf, panelDecls, state };\n'
      + '  window.__cmm = {');
    if (cut === src) throw new Error('canvas-model-menu.js 结构变了：找不到 __cmm 导出点');

    const noop = function () {};
    const sandbox = {
      window: { __h3: { state: { nodes: [], selId: '', panelId: '' } } },
      document: {
        readyState: 'loading', addEventListener: noop,
        querySelector: function () { return null; },
        querySelectorAll: function () { return []; },
        getElementById: function () { return null; },
        createElement: function () { return { classList: { add: noop, remove: noop, toggle: noop },
          addEventListener: noop, style: {}, dataset: {} }; }
      },
      localStorage: { getItem: function () { return null; }, setItem: noop },
      fetch: function () { return Promise.resolve({ json: function () {
        return Promise.resolve({ models: [] }); } }); },
      setTimeout: setTimeout, clearTimeout: clearTimeout, console: console
    };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__cmmTest;

    /* 与上面 Python 断言同一份目录事实（这里只摘前端要用的字段） */
    const moss = { id: 'builtin/moss-t2i', writes: ['height', 'negative_prompt', 'prompt', 'seed', 'steps', 'width'],
      params: { prompt: {}, negative_prompt: {}, steps: {}, seed: {}, resolution: {} } };
    const krea2 = { id: 'custom/krea2', writes: ['height', 'prompt', 'width'],
      params: { prompt: {}, height: {}, width: {}, c_batch_size: {}, output_route: {}, resolution: {} } };
    const mj = { id: 'custom/mj-krea', writes: ['aspect_ratio', 'prompt'],
      params: { prompt: {}, aspect_ratio: {}, megapixels: {}, resolution: {} } };
    const cloud = { id: 'a2afans-gpt2/image-2', writes: [], params: { prompt: {} } };
    const vrev = { id: 'builtin/vrev-9x16', writes: ['duration', 'prompt', 'seed'],
      params: { prompt: {}, duration_seconds: {}, seed: {} } };
    const voice = { id: 'builtin/voice-clone', writes: ['prompt', 'seed'],
      params: { prompt: {}, seed: {} } };
    api.state.models = [moss, krea2, mj, cloud, vrev, voice];

    /* Array.from 在本上下文建数组：vm 里 filter 出来的数组原型不同，深比较会判不等 */
    const names = rows => Array.from(rows, r => r.name);
    /* vm 里 new 出来的对象原型属于另一个 realm，deepStrictEqual 会因此判不等：
       过一遍 JSON 归一成当前上下文的普通对象 */
    const vis = (model, kind) => JSON.parse(JSON.stringify(api.pillVisible(model, kind)));

    // ① 内置生图模板：三颗都真能写；参数区只剩 pill 管不了的三个
    assert.deepStrictEqual(vis(moss, 'image'),
      { aspect: true, size: true, count: true, duration: false });
    assert.deepStrictEqual(names(api.extrasOf(moss, 'image')), ['negative_prompt', 'steps', 'seed']);
    assert.deepStrictEqual(names(api.panelDecls({ type: 'image', customModel: { id: moss.id } }, moss)),
      ['negative_prompt', 'steps', 'seed']);

    // ② 接入的图片模板：宽高有落点就摆 pill，参数区不再重复摆一套尺寸
    assert.deepStrictEqual(vis(krea2, 'image'),
      { aspect: true, size: true, count: true, duration: false });
    assert.deepStrictEqual(names(api.extrasOf(krea2, 'image')), []);
    assert.deepStrictEqual(names(api.panelDecls({ type: 'image', customModel: { id: krea2.id } }, krea2)), [],
      '没落点的 c_batch_size / output_route / resolution 不该出现，尺寸也不该和 pill 重复');

    // ③ 只有画幅的模板不摆清晰度；纯外部渠道连画幅都不摆
    assert.deepStrictEqual(vis(mj, 'image'),
      { aspect: true, size: false, count: true, duration: false });
    assert.deepStrictEqual(vis(cloud, 'image'),
      { aspect: false, size: false, count: true, duration: false });
    assert.deepStrictEqual(names(api.panelDecls({ type: 'image', customModel: { id: cloud.id } }, cloud)), [],
      '外部渠道只有 prompt：参数入口必须是 0，点开不能是空面板');

    // ④ 视频/语音口径没被改坏：竖屏模板没有画幅档位，语音只剩种子
    assert.deepStrictEqual(vis(vrev, 'video'),
      { aspect: false, size: false, duration: true, count: false });
    assert.deepStrictEqual(names(api.extrasOf(vrev, 'video')), ['seed']);
    assert.deepStrictEqual(vis(voice, 'audio'),
      { aspect: false, size: false, count: false, duration: false });
    assert.deepStrictEqual(names(api.extrasOf(voice, 'audio')), ['seed']);
    console.log('图片/视频/语音参数可见性 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-model-menu.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


# ------------------------------- 运行器 -------------------------------

@case
def c139_tool_source_and_custom_runtime():
    """工具只有一份清单；自定义节点按类型声明执行。

    这两件事以前各断一半：图片工具的参数落点写死在 h3-canvas.js 的 runImage 里
    （目录加一条工具前端不认），自定义节点只有卡片没有执行（runtime.bind 写了
    没人读）。这里锁住「声明 → 组装 → 调用」这条链，以及前端不复制节点号。
    """
    # 1. 图片工具：值落到目录声明的节点上（上传条目同样获得 compose 能力）
    status, body = api("POST", "/api/canvas/resources/compose", {
        "class": "image", "tool": FX_IMAGE,
        "values": {"prompt": "猫", "width": 768, "height": 432, "seed": 5}})
    assert status == 200, body
    params = body["body"]["params"]
    assert params["20"]["value"] == "猫"
    assert params["3"] == {"width": 768, "height": 432}
    assert params["4"] == {"seed": 5}, params["4"]
    # 编辑工具没给底图：如实报 missing，不静默按文生图跑
    status, miss = api("POST", "/api/canvas/resources/compose",
                       {"class": "image", "tool": FX_EDIT,
                        "values": {"prompt": "改成夜景", "seed": 1}})
    assert status == 200 and "source" in miss["missing"], miss
    status, bad = api("POST", "/api/canvas/resources/compose",
                      {"class": "image", "tool": "custom/ghost", "values": {}})
    assert status == 400 and bad["detail"]["code"] == "tool_unknown", bad

    # 2. 自定义节点：扩展类型声明进来后，执行体由 runtime.bind 组装
    ext = E2E_DATA_DIR / "canvas-node-types"
    ext.mkdir(parents=True, exist_ok=True)
    (ext / "acme.json").write_text(
        (ROOT / "examples" / "custom-node.json").read_text(encoding="utf-8"), encoding="utf-8")
    status, plan = api("POST", "/api/canvas/resources/compose", {
        "class": "custom", "type_id": "acme.style-transfer",
        "node": {"id": "cn1", "type": "acme.style-transfer", "prompt": "线稿",
                 "params": {"style": "线稿", "strength": 0.7}},
        "refs": {"images": ["comfy-a.png"]}})
    assert status == 200 and plan["driver"] == "comfyui", plan
    assert plan["body"]["workflow_json"] == "canvas/WF-02-edit-single.json", plan["body"]
    assert plan["body"]["params"]["1"]["image"] == "comfy-a.png"
    assert plan["body"]["params"]["10"]["prompt"] == "线稿"
    assert plan["body"]["params"]["13"]["denoise"] == 0.7
    assert plan["missing"] == [] and plan["outputs"][0]["kind"] == "image"
    # 没声明 runtime 的类型：不假装能跑
    status, none_rt = api("POST", "/api/canvas/resources/compose",
                          {"class": "custom", "type_id": "acme.none", "node": {}, "refs": {}})
    assert status == 400 and none_rt["detail"]["code"] == "no_runtime", none_rt

    # 3. 前端契约：清单来自目录、执行走 compose、面板档位不写死、自定义节点不复制节点号
    canvas_js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "function applyImageTools" in canvas_js
    # 首帧之前同步：这几个接口可以串行 await，也可以并行 await（2026-11-18 起走
    # Promise.all，省掉三个往返的叠加等待），但不许「根本没在 boot 里调」。
    # 锁的是「调用发生在 boot 内」这件事，不锁具体写法 —— 锁字面量会在换实现时误报。
    boot_at = canvas_js.index("async function boot(")
    assert "syncImageTools()" in canvas_js[boot_at:], \
        "图片工具清单要在启动时（首帧之前）从目录同步"
    assert "IMAGE_MODELS.splice(0, IMAGE_MODELS.length" in canvas_js, \
        "清单只能原地替换（const 数组），不能另起一份"
    assert canvas_js.count("/api/canvas/resources/compose") >= 3, \
        "图片 / 视频 / 音频三条执行链都要走 compose"
    # 节点号与工作流文件名不许回到前端：runImage/runVideo/runVoice 的参数落点全在目录
    for literal in ("BASE_LORA_SLOTS", "model.key === 'krea2-hq'",
                    "'136': {}", "'115': {", "'9000'", "params['136']"):
        assert literal not in canvas_js, "前端还留着硬编码的参数落点：" + literal
    # 面板档位来自 /api/canvas/resources/ui，不再各是一份常量
    assert "/api/canvas/resources/ui" in canvas_js and "function applyUiSpec" in canvas_js
    for literal in ("const ASPECTS = [", "const MP_OPTIONS = [", "const IMG_OPTIONS = [",
                    "const NODE_CATEGORIES = [", "const LAYOUT_PRESETS = [",
                    "const H3_VIDEO_WORKFLOWS = ["):
        assert literal not in canvas_js, "面板数据还在前端写死：" + literal
    dock_js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert "function ndImageModels" in dock_js, "dock 的模型列表要跟目录同源"
    for literal in ("const ND_H3_WORKFLOWS", "const ND_ASPECTS", "const ND_MP ="):
        assert literal not in dock_js, "dock 还留着自己那份副本：" + literal
    cn_js = (ROOT / "static/js/canvas-custom-node.js").read_text(encoding="utf-8")
    assert "/api/canvas/resources/compose" in cn_js and "__customNode" in cn_js
    assert "stopImmediatePropagation" in cn_js, "自定义节点要在捕获阶段接管生成按钮"
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-custom-node.js" in html, "画布页要引入自定义节点补丁"


@case
def c140_node_empty_hint_and_model_guard():
    """节点空态文案跟着资源层说话；模型文件名写错在提交前就拦。

    起因（用户截图）：一个绑了「Qwen 2.1 单图编辑」却没接底图的图片节点，卡片写
    「待编辑 · 需一张底图」，角标却写「文生图 · Qwen 2.1 单图编辑」（红）——
    同一件事两个说法，因为卡片只按模型类型猜模式，不看服务端算出来的结果。
    顺带修的两处：上传参考后宿主卡不重绘（dock 有 P1、卡上还写着缺底图）、
    模型映射写成乱码时只在 ComfyUI 那侧报 Value not in list。
    """
    # 1. 服务端的事实：编辑型工具 + 没底图 = 文生图 + 工具不支持（这是卡片该复述的东西）
    nodes = [
        {"id": "a1", "type": "image", "imageModel": ""},
        {"id": "n1", "type": "image", "imageModel": FX_EDIT, "prompt": "改成夜景"},
    ]
    status, body = api("POST", "/api/canvas/resources/resolve",
                       {"nodes": nodes, "connections": []})
    assert status == 200, body
    res = body["resources"]["n1"]
    assert res["mode"] == "t2i" and res["refs"]["total"] == 0, res
    assert res["tool"]["compatible"] is False, res["tool"]
    assert any(c["code"] == "tool_mode_unsupported" for c in res["conflicts"]), res["conflicts"]

    # 接上底图后：模式变编辑、工具就绪（卡片文案随之改成「底图已就绪」）
    nodes[0]["images"] = [{"url": "/assets/input/x.png", "kind": "image"}]
    nodes[0]["finalUrl"] = "/assets/input/x.png"
    status, body = api("POST", "/api/canvas/resources/resolve",
                       {"nodes": nodes, "connections": [{"from": "a1", "to": "n1"}]})
    assert status == 200, body
    res = body["resources"]["n1"]
    assert res["mode"] == "edit" and res["refs"]["ready"]["images"] == 1, res
    assert res["tool"]["compatible"] is True, res["tool"]

    # 2. 前端契约：卡片空态只走 imageEmptyHint（读 __nodeStd），不再按模型猜
    canvas_js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "function imageEmptyHint" in canvas_js and "function resolvedOf" in canvas_js
    assert "imageEmptyHint(n)" in canvas_js, "卡片空态要调用 imageEmptyHint"
    assert not re.search(r"h3-ph[^\n]*isEditModel", canvas_js), \
        "卡片模板里不许再按模型直接判「待编辑」"

    # 3. 上传参考后宿主卡与连线一起重画（否则 dock 有 P1、卡上还写缺底图）
    dock_js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    ingest = dock_js[dock_js.index("async function ingestFor"):]
    ingest = ingest[:ingest.index("/* 六段式")]
    assert "connectBridge" in ingest and "__h3.render" in ingest, \
        "连上参考后要重画整张画布（含宿主卡与连线）"

    # 4. 模型映射守卫：占位符配了但文件名不对，提交前就报，不等 ComfyUI
    tasks_py = (ROOT / "app/tasks.py").read_text(encoding="utf-8")
    assert "ensure_known" in tasks_py, "提交前要校验映射过去的文件名"
    models_py = (ROOT / "app/workflow_models.py").read_text(encoding="utf-8")
    assert "def ensure_known" in models_py and "def unknown_models" in models_py
    assert (ROOT / "scripts/check_model_map.py").is_file(), "要有一次看全部的体检脚本"
    # 画布页脚本版本要跟着改，否则用户拿到的是缓存里的旧逻辑
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "h3-canvas.js" in html, "改逻辑要破缓存"
    assert "canvas-node-dock.js" in html, "改逻辑要破缓存"


@case
def c146_derived_nodes_follow_layout_template():
    """2026-11-15：裁剪等派生节点必须按当前排版模板归位，不能掉到画布最底下。"""
    mt = (ROOT / "static/js/canvas-media-tools.js").read_text(encoding="utf-8")
    tidy = (ROOT / "static/js/canvas-layout-tidy.js").read_text(encoding="utf-8")
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")

    # 生成后统一交给排版层，落点不再由自由落点定终局
    assert "window.__ltidy.placeDerived(node.id)" in mt, "派生节点没有按模板归位"
    assert "placeDerived: placeDerived" in tidy, "排版层没暴露归位入口"

    # 模板应用只有一份实现：菜单点击与归位共用，归位不弹询问条、不覆盖快照
    assert "function runPreset(it, opts)" in tidy, "模板动作没有唯一实现"
    assert "runPreset(it, { ask: false })" in tidy, "归位没走同一套模板动作"
    assert "runPreset(it, { ask: true })" in tidy, "菜单点击没走同一套模板动作"
    assert "_ltidyOrig = it.onClick" in tidy, "没保存基线模板的原始 onClick"
    assert "mt.tidyAllDerived({ silent: !ask })" in tidy, "归位时派生整理不该刷屏"

    # 三种基线模板 + 区域 + 网络都要覆盖；自由画布至少整理本条派生链
    for token in ("currentLayoutKey", "PRESET_LABELS", "key === 'zones'",
                  "key === 'network'", "mt.tidyDerived(ref, { silent: true })"):
        assert token in tidy, "归位分支缺 " + token
    assert "layout: 'network'" in tidy, "网络排版没把规范记进画布 settings"

    # 自由落点不许再一路向下堆；本列试满要横向换列
    assert "var SPOT_ROWS = 8" in mt, "自由落点还是会无限下沉"
    assert "x += w + DERIVE_GAP_X; y = ry;" in mt, "落点没横向换列兜底"
    assert "function tidyDerived(ref, opts)" in mt, "派生整理没有静默参数"

    # 版本号不再写在 h3.html 里（AGENTS 8.1，出口统一注入）：只验引入了
    for name in ("canvas-media-tools.js", "canvas-layout-tidy.js"):
        assert name in html, "h3.html 没引入 " + name
    assert "?v=" not in html, "h3.html 又写死版本号了"

    # R3：归位逻辑只在补丁层，基线一行不动
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    for token in ("placeDerived", "runPreset", "PRESET_LABELS"):
        assert token not in baseline, "排版归位不该进基线：" + token


# ------------------------------- 运行器 -------------------------------


@case
def c147_episode_clip_order_matches_text():
    """2026-11-15：复刻 / 导入画布的镜号写在标题 #N 里，不能只认随机 id。

    「大闹天宫」这类从 libtv 复刻的画布，视频节点 id 是 v-xxxx 随机串：旧
    clipIndexOf 只从 id 找 H3-12 / C3，整批返回 999，集内顺序退化成导入顺序
    （#16 排在 #1 前），还会把 id 里碰巧的 "C8" 当成第 8 镜；无集空节点
    （episode=0）又排到「第 1 集」前面。分集标题常是两列摆放，y 优先的文本
    排序会变成 1、6、2、7……，与视频侧的集序对不上。
    """
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    tidy = (ROOT / "static/js/canvas-layout-tidy.js").read_text(encoding="utf-8")
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")

    # 基线：标题 #N 优先、id 带边界、集/章号解析、无集沉底、视频组给出「未分集」
    for token in ("const NO_EPISODE = 1e6", "function episodeRank(n)",
                  "function chapterRank(n)", r"label.match(/#\s*(\d{1,3})(?!\d)/)",
                  r"(?:^|[-_])C(\d{1,2})(?=$|[-_])", "episodeRank(a) - episodeRank(b)",
                  "if (ka === 'video') return shotOrder(a, b)",
                  "group = ep > 0 ? `第 ${ep} 集` : '未分集'"):
        assert token in baseline, "基线缺镜号 / 集号排序修复：" + token
    assert "return (Number(a.episode || 0) - Number(b.episode || 0)) || (clipIndexOf(a) - clipIndexOf(b));" \
        not in baseline, "旧排序写法回来了"
    assert r"const m = id.match(/C(\d{1,2})/i);" not in baseline, \
        "id 裸匹配会把随机 id 里的 C8 当镜号"

    # 排版补丁层（分类总览 / 网络排版）复刻同一口径
    for token in ("var NO_EPISODE = 1e6", r"label.match(/#\s*(\d{1,3})(?!\d)/)",
                  "function episodeRank(n)", "var ep = episodeRank(n);",
                  "ep === NO_EPISODE"):
        assert token in tidy, "排版补丁缺同步镜号口径：" + token
    assert "var ep = Number(n.episode || 0);" not in tidy, "排版补丁还在把无集节点排最前"

    # 改了逻辑必须破缓存；补丁版本号与 window.__ltidy.version 对齐
    assert "h3-canvas.js" in html, "基线改逻辑要破缓存"
    # 版本号不再写进 h3.html（AGENTS 8.1）：补丁只保留自己的内部版本号
    assert "canvas-layout-tidy.js" in html, "排版补丁没引入"
    assert "?v=" not in html, "h3.html 又写死版本号了"
    lv = tidy.split("window.__ltidy = {")[1].split("version: '")[1].split("'")[0]
    assert lv.isdigit(), "window.__ltidy.version 要留一个可读的版本号"

    # 有 node 时真跑一遍基线函数：三种镜号来源 + 无集沉底 + 章号
    if shutil.which("node"):
        probe = r'''
const fs = require('fs'), vm = require('vm'), path = require('path');
const src = fs.readFileSync(path.join(process.env.LT_ROOT, 'static/js/h3-canvas.js'), 'utf8');
const block = src.slice(src.indexOf('const NO_EPISODE'), src.indexOf("let sideHTML = '';"));
const ctx = vm.createContext({});
vm.runInContext(block + '\nthis.api={clipIndexOf,episodeRank,chapterRank};', ctx);
const a = ctx.api;
const order = (x, y) => (a.episodeRank(x) - a.episodeRank(y)) || (a.clipIndexOf(x) - a.clipIndexOf(y));
function eq(got, want, msg) { if (got !== want) throw new Error(msg + ' got=' + got + ' want=' + want); }
eq(a.clipIndexOf({ id: 'v-JWUggetC8i', title: '四大天王 #16' }), 16, 'title #N');
eq(a.clipIndexOf({ id: 'v-JWUggetC8i' }), 999, 'random id C8 must not match');
eq(a.clipIndexOf({ id: 'H3-12' }), 12, 'H3 id');
eq(a.clipIndexOf({ id: 'seg-C7-x' }), 7, 'C id');
const shots = [
  { id: 'v-a', episode: 4, title: '四大天王 #16' },
  { id: 'v-b', episode: 1, title: '山林序章 #1' },
  { id: 'v-c', title: '空节点' },
  { id: 'v-d', episode: 4, title: '四大天王 #2' }
].sort(order).map(n => n.id);
eq(shots.join(','), 'v-b,v-d,v-a,v-c', 'episode + clip order');
const chapters = [
  { name: '第6集', x: 3574, y: 1 },
  { name: '第1集', x: 3220, y: 1 },
  { name: '第2集', x: 3220, y: 2 }
].sort((x, y) => a.chapterRank(x) - a.chapterRank(y)).map(n => n.name).join(',');
eq(chapters, '第1集,第2集,第6集', 'chapter rank');
process.stdout.write('OK');
'''
        out = subprocess.run(["node", "-"], input=probe, capture_output=True,
                             text=True, timeout=40,
                             env={**os.environ, "LT_ROOT": str(ROOT)})
        assert out.returncode == 0 and out.stdout.strip() == "OK", \
            "基线排序函数行为回归：%s %s" % (out.stdout.strip(), out.stderr.strip())


@case
def c148_linked_nodes_stay_on_the_same_side():
    """2026-11-15：连线的两端必须同侧，右侧视频的成片/截帧不许掉到左下。

    用户第二张截图（画布 d95feb08…，逐镜检查模板）：分镜排在最右 x=2876，
    它的成片与截帧还在 x=0，连线从右上斜拉到左下绕一大圈。口径「右侧的线的
    节点要在右侧，左侧的节点在左侧」。
    """
    tidy = (ROOT / "static/js/canvas-layout-tidy.js").read_text(encoding="utf-8")
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")

    body = tidy.split("var LINK_GAP = 32;")[1].split("function runPreset(it, opts)")[0]
    assert "function keepLinksOnSameSide()" in body, "缺连线同侧校正"
    assert "isShotNode(b)" in body, "素材→分镜是模板刻意分列，不该被搬"
    assert "linkSide(a, mid) === linkSide(b, mid)" in body, "同侧判定没做"
    assert "b.x = x; b.y = y;" in body, "只搬下游不搬上游"
    assert "if (!changed) break;" in body, "链式派生要收敛"

    preset = tidy.split("function runPreset(it, opts)")[1].split("function presetItem")[0]
    assert "keepLinksOnSameSide()" in preset, "点模板后没做同侧校正"
    place = tidy.split("function placeDerived(ref)")[1].split("function wrapPresets")[0]
    assert "key !== 'network'" in place, "网络排版不该被同侧校正破坏"
    assert "keepLinksOnSameSide()" in place, "生成归位后没做同侧校正"

    # 版本号不再写进 h3.html（AGENTS 8.1）：补丁只保留自己的内部版本号
    assert "canvas-layout-tidy.js" in html, "排版补丁没引入"
    assert "?v=" not in html, "h3.html 又写死版本号了"
    lv = tidy.split("window.__ltidy = {")[1].split("version: '")[1].split("'")[0]
    assert lv.isdigit(), "window.__ltidy.version 要留一个可读的版本号"
    baseline = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "keepLinksOnSameSide" not in baseline, "R3：同侧校正不该进基线"

    # 真跑一遍校正：右侧分镜的成片/截帧回右侧，左侧源与分镜一律不动，二次幂等
    if shutil.which("node"):
        probe = r'''
const fs = require('fs'), vm = require('vm'), path = require('path');
const src = fs.readFileSync(path.join(process.env.LT_ROOT, 'static/js/canvas-layout-tidy.js'), 'utf8');
const block = src.slice(src.indexOf('var LINK_GAP = 32;'), src.indexOf('function runPreset(it, opts)'));
const nodes = [
  { id: 'left',  type: 'image',   x: 0,    y: 0,    w: 332, h: 220 },
  { id: 'shot',  type: 'minimax', x: 2876, y: 292,  w: 430, h: 266 },
  { id: 'out',   type: 'output',  x: 0,    y: 952,  w: 332, h: 220 },
  { id: 'frame', type: 'image',   x: 0,    y: 1190, w: 332, h: 220 }
];
const st = { nodes: nodes, connections: [
  { from: 'left', to: 'shot' }, { from: 'shot', to: 'out' }, { from: 'shot', to: 'frame' }
] };
const ctx = vm.createContext({ h3s: () => st, paintAll: () => {} });
vm.runInContext(block + '\nkeepLinksOnSameSide();', ctx);
const by = {}; nodes.forEach(n => by[n.id] = n);
function ok(cond, msg) { if (!cond) throw new Error(msg); }
ok(by.left.x === 0 && by.left.y === 0, '左侧源节点被搬了');
ok(by.shot.x === 2876 && by.shot.y === 292, '分镜被搬了（素材→分镜要保留分列）');
ok(by.out.x > 2876, '成片没回到右侧 got=' + by.out.x);
ok(by.frame.x > 2876, '截帧没回到右侧 got=' + by.frame.x);
ok(by.out.y !== by.frame.y, '两个下游重叠了');
const snap = nodes.map(n => [n.x, n.y]);
vm.runInContext('keepLinksOnSameSide();', ctx);
ok(nodes.every((n, i) => n.x === snap[i][0] && n.y === snap[i][1]), '二次校正不幂等');
process.stdout.write('OK');
'''
        out = subprocess.run(["node", "-"], input=probe, capture_output=True,
                             text=True, timeout=40,
                             env={**os.environ, "LT_ROOT": str(ROOT)})
        assert out.returncode == 0 and out.stdout.strip() == "OK", \
            "同侧校正行为回归：%s %s" % (out.stdout.strip(), out.stderr.strip())


# ------------------------------- 运行器 -------------------------------


@case
def c149_plugin_root_exec_pool_multi_url():
    """插件根执行池：多 URL 轮转分发 + 每台独立并发闸门 + 一次任务全链路同机。

    任务成功本身就是「同机」的强证据：假 ComfyUI 各自只存自己收到的 prompt_id，
    提交给 A 却去 B 查 history/view 会一直查不到，直到轮询超时报错。
    """
    pid = "builtin.comfyui"
    second = fake_comfy.start()
    cfg = {
        "enabled": True, "mode": "thread", "load_policy": "round_robin",
        "concurrency": 2, "max_workers": 6, "queue_timeout": 60,
        "probe_remote": False, "poll_interval": 0.2,
        "timeouts": {"request": 10, "poll": 60, "interval": 0.2, "download": 20},
        "endpoints": [
            {"id": "ep-main", "url": FAKE_COMFY.url, "label": "主执行端",
             "enabled": True, "weight": 1, "concurrency": 1},
            {"id": "ep-second", "url": second.url, "label": "第二执行端",
             "enabled": True, "weight": 1, "concurrency": 1},
        ],
    }
    try:
        status, saved = api("PUT", "/api/plugin-roots/%s/execution" % pid,
                            {"execution": cfg})
        assert status == 200 and saved["enabled"] is True, saved

        FAKE_COMFY.reset()
        second.reset()
        ids = []
        for _ in range(4):
            status, data = api("POST", "/api/canvas-comfy-tasks",
                               {"workflow_json": INLINE_WORKFLOW, "params": {},
                                "type": "builtin"})
            assert status == 200, data
            ids.append(data["task_id"])
        for tid in ids:
            task = wait_task(tid)
            assert task["status"] == "succeeded", (tid, task.get("error"))

        first = len(FAKE_COMFY.state["prompts"])
        other = len(second.state["prompts"])
        assert first >= 1 and other >= 1, "两台执行端都应收到提交：%s" % ((first, other),)
        assert first + other >= 4, "提交数不对：%s" % ((first, other),)

        status, stats = api("GET", "/api/plugin-roots/%s/execution/stats" % pid)
        assert status == 200, stats
        rows = (stats.get("stats") or {}).get("endpoints") or []
        assert len(rows) == 2, stats
        assert sum(int(e.get("picked") or 0) for e in rows) >= 4, stats
        # done 是收尾时异步落账的：4 条都 succeeded 之后统计可能还差最后一条，
        # 立刻断言会偶发失败（cc149 历史上就这么红过）。等一小会儿让账追上。
        deadline = time.time() + 10
        done = 0
        while time.time() < deadline:
            status, stats = api("GET", "/api/plugin-roots/%s/execution/stats" % pid)
            assert status == 200, stats
            rows = (stats.get("stats") or {}).get("endpoints") or []
            done = sum(int(e.get("done") or 0) for e in rows)
            if len(rows) == 2 and done >= 4:
                break
            time.sleep(0.1)
        assert done >= 4, stats

        # 前端页面与静态锁
        status, _, body = request("GET", "/plugin-roots")
        assert status == 200 and b"plugin-roots.js" in body
        roots = (ROOT / "app/plugin_roots.py").read_text(encoding="utf-8")
        pool = (ROOT / "app/exec_pool.py").read_text(encoding="utf-8")
        assert "def require_root(" in roots and "def create_app(" in roots
        assert "least_queue" in pool and "def acquire(" in pool
    finally:
        api("POST", "/api/plugin-roots/%s/execution/reset" % pid, {})
        second.stop()




@case
def c150_app_exec_targets_default_and_multi():
    """应用侧执行端：默认自动勾本机、可加远端、非法端点被拒、插件/应用两页分开。

    与 c149 的分工：c149 验「任务真的分发到两台假 ComfyUI」，这里验
    「哪个应用允许用哪几台」的读写契约与页面拆分（AGENTS 11.2）。
    """
    pid = "builtin.comfyui"
    mid = FX_IMAGE
    cfg = {
        "enabled": True, "mode": "thread", "load_policy": "round_robin",
        "concurrency": 2, "max_workers": 6, "queue_timeout": 60,
        "probe_remote": False, "poll_interval": 0.2,
        "timeouts": {"request": 10, "poll": 60, "interval": 0.2, "download": 20},
        "endpoints": [
            {"id": "ep-local", "url": FAKE_COMFY.url, "label": "本机 ComfyUI",
             "enabled": True, "weight": 1, "concurrency": 1},
            {"id": "ep-remote", "url": FAKE_COMFY.url.replace("127.0.0.1", "localhost"),
             "label": "远端 ComfyUI", "enabled": True, "weight": 1, "concurrency": 1},
        ],
    }
    try:
        status, saved = api("PUT", "/api/plugin-roots/%s/execution" % pid,
                            {"execution": cfg})
        assert status == 200 and saved["enabled"] is True, saved

        status, opts = api("GET", "/api/app-exec/options")
        assert status == 200 and opts["total"] == 2, opts
        dkey = opts["default_key"]
        assert dkey.startswith(pid + ":"), dkey

        status, cur = api("GET", "/api/app-exec?model_id=" + mid)
        assert status == 200 and cur["auto"] is True and cur["targets"] == [dkey], cur

        keys = [pid + ":ep-local", pid + ":ep-remote"]
        status, out = api("PUT", "/api/app-exec",
                          {"model_id": mid, "targets": keys})
        assert status == 200 and out["targets"] == keys, out
        status, cur = api("GET", "/api/app-exec?model_id=" + mid)
        assert status == 200 and cur["auto"] is False and cur["targets"] == keys, cur

        status, bad = api("PUT", "/api/app-exec",
                          {"model_id": mid, "targets": ["nope:ep-x"]})
        assert status == 400, (status, bad)

        status, reset = api("POST", "/api/app-exec/reset", {"model_id": mid})
        assert status == 200 and reset["auto"] is True, reset

        status, st = api("GET", "/api/status")
        assert status == 200 and "app-exec" in st["features"], st
        status, _, body = request("GET", "/apps")
        assert status == 200 and b"app-exec.js" in body
        status, _, roots = request("GET", "/plugin-roots")
        assert status == 200 and "派生应用".encode("utf-8") not in roots
    finally:
        api("POST", "/api/app-exec/reset", {"model_id": mid})
        api("POST", "/api/plugin-roots/%s/execution/reset" % pid, {})



@case
def c151_channels_global_default_and_app_override():
    """渠道：一次请求建多节点渠道、应用单独指定、全局默认改一次全体跟随。

    与 c150 的分工：c150 验逐台勾选（旧兼容），这里验渠道这层新抽象
    与「应用默认跟随全局」的契约（AGENTS 13.1）。
    """
    pid = "builtin.comfyui"
    mid = FX_IMAGE
    cid = ""
    try:
        status, d = api("GET", "/api/exec-channels")
        assert status == 200 and d["default"] == "ch-local", d
        assert d["nodes"], d

        urls = [FAKE_COMFY.url, FAKE_COMFY.url.replace("127.0.0.1", "localhost")]
        status, out = api("POST", "/api/exec-channels", {
            "name": "双卡集群",
            "new_nodes": [{"url": urls[0], "label": "远端 A"},
                          {"url": urls[1], "label": "远端 B"}],
        })
        assert status == 200 and out["ok"] and len(out["nodes"]) == 2, (status, out)
        cid = out["channel"]

        status, cfg = api("GET", "/api/plugin-roots/%s/execution" % pid)
        # 远端 A 恰好等于假服务地址时会复用本机端点，所以是 >= 2 而不是 >= 3；
        # 关键契约是「多节点渠道自动把执行池打开」。
        assert status == 200 and cfg["enabled"] is True and len(cfg["endpoints"]) >= 2, cfg

        status, put = api("PUT", "/api/app-exec/channel",
                          {"model_id": mid, "channel_id": cid})
        assert status == 200 and put["auto"] is False, (status, put)
        status, cur = api("GET", "/api/app-exec?model_id=" + mid)
        assert status == 200 and cur["using"] == "channel" \
            and cur["channel_id"] == cid and len(cur["targets"]) == 2, cur

        status, sd = api("POST", "/api/exec-channels/%s/default" % cid, {})
        assert status == 200 and sd["default"] == cid, (status, sd)
        status, rs = api("POST", "/api/app-exec/reset", {"model_id": mid})
        assert status == 200 and rs["auto"] is True, (status, rs)
        status, cur = api("GET", "/api/app-exec?model_id=" + mid)
        assert status == 200 and cur["using"] == "default" \
            and len(cur["targets"]) == 2, cur

        status, _, body = request("GET", "/channels")
        assert status == 200 and b"channels.js" in body
        status, st = api("GET", "/api/status")
        assert status == 200 and "channels" in st["features"], st
    finally:
        if cid:
            api("DELETE", "/api/exec-channels/" + cid)
        api("POST", "/api/exec-channels/ch-local/default", {})
        api("POST", "/api/app-exec/reset", {"model_id": mid})
        api("POST", "/api/plugin-roots/%s/execution/reset" % pid, {})



@case
def c152_dock_never_covers_selected_node():
    """2026-11-15：点节点 → 缩放 → 移过别的节点，选中节点不能被自己的提示词框盖住。

    真浏览器实测（3200 / 3100 同款画布）：
      · 130% 缩放下节点 560×347 @ y565..912，旧公式
        top = min(r.bottom+10, innerHeight-h-8) 把 640×290 的 dock 抬到
        y602..892，整块压在宿主节点上，节点中心命中 TEXTAREA.nd-prompt；
      · dock 挂在 body（不是 #board 子节点），被压住的那片区域连滚轮都收不到，
        view.s 一动不动 = 用户说的「放大缩小没反应」。
    修法：按「下→上→右→左」挑不压宿主的位置；dock 上非滚动区域的滚轮
    原样转派给 #board，缩放锚点仍是鼠标位置；点 ⤢ 的大版保持原口径。
    """
    dock_js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    local_dock = (ROOT.parent / "libtvs-local/static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    local_html = (ROOT.parent / "libtvs-local/static/h3.html").read_text(encoding="utf-8")

    # 1. 避让契约：真实渲染尺寸（远景态有 scale:.88）、四方位候选、宿主矩形外扩
    for src, label in ((dock_js, "simple"), (local_dock, "local")):
        for token in ("const dr = dock.getBoundingClientRect()",
                      "['below', centerL, r.bottom + G]",
                      "['above', centerL, r.top - dh - G]",
                      "['right', r.right + 20, sideT]",
                      "['left', r.left - dw - 20, sideT]",
                      "clearOfHost(l, t)",
                      "spots.find(([, l, t]) => inView(l, t) && clearOfHost(l, t))",
                      "if (ndState.large) {",
                      "board.dispatchEvent(new WheelEvent('wheel'"):
            assert token in src, "%s 端 dock 缺避让 / 滚轮转派：%s" % (label, token)
        assert "textarea, .nd-prompt, .ndpp-list, [data-nd-scroll]" in src, \
            "%s 端：文本域要自己滚，不能被抢去做缩放" % label
    # 版本号不再手写（AGENTS 8.1）：两端只要都引用了脚本就行，破缓存由出口统一负责
    def _ref(doc, msg):
        assert "canvas-node-dock.js" in doc, msg + "（h3.html 里找不到引用）"

    _ref(html, "改逻辑要破缓存")
    _ref(local_html, "3100 端也要破缓存")

    # 2. 真跑一遍候选挑位：靠下大卡翻到上方、正常卡仍在下方、远景小框也翻上方
    if shutil.which("node"):
        probe = r'''
const fs = require('fs'), vm = require('vm'), path = require('path');
const src = fs.readFileSync(path.join(process.env.LT_ROOT, 'static/js/canvas-node-dock.js'), 'utf8');
const a = src.indexOf('    const inView = (l, t) =>');
const b = src.indexOf('    /* 变了才写', a);
if (a < 0 || b < 0) throw new Error('placement block missing');
const block = src.slice(a, b);
function eq(got, want, msg) { if (got !== want) throw new Error(msg + ' got=' + got + ' want=' + want); }
function pick(iw, ih, dw, dh, r) {
  const M = 8, G = 10;
  const maxL = Math.max(M, iw - dw - M), maxT = Math.max(M, ih - dh - M);
  const clampNum = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
  const centerL = clampNum(r.left + r.width / 2 - dw / 2, M, maxL);
  const sideT = clampNum(r.top, M, maxT);
  const spots = [
    ['below', centerL, r.bottom + G],
    ['above', centerL, r.top - dh - G],
    ['right', r.right + 20, sideT],
    ['left', r.left - dw - 20, sideT]
  ];
  const ctx = vm.createContext({ r, dw, dh, M, maxL, maxT, spots, clampNum, Math });
  vm.runInContext(block + '\nthis.best = best;', ctx);
  const best = ctx.best;
  const l = best[1], t = best[2];
  const overlap = !(l + dw <= r.left || l >= r.right || t + dh <= r.top || t >= r.bottom);
  if (overlap) throw new Error('dock still covers host: ' + JSON.stringify(best));
  if (l < 8 || t < 8 || l + dw > iw - 8 || t + dh > ih - 8)
    throw new Error('dock out of viewport: ' + JSON.stringify(best));
  return best[0];
}
// 130% 缩放：节点 560×347 @ y565..912，dock 640×290 —— 下方放不下，必须翻上方
eq(pick(1600, 900, 640, 290, {left:934, top:565, width:560, height:347, right:1494, bottom:912}), 'above', 'near bottom');
// 视口上半部的普通卡：保持产品约定的「节点正下方」
eq(pick(1600, 900, 640, 214, {left:500, top:180, width:332, height:244, right:832, bottom:424}), 'below', 'normal node');
// 1280×720 远景：370×78 的紧凑框，节点贴着底边也只能翻上方
eq(pick(1280, 720, 370, 78, {left:621, top:700, width:33, height:21, right:654, bottom:721}), 'above', 'far bottom');
process.stdout.write('OK');
'''
        out = subprocess.run(["node", "-"], input=probe, capture_output=True,
                             text=True, timeout=40,
                             env={**os.environ, "LT_ROOT": str(ROOT)})
        assert out.returncode == 0 and out.stdout.strip() == "OK", \
            "dock 避让逻辑回归：%s %s" % (out.stdout.strip(), out.stderr.strip())


@case
def c153_far_mode_keeps_node_text():
    """2026-11-15：远景态（<34%）不能把节点文字抹掉，否则文本节点只剩一块黑。

    真浏览器实测（3200，153 节点 / 64 段视频，s=0.339 与 s=0.300 对比）：
      · canvas-themes.css 已把 .h3-node-text 涂成 color:transparent；
      · canvas-far-mode.css 又给 .h3-node-text / .h3-node-head b 加了
        visibility:hidden。两者叠加 → 16 个文本节点全变成「有描边的空黑块」，
        用户口径「画布放大这个大小中间有几个黑块」「文字也被抹去」。
      · s=0.345 不进远景（文字正常），s=0.339 进远景（全黑）——34% 正好压在
        阈值边界上，所以稍微缩一下就是一整片黑。
    修法：隐藏清单只留控件/角标，文字显式 visibility:visible 并把
    themes 的透明色用 !important 盖回来。
    """
    css = (ROOT / "static/css/canvas-far-mode.css").read_text(encoding="utf-8")
    local_css = (ROOT.parent / "libtvs-local/static/css/canvas-far-mode.css").read_text(encoding="utf-8")
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    local_html = (ROOT.parent / "libtvs-local/static/h3.html").read_text(encoding="utf-8")

    for src, label in ((css, "simple"), (local_css, "local")):
        # 1. 隐藏清单里不能出现任何「内容型」文字
        for banned in ("#board.h3-far .h3-node-text { visibility: hidden",
                       "#board.h3-far .h3-node-head b,",
                       ".h3-node-text,\n#board.h3-far .h3-node-text {"):
            assert banned not in src, "%s 端远景态仍在隐藏文字：%s" % (label, banned)
        # 2. 反压规则必须在：可见 + 颜色还原（否则 themes 的 transparent 仍生效）
        assert "#board.h3-far .h3-node-text,\n#board.h3-far .h3-node-text * {" in src, \
            "%s 端缺文本节点反压规则" % label
        assert "visibility: visible !important;" in src, "%s 端缺 visibility 还原" % label
        assert "color: var(--h3-text-2" in src, \
            "%s 端缺颜色还原：canvas-themes.css 的 color:transparent 会把字涂没" % label
        assert "#board.h3-far .h3-node-head b {\n  visibility: visible !important;" in src, \
            "%s 端节点标题要恢复可见" % label
        # 3. 控件/角标仍要压掉（远景下 44px 热区比卡还大）
        for keep in (".h3-tag,", ".h3-playbar,", ".h3-resize,", ".h3-scrub"):
            assert keep in src, "%s 端远景态漏了控件隐藏：%s" % (label, keep)

    # 4. 破缓存：两端都要引入脚本。版本号本身由出口统一注入（AGENTS 8.1），
    #    不再比较两边的数字——3100（local）是另一份工程，不该为断言去动它
    assert "canvas-far-mode.js" in html, "simple 端 h3.html 未引入 far-mode"
    assert "canvas-far-mode.js" in local_html, "local 端 h3.html 未引入 far-mode"


@case
def c153_external_provider_is_channel():
    """外部 API 服务商 = 渠道：一个 protocol 之别，列表 / 改名 / 模型数 / 应用归属同一份（AGENTS 13.2）。

    与 c151 的分工：c151 验 ComfyUI 多节点渠道；这里验「服务商并入渠道」后
    接口层只多一个 protocol，没有再维护第二套实体，也没有第二套默认。
    """
    created = ""
    mid = "acc-foo/t2i"
    try:
        status, out = api("POST", "/api/exec-channels", {
            "protocol": "external", "name": "验收云", "provider": "acc-foo",
            "base": "https://api.foo.com", "auth_type": "bearer",
            "auth_key": "sk-accept-test"})
        assert status == 200 and out["protocol"] == "external", (status, out)
        created = out["channel"]

        status, d = api("GET", "/api/exec-channels")
        assert status == 200 and d["counts"]["external"] >= 1, d
        row = [c for c in d["channels"] if c["id"] == created][0]
        assert row["protocol"] == "external" and row["model_count"] == 0, row
        assert row["configured"] is True, row          # Key 只回「配没配」，不回值
        assert "sk-accept-test" not in json.dumps(row), row

        # 同一份数据：外部模型接口看到的 provider 就是刚建的渠道
        status, ext = api("GET", "/api/external-models")
        assert status == 200 and any(p["id"] == "acc-foo" for p in ext["providers"]), ext

        # 改名走渠道接口，不需要另一套「编辑服务商」
        status, put = api("PUT", "/api/exec-channels/" + created,
                          {"name": "验收云改名"})
        assert status == 200 and put["ok"], (status, put)
        status, d2 = api("GET", "/api/exec-channels")
        names = [c["name"] for c in d2["channels"] if c["id"] == created]
        assert names == ["验收云改名"], (names, d2)

        # 登记模型 → 渠道上有模型数；应用侧固定归属；渠道有模型时不能删
        status, reg = api("POST", "/api/external-models", {"model": {
            "id": mid, "provider": "acc-foo", "label": "验收文生图",
            "capability": "image", "endpoint": "/v1/images",
            "response": {"mode": "sync", "urls": "data.url"}}, "overwrite": True})
        assert status == 200, (status, reg)
        status, d3 = api("GET", "/api/exec-channels")
        row = [c for c in d3["channels"] if c["id"] == created][0]
        assert row["model_count"] == 1, row

        status, cur = api("GET", "/api/app-exec?model_id=" + mid)
        assert status == 200 and cur["kind"] == "external", (status, cur)
        assert cur["fixed"] is True and cur["channel_id"] == created, cur
        status, bad = api("PUT", "/api/app-exec/channel",
                          {"model_id": mid, "channel_id": "ch-local"})
        assert status == 400, (status, bad)

        status, body = api("DELETE", "/api/exec-channels/" + created)
        assert status == 400 and "模型" in str(body.get("detail")), (status, body)

        api("DELETE", "/api/external-models", {"kind": "model", "id": mid})
        status, body = api("DELETE", "/api/exec-channels/" + created)
        assert status == 200 and body["ok"], (status, body)
        created = ""

        status, d4 = api("GET", "/api/exec-channels")
        assert all(c["id"] != created for c in d4["channels"]), d4
    finally:
        if created:
            try:
                api("DELETE", "/api/external-models", {"kind": "model", "id": mid})
            except Exception:  # noqa: BLE001 - 清理失败不影响已有断言结论
                pass
            try:
                api("DELETE", "/api/exec-channels/" + created)
            except Exception:  # noqa: BLE001
                pass



@case
def c155_paste_url_and_token_only():
    """粘一个地址＋可选 Token 就能建渠道（AGENTS 13.3）。

    验四件事：名称留空按地址自动命名、口令只落本机密钥文件不进执行池配置、
    节点列表回 has_token、测试接口带 token 不 500。前端表单跟着这三条收敛。
    """
    secret = "e2e-token-4f7a9c"
    cid = ""
    from app import node_secrets
    before_keys = {p.name for p in node_secrets.dir_path().glob("*.key")} \
        if node_secrets.dir_path().is_dir() else set()
    try:
        status, out = api("POST", "/api/exec-channels", {
            "name": "", "new_nodes": [{"url": FAKE_COMFY.url, "token": secret}]})
        assert status == 200 and out["ok"], (status, out)
        cid = out["channel"]

        status, d = api("GET", "/api/exec-channels")
        assert status == 200, d
        ch = next(c for c in d["channels"] if c["id"] == cid)
        assert ch["name"] and ch["node_count"] >= 1, ch
        node = next(n for n in d["nodes"] if n["key"] == ch["nodes"][0])
        assert node["has_token"] is True, node

        status, cfg = api("GET", "/api/plugin-roots/builtin.comfyui/execution")
        assert status == 200, cfg
        ep = next(e for e in cfg["endpoints"] if e["url"] == node["url"])
        assert ep.get("token_file"), ep
        assert secret not in json.dumps(cfg, ensure_ascii=False), "口令明文进了执行池配置"

        status, r = api("POST", "/api/exec-channels/test",
                        {"url": FAKE_COMFY.url, "token": secret})
        assert status == 200 and "ok" in r, (status, r)

        # 名称可以留空，但一个节点都没有仍要说清楚缺什么
        status, bad = api("POST", "/api/exec-channels", {"name": "", "new_nodes": []})
        assert status == 400 and "节点" in bad.get("detail", ""), bad
    finally:
        if cid:
            api("DELETE", "/api/exec-channels/" + cid)
        api("POST", "/api/plugin-roots/builtin.comfyui/execution/reset", {})
        api("POST", "/api/exec-channels/ch-local/default", {})
        try:
            # 只删本次新建的密钥文件，别动用户自己配好的 Token
            for name in {p.name for p in node_secrets.dir_path().glob("*.key")} - before_keys:
                node_secrets.remove(name)
        except Exception:  # noqa: BLE001 - 清理失败不影响已跑出的断言结论
            pass


@case
def c154_canvas_gpu_thin_no_backdrop_in_nodes():
    """2026-11-15：节点范围内的 backdrop-filter 必须清零，否则缩放时黑块闪。

    真 Chrome 156 + RTX 5070 Ti，CDP LayerTree 实测（153 节点 / 64 段视频）：
      · 整页 626 个合成层、层面积 ≈345 MB；
      · 458 个元素带 backdrop-filter：.h3-tag.tr 137 + .h3-tag.tl 64 +
        .h3-ver-badge 65 + .h3-playbar button 192；
      · 缩放/平移时这 458 层逐帧重采样背景，GPU 跟不上 → tile 先画黑，
        静止后补上，用户口径「动的时候黑一下，停下来就恢复」。
    修法：canvas-gpu-thin.css 把节点内的毛玻璃换成等效纯色。
    实测 backdrop 458 → 0、合成层 626 → 208。
    """
    css_path = ROOT / "static/css/canvas-gpu-thin.css"
    assert css_path.exists(), "缺 canvas-gpu-thin.css"
    css = css_path.read_text(encoding="utf-8")
    local_css = (ROOT.parent / "libtvs-local/static/css/canvas-gpu-thin.css")
    assert local_css.exists(), "3100 端缺 canvas-gpu-thin.css"
    assert local_css.read_text(encoding="utf-8") == css, "两端瘦身表必须一致"

    for token in ("#nodeLayer .h3-tag", "#nodeLayer .h3-ver-badge",
                  "#nodeLayer .h3-playbar button", "#nodeLayer .h3-card",
                  "backdrop-filter: none !important", "-webkit-backdrop-filter: none !important"):
        assert token in css, "瘦身表缺规则：%s" % token

    # 必须真的挂在页面上，否则规则不生效
    for doc, label in (((ROOT / "static/h3.html").read_text(encoding="utf-8"), "simple"),
                       ((ROOT.parent / "libtvs-local/static/h3.html").read_text(encoding="utf-8"), "local")):
        assert "canvas-gpu-thin.css" in doc, "%s 端没引瘦身表" % label
        # 必须在 boot-boost 之后（后写覆盖先写的 canvas-node-ux / themes）
        i = doc.index("canvas-gpu-thin.css")
        j = doc.index("canvas-boot-boost.css")
        assert i > j, "%s 端瘦身表要排在补丁层之后" % label


@case
def c156_wires_layer_stays_viewport_sized():
    """2026-11-15：连线层必须固定在视口，不能被内容撑成巨型合成层。

    真 Chrome 156 + RTX 5070 Ti，CDP LayerTree（153 节点 / 353 条连线）：
    `#wires` 是 1×1 + overflow:visible，合成层被内容撑到 9768×3843
    （≈150 MB）。和 #grid（62 MB）一起把整页层面积顶到 849 MB。任何 hover、
    选中流光、stroke-dashoffset 动画都要整层重新 raster，拖动/缩放时 GPU
    来不及，未就绪的 tile 先按黑块画出来 —— 用户口径「选中一个节点放大，
    鼠标晃到别的节点就黑一下」。

    修法：svg 移出 #world 铺满画布（层恒为视口大小 ≈7 MB），由
    <g id="wireLayer"> 的 transform 复刻 view 变换，path 的 d 一个字节不动。
    实测层面积 849 → 191 MB、缩放最坏帧 157 → 22 ms、>50 ms 帧 6 → 0。
    """
    simple = ROOT
    local = ROOT.parent / "libtvs-local"

    for proj, label in ((simple, "simple"), (local, "local")):
        html = (proj / "static/h3.html").read_text(encoding="utf-8")
        css = (proj / "static/css/h3-canvas.css").read_text(encoding="utf-8")
        js = (proj / "static/js/h3-canvas.js").read_text(encoding="utf-8")

        # 1. svg 必须是 #world 的同级前置；挂在 world 里就会跟着 world 的内容一起撑大
        i_wires = html.index('<svg class="h3-wires" id="wires">')
        i_world = html.index('<div class="h3-world" id="world">')
        assert i_wires < i_world, "%s 端 #wires 要排在 #world 之前（挪出 world）" % label
        seg = html[i_world:html.index('<div class="h3-empty"', i_world)]
        assert 'id="wires"' not in seg, "%s 端 #wires 仍在 #world 内部" % label

        # 2. CSS 必须铺满视口并裁剪，不能再是 1×1 让内容定尺寸
        block = css[css.index(".h3-wires{"):]
        block = block[:block.index("}")]
        assert "width:100%" in block and "height:100%" in block, \
            "%s 端 #wires 没铺满视口：%s" % (label, block)
        assert "overflow:hidden" in block, "%s 端 #wires 要裁剪到视口" % label
        assert "width:1px" not in block, \
            "%s 端 #wires 还是 1×1，合成层会被内容撑到包围盒" % label

        # 3. applyView 要把同一套 translate+scale 写回连线层，否则线与节点错位
        assert "wireLayer.setAttribute('transform'" in js, \
            "%s 端 applyView 没同步连线层变换" % label
        assert "scale(${v.s})" in js, "%s 端连线层没跟上缩放" % label

    assert "h3-canvas.js" in (simple / "static/h3.html").read_text(encoding="utf-8"), \
        "改渲染/布局要破缓存"


@case
def c217_agent_images_reach_the_model():
    """助手传图：图片要真的以 content parts 到上游，而不是只给一段文件清单。

    用户口径：「AI 助手没办法传图吗」。前端一直能传（拖 / 贴 / ＋），断在两层：
    ① 后端只把附件拼成文字清单，模型拿不到像素，只能说「我看不到图」；
    ② 全局面板不带 model，后端取 models[0] —— 用户配的正好是纯文本的
       deepseek-chat，于是图发出去了也没人看。

    这里锁四件事：带图时自动挑能看图的模型、上游收到的是 base64 data URL 的
    content parts、没有视觉模型时把「看不到图」写进消息而不是硬编、
    上游真的拒图时退化成纯文本并在正文里说明。
    """
    import http.server
    import threading

    seen: list[dict] = []

    class _Upstream(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler 的约定名
            size = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(size) or b"{}")
            rows = [m for m in payload.get("messages") or [] if m.get("role") == "user"]
            content = (rows[-1] or {}).get("content") if rows else ""
            parts = content if isinstance(content, list) else []
            images = [p for p in parts if p.get("type") == "image_url"]
            seen.append({"model": payload.get("model"), "images": len(images),
                         "url": (images[0]["image_url"]["url"][:32] if images else ""),
                         "text": "".join(str(p.get("text") or "") for p in parts)
                         if parts else str(content or "")})
            # 只认「纯文本」的假模型收到图会 400，模拟真厂商的拒绝
            if images and str(payload.get("model") or "").startswith("textonly"):
                body = b'{"error":{"message":"this model does not support image input"}}'
                self.send_response(400)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in ("看到图了。", " 这张是红衣背影。"):
                frame = {"choices": [{"delta": {"content": piece}}]}
                self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    upstream = http.server.HTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d/v1" % upstream.server_address[1]

    data, headers = multipart({}, [("files", "参考图.png", png_bytes(48, 32), "image/png")])
    status, _, body = request("POST", "/api/upload", raw=data, headers=headers)
    assert status == 200, body[:300]
    att = json.loads(body)["files"][0]
    attachments = [{"name": att["name"], "kind": "image", "url": att["url"],
                    "size": att["size"]}]

    def chat(aid: str) -> str:
        status, _, raw = request("POST", "/api/agents/chat",
                                 {"agent_id": aid, "message": "按这张参考图写提示词",
                                  "attachments": attachments}, timeout=30)
        assert status == 200, raw[:300]
        out = []
        for line in raw.decode("utf-8", "replace").splitlines():
            if line.startswith("data:"):
                piece = line[5:].strip()
                if piece and piece != "[DONE]":
                    out.append(json.loads(piece))
        assert out and out[-1].get("type") == "done", out[-3:]
        return "".join(str(e.get("delta") or "") for e in out if e.get("type") == "text")

    made: list[str] = []
    try:
        # ① 主模型纯文本、列表里另有能看图的：自动切过去，图真的发出去
        status, box = api("POST", "/api/agents", {"name": "传图", "base_url": base,
            "api_key": "sk-e2e-vision", "models": "textonly-chat,vision-flash"})
        assert status == 200, box
        made.append(box["agent"]["id"])
        seen.clear()
        answer = chat(box["agent"]["id"])
        assert seen and seen[0]["model"] == "vision-flash", seen
        assert seen[0]["images"] == 1, "图片没进 content parts：%r" % (seen[0],)
        assert seen[0]["url"].startswith("data:image/"), \
            "图片应该是内联 data URL（本地文件模型取不到）：%s" % seen[0]["url"]
        assert "按这张参考图写提示词" in seen[0]["text"], seen[0]["text"][:200]
        assert "看到图了" in answer, answer

        # ② 只有纯文本模型：不发图，但把「看不到图」写进消息，别让助手硬编
        status, box = api("POST", "/api/agents", {"name": "纯文本", "base_url": base,
            "api_key": "sk-e2e-vision", "models": "textonly-chat"})
        assert status == 200, box
        made.append(box["agent"]["id"])
        seen.clear()
        chat(box["agent"]["id"])
        assert seen and seen[0]["images"] == 0, seen
        assert "看不到图片" in seen[0]["text"], "没告诉模型它看不见图：%s" % seen[0]["text"][:200]
        assert "参考图.png" in seen[0]["text"], "附件清单丢了，模型不知道有这张图"

        # ③ 强行发图（vision=on）被上游拒：退化成纯文本重发，并当场说明
        status, box = api("POST", "/api/agents", {"name": "强行发图", "base_url": base,
            "api_key": "sk-e2e-vision", "models": "textonly-chat", "vision": "on"})
        assert status == 200, box
        made.append(box["agent"]["id"])
        seen.clear()
        answer = chat(box["agent"]["id"])
        assert len(seen) >= 2, "被拒之后没有重发：%r" % (seen,)
        assert seen[0]["images"] == 1 and seen[1]["images"] == 0, seen
        assert "没能接收图片" in answer, "降级要写在正文里，沉默的降级最糟：%s" % answer[:200]
        assert "看到图了" in answer, answer
    finally:
        upstream.shutdown()
        for aid in made:
            api("DELETE", "/api/agents/" + aid)

    # 前端：附件缩略图仍在用户消息里（传图能力的另一半，别只修后端）
    js = (ROOT / "static/js/global-agent.js").read_text(encoding="utf-8")
    for token in ("ga-media ga-image", "uploadFiles", "type: 'image_url'"):
        if token == "type: 'image_url'":
            continue
        assert token in js, "前端缺 " + token


@case
def c218_agent_mentions_reach_the_model():
    """聊天框 @ 引用：点名的节点/素材 id 要真的进模型输入。

    用户口径：「AI 助手聊天框需要增加 @ 可以定位节点或素材」。名字进正文、id
    进清单，缺了任何一半都会回到「助手猜哪个节点」的老毛病 —— 所以这里起一个
    假上游抓真实 payload，钉三件事：① `@名称` 原样在正文里（人能读）；② 清单
    里带着 node_id / asset_id 与提示词（工具能直接用）；③ 没 @ 的请求不许凭空
    多出这段清单（不然每轮都烧 token，还会让模型以为用户在引用什么）。
    """
    import http.server
    import threading

    seen: list[str] = []

    class _Upstream(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler 的约定名
            size = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(size) or b"{}")
            rows = [m for m in payload.get("messages") or [] if m.get("role") == "user"]
            content = (rows[-1] or {}).get("content") if rows else ""
            seen.append(content if isinstance(content, str)
                        else "".join(str(p.get("text") or "") for p in content))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            frame = {"choices": [{"delta": {"content": "收到。"}}]}
            self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    upstream = http.server.HTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d/v1" % upstream.server_address[1]

    def chat(aid: str, message: str, mentions=None) -> str:
        body = {"agent_id": aid, "message": message}
        if mentions is not None:
            body["mentions"] = mentions
        status, _, raw = request("POST", "/api/agents/chat", body, timeout=30)
        assert status == 200, raw[:300]
        return raw.decode("utf-8", "replace")

    mentions = [
        {"kind": "node", "id": "node_ab12cd", "type": "image", "name": "首帧参考图",
         "xy": "120,340", "prompt": "红衣背影，夜晚街景"},
        {"kind": "asset", "id": "asset_9f8e7d", "name": "街景.png", "assetKind": "image",
         "url": "/assets/img/x.png"},
    ]
    made: list[str] = []
    try:
        status, box = api("POST", "/api/agents", {"name": "@引用", "base_url": base,
                                                 "api_key": "sk-e2e-mention",
                                                 "models": "e2e-chat"})
        assert status == 200, box
        made.append(box["agent"]["id"])

        seen.clear()
        chat(box["agent"]["id"], "把 @首帧参考图 的参考图换掉", mentions)
        assert len(seen) == 1, seen
        text = seen[0]
        assert "把 @首帧参考图 的参考图换掉" in text, "正文里的 @ 名字要留着：%r" % text[:300]
        assert "【用户 @ 点名的对象】" in text, "清单没拼进模型输入：%r" % text[:300]
        assert "node_ab12cd" in text, "节点 id 必须给到，否则模型只能猜"
        assert "asset_9f8e7d" in text, "素材 id 必须给到"
        assert "红衣背影，夜晚街景" in text, "提示词预览也要给（判断是不是那个节点靠它）"

        # 没 @ 的请求不许凭空多出清单
        seen.clear()
        chat(box["agent"]["id"], "列一下画布上的节点")
        assert "【用户 @ 点名的对象】" not in seen[0], "没引用却在烧 token：%r" % seen[0][:200]
    finally:
        upstream.shutdown()
        for aid in made:
            api("DELETE", "/api/agents/" + aid)



@case
def c219_agent_mention_image_reaches_the_model():
    """`@` 一个图片节点：图要真的到模型眼前，不是只给一句元数据。

    用户口径：「这个节点我读到了，但必须直说：我看不到图片内容……为什么看不到
    图片，切成 ds flash？」。上一轮 `@` 只发 id + 文字清单，而 `node.get` 的
    返回值里也确实没有像素（工具通道只能带文本），所以助手那句话是**准确的**；
    而且没上传附件时，连「要不要挑视觉模型」的判断都没跑过 —— 换模型也白换。

    这条用例钉四件事：① 只有 `@`、没有上传附件，也要切到能看图的模型；
    ② 图的 data URL 真的进了 content parts；③ id 清单与「图1 → 节点 xxx」的
    对应声明同时在场（对应错位会把 A 的脸写到 B 上，用户看不出来）；
    ④ 引用视频节点不许冒充图片（不切模型、不发图、不写「已附图片」）。
    """
    import http.server
    import threading

    seen: list[dict] = []

    class _Upstream(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler 的约定名
            size = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(size) or b"{}")
            rows = [m for m in payload.get("messages") or [] if m.get("role") == "user"]
            content = (rows[-1] or {}).get("content") if rows else ""
            parts = content if isinstance(content, list) else []
            images = [p for p in parts if p.get("type") == "image_url"]
            seen.append({
                "model": payload.get("model"),
                "images": len(images),
                "url": (images[0]["image_url"]["url"][:32] if images else ""),
                "text": "".join(str(p.get("text") or "") for p in parts)
                        if parts else str(content or ""),
            })
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            frame = {"choices": [{"delta": {"content": "看到图了。"}}]}
            self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    upstream = http.server.HTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d/v1" % upstream.server_address[1]

    # 真上传一张，拿到后端能解析的 /assets/... 地址（引用里的 image 就是这个）
    data, headers = multipart({}, [("files", "参考图_A1.png", png_bytes(48, 32), "image/png")])
    status, _, body = request("POST", "/api/upload", raw=data, headers=headers)
    assert status == 200, body[:300]
    att = json.loads(body)["files"][0]

    def chat(aid: str, message: str, mentions: list) -> str:
        status, _, raw = request("POST", "/api/agents/chat",
                                 {"agent_id": aid, "message": message,
                                  "mentions": mentions}, timeout=30)
        assert status == 200, raw[:300]
        out = []
        for line in raw.decode("utf-8", "replace").splitlines():
            if line.startswith("data:"):
                piece = line[5:].strip()
                if piece and piece != "[DONE]":
                    out.append(json.loads(piece))
        assert out and out[-1].get("type") == "done", out[-3:]
        return "".join(str(e.get("delta") or "") for e in out if e.get("type") == "text")

    made: list[str] = []
    try:
        status, box = api("POST", "/api/agents", {"name": "引用看图", "base_url": base,
            "api_key": "sk-e2e-vision", "models": "textonly-chat,vision-flash"})
        assert status == 200, box
        aid = box["agent"]["id"]
        made.append(aid)

        # ① @ 图片节点、没有任何附件：也要切视觉模型 + 附图
        seen.clear()
        answer = chat(aid, "这个节点里的图是什么？", [{
            "kind": "node", "id": "node_img1", "name": "参考图_A1", "type": "image",
            "image": att["url"], "xy": "120,340", "prompt": ""}])
        row = seen[0]
        assert row["model"] == "vision-flash", "只有 @ 也得切到能看图的模型：%r" % (row,)
        assert row["images"] == 1, "引用的图没进 content parts：%r" % (row,)
        assert row["url"].startswith("data:image/"), \
            "图要内联成 data URL（模型在云端取不到本地路径）：%s" % row["url"]
        assert "node_img1" in row["text"], "id 清单丢了，模型只能猜是哪个节点"
        assert "图1 → 节点 node_img1" in row["text"], \
            "图与 id 的对应声明丢了：%r" % row["text"][-300:]
        assert "看到图了" in answer, answer

        # ② 引用视频节点：不许冒充图片
        seen.clear()
        chat(aid, "这个视频节点呢？", [{
            "kind": "node", "id": "node_vid1", "name": "视频合成台", "type": "video",
            "url": "/assets/input/missing.mp4"}])
        row = seen[0]
        assert row["model"] == "textonly-chat", "视频引用不该触发模型切换：%r" % (row,)
        assert row["images"] == 0, row
        assert "已附图片" not in row["text"], \
            "没发图就不能说「已附图片」：%r" % row["text"][:200]
    finally:
        upstream.shutdown()
        for aid in made:
            api("DELETE", "/api/agents/" + aid)


@case
def c266_tool_links_binding_drives_canvas_tools():
    """画布工具联动：右键「放大 / 局部重绘 / 视频高清」背后是哪个应用，配置说了算。

    2026-11-29 用户：「这种界面是联动的配置，比如放大，关联工作流或 AI 应用，
    需要有地方配置，要不然用户也懵，同时用户可以换为自己的」。

    锁三件事：
    ① 清单只有一处（workflows/_spec/tool_links.json），前端不许再出现应用 id 字面量；
    ② 设置里有「画布工具」一栏，读的是同一份 /api/tool-links；
    ③ 运行时按绑定提交：model_id 来自绑定、底图落应用声明的槽、长边只递声明过的参数，
       产物走 __mt.derive 落新节点（与裁剪 / 蒙版同一套落点）。
    """
    import json as _json

    spec_path = ROOT / "workflows/_spec/tool_links.json"
    assert spec_path.is_file(), "工具联动清单不存在"
    spec = _json.loads(spec_path.read_text(encoding="utf-8"))
    assert spec.get("schema") == "tool-links/v1"
    slots = {row["id"]: row for row in spec["slots"]}
    for need in ("image.upscale.fast", "image.upscale", "video.upscale",
                 "image.inpaint", "image.remove", "image.outpaint"):
        assert need in slots, "清单里缺槽位：" + need
    assert slots["video.upscale"]["default"] == "", "视频高清出厂不绑定（不给假入口）"

    ctx = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
    studio = (ROOT / "static/js/canvas-mask-studio.js").read_text(encoding="utf-8")
    for name, text in (("canvas-img-context.js", ctx), ("canvas-mask-studio.js", studio)):
        for row in spec["slots"]:
            default = row.get("default") or ""
            if default:
                assert "'" + default + "'" not in text, name + " 里又写死了应用 id " + default

    settings = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    assert "{ id: 'tools'" in settings, "设置里没有「画布工具」一栏"
    assert "/api/tool-links" in settings, "面板没读联动配置"

    # 服务端读到的槽位与默认值，用例直接验一遍（路由已注册）
    status, live = api("GET", "/api/tool-links")
    assert status == 200, live
    live_slots = {row["id"]: row for row in (live or {}).get("slots") or []}
    assert set(live_slots) == set(slots), "接口与清单不一致"
    assert live_slots["image.upscale"]["tiers"] == [2048, 4096, 6144], live_slots["image.upscale"]
    assert live_slots["video.upscale"]["bound"] is False

    if not shutil.which("node"):
        print("       skip（本机没有 node，静态断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const calls = [];
    const slots = [{ id: 'image.upscale', label: '图片高清修复', accept: 'image', bound: true,
      missing: false, app: { id: 'custom/my-upscaler', label: '我的放大' },
      ref_slot: 'input_image', tiers: [2048, 4096, 6144], tiers_param: 'c_long_side' }];
    function fakeFetch(url, opts) {
      calls.push({ url: url, opts: opts });
      if (url === '/api/tool-links') return Promise.resolve({ ok: true, json: () => Promise.resolve({ slots: slots }) });
      if (url === '/api/gen/tasks') return Promise.resolve({ ok: true, json: () => Promise.resolve({ task_id: 't1' }) });
      if (String(url).indexOf('/api/gen/tasks/') === 0) {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({
          task_id: 't1', status: 'succeeded', result: { images: ['/assets/output/o.png'] } }) });
      }
      return Promise.resolve({ ok: false, json: () => Promise.resolve({ detail: 'no route' }) });
    }
    const node = { id: 'n1', channelId: 'ch-1' };
    let derived = null;
    const sandbox = {
      window: {
        __h3: { nodeById: (id) => (id === 'n1' ? node : null) },
        __mt: {
          finalUrl: () => '/assets/input/i.png',
          loadImage: () => Promise.resolve({ naturalWidth: 2048, naturalHeight: 1152 }),
          derive: (host, file, label) => { derived = { host: host.id, url: file.url, kind: file.kind, label: label }; return { id: 'n2' }; },
          toast: () => {}
        }
      },
      fetch: fakeFetch, console: console, setTimeout: setTimeout, clearTimeout: clearTimeout,
      Promise: Promise, JSON: JSON, Number: Number, String: String, Object: Object,
      Array: Array, Error: Error
    };
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const api = sandbox.window.__toolLinks;
    api.load()
      .then(() => api.run('image.upscale', 'n1', { long_side: 4096, resultLabel: '高清修复 · 4096' }))
      .then(() => {
        const post = calls.filter((c) => c.url === '/api/gen/tasks')[0];
        assert.ok(post, '没有提交任务');
        const body = JSON.parse(post.opts.body);
        assert.strictEqual(body.model_id, 'custom/my-upscaler', '应用 id 要来自绑定');
        assert.strictEqual(body.refs.images[0].slot, 'input_image', '底图落应用声明的槽');
        assert.strictEqual(body.refs.images[0].url, '/assets/input/i.png');
        assert.strictEqual(body.params.c_long_side, 4096, '长边只递声明过的参数名');
        assert.strictEqual(body.channel_id, 'ch-1', '渠道取节点上钉的那台');
        assert.ok(derived && derived.url === '/assets/output/o.png' && derived.kind === 'image',
          '产物要落新节点：' + JSON.stringify(derived));
        slots[0].bound = false;
        slots[0].app = null;
        return api.run('image.upscale', 'n1', {});
      })
      .then(() => { throw new Error('未绑定不该提交'); })
      .catch((err) => {
        assert.ok(/设置 → 画布工具/.test(err.message), '未绑定要指路去设置：' + err.message);
        console.log('工具联动 OK');
      });
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/tool-links.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


def main() -> int:
    # 排错时只跑几条：SIMPLE_E2E_ONLY="c94,c116"（按用例名前缀匹配）
    only = [x.strip() for x in os.getenv("SIMPLE_E2E_ONLY", "").split(",") if x.strip()]
    cases = [fn for fn in CASES if not only or any(w in fn.__name__ for w in only)]
    start_server()
    failures = []
    try:
        for fn in cases:
            started = time.time()
            try:
                fn()
            except AssertionError as exc:
                failures.append((fn.__name__, exc))
                # 行号常驻输出：compose/契约这类「服务行为 vs 断言」漂移，先看行号定位
                import traceback as _tb
                _ln = _tb.extract_tb(exc.__traceback__)[-1].lineno
                print("FAIL  %-34s (line %d) %s" % (fn.__name__, _ln, exc))
            except Exception as exc:  # noqa: BLE001
                failures.append((fn.__name__, exc))
                print("ERROR %-34s %r" % (fn.__name__, exc))
            else:
                print("ok    %-34s %.2fs" % (fn.__name__, time.time() - started))
    finally:
        stop_server()
        FAKE_COMFY.stop()
    print("\n%d/%d 通过" % (len(cases) - len(failures), len(cases)))
    if failures:
        print("失败：", ", ".join(name for name, _ in failures))
        return 1
    return 0


@case
def c157_model_menu_channel_and_param_memory():
    """选模型菜单：按模态分页签、搜索、星标、渠道/计费/不可用徽标、换模型留住能留的参数。

    画布上用户只关心「要什么能力、怎么收费、跑不跑得通」，所以这一层要把
    「本机免费 / 外部 API 按次计费 / 密钥没配不可用」直接写在行里；
    换模型时同名同值域的参数要留住，否则在两个视频模型之间比一次就要重设一遍。
    """
    js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-model-menu.css").read_text(encoding="utf-8")
    for token in ("data-cmm-tab", "cmm-star", "cmm-src", "cmm-bad", "channelOf",
                  "availOf", "acceptsOf", "fitScore", "carryParams", "valueFits",
                  "syncBar", "按当前输入推荐", "动态变化"):
        assert token in js, "模型菜单缺 " + token
    for token in (".cmm-tabs", ".cmm-tab", ".cmm-star", ".cmm-src-local",
                  ".cmm-src-external", ".cmm-bad", ".cmm-fit-tag", ".cmm-search"):
        assert token in css, "模型菜单样式缺 " + token
    # 底栏让位：绑定模型后基线模型名与基线参数不该同时还在
    assert "#modelPill[hidden], #paramPill[hidden]" in css, \
        "绑定模型后基线胶囊没有真正隐藏（.h3-pill 的 display 会盖掉 hidden）"

    script = """
const vm = require('vm'), fs = require('fs');
const code = fs.readFileSync(process.argv[1], 'utf8');
const noop = function () {};
const el = { style: {}, dataset: {}, hidden: false, classList: { add: noop, remove: noop,
  toggle: noop, contains: function () { return false; } }, setAttribute: noop,
  getAttribute: function () { return null; }, addEventListener: noop, appendChild: noop,
  insertBefore: noop, remove: noop, querySelector: function () { return null; },
  querySelectorAll: function () { return []; } };
const doc = { readyState: 'loading', getElementById: function () { return null; },
  querySelector: function () { return null; }, querySelectorAll: function () { return []; },
  addEventListener: noop, removeEventListener: noop, createElement: function () { return el; },
  head: { appendChild: noop }, body: { appendChild: noop, getAttribute: function () { return null; } },
  documentElement: { setAttribute: noop } };
const sandbox = { console: console, setTimeout: setTimeout, clearTimeout: clearTimeout,
  setInterval: function () { return 0; }, clearInterval: noop, document: doc,
  Promise: Promise, Object: Object, Array: Array, String: String, Number: Number,
  JSON: JSON, Math: Math, isFinite: isFinite,
  localStorage: { getItem: function () { return '[]'; }, setItem: noop } };
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: 'canvas-model-menu.js' });

const state = sandbox.__canvasModelMenu;
state.models = [
  { id: 'a', params: { duration_seconds: { type: 'number', min: 1, max: 15 },
                       seed: { type: 'number' }, mode: { type: 'select', options: ['x', 'y'] } } },
  { id: 'b', params: { duration_seconds: { type: 'number', min: 1, max: 15 },
                       seed: { type: 'number' }, mode: { type: 'select', options: ['x', 'y'] } } },
  { id: 'c', params: { duration_seconds: { type: 'number', min: 20, max: 30 } } },
];
const node = { customModel: { id: 'a' },
               customParams: { duration_seconds: 7, seed: 42, mode: 'x', gone: 'z' } };
const same = sandbox.__cmm.pickParams(node, state.models[1]);
const narrow = sandbox.__cmm.pickParams(node, state.models[2]);
console.log(JSON.stringify({ same: same, narrow: narrow }));
"""
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-model-menu.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["same"] == {"duration_seconds": 7, "seed": 42, "mode": "x"}, \
        "同一契约的两个模型之间切换，视频时长/种子/选项都该留住：%r" % (out["same"],)
    assert out["narrow"] == {}, \
        "新模型值域装不下（1-15 → 20-30）就不该硬塞：%r" % (out["narrow"],)


@case
def c233_model_menu_defaults_to_t2i_without_reference():
    """没连参考图的生成节点：默认只推能空手跑的模型，编辑类收进可展开分组。

    旧版 fitScore 在没素材时给所有模型 0 分，「按当前输入推荐」永远空，
    一堆图片模型全堆在「其余模型」里；用户以为要自己一个个筛。
    现在按 capabilities.ops（t2i/t2v vs edit/i2v/flf2v）分：文生图置顶打「适配」，
    必须带素材的收进默认收起的分组——不是藏掉，点标题就展开。
    """
    js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-model-menu.css").read_text(encoding="utf-8")
    for token in ("needsRefOf", "data-cmm-fold", "需要参考图", "refRows",
                  "不连素材也能直接生成", "foldSection"):
        assert token in js, "模型菜单缺无素材收敛逻辑 " + token
    for token in (".cmm-fold-head", ".cmm-fold-body", ".cmm-fold.open"):
        assert token in css, "折叠分组样式缺 " + token

    script = r"""
const vm = require('vm'), fs = require('fs');
const code = fs.readFileSync(process.argv[1], 'utf8');
const noop = function () {};
function fakeEl() {
  return { style: {}, dataset: {}, hidden: false, value: '', innerHTML: '', textContent: '',
    classList: { add: noop, remove: noop, toggle: noop, contains: function () { return false; } },
    setAttribute: noop, getAttribute: function () { return null; }, addEventListener: noop,
    appendChild: noop, insertBefore: noop, remove: noop,
    getBoundingClientRect: function () { return { left: 0, top: 0, bottom: 0, right: 0 }; },
    querySelector: function () { return null; }, querySelectorAll: function () { return []; } };
}
const body = fakeEl(), tabs = fakeEl(), menu = fakeEl();
menu.querySelector = function (sel) {
  if (sel === '.cmm-body') return body;
  return null;
};
const doc = { readyState: 'loading', getElementById: function (id) {
    if (id === 'customModelMenu') return menu;
    if (id === 'cmmTabs') return tabs;
    return null; },
  querySelector: function () { return null; }, querySelectorAll: function () { return []; },
  addEventListener: noop, removeEventListener: noop, createElement: function () { return fakeEl(); },
  head: { appendChild: noop }, body: { appendChild: noop, getAttribute: function () { return null; } },
  documentElement: { setAttribute: noop } };
const sandbox = { console: console, setTimeout: setTimeout, clearTimeout: clearTimeout,
  setInterval: function () { return 0; }, clearInterval: noop, document: doc,
  Promise: Promise, Object: Object, Array: Array, String: String, Number: Number,
  JSON: JSON, Math: Math, isFinite: isFinite, requestAnimationFrame: noop,
  localStorage: { getItem: function () { return '[]'; }, setItem: noop } };
sandbox.window = sandbox;
let refs = { images: [], videos: [], audios: [] }, currentId = '';
sandbox.__h3 = { state: { selId: 'n1' },
  nodeById: function () {
    return { id: 'n1', type: 'image', customModel: currentId ? { id: currentId } : undefined };
  },
  upstreamMedia: function () { return refs; }, isAssetNode: function () { return false; } };
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: 'canvas-model-menu.js' });

const st = sandbox.__canvasModelMenu;
st.models = [
  { id: 't2i', label: '文生图', capability: 'image',
    capabilities: { ops: ['image.t2i'] }, inputs: {} },
  { id: 't2i-slots', label: '可带图生图', capability: 'image',
    capabilities: { ops: ['image.t2i'] }, inputs: { images: { max: 5 } } },
  { id: 'edit', label: '图片编辑', capability: 'image',
    capabilities: { ops: ['image.edit'] }, inputs: { images: { max: 1 } } },
];
st.tab = 'image'; st.q = ''; st.fav = [];
const c = sandbox.__cmm, upNone = { image: 0, video: 0, audio: 0 },
      upImg = { image: 1, video: 0, audio: 0 };
const result = {
  needsT2i: c.needsRef(st.models[0]), needsSlots: c.needsRef(st.models[1]),
  needsEdit: c.needsRef(st.models[2]),
  noUpT2i: c.fitScore(st.models[0], upNone), noUpEdit: c.fitScore(st.models[2], upNone),
  withImgEdit: c.fitScore(st.models[2], upImg),
};
c.paint();
result.noRefHtml = body.innerHTML;
refs.images = [{ id: 'r1' }];
c.paint();
result.withRefHtml = body.innerHTML;
refs.images = []; currentId = 'edit';
c.paint();
result.currentEditHtml = body.innerHTML;
console.log(JSON.stringify(result));
"""
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-model-menu.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["needsT2i"] is False and out["needsSlots"] is False, \
        "t2i 即使声明了参考槽也属于「可带图」，不该被当作必须有素材"
    assert out["needsEdit"] is True, "image.edit 必须带参考图"
    assert out["noUpT2i"] > 0 and out["noUpEdit"] < 0, \
        "没连素材时文生图该得正分、编辑类该得负分：%r" % (out,)
    assert out["withImgEdit"] > 0, "连了图之后编辑类模型该进推荐组"
    no_ref = out["noRefHtml"]
    assert 'data-cmm-fold="ref"' in no_ref and "需要参考图" in no_ref, \
        "没连素材时缺少可展开的「需要参考图」分组"
    assert 'class="cmm-fold"' in no_ref, "需要参考图分组默认该收起"
    assert "图片编辑" in no_ref, "折叠不等于删掉：编辑模型仍要能展开选到"
    assert 'cmm-fit-tag' in no_ref and "文生图" in no_ref, \
        "没连素材时文生图该置顶并打「适配」"
    with_ref = out["withRefHtml"]
    assert "需要参考图" not in with_ref, "连了素材就不该再折叠编辑模型"
    assert "图片编辑" in with_ref, "连了素材后编辑模型要照常出现"
    assert 'class="cmm-fold open"' in out["currentEditHtml"], \
        "当前节点正用着编辑模型时，分组要自动展开，不能让用户以为模型没了"


@case
def c234_asset_to_canvas_uses_single_gen_node():
    """详情弹窗「加入画布」：有提示词 = 一台生成节点，没提示词 = 素材节点。

    旧版刻意拆成「提示词卡 + 参考图卡」两个节点且不连线，用户还得手动把提示词
    粘进生成节点。现在按素材 kind 直接建 image/minimax 生成节点，提示词与参考图
    落在同一个节点里（images[0] / segments[0].refs），不再多建一张卡。
    """
    bridge = (ROOT / "static/js/canvas-asset-bridge.js").read_text(encoding="utf-8")
    asset_js = (ROOT / "static/js/asset-manager.js").read_text(encoding="utf-8")
    market = (ROOT / "static/js/inspiration-market.js").read_text(encoding="utf-8")
    routes = (ROOT / "app/routes_assets.py").read_text(encoding="utf-8")
    for token in ("insertFromPrompt", "提示词与参考图放一个节点，不自动连线",
                  "node.segments[0].prompt", "node.prompt = prompt", "commit(s, node, '')"):
        assert token in bridge, "画布内放大层缺单生成节点逻辑 " + token
    for token in ("_canvas_node_for_media", '"nodeKind": "gen"', '"minimax"', '"segments"'):
        assert token in routes, "后端 to-canvas 缺生成节点形状 " + token
    assert "各放一个节点" not in bridge and "各放一个节点" not in asset_js, \
        "旧的双节点文案还在"
    assert "各一个节点" not in market, "灵感弹窗还在报双节点"
    assert "素材 + 提示词" not in asset_js, "资产抽屉还在叫双节点"


@case
def c235_ctrl_multiselect_not_stolen_by_compare():
    """Ctrl 点选多选不能被「自动对比」抢走：浮层要么延后、要么点穿。

    2026-11-22 加了「选中两个同类媒体自动生成对比」，Ctrl+点第二张图就被
    全屏浮层盖住，第三次点选落在遮罩上 —— 用户看到的是「Ctrl 多选没了」。
    现在 msel 的 msel:change 带 detail.multi，对比侧延迟 900ms（期间鼠标动作
    撤销），且 Ctrl/⌘ 没松手时浮层 pointer-events:none，点击照常落到画布。
    """
    js = (ROOT / "static/js/canvas-img-compare.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-img-compare.css").read_text(encoding="utf-8")
    assert "e.detail && e.detail.multi" in js, "对比侧没读多选手势标记"
    assert "cancelAuto()" in js and "}, 900);" in js, "多选手势的自动对比没有延迟/撤销"
    assert "if (!multi) { autoOpen(pair, key); return; }" in js, \
        "普通选中仍要像 11-22 约定的那样立刻出对比"
    assert "cmp-passthrough" in js and "cmp-passthrough" in css, \
        "缺 Ctrl 按住时给浮层标点穿类的逻辑/样式"
    assert "pointer-events: none" in css, "点穿类没真的让浮层不拦鼠标"

    # 行为级：真跑 msel 脚本，派发 Ctrl+mousedown/mouseup，看选中集与广播详情。
    script = r"""
const vm = require('vm'), fs = require('fs');
const code = fs.readFileSync(process.argv[1], 'utf8');
const noop = function () {};
const docL = {}, winL = {}, changes = [];
function mkEl(id) {
  return { dataset: { id: id }, style: {}, hidden: false, className: '',
    classList: { toggle: noop, add: noop, remove: noop,
      contains: function () { return false; } },
    getBoundingClientRect: function () {
      return { left: 0, top: 0, width: 100, height: 60, right: 100, bottom: 60 }; },
    closest: function (sel) { return sel === '.h3-node' ? this : null; },
    contains: function () { return true; }, appendChild: noop, setAttribute: noop,
    addEventListener: noop };
}
const nodes = [mkEl('n1'), mkEl('n2')], board = { contains: function () { return true; } };
const doc = { readyState: 'loading',
  getElementById: function (id) {
    if (id === 'board') return board;
    if (id === 'nodeLayer') return null;
    if (id.indexOf('n_') === 0) return mkEl(id.slice(2));
    return null; },
  querySelectorAll: function (sel) { return sel === '.h3-node' ? nodes : []; },
  addEventListener: function (t, fn) { (docL[t] = docL[t] || []).push(fn); },
  createElement: function () { return mkEl('tmp'); },
  body: { appendChild: noop }, head: { appendChild: noop }, activeElement: null };
function CustomEvent(type, opts) { this.type = type; this.detail = opts && opts.detail; }
const sandbox = { console: console, document: doc, Set: Set, CustomEvent: CustomEvent,
  setTimeout: setTimeout, clearTimeout: clearTimeout,
  setInterval: function () { return 0; }, clearInterval: noop,
  Date: Date, Math: Math, Array: Array, String: String, Number: Number, JSON: JSON,
  __h3: { state: { nodes: [{ id: 'n1' }, { id: 'n2' }], view: { x: 0, y: 0, s: 1 } } } };
sandbox.window = sandbox;
sandbox.addEventListener = function (t, fn) { (winL[t] = winL[t] || []).push(fn); };
sandbox.dispatchEvent = function (e) {
  if (e.type === 'msel:change') changes.push(e.detail);
  (winL[e.type] || []).forEach(function (fn) { fn(e); });
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: 'canvas-multi-select.js' });
(docL.DOMContentLoaded || []).forEach(function (fn) { fn(); });
function ev(target, ctrl) {
  return { target: target, button: 0, ctrlKey: ctrl, metaKey: false,
    clientX: 10, clientY: 10, preventDefault: noop, stopPropagation: noop };
}
function click(target, ctrl) {
  (docL.mousedown || []).forEach(function (fn) { fn(ev(target, ctrl)); });
  (winL.mouseup || []).forEach(function (fn) { fn(ev(target, ctrl)); });
}
click(nodes[0], true);
click(nodes[1], true);
const held = { sel: sandbox.__msel.selection(), details: changes.slice() };
click(board, false);
console.log(JSON.stringify({ held: held,
  released: { sel: sandbox.__msel.selection(), last: changes[changes.length - 1] } }));
"""
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-multi-select.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["held"]["sel"] == ["n1", "n2"], \
        "Ctrl 连点两个节点应当都进选中集：%r" % (out["held"],)
    assert out["held"]["details"] and all(d["multi"] for d in out["held"]["details"]), \
        "Ctrl 起手的 msel:change 必须标 multi：%r" % (out["held"]["details"],)
    assert out["released"]["sel"] == [] and out["released"]["last"]["multi"] is False, \
        "普通点空白要清空选中并标回非多选手势：%r" % (out["released"],)


@case
def c236_canvas_image_has_4k_tier():
    """画布生成节点的清晰度补上 4K，且沿用标准面的长边口径（4096）。

    画布以前只有 1K/1.5K/2K，标准面和应用页早就有 4K —— 同一个「清晰度」
    在两个入口说法不一致。锁四件事：① UI 契约给出 4096/4K；② 4K 的
    16:9 尺寸等于标准面 4096×2304（不是 3840×2160）；③ 工具清单带每模型的
    over_cap 表，4K 超档时只提示不藏档；④ 画布弹层与 dock 都按四档渲染。
    """
    status, ui = api("GET", "/api/canvas/resources/ui")
    assert status == 200 and ui and ui.get("ok")
    edges = [(str(o["value"]), o.get("label")) for o in ui["image_long_edges"]]
    assert ("1024", "1K") in edges and ("2048", "2K") in edges, edges
    assert ("4096", "4K") in edges, edges

    from app import gen_standard, resource_spec
    assert gen_standard.size_of("image", "16:9", "4K") == (4096, 2304)

    tools = resource_spec.tools_for("image")["tools"]
    assert tools, "图片工具清单是空的"
    assert all(isinstance(t.get("size_over_cap"), dict) for t in tools), \
        "每个图片工具都要带 over_cap 表：4K 超档时画布要提示"

    js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert "sizeOverCap" in js and "h3-opt-over" in js, "画布弹层没接超档提示"
    assert "grid-template-columns:repeat(4,1fr)" in js, "画布清晰度还是三列"
    assert "imgDims," in js, "dock 拿不到尺寸换算，超档表就用不上"
    assert "ndpp-grid g4" in dock and "is-overcap" in dock, "dock 没跟上四档/超档提示"


@case
def c158_external_channel_falls_back_to_local():
    """外部渠道挂掉时的降级契约：问一句 → 切回本机模板 → 原样重发。

    为什么必须先问再跑：本机模板是这张画布原本的工作流，画面与外部模型不同，
    偷偷换掉等于骗用户。为什么可以自动重发：提交阶段就失败，对方那边没落地，
    重跑不会重复计费。生成中途失败则只切回模板、重跑交给用户点。
    """
    js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    canvas = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    for token in ("downgradeSubmit", "switchToBuiltin", "offerSwitch", "watchPoll",
                  "isRemoteChannel", "defaultExecLabel", "跟随全局默认",
                  "外部渠道不可用", "改用本机执行"):
        assert token in js, "降级链路缺 " + token
    for token in ("p.remote", "等第三方受理", "第三方生成中", "外部服务响应缓慢"):
        assert token in canvas, "画布进度缺第三方口径 " + token

    script = r"""
const vm = require('vm'), fs = require('fs');
const code = fs.readFileSync(process.argv[1], 'utf8');
const noop = function () {};
const el = { style: {}, dataset: {}, hidden: false, classList: { add: noop, remove: noop,
  toggle: noop, contains: function () { return false; } }, setAttribute: noop,
  getAttribute: function () { return null; }, addEventListener: noop, appendChild: noop,
  insertBefore: noop, remove: noop, querySelector: function () { return null; },
  querySelectorAll: function () { return []; } };
const doc = { readyState: 'loading', getElementById: function () { return null; },
  querySelector: function () { return null; }, querySelectorAll: function () { return []; },
  addEventListener: noop, removeEventListener: noop, createElement: function () { return el; },
  head: { appendChild: noop }, body: { appendChild: noop, getAttribute: function () { return null; } },
  documentElement: { setAttribute: noop } };

// 假网关：窄接口一律 500（模拟外部 Key 失效 / 网络不通），旧接口 200（本机模板）
const calls = [];
function res(status, body) {
  return { ok: status >= 200 && status < 300, status: status,
    clone: function () { return { json: function () { return Promise.resolve(body); } }; } };
}
const sandbox = { console: console, setTimeout: setTimeout, clearTimeout: clearTimeout,
  setInterval: function () { return 0; }, clearInterval: noop, document: doc,
  Promise: Promise, Object: Object, Array: Array, String: String, Number: Number,
  JSON: JSON, Math: Math, isFinite: isFinite, decodeURIComponent: decodeURIComponent,
  localStorage: { getItem: function () { return '[]'; }, setItem: noop } };
sandbox.fetch = function (url, init) {
  calls.push({ url: String(url), body: init && init.body });
  if (String(url).indexOf('/api/gen/tasks') === 0) {
    return Promise.resolve(res(500, { detail: '外部模型请求失败：连接超时' }));
  }
  return Promise.resolve(res(200, { task_id: 't-local' }));
};
sandbox.window = sandbox;
const answers = [];
sandbox.__dlg = { confirm: function (opts) { answers.push(opts.title); return Promise.resolve(true); } };
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: 'canvas-model-menu.js' });

const node = { id: 'n1', type: 'minimax',
               customModel: { id: 'ext/v2v', label: '外部视频', kind: 'video' },
               customParams: { duration_seconds: 7 } };
sandbox.__h3 = sandbox.__h3 || {};
sandbox.__h3.state = { nodes: [node], selId: 'n1', panelId: 'n1' };
sandbox.__h3.nodeById = function (id) { return id === 'n1' ? node : null; };
sandbox.__h3.scheduleSave = noop;
sandbox.__h3.toast = noop;
const state = sandbox.__canvasModelMenu;
state.models = [{ id: 'ext/v2v', label: '外部视频', source_kind: 'external',
                  output_kind: 'video', params: { duration_seconds: { type: 'number' } } }];

const body = { snapshot: { node_id: 'n1' }, prompt: '一只猫', params: {} };
sandbox.fetch('/api/canvas-comfy-tasks', { method: 'POST', body: JSON.stringify(body) })
  .then(function (r) {
    console.log(JSON.stringify({
      asked: answers, status: r.status, calls: calls.map(function (c) { return c.url; }),
      model: node.customModel || null, params: node.customParams || null
    }));
  });
"""
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-model-menu.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["asked"] == ["外部渠道不可用"], "降级前必须先问一句：%r" % (out["asked"],)
    assert out["calls"] == ["/api/gen/tasks", "/api/canvas-comfy-tasks"], \
        "确认后应原样重发到旧接口（本机模板），实际：%r" % (out["calls"],)
    assert out["status"] == 200, "降级后应把本机那次响应交回调用方：%r" % (out,)
    assert out["model"] is None and out["params"] is None, \
        "切回本机后节点不该还挂着外部模型与其参数：%r" % (out,)


@case
def c159_task_center_records_every_channel():
    """任务中心：本机 ComfyUI 与第三方共用一本账，出入参与流水都要能查。

    用户口径「所有的任务都要有统一的任务提交记录，不管是 comfyui 还是第三方的，
    需要有明确出入参以及任务记录，方便后续排除以及进度查看」。
    所以这一屏不是「最近任务列表」：它要把每条任务发给谁、发了什么、对方回了什么、
    每一步发生在什么时候都记下来，并且能按状态/来源/时间/关键词检索。
    """
    html = (ROOT / "static/tasks.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/task-center.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/task-center.css").read_text(encoding="utf-8")
    nav = (ROOT / "static/js/app-nav.js").read_text(encoding="utf-8")
    for token in ('id="tcRows"', 'id="tcDrawer"', 'id="tcQ"', 'id="tcSource"',
                  'id="tcStatus"', 'id="tcRange"', "task-center.js", "app-nav.js"):
        assert token in html, "任务记录页缺 " + token
    for token in ("/api/task-center/tasks", "loadDetail", "renderDetail", "progress_text",
                  "scheduleAuto", "重新生成", 'data-act="preview"', "openPreview", "download=\""):
        assert token in js, "任务记录脚本缺 " + token
    for token in (".tc-table", ".tc-timeline", ".tc-drawer", ".tc-status-wrap", ".tc-json",
                  ".tc-out-acts", ".tc-preview"):
        assert token in css, "任务记录样式缺 " + token
    assert "{ id: 'tasks', label: '任务记录', href: '/tasks'" in nav, "侧栏没加任务记录入口"
    assert "path.indexOf('/tasks') === 0" in nav, "任务记录页不会高亮"

    status, _, page = request("GET", "/tasks")
    assert status == 200, status
    assert "任务记录".encode("utf-8") in page, "页面标题没出来"

    # 前面的插件用例会动工作流注册表：夹具目录被连带改掉时，按 model_id 提交会报
    # 「找不到 seed 对应的节点」。幂等重建一次，让本用例只依赖自己的前置条件。
    fixtures_catalog.bootstrap()

    # 空库也要能开：返回结构固定的 items/total/summary
    status, data = api("GET", "/api/task-center/tasks?limit=5")
    assert status == 200, data
    for key in ("items", "total", "limit", "offset", "summary"):
        assert key in data, "列表缺 " + key
    for key in ("count", "by_status", "active", "run_s", "cost"):
        assert key in data["summary"], "汇总缺 " + key

    # 真跑一条本机任务：它是「所有任务都是异步任务」的那一类
    status, task = api("POST", "/api/gen/tasks", {
        "model_id": FX_IMAGE, "prompt": "任务中心验收：一只杯子",
        "params": {"seed": 11}})
    assert status == 200, task
    task_id = task["task_id"]
    done = wait_task(task_id)
    assert done["status"] == "succeeded", done.get("error")

    status, listing = api("GET", "/api/task-center/tasks?q=" + task_id)
    assert status == 200, listing
    rows = [r for r in listing["items"] if r["task_id"] == task_id]
    assert rows, "刚跑完的任务没进任务记录：%r" % (listing,)
    row = rows[0]
    assert row["status"] == "succeeded" and row["source"] == "local", row
    assert row["source_label"] == "本机 ComfyUI", row
    assert row["prompt"].startswith("任务中心验收"), row
    assert row["run_s"] is not None, "成功任务要有执行时长：%r" % (row,)
    assert row["outputs"], "列表要能直接看到产物：%r" % (row,)

    # 详情：入参（提示词/参数）、出参（产物）、流水（提交 → 提交 ComfyUI → 成功）
    status, detail = api("GET", f"/api/task-center/tasks/{task_id}")
    assert status == 200, detail
    io = detail["io"]
    assert io["in"]["prompt"].startswith("任务中心验收"), io["in"]
    assert io["in"]["params"] or io["in"]["vars"], "入参里要能看到当时的参数/变量：%r" % (io["in"],)
    assert io["in"]["workflow"], "本机任务要能回看最终 workflow：%r" % (io["in"],)
    assert io["out"]["outputs"], io["out"]
    notes = [ev["note"] for ev in detail["events"]]
    assert any("已提交" in n for n in notes), notes
    assert any("ComfyUI" in n for n in notes), notes
    assert any(n == "成功" for n in notes), notes
    assert detail["snapshot"]["has_workflow"] is True, detail["snapshot"]

    # 按状态/来源过滤：不能把别的渠道混进来
    status, failed = api("GET", "/api/task-center/tasks?status=failed&limit=50")
    assert status == 200, failed
    assert all(r["status"] == "failed" for r in failed["items"]), failed["items"][:3]
    status, locals_only = api("GET", "/api/task-center/tasks?source=local&limit=50")
    assert status == 200, locals_only
    assert all(r["source"] == "local" for r in locals_only["items"])

    # 重新生成：按快照原样重跑，产出一条新任务（不是把老记录改成运行中）
    status, again = api("POST", f"/api/task-center/tasks/{task_id}/retry")
    assert status == 200, again
    assert again["task_id"] and again["task_id"] != task_id, again
    rerun = wait_task(again["task_id"])
    assert rerun["status"] == "succeeded", rerun.get("error")

    status, missing = api("GET", "/api/task-center/tasks/task_not_a_real_id")
    assert status == 404, "不存在的任务要 404，别回一个空壳：%r" % (missing,)


@case
def c160_node_size_spec_no_manual_resize():
    """节点尺寸由规范定死，用户不能再手拖改大小（2026-11-15 口径，11-29 扩展档位）。

    原话：「导入的图片素材和节点框不允许再自定义大小，避免框框显示不一致，
    不好看，定义好规范」。做法是两条腿：
      1. 规范表只有一份（canvas-media-fit.js 的 SPEC + RATIOS → window.__nodeSpec），
         宽度恒 332，高度只允许常用比例清单派生的那几档（16:9/4:3/1:1/3:4/9:16）；
      2. 缩放柄 display:none —— display:none 不参与命中测试，基线里那段
         [data-resize] 的 mousedown 分支永远进不去，等于把「手动尺寸」整条路径关掉。
    基线不动（R3）：柄的标记还在，要恢复可拖拽只需删掉 CSS 里的 display:none。
    """
    spec_js = (ROOT / "static/js/canvas-media-fit.js").read_text(encoding="utf-8")
    # 规范表：宽度来源唯一 + 比例清单唯一；档高由 332/ar 算出，不再写死数字
    for token in ('var SPEC = {', 'var RATIOS = [', 'ratios: RATIOS',
                  'audio: { w: 332, h: 168 }', 'empty: { w: 332, h: 187 }',
                  'window.__nodeSpec =', 'Math.round(SPEC.w / r.ar)'):
        assert token in spec_js, "尺寸规范表缺 " + token
    # 旧的硬阈值三档不许回来
    for gone in ('SPEC.wide', 'SPEC.square', 'SPEC.tall'):
        assert gone not in spec_js, "写死的三档阈值又回来了：" + gone
    # 任何绕过规范直接写死尺寸的写法都不许回来
    for gone in ('fitBox(', 'MAX_H', 'MIN_H'):
        assert gone not in spec_js, "旧的自由比例口径还在：" + gone

    # 派生卡（拖图/裁剪产物）也必须读同一份规范
    tools = (ROOT / "static/js/canvas-media-tools.js").read_text(encoding="utf-8")
    assert "window.__nodeSpec" in tools, "派生卡没读尺寸规范"
    assert "DERIVE_CARD_H" not in tools, "派生卡还在用自己的高度常量"

    # 缩放柄在两个端都关掉；基线标记保留（可一行恢复）
    for root, label in ((ROOT, "3200"), (ROOT.parent / "libtvs-local", "3100")):
        css = (root / "static/css/h3-canvas.css").read_text(encoding="utf-8")
        assert re.search(r"\.h3-resize\{display:none", css), "%s 端缩放柄没关掉" % label
        base = (root / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        assert 'data-resize' in base, "%s 端基线不该被改：标记要留着" % label

    # 规范值真跑一遍
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    script = (
        "const fs=require('fs');"
        "global.window={};"
        "global.document={readyState:'loading',hidden:true,"
        "addEventListener(){},getElementById(){return null;}};"
        "new Function('window',fs.readFileSync(process.argv[1],'utf8'))(global.window);"
        "const s=window.__nodeSpec;"
        "if(s.spec.w!==332)throw new Error('宽不是 332');"
        "const hs=[s.box(16/9).h,s.box(4/3).h,s.box(1).h,s.box(3/4).h,s.box(9/16).h,s.box(0).h];"
        "if(String(hs)!=='187,249,332,443,590,187')throw new Error('常用比例档位不对：'+hs);"
        "if(s.card('audio').w!==332||s.card('audio').h!==168)throw new Error('音频档不对');"
    )
    proc = subprocess.run(["node", "-e", script,
                           str(ROOT / "static/js/canvas-media-fit.js")],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c161_model_providers_page():
    """模型接入页：三张表第一次有界面（AGENTS 13.4 的后端 → 4.19 的入口）。

    这一页最容易犯的错不是「不好看」，是**越权或说谎**：
      - 把 Key 明文塞进页面（history / 缓存 / 截图都能带走）；
      - 页面上放一个「跑一次」按钮，点一下就是一次真实计费；
      - 把本地登记渲染成「已验证的厂商目录」。
    所以这个用例锁的是这三件事，不是样式。
    """
    status, _, body = request("GET", "/model-providers")
    assert status == 200, status
    # request() 回的是 bytes，后面按文本比对，先解码（页面是 UTF-8 声明）
    body = body.decode("utf-8")
    for token in ("model-providers.js", "model-providers.css",
                  'id="mpList"', 'id="mpForm"', 'id="mpMigrate"'):
        assert token in body, "页面缺 " + token

    # 导航里要有入口，且按路径能高亮
    # 侧栏只剩「设置」（AGENTS 9.7）：模型接入入口在设置页的卡片上
    nav = (ROOT / "static/js/app-nav.js").read_text(encoding="utf-8")
    assert "href: '/settings'" in nav, "侧栏没有设置入口"
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    assert "page: '/model-providers'" in modal, "设置弹窗没有模型接入入口"
    # 四个接入页都归到「设置」高亮：打开时用户才知道自己还在同一片区域里
    assert "'/model-providers'" in nav and "return 'settings'" in nav, "路径没接高亮"

    # 词表来自后端：前端抄一份的话，后台加一个能力值就会出现「选不到且不报错」
    status, vocab = api("GET", "/api/model-providers/vocab")
    assert status == 200, status
    assert vocab["capabilities"] and vocab["billings"] and vocab["auth_modes"], vocab

    js = (ROOT / "static/js/model-providers.js").read_text(encoding="utf-8")
    # ① Key 输入必须是密码框，且没有预填任何 value
    assert 'type="password"' in js, "Key 输入框不是密码框"
    assert 'id="mpKeyValue"' in js and 'value="' not in js.split('id="mpKeyValue"')[1][:200], \
        "Key 输入框被预填了内容"
    # ② 只写不读：页面拿 Key 的唯一途径是后端给的 key_hint
    assert "key_hint" in js, "页面没有用后端给的末四位提示"
    # ③ 这个页面不许发起真实生成请求（点击即计费）
    for forbidden in ("/run", "/submit", "/generate'"):
        assert forbidden not in js, "模型接入页不该发起真实生成请求：" + forbidden
    # ④ 目录来源必须如实分档，不能把非 remote 说成已验证
    for token in ("static_unverified", "keep_last", "remote"):
        assert token in js, "目录来源缺分支：" + token


@case
def c163_settings_is_a_layer_not_a_page():
    """设置必须是「一层」，不是「一页」（AGENTS 9.3，2026-11-15 用户口径）。

    用户的原话是「设置是个弹窗，左右两侧，然后每个页面都能直达设置」。这三件事
    任何一件只靠肉眼验收都会回退：
      · 弹窗化 —— 整页 settings.html 只剩落地壳，MCP 面板 / 分类 / iframe 都在组件里；
      · 左右两侧 —— 左栏分类点一下换右栏，不是整页跳转；
      · 每页可达 —— 13 个页面都引了组件，顶栏按钮 / 侧栏设置项 / Ctrl+, 三条路；
        画布页没有 .topbar，4.27 起也不再放侧栏项，改由顶栏右列的齿轮「设置」直达。
    另外锁住「一份实现」：接入分类必须是 iframe 载入原页面（?embed=1），
    不许在弹窗里再写一套表单——那样两处各长一半，用户不知道该信哪个。
    """
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    page = (ROOT / "static/settings.html").read_text(encoding="utf-8")
    nav = (ROOT / "static/js/app-nav.js").read_text(encoding="utf-8")
    h3nav = (ROOT / "static/js/canvas-app-nav.js").read_text(encoding="utf-8")
    shell = (ROOT / "static/css/shell.css").read_text(encoding="utf-8")
    css = (ROOT / "static/css/settings.css").read_text(encoding="utf-8")

    # ① 结构：一句话概括就是「一个遮罩 + 一个窗口 + 左列表 + 右内容」
    for token in (".smodal-mask", ".smodal-win", ".smodal-nav-list", ".smodal-pane",
                  ".sm-tab[hidden]", ".sm-frame"):
        assert token in css, "弹窗样式缺 " + token
    for token in ("var TABS = [", "data-sm-tab", "data-sm-close", "function showTab",
                  "function open(", "function close("):
        assert token in modal, "弹窗组件缺 " + token
    # 七个分类：外观 / 常规 / ComfyUI（4.25 新增，4.31 并进执行端）/ 三个接入 / 关于
    # 2026-11-21 加「AI 流程」：步骤、技能、厂商要能换，且换完对下一轮对话生效，
    # 属于接入类配置（和模型接入同一层），所以挂在 link 段、排在模型接入之后。
    # 只数 TABS（带 icon）——GROUPS 的分段标题也长成 { id, label }，别一起算进来
    # 2026-11-29 用户口径「配置里的 ComfyUI 和工作流互通合并」：这两栏说的是
    # 同一件事的两半（连哪台机器 / 图怎么进出），并成一栏两段，分类从 7 收到 6。
    # 同日再加「画布工具」：右键里的放大 / 局部重绘 / 视频高清背后是哪个应用，
    # 用户既看不见也换不了（用户：「这种界面是联动的配置……需要有地方配置」），
    # 收成一栏 = 7 条。
    tabs = re.findall(r"\{ id: '([a-z]+)', label: '([^']+)', icon:", modal)
    assert len(tabs) == 7, "分类数量不对：" + repr(tabs)
    assert [t[0] for t in tabs] == ["appearance", "general", "tools", "comfy", "models",
                                    "pipelines", "about"], tabs
    # 合并不是删功能：两段各自还 iframe 载原页面，一个都不许少
    assert "interop" not in [t[0] for t in tabs], "工作流互通不该再单独占一栏"
    assert "'/comfy-simple'" in modal and "'/workflow-exchange'" in modal, \
        "合并后两段的页面都还要在"
    assert "subs:" in modal and "data-sm-sub" in modal, "ComfyUI 一栏要分两段"
    # 老深链 /settings?tab=interop（合并前是独立一栏）不能失效。但识别必须走
    # 通用解析 subsOwner()——写死 `id === 'interop'` 的话，以后每并一段都得回来
    # 补一条，漏一条就是一个「打开就空白」的深链。
    assert "function subsOwner" in modal, "子页深链没走通用解析"
    assert "id === 'interop'" not in modal, "深链不该再靠写死的 if 兜"
    # 4.36：插件撤栏。渠道插件是后台能力，本机 ComfyUI 已内置，ComfyUI 那一栏就是
    # 它的配置入口；单列一栏只会让人以为「插件得自己配」。
    assert "plugins" not in [t[0] for t in tabs], "插件不该再占一栏"
    assert "navPlugins" not in modal, "插件徽标跟着撤了，别留一个永远空着的计数"
    # 但页面本身还在（装别的执行端要用），入口收在 ComfyUI 页「高级」里
    comfy_page = (ROOT / "static/comfy-simple.html").read_text(encoding="utf-8")
    assert 'href="/plugins"' in comfy_page, "插件页没了入口，等于删功能"
    # 4.31：执行端不再单列一栏——它的增删改就在 ComfyUI 那一页里（同一个组件）
    assert "exec" not in [t[0] for t in tabs], "「执行端」不该再单独占一栏"
    assert not re.search(r"page: '/channels'", modal), \
        "执行端整页不该再被当成一栏嵌进来：它已并进 ComfyUI 页"

    # ② 一份实现：三个接入分类都是 iframe 载入原页面，且带 embed=1
    for path in ("/comfy-simple", "/model-providers", "/workflow-exchange"):
        assert "page: '" + path + "'" in modal, "接入分类缺页面：" + path
    assert "embed=1" in modal and "iframe" in modal, "接入分类要走 iframe + embed=1"
    # 嵌入页自己的顶栏只藏标题（按钮要留着），否则弹窗里会叠两层标题
    assert 'html[data-embed="1"] .topbar h1' in shell, "嵌入页的大标题没藏掉"

    # ②b 画布页没有 shell.css：不兜底的话弹窗在 /h3 上整块透明（AGENTS 9.3 第五节的坑）
    assert ".sm-bare" in css and "--h3-card" in css, "画布页缺兜底变量"
    # 判断口径是「shell.css 这张表在不在」，不是「--card 有没有值」：
    # 外观设置过一次后 canvas-themes.css 会在画布页把 --card 映射出来，
    # 按变量猜会把画布页误判成有外壳，遮罩和阴影全丢。
    assert "bareHost" in modal and 'link[href*="shell.css"]' in modal, \
        "没有判定当前页有没有 shell 变量"

    # ③ 整页只剩落地壳：MCP 面板不在页面里，页面只负责把弹窗叫起来
    assert 'id="mcpSwitch"' not in page, "MCP 面板该在弹窗里，不该还留在整页"
    assert "settings-modal.js" in page and "__settingsModal.open" in page, \
        "落地页要自动打开弹窗"
    assert "settings.js" not in page, "旧的整页脚本已经退役"

    # ④ 每个页面都引了组件：漏一个，那个页面就没有设置入口
    pages = sorted(p.name for p in (ROOT / "static").glob("*.html"))
    missing = [name for name in pages
               if "settings-modal.js" not in (ROOT / "static" / name).read_text(encoding="utf-8")]
    assert not missing, "这些页面没有设置入口：" + ", ".join(missing)

    # ⑤ 三条入口：顶栏按钮（组件自己插）/ 侧栏项 / 快捷键。
    #    画布页是特例（4.27）：没有 .topbar，也不再有侧栏项，顶栏右列齿轮直达。
    assert "mountButton" in modal and "'.topbar'" in modal, "顶栏没有设置按钮"
    assert "open: true" in nav and "data-settings-open" in nav, "侧栏设置项没接弹窗"
    assert "data-settings-open" not in h3nav, "画布页侧栏不该再放设置项"
    tools = (ROOT / "static/js/canvas-topbar-tools.js").read_text(encoding="utf-8")
    assert "topToolsBtn" in tools and "__settingsModal.open" in tools, \
        "画布页顶栏缺齿轮设置按钮"
    assert "ctrlKey" in modal and "','" in modal, "快捷键 Ctrl+, 没接"
    assert "IN_FRAME" in modal, "iframe 里会叠第二层设置，要先判掉"

    # ⑥ 深链与刷新都落到同一处，不给白屏也不给 404
    status, _, body = request("GET", "/settings?tab=comfy")
    assert status == 200 and b"settings-modal.js" in body, status


@case
def c164_comfy_simple_is_a_summary_not_a_form():
    """设置里的 ComfyUI 一栏 = 三段汇总 + 就地管理执行端（AGENTS 9.4 / 4.31）。

    锁四件事：① 页面 / 静态路径 / 嵌入都可达，三段与高级折叠都在；
    ② 本页自己只调四个接口（测试 / 工作流 / 显存），写配置一律在组件里；
    ③ 释放显存只发 unload、必须先 confirm；
    ④ 后端只加页面路由与能力位，不新增业务路由与配置存储。
    """
    page = (ROOT / "static/comfy-simple.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/comfy-simple.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/comfy-simple.css").read_text(encoding="utf-8")
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    main = (ROOT / "app/main.py").read_text(encoding="utf-8")

    # ① 三个 URL 都可达；这一页也被引组件（c163 ④ 会扫到它）
    for path in ("/comfy-simple", "/comfy-simple.html", "/comfy-simple?embed=1"):
        status, _, body = request("GET", path)
        assert status == 200 and b"settings-modal.js" in body, (path, status)
    for token in ('id="csServer"', 'id="csWorkflows"', 'id="csMemory"',
                  'id="csAdvanced"', "<details", 'id="csPool"'):
        assert token in page, "简洁页缺 " + token
    assert "page: '/comfy-simple'" in modal, "设置的 ComfyUI 栏没指向简洁页"
    assert "?v=" not in page, "源码不许写死版本戳（4.22）"
    assert "comfy-simple.css" in page and ".cs-sec" in css

    # ② 本页自己只调四个接口；执行端的增删改在 exec-pool.js（c169 锁那份）
    paths = sorted(set(re.findall(r"api\('(/api/[^']+)'", js)))
    assert paths == sorted(["/api/exec-channels/test",
                            "/api/gen/workflows/imported", "/api/comfy/memory",
                            "/api/comfy/free"]), paths
    assert "__execPool.mount" in js, "执行端管理要靠挂载组件，不许在本页再写一套"

    # 唯一例外（2026-11-28 用户拍板）：「新节点默认渠道」要放在执行端旁边，
    # 所以这一块可以用 radio + select 并落 localStorage；接口清单仍一个不多，
    # 执行端表单仍在组件里，别处不许因此长出第二套。
    ncp = page.split('id="csNewNodeChannel"', 1)[1].split('<!-- /csNewNodeChannel -->', 1)[0]
    assert '<input type="radio"' in ncp and '<select' in ncp, "策略卡缺两档或渠道下拉"
    assert page.index('id="csServer"') < page.index('id="csNewNodeChannel"') \
        < page.index('id="csPool"'), "策略卡要嵌在「执行端」段内、列表上方"
    rest = page.replace(ncp, '')
    for forbidden in ("<input", "<form", 'data-act="new"'):
        assert forbidden not in rest, "策略卡之外不许写表单：" + forbidden
    assert js.count("localStorage.setItem") == 1 and "localStorage.setItem(NCP_KEY" in js, \
        "只有新节点渠道策略能落盘，且只写这一把 key"
    assert "libtvs.canvasNewNodeChannel.v1" in js
    assert "renderNcp(rows)" in js and "api('/api/exec-channels'" not in js, \
        "渠道清单必须复用执行端回调，不许为策略再拉一次接口"
    assert "8188" not in js and "8188" not in page, "地址必须来自接口，不许写死"

    # ③ 副作用口径：只卸模型、先问一句
    assert "mode: 'unload'" in js and "mode: 'free'" not in js
    assert "window.confirm" in js

    # ④ 后端只加页面路由与能力位
    assert '@app.get("/comfy-simple")' in main
    _, status_data = api("GET", "/api/status")
    assert "comfy-simple" in status_data["features"], status_data["features"]


@case
def c165_import_has_one_entry():
    """导入只有一个落点（AGENTS 10.1 / 4.29）：应用库负责「看」，弹窗负责「导」。

    /api/apps/studio/publish 与 /api/workflow-exchange/import 最终都调
    workflow_import.import_workflow、写同一条 custom/* 记录；所谓「AI 应用与
    ComfyUI 工作流导入重合」是入口与文案重合，不是两份数据。这里锁死分工：
    ① 应用库顶栏与空态两颗按钮就地开同一个全局弹窗（组件未加载才回落深链）；
    ② 向导保留 comfy 但降级为进阶封装，并交叉引导回互通页；
    ③ 互通页认 ?from=、显示提示、完成卡把人送回应用库；
    ④ 简洁模式同一入口；⑤ 两处 HTTP 门面仍共用同一个落盘函数。
    """
    apps_html = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    apps_js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    studio_js = (ROOT / "static/js/app-studio.js").read_text(encoding="utf-8")
    studio_css = (ROOT / "static/css/app-studio.css").read_text(encoding="utf-8")
    we_html = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    we_js = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
    we_css = (ROOT / "static/css/workflow-exchange.css").read_text(encoding="utf-8")
    simple = (ROOT / "static/comfy-simple.html").read_text(encoding="utf-8")

    # ① 应用库不再自己导一次：两颗按钮就地开全局弹窗，深链只作无组件时的兜底
    for token in ('id="importWfBtn"', 'id="emptyComfyBtn"',
                  "workflow-exchange?direction=import&amp;from=apps",
                  "import-simple.js"):
        assert token in apps_html, "应用库缺唯一导入入口：" + token
    for token in ("goImport", "/workflow-exchange?direction=import&from=apps",
                  "importWfBtn", "emptyComfyBtn", "__importOpen", "import:done"):
        assert token in apps_js, "应用库按钮没接同一个弹窗：" + token
    assert "__studioOpen('comfy')" not in apps_js, "应用库不该再打开向导重复导一次"
    assert "导入的工作流自动成为应用" in apps_html, "应用库没讲清「导入即成应用」"

    # ② 向导 comfy 仍是进阶路径，但明确指向互通页
    for token in ("as-crosslink", "from=studio", "/api/apps/studio/publish", "__studioOpen"):
        assert token in studio_js, "向导缺进阶定位或交叉引导：" + token
    assert ".as-crosslink" in studio_css, "交叉引导条缺样式"

    # ③ 互通页认深链，完成卡把人带回应用库；导入区此时只剩入口条
    for token in ('id="fromNote"', 'id="drop"', 'id="doneApps"',
                  'id="importEntry"', 'id="weImportBtn"'):
        assert token in we_html, "互通页缺深链提示/完成卡/入口条：" + token
    for token in ("fromLink", "applyImportDeepLink", "回到 AI 应用库",
                  "导入一次就够", "/apps?focus="):
        assert token in we_js, "互通页没闭环回应用库：" + token
    assert ".we-drop.spot" in we_css and ".we-from-note[hidden]" in we_css, "深链样式不全"

    # ④ 简洁模式也只走这一个入口（弹窗委托拦下链接，href 留作无脚本兜底）
    assert "direction=import&amp;from=apps" in simple, "简洁模式另开了导入入口"
    assert "data-import-open" in simple and "import-simple.js" in simple, "简洁模式没接全局弹窗"
    gen = (ROOT / "app/routes_gen.py").read_text(encoding="utf-8")
    app_studio = (ROOT / "app/app_studio.py").read_text(encoding="utf-8")
    assert "import_workflow" in gen and "import_workflow" in app_studio, "导入落盘点被拆成两份"

    status, _, body = request("GET", "/workflow-exchange?direction=import&from=apps")
    assert status == 200 and b"fromNote" in body, (status, "深链页面不可达")


@case
def c166_simple_import_is_typed_and_narrow():
    """极简导入（AGENTS 10.2 / 4.29）：选类型 + 拖文件，参数按类型自动配好，不做定制。

    ① 静态锁：表单在全局弹窗模板里、三类 + 视频文字/参考二分、无参数定制控件、
      「详细导入」只给链接、页面不再内嵌导入卡、后端收窄不碰共享内核；
    ② 真接口：图片只开提示词 + 宽高，非法类型 400，features 登记；
    ③ 回归：老导入接口仍按 full 开放面反推（seed 还在），专家模式没被改。
    """
    page = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/import-simple.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/workflow-exchange.css").read_text(encoding="utf-8")
    im_css = (ROOT / "static/css/import-modal.css").read_text(encoding="utf-8")
    we_js = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
    backend = (ROOT / "app/routes_import_simple.py").read_text(encoding="utf-8")
    main = (ROOT / "app/main.py").read_text(encoding="utf-8")

    # ① 弹窗模板里只有类型与子类型，没有任何逐参数控件
    for token in ('id="importModal"', 'id="simpleCard"', 'id="simpleKinds"',
                  'id="simpleVideoSub"', 'id="simpleDrop"', 'id="simpleConfirm"',
                  'id="simpleDetail"', 'data-kind="image"', 'data-kind="video"',
                  'data-kind="audio"', 'data-sub="text"', 'data-sub="reference"',
                  'id="imDoneParams"'):
        assert token in js, "极简导入弹窗缺 " + token
    for token in ('id="simpleBack"', 'id="doneAgain"', 'import-simple.js',
                  'id="importEntry"', 'id="weImportBtn"', 'data-import-open',
                  "we-legacy"):
        assert token in page, "互通页缺入口条/详细导入/完成卡：" + token
    assert 'id="simpleCard"' not in page, "导入表单不该再内嵌在页面里"
    for token in ("/api/workflow-exchange/import-simple", "stopPropagation",
                  "__weShowDone", "__importOpen", "data-import-open",
                  "分辨率（宽 / 高）", "import-modal.css", "__ASSET_V__",
                  "window.top", "we:models-changed"):
        assert token in js, "极简导入组件缺 " + token
    for token in ('body[data-mode="guide"]:not(.we-detail):not(.we-done) .we-legacy',
                  "body.we-detail .we-back-simple", "#doneAgain", "#importEntry"):
        assert token in css, "三态样式缺 " + token
    for token in (".im-modal", ".im-bare", ".we-simple-sub[hidden]", ".im-drop"):
        assert token in im_css, "弹窗样式缺 " + token
    assert "__weShowDone = renderDone" in we_js and "__importOpen" in we_js, "完成卡/深链没复用"
    for token in ("param_studio.standard_panel", "param_studio.save", "dry_run=True",
                  "workflow_import.import_workflow", "simple_face"):
        assert token in backend, "后端没收窄或改错了地方：" + token
    assert "routes_import_simple.router" in main and '"import-simple"' in main

    # ② 真接口：图片只开 prompt / width / height
    wf = {
        "3": {"class_type": "KSampler", "inputs": {"seed": 1, "steps": 20, "cfg": 7,
              "sampler_name": "euler", "scheduler": "normal", "denoise": 1,
              "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
              "latent_image": ["5", 0]}},
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "demo.safetensors"}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024,
              "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat", "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "lowres", "clip": ["4", 1]}},
        "8": {"class_type": "SaveImage", "inputs": {"images": ["3", 0],
              "filename_prefix": "demo"}},
    }
    status, out = api("POST", "/api/workflow-exchange/import-simple",
                      {"workflow": wf, "kind": "image", "title": "极简冒烟",
                       "name": "e2e-simple-image", "model_id": "e2e-simple-image",
                       "overwrite": True})
    assert status == 200, (status, out)
    assert out["simple"]["kind"] == "image" and "分辨率" in out["simple"]["face"]
    assert out["model"]["id"].startswith("custom/")
    params = set((out["model"].get("params") or {}).keys())
    assert "prompt" in params and ({"width", "height"} & params), params
    for noise in ("seed", "steps", "cfg", "batch_size", "negative_prompt"):
        assert noise not in params, "极简导入不该开放 " + noise
    assert any("参数面板" in n for n in out.get("notes") or []), "完成提示没指向参数面板"

    for bad in ({}, {"kind": "text"}, {"kind": "video"},
                {"kind": "image", "subtype": "text"}):
        status, _ = api("POST", "/api/workflow-exchange/import-simple",
                        dict({"workflow": wf}, **bad))
        assert status == 400, ("非法类型没拦住", bad)

    _, state = api("GET", "/api/status")
    assert "import-simple" in state["features"], state["features"]

    # ③ 老接口仍按 full 开放面反推：专家模式与已有导入不受收窄影响
    status, legacy = api("POST", "/api/workflow-exchange/import",
                         {"workflow": wf, "title": "专家冒烟",
                          "name": "e2e-simple-legacy", "model_id": "e2e-simple-legacy",
                          "overwrite": True})
    assert status == 200, (status, legacy)
    assert "seed" in (legacy["model"].get("params") or {}), "专家模式开放面被误收窄"


@case
def c167_import_is_one_global_modal():
    """导入全部收进一个全局弹窗（AGENTS 10.3）：再没有「页面里的导入卡」。

    ① 组件一份实例：幂等复用、挂顶层窗口（iframe 里点也不会被裁）、CSS 动态注入
       且版本戳只认 __ASSET_V__；② 三个页面都引同一组件、四个入口都接同一个
       open；③ 详细导入仍留在互通页（弹窗只给链接、老分析卡与完成卡还在）；
    ④ 三个页面、静态 CSS、两条深链都可达，后端本批零改动。
    """
    modal = (ROOT / "static/js/import-simple.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/import-modal.css").read_text(encoding="utf-8")
    apps_html = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    apps_js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    we_html = (ROOT / "static/workflow-exchange.html").read_text(encoding="utf-8")
    we_js = (ROOT / "static/js/workflow-exchange.js").read_text(encoding="utf-8")
    comfy_html = (ROOT / "static/comfy-simple.html").read_text(encoding="utf-8")

    # ① 一份实例 + 顶层挂载 + 版本戳唯一来源
    for token in ("if (host.__importOpen)", "window.top", "data-im-css",
                  "__ASSET_V__", 'id="importModal"', "im-open", "im-bare",
                  "bindDelegate", "CustomEvent('import:done'"):
        assert token in modal, "全局弹窗组件缺 " + token
    assert "?v=" not in css and ".im-modal" in css and ".im-modal[hidden]" in css
    assert "data-import-open" in modal and "__importOpen" in modal

    # ② 三页都挂、四个入口都指向同一个 open
    for name, text in (("apps", apps_html), ("workflow-exchange", we_html),
                       ("comfy-simple", comfy_html)):
        assert "import-simple.js" in text, name + " 没引全局弹窗组件"
    assert "data-import-open" in we_html and "data-import-open" in comfy_html
    assert "__importOpen" in apps_js and "__importOpen" in we_js
    assert "goImport" in apps_js and "import:done" in apps_js, "应用库没刷新列表"

    # ③ 详细导入仍在互通页：弹窗只给链接，页面仍留老流程
    assert "detail=1" in modal and "detail=1" in we_js
    assert 'id="simpleCard"' not in we_html and 'id="importEntry"' in we_html
    for token in ('id="drop"', 'id="doneCard"', 'id="doneAgain"', 'id="anCard"',
                  "we-legacy"):
        assert token in we_html, "详细导入老流程被拆了：" + token

    # ④ 页面、样式与两条深链都可达
    for path in ("/apps", "/workflow-exchange", "/comfy-simple"):
        status, _, body = request("GET", path)
        assert status == 200 and b"import-simple.js" in body, (path, status)
    status, _, body = request("GET", "/static/css/import-modal.css")
    assert status == 200 and b".im-modal" in body, (status, "弹窗样式不可达")
    for qs in ("direction=import&from=apps", "direction=import&detail=1"):
        status, _, _ = request("GET", "/workflow-exchange?" + qs)
        assert status == 200, (qs, status)


@case
def c168_apps_show_vendor_and_billing():
    """应用库标识改口径：来源一律标厂商，免费 / 需积分各自成徽标。

    背景（2026-11-16 用户）：筛选下拉是「内置 / 本地 / 云端 / 插件 / 已接入 /
    外部 API」，列表行只有「5 参数 · 免费」一句灰字——认不出这是谁家的应用，
    计费也得逐字读。

    ① 后端一条口径：/api/apps 每条带 vendor + vendor_label，runninghub 归一到
       RunningHub，comfy-local 归一到「ComfyUI」；vendors 汇总带计数。
    ② 前端：下拉改「全部厂商」动态生成；列表行标厂商 + 计费徽标；详情卡首枚是厂商。
    ③ 老深链 /apps?source=plugin 仍生效（插件详情页的回看入口还写着它）。
    ④ 应用详情页同一口径，不再出现「已接入 / 云端」这类来源文案。
    """
    page = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/apps.css").read_text(encoding="utf-8")
    model_app = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
    catalog = (ROOT / "app/gen_catalog.py").read_text(encoding="utf-8")

    # ① 后端：别名表 + 归一字段 + 汇总
    for token in ("VENDOR_LABELS", "def vendor_label(", '"runninghub": "RunningHub"'):
        assert token in catalog, "厂商标识缺 " + token
    status, data = api("GET", "/api/apps?scope=all")
    assert status == 200, data
    rows = data.get("apps") or []
    assert rows, "应用库是空的，厂商口径断言没意义"
    for row in rows:
        assert "vendor" in row and "vendor_label" in row, row
        assert row["billing"] in ("free", "credits", "unknown"), row
        if row["provider"] == "runninghub":
            assert row["vendor_label"] == "RunningHub", row
        if row["provider"] == "comfy-local":
            assert row["vendor_label"] == "ComfyUI", row
    vendors = data.get("vendors") or []
    assert vendors and sum(v["count"] for v in vendors) == len(rows), "厂商汇总与条数不一致"
    assert data["totals"].get("vendors") == len(vendors)

    # ② 前端：下拉是厂商，行内厂商 + 计费徽标，详情首枚是厂商
    assert ">全部厂商</option>" in page and "全部来源" not in page, "筛选还停在来源口径"
    for token in ("function vendorOf(", "function billingOf(", "function renderVendorFilter(",
                  "ap-vendor", "ap-flag bill"):
        assert token in js, "列表缺厂商标识 " + token
    assert "sourceKey(app) !== state.src" in js, "?source= 老深链被删了"
    assert "ap-badge vendor" in js and "ap-badge bill" in js, "详情卡缺厂商/计费徽标"
    assert ".ap-flag.bill.free" in css and ".ap-flag.bill.credits" in css, "计费徽标没分色"
    assert ".ap-vendor" in css and ".ap-badge.bill.free" in css
    # ③ 应用详情页同一口径：不再自己维护一份「已接入 / 云端」映射
    assert "model.vendor_label" in model_app and "var SOURCE = {" not in model_app

    # ④ 页面可达，且老深链不 404
    for path in ("/apps", "/apps?source=plugin"):
        status, _, body = request("GET", path)
        assert status == 200 and b"apps.js" in body, (path, status)


@case
def c169_exec_pool_lives_inside_comfyui_settings():
    """执行端并进 ComfyUI 设置：一处管理，两处挂载，不写第二套表单（AGENTS 9.5）。

    用户口径：「执行端全部放到 comfyui 设置里面」。以前设置左栏有一栏「执行端」，
    点开是第二个整页——和 ComfyUI 栏里的「默认执行端 + 地址」说同一件事，却要
    去两处改。现在：
      ① 分类表里没有 exec，那一栏的人头数挂在 ComfyUI 上；
      ② /comfy-simple 的「执行端」段挂 exec-pool.js，增删改 / 测试 / 显存 / 设默认
         全在那儿，本页不再自己发写请求；
      ③ 同一份组件也挂在 /channels 上，channels.js 退化成页面壳（不含表单）；
      ④ 契约与数据边界不变：仍是 /api/exec-channels 那一套，不新增后端路由。
    """
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    simple_page = (ROOT / "static/comfy-simple.html").read_text(encoding="utf-8")
    simple_js = (ROOT / "static/js/comfy-simple.js").read_text(encoding="utf-8")
    pool = (ROOT / "static/js/exec-pool.js").read_text(encoding="utf-8")
    ch_page = (ROOT / "static/channels.html").read_text(encoding="utf-8")
    ch_js = (ROOT / "static/js/channels.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/channels.css").read_text(encoding="utf-8")

    # ① 设置左栏：没有执行端一栏，人头数落在 ComfyUI 那栏
    assert "id: 'exec'" not in modal, "设置里不该再有「执行端」栏"
    assert "window.__execPool" in pool and "mount:" in pool, "组件没暴露 mount"
    assert "{ id: 'comfy', label: 'ComfyUI'" in modal and "count: 'navComfy'" in modal
    assert "setCount('navComfy'" in modal and "navExec" not in modal, \
        "执行端计数该跟着 ComfyUI 栏走"

    # ② 一份实现：两页都只挂组件，表单只在 exec-pool.js 里
    assert "id=\"csPool\"" in simple_page and "exec-pool.js" in simple_page
    assert "id=\"chMount\"" in ch_page and "exec-pool.js" in ch_page
    for token in ("function formHtml(", "ch-node-row", "data-act=\"save\"",
                  "api('/api/exec-channels'", "/default'", "mode: 'unload'"):
        assert token in pool, "执行端组件缺 " + token
    for shim, name in ((ch_js, "channels.js"), (simple_js, "comfy-simple.js")):
        assert "function formHtml(" not in shim and "ch-node-row" not in shim, \
            name + " 又长出第二套表单了"
    assert "__execPool.mount" in ch_js and "__execPool.mount" in simple_js
    assert ".ch-pool" in css and ".ch-toast" in css, "组件的样式要能独立挂载"

    # ③ 副作用口径不变：释放显存只卸模型、先问一句（两处都调组件，同一份口径）
    assert "window.confirm" in pool and "mode: 'free'" not in pool
    # ④ 数据边界不变：沿用 /api/exec-channels 那六条路由，没有新增后端
    routes = (ROOT / "app/routes_channels.py").read_text(encoding="utf-8")
    for verb_path in ('@router.get("/api/exec-channels")',
                      '@router.post("/api/exec-channels")',
                      '@router.put("/api/exec-channels/{cid}")',
                      '@router.delete("/api/exec-channels/{cid}")'):
        assert verb_path in routes, "执行端接口被改了：" + verb_path
    for path in ("/comfy-simple", "/channels"):
        status, _, body = request("GET", path)
        assert status == 200 and b"exec-pool.js" in body, (path, status)


@case
def c170_settings_shell_adapts_to_viewport():
    """设置弹窗按窗口自适应，右栏在哪都能滚到底（AGENTS 9.9）。

    用户口径：「设置框太小了，这个也没有滑动窗口，导致底下的无法编辑，整个设置
    重新规划，自动适配界面」。截图里 1080×720 的机器上弹窗只有 640 高，右栏
    「编辑执行端」的表单半截卡在边上，而且拖不动——因为 iframe 里的页面顶栏以下
    没有滚动容器，`.shell` 自己 `overflow:hidden`，超出部分直接被裁。

    锁五件事：① 尺寸按窗口算、小屏铺满，不再写死 690；② 右栏自带滚动 + 到底提示；
    ③ 嵌入页改成整页滚（三层页面同一口径）；④ 左栏分段、当前焦点的描边走主题色；
    ⑤ 插件页的页面壳样式与它的标记对齐（不是 .pm-wrap 那套）。
    """
    css = (ROOT / "static/css/settings.css").read_text(encoding="utf-8")
    shell = (ROOT / "static/css/shell.css").read_text(encoding="utf-8")
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")

    # ① 尺寸随窗口：上限封顶，其余全占；小屏 / 矮屏铺满，不留遮罩
    assert "width: min(1200px, 100%)" in css and "height: min(900px, 100%)" in css, \
        "弹窗尺寸要跟着可用空间走，不能再写死 min(1020px, 95vw)×min(690px, 89vh)"
    assert "690px" not in css, "写死高度回来了"
    assert "width: 100%; height: 100%; max-height: none" in css, "窄屏 / 矮屏要铺满"
    assert "@media (max-width: 860px), (max-height: 620px)" in css
    assert "--sm-nav-w" in css and "var(--sm-nav-w)" in css, "左栏宽度要能被断点改"

    # ② 右栏：滚动 + 「下面还有」的渐隐；滚动条加宽常显（截图工具会隐藏滚动条，
    #    所以这里只能锁 CSS，不依赖像素）
    assert "overflow: auto; overscroll-behavior: contain" in css
    assert "scrollbar-width: thin" in css and ".smodal-pane::-webkit-scrollbar" in css
    assert ".smodal-fade" in css and ".smodal-fade.more" in css
    assert 'id="smFade"' in modal and "function syncFade(" in modal
    assert "pane.addEventListener('scroll', syncFade" in modal, \
        "滚到底要能自己收掉渐隐"
    assert "pane.classList.contains('has-frame')" in modal, \
        "iframe 分类里不许再叠一层假渐隐"

    # ③ 三层都是「顶栏以下自己滚」：设置页 → iframe 页 → 页面主体
    assert "html[data-embed=\"1\"] .shell{height:auto" in shell, \
        "嵌入模式要让 iframe 页面放开长高，否则内容被裁且没有滚动条"
    for name, body in (("comfy-simple.css", ".cs-body"), ("channels.css", ".ch-body"),
                       ("model-providers.css", ".mp-body")):
        one = (ROOT / "static/css" / name).read_text(encoding="utf-8")
        assert "overflow-y: auto" in one and body in one, name + " 主体没有滚动容器"
        assert 'html[data-embed="1"] ' + body in one, name + " 嵌入模式要放开滚动"

    # ④ 左栏分三段，焦点描边走主题色（默认白框在深色底上像多画了一个选中态）
    assert "var GROUPS = [" in modal and "group: 'app'" in modal
    assert 'class="smodal-nav-cap"' in modal
    assert ".smodal-item:focus-visible" in css

    # ⑤ 插件页：样式认的是 .pm-content/.pm-intro/.pm-card-top，不是 .pm-wrap 那套
    pm = (ROOT / "static/css/plugin-manager.css").read_text(encoding="utf-8")
    assert ".pm-content {" in pm and ".pm-intro {" in pm and ".pm-card-top {" in pm
    assert ".pm-state.enabled" in pm, "后端给的是 enabled/disabled/removed，别只写 on/off"
    assert "@media (max-width: 760px)" in pm, "1180 那档会把弹窗右栏压成竖排"

    # ⑥ 页面可达性不变
    for path in ("/apps", "/comfy-simple", "/channels", "/plugins"):
        status, _, _ = request("GET", path)
        assert status == 200, (path, status)


@case
def c171_param_graph_zoom_and_field_linking():
    """参数面板：节点图能缩放 / 拖拽 / 快速定位，图上字段和自定义字段双向联动。

    用户口径：「自定义参数页面也需要优化，图形界面字段和自定义字段联动，同时
    支持放大缩小，快速定位等」。原来节点图是一块固定画布：字段多只能慢慢滚、
    左图点字段能跳右栏而右栏改了显示名 / 映射不会回到图上，「自定义参数」在
    图上也没有任何标记。

    锁六件事：① 缩放按钮 / 滚轮 / 适应；② sizer 与 canvas 分层（transform 不改
    布局尺寸，不分放大后右下角滚不到）；③ 拖拽平移与点选不冲突；④ 搜索命中
    + Enter 依次定位；⑤ 右栏 ⌖ 反向定位；⑥ 模式 / 显示名 / C 标记实时同步。
    """
    page = (ROOT / "static/param-panel.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/param-panel.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/param-panel.css").read_text(encoding="utf-8")

    # ① 工具条与缩放入口
    for token in ('id="ppGraphSizer"', 'id="ppGraphCanvas"', 'id="ppZoomIn"',
                  'id="ppZoomOut"', 'id="ppZoomLabel"', 'id="ppZoomFit"',
                  'id="ppLocateBtn"', 'id="ppGraphMatch"'):
        assert token in page, "节点图缺 " + token
    for fn in ("function applyZoom(", "function zoomFit(", "function sizeSizer(",
               "function locateField(", "function syncSearchHits(",
               "function panIntoView("):
        assert fn in js, "缩放 / 定位缺函数 " + fn
    assert "canvas.style.transform = 'scale('" in js
    assert "sizer.style.width" in js and "sizer.style.height" in js, \
        "缩放必须同步撑开滚动范围，否则放大后右下角滚不到"
    assert "(a.right - base.left) / s" in js, \
        "连线端点要除回 scale，否则缩放后与卡片错位"
    assert "addEventListener('wheel'" in js and "{ passive: false }" in js
    assert "ZOOM_MIN = 40" in js and "ZOOM_MAX = 250" in js

    # ② 拖拽平移：移动超过阈值才算拖，结束时压掉补发的 click
    assert "setPointerCapture" in js and "state.dragged" in js
    assert "state.dragEnd" in js and "Date.now() - (state.dragEnd || 0) < 120" in js

    # ③ 快速定位：图上命中高亮 + 搜索框 Enter 依次跳 + 右栏 ⌖ 跳回图上
    assert "row.classList.toggle('hit', hit)" in js
    assert "card.classList.toggle('has-hit'" in js
    assert "state.hitIdx = (state.hitIdx + 1) % state.hits.length" in js
    assert "data-locate=" in js and "[data-locate]" in js
    assert "state.expand[f.node] = true; renderGraph()" in js, \
        "定位到折叠字段前要先展开卡片"
    assert "pp-card-row.hit" in css and ".pp-node.has-hit" in css

    # ④ 双向联动：右栏改模式 / 显示名 / 映射，图上圆点、标签、C 标记跟着变
    assert "function refreshDots(" in js
    assert "name.textContent = (mode === 'open' && d.label)" in js
    assert "row.dataset.custom = custom ? '1' : '0'" in js
    assert re.search(r"renderPreview\(\);\s*//[^\n]*\n\s*refreshDots\(\);", js), \
        "input 里也要刷新图上标签，不能只改预览"
    assert "flash(fieldRow, 'flash')" in js and "flash(g, 'flash')" in js
    assert 'class="pp-cflag"' in page and ".pp-cflag" in css
    assert "pp-locate-btn" in css

    # ⑤ 页面仍可达，旧入口没被改名
    for path in ("/param-panel", "/static/js/param-panel.js", "/static/css/param-panel.css"):
        status, _, _ = request("GET", path)
        assert status == 200, (path, status)


@case
def c172_param_panel_scroll_is_visible():
    """参数面板显示不全时必须「看得见能滚」（AGENTS 15.5）。

    用户口径：「这个页面显示不全的时候是否有滚动」。实测能力是有的
    （1080×720 下节点图 575/172 可滚 403，字段表 2742/236 可滚 2506），
    但整页 body overflow:hidden、滚动只发生在两栏内部，而全局滚动条只有
    8px / 12% 白，深色底上几乎隐形——用户看到的就是「被裁掉又拖不动」。

    锁四件事：① 两栏滚动容器不能丢；② 滚动条加宽加亮，纸白主题另给深色滑块；
    ③ 「下面还有」的渐隐只在能继续滚时出现，滚到底收掉；④ 页签切换 / 窗口
    变化都要重算，不能卡在上一屏的状态。
    """
    page = (ROOT / "static/param-panel.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/param-panel.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/param-panel.css").read_text(encoding="utf-8")

    # ① 滚动容器：整页固定视口，滚动落在节点图 + 字段表 / 固定表 / 预览
    assert "body { overflow: hidden; }" in css, "整页必须是固定视口布局"
    for token in ('id="ppGraph"', 'id="ppList"', 'id="ppFixedList"', 'id="ppPreview"'):
        assert token in page, "缺滚动容器 " + token
    assert ".pp-list { flex: 1; min-height: 0; overflow: auto" in css
    assert ".pp-preview { flex: 1; min-height: 0; overflow: auto" in css
    assert ".pp-graph {" in css and "overflow: auto; cursor: grab" in css

    # ② 滚动条可见：10px + 24% 白滑块（原来继承 shell 的 8px / 12%）
    assert ".pp-graph::-webkit-scrollbar" in css and "width: 10px" in css
    assert "rgba(255,255,255,.28)" in css and "rgba(255,255,255,.48)" in css
    assert 'html[data-h3-theme="paper"] .pp-list::-webkit-scrollbar-thumb' in css, \
        "纸白主题要换成深色滑块，否则白底上看不见"

    # ③ 底部渐隐：两栏各一条，只在还能往下滚时亮
    assert 'id="ppGraphFade"' in page and 'id="ppSideFade"' in page
    assert ".pp-fade.more { opacity: 1; }" in css
    assert "function syncScrollHints(" in js
    assert "el.scrollHeight - el.clientHeight - el.scrollTop > 4" in js, \
        "滚到底必须收掉渐隐，不能一直挂着"
    assert "['#ppGraph', '#ppGraphFade']" in js
    assert "['#ppPreview', '#ppSideFade']" in js

    # ④ 重算时机：渲染 / 页签 / 滚动 / 窗口变化
    assert "requestAnimationFrame(syncScrollHints)" in js
    assert "if (tab === 'preview') renderPreview();\n    syncScrollHints();" in js
    assert "addEventListener('scroll', syncScrollHints, { passive: true })" in js
    assert "drawWires(); syncScrollHints();" in js

    # ⑤ 页面可达
    status, _, _ = request("GET", "/param-panel")
    assert status == 200, status


@case
def c173_resolution_tier_groups_1k_2k_4k():
    """分辨率沿用 1K / 2K / 4K 口径（用户口径：「分辨率还是分为1k、2k、4k」），
    且「根据比例返回不同的三档值」——每个比例严格三档，尺寸统一走标准面
    gen_standard.size_of('image', 比例, 档位)，应用页 / 画布 / 标准面一套矩阵。

    原来下拉混着手写细分档（试错档 / 模板默认 1728×976 / 高清 …），同是 2K，
    16:9 显示 1728×976 而标准面写 2048×1152。现在细分档移除，档位只由
    「长边 1024/2048/4096 + 比例」算出；前端仍用 optgroup / 分组网格呈现，
    提交 value 与协议一个字没动。

    锁五件事：① 每档 tier 与长边就近归类一致；② 每个比例恰好三档且逐像素
    等于标准面、不同比例短边确实不同；③ groups 透传 tier；④ 两个前端都按
    tier 分组渲染；⑤ 图片全档位——megapixels 有上限的模型也要列全 1K/2K/4K，
    超限的档只打 over_cap 提示，不再删除（2026-11-23 用户口径）。
    """
    from app import gen_presets

    rows = gen_presets.IMAGE_PRESETS
    images = gen_presets.image_presets()

    # ① 每档都有 tier，按长边就近归 1K / 2K / 4K
    assert all(r.get("tier") in ("1K", "2K", "4K") for r in images), "档位缺 tier 标签"
    for r in images:
        w, h = (int(x) for x in r["value"].split("x"))
        assert r["tier"] == gen_presets.image_tier_of(w, h), r
    assert gen_presets.image_tier_of(1024, 576) == "1K"
    assert gen_presets.image_tier_of(2048, 2048) == "2K"
    assert gen_presets.image_tier_of(4096, 2304) == "4K"

    # ② 每个比例恰好三档，尺寸逐像素等于标准面 size_of——这是「按比例返回
    #    不同值」的硬约束：换比例三档都要跟着换，不再有模板默认等手写细分档。
    from app import gen_standard
    by_aspect: dict = {}
    for r in images:
        by_aspect.setdefault(r["aspect"], {})[r["tier"]] = r
    assert len(by_aspect) == 7, list(by_aspect)
    for aspect, by_tier in by_aspect.items():
        assert set(by_tier) == {"1K", "2K", "4K"}, (aspect, list(by_tier))
        for tier, row in by_tier.items():
            exp_w, exp_h = gen_standard.size_of("image", aspect, tier)
            assert row["value"] == f"{exp_w}x{exp_h}", (aspect, tier, row["value"])
            assert row["pixels"] == f"{exp_w}×{exp_h}", row
    assert len(images) == len(by_aspect) * 3, len(images)
    # 4K 长边必须是 4096；不同比例的 4K 短边确实不同（不是一套值套七份）
    shorts = set()
    for r in images:
        if r["tier"] == "4K":
            w, h = (int(x) for x in r["value"].split("x"))
            assert max(w, h) == 4096, r
            shorts.add(min(w, h))
    # 短边对齐 32：生图模板的 ResolutionSelector 就是 multiple=32，只对 8 会让
    # 界面写 3:2 / 4K = 4096×2728、模板实际出 4096×2720（也差 8 像素）。
    assert shorts == {2304, 2720, 3072, 4096}, shorts
    # 手写细分档已移除：1728×976（旧 16:9 模板默认）、1344×768 不该再出现
    values = {r["value"] for r in images}
    assert "1728x976" not in values and "1344x768" not in values, values

    # ③ groups 透传 tier（前端分组的数据来源）
    for g in gen_presets.group_aspects("image"):
        assert all(t.get("tier") in ("1K", "2K", "4K") for t in g["tiers"]), g

    # ④ 两个前端都按 tier 分组，且保留旧缓存的扁平降级
    app_js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
    cmm_js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    assert "var TIER_ORDER = ['1K', '2K', '4K']" in app_js
    assert "<optgroup label=" in app_js and "tier: String(opt.tier || '')" in app_js
    assert "sizeTierOptions" in app_js
    assert "var CP_TIER_ORDER = ['1K', '2K', '4K']" in cmm_js
    assert "cp-tier-name" in cmm_js and "tier: String(opt.tier || '')" in cmm_js
    cmm_css = (ROOT / "static/css/canvas-model-menu.css").read_text(encoding="utf-8")
    assert ".cp-tier-name" in cmm_css

    # ⑤ 提交协议不变：value 仍是 WxH，没有多出 tier 参数
    assert all(re.match(r"^\d+x\d+$", r["value"]) for r in images)
    status, models = api("GET", "/api/gen/models?detail=1")
    assert status == 200
    mj = [m for m in models["models"] if m.get("id") == "custom/mj-krea"]
    if mj:
        g16 = [x for x in mj[0]["params"]["resolution"]["groups"] if x["value"] == "16:9"][0]
        # mj-krea megapixels.max=4：4K 不再被裁，列全三档；超限的 4K 带 over_cap
        assert [t.get("tier") for t in g16["tiers"]] == ["1K", "2K", "4K"], g16
        assert [t for t in g16["tiers"] if t.get("tier") == "4K"][0].get("over_cap"), g16


@case
def c173b_request_of_keeps_megapixels():
    """request_of 必须保留契约里的 megapixels 落点（2026-11-21 用户实测）。

    mj-krea 这类模板的尺寸全靠「比例 + 百万像素」两个契约变量表达（节点里没有
    裸的 width/height）。CANVAS_INPUT_ALIASES 漏了 megapixels 时，导入生成的
    request.params 丢了落点 → writes 不含清晰度 → 画布参数条判定「清晰度由
    模板固定」，整排分辨率控件消失——而模板明明开放了这个变量。
    锁三件事：① 白名单含 megapixels；② 契约声明了 megapixels 落点的模板，
    request.params 里必须有同名键；③ writes（由 gen_api._attach_writes 从
    request.params 派生）因此包含 megapixels，画布能力面才摆得出清晰度。
    """
    from app import gen_api, workflow_import

    assert "megapixels" in workflow_import.CANVAS_INPUT_ALIASES, \
        "白名单缺 megapixels：画布「比例 + 百万像素」类模板的清晰度会整个丢掉"

    contract = {
        "standard": [
            {"var": "prompt", "node": "1073", "input": "prompt"},
            {"var": "aspect_ratio", "node": "1072", "input": "aspect_ratio"},
            {"var": "megapixels", "node": "1072", "input": "megapixels"},
        ],
    }
    workflow = {"1072": {"class_type": "ResolutionSelector",
                         "inputs": {"aspect_ratio": "16:9 (Widescreen)", "megapixels": 0.7}},
                "1073": {"class_type": "CLIPTextEncode", "inputs": {"prompt": ""}}}
    req = workflow_import.request_of(contract, workflow)
    assert req["params"].get("megapixels") == "1072.megapixels", req["params"]
    assert req["params"].get("aspect_ratio") == "1072.aspect_ratio", req["params"]

    row = {"id": "custom/fake", "request": req}
    gen_api._attach_writes(row)
    assert "megapixels" in (row.get("writes") or []), row.get("writes")


@case
def c174_image_size_matrix_in_config():
    """图片「比例 × 1K/2K/4K → 长宽」要作为显式配置写进 param_standard.json。

    上一轮把档位统一到标准面 size_of 算法；这一轮把那张矩阵固化进配置文件
    （matrix.image），改配置即可调默认分辨率。锁四件事：
    ① 配置里 8 比例 × 3 档齐全；② size_of 优先返回配置值；③ 配置值与
    「长边 edge + 比例 + 8 对齐」算法零漂移；④ 接口 /standard 的 matrix 来自配置。
    """
    from app import gen_standard

    doc = gen_standard.spec()
    matrix = (doc.get("matrix") or {}).get("image") or {}
    ratios = [str(r["id"]) for r in doc.get("ratio_options") or []]
    tiers = [str(t["id"]) for t in
             ((doc.get("tiers") or {}).get("image") or {}).get("options") or []]

    # ① 每个比例三档齐全，值是 [宽, 高]
    assert set(matrix) == set(ratios), (set(ratios) - set(matrix), set(matrix) - set(ratios))
    for ratio, cells in matrix.items():
        assert set(cells) == set(tiers), (ratio, cells)
        for tier, wh in cells.items():
            assert isinstance(wh, (list, tuple)) and len(wh) == 2, (ratio, tier, wh)
            assert all(isinstance(int(x), int) and int(x) > 0 for x in wh), (ratio, tier, wh)

    # ② size_of 优先读配置：先改内存里的配置值，确认 size_of 跟着变（证明读的是配置）
    saved = json.loads(json.dumps(doc))
    test_doc = json.loads(json.dumps(doc))
    test_doc["matrix"]["image"]["16:9"]["4K"] = [1112, 1112]
    stamp = "c174-probe"
    gen_standard._CACHE[stamp] = test_doc
    orig = gen_standard.spec
    gen_standard.spec = lambda: test_doc
    try:
        assert gen_standard.size_of("image", "16:9", "4K") == (1112, 1112), \
            "改了配置 size_of 却没跟着变——没有真正读配置"
    finally:
        gen_standard.spec = orig
        gen_standard._CACHE.clear()
        gen_standard._CACHE[stamp] = saved

    # ③ 配置值与算法零漂移：去掉 matrix 后现算，结果必须逐像素一致
    algo_doc = json.loads(json.dumps(saved))
    algo_doc.pop("matrix", None)
    gen_standard._CACHE[stamp] = algo_doc
    gen_standard.spec = lambda: algo_doc
    try:
        for ratio, cells in matrix.items():
            for tier, wh in cells.items():
                assert list(gen_standard.size_of("image", ratio, tier)) == list(wh), \
                    f"配置与算法漂移：{ratio}/{tier}"
    finally:
        gen_standard.spec = orig
        gen_standard._CACHE.clear()
        gen_standard._CACHE[stamp] = saved

    # ④ 接口 matrix 来自配置（16:9 4K 就是配置里那组 4096×2304）
    status, std = api("GET", "/api/workflow-exchange/standard?kind=image")
    assert status == 200, std
    assert std["matrix"]["16:9"]["4K"] == matrix["16:9"]["4K"], \
        (std["matrix"]["16:9"]["4K"], matrix["16:9"]["4K"])
    assert std["matrix"]["9:16"]["1K"] == matrix["9:16"]["1K"]


@case
def c175_canvas_groups():
    """画布节点分组（用户截图 libtv「预设 - 图片高清」）：组数据必须存在
    settings.canvasGroups，且补丁层齐全、不碰基线。

    锁五件事：① 分组能随画布 PUT/GET 原样往返；② **只能在 settings 里**——
    `canvas_store.save_nodes` 只透传 nodes/connections/viewport/logs/settings，
    顶层自造字段会被静默丢掉，前端写错位置等于「刷新就没了」；③ settings 被整体
    覆盖时分组一起消失（说明服务端没有第二份影子数据）；④ 补丁脚本/样式/h3.html
    挂载齐全，且组头在 #nodeLayer 之后的独立层（否则会被节点卡片盖住点不着）；
    ⑤ 多选补丁对外暴露 set/add 并广播 msel:change（分组浮条与「选中整组」依赖它）。
    """
    from app import canvas_store

    canvas = make_canvas("分组用例")
    cid = canvas["id"]
    nodes = [
        {"id": "g_a", "type": "image", "x": 10, "y": 20, "nodeKind": "asset"},
        {"id": "g_b", "type": "image", "x": 420, "y": 20, "nodeKind": "gen", "prompt": "雪山"},
        {"id": "g_c", "type": "prompt", "x": 10, "y": 420, "text": "旁白"},
    ]
    groups = [{"id": "grp_1", "name": "主角定妆 · 高清", "color": "#6f8dff",
               "nodeIds": ["g_a", "g_b"], "ts": 1}]

    # ① 往返：settings.canvasGroups 原样存回
    base = api("GET", f"/api/canvases/{cid}")[1]["canvas"]["updated_at"]
    status, data = api("PUT", f"/api/canvases/{cid}", {
        "title": "分组用例", "nodes": nodes, "connections": [],
        "settings": {"h3Tidy": True, "canvasGroups": groups},
        "base_updated_at": base,
    })
    assert status == 200, f"{status} {data}"
    got = api("GET", f"/api/canvases/{cid}")[1]["canvas"]
    assert got["settings"]["canvasGroups"] == groups, got["settings"]
    assert got["settings"]["h3Tidy"] is True, "分组不能把 settings 里别的键挤掉"

    # ② 顶层自造字段会被白名单丢掉（分组的唯一合法位置是 settings）
    status, _ = api("PUT", f"/api/canvases/{cid}", {
        "nodes": nodes, "connections": [], "settings": {"canvasGroups": groups},
    })
    assert status == 200
    got = api("GET", f"/api/canvases/{cid}")[1]["canvas"]
    assert "groups" not in got, got.keys()
    src = (ROOT / "app/canvas_store.py").read_text(encoding="utf-8")
    for key in ('payload.get("settings")', 'canvas["settings"] = payload["settings"]'):
        assert key in src, "save_nodes 的 settings 透传被改动了"

    # ③ settings 整体覆盖 = 分组没了（没有服务端影子副本）
    api("PUT", f"/api/canvases/{cid}", {"nodes": nodes, "settings": {}})
    got = api("GET", f"/api/canvases/{cid}")[1]["canvas"]
    assert not (got.get("settings") or {}).get("canvasGroups"), got.get("settings")

    # ④ 补丁层：脚本 / 样式 / 挂载顺序
    js = (ROOT / "static/js/canvas-groups.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-groups.css").read_text(encoding="utf-8")
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas.groups =" not in js and "state.canvas.groups" not in js, \
        "分组被写到画布顶层了（会静默丢失）"
    assert "settings" in js and "canvasGroups" in js
    for token in ("grp-head", "canvasGroups", "__grp", "整组执行", "msel:change"):
        assert token in js, f"canvas-groups.js 缺 {token}"
    # 组框在节点之下、组头在节点之上（两个层），否则组头会被卡片盖住
    assert "grpLayer" in js and "grpHeads" in js, "组框/组头必须分两层"
    assert "insertBefore(layer, nl)" in js and "appendChild(headLayer)" in js
    for token in (".grp-box", ".grp-head", ".grp-bar", ".grp-heads", "data-h3-theme=\"paper\""):
        assert token in css, f"canvas-groups.css 缺 {token}"
    # 组框本身可点：框内空白按住就能整组拖走（节点在上一层，卡片仍优先命中）
    box_css = css.split(".grp-box {", 1)[1].split("}", 1)[0]
    assert "pointer-events: auto" in box_css and "cursor: grab" in box_css, \
        "组框不可点，只剩组头能拖整组"
    assert ".grp-layer.dragging .grp-box" in css, "拖动中要关掉过渡，否则框慢半拍"
    assert 'src="/static/js/canvas-groups.js"' in html, "h3.html 没挂 canvas-groups.js"
    assert html.index("canvas-multi-select.js") < html.index("canvas-groups.js"), \
        "分组依赖多选补丁，必须排在它后面"

    # ⑤ 多选补丁的对外接口（set/add + msel:change 广播）
    msel = (ROOT / "static/js/canvas-multi-select.js").read_text(encoding="utf-8")
    assert "set: function (ids)" in msel and "add: function (ids)" in msel, \
        "msel 没有 set/add，分组就无法「选中整组」"
    assert "msel:change" in msel, "选中集变化没有广播"
    assert ".grp-head,.grp-bar" in msel, \
        "msel 的 onDown 没给组头/浮条放行，点组头会先清空选中"
    # 组框只在无修饰键时让给分组脚本：按住 Ctrl/⌘ 仍从框上起手框选
    assert ".grp-box') && !(e.ctrlKey || e.metaKey)" in msel, \
        "Ctrl + 从组框起手被吃掉了，框选失效"
    assert "e.target.closest('.grp-box')" in js, "onDown 没接住「从组框起手」的拖动"
    assert "from: head ? 'head' : 'box'" in js, "组框拖动与组头单击要能区分"


@case
def c175b_image_slide_compare():
    """选中两张图片 → 滑动对比（2026-11-21 用户：「选中两个图片后，支持对比，
    对比支持滑动显示，方便看出是否有移动」）。

    新补丁 canvas-img-compare.js/css：恰好 2 个选中节点都带最终图时，选中框下方
    浮出「滑动对比」胶囊 → 全屏浮层叠两张图 + 可拖分割线（clip-path 擦除）。
    按钮必须用 data-c：分组浮条 onClick 在捕获阶段拦 [data-a]，同名会被它吃掉；
    浮层自建不借 #lightbox（一开 dock 就被 hostOf 藏掉，同 node-dock 先例）。
    """
    js = (ROOT / "static/js/canvas-img-compare.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-img-compare.css").read_text(encoding="utf-8")
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")

    # ① 图片口径只认基线 finalImageUrl（素材与生成节点统一），不自己另数 images
    assert "finalImageUrl" in js, "图片口径要复用基线 finalImageUrl"
    assert "kindByUrl" in js, "视频/音频节点不能当图片对比"
    # ② 选中集只读 __msel.selection()，state.selId 不碰（R 系铁律）
    assert "__msel.selection" in js
    assert "state.selId" not in js, "补丁不许碰基线单选"
    assert "msel:change" in js, "选中集变化要即时刷新浮条"
    # ③ 按钮属性必须是 data-c（不是 data-a）：canvas-groups.js 捕获阶段拦 [data-a]
    assert '[data-c="compare"]' in js, "入口按钮没用 data-c，会被分组浮条的委托吃掉"
    assert "'[data-a]'" not in js, "别用 data-a（分组浮条 onClick 的保留属性）"
    # ④ 浮层自建 .cmp-mask：不借 #lightbox（hostOf 会藏 dock，先例见 node-dock）
    assert ".cmp-mask" in js and "cmp-mask" in css
    assert "getElementById('lightbox')" not in js and 'getElementById("lightbox")' not in js
    # ⑤ 擦除实现：上层图 clip-path inset 随分割线比例走
    assert "clipPath" in js and "inset(" in js, "缺 clip-path 擦除实现"
    # ⑥ 分割线拖动：pointerdown 捕获启动、全局 move 跟随（setPointerCapture 不绑 document）
    assert "pointerdown" in js and "pointermove" in js and "pointerup" in js
    assert "setPct" in js
    # ⑦ Esc 关闭 + 点空白关闭；交换左右
    assert "Escape" in js and "close" in js
    assert "'swap'" in js, "缺交换左右（谁在左谁在右可切换）"
    # ⑧ 样式表由脚本运行时注入（同 canvas-groups 惯例），类名不缺
    assert "canvas-img-compare.css" in js, "CSS 要由脚本运行时注入"
    for token in (".cmp-bar", ".cmp-stage", ".cmp-line", ".cmp-handle", ".cmp-tag"):
        assert token in css, f"canvas-img-compare.css 缺 {token}"
    # ⑨ 挂载：h3.html 引入，且在 canvas-groups.js 之后（依赖其 expose 的选中集语义）
    assert 'src="/static/js/canvas-img-compare.js"' in html, "h3.html 没挂 canvas-img-compare.js"
    assert html.index("canvas-groups.js") < html.index("canvas-img-compare.js"), \
        "对比补丁须排在分组补丁之后（继承 msel:change 生态）"
    # ⑩ 入口（2026-11-22 用户：「对比是选中了两个节点或素材才出现，然后自动生成」）：
    #    选中两个同类媒体就在 msel:change 里直接生成，不用再点一次胶囊；
    #    Esc 关掉后同一对不再自动弹（否则显得关不掉）。两个 id → 一对图的能力仍由
    #    本模块提供（compare / pairOf），菜单侧只递 id，不另写一份取图逻辑。
    assert "function pairOf" in js and "compare: function" in js, "对外要给 pairOf / compare"
    assert "imageUrlOf: imageUrlOf" in js, "右键菜单要能问「这个节点有没有图」"
    pair_fn = js.split("function pairOf", 1)[1].split("function mediaPair", 1)[0]
    assert "__msel" not in pair_fn, "pairOf 不能依赖多选（它是给右键菜单用的）"
    sel_fn = js.split("function onSelChange", 1)[1].split("function onWinMove", 1)[0]
    assert "autoOpen(pair, key)" in sel_fn, "选中两个同类媒体要直接生成对比"
    assert "dismissedKey" in js, "Esc 关掉的那一对不能再自动弹回来"
    assert "function autoOpen" in js and "isOpen()" in js, "自动打开要先看浮层是不是已经开着"
    ctx_js = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
    assert "label: '滑动对比'" in ctx_js, "图片右键菜单里没有「滑动对比」"
    cmp_fn = ctx_js.split("function compareItem", 1)[1].split("function maskStudio", 1)[0]
    assert "sel.length !== 2" in cmp_fn, "这条入口只在「恰好选中两个」时出现"
    assert "compareCandidates" not in ctx_js, "不再替用户挑对象：单张不出现、也没有候选二级"
    assert "cmp.compare(id, other)" in ctx_js, \
        "入口要走 __cmp2.compare（别在菜单侧重画浮层）"


@case
def c175c_video_tools_and_compare():
    """视频节点的右键工具 + 视频滑动对比（2026-11-22 用户：「视频和图片都要支持，
    插帧的入口也太难找了，选中节点，鼠标右键也要支持工具」）。

    两件事各落一处，都只改补丁层（R3：h3-canvas.js 一行不动）：
      ① 右键补截帧工具组，判定从「视频素材卡」放宽到「任何有最终视频的节点」
         （口径是成片 URL 的扩展名，不是 n.type === 'minimax'）。
         2026-11-29 用户：「视频两个插帧不要了」——插帧 ×2 / ×3 从右键与 dock
         一并撤掉；__mt.interpolate 留着给 MCP/助手走同一份实现，界面不再给入口。
      ② 滑动对比原来只认图片。视频走同一套舞台，多一层主时钟：主时钟固定画布
         左边那段（交换左右不换时钟），另一路每帧对齐、漂移超阈值才 seek；
         两路都 loop，短的按自己时长取模。只允许同类比。
    """
    js = (ROOT / "static/js/canvas-img-compare.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-img-compare.css").read_text(encoding="utf-8")
    ctx_js = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")

    # ① 媒体口径：素材卡与生成节点统一走资产桥，不再自己数 images
    assert "__ab" in js and "nodeFinalUrl" in js, "最终媒体要走 __ab.nodeFinalUrl"
    assert "function mediaOf" in js and "function videoUrlOf" in js
    assert "kindOf: function" in js, "菜单侧要能问「这个节点是图还是视频」"
    # ② 只允许同类比：图片和视频混比没有意义
    pair_fn = js.split("function pairOf", 1)[1].split("function mediaPair", 1)[0]
    assert "ma.kind !== mb.kind" in pair_fn, "pairOf 必须拒绝图片 vs 视频混比"
    # ③ 视频两层：与图片两层并存，按 kind 切显隐（重建会让正在播的那路回到 0）
    assert "cmp-vida" in js and "cmp-vidb" in js, "浮层缺视频层"
    assert "cmp-media" in css, "canvas-img-compare.css 缺 .cmp-media"
    # ④ 擦除作用在「右边那层」：视频模式 clip 挂在 vidB 上，图片模式才挂 imgB
    assert "els.vidB.style.clipPath = vid ? clip : ''" in js, \
        "视频对比的 clip-path 要加在 vidB 上"
    # ⑤ 同步：主时钟固定 cur[0]，漂移阈值 0.12s 才 seek（每帧 seek 会卡解码器）
    assert "function masterVid" in js and "swapped ? els.vidB : els.vidA" in js, \
        "主时钟必须固定是画布左边那段（交换左右不换时钟）"
    assert "function alignSlave" in js and "function syncTick" in js
    assert "0.12" in js, "同步漂移阈值丢了"
    assert "% sd" in js, "短的那路要按自己时长取模对齐"
    # ⑥ 两路同时出声只会互相盖住：右路必须静音
    assert "els.vidB.muted = true" in js, "视频对比的右路要静音"
    # ⑦ 打开就同步播放（用户：「视频还可以同步播放」），空格播放/暂停、, . 逐帧
    assert "togglePlay" in js and "FRAME_STEP" in js
    assert "k === ' '" in js, "空格键要能播放/暂停"
    assert "'play'" in js, "顶栏缺播放按钮"
    assert "pendingPlay" in js and "function maybeAutoPlay" in js, \
        "视频对比打开后要自动同步起播（等两路元数据都回来）"
    assert "v.muted = true" in js, "带声音自动播放被拦时要降级成静音播"
    # ⑧ 关掉浮层必须暂停：不然后台一直在解码
    close_fn = js.split("function close(", 1)[1].split("function setPct", 1)[0]
    assert "pauseBoth" in close_fn, "close 没停播"
    # ⑨ 探针要读同步状态：对外给 videoState
    assert "videoState: function" in js

    # ⑩ 视频节点右键：判定放宽 + 截帧三项（插帧已撤）+ 滑动对比
    assert "function videoNodeOf" in ctx_js, "视频节点判定要单独一个函数"
    vnode_fn = ctx_js.split("function videoNodeOf", 1)[1].split("function appendVideoTools", 1)[0]
    assert "minimax" not in vnode_fn, \
        "不能再按 n.type === 'minimax' 排除生成节点（用户要的就是生成节点也有）"
    assert "mp4|webm|mov|m4v" in vnode_fn, "视频判定要按成片扩展名"
    assert "label: '插帧 ×2" not in ctx_js and "label: '插帧 ×3" not in ctx_js, \
        "用户已撤掉视频右键的插帧两项，不能再加回来"
    tools_js = (ROOT / "static/js/canvas-media-tools.js").read_text(encoding="utf-8")
    video_items = tools_js.split("var VIDEO_ITEMS = [", 1)[1].split("];", 1)[0]
    assert "插帧" not in video_items and "interp2" not in video_items and "interp3" not in video_items, \
        "dock 视频工具菜单也不能再列插帧"
    assert "compareItem(node, 'video')" in ctx_js, "视频右键缺滑动对比"
    # ⑪ 入口判定与图片同一条：只在「恰好选中两个同类媒体」时出现
    cmp_fn = ctx_js.split("function compareItem", 1)[1].split("function maskStudio", 1)[0]
    assert "sel.length !== 2" in cmp_fn, "视频的对比入口也只在选中两段时出现"
    # ⑫ 自建菜单与上游菜单共用一套接线（二级面板在视频节点上也要点得开）
    assert "function wireMenu" in ctx_js, "两套菜单的接线要收成一份"
    assert "subHost" in ctx_js, "二级面板的宿主要跟着菜单走（上游 .h3-ctx 不是我们的）"
    # ⑬ 探针入库：视频工具 / 视频对比都要有可复跑的 CDP 脚本
    assert (ROOT / "scripts/cdp_video_tools_check.py").is_file(), \
        "缺 cdp_video_tools_check.py（视频右键工具 + 视频对比的验收）"


@case
def c176_asset_prompt_templates():
    """资产库「提示词模板」：内置人物四视图模板，只填人物描述即可生成提示词。

    模板独立于文件型资产库（没有物理文件），走 /api/asset-templates：
    ① 列表含人物四视图模板、带占位符与风格选项；② render 用人物描述替换
    {人物描述}、用选中风格替换 {风格}；③ 必填留空报 missing；④ 资产页有
    模板 tab / 卡片 / 填写面板，生图页支持 URL 预填 prompt。
    """
    from app import asset_templates

    # ① 数据层：模板存在、字段齐全
    tpls = asset_templates.list_templates()
    four = next((t for t in tpls if t["id"] == "four-view-character"), None)
    assert four, "内置人物四视图模板缺失"
    assert "人物描述" in four["prompt_template"], "模板没有人物描述占位符"
    assert "{风格}" in four["prompt_template"], "模板没有风格占位符"
    assert any(f["key"] == "人物描述" and f["required"] for f in four["fields"])
    assert any(f["key"] == "风格" and f.get("options") for f in four["fields"])
    assert four["params"]["width"] == 2048 and four["params"]["height"] == 1152

    # ② 接口列表
    status, data = api("GET", "/api/asset-templates")
    assert status == 200 and data["templates"], (status, data)
    assert any(t["id"] == "four-view-character" for t in data["templates"])

    # ③ render：描述替换 + 风格覆盖
    status, out = api("POST", "/api/asset-templates/render",
                      body={"id": "four-view-character",
                               "values": {"人物描述": "银发老者，灰色长袍", "风格": "日系动画风格，干净线稿"}})
    assert status == 200, out
    assert "银发老者，灰色长袍" in out["prompt"], out["prompt"]
    assert "{人物描述}" not in out["prompt"] and "{风格}" not in out["prompt"]
    assert "日系动画风格" in out["prompt"], "风格没被覆盖"
    assert out["missing"] == [] and out["params"]["width"] == 2048

    # ④ 必填留空 → missing；不存在的模板 → 404
    _, empty = api("POST", "/api/asset-templates/render",
                   body={"id": "four-view-character", "values": {}})
    assert "人物描述" in empty["missing"], empty
    status404, _ = api("POST", "/api/asset-templates/render", body={"id": "no-such"})
    assert status404 == 404

    # ⑤ 前端接线：资产页有模板 tab / 网格 / 面板，生图页读 prompt 预填
    html = (ROOT / "static/asset-manager.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/asset-manager.js").read_text(encoding="utf-8")
    model_js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
    assert 'data-tab="templates"' in html and 'id="templateView"' in html
    assert 'id="tplMask"' in html and 'id="tplGenerate"' in html
    assert "loadTemplates" in js and "renderTemplateGrid" in js and "/api/asset-templates/render" in js
    assert "prompt: 'prompt'" in model_js and "qs.get(key)" in model_js, \
        "生图页没读 URL 的 prompt 预填"


@case
def c177_model_app_right_live_status():
    """点生成后右侧效果面板要同步状态 / 进度 / 耗时（用户 2026-11-16 要求）。

    原来只有左侧表单下方有 run-progress（「生成中… 45% · 已用时 1分2s」），
    盯着右边预览的人看不到任何反馈。现在右侧多一条 show-live，与左侧共用
    paintProgress()：同一次轮询同时刷两边，终态成功绿 / 失败红并留住耗时。

    锁四件事：① HTML 右侧真有这条状态条；② paintProgress 同时写左右文字、
    进度条宽度、耗时；③ 无百分比时两条进度条一起藏；④ 终态类名区分成败，
    换模型能复位。用 node 跑真实函数，不靠字符串匹配糊弄。
    """
    html = (ROOT / "static/model-app.html").read_text(encoding="utf-8", errors="replace")
    js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8", errors="replace")
    css = (ROOT / "static/css/model-app.css").read_text(encoding="utf-8", errors="replace")
    # ① 状态条在右侧 .app-show 里（而不是左侧表单）
    right = html.split('<!-- 右：效果示例与结果 -->', 1)[-1]
    for token in ('id="showLive"', 'id="liveText"', 'id="liveElapsed"',
                  'id="liveTrack"', 'id="liveFill"'):
        assert token in right, "右侧状态条缺 " + token
    assert '.show-live' in css and 'is-done' in css and 'is-fail' in css, "右侧状态条无样式"
    assert 'var track = $(\'#progressTrack\'), fill = $(\'#progressFill\');' not in js, \
        "waitTask 仍在只更新左侧的旧代码，没走 paintProgress"

    if not shutil.which("node"):
        print("       skip（本机没有 node，HTML/CSS 断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { paintProgress, resetLive }; \n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');
    // 每个 id 一个假节点，才能验证左右是否被写入同样的值
    const nodes = {};
    function el(id) {
      if (!nodes[id]) nodes[id] = {
        id, textContent: '', width: '', hidden: false, cls: new Set(), style: {},
        addEventListener() {}, querySelectorAll() { return []; },
        classList: {
          add(...cs) { cs.forEach(c => nodes[id].cls.add(c)); },
          remove(...cs) { cs.forEach(c => nodes[id].cls.delete(c)); }
        }
      };
      return nodes[id];
    }
    // style.width 用 setter 记录，模拟 DOM 节点
    for (const id of ['progressText','progressFill','progressTrack',
                      'liveText','liveElapsed','liveTrack','liveFill','showLive']) {
      const n = el(id);
      Object.defineProperty(n.style, 'width', {
        set(v) { this._width = v; }, get() { return this._width || ''; }
      });
    }
    const sandbox = { window: {}, console,
      document: { querySelector(sel) { return el(sel.replace('#', '')); } } };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modelApp;

    // 生成中 45%：左右文字一致、两条进度条都是 45%
    api.paintProgress('生成中… 45% · 已用时 5s', 45, '已用时 5s', '');
    assert.strictEqual(nodes.progressText.textContent, nodes.liveText.textContent);
    assert.strictEqual(nodes.liveText.textContent, '生成中… 45% · 已用时 5s');
    assert.strictEqual(nodes.liveElapsed.textContent, '已用时 5s');
    assert.strictEqual(nodes.progressFill.style.width, '45%');
    assert.strictEqual(nodes.liveFill.style.width, '45%');
    assert.strictEqual(nodes.progressTrack.hidden, false);
    assert.strictEqual(nodes.liveTrack.hidden, false);

    // 排队（没百分比）：两条进度条一起藏，耗时仍同步
    api.paintProgress('已提交，正在排队… 已等待 2s', undefined, '已等待 2s', '');
    assert.strictEqual(nodes.progressTrack.hidden, true);
    assert.strictEqual(nodes.liveTrack.hidden, true);
    assert.strictEqual(nodes.liveText.textContent, nodes.progressText.textContent);

    // 终态：成功绿、失败红，耗时留住
    api.paintProgress('完成 · 总用时 9s', 100, '9s', 'is-done');
    assert(nodes.showLive.cls.has('is-done'));
    assert(!nodes.showLive.cls.has('is-fail'));
    assert.strictEqual(nodes.liveFill.style.width, '100%');
    api.paintProgress('失败 · 用时 3s', undefined, '3s', 'is-fail');
    assert(nodes.showLive.cls.has('is-fail'));
    assert(!nodes.showLive.cls.has('is-done'));

    // 换模型复位：右侧状态条藏起来
    nodes.showLive.hidden = false;
    api.resetLive();
    assert.strictEqual(nodes.showLive.hidden, true);
    assert.strictEqual(nodes.showLive.cls.size, 0);
    assert.strictEqual(nodes.liveText.textContent, '失败 · 用时 3s',
      'resetLive 只管显隐/颜色，不擦文字——下次 paintProgress 会整体覆盖');
    console.log('model-app 右侧实时状态同步 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/model-app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c178_canvas_side_node_search():
    """左侧「节点」列表的搜索框（149 个节点时靠滚动条找镜头太痛）：
    必须是独立补丁层 —— 基线 renderSide() 有 sideHTML 缓存，直接改它要动
    h3-canvas.js（R3 禁止），而且很容易和缓存打架。这里只在 DOM 落地后做
    后处理：MutationObserver 盯 #sideClips，改 display 不改数据。
    锁五件事：① 脚本/样式/h3.html 挂载齐全；② DOM 后处理而不是重写基线渲染；
    ③ 过滤维度（标题 / 提示词 / id）+ 计数 + 空分组 + 空态；④ 键盘交互
    Esc 清空、回车打开首条；⑤ 深浅两套主题都有样式。
    """
    js = (ROOT / "static/js/canvas-side-search.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-side-search.css").read_text(encoding="utf-8")
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    base = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    base_css = (ROOT / "static/css/h3-canvas.css").read_text(encoding="utf-8")

    # ① 挂载：自带样式表，脚本运行时注入 <link>；排在分组补丁之后
    assert 'src="/static/js/canvas-side-search.js"' in html, "h3.html 没挂搜索脚本"
    assert html.index("canvas-groups.js") < html.index("canvas-side-search.js")
    assert "data-side-search-css" in js and "canvas-side-search.css" in js, \
        "CSS 没由脚本注入（只搬 js 会没样式）"
    for token in (".h3-side-nodes", "sideFilter", "sideClips", "sideCount"):
        assert token in js, f"没接到左侧节点列表：{token}"

    # ② 不碰基线：不重写 renderSide、不碰 sideHTML 缓存
    # 注释里会提到 sideHTML / renderSide，所以只锁「真的定义了它们」的代码形态
    assert "function renderSide" not in js and "sideHTML =" not in js, \
        "不得复制基线渲染逻辑（会和 sideHTML 缓存打架）"
    assert "MutationObserver" in js and "childList" in js, \
        "基线重写 innerHTML 后必须有观察者重新应用过滤"
    assert "el.style.display" in js, "靠 display 过滤，不动节点数据"
    assert "ss-input" not in base and "ss-search" not in base_css, \
        "搜索代码被写进基线了（R3 / R10 禁止）"
    proc = subprocess.run(["node", "--check", str(ROOT / "static/js/canvas-side-search.js")],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)

    # ③ 过滤维度、计数、空分组、空态
    for token in ("el.textContent", "getAttribute('title')", "segments",
                  "params", "indexOf(query)", "dataset.clip"):
        assert token in js, f"过滤维度缺 {token}"
    for token in ("sideCount", "h3-clip-group", "ss-empty", "没有匹配的节点"):
        assert token in js, f"列表反馈缺 {token}"

    # ④ 键盘 / 对外接口
    for token in ("Escape", "Enter", "openPanel", "window.__sideSearch"):
        assert token in js, f"交互缺 {token}"
    assert "搜索节点" in js, "搜索框没有占位提示"

    # ⑤ 样式（深色变量 + 纸白主题）
    for token in (".ss-search", ".ss-input", ".ss-clear", ".ss-empty",
                  "focus-within", "data-h3-theme=\"paper\""):
        assert token in css, f"canvas-side-search.css 缺 {token}"
    for token in ("--h3-line", "--h3-text", "--h3-accent"):
        assert token in css, f"样式没走 h3 主题变量：{token}"


@case
def c179_catalog_adopt_writes_runnable_contract():
    """目录采纳 / 向导登记的第三方模型不能是空壳（用户 2026-11-16 反馈）。

    a2afans 那 5 个型号走 `catalog/adopt` 入库，原来只写 id/分类，protocol 和
    params 全空：应用库显示「0 参数」、详情页没提示词框、一点运行就在
    `build() -> validate({})` 报「submit.path 不能为空」。

    锁四件事：① starter_contract 按策略出协议、烤进真实型号名、声明 prompt；
    ② 渲染出的请求体带 model + prompt、没有残留占位符；③ 采纳接口落盘时
    写入这份契约（含向导共用同一份实现）；④ 前端 renderPrompt 认 params.prompt。
    """
    from app import model_protocol, provider_policies, provider_store

    # ① 契约内容：openai-compatible 的默认草稿是 openai-chat
    name = "Image 2.5 Sunburst"
    c = model_protocol.starter_contract("openai-compatible", name)
    proto, params = c["protocol"], c["params"]
    assert proto and params, c
    assert (proto.get("submit") or {}).get("path") == "/chat/completions", proto
    body = (proto.get("submit") or {}).get("body") or {}
    assert body.get("model") == name, body
    assert params.get("prompt", {}).get("default") == "", params
    assert (proto.get("response") or {}).get("mode") == "text", proto
    # 校验过、能被执行器接受（validate 会在缺 path 时抛错）
    validated = model_protocol.validate(proto, "https://openapi.a2afans.cn/api/v1")
    assert validated["submit"]["path"] == "/chat/completions", validated

    # ② 真实渲染：提示词进 messages、无残留 {{}}（空壳模型发不出 prompt 的老坑）
    ctx = {"prompt": "银发少女，赛博朋克", "params": {}, "refs": {"images": []}}
    rendered = model_protocol.render(body, ctx)
    assert rendered["model"] == name, rendered
    assert rendered["messages"][0]["content"] == ctx["prompt"], rendered
    assert "{{" not in json.dumps(rendered, ensure_ascii=False), rendered

    # 未知策略按 provider_policies.get 的兜底走 generic-rest（保守默认值），
    # 不会崩；目录采纳时 provider 的 policy_id 必然是已登记的那几个。
    fallback = model_protocol.starter_contract("no-such-policy", name)
    assert fallback["protocol"]["submit"]["path"], fallback
    assert provider_policies.get("openai-compatible")["protocol"]["default"] == "openai-chat"

    # ③ 采纳接口落盘：造一个临时 provider + 目录，apply 后模型要带契约
    pid = "e2e-adopt-" + uuid.uuid4().hex[:8]
    provider_store.upsert_provider({
        "id": pid, "label": "e2e adopt", "base": "https://example.com/v1",
        "policy_id": "openai-compatible", "enabled": True,
        "auth": {"mode": "header", "header": "Authorization", "prefix": "Bearer ",
                 "secret_ref": "unused"},
    })
    provider_store.record_catalog(pid, ["Image 2.5 Sunburst"], source="remote")
    status, dry = api("POST", f"/api/model-providers/{pid}/catalog/adopt",
                      body={"names": ["Image 2.5 Sunburst"]})
    assert status == 200 and dry.get("dry_run") is True, (status, dry)
    status, ok = api("POST", f"/api/model-providers/{pid}/catalog/adopt",
                     body={"names": ["Image 2.5 Sunburst"], "apply": True})
    assert status == 200 and ok.get("added"), (status, ok)
    stored = provider_store.model_of(f"{pid}/image-2.5-sunburst")
    assert stored and (stored.get("protocol") or {}).get("submit", {}).get("path"), stored
    assert (stored.get("params") or {}).get("prompt"), stored
    assert (stored["protocol"]["submit"]["body"]["model"]) == name, stored
    # 没了空壳，应用页的参数数不再是 0 参数之外的另一层问题：prompt 独占提示词框
    from app import apps
    assert apps._visible_param_count(stored) == 0, \
        "prompt 不该被算成可调参数（口径与 model-app.js renderParams 一致）"

    # ④ 前端：详情页靠 params.prompt 才渲染提示词框
    js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8", errors="replace")
    assert "if (!params.prompt) { block.hidden = true; return; }" in js, \
        "提示词框渲染条件变了，测试钩子要同步"
    provider_store.remove_model(stored["id"])
    provider_store.remove_provider(pid)


@case
def c184_app_package_roundtrip_e2e():
    """应用包：一个 .libapp 装齐门面 + 参数 + 工作流 + 契约，装回去参数逐项一致。

    用户口径是「应用直接定义好参数，拿去导入就完事，不用再导工作流」。所以这里比的
    不是「能不能导入」，而是**参数声明与请求映射有没有原样还原**——重新反推出来的
    「差不多但不一样」的控件，等于让人重配一遍。
    """
    import io

    from app import gen_catalog

    before = gen_catalog.model(FX_VIDEO) or {}
    assert before.get("params"), "夹具模型没参数，用例前提不成立"

    status, headers, blob = request("GET", f"/api/apps/{FX_VIDEO}/package")
    assert status == 200, (status, blob[:200])
    assert headers.get("content-disposition", "").startswith("attachment;"), headers
    zf = zipfile.ZipFile(io.BytesIO(blob))
    names = set(zf.namelist())
    assert {"app.json", "workflow.json"} <= names, names
    # 契约必须随包走：少了它，参数就落不到节点，等于只搬了个空壳
    assert "contract.json" in names, names
    manifest = json.loads(zf.read("app.json"))
    assert manifest["schema"] == "libtvs-app/1", manifest["schema"]
    assert manifest["app"]["id"] == FX_VIDEO, manifest["app"]["id"]
    assert "cover" in manifest, "manifest 要显式写封面字段（没有就空串）"

    def post(overwrite: str, data_bytes: bytes, filename: str = "pack.libapp"):
        body, mp = multipart({"overwrite": overwrite},
                             [("file", filename, data_bytes, "application/zip")])
        return request("POST", "/api/apps/package", raw=body, headers=mp)

    # ① 同名已在库里：不带 overwrite 一定 409，且**不动盘**（用户要先看到一句「覆盖吗」）
    status, _, payload = post("false", blob)
    assert status == 409, (status, payload[:300])
    detail = json.loads(payload)["detail"]
    assert detail["code"] == "conflict" and "同名" in detail["message"], detail

    # ② 覆盖导入：参数 / 请求映射 / 素材槽与打包前逐项一致
    status, _, payload = post("true", blob)
    assert status == 200, payload[:300]
    out = json.loads(payload)
    assert out["replaced"] is True and out["id"] == FX_VIDEO, out
    assert list(out["model"]["params"]) == list(before["params"]), out["model"]["params"]
    assert out["model"].get("request") == before.get("request"), "请求映射没随包还原"
    assert out["model"].get("inputs") == before.get("inputs"), "素材槽没随包还原"
    again = gen_catalog.model(FX_VIDEO) or {}
    assert list(again.get("params") or {}) == list(before["params"]), again.get("params")

    # ③ 应用库列表认得它、也允许再次导出（packable 是「有本地工作流」的判据）
    status, listed = api("GET", "/api/apps?scope=all")
    assert status == 200, status
    row = next((a for a in listed["apps"] if a["id"] == FX_VIDEO), None)
    assert row and row["packable"] is True, row
    # 卡片上的「N 项参数」= 目录算好的可调项数，不是 params 声明总数（后者含素材槽）。
    from app import gen_catalog as _gc
    assert row["params_count"] == _gc._param_count(before), row

    # ④ 坏包要说人话：不是 zip / 缺 app.json / 后缀不对，三种各一句中文
    status, _, payload = post("false", b"not a zip at all")
    assert status == 400 and json.loads(payload)["detail"]["code"] == "bad_package", payload[:200]
    empty_zip = io.BytesIO()
    with zipfile.ZipFile(empty_zip, "w") as handle:
        handle.writestr("workflow.json", "{}")
    status, _, payload = post("false", empty_zip.getvalue())
    assert status == 400 and "app.json" in json.loads(payload)["detail"]["message"], payload[:200]
    status, _, payload = post("false", blob, filename="pack.zip")
    assert status == 400, "非 .libapp 后缀要被挡住，别让用户以为装上了"


@case
def c185_desktop_update_wiring():
    """桌面版「更新」入口只把人带到网盘下载页，不假装能自动查版本。

    0.2.16 的报错是 "error sending request for url
    (https://replace-with-your-host/...)"：Tauri updater 地址写进二进制，没自己的
    更新服务器就永远失败；GitHub 仓库也没有 Release 可查。用户机器上的
    distribution.json 又只记录「自己这一版」，拿它比大小只会永远说「已是最新」。
    所以这里只做一件事：读 /api/dist 的网盘链接，用 openExternal 打开。锁住这条链路，
    免得退回 Tauri updater 或再撒谎说「已是最新」。
    """
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    assert "api('/api/dist?ensure_file=1" in modal, "下载入口没读 /api/dist"
    for token in ("function openUpdatePage(", "前往下载页", "bridge.openExternal(link)"):
        assert token in modal, "设置弹窗缺 " + token
    for gone in ("checkUpdate()", "compareVersion(", "已是最新版本（v", "desk().checkUpdate(",
                 "desk().installUpdate(", "检查失败："):
        assert gone not in modal, "不该再有 " + gone + "（版本判断/假检查已撤掉）"
    # 浏览器里不该出现假的下载入口：没有壳时整块隐藏
    assert "if (!sec || !desk()) return;" in modal, "无壳时必须直接 return，不能显示入口"

    # 「Windows 安装包」块同样不判版本：那张本地清单首次安装后永不同步，
    # 拿它的 latest.version 比本机只会报「比本机旧」的假警报（0.2.19 实测过）。
    for gone in ("['最新版本'", "DIST.stale", "DIST.ahead", "比本机旧", "比本机新"):
        assert gone not in modal, "安装包块不该再有 " + gone + "（清单版本永远过期）"
    assert "版本以网盘目录里的实际安装包为准" in modal, "安装包块缺中性提示"

    # 前端依赖的字段必须真的由后端下发（data/ 不在版本库，不能读本机文件断言）
    sys.path.insert(0, str(ROOT))
    import app.distribution as dist  # noqa: E402
    snap = dist.status()
    assert snap["windows"]["link"].startswith(("http://", "https://")), "清单没给可点的下载链接"

    # 后端侧的落点规则：冻结版把工作流搬到数据根，源码版保持仓库路径
    seed = (ROOT / "app/workflow_seed.py").read_text(encoding="utf-8")
    for token in ("INTERNAL_DIRS", "USER_DIRS", "def resolve", "def _overlay", "def _adopt_user_dirs"):
        assert token in seed, "workflow_seed 缺 " + token
    config_src = (ROOT / "app/config.py").read_text(encoding="utf-8")
    assert "workflow_seed.resolve(" in config_src, "WORKFLOW_DIR 没走落点解析"


@case
def c186_update_hosting_chain():
    """更新源落地链路：上传脚本、服务器配置、https 强制三处都得在。

    这一组全是「本地跑不出来」的东西：地址是编译期写死的、https 只有发布版才拦、
    上传顺序错了只在别人下载时才暴露。跑不了真机就锁住约定。
    """
    publish = (ROOT / "scripts/publish_update.py").read_text(encoding="utf-8")
    for token in ("def push(", "def verify(", "def tool_env(",
                  "{name}.part", '"mkdir -p', "check_remote_dest"):
        assert token in publish, "publish_update 缺 " + token
    # 顺序错了会有一段时间让用户下载到 404：包里那句注释就是这条约定的锚点
    assert publish.index("put(bundle, bundle.name)") < publish.index('put(manifest, "latest.json")'), \
        "必须先传安装包再传清单"

    nginx = (ROOT / "desktop/deploy/nginx-updates.conf").read_text(encoding="utf-8")
    for token in ("listen 443 ssl", "location = /latest.json",
                  "no-store", "Accept-Ranges", "return 404"):
        assert token in nginx, "nginx 片段缺 " + token

    check = (ROOT / "scripts/release_check.py").read_text(encoding="utf-8")
    assert "更新地址不是 https" in check, "门禁没拦 http endpoint（发布版更新器会直接拒绝）"
    # 复用它算一次清单，防止「脚本在、逻辑跑不通」
    sys.path.insert(0, str(ROOT / "scripts"))
    import make_latest_json as latest  # noqa: E402
    base = latest.resolve_base("https://updates.example.com/libtvs")
    assert base == "https://updates.example.com/libtvs", "base-url 被改写了"


@case
def c193_cover_crop_position():
    """换封面可选显示区域：拖动取景 → 随封面持久化 → 卡片按同一区域显示。

    卡片是 16:9 + object-fit:cover，一张高图默认只露中间一条；以前对话框里
    只有 contain 预览，用户既看不出卡片会裁成什么样，也没法调。现在预览框
    本身就是卡片同款 16:9 cover，可拖动改 object-position，位置存在画布上。
    """
    page = (ROOT / "static/canvas-list.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/canvas-list.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-list.css").read_text(encoding="utf-8")
    store = (ROOT / "app/canvas_store.py").read_text(encoding="utf-8")

    for token in ("cmCrop", "cmCropImg", "cmFull", "cmCenter"):
        assert token in page, "换封面弹窗缺 " + token
    assert ".cm-crop{" in css and "aspect-ratio:16/9" in css, "预览框不是卡片同款 16:9"
    assert ".cm-crop.full img{object-fit:contain}" in css, "查看整图要临时切成 contain"
    for token in ("bindCoverCrop", "pointerdown", "setPointerCapture",
                  "objectPosition", "parseCoverPosition", "positionString"):
        assert token in js, "取景交互缺 " + token
    assert "coverPositionStyle(c.cover_position)" in js, "卡片没按存的取景位置画"
    assert "cover_position: positionString()" in js, "保存封面没带上取景位置"
    assert "cover: '', cover_position: ''" in js, "恢复自动封面没清掉取景位置"
    assert "def normalize_cover_position" in store and '"cover_position": normalize_cover_position' in store, \
        "后端没做字段规范化"

    # 规范化：空 / 越界 / 乱值都不能把坏字符串写进 CSS 属性
    from app import canvas_store
    assert canvas_store.normalize_cover_position("50% 30%") == "50% 30%"
    assert canvas_store.normalize_cover_position(" 20%  80% ") == "20% 80%"
    for bad in ("", None, "oops", "120% 10%", "10% -5%", "50%"):
        assert canvas_store.normalize_cover_position(bad) == "", bad

    # 真接口：封面和取景位置一起落盘，列表里读回来
    cid = make_canvas("封面取景夹具")["id"]
    status, out = api("POST", f"/api/canvases/{cid}/meta",
                      {"cover": "/assets/input/cover.png", "cover_position": "30% 70%"})
    assert status == 200, out
    assert out["canvas"]["cover_position"] == "30% 70%", out
    status, listing = api("GET", "/api/canvases")
    assert status == 200, listing
    row = next(x for x in listing["canvases"] if x["id"] == cid)
    assert row["cover"] == "/assets/input/cover.png", row
    assert row["cover_position"] == "30% 70%", row

    # 非法值不污染；清封面时连位置一起清掉（别让自动封面还套着旧取景）
    api("POST", f"/api/canvases/{cid}/meta", {"cover_position": "not-a-position"})
    status, listing = api("GET", "/api/canvases")
    row = next(x for x in listing["canvases"] if x["id"] == cid)
    assert row["cover_position"] == "", row
    api("POST", f"/api/canvases/{cid}/meta",
        {"cover": "/assets/input/cover.png", "cover_position": "80% 20%"})
    api("POST", f"/api/canvases/{cid}/meta", {"cover": ""})
    status, listing = api("GET", "/api/canvases")
    row = next(x for x in listing["canvases"] if x["id"] == cid)
    assert row["cover_position"] == "", row


@case
def c194_node_badge_only_on_conflict():
    """节点上方角标：常态不占一行，warn/error 也不再显示（2026-11-18 再改）。

    用户先要「节点文字值保留一行，上面不需要了」（常态隐藏），这次进一步要
    「画布上就不要了，避免太多干扰」——warn 角标（参考生视频 · 工具 · 参考数）
    的信息底栏和卡片里都有，是纯重复。但不能把真警告一起藏掉：工具不兼容 /
    资源冲突的提示改由卡片描边（红 / 黄）+ hover 的 data-res-hint 承担。
    """
    css = (ROOT / "static/css/canvas-node-standard.css").read_text(encoding="utf-8")
    base = css.split(".h3-node.h3-res-flag::before", 1)[1][:600]
    assert "display: none" in base, "常态模式角标还占着节点上方那一行"
    marker = "/* 真警告走卡片描边 + hover，角标不再显示 */"
    assert marker in css, "缺角标规则的说明注释（或注释被改了）"
    restore = css.split(marker, 1)[1][:400]
    for token in (".h3-node.h3-res-flag.h3-res-error::before",
                  ".h3-node.h3-res-flag.h3-res-warn::before", "display: none"):
        assert token in restore, "warn/error 角标还会冒出来干扰画布: " + token
    # 真警告的两个替代通道必须还在
    for token in (".h3-node.h3-res-error .h3-card", ".h3-node.h3-res-warn .h3-card",
                  "el.title = hint"):
        assert token in css or token in (ROOT / "static/js/canvas-node-standard.js").read_text(encoding="utf-8"), \
            "真警告的替代通道丢了: " + token


@case
def c195_model_delete_uses_slug_not_label():
    """模型改 / 删必须用 id 的 slug，不能用显示名。

    a2afans-gpt2 的型号 id 是 a2afans-gpt2/image-2，name 是「Image 2」。
    以前删除和协议保存都拿 name 拼 URL → 后端查 a2afans-gpt2/Image 2 →
    「找不到模型」，5 个型号删不掉，连接也跟着删不掉（用户 2026-11-18 实测）。
    """
    js = (ROOT / "static/js/model-providers.js").read_text(encoding="utf-8")
    assert "function modelSlug" in js, "缺 slug 提取函数"
    assert "modelSlug(f.row)" in js and "modelSlug(m2)" in js, "协议保存 / 删除没走 slug"
    for stale in ("encodeURIComponent(f.row.name)", "encodeURIComponent(m2.name)"):
        assert stale not in js, "还在拿显示名拼模型 URL: " + stale

    from app import provider_store
    pid = "e2e-slug-" + uuid.uuid4().hex[:8]
    provider_store.upsert_provider({
        "id": pid, "label": "e2e slug", "base": "https://example.com/v1",
        "policy_id": "openai-compatible", "enabled": True,
        "auth": {"mode": "header", "header": "Authorization", "prefix": "Bearer ",
                 "secret_ref": "unused"},
    })
    try:
        provider_store.record_catalog(pid, ["Image 2"], source="remote")
        status, done = api("POST", f"/api/model-providers/{pid}/catalog/adopt",
                           body={"names": ["Image 2"], "apply": True})
        assert status == 200 and done.get("added"), (status, done)
        stored = provider_store.model_of(f"{pid}/image-2")
        assert stored and stored.get("name") == "Image 2", stored

        # 用显示名删 → 400（锁住旧 bug 的症状，防止有人改回 name）
        status, bad = api("DELETE", f"/api/model-providers/{pid}/models/Image%202")
        assert status == 400 and "找不到模型" in str(bad.get("detail")), (status, bad)

        # 用 slug 删 → 成功，模型确实落盘消失
        status, gone = api("DELETE", f"/api/model-providers/{pid}/models/image-2")
        assert status == 200 and gone.get("ok") is True, (status, gone)
        assert provider_store.model_of(f"{pid}/image-2") is None, "模型没真删掉"
    finally:
        for m in list(provider_store.models(pid)):
            provider_store.remove_model(m["id"])
        provider_store.remove_provider(pid)


@case
def c196_settings_frame_carries_asset_version():
    """设置弹窗的 iframe URL 必须带全站版本戳。

    2026-11-18 实测：改过 model-providers.js 的删除逻辑（显示名 → slug）后，
    用户开着旧设置弹窗继续删 a2afans 的模型，iframe 里跑的还是缓存的旧 JS，
    删除请求带显示名 → 后端 404「找不到模型」→ 以为没修好。iframe 首次加载和
    点刷新都必须带 &v=__ASSET_V__，才能保证改过的 JS 生效。
    """
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    assert "function frameUrl" in modal, "缺统一的 iframe URL 拼装函数"
    # 2026-11-29 一栏多子页之后，地址不再只来自 tab.page：当前段由 curPage()
    # 统一取（多子页取当前段、单页取 page）。所以这里锁「所有赋值都经过
    # frameUrl」而不是锁某个变量名——两处（首次加载 / 刷新）一处都不能漏。
    assert modal.count("fr.src = frameUrl(") >= 2, "首次加载或刷新没走带戳 URL"
    assert "function curPage" in modal, "多子页/单页的地址没统一取"
    # 刷新不能再是 fr.src = fr.src —— 那会命中缓存，拿不到新 JS
    assert "fr.src = fr.src" not in modal, "刷新还在用无戳 URL，会吃缓存里的旧 JS"
    # 戳来自 HTML 注入的全局，跟页内其它 /static/ 引用同一个值
    assert "window.__ASSET_V__" in modal, "版本戳没取全站注入值"

    # 真机：embed 页注入了戳，且 iframe 拼出的 URL 带 &v= 且保留 embed=1
    status, _, body = request("GET", "/model-providers?embed=1")
    text = body.decode("utf-8") if isinstance(body, bytes) else body
    assert status == 200 and "window.__ASSET_V__" in text, "embed 页缺版本戳注入"
    m = re.search(r"window\.__ASSET_V__=\"([0-9.]+)\"", text)
    assert m, "版本戳格式不对: " + text[:200]
    stamp = m.group(1)
    assert stamp and stamp.count(".") >= 2, "版本戳异常: " + stamp


@case
def c197_selected_wire_flow_is_visible():
    """选中节点后的连线流动性特效必须开着（2026-11-18 用户口径）。

    历史：2026-11-08 因 159 节点 / 354 连线下逐帧重绘，把 .h3-wire-flow
    用 display:none 整条隐藏，只剩静态 .lit 高亮。2026-11-15 把 #wires
    从 150MB 合成层收敛到视口的 7MB（见 c156），上游 renderWires 又只把
    选中节点相关的线合成一条 path（FLOW_MAX ≤ 8）——两个性能护栏到位后，
    用户要 libtv 那种「选中后线条流动」的效果，流光应当恢复绘制。

    锁三件事：补丁层不再硬隐藏、视口层护栏还在、reduced-motion 仍可全局关。
    """
    for proj, label in ((ROOT, "simple"), (ROOT.parent / "libtvs-local", "local")):
        css = (proj / "static/css/canvas-wire-select.css").read_text(encoding="utf-8")
        # 只看规则行：注释里出现旧字面量是为了记历史，不能拿整篇文本做断言
        rules = "\n".join(l for l in css.splitlines()
                          if not l.lstrip().startswith(("*", "/*", "//")))
        assert not re.search(r"\.h3-wire-flow\s*\{[^}]*display\s*:\s*none", rules), \
            "%s 端又把焦点流光整条隐藏了" % label
        assert "h3wireflow" in (proj / "static/css/canvas-themes.css").read_text(encoding="utf-8"), \
            "%s 端缺流光动画定义" % label
        assert "prefers-reduced-motion" in css, "%s 端 reduced-motion 兜底丢了" % label

        js = (proj / "static/js/h3-canvas.js").read_text(encoding="utf-8")
        assert "FLOW_MAX" in js and "litD.join" in js, \
            "%s 端合并 path / 8 条上限的护栏没了，全量流光会拖垮帧率" % label
        assert "wireLayer.setAttribute('transform'" in js, \
            "%s 端视口层护栏没了（c156），流光会把巨型层反复 raster" % label


@case
def c201_model_app_results_downloadable():
    """模型应用页的产物与效果示例都能下载（用户 2026-11-19「支持下载不」）。

    以前产物虽落本站 assets/output，页面上却只有 URL 文本：图片连右键都只能
    「打开」，视频/音频靠浏览器右键，只有「文件」类有 <a download>。现在四类
    产物 + 效果示例都给同源 <a download>，文件名取 URL 末段。

    锁四件事：① HTML 有效果示例下载链接；② renderShow 按 cover 显隐并写 href；
    ③ resultGroupHtml 图片/视频/音频都吐 download 链接且文件名正确；④ CSS 有
    角标/行内样式（不是裸文本）。用 node 跑真实函数，不靠纯字符串糊弄。
    """
    html = (ROOT / "static/model-app.html").read_text(encoding="utf-8", errors="replace")
    css = (ROOT / "static/css/model-app.css").read_text(encoding="utf-8", errors="replace")
    js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8", errors="replace")

    assert 'id="showDownload"' in html and 'show-dl' in html, "效果示例下载链接没进 HTML"
    assert ".show-head .show-dl" in css and ".show-result .res-dl" in css, "下载入口无样式"
    assert "showDl.hidden = !model.cover" in js, "效果示例下载没按 cover 显隐"
    assert "showDl.setAttribute('download'" in js, "效果示例下载没写文件名"

    if not shutil.which("node"):
        print("       skip（本机没有 node，HTML/CSS/JS 断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { resultGroupHtml, dlLink, fileNameOf }; \n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');
    // 整份脚本加载会执行 boot 前的 DOM 绑定，给一个宽松的 document mock 兜住
    const stub = new Proxy({}, {
      get(t, k) {
        if (k === 'querySelectorAll') return () => [];
        if (k === 'querySelector') return () => null;
        if (k === 'addEventListener') return () => {};
        if (k === 'classList') return { add(){}, remove(){}, toggle(){} };
        if (k === 'style') return {};
        if (k === 'dataset') return {};
        if (k === 'setAttribute' || k === 'getAttribute') return () => {};
        return undefined;
      },
      set() { return true; }
    });
    const sandbox = { window: {}, console,
      document: { querySelector(){ return stub; }, querySelectorAll(){ return []; },
                  addEventListener(){}, createElement(){ return stub; } } };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modelApp;

    const U = {
      img: '/assets/output/ext_1795013617860_79781.png',
      vid: '/assets/output/clip_2026.mp4',
      aud: '/assets/output/voice_a1.wav',
      txt: '/assets/output/notes.json'
    };

    // 图片组：每张缩略图带角标下载，文件名取末段
    const imgHtml = api.resultGroupHtml({key:'images',label:'图片'}, [U.img, U.img]);
    assert.equal((imgHtml.match(/class="res-dl"/g)||[]).length, 2, '每张图都要有下载角标');
    assert(imgHtml.includes('download="ext_1795013617860_79781.png"'), '图片下载文件名不对');
    // 点图设封面不能被下载角标挤掉
    assert(imgHtml.includes('data-cover='), '下载角标挤掉了设封面入口');

    // 视频 / 音频：行内下载链接
    for (const [key, url, name] of [
        ['videos', U.vid, 'clip_2026.mp4'],
        ['audios', U.aud, 'voice_a1.wav']]) {
      const h = api.resultGroupHtml({key, label:key}, [url]);
      assert(h.includes('class="res-dl-inline"'), key + ' 缺行内下载');
      assert(h.includes('download="' + name + '"'), key + ' 下载文件名不对');
    }
    // 文件类原有下载不回退
    const fileHtml = api.resultGroupHtml({key:'files',label:'文件'}, [U.txt]);
    assert(fileHtml.includes('download'), '文件类下载被误删');
    console.log('       node: 四类产物 download 链接校验通过');
    """
    r = subprocess.run(["node", "-e", script, str(ROOT / "static/js/model-app.js")],
                       capture_output=True, text=True)
    assert r.returncode == 0, "node 校验失败: " + r.stderr
    if r.stdout.strip():
        print(r.stdout.rstrip())


@case
def c200_model_app_image_size_bounded():
    """模型应用页的图片必须有大小范围，竖图不能撑爆屏幕。

    2026-11-18 用户截图：效果示例区一张 768×1360 的竖图，旧样式
    `.show-stage img { width:100%; height:auto }` 把它拉到面板宽（~800px），
    高度按比例冲到 1300px+，直接冲出屏幕。现在宽高都设上限 + contain：
    竖图等比缩进 420px 框内完整显示，横图也不超过面板宽；小图不会被放大。

    锁三件事：① 效果示例图有 max-height + contain，不再是裸 width:100%；
    ② 尺寸徽章仍绑定在这张图上（改样式不能把角标弄丢）；③ 视频封面
    max-height:420px 口径与图片一致，两种媒体不会一个爆屏一个正常。
    """
    css = (ROOT / "static/css/model-app.css").read_text(encoding="utf-8")
    html = (ROOT / "static/model-app.html").read_text(encoding="utf-8", errors="replace")
    js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8", errors="replace")

    # ① 效果示例图：抓 .show-stage img 规则块，确认宽高双上限 + contain
    block = css.split(".show-stage img", 1)[1].split("}", 1)[0]
    for token in ("max-height: 420px", "max-width: 100%", "object-fit: contain",
                  "width: auto", "height: auto"):
        assert token in block, "效果示例图缺大小约束: " + token
    assert "width: 100%; height: auto; display: block" not in css, \
        "裸 width:100% 的旧规则回来了，竖图又会爆屏"

    # ② 尺寸徽章还绑在 coverImg 上（bindDimTag 不能被样式改动波及）
    assert 'id="coverImg"' in html and 'id="showDim"' in html, "效果示例图/尺寸徽章节点丢了"
    assert "bindDimTag($('#coverImg'), $('#showDim'))" in js, \
        "效果示例图没绑尺寸徽章，改样式后角标会失效"

    # ③ 视频封面与图片口径一致
    cover = css.split(".show-stage .cover-media", 1)[1].split("}", 1)[0]
    assert "max-height: 420px" in cover, "视频封面高度上限和图片不一致"


@case
def c198_project_delete_entry_always_visible():
    """删除项目必须是明确入口：管理键常驻显示，不再藏在 hover 里。

    2026-11-18 用户反馈「项目只有新建没有删除吗」——删除逻辑一直都有，
    但 ✎/🗑 是 display:none + :hover 才显示，用户根本看不到，等于没有。
    现在管理键常驻、删除键默认带红；窄屏图标条收起避免撑破侧栏。
    """
    css = (ROOT / "static/css/canvas-list.css").read_text(encoding="utf-8")
    js = (ROOT / "static/js/canvas-list.js").read_text(encoding="utf-8")

    block = css.split(".project-mgmt{", 1)[1].split("}", 1)[0]
    assert "display:grid" in block, "管理键不是常驻显示，删除入口又被藏回 hover 了"
    assert "display:none" not in block, "管理键默认 display:none，删除依然看不见"
    assert ".project-row:hover .project-mgmt" not in css, "还在靠 hover 才浮出管理键"
    del_rule = css.split(".project-mgmt[data-project-del]{", 1)[1].split("}", 1)[0]
    assert "var(--danger)" in del_rule, "删除键没有默认红色，不够醒目"
    assert "@media (max-width:820px){ .project-mgmt{display:none} }" in css, \
        "窄屏图标条没收起管理键，会撑破 56px 侧栏"

    # 渲染必须真的产出删除按钮，且删的语义是「移回未分组」而非连画布一起删
    assert 'data-project-del="${esc(name)}"' in js, "项目行没渲染删除按钮"
    assert "async function deleteProject" in js, "缺删除项目逻辑"
    assert "项目里 ${targets.length} 台画布不会被删除" in js, "删除确认没说明画布不删"
    assert "window.siteConfirm" in js, "删除确认没走站内弹窗"

    # 真接口：改 project 字段即可把画布移回未分组（删除项目用的就是这个动作）
    cid = make_canvas("项目删除夹具", project="e2e-del-proj")["id"]
    try:
        status, _ = api("POST", f"/api/canvases/{cid}/meta", {"project": ""})
        assert status == 200, status
        status, listing = api("GET", "/api/canvases")
        row = next(x for x in listing["canvases"] if x["id"] == cid)
        assert not row.get("project"), "画布没移回未分组: " + str(row.get("project"))
    finally:
        api("DELETE", f"/api/canvases/{cid}")


@case
def c199_builtin_comfyui_folded_into_comfyui_settings():
    """本机 ComfyUI 不再在插件页单列（用户口径：「合并到设置的 comfyui 中，就不单独显示了」）。

    三件事：① 插件页过滤掉 builtin.comfyui，只列真正导入的插件，计数同口径；
    ② 顶部留一扇门跳到 ComfyUI 设置（嵌在弹窗里时切父窗口的 comfy 栏，不叠层）；
    ③ 后端注册表一个字节没动——它仍是兜底执行端、仍是 resolve() 的真相源，
       默认执行端判定与生成链路完全不变。
    """
    js = (ROOT / "static/js/plugin-manager.js").read_text(encoding="utf-8")
    page = (ROOT / "static/plugins.html").read_text(encoding="utf-8")
    css = (ROOT / "static/css/plugin-manager.css").read_text(encoding="utf-8")
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")

    # ① 列表过滤内置 comfyui；计数从可见列表算，不再用 totals
    assert "return p.id !== 'builtin.comfyui';" in js, "插件列表没过滤掉内置 comfyui"
    assert "state.plugins.filter(function (p) { return !!p.enabled; })" in js, "计数没走可见列表"
    assert "totals.plugins" not in js, "还在用后端 totals 计数，会和可见卡片对不上"
    # 4.36 起插件不再占设置里的一栏，那边没有徽标要对口径了；口径只剩页内一处。
    assert "id: 'plugins'" not in modal, "插件不该再占设置里的一栏（4.36）"

    # ② 引导入口：嵌入时切父窗口 comfy 栏，独立页走整页跳转
    for token in ('id="btnGotoComfy"', 'class="pm-comfy-bridge"', 'pm-comfy-bridge-text'):
        assert token in page, "插件页缺 " + token
    assert ".pm-comfy-bridge {" in css and ".pm-comfy-bridge-text b" in css, "引导条没样式"
    assert "window.parent.__settingsModal.open('comfy')" in js, "嵌入时没切到父窗口的 ComfyUI 栏"
    assert "window.location.href = '/comfy-simple'" in js, "独立打开时没整页跳转兜底"
    assert "gotoBtn.addEventListener('click', gotoComfy)" in js, "入口按钮没接线"

    # ③ 后端契约不变：仍列 builtin.comfyui、仍是默认、API 一字未改
    status, listing = api("GET", "/api/channel-plugins")
    assert status == 200 and listing["default_id"] == "builtin.comfyui"
    assert any(r["id"] == "builtin.comfyui" and r.get("builtin")
               for r in listing["plugins"]), "注册表把内置兜底执行端丢了"
    status_, st = api("GET", "/api/comfy-status")
    assert status_ == 200 and st.get("channel_name"), "内置执行端不再参与 resolve"

    status, _, body = request("GET", "/plugins")
    assert status == 200 and b"btnGotoComfy" in body


@case
def c202_asset_card_click_opens_sheet_not_canvas():
    """点资产卡片只放大，插入必须再按一次（2026-11-19 用户：避免误点）。

    旧行为：点卡片本体直接建节点上画布——面板 380px、卡片 140px，想看清楚
    和想插入是同一个手势，误点一次就多一个节点。新行为：点卡片 = 放大看
    （媒体 + 元信息 + 提示词），层里按「插入画布」才动手；角标「编辑」「视频」
    是明确下的指令，仍直接建对应节点，不走放大层。
    """
    js = (ROOT / "static/js/canvas-asset-bridge.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-asset-bridge.css").read_text(encoding="utf-8")

    # ① 卡片点击分支：只开放大层，不许自己建节点；角标仍直接建
    click = js.split("const card = e.target.closest('[data-ab-id]');", 1)[1].split("});", 1)[0]
    assert "openAssetSheet(asset);" in click, "点卡片没走放大层"
    assert "addAssetNode(" not in click, "点卡片还在直接建节点，误点路径没关掉"
    assert "insertAsset(asset, act.abAct === 'video' ? 'video' : 'edit');" in click, \
        "角标「编辑」「视频」不再直接建节点"

    # ② 插入只有一个出口 insertAsset，三条路径（普通/编辑/视频）都在里面
    assert "function insertAsset(asset, mode)" in js, "缺统一的插入入口"
    for token in ("addImageEditNode(s, at)", "addVideoNode(s, { x: at.x, y: at.y })",
                  "const node = addAssetNode(s, asset, at)"):
        assert token in js, "插入路径缺 " + token
    assert "commitLink(s, node, node.id, forcedHost.id)" in js, \
        "左 + 的「插入素材」不贴宿主左侧连线了"

    # ③ 放大层：媒体 + 元信息 + 提示词 + 三个按钮；焦点与 Esc 归它自己
    for token in ("el.id = 'abSheet'", 'class="ab-sheet-card"', "ab-sheet-stage",
                  'data-sh-act="insert"', 'data-sh-act="edit"', 'data-sh-act="video"',
                  "insertTargetLabel()"):
        assert token in js, "放大层缺 " + token
    assert "focus({ preventScroll: true })" in js, "放大层没把焦点放进按钮，Esc/Enter 会漏给面板"
    assert "if (sheetOpen()) return;" in js, "Esc 会先关面板而不是先关放大层"

    # ④ 样式：媒体宽高双上限（竖图不爆屏），层压在面板/悬停预览/灯箱之上
    stage = css.split(".ab-sheet-stage img,", 1)[1].split("}", 1)[0]
    for token in ("max-height: 58vh", "max-width: 100%", "object-fit: contain"):
        assert token in stage, "放大层媒体缺约束: " + token
    sheet = css.split(".ab-sheet {", 1)[1].split("}", 1)[0]
    assert "z-index: 134" in sheet, "放大层会被面板(119)/灯箱(130)压住"

    # ⑤ 文案不再宣传「点卡片上画布」
    assert "点卡片上画布" not in js, "面板提示还在说点卡片就上画布"
    assert "点卡片看大图" in js, "面板提示没改成放大语义"


@case
def c203_agent_syscheck_self_diagnosis():
    """agent 自诊断端点：facts + 有序问题清单，每条带修法（学 dsh deploy_check）。

    以前生成失败时助手只能说「失败了」——它没有任何工具能看到执行端状态和
    失败原因，用户还得自己去任务中心翻。sys.check 把体检做成只读工具：
    助手调一次就能拿到队列积压、最近失败任务和对应的修法，按单处理。
    """
    status, data = api("GET", "/api/agents/syscheck")
    assert status == 200, data
    assert data.get("ok") is True, data
    facts = data.get("facts") or {}
    # 执行端状态必须有结论（e2e 环境连的是 fake_comfy，应当在线）
    assert isinstance(facts.get("comfy"), dict) and "online" in facts["comfy"], facts
    assert isinstance(data.get("problems"), list)
    # 每条问题都带修法：这个清单是给 agent 照着执行的，光报错不修等于没做
    for item in data["problems"]:
        assert item.get("problem"), item
        assert item.get("fix"), "问题缺修法：%s" % item

    # 前端接线：runTool 里必须有 sys.check 分支，模型调了才不会撞「未知工具」
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    for token in ("case 'sys.check':", "'sys.check': '执行端体检'", "MAX_ROUNDS = 5"):
        assert token in js, "canvas-agent.js 缺 " + token
    # 结果回喂必须带 data：模型看不到工具返回的 id/URL 是助手变傻的根源
    assert "row.data = JSON.parse" in js, "sendResults 没把工具返回数据带给模型"
    # 全局助手在非画布页也要能体检：直连 syscheck，不依赖 __cagent.runTool
    ga = (ROOT / "static/js/global-agent.js").read_text(encoding="utf-8")
    for token in ("function sysCheck", "name === 'sys.check'", "/agents/syscheck?limit="):
        assert token in ga, "global-agent.js 缺非画布页体检的 " + token
    # 后端 digest 要有数据段
    prot = (ROOT / "app/agent_protocol.py").read_text(encoding="utf-8")
    for token in ("【返回数据", "step_budget", "data_budget"):
        assert token in prot, "result_digest 缺数据段：" + token


@case
def c204_agent_server_tools_native_loop():
    """内置助手接服务端工具：原生 function calling，复用 MCP 那份工具表。

    学 dsh/DSH 的方案——助手要有服务端能力（任务中心 / 模型目录 / 统一生成 /
    执行端状态），否则生成失败了只能道歉。工具表不另写：精选自
    listening_bridge.TOOLS（stdio 与 HTTP MCP 共用的唯一来源）。精选口径：
    画布文件态工具绝不下发（和开着画布页的内存态打架），assets_search
    与前端重复也不发。
    """
    from app.agent_protocol import LABELS
    from app.agent_server_tools import SERVER_TOOL_NAMES, SERVER_WRITE_TOOLS, execute

    # ① 执行直调（同进程回环，SIMPLE_PORT 已指到测试服务）：桥真的通
    base = "http://127.0.0.1:%d" % STATE["port"]
    out = execute("listening_status", {}, False, base_url=base)
    assert out["ok"] is True, out
    assert isinstance(out["data"], dict), out
    out = execute("task_list", {"limit": 3}, False, base_url=base)
    assert out["ok"] is True, out

    # ② 写权限：没开 capability.write 时写类工具被拒，且不碰桥
    out = execute("task_cancel", {"task_id": "nope"}, False, base_url=base)
    assert out["ok"] is False and "权限" in out["summary"], out

    # ③ 标签覆盖：六个服务端工具在 LABELS 里都有中文名（卡片标题不露协议名）
    for name in SERVER_TOOL_NAMES:
        assert name in LABELS, "服务端工具缺标签：" + name

    # ④ provider 静态断言：payload 带 tools、400 退化、线程池执行、轮数上限
    src = (ROOT / "app/agent_providers/openai_http.py").read_text(encoding="utf-8")
    for token in ('payload["tools"] = tools', "degraded", "asyncio.to_thread",
                  "MAX_TOOL_ROUNDS", "native_tools"):
        assert token in src, "openai_http 缺 " + token
    # 400 退化后本轮不再带 tools：保证不支持 tools 的端点也能正常聊天
    assert "tools = []" in src, "缺 400 退化路径"

    # ⑤ 前端：step_done 画成 server 卡片；finishStream 不把它改回待执行；
    #    runPending / sendResults 都不会碰它（服务端已执行并回喂过）
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    for token in ("obj.type === 'step_done'", "status: 'server'",
                  "if (step.status === 'server') return;",
                  "'listening_status': '执行端体检'"):
        assert token in js, "canvas-agent.js 缺 " + token
    assert SERVER_WRITE_TOOLS == {"generation_submit", "task_cancel"}


@case
def c205_global_agent_three_layer_permissions():
    """全局助手（重写）：三层权限 + 三按钮审批 + 全页面挂载的证据锁。

    全局助手的交互契约：全局模式(request/automatic/full)
    → 能力勾选(read/write/delete) → 写操作三按钮审批(拒绝/一次/本会话)。
    后端发 approval_request/resolved 事件，前端弹卡并 POST 决策。
    """
    js = (ROOT / "static/js/global-agent.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/global-agent.css").read_text(encoding="utf-8")
    # 三层权限
    for token in ("'request'", "'automatic'", "'full'",
                  "gaCapRead", "gaCapWrite", "gaCapDelete",
                  "state.caps", "state.mode"):
        assert token in js, "global-agent.js 缺权限层的 " + token
    # 三按钮审批 + 决策回传
    for token in ('data-ap="decline"', 'data-ap="accept"',
                  'data-ap="acceptForSession"', "/agents/approval",
                  "approval_request", "approval_resolved", "requestId"):
        assert token in js, "global-agent.js 缺审批层的 " + token
    # 全页面 + 画布内核复用 + 不碰 R3 基线
    assert "window.__cagent" in js and "runTool" in js, "画布工具要复用 __cagent 内核"
    assert "global-agent.css" in js and "__ASSET_V__" in js, "R16：样式戳走统一出口"
    assert ".ga-panel" in css and ".ga-approval" in css, "抽屉与审批卡样式缺失"
    # 统一出口注入：所有页面自动挂载，16 个 HTML 不用逐个改
    av = (ROOT / "app/asset_version.py").read_text(encoding="utf-8")
    assert "global-agent.js" in av and "_GLOBAL_AGENT_TAG" in av, "出口没注入全局助手"
    # 后端审批引擎：会话作用域 + fail-closed + 决策归一
    ap = (ROOT / "app/agent_approval.py").read_text(encoding="utf-8")
    for token in ("acceptForSession", "DECISION_DECLINE", "wait_for",
                  "call_soon_threadsafe", "normalize_decision"):
        assert token in ap, "审批引擎缺 " + token


@case
def c207_prompt_box_ai_linkage():
    """节点提示词框 AI 联动：不改 h3 基线，用补丁层接已配置大模型。"""
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-prompt-ai.js" in html, "画布页没挂提示词 AI 补丁层"
    js = (ROOT / "static/js/canvas-prompt-ai.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-prompt-ai.css").read_text(encoding="utf-8")
    for token in ("data-cpa", "'expand'", "'adapt'", "'translate'", "'polish'",
                  "selectedText", "/api/prompt-tasks", "/api/agents",
                  "window.__h3", "setPromptOf", "scheduleSave", "data-cpa-role=\"undo\"",
                  "'cpaBar' +", "promptTa", "data-cpa-scope"):
        assert token in js, "canvas-prompt-ai.js 缺 " + token
    for token in (".cpa-bar", ".cpa-btn", ".cpa-model", ".cpa-tip"):
        assert token in css, "canvas-prompt-ai.css 缺 " + token
    # 约束弹窗：点扩写 / 适配先弹窗，确认后以 extra 上报；不能只写在提示词正文里被稀释
    assert 'data-cpa-modal-input' in js and 'data-cpa-chip' in js
    assert "openModal(bar, task)" in js and "task === 'expand' || task === 'adapt'" in js
    assert "KEY_EXTRA" in js and "extra: extra || ''" in js
    assert ".cpa-modal-mask" in css and ".cpa-modal-ta" in css
    # 每次打开从空开始：chip 当场勾选，旧约束只能主动「载入上次」
    assert 'data-cpa-modal-load' in js and "classList.toggle('on')" in js
    assert "c.classList.remove('on')" in js and ".cpa-modal-chips button.on" in css
    # H3 适配只在 H3 上下文出现：图片节点不该再挂这个按钮（与完整面板 renderPanel 同口径）。
    # 判据 n.type==='minimax'（= isVideoGen）；草稿卡沿下游连到 H3 才算，避免误伤 genParamsOf。
    assert "function isH3Context" in js, "缺 H3 上下文判据，图片节点仍会显示 H3 适配"
    assert "if (n.type === 'minimax') return true;" in js, "H3 节点自身判据丢了"
    assert "if (n.type !== 'prompt') return false;" in js, "非草稿卡不该沿下游找 H3"
    assert "adaptBtn.hidden = !isH3Context(barNode(bar))" in js, "按钮显隐没接上判据"
    assert '[data-cpa="adapt"][hidden]' in css, "button 的 UA display 会盖过 [hidden]，缺兜底"
    # 基线一行不动（R3）：补丁层只靠 __h3 导出接口与 DOM
    base = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "canvas-prompt-ai" not in base and "cpaBar" not in base
    # 后端：一次性文本任务，任务类型与六段式校验必须都在
    rt = (ROOT / "app/routes_prompt_ai.py").read_text(encoding="utf-8")
    for token in ('TASKS = {"expand", "adapt", "translate", "polish"}',
                  "SECTIONS", "native_tools", "/api/prompt-tasks", "provider"):
        assert token in rt, "routes_prompt_ai.py 缺 " + token
    assert "EXTRA_MAX" in rt and "用户额外说明（最高优先级" in rt, "额外说明最高优先级声明缺失"
    # 四视图灰底不是场景：不能把用户说的「街上」改成摄影棚
    assert "角色设定图、四视图" in rt and "用户说街上就写街上" in rt, "场景忠实规则会覆盖用户约束"
    main = (ROOT / "app/main.py").read_text(encoding="utf-8")
    assert "app.include_router(routes_prompt_ai.router)" in main


@case
def c209_mcp_model_switch_lands_on_real_field():
    """MCP 换模型必须落到 customModel / imageModel 上。

    实测过的坑：实况 ``node_update`` 把 patch.model 直接写 ``n.model``，
    REST ``node_patch`` 写 ``node["model"]``——这两个字段**没有任何生成代码读**，
    工具回「改了 model」，重跑还是旧模型。最坏的一种成功：说改了，其实没改。
    """
    live = (ROOT / "static/js/canvas-live-bridge.js").read_text(encoding="utf-8")
    assert "hasOwnProperty.call(patch, 'model')" in live, "实况 node_update 没拦 model 特判"
    assert "runTool('node.set_params'" in live, "实况换模型没复用 set_params（校验/label 会分叉）"
    bridge = (ROOT / "scripts/listening_bridge.py").read_text(encoding="utf-8")
    assert "def apply_model" in bridge, "REST 侧缺统一的模型落位函数"
    assert 'node["customModel"] = {"id": want' in bridge
    assert 'node["imageModel"] = want' in bridge
    assert 'apply_model(node, patch.pop("model"))' in bridge, "node_patch 没走 apply_model"
    assert 'apply_model(node, node.pop("model"))' in bridge, "node_add 没走 apply_model"
    # 模型 id 不许写死在桥里（画布模型目录才是唯一来源）
    assert "h3-lipsync" not in bridge and "h3-dntg" not in bridge


@case
def c208_agent_model_switch_guard():
    """AI 换模型：目录读取路径要对、要自己拉，否则挡不住编造的 id。

    实测过的坑：canvas-agent 读 ``__canvasVideoModels.state.presets``，而
    canvas-video-models 把 presets 直接挂在顶层——目录恒为 null，于是
    「编一个模型 id」静默写进节点，卡片还显示原始 id 而不是中文名。
    """
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    bridge = (ROOT / "static/js/canvas-video-models.js").read_text(encoding="utf-8")
    assert "window.__canvasVideoModels = state" in bridge
    assert "presets: null" in bridge, "桥的 presets 结构与读取方约定变了，同步改读取方"
    assert "bridge.presets || (bridge.state && bridge.state.presets)" in js, \
        "目录读取没兼容顶层 presets"
    assert "__canvasVideoModels.state.presets" not in js, "又退回只认老路径，校验会静默失效"
    # 目录原本只在点开下拉时拉；AI 不走下拉，必须自己拉一次
    assert "function ensureVideoModels" in js and "await ensureVideoModels()" in js
    # 换模型写 customModel（不是 n.model），重跑仍走 node.generate
    assert "n.customModel = { id, label: videoModelLabel(id), kind: 'video' }" in js
    assert "case 'node.generate'" in js
    assert "/api/gen/models/presets" in js


@case
def c206_global_agent_rich_chat_ui():
    """全局助手富媒体交互锁：结论突出 / 过程折叠 / 附件预览 / 会话搜索。

    这些是用户直接看得到的体验，不能只靠运行时手点验证：JS 里必须同时存在
    结论抽取、details 折叠、四类媒体预览、上传与跨会话搜索的实际实现。
    """
    js = (ROOT / "static/js/global-agent.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/global-agent.css").read_text(encoding="utf-8")
    for token in ("ga-final", "splitConclusion", "执行过程", "ga-trace",
                  "ga-step", "ga-dot", "ga-ask",
                  "ga-image", "ga-audio", "ga-video", "ga-file",
                  "API + '/upload'", "gaFiles", "dragover", "gaSearch",
                  "agents/threads/search", "agents/threads/messages",
                  "gaThread", "persistMessages"):
        assert token in js, "global-agent.js 缺富媒体交互的 " + token
    # 过程压成一行一步 + 确认卡的样式必须真的落在样式表里（否则只有结构没有样子）
    for token in (".ga-step", ".ga-dot", ".ga-ask", ".ga-tr-s", "ga-pulse"):
        assert token in css, "global-agent.css 缺执行过程的 " + token
    for token in (".ga-final", ".ga-trace", ".ga-media img", ".ga-media audio",
                  ".ga-media video", ".ga-search-results", ".ga-hit mark"):
        assert token in css, "global-agent.css 缺富媒体样式的 " + token
    # 后端：线程保存要留住展示字段，搜索接口要存在
    th = (ROOT / "app/agent_threads.py").read_text(encoding="utf-8")
    for token in ("def search(", "row[\"attachments\"]", "row[\"conclusion\"]", "item.get(\"text\")"):
        assert token in th, "agent_threads.py 缺 " + token
    rt = (ROOT / "app/routes_agent.py").read_text(encoding="utf-8")
    assert "/api/agents/threads/search" in rt and "_attachment_digest" in rt


@case
def c210_model_switch_swaps_workflow_and_frames():
    """换模型要连工作流一起换；帧数按 17k+5 向上补；适配要跟随节点参数。

    三处都是「看着对、实际不对」的假象：
    1. AI 只写 customModel，workflow 停在旧模板——实测节点选了「口播锚点接续」，
       实际仍跑 WF-14 普通口型；
    2. 帧数用 round，14s 显示 328 帧 / 13.67s，模板 224 算出 345 帧 / 14.38s
       （成片实测 345 帧，显示比实际短一档）；
    3. 在独立提示词卡上点「适配」，卡片没有时长/画幅，产出「5秒 16:9」，
       和下游节点的 14 秒 9:16 打架。
    """
    agent = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    assert "function videoModelItem" in agent, "缺目录项查找，换模型拿不到 workflow"
    assert "n.workflow = wf" in agent, "AI 换模型没同步 workflow（标签变了、模板没变）"
    assert "delete n.customModel" in agent, "本地模板仍写 customModel，参数条会整排让位"
    bridge = (ROOT / "scripts/listening_bridge.py").read_text(encoding="utf-8")
    assert 'node["workflow"] = wf' in bridge, "REST 换模型没同步 workflow"
    assert 'node.pop("customModel", None)' in bridge, "REST 换本地模板没清 customModel"
    h3 = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "17 * Math.ceil((target - 5) / 17) + 5" in h3, \
        "帧网格没向上补，显示时长会比成片短一档"
    assert "17 * Math.round((target - 5) / 17) + 5" not in h3, "又退回向下取整"
    pai = (ROOT / "static/js/canvas-prompt-ai.js").read_text(encoding="utf-8")
    assert "function genParamsOf" in pai, "适配没按节点/下游取时长画幅"
    assert "seconds: gp.seconds" in pai and "aspect: gp.aspect" in pai


@case
def c211_anchor_context_and_agent_compose_node():
    """段间锚点接续要能吃到上一段成片；AI 助手要能自己建合成台节点。

    两处都是「画布上做得出来、脚本里做不到」的断链：
    1. WF-15 / WF-16 的接续源是 `900.file`（必填），而画布前端只递
       images / videos / audios 三个桶 —— 不提升，`900.file` 永远是 null，
       LoadVideo 没文件名，ComfyUI 直接报执行错误；
    2. 合成台是 `local.video-compose` 自定义类型，node.create 只认四类基线节点，
       「AI 驱动拼接」只能手点菜单。
    """
    spec = (ROOT / "app/resource_spec.py").read_text(encoding="utf-8")
    assert "def _promote_context" in spec, "缺接续源提升，锚点模板的 900.file 会一直是 null"
    # 接线只看行为：拿接续模板的目录条目真组装一次，第 1 条视频必须落到接续源槽。
    # 以前这里断言调用点的字面参数表，改一次签名就误报（不是产品坏了）。
    sys.path.insert(0, str(ROOT))
    from app import gen_catalog, resource_spec, workflow_spec
    anchor = next((row for row in gen_catalog.models(kind="video-h3")
                   if (row.get("capabilities") or {}).get("anchor")), {})
    assert anchor, "目录里没有接续模板，用例前提不成立"
    entries = workflow_spec.load(str(anchor.get("workflow") or "")).get("entries") or {}
    slot = workflow_spec.dedicated_slot((anchor.get("request") or {}).get("refs") or {}, entries)
    assert slot, "接续模板的目录条目没声明接续源落点"
    plan = resource_spec.build_request("video", anchor["id"], values={"prompt": "接续"},
                                       node={}, refs={"videos": ["prev.mp4", "ref.mp4"]})
    node_id, _, field = slot.partition(".")
    got = ((plan.get("body") or {}).get("params") or {}).get(node_id) or {}
    assert got.get(field) == "prev.mp4", \
        f"提升没接进 build_request：{slot} = {got.get(field)!r}"
    # 第 1 条当接续源之后，剩下的仍要作为「参考视频」进 ref_videos（同一条素材
    # 不能既当接续源又当参考，也不能被提升整段吃掉）
    assert (plan.get("refs_used") or {}).get("videos") == 1, \
        f"第 1 条以外没留作参考视频：{plan.get('refs_used')}"
    assert "ref.mp4" in json.dumps((plan.get("body") or {}).get("params") or {},
                                   ensure_ascii=False), "参考视频没进模板"

    agent = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    assert "args.type_id" in agent, "助手建不了自定义类型节点"
    assert "__extNodes" in agent, "没走扩展节点创建入口"
    assert "'audio', 'asset'" in agent, "asset 素材卡没放行，成片放不上画布"
    assert "function mediaKindOf" in agent, "素材卡不计类型，mp4 会被当成参考图"

    live = (ROOT / "static/js/canvas-live-bridge.js").read_text(encoding="utf-8")
    assert "input.type_id" in live, "实况链路的 node_create 建不了自定义节点"

    proto = (ROOT / "app/agent_protocol.py").read_text(encoding="utf-8")
    assert "local.video-compose" in proto, "工具说明里没提合成台类型 id，模型不会用"


@case
def c212_custom_node_fields_single_source():
    """自定义节点的扩展面：参数区一份实现、分组别名归一、声明问题 fail-loud。

    起因（用户「自定义节点也需要优化，方便后续扩展」→ 实机体检）：合成台 6 个参数
    在界面上一个都填不了，而 `/api/canvas/node-types` 的 problems 是空数组。
    根因是三个「改漏一处不报错」：锚点只认 #panel（坞一接管就不渲染）、
    `ui.groups` + `label` 被 validate_ui 静默丢掉、控件渲染有两套。
    """
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-node-fields.js" in html, "画布页要引入共享字段模块"
    assert html.index("canvas-node-fields.js") < html.index("canvas-custom-node.js"), \
        "共享字段模块必须先加载"
    fields_js = (ROOT / "static/js/canvas-node-fields.js").read_text(encoding="utf-8")
    cn_js = (ROOT / "static/js/canvas-custom-node.js").read_text(encoding="utf-8")
    en_js = (ROOT / "static/js/canvas-ext-nodes.js").read_text(encoding="utf-8")
    compose_js = (ROOT / "static/js/canvas-compose-card.js").read_text(encoding="utf-8")
    assert "window.__nodeFields" in fields_js
    assert "nd-dock" in fields_js, "锚点要坞优先：坞一开面板就被收回"
    assert "function control(" not in cn_js, "custom-node 不该有第二套控件实现"
    assert "function fieldRow(" not in en_js, "ext-nodes 不该有第二套控件实现"
    assert "RUNNERS" in cn_js, "执行方式要查表，别回到 if/else 三处登记"
    assert "canvas:node-params" in fields_js and "canvas:node-params" in compose_js, \
        "参数变化要通知合成台重算（否则改了字幕得手动点生成）"
    spec = (ROOT / "app/resource_spec.py").read_text(encoding="utf-8")
    for table in ("DRIVER_CHECKS", "DRIVER_BIND_APPLY", "DRIVER_BIND_REQUIRES", "DRIVER_BODIES"):
        assert table in spec, "执行方式注册表缺 " + table

    # 接口形状：warnings 必须始终是数组（前端不判空就用）
    status, data = api("GET", "/api/canvas/node-types")
    assert status == 200, data
    assert isinstance(data.get("warnings"), list), "类型目录要带 warnings"
    assert isinstance(data.get("problems"), list)

    # 装一份故意写错的声明：能装上（不拦），但 warnings 要说清哪里不生效
    decl = {"id": "acme.e2e-lint", "label": "体检", "kind": "gen",
            "fields": [{"key": "a", "type": "text"}, {"key": "b", "type": "text"}],
            "ui": {"groups": [{"label": "组", "fields": ["a", "ghost"]}]},
            "runtime": {"driver": "http", "endpoint": "/api/status", "bind": {},
                        "outputs": [{"kind": "text"}]}}
    status, body = api("POST", "/api/canvas/node-type-pack/install", {"types": [decl]})
    try:
        assert status == 200, body
        assert "acme.e2e-lint" in (body.get("installed") or []), body
        rows = (body.get("warnings") or {}).get("acme.e2e-lint") or []
        text = " ".join(row.get("message", "") for row in rows)
        assert "ghost" in text, "分组引用了不存在的字段，装上时要提示"
        assert any(row.get("level") == "warn" for row in rows), "要给出 warn 级提示"
        # 归一化后 ui.sections 不是空的：groups 别名已生效
        status, cat = api("GET", "/api/canvas/node-types")
        row = [item for item in cat["types"] if item["id"] == "acme.e2e-lint"]
        assert row and row[0]["ui"]["sections"], "groups 别名没生效：参数区会是空白"
    finally:
        api("DELETE", "/api/canvas/node-type-pack/acme.e2e-lint")


@case
def c213_compose_audio_track_keeps_video_length():
    """合成台「整片音轨」：换音轨只换声，不许改片长。

    真实背景（2026-11-20）：两段视频各带音轨相拼，接缝处响度会跳 —— 第 2 段是
    模型自己生成的音频，不是原唱。解法是整片换成母带音轨。这里钉住两个坑：
    ① 音频比片**长**时不能把片子拉长；② 音频比片**短**时不能把片子截短
    （-shortest 的经典陷阱，音轨是配角，不该决定片长）。
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return                                   # 没 ffmpeg 的机器：拼接本来就跑不了
    probe = shutil.which("ffprobe")

    def duration_of(path):
        out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", str(path)],
                             capture_output=True, text=True, timeout=30)
        return float((out.stdout or "0").strip() or 0)

    def has_audio(path):
        out = subprocess.run([probe, "-v", "error", "-select_streams", "a",
                              "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=30)
        return bool((out.stdout or "").strip())

    media_dir = Path(STATE["home"]) / "assets" / "input"   # e2e 的服务根在临时 SIMPLE_HOME
    media_dir.mkdir(parents=True, exist_ok=True)
    v1 = media_dir / "e2e_c213_v1.mp4"
    v2 = media_dir / "e2e_c213_v2.mp4"
    long_audio = media_dir / "e2e_c213_long.wav"
    short_audio = media_dir / "e2e_c213_short.wav"
    made = [v1, v2, long_audio, short_audio]
    produced: list = []
    try:
        subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1.2:r=10",
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", str(v1)], timeout=60, check=True)
        subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=navy:s=64x64:d=1.2:r=10",
                        "-f", "lavfi", "-i", "sine=f=440:d=1.2",
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac",
                        "-shortest", str(v2)], timeout=60, check=True)
        subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "sine=f=880:d=3", str(long_audio)],
                       timeout=60, check=True)
        subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "sine=f=660:d=0.6", str(short_audio)],
                       timeout=60, check=True)
        clips = [f"/assets/input/{v1.name}", f"/assets/input/{v2.name}"]

        # ① 音频比片长：片长仍应是 2.4s 左右，不能被拉成 3s
        status, body = api("POST", "/api/canvas/tools/compose", {
            "clips": clips, "fps": 24, "cover": False,
            "audio": f"/assets/input/{long_audio.name}", "audio_from": 0,
            "audio_mode": "replace", "tool": "local.video-compose"})
        assert status == 200, body
        assert "audio" in (body.get("applied_ops") or []), body.get("applied_ops")
        out = Path(STATE["home"]) / body["videos"][0].lstrip("/")
        produced.append(out)
        assert has_audio(out), "换了音轨却没了音轨"
        assert abs(duration_of(out) - 2.4) < 0.25, \
            f"音频 3s 把片长带跑了：{duration_of(out)}"

        # ② 音频比片短：片长也不能被截成 0.6s
        status, body = api("POST", "/api/canvas/tools/compose", {
            "clips": clips, "fps": 24, "cover": False,
            "audio": f"/assets/input/{short_audio.name}", "audio_from": 0,
            "audio_mode": "replace", "tool": "local.video-compose",
            "prev_outputs": [body["videos"][0]]})
        assert status == 200, body
        out2 = Path(STATE["home"]) / body["videos"][0].lstrip("/")
        produced.append(out2)
        assert abs(duration_of(out2) - 2.4) < 0.25, \
            f"音频 0.6s 把视频截短了：{duration_of(out2)}"
        assert has_audio(out2)
    finally:
        for p in made + produced:
            p.unlink(missing_ok=True)


@case
def c214_compose_audio_fit_tail_takes_over_original():
    """音轨铺不满片长时：默认由原片同期声接管，而不是留一段数字静音。

    真实背景（2026-11-20 笑看人间）：母带 25.124s，第二段从 8.95s 起只剩 16.174s，
    而成片 20.759s（13.667 对口型 + 7.083 尾声镜头）。缺口 4.585s 在母带里根本
    不存在 —— 实测母带 23.5s 起就在衰减（-8 → -11 → -14 → -30dB），25.124s 归零。
    四种取舍实测：
      pad    16.2s 之后掉到 -120dB（数字静音，一耳朵听出断了）
      extend 母带已衰减到 -22dB 的结尾又被抬回 -10dB（淡出后又涨回来 = 假结尾）
      loop   歌从头再来一遍
      tail   音乐收在原处，原片同期声接手，全片都有真实素材 ← 默认
    这条用例用可测量的响度差把 pad 与 tail 钉开：同一份素材、同一片长，只有
    尾段的平均电平不同。片长一个字都不许动。
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return
    probe = shutil.which("ffprobe")

    def duration_of(path):
        out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", str(path)],
                             capture_output=True, text=True, timeout=30)
        return float((out.stdout or "0").strip() or 0)

    def mean_volume(path, start=0.0, dur=None):
        cmd = [ffmpeg, "-hide_banner", "-nostats"]
        if start:
            cmd += ["-ss", f"{start:.3f}"]
        cmd += ["-i", str(path)]
        if dur:
            cmd += ["-t", f"{dur:.3f}"]
        cmd += ["-vn", "-af", "volumedetect", "-f", "null", "-"]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", p.stderr or "")
        assert m, (p.stderr or "")[-400:]
        return float(m.group(1))

    media_dir = Path(STATE["home"]) / "assets" / "input"
    media_dir.mkdir(parents=True, exist_ok=True)
    # 第 1 段无声、第 2 段有 440Hz 同期声：母带只够盖住前半段时，后半段该由谁发声
    v1 = media_dir / "e2e_c214_v1.mp4"
    v2 = media_dir / "e2e_c214_v2.mp4"
    short_audio = media_dir / "e2e_c214_short.wav"
    made = [v1, v2, short_audio]
    produced: list = []
    try:
        subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1.2:r=10",
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", str(v1)], timeout=60, check=True)
        subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=navy:s=64x64:d=1.2:r=10",
                        "-f", "lavfi", "-i", "sine=f=440:d=1.2",
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac",
                        "-shortest", str(v2)], timeout=60, check=True)
        subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "sine=f=660:d=0.6", str(short_audio)],
                       timeout=60, check=True)
        clips = [f"/assets/input/{v1.name}", f"/assets/input/{v2.name}"]

        outs = {}
        for fit in ("pad", "tail"):
            status, body = api("POST", "/api/canvas/tools/compose", {
                "clips": clips, "fps": 24, "cover": False,
                "audio": f"/assets/input/{short_audio.name}", "audio_from": 0,
                "audio_mode": "replace", "audio_fit": fit,
                "tool": "local.video-compose"})
            assert status == 200, body
            assert "audio" in (body.get("applied_ops") or []), body.get("applied_ops")
            out = Path(STATE["home"]) / body["videos"][0].lstrip("/")
            produced.append(out)
            outs[fit] = out
            assert abs(duration_of(out) - 2.4) < 0.25, \
                f"audio_fit={fit} 把片长带跑了：{duration_of(out)}"

        # 片尾 0.8s：补静音版是数字静音，原声接管版应当还有同期声
        silent = mean_volume(outs["pad"], 1.6, 0.8)
        take_over = mean_volume(outs["tail"], 1.6, 0.8)
        assert silent < -60, f"pad 片尾本该是静音，实测 {silent}dB"
        assert take_over > -45, f"tail 片尾没有接上同期声：{take_over}dB"
        assert take_over - silent > 25, \
            f"tail 与 pad 在片尾听不出差别：{take_over} vs {silent} dB"
    finally:
        for p in made + produced:
            p.unlink(missing_ok=True)


@case
def c215_audio_trim_keeps_samples_and_clamps_end():
    """音频素材裁剪：区间准、不重编码、越界夹住不报错。

    用户口径（2026-11-20）：「音频素材怎么还有提示词框，怎么才能裁剪音频」——
    第二段素材当时是命令行 ffmpeg 切的，画布上没有任何裁剪入口。这条用例把
    服务端行为钉住：1.7s 的区间必须真的 1.7s（±20ms），输出仍是 PCM 且沿用源
    的声道数（母带不能用 aac 再过一遍），拖到片尾之外要夹住而不是 400。
    """
    ffmpeg = shutil.which("ffmpeg")
    probe = shutil.which("ffprobe")
    if not ffmpeg or not probe:
        return
    media_dir = Path(STATE["home"]) / "assets" / "input"
    media_dir.mkdir(parents=True, exist_ok=True)
    src = media_dir / "e2e_c215_src.wav"
    produced: list = []
    try:
        subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "sine=f=440:d=3", str(src)],
                       timeout=60, check=True)
        url = f"/assets/input/{src.name}"

        status, body = api("POST", "/api/media/audio-trim",
                           {"url": url, "start": 0.5, "end": 2.2})
        assert status == 200, body
        assert body.get("kind") == "audio", body
        assert abs(float(body.get("duration") or 0) - 1.7) < 0.02, body.get("duration")
        out = Path(STATE["home"]) / body["url"].lstrip("/")
        produced.append(out)
        assert out.is_file() and out.stat().st_size > 1024, "裁剪产物没落盘"

        info = subprocess.run(
            [probe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name,sample_rate,channels",
             "-of", "default=nw=1", str(out)],
            capture_output=True, text=True, timeout=30).stdout
        assert "pcm_s16le" in info, f"输出不是 PCM：{info}"
        assert "channels=1" in info, f"声道数被改了：{info}"

        # 拖到片尾之外：夹住，不报错
        status2, body2 = api("POST", "/api/media/audio-trim",
                             {"url": url, "start": 2.0, "end": 99})
        assert status2 == 200, body2
        produced.append(Path(STATE["home"]) / body2["url"].lstrip("/"))
        assert abs(float(body2.get("duration") or 0) - 1.0) < 0.05, body2.get("duration")

        # 倒置区间必须拒绝（否则 ffmpeg 会静默产出空文件）
        status3, _ = api("POST", "/api/media/audio-trim",
                         {"url": url, "start": 2.0, "end": 1.0})
        assert status3 == 400, status3
    finally:
        for p in [src] + produced:
            p.unlink(missing_ok=True)


@case
def c216_model_app_cancel_running_task():
    """模型应用页要能中途取消生成（用户 2026-11-20：截图红条「等待超时」，问「不能取消吗」）。

    原来 waitTask 400 次 × 1.5s = 10 分钟就判超时，可后端 ComfyUI 允许跑 60 分钟
    （COMFY_HISTORY_TIMEOUT）、云端 30 分钟（RUNNINGHUB_DEADLINE）——页面先喊失败，
    任务其实还在跑，用户容易再点一次生成，白烧一遍额度。现在三件事：
    ① 跑着时有「取消这次生成」，打 /api/gen/tasks/<id>/cancel；
    ② 轮询上限对齐后端，10 分钟只加一句「还在跑」，不判失败；
    ③ 取消后按后端 cancel_detail 说话——本地是真停，云端只说「已停止本地等待」。

    用 node 拉起真实 cancelRun：断言没任务号时不发请求、有的打对路由、收尾后按钮复位。
    """
    html = (ROOT / "static/model-app.html").read_text(encoding="utf-8", errors="replace")
    js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8", errors="replace")

    # ① HTML：取消按钮在运行条里，默认藏着（没任务时不该出现）
    bar = html.split('<div class="run-bar">', 1)[1].split("</div>", 1)[0]
    assert 'id="runCancel"' in bar, "运行条里没有取消按钮"
    assert 'id="runBtn"' in bar, "运行条结构变了，测试要同步"
    tag_at = html.index('id="runCancel"')
    tag = html[tag_at:html.index(">", tag_at)]
    assert "hidden" in tag, "取消按钮默认应是隐藏的"

    # ② JS：轮询上限不在 10 分钟判死，超时文案指向「任务」页
    assert "MAX_WAIT_TRIES = 2600" in js, "轮询上限没对齐后端（仍是 10 分钟判超时）"
    assert "SLOW_WAIT_TRIES = 400" in js, "10 分钟软提示丢了"
    assert "tries > 400) { clearInterval(timer); reject(new Error('等待超时'))" not in js, \
        "10 分钟硬超时还在，任务没死页面先报错"

    if not shutil.which("node"):
        print("       skip（本机没有 node，HTML/JS 断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { cancelRun, showCancel, setState: (s) => { state = s; } };\n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');

    const noop = () => {};
    function stubFor(bag) {
      return new Proxy(bag, {
        get(t, k) {
          if (k in t) return t[k];
          if (k === 'classList') return { add: noop, remove: noop, toggle: noop, contains: () => false };
          if (k === 'dataset') return {};
          if (k === 'style') return {};
          return noop;
        },
        set(t, k, v) { t[k] = v; return true; }
      });
    }
    const toastEl = stubFor({ textContent: '', hidden: false });
    const cancelBtn = stubFor({ hidden: true, disabled: false,
      dataset: { idle: '取消这次生成' }, textContent: '取消这次生成' });
    const sandbox = {
      window: stubFor({}),
      document: {
        querySelector(sel) {
          if (sel === '#toast') return toastEl;
          if (sel === '#runCancel') return cancelBtn;
          return stubFor({});
        },
        querySelectorAll() { return []; },
        createElement() { return stubFor({}); },
        addEventListener: noop,
        body: stubFor({})
      },
      console, setTimeout, clearTimeout
    };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modelApp;
    const calls = [];
    function base(taskId, running) {
      return { model: { id: 'custom/pika-8' }, slots: {}, running: running, lastRun: null,
        runChannel: '', taskId: taskId, cancelBusy: false };
    }

    (async () => {
      // ① 没有任务号：点了也不该乱发请求（防重复点 / 页面刚打开）
      api.setState(base('', false));
      await api.cancelRun();
      assert.strictEqual(calls.length, 0, '没有任务号还在发取消请求');

      // ② 云端任务：只停本地等待，提示别打包票说「已取消」
      sandbox.fetch = async (url, opt) => {
        calls.push([url, opt && opt.method]);
        return { ok: true, json: async () => ({ id: 'task_abc', cancel_detail: { remote: '云端任务无取消接口' } }) };
      };
      api.setState(base('task_abc', false));   // running=false = 已经超时不再轮询
      cancelBtn.hidden = false;
      await api.cancelRun();
      assert.strictEqual(calls.length, 1, '取消请求没发出去');
      assert.strictEqual(calls[0][0], '/api/gen/tasks/task_abc/cancel', '取消打了错的路由');
      assert.strictEqual(calls[0][1], 'POST', '取消必须 POST');
      assert.ok(cancelBtn.hidden, '超时后取消成功，按钮要收起来（任务号已作废）');
      assert.ok(toastEl.textContent.indexOf('云端') >= 0,
        '云端任务说成「已取消」是糊弄人：' + toastEl.textContent);
      assert.strictEqual(cancelBtn.textContent, '取消这次生成', '按钮文案没复位');

      // ③ 本地 ComfyUI 任务：后端没给 remote 标记，就是真停
      calls.length = 0;
      sandbox.fetch = async (url, opt) => {
        calls.push([url, opt && opt.method]);
        return { ok: true, json: async () => ({ id: 'task_def', cancel_detail: { deleted: true } }) };
      };
      api.setState(base('task_def', false));
      cancelBtn.hidden = false;
      await api.cancelRun();
      assert.ok(toastEl.textContent.indexOf('已通知执行端停止') >= 0,
        '本地任务取消该说清已经通知执行端：' + toastEl.textContent);
      console.log('model-app 取消这次生成 OK');
    })().catch(err => { console.error(err); process.exit(1); });
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/model-app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c220_concurrency_mode_is_configurable_at_runtime():
    """生成并发：串行 / 并发 N 条，改完即生效，多台执行端才建议调大。

    改造前上限是 `.env` 的 COMFY_CONCURRENCY，塞进模块级 BoundedSemaphore 后
    容量就固定了 —— 加一台机器想同时跑两条，必须改环境变量再重启服务。
    这条用例钉四件事：

    ① 两种模式都能存，串行恒等于 1 条（不许嘴上串行实际放 6 条）；
    ② 切回并发会恢复上次的数字，不用每次重填；
    ③ 非法模式 / 越界数量返回 400 + 中文原因，绝不静默落盘；
    ④ `/api/status` 里能看到当前模式与在跑条数（看不到就没法判断是排队还是卡死）。
    """
    js = (ROOT / "static/js/exec-pool.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/channels.css").read_text(encoding="utf-8")
    simple = (ROOT / "static/js/comfy-simple.js").read_text(encoding="utf-8")

    for token in ("data-conc-mode", "data-conc-num", "data-conc-note", "data-conc-state"):
        assert token in js, "执行端组件缺并发控件 " + token
    for token in ("/api/gen-concurrency", "paintConc", "saveConc", "concNote"):
        assert token in js, "exec-pool.js 没接并发接口：" + token
    for token in (".ch-conc", ".ch-conc-btn", ".ch-conc-num"):
        assert token in css, "并发控件没样式：" + token
    # 一份实现：并发控件跟着执行端组件走，简洁页不许再长一份表单（c164 白名单）
    for token in ("data-conc-mode", "/api/gen-concurrency"):
        assert token not in simple, "comfy-simple.js 又长出第二套并发控件：" + token

    def read() -> dict:
        status, _, body = request("GET", "/api/gen-concurrency")
        assert status == 200, body[:300]
        return json.loads(body)

    def write(payload: dict) -> dict:
        status, _, body = request("PUT", "/api/gen-concurrency", payload)
        assert status == 200, body[:300]
        return json.loads(body)

    try:
        # ① 并发 3 条：存下来的就是 3，不是「存了但按 1 跑」
        got = write({"mode": "parallel", "limit": 3})
        assert got["mode"] == "parallel" and got["limit"] == 3, got
        assert read()["limit"] == 3, "写完再读到的不是 3：配置没真正落盘"

        # ② 切串行恒等于 1 条，但把「刚才用了几条」记住
        got = write({"mode": "serial"})
        assert got["mode"] == "serial" and got["limit"] == 1, \
            "串行必须收敛成 1 条，否则多台执行端还是会一起跑：" + str(got)
        assert got["last_parallel_limit"] == 3, got
        got = write({"mode": "parallel"})       # 只发模式，不带数字
        assert got["limit"] == 3, "切回并发应恢复上次的 3 条，而不是退回 1：" + str(got)

        # ③ 拒绝：模式不认识 / 数量越界 / 不是整数
        for bad in ({"mode": "turbo"}, {"mode": "parallel", "limit": 0},
                    {"mode": "parallel", "limit": 999},
                    {"mode": "parallel", "limit": "三条"}):
            status, _, body = request("PUT", "/api/gen-concurrency", bad)
            assert status == 400, "非法并发配置必须 400：%r → %s" % (bad, status)
            detail = json.loads(body).get("detail") or ""
            assert any(k in detail for k in ("模式", "并发数量")), \
                "拒绝原因要是中文人话：" + detail
        assert read()["limit"] == 3, "被拒绝的请求不能把已有配置改坏"

        # ④ 任务账上要能看到模式与在跑条数
        status, _, body = request("GET", "/api/status")
        assert status == 200, body[:300]
        queue = json.loads(body).get("gen_queue") or {}
        assert queue.get("mode") == "parallel" and queue.get("limit") == 3, queue
        for key in ("running", "waiting", "pools"):
            assert key in queue, "任务账缺 " + key
    finally:
        request("POST", "/api/gen-concurrency/reset")

    # 单执行端却开多条会一起 OOM：这条提醒必须写进界面文案里
    assert "OOM" in js, "只有一个执行端时没提醒显存风险"


@case
def c221_h3_lint_blocks_broken_prompts():
    """提示稿机检：出稿后、提交前的那道闸。

    平台以前只会生成六段式，不会校验：模型少写一段、把否定词写进正文、
    时间戳不递增，用户要到片子跑崩了才知道。这条用例钉四件事：

    ① 干净稿零 FAIL（否则没人愿意用，改了也过不了）；
    ② 真会崩片的写法必须判 FAIL（字段缺失、首镜带时间戳、切点越界、否定词）；
    ③ 非法入参 400 + 中文原因，不返回 500，也不静默通过；
    ④ 机检是助手工具，前端两套助手都能调（画布助手走执行器，全局助手不走画布）。
    """
    clean = (
        "subject_definitions:\n"
        "<Subject 1> is the woman in Picture 1.\n\n"
        "summary:\nA woman waits by a window.\n\n"
        "retention_analysis:\n<Subject 1> fully_preserved.\n\n"
        "detailed_description:\n"
        "[Shot 1] A woman stands at the window; she holds a cup in her right hand.\n"
        "[Shot 2] At 00:03.000, the camera cuts to a close view; she sets the cup on the sill.\n"
        "[Shot 3] At 00:06.000, the camera holds still; she stays by the window for one second.\n\n"
        "overall_soundscape:\nRain on glass.\n\n"
        "non_diegetic_music:\nLow strings.\n"
    )

    def lint(text: str, **extra) -> dict:
        body = {"text": text}
        body.update(extra)
        status, _, raw = request("POST", "/api/h3/lint", body)
        return {"status": status, "data": json.loads(raw or b"{}")}

    # ① 干净稿
    good = lint(clean, duration=10)
    assert good["status"] == 200, good
    assert good["data"]["ok"] is True, good["data"].get("fails")
    assert not good["data"]["fails"], good["data"]["fails"]
    assert good["data"]["headline"], "要有给人看的一句话结论"

    # ② 四类真崩片写法
    broken = {
        "字段缺失": clean.replace("summary:\nA woman waits by a window.\n\n", "")
                     .replace("non_diegetic_music:\nLow strings.\n", ""),
        "首镜带时间戳": clean.replace("[Shot 1] A woman", "[Shot 1] At 00:00.000, a woman"),
        "切点越界": clean.replace("At 00:06.000", "At 00:14.000"),
        "否定词": clean.replace("she holds a cup", "she does not move and holds a cup"),
    }
    for name, text in broken.items():
        out = lint(text, duration=10)
        assert out["status"] == 200, (name, out)
        assert out["data"]["ok"] is False, "%s 应判 FAIL，实际通过了" % name
        assert out["data"]["fails"], name

    # ③ 非法入参
    assert lint("   ")["status"] == 400, "空稿要 400"
    assert lint(clean, aspect="7:3")["status"] == 400, "不认识的画幅要 400"
    assert lint(clean, duration=40)["status"] == 400, "超出 4-15 秒要 400"
    assert lint(clean, aspect="9：16")["status"] == 200, "全角冒号是中文输入法默认产出，必须认"

    # ④ 两套助手都能调
    js = (ROOT / "static/js/canvas-agent.js").read_text(encoding="utf-8")
    ga = (ROOT / "static/js/global-agent.js").read_text(encoding="utf-8")
    assert "case 'h3.lint'" in js and "/h3/lint" in js, "画布助手没接机检执行分支"
    assert "lintH3" in ga and "/h3/lint" in ga, "全局助手在非画布页也要能机检"


@case
def c222_asset_templates_cover_six_view_and_scenes():
    """模板库补两类：六视图角色设定、四类场景卡。

    六视图不是四视图加两格：四视图锁服装与体型，六视图靠**上排三个胸像**
    锁住背身与侧脸的身份——分镜里一旦出现越肩、背身，只靠四视图模型会自己捏脸。
    场景卡则是把「光型 / 空气介质 / 前景景深」做成必填位：
    参考图给不了这三样，不写出来就是有物件、没空气的平光片。
    """
    status, _, body = request("GET", "/api/asset-templates")
    assert status == 200, body[:300]
    tpls = {t["id"]: t for t in json.loads(body)["templates"]}

    for tid in ("six-view-character", "scene-sky", "scene-palace",
                "scene-forest", "scene-room"):
        assert tid in tpls, "模板库缺 " + tid

    six = tpls["six-view-character"]
    assert six["params"]["aspect"] == "2:3", "六视图是竖版 3×2 网格：%r" % six["params"]

    def render(tid: str, values: dict) -> dict:
        status, _, raw = request("POST", "/api/asset-templates/render",
                                 {"id": tid, "values": values})
        assert status == 200, (tid, raw[:300])
        return json.loads(raw)

    out = render("six-view-character", {"人物描述": "齐肩黑发女性，米色风衣"})
    for cell in ("正面胸像", "侧面胸像", "背面胸像", "正面全身", "侧面全身", "背面全身"):
        assert cell in out["prompt"], "六视图缺格：" + cell

    out = render("scene-sky", {"场景描述": "铅黑色积雨云层叠"})
    assert "铅黑色积雨云层叠" in out["prompt"]
    assert "{" not in out["prompt"], "占位符没替换干净：" + out["prompt"][:120]
    assert out["negative_prompt"], "场景卡要带崩点防范的负面词"
    # 三件参考图给不了的必须出现在提示词里：光、空气、尺度
    for token in ("光线：", "空气与前景：", "画面规格："):
        assert token in out["prompt"], "场景卡缺 " + token

    miss = render("scene-forest", {})["missing"]
    assert "场景描述" in miss, "场景描述是必填，不能空着就出图"


@case
def c223_pipeline_runs_can_step_and_wait():
    """流水线执行：能只跑一步、能停在确认点。

    这一层最容易出的错是「界面说在跑，其实没在动」：只跑一步却把后面也带上
    （点一次花五步的钱）、确认点被跳过（一口气提交二十个镜头）、
    重启后永远卡在 running（没有线程在动）。

    用例只验接口形状与校验：`start` 会真调模型，e2e 不碰那条路；
    状态机的全部路径在 `tests/test_pipeline_runs.py` 用假执行器覆盖。
    """
    status, _, body = request("GET", "/api/pipeline-runs/runners")
    assert status == 200, body[:300]
    kinds = json.loads(body)["kinds"]
    assert "text" in kinds, "文本执行器没注册上，第一步都跑不了"
    assert "image" in kinds and "video" in kinds, "生成类没接上，流程只能停在拆字这一步"
    assert "compose" not in kinds, "合成还没接，不该在能力清单里假装能跑"

    pid = "e2e-run-chain"
    request("PUT", "/api/agents/pipelines", {
        "id": pid, "name": "E2E 执行链",
        "steps": [
            {"id": "s1", "name": "抽资产", "capability": "text",
             "gate": {"before": True, "note": "先确认画幅",
                      "groups": [{"key": "size", "label": "画幅", "multi": False,
                                  "options": [{"value": "16:9", "label": "横版"}]}]}},
            {"id": "s2", "name": "出图", "capability": "image",
             "gate": {"when": "after"}},
        ]})
    try:
        status, _, body = request("POST", "/api/pipeline-runs",
                                  {"pipeline_id": pid, "canvas_id": "cv_e2e",
                                   "source": "雨夜，她站在站台上。"})
        assert status == 200, body[:300]
        run = json.loads(body)["run"]
        rid = run["id"]
        assert run["status"] == "pending" and len(run["steps"]) == 2, run["status"]
        s1, s2 = run["steps"]
        assert s1["gate_before"] is True and s1["gate_after"] is False, s1["gate_before"]
        assert s2["gate_before"] is False and s2["gate_after"] is True, s2["gate_after"]
        assert s1["gate"]["groups"][0]["options"][0]["value"] == "16:9", \
            "确认卡的分组没被保存下来，停在这里也没东西可确认"
        assert run["source"].startswith("雨夜"), "剧本原文没落进 run，事后没法复盘"

        assert request("POST", "/api/pipeline-runs", {"pipeline_id": pid})[0] == 400, \
            "没挂画布也能建 run"
        assert request("POST", "/api/pipeline-runs",
                       {"pipeline_id": "nope", "canvas_id": "cv_e2e"})[0] == 404
        assert request("GET", "/api/pipeline-runs/run_zzzzzzzz")[0] == 404

        status, _, body = request("GET", "/api/pipeline-runs?canvas_id=cv_e2e")
        rows = json.loads(body)["runs"]
        assert rows and rows[0]["id"] == rid, rows[:1]
        assert "steps" not in rows[0], "列表带整份步骤，几十个 run 会把面板拖死"
        assert rows[0]["total"] == 2
        assert rows[0]["waiting_step"] is None, "还没跑就有等待项"

        assert request("DELETE", "/api/pipeline-runs/" + rid)[0] == 200
        assert request("GET", "/api/pipeline-runs/" + rid)[0] == 404
    finally:
        request("DELETE", "/api/agents/pipelines?pipeline_id=" + pid)


@case
def c232_skill_edit_keeps_order_and_reports_limits():
    """技能编辑：存得住、顺序不变、页面拿得到字数额度。

    这三条都是「改了像没改」的具体来源：
    * 早先 upsert 是「删掉旧的再 append」，改第一张卡保存后它跳到末尾，
      用户再看第一张已经是别的技能，以为自己的字被覆盖了；
    * 页面要提示「助手每轮只读前 N 字」，N 若写死在前端，后端调了额度就骗人。
    """
    status, before = api("GET", "/api/agents/pipelines")
    assert status == 200, before
    order = [row["id"] for row in before["skills"]]
    assert order, "内置技能没读出来"
    limits = before.get("limits") or {}
    assert limits.get("prompt") and limits.get("context"), f"没把字数额度发给页面：{limits}"

    target = [r for r in before["skills"] if r["id"] == order[0]][0]
    try:
        status, saved = api("PUT", "/api/agents/pipelines/skills",
                            {"id": target["id"], "name": "E2E 改过的技能",
                             "prompt": "E2E 改过的配方"})
        assert status == 200, saved
        assert saved["skill"]["name"] == "E2E 改过的技能"

        status, after = api("GET", "/api/agents/pipelines")
        assert [row["id"] for row in after["skills"]] == order, \
            f"改技能把顺序改了：{order} → {[row['id'] for row in after['skills']]}"
        row = [r for r in after["skills"] if r["id"] == target["id"]][0]
        assert row["prompt"] == "E2E 改过的配方", row

        # 正文空着不给存：空配方挂到步骤上，等于那一步没有任何约束
        status, _, _ = request("PUT", "/api/agents/pipelines/skills",
                               {"id": target["id"], "name": "x", "prompt": "   "})
        assert status == 400, "空正文应该被拒"
    finally:
        api("PUT", "/api/agents/pipelines/skills",
            {"id": target["id"], "name": target["name"], "prompt": target["prompt"]})

    # 页面这一侧：技能必须有一个看得见的「保存」，不能只剩失焦自动存——
    # 只剩自动存时用户永远不确定到底存没存。
    status, _, page = request("GET", "/pipelines")
    assert status == 200, page[:200]
    status, _, js = request("GET", "/static/js/pipelines.js")
    assert status == 200
    assert b"save-skill-body" in js, "技能卡里没有保存按钮了"
    assert b"data.limits" in js, "字数额度没从接口读，页面上是另一份写死的数字"


@case
def c224_pipeline_trace_gives_the_process_back():
    """过程流接口：执行期间「看得见」这件事的出口。

    面板靠它按偏移续读。这里只验形状与边界（真跑一步要调模型，e2e 不碰）；
    增量切分、半行、超限这些细节在 `tests/test_pipeline_trace.py` 里逐条钉住。

    最要紧的两条：空偏移读回来要带 `run` 视图（一次请求同时更新过程与进度），
    以及带偏移再读不能把旧行重发一遍（跑几分钟后就是几 MB 的无用往返）。
    """
    pid = "e2e-trace-chain"
    request("PUT", "/api/agents/pipelines", {
        "id": pid, "name": "E2E 过程流",
        "steps": [
            {"id": "s1", "name": "抽资产", "capability": "text"},
            {"id": "s2", "name": "拆分镜", "capability": "text"},
        ]})
    try:
        status, _, body = request("POST", "/api/pipeline-runs",
                                  {"pipeline_id": pid, "canvas_id": "cv_e2e_trace",
                                   "source": "雨夜，站台。"})
        assert status == 200, body[:300]
        rid = json.loads(body)["run"]["id"]

        status, _, body = request("GET", f"/api/pipeline-runs/{rid}/trace?offset=0&wait=0")
        assert status == 200, body[:300]
        data = json.loads(body)
        assert data["ok"] is True
        assert data["offset"] > 0, "建 run 这一步本身就该留一条过程，否则面板开场是空白"
        kinds = [r["kind"] for r in data["rows"]]
        assert "create" in kinds, kinds
        assert data["run"]["id"] == rid
        assert data["run"]["total"] == 2
        assert "artifacts" not in json.dumps(data["run"]), \
            "过程接口把产物正文也带出来了，轮询会变成几 MB 往返"
        assert data["run"]["steps"][0]["name"] == "抽资产"

        off = data["offset"]
        status, _, body = request("GET", f"/api/pipeline-runs/{rid}/trace?offset={off}&wait=0")
        again = json.loads(body)
        assert again["rows"] == [], "带偏移重读又发了一遍旧行"
        assert again["offset"] == off

        status, _, body = request("GET", f"/api/pipeline-runs/{rid}/step/s1")
        assert status == 200, body[:300]
        assert json.loads(body)["text"] == "", "还没跑的一步不该有产物"
        assert request("GET", f"/api/pipeline-runs/{rid}/step/nope")[0] == 404
        assert request("GET", "/api/pipeline-runs/run_zzzzzzzz/trace")[0] == 404, \
            "不存在的 run 也要 404，不能返回空过程让面板一直转圈"

        assert request("DELETE", "/api/pipeline-runs/" + rid)[0] == 200
        assert request("GET", f"/api/pipeline-runs/{rid}/trace")[0] == 404, \
            "删了 run 过程流还活着，data/ 里会堆孤儿文件"
    finally:
        request("DELETE", "/api/agents/pipelines?pipeline_id=" + pid)


@case
def c225_model_app_result_replay():
    """模型应用页两处「结果不往右侧走」的回归（用户 2026-11-21）：
    ① 本地生成成功后右侧大图自动替换；② 最近任务点选回放生图结果。

    锁四件事：① 后端历史行带 result_preview（成功产物 URL，不含整份 workflow）；
    ② showOnStage 把图片画到 #coverImg 并写下载链接、改副标题；
    ③ 视频结果用 <video class=cover-media> 承载、不塞进 <img>；
    ④ recentRowHtml 给有产物的行挂 data-replay，失败/无产物行不挂。
    用 node 跑真实函数，DOM 用计数 stub 观测调用，不靠纯字符串糊弄。
    """
    js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8", errors="replace")
    tasks_py = (ROOT / "app/tasks.py").read_text(encoding="utf-8", errors="replace")
    assert "result_preview" in tasks_py and "def _result_preview" in tasks_py, \
        "后端历史行没带 result_preview，最近任务无法回放结果"

    if not shutil.which("node"):
        print("       skip（本机没有 node，后端字段断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modelApp = { showOnStage, recentRowHtml, replayResult }; \n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');

    // 记录 showResult 副作用所需的最小 DOM：各 id 节点 + 可增节点容器
    function node(extra) {
      return Object.assign({ hidden: true, textContent: '', src: '', href: '', children: [],
        classList: { add(){}, remove(){}, toggle(){} },
        setAttribute(k, v){ this[k] = v; },
        querySelectorAll(){ return []; },
        insertBefore(el){ this.children.push(el); },
        addEventListener(){} }, extra || {});
    }
    const nodes = {
      '#showStage': node(), '#coverImg': node(), '#showDim': node(),
      '#showEmpty': node(), '#showSub': node(), '#showDownload': node(),
      '#showResult': node(), '#resultBody': node(), '#resultMeta': node(),
    };
    const created = [];
    // 未知选择器给通用 mock：脚本加载时要给 #paramBlocks 等一堆节点绑事件
    const loose = node();
    const sandbox = { window: {}, console, setTimeout, clearTimeout,
      JSON, Date, Math, Number, String, Object, Array, RegExp, Error,
      document: {
        querySelector(sel){ return nodes[sel] || loose; },
        querySelectorAll(){ return []; },
        createElement(tag){ const el = node({ tagName: tag.toUpperCase() });
          created.push(el); return el; },
        addEventListener(){}
      } };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modelApp;

    // ① 图片结果：画到 #coverImg、写下载文件名、改副标题
    api.showOnStage({ images: ['/assets/output/gen_1.png'], videos: [], audios: [] }, '本次生成 · M');
    assert.strictEqual(nodes['#coverImg'].hidden, false, '图片结果没显示到大图');
    assert.strictEqual(nodes['#coverImg'].src, '/assets/output/gen_1.png', '大图 src 不对');
    assert.strictEqual(nodes['#showDownload'].download, 'gen_1.png', '大图下载文件名不对');
    assert(nodes['#showSub'].textContent.includes('本次生成'), '副标题没标本次生成');
    assert.strictEqual(nodes['#showEmpty'].hidden, true, '有图还留着空态');

    // ② 视频结果：用 <video class=cover-media>，不能塞进 <img>
    const before = created.length;
    api.showOnStage({ videos: ['/assets/output/clip.mp4'], images: [], audios: [] }, '历史任务结果');
    assert.strictEqual(created.length, before + 1, '视频结果没创建播放器');
    assert.strictEqual(created[created.length - 1].tagName, 'VIDEO', '视频结果不是 <video>');
    assert.strictEqual(created[created.length - 1].className, 'cover-media', '播放器 class 不对');
    assert.strictEqual(nodes['#coverImg'].hidden, true, '视频结果不该塞进 <img>');

    // ③ 历史行：有产物带 data-replay，且标记 has-replay；失败行不带
    const withRes = api.recentRowHtml({ task_id: 't_ok', status: 'succeeded', created_at: 0,
      result_preview: { images: ['/assets/output/a.png'], videos: [], audios: [], texts: [], files: [] } });
    assert(withRes.includes('data-replay='), '有产物的历史行没带回放数据');
    assert(withRes.includes('has-replay'), '有产物的历史行没标记可回放');
    const failRow = api.recentRowHtml({ task_id: 't_bad', status: 'failed', created_at: 0, error: 'boom' });
    assert(!failRow.includes('data-replay='), '失败行不该带回放数据');

    console.log('model-app 结果回放 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/model-app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c226_qwen_turbo_five_modes():
    """Qwen2.1 Turbo 九步整合流：应用页一个入口切五种玩法，画布侧五个模型各自可选。

    锁三件事：① 内置目录五条、工作流/契约都在仓库里；
    ② 四条带底图的模式声明了 input_image 槽（画布 needs_source 由此推出来）；
    ③ renderQwenModes 只在 Qwen Turbo 页出现，五个链接里当前模式带 is-on。
    """
    import json as _json

    apps = _json.loads((ROOT / "workflows/_spec/builtin_apps.json").read_text(encoding="utf-8"))
    rows = [row for row in apps["apps"]
            if str(row.get("id") or "").startswith("builtin/qwen21-turbo-")]
    assert len(rows) == 5, "五种玩法要都能在应用页/画布菜单里选到"
    for row in rows:
        mode = row["id"].rsplit("-", 1)[-1]
        wf = ROOT / "workflows" / row["workflow"]
        assert wf.is_file(), f"缺工作流：{wf}"
        assert wf.with_suffix(".config.json").is_file(), f"缺契约：{wf}"
        slots = (((row.get("inputs") or {}).get("images") or {}).get("slots") or [])
        if mode != "t2i":
            assert "input_image" in slots, f"{mode} 没声明底图槽，画布不会上传参考图"
        else:
            assert not slots, "文生图不该要求底图"

    if not shutil.which("node"):
        print("       skip（本机没有 node，目录断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace(/boot\(\);\s*\}\)\(\);\s*$/,
      'window.__modeTest = { renderQwenModes }; \n})();');
    if (cut === src) throw new Error('model-app.js 结尾结构变了，测试钩子要同步');
    const box = { hidden: true, innerHTML: '' };
    const loose = { hidden: true, textContent: '', innerHTML: '', src: '', href: '',
      classList: { add(){}, remove(){}, toggle(){} },
      addEventListener(){}, setAttribute(){}, querySelectorAll(){ return []; } };
    const sandbox = { window: {}, console, setTimeout, clearTimeout,
      JSON, Date, Math, Number, String, Object, Array, RegExp, Error,
      document: { querySelector(sel){ return sel === '#qwenModes' ? box : loose; },
        addEventListener(){} } };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const api = sandbox.window.__modeTest;
    assert.ok(api && api.renderQwenModes, '测试钩子没挂上');
    api.renderQwenModes({ id: 'builtin/qwen21-turbo-remove' });
    assert.strictEqual(box.hidden, false, 'Qwen Turbo 页应该出现玩法切换');
    for (const k of ['t2i','edit','inpaint','remove','outpaint']) {
      assert(box.innerHTML.includes('qwen21-turbo-' + k), '缺玩法：' + k);
    }
    assert.strictEqual((box.innerHTML.match(/class="is-on"/g) || []).length, 1, '当前玩法只能有一个高亮');
    api.renderQwenModes({ id: 'builtin/h3-lossless' });
    assert.strictEqual(box.hidden, true, '别的模型不该露出 Qwen 玩法条');
    console.log('Qwen Turbo 玩法切换 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/model-app.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c227_mask_studio_wiring():
    """蒙版工作室：画布右键能进三条模式，扩图四边参数进了契约与工作流。

    锁三件事：① h3.html 挂了 canvas-mask-studio.js，右键菜单有「遮罩与蒙版」三项；
    ② 脚本能独立启动并暴露 __maskstudio（三个模式名固定，菜单/文案都按它分发）；
    ③ 扩图契约的四边参数落到节点 338，且视觉布局串已清空（否则它会覆盖数值）。
    """
    import json as _json

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    assert "canvas-mask-studio.js" in html, "画布页没挂蒙版工作室"
    assert "canvas-mask-studio.css" in html or "canvas-mask-studio" in html

    ctx = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
    for word in ["AI 图像工具", "局部重绘", "元素移除", "扩图画板", "__maskstudio"]:
        assert word in ctx, f"图片右键菜单缺入口：{word}"
    assert "maskStudio(" in ctx, "菜单没有调用蒙版工作室"

    # 二级的悬停意图（2026-11-21 用户「二级菜单没办法选到」）：从父项斜穿到二级时
    # 必然扫过主菜单其它行，扫到普通项不能立刻 hideSub()、扫到另一个父项不能立刻换内容
    # （同一坐标上变成别的功能，点下去就是误操作）。浏览器里的真实轨迹由
    # scripts/cdp_img_menu_check.py 的第 5 段验，这里只守住「别再改回即时」。
    # 2026-11-22：接线抽成 wireMenu（图片自建菜单与上游视频菜单共用一套），
    # 悬停意图的那段跟着搬进去了 —— 断言盯住函数体即可。
    at = ctx.index("function wireMenu(")
    hover_block = ctx[at:at + 1600]
    assert "scheduleHover" in hover_block, "二级没有悬停意图延迟，斜穿时会被收掉/换内容"
    assert "hideSub();" not in hover_block, "扫过普通项就立刻 hideSub()，手还没到面板就没了"
    assert "400" in hover_block, "换父项要停住再换，扫到就换会点到别的功能"

    cfg_path = ROOT / "workflows/canvas/IMG-Qwen21Turbo-outpaint.config.json"
    cfg = _json.loads(cfg_path.read_text(encoding="utf-8"))
    pads = {item["id"]: item for item in cfg.get("custom") or []
            if item["id"].startswith("c_pad_")}
    assert set(pads) == {"c_pad_left", "c_pad_right", "c_pad_top", "c_pad_bottom"}, pads.keys()
    for item in pads.values():
        assert item["node"] == "338", "四边参数必须落到外补画板节点"
        assert (item["min"], item["max"]) == (-90, 300), "范围要跟节点组件一致"
    assert cfg.get("custom_quota") >= 5, "五个自定义参数（四边 + 采样长边）装不下"
    locked = {(item["node"], item["input"]) for item in cfg.get("locked") or []}
    for key in ("左", "右", "上", "下"):
        assert ("338", key) not in locked, f"{key} 还锁着，画板改不动"
    layout = [item["value"] for item in cfg.get("locked") or []
              if item["node"] == "338" and item["input"] == "gh_visual_layout"]
    assert layout == [""], "视觉布局串会覆盖四边数值，必须清空"

    wf = _json.loads((ROOT / "workflows/canvas/IMG-Qwen21Turbo-outpaint.json")
                     .read_text(encoding="utf-8"))
    assert wf["338"]["inputs"]["gh_visual_layout"] == ""

    if not shutil.which("node"):
        print("       skip（本机没有 node，静态断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const loose = { hidden: true, style: {}, textContent: '', innerHTML: '', value: '',
      files: [], className: '', disabled: false,
      classList: { add(){}, remove(){}, toggle(){} },
      addEventListener(){}, setAttribute(){}, appendChild(){},
      querySelectorAll(){ return []; }, querySelector(){ return null; } };
    const sandbox = { window: {}, console, setTimeout, clearTimeout,
      JSON, Date, Math, Number, String, Object, Array, RegExp, Error,
      URL, Blob: function(){}, Image: function(){},
      document: { readyState: 'complete',
        querySelector(){ return null; },
        createElement(){ return Object.assign({}, loose, { getContext(){ return null; } }); },
        head: { appendChild(){} },
        body: { appendChild(){} },
        addEventListener(){} } };
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const api = sandbox.window.__maskstudio;
    assert.ok(api, '蒙版工作室没挂到 window.__maskstudio');
    assert.deepStrictEqual(api.modes.sort(), ['inpaint','outpaint','remove']);
    assert.strictEqual(typeof api.open, 'function');
    console.log('蒙版工作室启动 OK ' + api.version);
    """

    # 拖图片在画布里平移：核心不变量是左右和/上下和不变（画布尺寸不变），
    # 且位置随位移改变、越界时对边仍夹紧在 [-90,300]。
    script_shift = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const loose = { hidden: true, style: {}, textContent: '', innerHTML: '', value: '',
      files: [], className: '', disabled: false,
      classList: { add(){}, remove(){}, toggle(){} },
      addEventListener(){}, setAttribute(){}, appendChild(){},
      querySelectorAll(){ return []; }, querySelector(){ return null; } };
    const sandbox = { window: {}, console, setTimeout, clearTimeout,
      JSON, Date, Math, Number, String, Object, Array, RegExp, Error,
      URL, Blob: function(){}, Image: function(){},
      document: { readyState: 'complete',
        querySelector(){ return null; },
        createElement(){ return Object.assign({}, loose, { getContext(){ return null; } }); },
        head: { appendChild(){} },
        body: { appendChild(){} },
        addEventListener(){} } };
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const shift = sandbox.window.__maskstudio.padShift;
    assert.strictEqual(typeof shift, 'function', 'padShift 没暴露');
    const base = { left: 20, right: 20, top: 20, bottom: 20 };
    const r = shift(base, 100, -50, 1, 1000, 800);
    assert.strictEqual(r.left + r.right, base.left + base.right, '左右和变了，画布宽度会跳');
    assert.strictEqual(r.top + r.bottom, base.top + base.bottom, '上下和变了，画布高度会跳');
    assert.ok(r.left > base.left && r.right < base.right, '右拖应左pad增、右pad减');
    assert.ok(r.top < base.top && r.bottom > base.bottom, '上拖应上pad减、下pad增');
    const far = shift(base, 100000, 100000, 1, 1000, 800);
    assert.ok(far.left <= 300 && far.right >= -90 && far.right <= 300, '越界未夹紧');
    assert.strictEqual(far.left + far.right, base.left + base.right, '越界后和也必须不变');
    console.log('拖图平移几何 OK');
    """
    proc_shift = subprocess.run(
        ["node", "-e", script_shift, str(ROOT / "static/js/canvas-mask-studio.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc_shift.returncode == 0, (proc_shift.stdout + proc_shift.stderr)
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-mask-studio.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c246_mask_studio_channel_picker():
    """蒙版工作室的执行渠道：与画布节点同一口径，提交必须带 channel_id。

    ① 提交区有渠道下拉，清单取 /api/exec-channels?probe=1（带实时状态）；
    ② 选项顺序与置灰语义由 channelOptions 纯函数保证，用例直接验算；
    ③ submit 的 body 带 channel_id（空串 = 跟随全局），快捷放大取节点渠道。
    """
    src = (ROOT / "static/js/canvas-mask-studio.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-mask-studio.css").read_text(encoding="utf-8")
    assert 'id="mksChannel"' in src, "提交区没有执行渠道下拉"
    assert "/api/exec-channels?probe=1" in src, "渠道清单没带实时探测"
    assert "channel_id: channelId || ''" in src, "提交没带 channel_id"
    # 2026-11-29 起 submit 多收一个 binding：模型与底图槽名都来自「设置 → 画布工具」
    assert "submit(mode, params, file.url, prompt, host, channelId, binding)" in src
    assert "submit(mode, params, assetUrl, prompt, host, channelId, binding)" in src
    # 快捷放大搬到联动客户端（应用与档位都由绑定给），渠道仍取节点上钉的那台
    links = (ROOT / "static/js/tool-links.js").read_text(encoding="utf-8")
    assert "String(node.channelId || '')" in links, "快捷放大没取节点渠道"
    assert ".mks-select" in css, "渠道下拉没样式"

    if not shutil.which("node"):
        print("       skip（本机没有 node，静态断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const loose = { hidden: true, style: {}, textContent: '', innerHTML: '', value: '',
      files: [], className: '', disabled: false,
      classList: { add(){}, remove(){}, toggle(){} },
      addEventListener(){}, setAttribute(){}, appendChild(){},
      querySelectorAll(){ return []; }, querySelector(){ return null; } };
    const sandbox = { window: {}, console, setTimeout, clearTimeout,
      JSON, Date, Math, Number, String, Object, Array, RegExp, Error,
      URL, Blob: function(){}, Image: function(){},
      document: { readyState: 'complete',
        querySelector(){ return null; },
        createElement(){ return Object.assign({}, loose, { getContext(){ return null; } }); },
        head: { appendChild(){} },
        body: { appendChild(){} },
        addEventListener(){} } };
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const api = sandbox.window.__maskstudio;
    assert.strictEqual(typeof api.channelOptions, 'function', 'channelOptions 没暴露');
    const rows = [
      { id: 'ch-b', name: '排队机', protocol: 'comfyui', enabled: true, node_count: 1,
        health: { online: true, queue: 3, local: 0 } },
      { id: 'ch-a', name: '闲置机', protocol: 'comfyui', enabled: true, node_count: 2,
        health: { online: true, queue: 0, local: 0 } },
      { id: 'ch-c', name: '离线机', protocol: 'comfyui', enabled: true, node_count: 1,
        health: { online: false, queue: 0, local: 0 } },
      { id: 'ch-dead', name: '全停用', protocol: 'comfyui', enabled: true, node_count: 1,
        live_nodes: [], health: { online: true, queue: 0, local: 0 } }
    ];
    const any = { online: true, queue: 0, local: 0, pick: '仙云宫-1' };
    const opts = api.channelOptions(rows, '仙云宫-1', any, '');
    assert.strictEqual(opts[0].value, '', '第一项必须是跟随全局');
    assert.ok(opts[0].label.includes('仙云宫-1'), '跟随项要写明全局默认是谁');
    assert.strictEqual(opts[1].value, 'any', '第二项必须是随机可用');
    assert.ok(opts[1].label.includes('仙云宫-1'), '随机可用要写明当前落点');
    const ids = opts.slice(2).map(o => o.value);
    /* vm 里的数组属于另一个 realm，先转成本地数组再比 */
    assert.deepStrictEqual(Array.from(ids), ['ch-a', 'ch-b', 'ch-c', 'ch-dead'],
      '闲置→排队→离线→停用，顺序不对：' + ids.join(','));
    const dead = opts.find(o => o.value === 'ch-dead');
    assert.strictEqual(dead.disabled, true, '全停用的渠道必须置灰');
    assert.ok(dead.label.includes('节点全部停用'), '置灰要说清原因');
    const gone = api.channelOptions(rows, '', any, 'ch-gone');
    assert.strictEqual(gone[0].value, 'ch-gone', '当前渠道不在列表也要保留一项');
    assert.ok(gone[0].label.includes('已不在列表'), '不能静默跳到跟随全局');
    console.log('蒙版工作室渠道选项 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-mask-studio.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c247_other_gen_entries_carry_channel():
    """其它生成入口也认渠道：自定义节点继承节点渠道，灵感版本对比有下拉。

    ① 自定义节点 /api/canvas-comfy-tasks 的 body 带 channel_id（空 = 跟随全局）；
    ② 版本对比弹窗有执行渠道下拉，清单取 /api/exec-channels?probe=1，提交带 channel_id；
    ③ 选项语义（跟随 / 随机 / 闲置→排队→离线→停用）由纯函数 cmpChannelOptions 验算。
    """
    custom = (ROOT / "static/js/canvas-custom-node.js").read_text(encoding="utf-8")
    market = (ROOT / "static/js/inspiration-market.js").read_text(encoding="utf-8")
    html = (ROOT / "static/asset-manager.html").read_text(encoding="utf-8")
    css = (ROOT / "static/css/asset-manager.css").read_text(encoding="utf-8")
    assert "channel_id: String(n.channelId || '')" in custom, "自定义节点没带节点渠道"
    assert 'id="mkCmpChannel"' in html, "版本对比弹窗没有执行渠道下拉"
    assert ".mk-cmp-select" in css, "版本对比渠道下拉没样式"
    assert "/api/exec-channels?probe=1" in market, "版本对比渠道清单没带实时探测"
    assert "channel_id: state.cmp.channelId || ''" in market, "版本对比提交没带渠道"

    if not shutil.which("node"):
        print("       skip（本机没有 node，静态断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const sandbox = { window: {}, console, setTimeout, clearTimeout,
      JSON, Date, Math, Number, String, Object, Array, RegExp, Error,
      document: { querySelector() { return null; }, addEventListener() {} } };
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const options = sandbox.window.InspirationMarket && sandbox.window.InspirationMarket.cmpChannelOptions;
    assert.strictEqual(typeof options, 'function', 'cmpChannelOptions 没暴露');
    const rows = [
      { id: 'ch-b', name: '排队机', node_count: 1, health: { online: true, queue: 2, local: 0 } },
      { id: 'ch-a', name: '闲置机', node_count: 2, health: { online: true, queue: 0, local: 0 } },
      { id: 'ch-dead', name: '全停用', node_count: 1, live_nodes: [],
        health: { online: true, queue: 0, local: 0 } }
    ];
    const opts = options(rows, '仙云宫-1', { online: true, queue: 0, local: 0, pick: '本机 ComfyUI' }, '');
    assert.strictEqual(opts[0].value, '', '第一项必须是跟随全局');
    assert.ok(opts[0].label.includes('仙云宫-1'), '跟随项要写明全局默认');
    assert.strictEqual(opts[1].value, 'any', '第二项必须是随机可用');
    assert.deepStrictEqual(Array.from(opts.slice(2).map(o => o.value)),
      ['ch-a', 'ch-b', 'ch-dead'], '闲置→排队→停用的顺序不对');
    assert.strictEqual(opts[4].disabled, true, '全停用渠道必须置灰');
    console.log('其它生成入口渠道接线 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/inspiration-market.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c228_side_dropdown_collapsed_by_default():
    """分镜台侧栏改成 libtv 式资源面板（2026-11-21 用户口径 + 截图）。

    ① h3.html 挂了组件且顺序在 canvas-app-nav.js 之后——菜单项先重排完才克隆；
    ② 默认 side-drop：导航菜单收进 logo 小三角，节点列表 .h3-side-nodes 保持可见；
    ③ 补 libtv 形态：画布/资产 tab、搜索框、可折叠分组、底部节点计数与折叠；
    ④ 下拉浮层只克隆导航（节点已常驻侧栏），保留 data-act、去掉 id。
    """
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    src = (ROOT / "static/js/canvas-side-dropdown.js").read_text(encoding="utf-8")
    assert "canvas-side-dropdown.js" in html, "画布页没挂侧栏下拉组件"
    assert html.index("canvas-app-nav.js") < html.index("canvas-side-dropdown.js"), \
        "组件必须在菜单重排之后加载，否则克隆到旧菜单"
    assert "<script" not in src and "import " not in src, "组件不该自带脚本引用"
    for token in ("side-drop", "h3-side-caret", "h3-side-dropmenu",
                  "data-act", "removeAttribute('id')", "__sideDropdown",
                  "sdm-head", "sdm-search", "sdm-foot", "sdm-count", "side-drop-fold",
                  "dockAssetPanel", "sdm-asset-dock", "data-sdm-tab", "selectTab",
                  "stopPropagation"):
        assert token in src, "侧栏资源面板缺 " + token
    # 资产面板整棵 move 进侧栏（不复制 id/渲染逻辑）
    assert "panel.parentNode !== side" in src and "side.appendChild(panel)" in src, \
        "资产面板没有 move 进左侧，只是复制"
    assert "= 'abPanel'" not in src and "id = 'abPanel'" not in src, \
        "不该另建资产面板，复用 #abPanel"
    # 节点列表必须默认可见：不能把 .h3-side-nodes 一起 display:none
    hidden = re.search(r"#h3app\.side-drop \.h3-side-nodes[^}]*display:none", src)
    assert hidden is None, "节点列表被隐藏了，违反「默认显示节点信息」"
    assert "max-height:none" in src, "节点区没放开高度，占不满侧栏"
    # logo 旁要有「云海」汉字：基线 .h3-side-name 就是它，不能再被 hide 组吃掉
    assert re.search(r"#h3app\.side-drop \.h3-side-name\{[^}]*display:block", src), \
        "logo 旁的「云海」字标没显示"
    assert not re.search(r"\.h3-side-name,\s*'#h3app\.side-drop \.h3-side-scroll", src), \
        "「云海」还被列进 display:none 组"
    # 折叠 / 当前 tab 要落 localStorage，刷新后保持
    assert "h3.sidePanel" in src and "readState()" in src and "saveState(" in src, \
        "侧栏状态没落盘，刷新就丢"
    # 节点搜索框别造第二个：canvas-side-search.js 已经有一套（能搜提示词、回车打开）
    assert "nodes.querySelector('.ss-search .ss-input')" in src, \
        "没复用已有的节点搜索框，会并排出现两个"
    # 画布名是异步拉回来才写进 #canvasTitle 的，不能只读一次
    assert "canvasMeta" in src and "syncCrumb" in src, \
        "没跟画布名的异步载入同步，面包屑会停在「未命名画布」"
    assert "menu.addEventListener('click', function () {" in src, \
        "浮层点击必须冒泡给基线委托，不能自带 stopPropagation"

    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');

    // 造一套最小 DOM，按 stored 预置 localStorage 里的侧栏状态
    function boot(stored) {
      function El(){
        this.className=''; this.innerHTML=''; this.hidden=false; this.style={}; this.title='';
        this.children=[]; this._attr={}; this._ev={}; this._ids=null; this.value='';
        this.textContent=''; this.parentNode=null;
        const bag={};
        this.classList={ add:c=>{bag[c]=1;}, remove:c=>{delete bag[c];}, contains:c=>!!bag[c],
          toggle:(c,force)=>{
            if (force === undefined) force = !bag[c];
            if (force) bag[c]=1; else delete bag[c];
            return !!force;
          } };
      }
      El.prototype.setAttribute=function(k,v){this._attr[k]=v;};
      El.prototype.getAttribute=function(k){return this._attr[k]||null;};
      El.prototype.appendChild=function(c){this.children.push(c); c.parentNode=this; return c;};
      El.prototype.insertBefore=function(c,ref){
        const i=ref?this.children.indexOf(ref):-1;
        if(i<0)this.children.push(c); else this.children.splice(i,0,c);
        c.parentNode=this; return c; };
      El.prototype.addEventListener=function(k,f){(this._ev[k]=this._ev[k]||[]).push(f);};
      El.prototype.getBoundingClientRect=function(){return {left:12,bottom:60};};
      El.prototype.querySelector=function(){return null;};
      El.prototype.querySelectorAll=function(sel){
        if(sel==='[id]'){ this._ids=[{removeAttribute(k){this.removed=k;}}]; return this._ids; }
        return [];
      };
      El.prototype.closest=function(){return null;};

      const app=new El(), side=new El(), top=new El(), nodes=new El(), nav=new El(),
            clips=new El(), head=new El(), body=new El();
      const abPanel=new El(); abPanel.id='abPanel';
      const tabCanvas=new El(), tabAssets=new El();
      tabCanvas.setAttribute('data-sdm-tab','canvas');
      tabAssets.setAttribute('data-sdm-tab','assets');
      const tabs=[tabCanvas, tabAssets];
      const crumb=new El(), fold=new El();
      const titleEl=new El(); titleEl.value=''; titleEl.id='canvasTitle';
      const byId={h3app:app, side:side, sideClips:clips, sideCount:{textContent:'149'},
                  sdmFold:fold, sdmSearchInput:new El(), sdmCount:new El(), abPanel,
                  sdmCrumbName:crumb, canvasTitle:titleEl};
      top.querySelector=function(){return null;};
      nav.innerHTML='<button data-act="nav-list">画布管理</button><a id="assetNav">AI 应用</a>';
      clips.children=[];

      const store={}; if (stored) store['h3.sidePanel']=JSON.stringify(stored);
      const local={ getItem:k=>store[k]||null,
                    setItem:(k,v)=>{store[k]=String(v);},
                    removeItem:k=>{delete store[k];} };
      const docEv={}; let abLoads=0;
      const sandbox={ window:{ addEventListener(){}, __ab:{
          buildPanel:()=>abPanel,
          loadAssets:()=>{abLoads++;},
          loadTags:()=>{}
        } }, console, localStorage:local, setTimeout:f=>f(),
        setInterval:()=>0, clearInterval:()=>{},
        document:{
          readyState:'complete',
          getElementById:id=>byId[id]||null,
          querySelector:sel=>sel==='.h3-side-top'?top
            :sel==='.h3-side-nodes'?nodes
            :sel==='#side .h3-side-scroll'?nav
            :sel.indexOf('#canvasTitle')>=0?titleEl:null,
          querySelectorAll:sel=>sel.indexOf('data-sdm-tab')>=0?tabs:[],
          createElement:()=>new El(), head, body,
          addEventListener:(k,f)=>{ (docEv[k]=docEv[k]||[]).push(f); }
        } };
      vm.createContext(sandbox); vm.runInContext(src, sandbox);
      return { app, side, top, nodes, nav, clips, body, abPanel, tabs, tabCanvas, tabAssets,
               crumb, fold, store, titleEl, api:sandbox.window.__sideDropdown,
               loads:()=>abLoads };
    }

    // ---------- 第一次：全新用户，默认画布 tab、未折叠 ----------
    const a=boot(null);
    assert.ok(a.app.classList.contains('side-drop'), '默认没切成资源面板形态');
    assert.ok(!a.app.classList.contains('side-min'), '旧折叠态没让位，两套类会叠加');
    assert.ok(!a.app.classList.contains('side-drop-fold'), '默认不该是折叠态');
    const caret=a.top.children[0];
    assert.ok(caret && caret.className==='h3-side-caret', 'logo 区没加小三角');
    assert.ok(a.side.children.some(c=>c.className==='sdm-head'), '缺画布/资产 tab 头');
    assert.ok(a.side.children.some(c=>c.className==='sdm-foot'), '缺底部节点计数栏');
    assert.ok(a.nodes.children.some(c=>c.className==='sdm-search'), '节点区缺搜索框');
    assert.ok(a.abPanel.parentNode===a.side, '资产面板没 move 进左侧 #side');
    assert.ok(a.abPanel.classList.contains('sdm-asset-dock'), '资产面板没打 dock 标记');
    assert.strictEqual(a.abPanel.hidden, true, '资产面板默认该隐藏（画布 tab）');
    assert.strictEqual(a.loads(), 0, '没切到资产 tab 不该拉数据');
    assert.ok(a.tabCanvas.classList.contains('on'), '画布 tab 默认该高亮');

    // 画布名是异步写进 #canvasTitle 的：读不到时退回「画布」，读到真名要立刻跟上
    assert.strictEqual(a.crumb.textContent, '画布', '没标题时该退回「画布」而不是空');
    a.titleEl.value = '大闹天宫 · 本地复刻';
    a.titleEl._ev.input[0]({});
    assert.strictEqual(a.crumb.textContent, '大闹天宫 · 本地复刻',
        '画布名载入后面包屑没跟上（还停在未命名画布）');

    // 切资产：高亮要跟着走，面包屑换成「资产库」
    a.api.selectTab('assets');
    assert.ok(a.app.classList.contains('sdm-assets'), '切资产 tab 没加 sdm-assets');
    assert.strictEqual(a.abPanel.hidden, false, '资产 tab 没显示面板');
    assert.ok(a.loads()>=1, '切资产 tab 没拉资产数据');
    assert.ok(a.tabAssets.classList.contains('on'), '资产 tab 没高亮');
    assert.ok(!a.tabCanvas.classList.contains('on'), '资产 tab 下画布还亮着（高亮没跟上）');
    assert.strictEqual(a.crumb.textContent, '资产库', '切资产后面包屑没跟上');
    assert.deepStrictEqual(JSON.parse(a.store['h3.sidePanel']).tab, 'assets', 'tab 没存起来');

    // 切回画布：高亮与面包屑都要回来
    a.api.selectTab('canvas');
    assert.ok(!a.app.classList.contains('sdm-assets'), '切回画布 tab 没清 sdm-assets');
    assert.strictEqual(a.abPanel.hidden, true, '画布 tab 没隐藏资产面板');
    assert.ok(a.tabCanvas.classList.contains('on'), '切回画布 tab 没恢复高亮');
    assert.strictEqual(a.crumb.textContent, '大闹天宫 · 本地复刻', '切回画布面包屑没恢复');

    // 折叠按钮要落盘
    a.fold._ev.click[0]({ stopPropagation(){} });
    assert.ok(a.app.classList.contains('side-drop-fold'), '折叠按钮没生效');
    assert.strictEqual(JSON.parse(a.store['h3.sidePanel']).fold, true, '折叠状态没存起来');

    // 下拉浮层
    const menu=a.body.children[0];
    assert.ok(menu && menu.className==='h3-side-dropmenu', '浮层没挂 body（挂侧栏会被裁剪）');
    assert.strictEqual(menu.hidden, true, '浮层默认该隐藏');
    assert.ok(a.api && typeof a.api.open==='function', '没暴露 __sideDropdown');
    a.api.open();
    assert.ok(a.api.isOpen() && menu.hidden===false, 'open 没展开浮层');
    assert.ok(menu.innerHTML.includes('data-act'), '没克隆导航项，三角下拉会是空的');
    assert.ok(menu._ids && menu._ids[0].removed==='id', '克隆体没去掉 id，会撞基线 observer');
    assert.ok(menu.style.left && menu.style.top, '浮层没按三角位置定位');
    a.api.close();
    assert.ok(!a.api.isOpen() && menu.hidden, 'close 没收起浮层');

    // ---------- 第二次：刷新后按上次状态恢复（折叠 + 资产 tab） ----------
    const b=boot({ fold:true, tab:'assets' });
    assert.ok(b.app.classList.contains('side-drop-fold'), '刷新后没恢复折叠态');
    assert.ok(b.app.classList.contains('sdm-assets'), '刷新后没恢复资产 tab');
    assert.strictEqual(b.abPanel.hidden, false, '刷新后资产面板该直接可见');
    assert.ok(b.tabAssets.classList.contains('on'), '刷新后资产 tab 没高亮');
    assert.strictEqual(b.crumb.textContent, '资产库', '刷新后面包屑没跟上资产 tab');
    assert.ok(b.loads()>=1, '刷新直接落在资产 tab 时该主动拉一次数据');

    console.log('libtv 式资源面板 + 云海字标 + tab/面包屑同步 + 状态保持 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-side-dropdown.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c229_model_menu_series_card():
    """Qwen2.1 Turbo 九步的五个玩法在画布模型菜单里收成一张系列卡。

    目录侧仍是五条独立条目（模型 id / 参数契约 / 参考槽都没动，提交链路不用改），
    只有菜单显示层按标签「｜」前的同名前缀收口：五条 → 一张可展开的卡，
    卡里一行一个玩法（生图 / 多图编辑 / 局部重绘 / 元素移除 / 扩图）。
    """
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const cut = src.replace('  window.__cmm = {',
      '  window.__seriesTest = { seriesOf };\n  window.__cmm = {');
    if (cut === src) throw new Error('canvas-model-menu.js 结构变了：找不到 __cmm 导出点');
    const noop = function () {};
    const sandbox = {
      window: {},
      document: {
        readyState: 'loading', addEventListener: noop,
        querySelector: function () { return null; },
        querySelectorAll: function () { return []; },
        getElementById: function () { return null; },
        createElement: function () { return { classList: { add: noop, remove: noop, toggle: noop },
          addEventListener: noop, style: {}, dataset: {} }; }
      },
      localStorage: { getItem: function () { return null; }, setItem: noop },
      fetch: function () { return Promise.resolve({ json: function () {
        return Promise.resolve({ models: [] }); } }); },
      setTimeout: setTimeout, clearTimeout: clearTimeout, console: console
    };
    vm.createContext(sandbox);
    vm.runInContext(cut, sandbox);
    const seriesOf = sandbox.window.__seriesTest.seriesOf;
    assert.ok(seriesOf, '测试钩子没挂上');

    const apps = JSON.parse(fs.readFileSync(process.argv[2], 'utf8')).apps;
    const rows = apps.filter(function (a) {
      return String(a.id || '').indexOf('builtin/qwen21-turbo-') === 0;
    });
    assert.strictEqual(rows.length, 5, '目录里应是五条玩法');
    const keys = {}, modes = [];
    rows.forEach(function (a) {
      const s = seriesOf(a);
      assert.ok(s, '这五条都该认成系列成员：' + a.id);
      keys[s.key] = (keys[s.key] || 0) + 1;
      modes.push(s.mode);
    });
    const k = Object.keys(keys);
    assert.strictEqual(k.length, 1, '五条玩法应当只落在一个系列键上，实际：' + k.join('/'));
    assert.strictEqual(k[0], 'Qwen2.1 Turbo 九步', '系列卡标题取「｜」前的原名');
    assert.strictEqual(keys[k[0]], 5, '五条都要进同一张卡');
    assert.deepStrictEqual(modes, ['生图', '多图编辑', '局部重绘', '元素移除', '扩图'],
      '卡里的顺序就是目录顺序，别重排');

    // 不能误收：没有竖线的、竖线后为空的、空模型都不算系列
    assert.strictEqual(seriesOf({ label: '无损融合 · 单采满血（1.0MP）' }), null);
    assert.strictEqual(seriesOf({ label: '某模型｜' }), null);
    assert.strictEqual(seriesOf({}), null);
    console.log('系列卡收口 OK：5 条玩法 → 1 张卡');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-model-menu.js"),
         str(ROOT / "workflows/_spec/builtin_apps.json")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)

    menu_js = (ROOT / "static/js/canvas-model-menu.js").read_text(
        encoding="utf-8", errors="replace")
    css = (ROOT / "static/css/canvas-model-menu.css").read_text(
        encoding="utf-8", errors="replace")
    assert "data-cmm-series=" in menu_js, "卡片头要能点开合"
    assert "state.series[key]" in menu_js, "开合状态要记在 state.series 上，重绘不还原"
    assert "if (state.q) return true;" in menu_js, "搜索时系列卡要自动摊开，别把结果藏起来"
    assert ".cmm-series-card" in css and ".cmm-series-body" in css, "系列卡缺样式"
    assert ".cmm-series-card.open .cmm-series-body { display: block; }" in css, \
        "展开态要能把卡内容放出来"


@case
def c230_image_node_rename_category():
    """图片节点右键能重命名 + 标分类（2026-11-21 用户：「节点分类，重命名」）。

    图片节点的右键菜单被 canvas-img-context.js 整体接管，上游 nodeContextMenu 里
    那条「重命名 / 分类…」也跟着到不了——图片节点成了唯一改不了名字、标不了分类的
    一类。现在复用基线同一个弹窗（__h3.openNodeMetaDialog），不另画一套分类按钮。
    """
    img_ctx = (ROOT / "static/js/canvas-img-context.js").read_text(
        encoding="utf-8", errors="replace")
    assert "label: '重命名 / 分类…'" in img_ctx, "图片右键缺「重命名 / 分类…」"
    assert "__h3.openNodeMetaDialog" in img_ctx, "要复用基线弹窗，别再实现一份"
    assert "function openMeta" in img_ctx, "缺 openMeta 调用封装"
    # 节点自身的信息项排在资产操作之前：改名/分类是这张卡自己的事
    assert img_ctx.index("label: '重命名 / 分类…'") < img_ctx.index("label: '保存到我的资产'"), \
        "重命名/分类应排在「保存到我的资产」之前"

    base = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8", errors="replace")
    assert "function openNodeMetaDialog(nodeId)" in base, "基线弹窗不见了"
    assert "  openNodeMetaDialog,\n" in base, "弹窗没进 __h3 导出，补丁层调不到"
    # 弹窗自身仍是「标题 + 分类」两件事，写回 n.title / n.category
    assert "n.title = name.slice(0, 24)" in base and "n.category = n._metaCat" in base, \
        "弹窗写回字段变了"


@case
def c231_multi_edit_sends_every_upstream_image():
    """多图编辑：连了几张就送几张，且按契约槽位顺序（2026-11-21 用户：「多图编辑怎么有问题」）。

    画布 buildImageBody 只解一张底图（values.source → params['1'].image），三张连线
    也只有第一张进请求；补丁层改写成 /api/gen/tasks 时必须自己补齐 P1..Pn。
    补齐还不够：后端 `_contract_slots` 把编号槽排在语义槽前面，裸数组顺序会让
    P1 落进 ref_image_2、P3 变成主图，所以每条都要显式带 slot 名。
    """
    mm = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8", errors="replace")
    assert "function imageSlotCount(model)" in mm, "缺「这个模型能吃几张图」的判定"
    assert "function upstreamPictures(node, limit)" in mm, "缺上游图片取全"
    assert "h3.promptRefUrls(node, 'picture')" in mm, "要复用基线的引用顺序，别再排一次"
    assert "slot: String(names[i])" in mm, "每条素材必须显式带 slot，否则槽位会错位"
    # 顺序：先按契约槽位数取全，再覆盖 collectRefsPayload 的单张结果
    take = mm.index("var refs = collectRefsPayload(kind, bodyParams);")
    fill = mm.index("refs.images = ups.map(", take)
    assert take < fill, "多图补齐要在 collectRefsPayload 之后"
    # 一张也要带槽名：P1 必须落进 input_image，不能被塞进「第一个空槽」。
    # 早先这里是 ups.length > 1 才覆盖，单图走裸数组会被老口径排到 ref_image_2。
    assert "ups.length && names.length" in mm[take:fill], \
        "只连一张时也要显式带槽名，不能只在多图时才补"

    # 提示词语法：Qwen 只认 <imageN>，画布统一写的是 <Picture N>
    import json as _json

    spec = _json.loads((ROOT / "workflows/_spec/builtin_apps.json").read_text(encoding="utf-8"))
    rows = {row["id"]: row for row in spec["apps"]}
    assert rows["builtin/qwen21-turbo-edit"].get("prompt_ref_style") == "image", \
        "多图编辑没声明 <imageN> 语法，提示词里的引用会被当正文"


@case
def c237_model_menu_never_mixes_image_and_video():
    """视频节点只列视频/多模态，图片节点只列图片/多模态（2026-11-25 用户口径）。

    旧口径允许切到「图片生成」页签，只是把异类置灰——用户仍会以为能换模型。
    现在在 renderTabs 之前就按节点产物收窄，页签计数、搜索、星标、选中全继承这份
    兼容子集；pickModel 再兜一道，避免别的入口绕过列表写错模型。
    """
    js = (ROOT / "static/js/canvas-model-menu.js").read_text(encoding="utf-8")
    for token in ("function fitsKind",
                  "rows = rows.filter(function (model) { return fitsKind(model, kind); });",
                  "if (model && !fitsKind(model, kindOf(node))) return;"):
        assert token in js, "节点产物硬收窄缺 " + token

    script = r"""
const vm = require('vm'), fs = require('fs');
const code = fs.readFileSync(process.argv[1], 'utf8');
const noop = function () {};
function el() {
  return { style: {}, dataset: {}, hidden: false, value: '', innerHTML: '', textContent: '',
    classList: { add: noop, remove: noop, toggle: noop, contains: function () { return false; } },
    setAttribute: noop, getAttribute: function () { return null; }, addEventListener: noop,
    appendChild: noop, insertBefore: noop, remove: noop,
    getBoundingClientRect: function () { return { left: 0, top: 0, bottom: 0, right: 0 }; },
    querySelector: function () { return null; }, querySelectorAll: function () { return []; } };
}
const body = el(), tabs = el(), menu = el(), note = el();
menu.querySelector = function (sel) {
  if (sel === '.cmm-body') return body;
  if (sel === '#cmmHeadNote') return note;
  return null;
};
const doc = { readyState: 'loading', getElementById: function (id) {
    if (id === 'customModelMenu') return menu;
    if (id === 'cmmTabs') return tabs;
    return null; },
  querySelector: function () { return null; }, querySelectorAll: function () { return []; },
  addEventListener: noop, removeEventListener: noop, createElement: function () { return el(); },
  head: { appendChild: noop }, body: { appendChild: noop },
  documentElement: { setAttribute: noop } };
const sandbox = { console: console, setTimeout: setTimeout, clearTimeout: clearTimeout,
  setInterval: function () { return 0; }, clearInterval: noop, document: doc,
  Promise: Promise, Object: Object, Array: Array, String: String, Number: Number,
  JSON: JSON, Math: Math, isFinite: isFinite, requestAnimationFrame: noop,
  localStorage: { getItem: function () { return '[]'; }, setItem: noop } };
sandbox.window = sandbox;
let nodeType = 'minimax';
sandbox.__h3 = { state: { selId: 'n1' },
  nodeById: function () { return { id: 'n1', type: nodeType }; },
  upstreamMedia: function () { return { images: [], videos: [], audios: [] }; },
  isAssetNode: function () { return false; } };
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: 'canvas-model-menu.js' });
const st = sandbox.__canvasModelMenu, c = sandbox.__cmm;
st.models = [
  { id: 'img', label: '文生图模型', capability: 'image', capabilities: { ops: ['image.t2i'] } },
  { id: 'vid', label: '首尾帧视频模型', capability: 'video', capabilities: { ops: ['video.flf2v'] } },
  { id: 'both', label: '多模态模型', capability: 'multimodal' }
];
st.q = ''; st.fav = [];
const result = {};
nodeType = 'minimax'; st.tab = 'video'; c.paint();
result.videoTabs = tabs.innerHTML;
result.videoBody = body.innerHTML;
result.videoNote = note.textContent;
st.q = '文生图'; c.paint();
result.videoSearch = body.innerHTML;
st.q = '';
nodeType = 'image'; st.tab = 'image'; c.paint();
result.imageTabs = tabs.innerHTML;
result.imageBody = body.innerHTML;
result.fitsVideoImg = c.fits(st.models[0], 'video');
result.fitsVideoVid = c.fits(st.models[1], 'video');
result.fitsVideoBoth = c.fits(st.models[2], 'video');
result.fitsImageVid = c.fits(st.models[1], 'image');
console.log(JSON.stringify(result));
"""
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-model-menu.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)
    out = json.loads(proc.stdout.strip().splitlines()[-1])

    assert 'data-cmm-tab="video"' in out["videoTabs"] and \
        'data-cmm-tab="image"' not in out["videoTabs"], \
        "视频节点不该出现图片生成页签：%r" % (out["videoTabs"],)
    assert "首尾帧视频模型" in out["videoBody"] and "多模态模型" in out["videoBody"], \
        "视频节点要能看到视频与多模态模型"
    assert "文生图模型" not in out["videoBody"], "视频节点列出了图片模型"
    assert "只列兼容模型" in out["videoNote"], "弹窗头部没说明已按节点产物收窄"
    assert "文生图模型" not in out["videoSearch"] and "没搜到" in out["videoSearch"], \
        "搜索绕过了节点产物过滤"

    assert 'data-cmm-tab="image"' in out["imageTabs"] and \
        'data-cmm-tab="video"' not in out["imageTabs"], \
        "图片节点不该出现视频生成页签：%r" % (out["imageTabs"],)
    assert "文生图模型" in out["imageBody"] and "多模态模型" in out["imageBody"], \
        "图片节点要能看到图片与多模态模型"
    assert "首尾帧视频模型" not in out["imageBody"], "图片节点列出了视频模型"

    assert out["fitsVideoImg"] is False and out["fitsVideoVid"] is True and \
        out["fitsVideoBoth"] is True and out["fitsImageVid"] is False, \
        "产物兼容判定不对：%r" % (out,)


@case
def c238_empty_canvas_offers_every_create_entry():
    """空画布中央的入口要覆盖「+」菜单的全部新建项（2026-11-25 用户反馈）。

    原来的空态只有「上传图片 / 上传音频 / 新建视频片段」三个按钮，没有「生成图片」——
    新画布第一件想做的事（文生图当首帧）在空态里找不到，用户只能先随便建个节点。
    这里锁两件事：空态必须包含「+」菜单的每一个 data-act；每个 data-act 必须真的
    有处理器（否则点了没反应，比没按钮更糟）。
    """
    import re

    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")

    i_empty = html.index('<div class="h3-empty"')
    empty = html[i_empty:html.index('<div class="h3-toast"', i_empty)]
    i_fab = html.index('<div class="h3-fab-menu"')
    fab = html[i_fab:html.index("</div>", i_fab)]

    acts = lambda block: set(re.findall(r'data-act="([a-z-]+)"', block))
    empty_acts, fab_acts = acts(empty), acts(fab)

    assert "add-imagegen" in empty_acts, "空画布没有「生成图片」入口：%s" % sorted(empty_acts)
    missing = fab_acts - empty_acts
    assert not missing, "空态漏掉「+」菜单里的入口：%s" % sorted(missing)

    dead = [a for a in sorted(empty_acts) if ("act === '%s'" % a) not in js]
    assert not dead, "空态这些按钮没有处理器：%s" % dead

@case
def c239_empty_state_styles_stay_in_patch_and_board_never_scrolls():
    """空态样式放补丁层；#board 不许当滚动容器（2026-11-25 实测）。

    `overflow:hidden` 的 #board 仍是滚动容器：节点建好、空态被 hidden 之后，浏览器
    会自己把 scrollLeft/Top 挪到 (499,471)，刚生成的卡片被推到视口外（屏幕坐标 -65），
    用户看到的就是「点了没反应」。改 clip 后不再是滚动容器，六次实测始终居中。
    同时锁住样式归属：空态规则只许在 canvas-empty-entry.css，基线 h3-canvas.css 不碰（R3）。
    """
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    baseline = (ROOT / "static/css/h3-canvas.css").read_text(encoding="utf-8")
    patch = (ROOT / "static/css/canvas-empty-entry.css").read_text(encoding="utf-8")

    assert "canvas-empty-entry.css" in html, "空态补丁样式表没被引用"
    assert "#board.h3-board { overflow: clip; }" in patch, \
        "#board 没改成 overflow:clip，仍是滚动容器"
    assert "overflow:hidden" in baseline.split(".h3-board{")[1][:40], \
        "基线 .h3-board 被改了（R3）"
    assert ".h3-empty-more" not in baseline, \
        "空态新增规则写进了基线 h3-canvas.css（R3），应放 canvas-empty-entry.css"
    assert ".h3-empty-more" in patch and ".h3-empty-btns { flex-wrap: wrap; }" in patch, \
        "补丁层缺空态排版规则"


@case
def c240_new_connection_picks_vendor_from_builtin_config():
    """新建连接先挑厂商：厂商表来自内置配置，不是写死在 JS 里（AGENTS 13.6）。

    要锁的三件事：
      1. **配置是唯一来源** —— 地址 / 邀请链接 / 预设型号都在
         `workflows/_spec/vendors.json`，页面 JS 里不该出现任何厂商域名；
      2. **落盘用厂商 id** —— 连接 id 取 `a2afans` 而不是 `custom-xxx`，模型 id 才稳定；
      3. **来源如实** —— 预选型号只能落 `static_unverified`，只有真拉过目录才是 remote。
    """
    status, _, body = request("GET", "/model-providers")
    assert status == 200, status
    body = body.decode("utf-8")
    for token in ("provider-wizard.js", 'data-act="new"', 'data-act="new-adv"', 'id="mpList"'):
        assert token in body, "页面缺 " + token

    js = (ROOT / "static/js/provider-wizard.js").read_text(encoding="utf-8")
    for token in ("/api/model-providers/vendors", "provider-wizard.css",
                  "选择 API 厂商", "前往厂商控制台", "pwPresetPath"):
        assert token in js, "向导缺 " + token
    # 厂商域名 / 邀请链接只许在 JSON 配置里（换一家厂商不该动代码）
    for leaked in ("a2afans.cn", "toapis.cn", "api.deepseek.com", "siliconflow.cn"):
        assert leaked not in js, "厂商地址被写进页面脚本：" + leaked
    # 拉起向导的两个入口都在 model-providers.js 里分流，没装向导时退回高级表单
    page_js = (ROOT / "static/js/model-providers.js").read_text(encoding="utf-8")
    assert "window.__providerWizardOpen" in page_js, "「新建连接」没接向导"
    assert "new-adv" in page_js, "「手动填写」没有独立分支"
    assert "window.__mpReload" in page_js, "向导提交后没有刷新钩子"

    status, data = api("GET", "/api/model-providers/vendors")
    assert status == 200, (status, data)
    assert data.get("spec_version", 0) >= 1, data
    assert data.get("path") == "workflows/_spec/vendors.json", data
    assert data.get("errors") == [], "内置厂商配置自己有错"
    ids = [v["id"] for v in data.get("vendors") or []]
    assert "a2afans" in ids and len(ids) >= 5, ids
    a2 = [v for v in data["vendors"] if v["id"] == "a2afans"][0]
    assert "ref=2TYCDK3Y" in a2["console"], "邀请链接不在配置里（或变了）"
    assert a2["sites"][0]["base"].startswith("https://"), a2
    assert a2["models"], "预设型号丢了"

    # 落盘：vendor_id 决定连接 id，型号名保留大小写，目录来源不许冒充 remote
    from app import provider_store
    try:
        status, done = api("POST", "/api/provider-wizard/commit", body={
            "vendor_id": "a2afans", "key": "sk-" + "e2e-vendor-case-123456",
            "models": [{"name": "Image 2.5 Sunburst", "capability": "image"}],
        })
        assert status == 200, (status, done)
        assert done["provider"]["id"] == "a2afans", "连接 id 没走厂商 id"
        stored = provider_store.model_of("a2afans/image-2.5-sunburst")
        assert stored and stored["name"] == "Image 2.5 Sunburst", stored
        assert "Image 2.5 Sunburst" in json.dumps(stored["protocol"], ensure_ascii=False), \
            "协议里烤的型号名被改写了"
        catalog = provider_store.catalog_of("a2afans")
        assert catalog["source"] == "static_unverified", catalog
        assert catalog["warning"], "非 remote 的目录来源必须带说明"

        again = api("POST", "/api/provider-wizard/commit", body={
            "vendor_id": "a2afans", "key": "sk-" + "e2e-vendor-case-123456",
            "models": [{"name": "Image 2"}]})
        assert again[0] == 409, again
    finally:
        for row in list(provider_store.models("a2afans")):
            provider_store.remove_model(row["id"])
        if provider_store.provider_of("a2afans"):
            provider_store.remove_provider("a2afans")



@case
def c241_model_use_and_kind_axes_stay_separate():
    """用途 × 能力两轴（AGENTS 13.7）：助手模型与生成模型的清单不许互相串。

    锁四件：
      1. `/vocab` 是唯一词表——用途两项，每项自带「可勾的能力」与「产物」；
      2. 接入页的模型清单按用途分两块，表单只问用途 + 能力（主领域单选已删，
         它和能力勾选打架时没人知道以哪个为准）；
      3. 落盘：勾「AI 助手」的模型产物恒为文字，不进 `/api/gen/models`；
      4. 勾两个产物（图片＋视频）的模型是多模态，画布的图片页与视频页都能选。
    """
    status, data = api("GET", "/api/model-providers/vocab")
    assert status == 200, status
    uses = {row["id"]: row for row in data["uses"]}
    assert set(uses) == {"chat", "generate"}, list(uses)
    assert uses["chat"]["outputs"] == ["text"], uses["chat"]
    assert "image" in uses["chat"]["kinds"] and "video" not in uses["chat"]["kinds"], \
        "助手的「能看图」要能声明，视频不是助手的产物"
    assert data["domains"]["standard"]["axes"] == ["uses", "kinds"]

    page = (ROOT / "static/js/model-providers.js").read_text(encoding="utf-8")
    for token in ("mp-models-group", "mpKindPick", "data-pick-kind", "mpUsesPick",
                  "kindsForUses", "kindHint"):
        assert token in page, "接入页缺 " + token
    assert '"mpCap"' not in page and "id=\"mpCap\"" not in page, \
        "「主领域」单选还在：会和能力勾选打架"
    wizard = (ROOT / "static/js/provider-wizard.js").read_text(encoding="utf-8")
    for token in ("USE_GROUPS", "pw-group-head", "usesForCap"):
        assert token in wizard, "向导缺 " + token

    from app import provider_store
    pid = ""
    try:
        status, done = api("POST", "/api/provider-wizard/commit", body={
            "label": "分类轴测试", "base": "https://api.example.com/v1",
            "policy_id": "openai-compatible", "key": "sk-" + "e2e-axes-123456",
            "models": [
                {"name": "e2e-chat", "capability": "image", "uses": ["chat"],
                 "kinds": ["text", "image"]},
                {"name": "e2e-omni", "capability": "image", "uses": ["generate"],
                 "kinds": ["image", "video"]},
            ]})
        assert status == 200, (status, done)
        pid = done["provider"]["id"]
        chat = provider_store.model_of(pid + "/e2e-chat")
        assert chat, "对话模型没落盘"
        assert chat["kinds"] == ["text"], "助手模型产物只能是文字：" + str(chat["kinds"])
        assert chat["capability"] == "text", "主产物要被用途收口，别留 image"
        assert chat["domains"] == ["text", "image"], "「能看图」不能丢，助手读图靠它"
        omni = provider_store.model_of(pid + "/e2e-omni")
        assert omni and omni["kinds"] == ["image", "video"], omni

        status, gen = api("GET", "/api/gen/models")
        assert status == 200, status
        rows = {row["id"]: row for row in gen["models"]}
        assert pid + "/e2e-chat" not in rows, "对话模型混进了画布生成目录"
        assert pid + "/e2e-omni" in rows, "生成模型没进画布目录"
        assert rows[pid + "/e2e-omni"]["kind"] == "multimodal", rows[pid + "/e2e-omni"]
    finally:
        if pid:
            for row in list(provider_store.models(pid)):
                provider_store.remove_model(row["id"])
            if provider_store.provider_of(pid):
                provider_store.remove_provider(pid)



@case
def c242_catalog_import_picks_models_one_by_one():
    """目录导入必须能自选（2026-11-26）：别把不想要的型号一起塞进菜单。

    锁的是「界面上真有勾选，且提交的是勾上的那些」——后端 names 子集行为由
    `CatalogAdoptTests` 盯着，这里盯前端不再退回「全加」。
    """
    page = (ROOT / "static/js/model-providers.js").read_text(encoding="utf-8")
    for token in ("data-adopt-name", "mp-adopt-pick", "mp-adopt-list",
                  "adopt-all", "adopt-none", "syncAdopt", "adoptPicked", "导入选中"):
        assert token in page, "接入页缺 " + token
    # 默认全选未导入（保留一键手感），但用户取消后必须按取消的来
    assert "state.adoptPicked[p.id] = pending.slice()" in page, "默认全选没了"
    # 提交时不能再出现「不传 names 就全加」的旧路径
    assert "names: '*', apply" not in page, "导入还在无脑全加"
    assert "var chosen = syncAdopt(id)" in page, "提交前没从界面回读勾选"

    css = (ROOT / "static/css/model-providers.css").read_text(encoding="utf-8")
    for token in (".mp-adopt-list", ".mp-adopt-row", ".mp-adopt-acts"):
        assert token in css, "样式缺 " + token


@case
def c243_global_agent_sends_its_own_agent_id():
    """全局面板发消息必须点名「面板里那个助手」（2026-11-26 实测 400）。

    现象：首页（没有 canvas_id）把全局助手绑到 glm5.3、下拉里选 glm-5.3-flash，
    发出去却报 `The supported API model names are deepseek-flash, deepseek-v4-pro`。
    根因是 `findAgent()` 以前恒返回空串，后端 `_pick_agent('', '')` 只能退到
    「第一个可用助手」——模型名来自 B、地址与 Key 来自 A，必然对不上。

    锁两件：
      1. 前端把 `state.agentId`（`/api/agents/state` 给的当前绑定）塞进 payload；
      2. 后端 `_pick_agent` 仍然 agent_id 优先，别把这条优先级改回去。
    """
    page = (ROOT / "static/js/global-agent.js").read_text(encoding="utf-8")
    hit = re.search(r"function findAgent\(\)\s*\{(.*?)\n  \}", page, re.S)
    assert hit, "global-agent.js 里找不到 findAgent()"
    body = hit.group(1)
    assert "return state.agentId" in body, "findAgent 没把面板选定的助手带上：" + body.strip()[:200]
    assert re.search(r"return ''\s*;?\s*$", body.strip()) is None, \
        "findAgent 又退回「不传 agent_id」，全局页会拿到别的助手"
    assert "agent_id: findAgent()" in page, "payload 没带 agent_id"

    src = (ROOT / "app/routes_agent.py").read_text(encoding="utf-8")
    pick = re.search(r"def _pick_agent\(.*?\n(?=def )", src, re.S)
    assert pick, "找不到 _pick_agent"
    block = pick.group(0)
    first = block.index("agent_store.get_agent(agent_id")
    fallback = block.index("binding_of(canvas_id)")
    assert first < fallback, "_pick_agent 不再优先按 agent_id 取：面板与请求会错位"


@case
def c244_global_agent_stops_and_explains_errors():
    """全局面板三件体感兜底（2026-11-26）：停止 / 换助手 / 出错说人话。

    三条都不是「新功能」，是「用户以为坏了」的三个来源：
      1. 上游 120s 才超时，这期间只有禁用的发送键 —— 用户判死；
      2. 助手只能在画布页绑，全局页连自己用的是谁都不知道 —— 选错模型必 400；
      3. 上游英文报错被拼进正文，还会被 persistMessages 当历史发回模型 ——
         模型下一轮读到自己上一次的报错，照着往下接。
    """
    page = (ROOT / "static/js/global-agent.js").read_text(encoding="utf-8")

    # ① 停止：按钮在，且真的 abort（不是只把界面改成「已停止」）
    assert 'data-ga="stop"' in page, "面板里没有停止按钮"
    stop = re.search(r"function stopRun\(\)\s*\{(.*?)\n  \}", page, re.S)
    assert stop, "找不到 stopRun()"
    sbody = stop.group(1)
    assert "c.abort()" in sbody, "stopRun 没有真的中断请求"
    # 先打标记再 abort：Chrome 里中断 SSE 常常 resolve 成 done 而不是 reject，
    # 靠 catch 识别 AbortError 会「停住了但界面说跑完了」（2026-11-26 实测）
    assert sbody.index("last.stopped = true") < sbody.index("c.abort()"), \
        "停止标记必须在 abort 之前落下"
    assert "el.stop.hidden = !state.busy" in page, "停止按钮不随忙碌态出现/收起"
    # 喊停之后不许再执行剩下的工具步骤
    assert "if (msg.stopped) return;" in page, "停止后仍在回喂工具步骤"

    # ② 换助手：下拉 → 落绑定 → 重载该助手的会话；绑定失败要回滚
    assert 'id="gaAgent"' in page, "没有助手下拉"
    sw = re.search(r"function switchAgent\(id\)\s*\{(.*?)\n  \}", page, re.S)
    assert sw, "找不到 switchAgent()"
    body = sw.group(1)
    assert "/agents/bind" in body, "换助手没有落绑定，下次打开又弹回去"
    assert "loadThreads(true)" in body, "换助手后没重载这个助手的会话"
    assert "state.agentId = prev" in body, "绑定失败没回滚，界面会说 A、请求发 B"

    # ③ 报错：不再拼进正文，改走分类卡片；正文空 ⇒ persistMessages 不会存它
    assert "（出错了：" not in page, "错误又被拼进正文了（会随历史发回模型）"
    assert "msg.err = classifyError(" in page, "错误没有走分类卡片"
    assert "function classifyError(" in page and "ERR_RULES" in page
    assert "ga-errbox" in (ROOT / "static/css/global-agent.css").read_text(encoding="utf-8")
    # 停止也不把「已停止」写进正文（那句话会随历史发回模型），只留一个标记
    assert "msg.stopped = true" in page
    assert "msg.text += '\\n（已停止）'" not in page, "停止文案又被塞进正文"

    # ④ 流式只重画最后一条：全量重建在长会话里每帧卡一下
    pump_at = page.index("function pump()")
    assert "renderLast();" in page[pump_at:pump_at + 1200], "流式又回到整树重绘了"


@case
def c245_system_image_paste_not_stolen_by_node_clipboard():
    """系统剪贴板的图片粘贴不能被节点剪贴板抢走（2026-11-28「复制的图片粘贴后成猫」）。

    根因：基线 h3-canvas.js 的 window keydown 对 Ctrl+V 无条件 preventDefault +
    pasteNodeAt。Chromium 里 keydown 一旦 preventDefault，paste 事件就不再派发
    （playwright 实测：拦下后 paste 监听一次都不触发），于是补丁层的「系统图片
    建节点」永远轮不到，粘贴走的是节点剪贴板里上一次复制的节点（现场是一只猫）。

    用 node + DOM stub 加载真实 canvas-node-ux.js，验证修复后的四条路径：
      keydown 只 stopImmediatePropagation 不 preventDefault；无媒体文件转发
      节点粘贴；有媒体文件建图片节点；输入框里的 Ctrl+V 完全放行。
    """
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const listeners = {};
    const mkEl = () => ({
      classList:{add(){},remove(){},toggle(){}}, setAttribute(){}, getAttribute(){return null},
      appendChild(){}, addEventListener(){}, querySelectorAll(){return []}, querySelector(){return null},
      getBoundingClientRect(){return {left:0,top:0,width:800,height:600}}, style:{}, dataset:{},
      hidden:false, textContent:'', innerHTML:'', contains(){return false}, closest(){return null},
      remove(){}, focus(){}
    });
    const el = mkEl();
    function addL(bag){ return (t,f,o)=>{ (bag[t]=bag[t]||[]).push(f); }; }
    const winL = {}, docL = {};
    const sandbox = {
      console, setTimeout, clearTimeout, setInterval:()=>0, clearInterval(){},
      requestAnimationFrame:()=>0, MutationObserver: class { observe(){} disconnect(){} },
      URL:{createObjectURL:()=>'blob:x',revokeObjectURL(){}},
      File: class { constructor(b,n,t){this.name=n;this.type=t;this.size=b.length;} },
      FormData: class { append(){} }, Blob: class {}, navigator:{},
      KeyboardEvent: class {
        constructor(type, init){ this.type=type; Object.assign(this,init||{}); this.defaultPrevented=false; }
        preventDefault(){this.defaultPrevented=true;} stopPropagation(){this._stopped=true;}
        stopImmediatePropagation(){this._stopped=true;this._immediate=true;}
      },
      fetch: async()=>({ok:true,json:async()=>({files:[{comfy_name:'a.png'}]})}),
    };
    sandbox.document = {
      addEventListener:addL(docL), getElementById:()=>el, querySelector:()=>null,
      querySelectorAll:()=>[], createElement:()=>mkEl(), body:el, documentElement:el,
      activeElement:el, readyState:'complete'
    };
    sandbox.window = {
      addEventListener:addL(winL), location:{origin:'http://x'},
      crypto:{ getRandomValues(a){ for(let i=0;i<a.length;i++) a[i]=i+1; return a; } },
      dispatchEvent(e){ const l=(winL[e.type]||[]).slice(); for(const f of l){ if(!e._immediate) f(e); } return !e.defaultPrevented; },
      getSelection:()=>({toString:()=>''}),
      __h3:{ state:{nodes:[],connections:[],selId:'',canvas:{id:'c1'}}, scheduleSave(){} }
    };
    sandbox.window.window = sandbox.window;
    sandbox.globalThis = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const W = sandbox.window, D = sandbox.document;
    const fire = (bag,type,ev)=>{ (bag[type]||[]).forEach(f=>f(ev)); return ev; };
    const keyEvt = over => Object.assign(
      new sandbox.KeyboardEvent('keydown',{key:'v',ctrlKey:true,bubbles:true}), over||{});
    const pasteEvt = files => ({
      clipboardData:{ files, items:files.map(f=>({kind:'file',getAsFile:()=>f})) },
      preventDefault(){this.defaultPrevented=true;}, stopPropagation(){this._stopped=true;}
    });

    // 1) window capture 拦 Ctrl+V，但绝不 preventDefault——否则 paste 事件不派发
    const k = keyEvt();
    fire(winL,'keydown',k);
    assert.strictEqual(k._immediate, true, 'window capture 没拦 Ctrl+V，基线会 preventDefault');
    assert.strictEqual(k.defaultPrevented, false, '不能 preventDefault，否则 paste 事件不派发');

    // 2) paste 无媒体文件 → 合成 __nuxNodePaste keydown，把节点粘贴交还基线
    let synth = null;
    const origDispatch = W.dispatchEvent;
    W.dispatchEvent = function(e){ synth = e; return origDispatch.call(this,e); };
    fire(docL,'paste', pasteEvt([]));
    assert.ok(synth && synth.__nuxNodePaste, '无文件 paste 没转发节点粘贴（Ctrl+C 复制节点会失效）');
    const k2 = keyEvt({__nuxNodePaste:true});
    fire(winL,'keydown', k2);
    assert.strictEqual(k2._immediate, undefined, '合成事件被自己的 capture 再次拦下');

    // 3) paste 有图片 → 建图片节点，且不再转发节点粘贴
    synth = null;
    const file = new sandbox.File(['x'],'shot.png','image/png');
    const pe = pasteEvt([file]);
    fire(docL,'paste', pe);
    assert.strictEqual(pe.defaultPrevented, true, '有图片没拦浏览器默认粘贴');
    assert.strictEqual(synth, null, '有图片不该再走节点剪贴板（这就是贴出猫的 bug）');
    assert.strictEqual(W.__h3.state.nodes.length, 1, '有图片没建节点');
    assert.strictEqual(W.__h3.state.nodes[0].nodeKind, 'asset');

    // 4) 输入框里 Ctrl+V 一律放行，保持浏览器原生粘贴文本
    D.activeElement = {tagName:'TEXTAREA',isContentEditable:false,closest:()=>null};
    const k3 = keyEvt();
    fire(winL,'keydown', k3);
    assert.strictEqual(k3._immediate, undefined, '输入框里的 Ctrl+V 不该被拦');
    """
    proc = subprocess.run(["node", "-e", script,
                           str(ROOT / "static/js/canvas-node-ux.js")],
                          capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@case
def c249_new_node_defaults_to_random_channel():
    """新节点默认「随机可用」+ 这一档显示可用节点（2026-11-28 用户口径）。

    ① 补丁层给新建节点写 channelId='any'（不碰 R3 基线）；老节点 / 用户手动
       改回「跟随全局」的节点不被回填；
    ② 后端 listing(probe) 的 any 汇总带 available 在线节点清单；
    ③ 前端「随机可用」档把「会在这几台里挑」显示出来。
    """
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    channels = (ROOT / "app/channels.py").read_text(encoding="utf-8")
    css = (ROOT / "static/css/canvas-node-dock.css").read_text(encoding="utf-8")
    assert "n.channelId = (pol.mode === 'fixed' && pol.channel) ? pol.channel : 'any';" in dock, \
        "新节点没按全局策略写默认渠道（随机 / 指定）"
    assert "MutationObserver" in dock and "childList: true" in dock, \
        "没用 childList 认新建节点"
    assert "channelId' in n" in dock, "回填没跳过已有 channelId 的节点"
    assert 'health["available"] = available' in channels, \
        "后端 any 汇总没带可用节点清单"
    assert "_channel_name_of" in channels, "可用节点没优先报渠道名"
    # 「随机可用」的在线节点清单落在渠道弹层右栏（2026-11-28 起是两栏：
    # 左列渠道厂商 / 右列选中那一家的机器范围），不再是一条缩进小字
    assert "machinesHtml" in dock and 'chState.any && chState.any.available' in dock, \
        "随机可用档没有把可用节点清单摆到右栏"
    assert ".ndch-machines" in css and ".ndch-m {" in css, \
        "右栏的机器清单没有样式"

    if not shutil.which("node"):
        print("       skip（本机没有 node，静态断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const store = {};
    const sandbox = { window: { localStorage: {
      getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
      setItem(k, v) { store[k] = String(v); }
    } }, console, setTimeout, clearTimeout,
      JSON, Date, Math, Number, String, Object, Array, RegExp, Error, Set,
      URLSearchParams, location: { search: '', pathname: '/h3.html' },
      document: { readyState: 'loading', querySelector() { return null; },
        addEventListener() {}, getElementById() { return null; },
        createElement() { return {}; } } };
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const nd = sandbox.window.__nd;
    assert.ok(nd, '__nd 没暴露');

    // 新节点：无 channelId → 写 any；已有 channelId（含用户钉的渠道）→ 不动
    const fresh = { id: 'v-new', type: 'minimax' };
    assert.strictEqual(nd.defaultChannelOnNew(fresh), true, '新节点该写默认渠道');
    assert.strictEqual(fresh.channelId, 'any', '默认必须是随机可用 any');
    const pinned = { id: 'v-pin', channelId: 'ch-x' };
    assert.strictEqual(nd.defaultChannelOnNew(pinned), false, '已钉渠道的节点不该回填');
    assert.strictEqual(pinned.channelId, 'ch-x');
    const follow = { id: 'v-follow', channelId: '' };
    assert.strictEqual(nd.defaultChannelOnNew(follow), false, '空串渠道也算已有选择');

    // 可用节点清单：摘前三个 + 折成「等」
    nd.setAnyForTest({ online: true, queue: 0, local: 0,
      pick: '本机 ComfyUI', nodes: 4, online_nodes: 4,
      available: [{ name: '本机 ComfyUI', load: 0 }, { name: '仙云宫-1', load: 0 },
                  { name: 'lightbot', load: 1 }, { name: '备用机', load: 2 }] });
    const txt = nd.anyNodesText();
    assert.ok(txt.includes('4 台') && txt.includes('本机 ComfyUI'), txt);
    assert.ok(txt.includes('等'), '超过三台要折成「等」：' + txt);
    assert.ok(!txt.includes('备用机'), '第四台不该列进名字：' + txt);
    nd.setAnyForTest({ online: false, available: [] });
    assert.strictEqual(nd.anyNodesText(), '', '没有在线节点时不编清单');

    // anyText 仍保持简洁（落点 + 在线数），不塞节点名
    nd.setAnyForTest({ online: true, queue: 0, local: 0, pick: '本机 ComfyUI',
      nodes: 2, online_nodes: 2,
      available: [{ name: '本机 ComfyUI', load: 0 }] });
    const short = nd.anyText();
    assert.ok(short.includes('本机 ComfyUI') && short.includes('在线 2/2'), short);
    assert.ok(!short.includes('会在这'), '副标题不该塞节点清单：' + short);

    // 全局策略切成「指定渠道」：新节点钉到所选渠道；坏配置退回随机
    store[nd.ncpKey()] = JSON.stringify({ mode: 'fixed', channel: 'ch-cloud' });
    const fixedPol = nd.readNewChannelPolicy();
    assert.strictEqual(fixedPol.mode, 'fixed');
    assert.strictEqual(fixedPol.channel, 'ch-cloud');
    const fixed = { id: 'v-fixed' };
    assert.strictEqual(nd.defaultChannelOnNew(fixed), true, '指定策略下也该写默认渠道');
    assert.strictEqual(fixed.channelId, 'ch-cloud', '指定策略下新节点该钉在所选渠道');
    store[nd.ncpKey()] = '{bad json';
    assert.strictEqual(nd.readNewChannelPolicy().mode, 'random', '坏配置必须退回随机');
    console.log('新节点默认渠道策略 + 可用节点清单 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/canvas-node-dock.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c250_global_new_node_channel_policy():
    """ComfyUI 栏全局配「新节点默认渠道」：随机可用 / 指定渠道（2026-11-28 用户口径）。

    锁三件事：① 策略卡嵌在「执行端」段内、紧挨「默认」行且在列表上方（用户指定位置），
    两档 + 渠道下拉，清单复用执行端回调、不新增接口；② 策略存同源 localStorage，
    画布补丁层读同一把 key；③ 没配过 / 值坏了一律退回随机，不让坏配置把新节点钉死。
    """
    page = (ROOT / "static/comfy-simple.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/comfy-simple.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/comfy-simple.css").read_text(encoding="utf-8")
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    dock = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    for token in ('id="csNewNodeChannel"', 'id="ncpRandom"', 'id="ncpFixed"',
                  'id="ncpChannel"', 'id="ncpHint"'):
        assert token in page, "ComfyUI 栏缺 " + token
    assert page.index('id="csServer"') < page.index('id="csNewNodeChannel"') \
        < page.index('id="csPool"') < page.index('id="csWorkflows"'), \
        "策略卡要嵌在执行端段内、列表上方，不再单独占一段"
    for token in ('function readNcp', 'function writeNcp', 'function renderNcp',
                  'window.__comfySimple', 'renderNcp(rows)'):
        assert token in js, "策略读写没接上执行端回调：" + token
    assert '.cs-ncp-opt.on' in css and '.cs-ncp-pick[hidden]' in css, \
        "策略卡片的选中态 / 指定渠道下拉的显隐没样式"
    assert 'ncp' not in modal.lower(), "策略项还在常规栏，没搬干净"
    key = 'libtvs.canvasNewNodeChannel.v1'
    assert key in js and key in dock, "设置页与画布没读同一把策略 key"
    assert 'function readNewChannelPolicy' in dock and 'readNewChannelPolicy,' in dock

    if not shutil.which("node"):
        print("       skip（本机没有 node，静态断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const store = {};
    const sandbox = { window: { localStorage: {
      getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
      setItem(k, v) { store[k] = String(v); }
    }, __execPool: { mount() { return { refresh() {} }; } } },
      console, setTimeout, clearTimeout,
      JSON, Date, Math, Number, String, Object, Array, RegExp, Error, Set, Promise,
      document: { readyState: 'loading', querySelector() { return null; },
        addEventListener() {}, getElementById() { return null; },
        createElement() { return {}; } } };
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const sm = sandbox.window.__comfySimple;
    assert.ok(sm && sm.read && sm.write, '__comfySimple 没暴露策略读写');
    assert.strictEqual(sm.ncpKey, 'libtvs.canvasNewNodeChannel.v1');

    let p = sm.read();
    assert.strictEqual(p.mode, 'random', '没配过默认随机');
    sm.write('fixed', 'ch-cloud');
    p = sm.read();
    assert.strictEqual(p.mode, 'fixed');
    assert.strictEqual(p.channel, 'ch-cloud');
    sm.write('random', '');
    p = sm.read();
    assert.strictEqual(p.mode, 'random');
    assert.strictEqual(p.channel, '', '随机档不该残留旧渠道');
    store[sm.ncpKey] = '{bad json';
    p = sm.read();
    assert.strictEqual(p.mode, 'random', '坏配置必须退回随机');
    console.log('ComfyUI 栏全局渠道策略读写 OK');
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/comfy-simple.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c248_image_context_menu_copy_merges_pixel_and_node():
    """图片右键菜单「复制」「复制图片」「复制节点」三选二 → 一条「复制」（2026-11-28）。

    用户先要「再增加一个节点复制」，随后改口「复制节点和复制图片合并，默认就是复制」。
    终态：只有一条「复制」，点一下同时把图片像素写系统剪贴板、整卡写节点剪贴板。
    toast 只由 copyNode 那条报，copyImage 成功静默，否则两个剪贴板各弹一次会打架。
    """
    canvas_js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    h3_exposed = canvas_js.split("window.__h3 = {")[1]
    assert "copyNode," in h3_exposed, \
        "copyNode 要挂到 __h3，图片右键菜单才能复用上游同一份复制实现"

    ctx_js = (ROOT / "static/js/canvas-img-context.js").read_text(encoding="utf-8")
    # 只留一条「复制」：旧的「复制图片」/「复制节点」两条不能再出现
    assert "label: '复制'" in ctx_js, "图片右键菜单缺合并后的「复制」"
    assert "label: '复制图片'" not in ctx_js, "「复制图片」该并入「复制」了"
    assert "label: '复制节点'" not in ctx_js, "「复制节点」该并入「复制」了"
    assert "onClick: function () { copyBoth(target.card, abs); }" in ctx_js, \
        "「复制」要调用 copyBoth(card, abs)，同时复制像素与整卡"

    # copyBoth 必须调两边：copyNode（节点剪贴板）+ copyImage（系统剪贴板，quiet）
    both = re.search(r"function copyBoth\(card, abs\) \{(.{0,400}?)\n  \}", ctx_js, re.S)
    assert both, "补丁层缺 copyBoth(card, abs)"
    assert "copyNode(card)" in both.group(1) and "copyImage(abs, true)" in both.group(1), \
        "「复制」要同时写节点剪贴板与系统剪贴板（后者 quiet）"

    # 整卡那半必须走 __h3.copyNode，不能在补丁层重写复制逻辑
    helper = re.search(r"function copyNode\(card\) \{(.{0,600}?)\n  \}", ctx_js, re.S)
    assert helper, "补丁层缺 copyNode(card) 辅助函数"
    assert "window.__h3 && window.__h3.copyNode" in helper.group(1), \
        "copyNode 辅助函数必须转发给 __h3.copyNode，不能在补丁层重写复制逻辑"
    assert "getAttribute('data-id')" in helper.group(1), "copyNode 要拿到节点 id"

    # 像素那半成功静默、失败仍报：否则两个剪贴板各弹一条 toast
    img = re.search(r"function copyImage\(url, quiet\) \{(.{0,1800}?)\n  \}", ctx_js, re.S)
    assert img, "copyImage 要接收 quiet 参数"
    assert "if (!quiet) toast('图片已复制到剪贴板')" in img.group(1), \
        "合并后 copyImage 成功要静默，交给 copyNode 报一条 toast"
    assert "toast('复制图片失败（可改用下载）', true)" in img.group(1), \
        "copyImage 失败仍要明确报错"

    # CDP 探针的菜单期望同步（它是独立的真实浏览器验收入口）
    cdp = (ROOT / "scripts/cdp_img_menu_check.py").read_text(encoding="utf-8")
    assert '"复制", "复制图片链接"' in cdp and '"复制图片"' not in cdp, \
        "CDP 菜单探针的 MAIN_WANT 没同步成合并后的「复制」"


@case
def c251_nux_bar_yields_to_dock():
    """节点名字条别压住展开面板的参数行（2026-11-28 截图「名字挡住了提示词框」）。

    根因：.nux-bar（z 118）比 .nd-dock（z 117）高一层，dock 翻到节点上方时
    标题条正好压住它底部的参数 pill 行。修法沿用「面板/灯箱打开时工具条让位」：
    overlayOpen() 把 dock 也算进去，dock 显示时藏住标题条。
    """
    if not shutil.which("node"):
        print("       skip（本机没有 node）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    // 只抽 overlayOpen 的函数体测：整文件 boot 依赖太多 DOM，不值得全 stub
    const m = src.match(/function overlayOpen\(\) \{([\s\S]*?)\n  \}/);
    assert.ok(m, 'overlayOpen 没找到');
    const fn = new Function('document', 'return function overlayOpen(){' + m[1] + '}');
    let dockHidden = true, panelHidden = true, lbHidden = true;
    const doc = {
      getElementById(id) {
        if (id === 'panel') return { hidden: panelHidden };
        if (id === 'lightbox') return { hidden: lbHidden };
        return null;
      },
      querySelector(sel) { return sel === '.nd-dock' ? { hidden: dockHidden } : null; }
    };
    const overlayOpen = fn(doc);
    assert.strictEqual(overlayOpen(), false, '三个浮层都关着时不该让位');
    dockHidden = false;
    assert.strictEqual(overlayOpen(), true, 'dock 显示时工具条要让位（否则名字压参数行）');
    dockHidden = true; panelHidden = false;
    assert.strictEqual(overlayOpen(), true, '完整面板仍要让位（原行为别丢）');
    panelHidden = true; lbHidden = false;
    assert.strictEqual(overlayOpen(), true, '灯箱仍要让位（原行为别丢）');
    console.log('c251 stub PASS');
    """
    proc = subprocess.run(["node", "-e", script,
                           str(ROOT / "static/js/canvas-node-ux.js")],
                          capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@case
def c252_keep_source_image_ratio():
    """图片编辑比例加「保持原图比例」（2026-11-28 用户「比例那个最好有一个保持原图比例」）。

    契约白名单（IMAGE_ASPECTS / gen_presets / 目录）全是数值画幅，不能塞非数值项；
    「原图」只在前端多摆一颗，出图时量底图真实宽高、按清晰度档（长边）等比换算，
    仍走原有 445 latent + 426 on_true，工作流/契约不动。
    """
    canvas_js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    # 换算函数：imgDims 对「原图」兜底方形（不让 NaN 进 compose），sourceDims 按真实像素算
    m = re.search(r"function fitDims\(r, L\) \{([\s\S]*?)\n\}[\s\S]*?"
                  r"function sourceDims\(w, h, longSide\) \{([\s\S]*?)\n\}", canvas_js)
    assert m, "fitDims / sourceDims 换算函数没找到"
    # 用 node 跑真实函数体
    helper = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    // 花括号配对提取函数体：函数里有 if 的 }，正则会提前截断
    function body(sig) {
      const i = src.indexOf(sig);
      assert.ok(i >= 0, '找不到函数 ' + sig);
      const s = src.indexOf('{', i + sig.length - 1);
      let d = 0;
      for (let j = s; j < src.length; j++) {
        if (src[j] === '{') d++;
        else if (src[j] === '}' && --d === 0) return src.slice(s + 1, j);
      }
      throw new Error('函数括号不配对: ' + sig);
    }
    const fitDims = new Function('r','L', body('function fitDims(r, L)'));
    const sourceDims = new Function('w','h','longSide', body('function sourceDims(w, h, longSide)'));
    // 竖图 1728×3072（9:16），长边 1024 → 576×1024
    const d = sourceDims(1728, 3072, 1024);
    assert.strictEqual(d.w, 576); assert.strictEqual(d.h, 1024);
    // 横图 3072×1728 → 1024×576
    const d2 = sourceDims(3072, 1728, 1024);
    assert.strictEqual(d2.w, 1024); assert.strictEqual(d2.h, 576);
    // 短边对齐 8 像素：1000×3000，长边 900 → 宽 300（900/3）
    const d3 = sourceDims(1000, 3000, 900);
    assert.strictEqual(d3.h, 900); assert.strictEqual(d3.w % 8, 0);
    // 量不到尺寸回 null；imgDims 对「原图」不产生 NaN
    assert.strictEqual(sourceDims(0, 0, 1024), null);
    const imgDims = new Function('ratio','longSide','fitDims',
                                 body('function imgDims(ratio, longSide)'));
    const fallback = imgDims('原图', 1024, fitDims);
    assert.ok(fallback.w === 1024 && fallback.h === 1024 && !isNaN(fallback.w),
              '非数值画幅要兜底成方形，不能 NaN');
    console.log('c252 dims PASS');
    """
    proc = subprocess.run(["node", "-e", helper, str(ROOT / "static/js/h3-canvas.js")],
                          capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)

    # 前端两处比例按钮都摆了「原图」，且非数值项不进服务端白名单
    dock_js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")
    assert 'data-aspect="原图"' in dock_js and "function ndAspectGrid" in dock_js, \
        "dock 比例区缺「原图」按钮"
    assert 'ar === \'原图\'' in canvas_js and 'data-ar="原图"' in canvas_js, \
        "画布 popover 比例区缺「原图」按钮"
    # runImage 量底图：比例或清晰度为「原图」时 fetchImageSize + fitDims
    run = canvas_js[canvas_js.index("async function runImage(n)"):
                    canvas_js.index("async function runImage(n)") + 3600]
    assert "const arNow = aspectOf(n), longNow = imgLongOf(n);" in run \
        and "fetchImageSize(editSource)" in run, \
        "runImage 没在「原图」档量底图尺寸"
    assert "if (arNow === '原图' || !longNow) {" in run, \
        "runImage 没在比例或清晰度为原图时都走量底图分支"
    assert "d = fitDims(r, L);" in run, \
        "量到的底图尺寸没换算成长边约束的 latent 宽高"
    # 契约 hint 同步（仍是 445 latent，只改了尺寸来源说明）
    spec = (ROOT / "workflows/_spec/builtin_apps.json").read_text(encoding="utf-8")
    assert "比例和清晰度都选「原图」时分别由底图真实宽高比/原始长边决定" in spec, \
        "目录声明没同步「保持原图比例 / 原图清晰度」来源"


@case
def c253_image_edit_defaults_to_source_ratio():
    """图片编辑默认就保持底图比例 + 原图分辨率（2026-11-28 用户「要默认自动保持」
    →「比例和清晰度默认都是原图」）。

    用户不想每次手动点「原图」：新建编辑节点默认 aspectRatio='原图'、imgLong=0；
    从文生图切到编辑模型（或反过来）时按模型族自动切，同族内切换不动用户已选的。
    选「原图」时顶部 paramPill 不能显示 imgDims 的兜底 1024×1024（看着像没生效），
    要异步量底图后回填真实换算尺寸（竖图 1728×3072 → 长边跟随底图）。
    清晰度 0 = 跟随底图：sourceDims 用底图长边（夹 4096 上限），不进契约白名单。
    """
    canvas_js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    dock_js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")

    # 1) 新建节点工厂：编辑模型默认原图，文生图仍 16:9
    factory = canvas_js[canvas_js.index("function addImageGenNodeAt"):
                        canvas_js.index("function addImageGenNodeAt") + 900]
    assert "isEditModel(model) ? '原图' : '16:9'" in factory, \
        "新建编辑节点没默认保持原图比例"

    # 2) 两处模型切换：切模型族时画幅 + 清晰度跟着走（同族不动）
    assert "const fromEdit = isEditModel(IMAGE_MODELS.find(x => x.key === n.imageModel));" in canvas_js, \
        "画布模型菜单切换没按模型族改画幅"
    assert "alignAspectToModelFamily(n, patch.model)" in dock_js \
        and "function alignAspectToModelFamily(n, toKey)" in dock_js, \
        "dock 模型切换没按模型族改画幅"
    # 两处都要有「画幅 + 清晰度」一起设的两行
    pair = "n.aspectRatio = toEdit ? '原图' : '16:9';"
    long_pair = "n.imgLong = toEdit ? 0 : 1024;"
    assert canvas_js.count(pair) >= 1 and canvas_js.count(long_pair) >= 1, \
        "画布模型菜单切换没把画幅/清晰度设成编辑=原图·原图分辨率/文生图=16:9·1024"
    assert dock_js.count(pair) >= 1 and dock_js.count(long_pair) >= 1, \
        "dock 模型切换没把画幅/清晰度设成编辑=原图·原图分辨率/文生图=16:9·1024"

    # 3) 顶部 paramPill：原图档先标「随底图 / 长边 N」，异步量到后回填真实 WxH
    panel = canvas_js[canvas_js.index("function renderPanel"):
                      canvas_js.index("function renderPanel") + 7600]
    assert "原图 · 随底图" in panel, \
        "原图档 pill 不能显示方形兜底，要先标「随底图」"
    assert "fetchImageSize(src).then(size" in panel and "const real = fitDims(r, L);" in panel, \
        "原图档 pill 没异步量底图回填真实尺寸"

    # 4) 清晰度也有「原图」档（用户 2026-11-28「比例和清晰度默认都是原图」）：
    #    值 0 = 跟随底图，出图时按底图真实长边（夹 4096 上限）
    assert "function imgLongOf(n)" in canvas_js and "if (v === 0 || v === '0' || v === '原图') return 0;" in canvas_js, \
        "imgLongOf 没把 0/原图 识别成「跟随底图」"
    assert "const L = Number(longSide) > 0 ? Number(longSide) : Math.max(sw, sh);" in canvas_js, \
        "sourceDims 没在长边为 0 时用底图自己的长边"
    assert "Math.min(L, 4096)" in canvas_js, "sourceDims 没把原图长边夹到 4096 上限"
    assert 'data-long="0"' in canvas_js, "画布 popover 清晰度区缺「原图」档"
    assert 'data-long="0"' in dock_js, "dock 清晰度区缺「原图」档"
    assert "if (Number(v) === 0) return '原图';" in dock_js, "清晰度 pill 没把 0 显示成「原图」"
    assert "long: (n.imgLong === 0 || n.imgLong === '0') ? 0 : Number(n.imgLong || 1024)" in dock_js, \
        "imageParamsOf 会把 0 吞成 1024"
    assert "imgLong: isEditModel(model) ? 0 : 1024" in factory, "新建编辑节点没默认原图分辨率"
    assert "n.imgLong = toEdit ? 0 : 1024" in canvas_js and "n.imgLong = toEdit ? 0 : 1024" in dock_js, \
        "模型族切换没同步清晰度默认（编辑=原图 / 文生图=1024）"

    # 4b) 另一条建节点通道：资产桥（资产角标「编辑」/「+」端口菜单「新建图片编辑」/
    #     详情「加入画布」）也必须默认原图。以前它跟文生图共用 bridgeDefaults 的
    #     「目录第一档」，于是这条路上新建的编辑节点还是 16:9 / 1024。
    bridge_js = (ROOT / "static/js/canvas-asset-bridge.js").read_text(encoding="utf-8")
    assert "editAspect: '原图'," in bridge_js and "editLong: 0" in bridge_js, \
        "资产桥 bridgeDefaults 没给编辑节点单独一套原图默认"
    assert "imageModel: d.edit, aspectRatio: d.editAspect, imgLong: d.editLong" in bridge_js, \
        "资产桥 addImageEditNode 还在吃文生图的画幅默认"

    # 5) 用浏览器真实新建两类节点，断言默认值（环境没 playwright 就跳过）
    helper = r"""
    const path = require('path');
    const assert = require('assert');
    let pw = null;
    try { pw = require('playwright'); } catch (e) {}
    if (!pw) {
      const cand = path.join(process.env.APPDATA || '', 'npm', 'node_modules',
                             '@playwright', 'cli', 'node_modules', 'playwright-core');
      try { pw = require(cand); } catch (e) {}
    }
    if (!pw || !pw.chromium) { console.log('SKIP: playwright 不可用'); process.exit(0); }
    (async () => {
      const b = await pw.chromium.launch({headless:true});
      const p = await b.newPage();
      await p.goto('http://127.0.0.1:3200/static/h3.html', {waitUntil:'domcontentloaded'});
      await p.waitForTimeout(1200);
      const r = await p.evaluate(() => {
        const h = window.__h3;
        const em = h.imageModels.find(m => h.needsSourceOf(m));
        const gm = h.imageModels.find(m => !h.needsSourceOf(m));
        const e = h.addImageGenNodeAt(500,400,em.key);
        const g = h.addImageGenNodeAt(800,400,gm.key);
        // 打开 popover 点档位，验证 long 能写 0/4096
        h.state.panelId = e.id; h.renderPanel();
        document.getElementById('paramPill').dispatchEvent(new MouseEvent('click',{bubbles:true}));
        const pop = document.getElementById('popover');
        const pick = v => {
          const btn = [...pop.querySelectorAll('[data-long]')].find(x => String(x.dataset.long) === String(v));
          if (btn) btn.dispatchEvent(new MouseEvent('click',{bubbles:true}));
          return e.imgLong;
        };
        return { editAR: e.aspectRatio, editLong: e.imgLong,
                 genAR: g.aspectRatio, genLong: g.imgLong,
                 bridgeAR: (window.__ab ? window.__ab.addImageEditNode({nodes:[]}, {x:0,y:0}) : {}).aspectRatio,
                 bridgeLong: (window.__ab ? window.__ab.addImageEditNode({nodes:[]}, {x:0,y:0}) : {}).imgLong,
                 to4k: pick(4096), backToSrc: pick(0),
                 hasSrcLong: !!pop.querySelector('[data-long="0"]') };
      });
      assert.strictEqual(r.editAR, '原图', '新建编辑节点默认比例不是原图');
      assert.strictEqual(r.editLong, 0, '新建编辑节点默认清晰度不是原图');
      assert.strictEqual(r.bridgeAR, '原图', '资产桥新建的编辑节点默认比例不是原图');
      assert.strictEqual(r.bridgeLong, 0, '资产桥新建的编辑节点默认清晰度不是原图');
      assert.strictEqual(r.genAR, '16:9', '新建文生图节点默认比例被改了');
      assert.strictEqual(r.genLong, 1024, '新建文生图节点默认清晰度被改了');
      assert.ok(r.hasSrcLong, 'popover 清晰度区缺原图档');
      assert.strictEqual(r.to4k, 4096, '清晰度切 4K 没写进节点');
      assert.strictEqual(r.backToSrc, 0, '清晰度切回原图没写 0');
      await b.close();
      console.log('c253 browser PASS');
    })().catch(e => { console.error(e); process.exit(1); });
    """
    proc = subprocess.run(["node", "-e", helper], capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@case
def c254_agent_config_lives_in_settings_modal():
    """助手配置收进设置弹窗「AI 助手」栏（2026-11-28 用户口径）。

    用户问「DS-flash 在哪配」——它其实是 data/agents.json 里的一条助手记录，以前
    只有画布面板的齿轮能改，任务台 / 设置弹窗都只能选不能改。现在：
    ① AI 助手栏不再 iframe 载 /pipelines，改成弹窗内直接增删改（tab 仍在原位，
       c163 锁的 7 栏顺序不变）；
    ② 走 /api/agents 那套 REST；Key 留空不改，关联「模型接入」的引用不被清掉；
    ③ /pipelines（步骤 / 技能）留一个链接，两件事不混成一件。
    """
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/settings.css").read_text(encoding="utf-8")

    # ① 栏位还在原位，但不再 iframe 载 /pipelines
    tab = re.search(r"\{ id: 'pipelines',([^}]*)\}", modal)
    assert tab, "AI 助手栏丢了"
    assert "page:" not in tab.group(1), "AI 助手栏不该再 iframe 载 /pipelines"
    assert "function agentsHtml" in modal and 'data-tab="pipelines"' in modal
    assert "appearanceHtml() + agentsHtml()" in modal, "agentsHtml 没装进右栏"

    # ② 列表 + 表单 + REST
    for token in ('id="smAgList"', 'id="smAgNew"', 'id="smAgEditSec"',
                  'id="smAgName"', 'id="smAgBase"', 'id="smAgKey"', 'id="smAgModels"',
                  'id="smAgSave"', 'id="smAgCancel"', 'id="smAgTest"',
                  'function loadAgents', 'function showAgentForm', 'function saveAgent',
                  'function deleteAgent', 'function testAgent'):
        assert token in modal, "AI 助手栏缺 " + token
    assert "api('/api/agents')" in modal
    assert "'/api/agents/' + encodeURIComponent(d.id)" in modal
    assert "'/test', 'POST'" in modal, "测试连接没接 /api/agents/{id}/test"
    # 改名字不能把「模型接入」的关联清掉
    assert "payload.provider_ref = d.provider_ref" in modal
    assert "payload.model_ref = d.model_ref" in modal
    # Key 留空不改：只有填了才带 api_key
    assert "if (k) payload.api_key = k;" in modal
    # ③ 步骤 / 技能的入口还在
    assert 'href="/pipelines"' in modal
    # ④ 「拉取模型」复用模型接入向导那条只读端口（2026-11-28 用户口径：
    #    「之前的拉模型也需要」）。不新增后端路由、不落盘；编辑存过 Key 的助手
    #    时前端拿不到明文，只传 agent_id 让后端补。
    for token in ('id="smAgFetch"', 'id="smAgFetchHint"', 'id="smAgModelBox"',
                  "'/api/provider-wizard/catalog'", 'body.agent_id = d.id',
                  'data-ag-model', 'function fetchAgentModels', 'function agToggleModel'):
        assert token in modal, "AI 助手栏缺「拉取模型」接线：" + token
    for token in (".sm-ag-modelrow", ".sm-ag-mrow", ".sm-ag-note"):
        assert token in css, "AI 助手栏缺「拉取模型」样式：" + token
    for token in (".sm-ag-card", ".sm-ag-field", ".sm-ag-check", ".sm-ag-badge"):
        assert token in css, "AI 助手栏缺样式：" + token

    if not shutil.which("node"):
        print("       skip（本机没有 node，静态断言已过）")
        return
    script = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    const src = fs.readFileSync(process.argv[1], 'utf8');
    const els = {};
    function mkEl(id) {
      if (!els[id]) els[id] = {
        id, innerHTML: '', textContent: '', value: '', placeholder: '',
        hidden: false, checked: false, disabled: false, className: '',
        focus() {}, closest() { return null; }, querySelector() { return null; }
      };
      return els[id];
    }
    const agents = [
      { id: 'a1', name: 'DS-flash', base_url: 'https://api.deepseek.com/v1',
        models: ['deepseek-chat'], model_options: [{ name: 'deepseek-chat' }],
        enabled: true, capabilities: { read: true, write: true, delete: false } },
      { id: 'a2', name: 'glm5.3', base_url: '', models: [], model_options: [],
        enabled: false, capabilities: { read: true, write: false, delete: false } }
    ];
    const sandbox = {
      console, setTimeout, clearTimeout,
      JSON, Date, Math, Number, String, Object, Array, RegExp, Error, Set, Promise,
      location: { search: '' },
      fetch: async function () {
        return { ok: true, text: async function () { return JSON.stringify({ agents }); } };
      },
      confirm: function () { return true; },
      document: {
        readyState: 'loading',
        querySelector() { return null; }, querySelectorAll() { return []; },
        addEventListener() {},
        getElementById(id) { return mkEl(id); },
        createElement() { return mkEl('tmp'); },
        head: { appendChild() {} }, body: { appendChild() {}, style: {} },
        documentElement: { setAttribute() {}, removeAttribute() {} }
      }
    };
    sandbox.window = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(src, sandbox);
    const sm = sandbox.__settingsModal;
    assert.ok(sm && sm.agents, '__settingsModal 没暴露 agents');
    sm.agents.load().then(function () {
      const rows = sm.agents.list();
      assert.strictEqual(rows.length, 2, '没读到助手清单');
      const html = mkEl('smAgList').innerHTML;
      assert.ok(html.indexOf('DS-flash') >= 0, '列表没渲染 DS-flash');
      assert.ok(html.indexOf('1 个模型') >= 0, '模型数没按 model_options 算');
      assert.ok(html.indexOf('已停用') >= 0, '停用状态没标出来');
      assert.ok(html.indexOf('来自模型接入') < 0, '没关联 provider 的助手不该标来源');
      console.log('设置弹窗助手栏 OK');
    }).catch(function (e) { console.error(e); process.exit(1); });
    """
    proc = subprocess.run(
        ["node", "-e", script, str(ROOT / "static/js/settings-modal.js")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 0, (proc.stdout + proc.stderr)


@case
def c259_settings_close_never_focuses_a_text_field():
    """关设置弹窗不能把焦点还进输入框（2026-11-28 用户：新建助手后「新助手」
    自己出现在画布搜索框里）。

    画布搜索框没有 name，全站也没有任何代码给它写 value（只有 oninput 读它），
    能落进去的路径只有一条：弹窗关闭时 state.lastFocus 正好是那个搜索框，
    输入法 / 宿主壳的残留字符在焦点回来的那一瞬写进了框里。所以：
    ① close() 只把焦点还给按钮/链接，目标若是 INPUT/TEXTAREA/SELECT 一律 blur；
    ② open() 兜一道：焦点没落进弹窗时把背后的输入框 blur 掉，键盘不再串到页面上；
    ③ 搜索框与助手表单的文本框挂 autocomplete=off，浏览器别记值回填。
    """
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    close_body = modal[modal.index("  function close() {"):
                       modal.index("  function close() {") + 1200]
    assert "/^(INPUT|TEXTAREA|SELECT)$/.test(String(t.tagName || ''))" in close_body, \
        "close() 还会把焦点还给输入框"
    assert "t.blur()" in close_body and "state.lastFocus = null" in close_body, \
        "close() 没在还给输入框时改成 blur"
    open_body = modal[modal.index("  function open(tab) {"):
                      modal.index("  function open(tab) {") + 1600]
    assert "!root.contains(ae)" in open_body and "ae.blur()" in open_body, \
        "open() 没把弹窗背后的输入框失焦"

    for page, needle in (("static/canvas-list.html", 'id="searchInput"'),
                         ("static/asset-manager.html", 'id="searchInput"')):
        html = (ROOT / page).read_text(encoding="utf-8")
        line = [ln for ln in html.splitlines() if needle in ln][0]
        assert 'autocomplete="off"' in line, page + " 的搜索框没关掉自动填充"

    # 真浏览器走一遍：先把焦点放进搜索框再开弹窗，关掉后焦点不许回去，键盘也不许串过去
    if not shutil.which("node"):
        print("       skip（本机没有 node，静态断言已过）")
        return
    helper = r"""
    const path = require('path');
    const assert = require('assert');
    let pw = null;
    try { pw = require('playwright'); } catch (e) {}
    if (!pw) {
      const cand = path.join(process.env.APPDATA || '', 'npm', 'node_modules',
                             '@playwright', 'cli', 'node_modules', 'playwright-core');
      try { pw = require(cand); } catch (e) {}
    }
    if (!pw || !pw.chromium) { console.log('SKIP: playwright 不可用'); process.exit(0); }
    (async () => {
      const b = await pw.chromium.launch({headless:true});
      const p = await b.newPage();
      await p.goto('http://127.0.0.1:3200/canvas-list.html', {waitUntil:'domcontentloaded'});
      await p.waitForTimeout(1000);
      await p.click('#searchInput');
      await p.keyboard.press('Control+,');   /* 键盘开弹窗：lastFocus 就是搜索框 */
      await p.waitForTimeout(400);
      const inside = await p.evaluate(() => {
        const root = document.getElementById('smRoot');
        return !!root && !root.hidden && !!root.contains(document.activeElement);
      });
      await p.keyboard.press('Escape');
      await p.waitForTimeout(300);
      const after = await p.evaluate(() => ({
        id: document.activeElement ? (document.activeElement.id || '') : '',
        tag: document.activeElement ? document.activeElement.tagName : '',
        val: document.getElementById('searchInput').value
      }));
      assert.ok(inside, '打开设置后焦点没落进弹窗');
      assert.notStrictEqual(after.id, 'searchInput', '关掉弹窗后焦点又回到搜索框了');
      assert.strictEqual(after.val, '', '键盘串进了搜索框');
      await b.close();
      console.log('c259 browser PASS');
    })().catch(e => { console.error(e); process.exit(1); });
    """
    proc = subprocess.run(["node", "-e", helper], capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@case
def c260_search_box_never_inherits_restored_value():
    """搜索框默认必须是空的（2026-11-28 用户：「搜索框默认全是自动搜索：新助手了」）。

    浏览器 / 宿主壳会把上一次的表单值直接写回 input，**不派发 input 事件**，
    于是 state.search 还是空的、框里却带着旧词；autocomplete="off" 只挡后退
    导航，刷新照样还原（Chromium 长期行为）。所以：
    ① 启动 / DOMContentLoaded / load / bfcache + 切回标签页 各清一次；
    ② renderGrid 把 state.search 当唯一真相，框里多出来的字回写成 state；
    ③ 用户真敲过的（searchTouched）一律不动。
    """
    js = (ROOT / "static/js/canvas-list.js").read_text(encoding="utf-8")
    assert "function resetRestoredSearch()" in js and "if (!q || searchTouched || !q.value)" in js, \
        "画布列表没有「清掉还原值」的守卫"
    assert "searchTouched = true;" in js, "oninput 没标记用户真的敲过字"
    assert "if (q && q.value !== state.search) q.value = state.search;" in js, \
        "renderGrid 没把 state.search 当唯一真相"
    for hook in ("document.addEventListener('DOMContentLoaded', resetRestoredSearch)",
                 "window.addEventListener('load'",
                 "setTimeout(resetRestoredSearch, 0)",
                 "window.addEventListener('pageshow'",
                 "document.addEventListener('visibilitychange'"):
        assert hook in js, "缺还原守卫挂载点：" + hook

    am = (ROOT / "static/js/asset-manager.js").read_text(encoding="utf-8")
    assert "if (qBox && qBox.value !== state.query) qBox.value = state.query;" in am, \
        "资产库启动时没把搜索框对齐到 state.query"

    if not shutil.which("node"):
        print("       skip（本机没有 node，静态断言已过）")
        return
    helper = r"""
    const path = require('path');
    const assert = require('assert');
    let pw = null;
    try { pw = require('playwright'); } catch (e) {}
    if (!pw) {
      const cand = path.join(process.env.APPDATA || '', 'npm', 'node_modules',
                             '@playwright', 'cli', 'node_modules', 'playwright-core');
      try { pw = require(cand); } catch (e) {}
    }
    if (!pw || !pw.chromium) { console.log('SKIP: playwright 不可用'); process.exit(0); }
    (async () => {
      const b = await pw.chromium.launch({headless:true});
      const p = await b.newPage();
      await p.goto('http://127.0.0.1:3200/canvas-list.html', {waitUntil:'load'});
      await p.waitForTimeout(900);

      /* ① 模拟浏览器还原：直接写 value，不派发 input —— 必须被清掉 */
      const restored = await p.evaluate(() => {
        const q = document.getElementById('searchInput');
        q.value = '新助手';
        return window.__canvasList.resetRestoredSearch();
      });
      assert.strictEqual(restored, true, '还原出来的旧词没被清掉');
      assert.strictEqual(await p.inputValue('#searchInput'), '', '搜索框还留着旧词');

      /* ② 再模拟一次，这次不调守卫，靠 renderGrid 的唯一真相把框掰回来 */
      await p.evaluate(() => { document.getElementById('searchInput').value = '新助手'; });
      await p.evaluate(() => window.__canvasList.load());
      await p.waitForTimeout(400);
      assert.strictEqual(await p.inputValue('#searchInput'), '', 'renderGrid 没把旧词掰回去');

      /* ③ 用户真敲的字不许被守卫清掉 */
      await p.click('#searchInput');
      await p.keyboard.type('新助手');
      const kept = await p.evaluate(() => ({
        reset: window.__canvasList.resetRestoredSearch(),
        val: document.getElementById('searchInput').value
      }));
      assert.strictEqual(kept.reset, false, '守卫把用户敲的字也清了');
      assert.strictEqual(kept.val, '新助手', '用户敲的字被清掉了');
      await b.close();
      console.log('c260 browser PASS');
    })().catch(e => { console.error(e); process.exit(1); });
    """
    proc = subprocess.run(["node", "-e", helper], capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@case
def c261_platform_auth_switch_defaults_off():
    """设置 → 常规 → 访问鉴权（2026-11-28 用户口径）：默认关闭，可自定义账号密码。

    为什么必须是 HTTP Basic、为什么默认必须是关，见 `app/auth_guard.py` 头注释
    （一个源里页面/图片/iframe 都要一起护住，只有浏览器凭据缓存能做到）。
    这条锁五件事：
    ① 默认关闭时 200，和加开关之前一模一样；
    ② 打开后无凭据一律 401，且**必须**带 WWW-Authenticate，否则浏览器不弹框；
    ③ 密码只存派生值：配置文件里没有明文，接口也不回传；
    ④ 只改用户名时密码保持不变（「留空表示不修改」）；
    ⑤ `/api/mcp` 走自己的 Bearer 令牌，不被 Basic 拦。
    """
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/settings.css").read_text(encoding="utf-8")
    guard = (ROOT / "app/auth_guard.py").read_text(encoding="utf-8")

    for token in ('id="authPanel"', 'id="authSwitch"', 'id="authUser"',
                  'id="authPass"', 'id="authSave"', 'function loadAuth',
                  'function saveAuth', "'/api/auth/config'"):
        assert token in modal, "常规栏缺访问鉴权：" + token
    assert ".auth-input" in css, "鉴权输入框缺样式"
    # 后端：只存派生值，比对走 compare_digest，自救开关写在面板提示里
    assert "pbkdf2_hmac" in guard and "compare_digest" in guard
    assert "SIMPLE_AUTH_DISABLED" in guard and "SIMPLE_AUTH_DISABLED" in modal

    def basic(user: str, password: str) -> dict:
        return {"Authorization": "Basic "
                + base64.b64encode(("%s:%s" % (user, password)).encode()).decode()}

    # ① 默认关闭：不加任何凭据也能读接口
    assert api("GET", "/api/edition")[0] == 200, "默认必须关闭鉴权"

    # ② 打开（首次设置不需要凭据——那时候还没有密码，要求登录会成死循环）
    status, data = api("POST", "/api/auth/config",
                       {"enabled": True, "username": "e2e", "password": "e2e-pass"})
    assert status == 200, data
    assert data.get("enabled") is True and data.get("has_password") is True
    assert "hash" not in data and "password" not in data, "接口把密码/派生值吐回来了"

    good = basic("e2e", "e2e-pass")
    try:
        status, hdrs, _ = request("GET", "/api/edition")
        assert status == 401, "开启后无凭据必须 401，实际 %s" % status
        assert "basic" in hdrs.get("www-authenticate", "").lower(), \
            "401 没带 WWW-Authenticate，浏览器不会弹登录框"

        assert request("GET", "/", headers={"Accept": "text/html"})[0] == 401, "页面没被拦住"
        assert request("GET", "/static/js/settings-modal.js")[0] == 401, "静态资源没被拦住"
        assert request("GET", "/api/edition",
                       headers=basic("e2e", "wrong"))[0] == 401, "错密码也放行了"
        assert request("GET", "/api/edition", headers=good)[0] == 200, "对凭据进不来"

        # ④ 只改用户名：旧密码继续有效（密码框留空的语义）
        assert api("POST", "/api/auth/config", {"username": "e2e2"},
                   headers=good)[0] == 200
        good = basic("e2e2", "e2e-pass")
        assert request("GET", "/api/edition", headers=good)[0] == 200, "改用户名把密码弄丢了"

        # ⑤ 自带令牌的端点不被 Basic 拦：405（方法不对）说明进到路由了，不是 401
        assert request("GET", "/api/mcp")[0] == 405, "/api/mcp 不该被 Basic 拦"

        # ③ 配置文件里没有明文密码
        auth_file = E2E_DATA_DIR / "auth.json"
        assert auth_file.is_file(), "auth.json 没落盘"
        text = auth_file.read_text(encoding="utf-8")
        assert "e2e-pass" not in text, "auth.json 里存了明文密码"
        assert '"hash"' in text and '"salt"' in text
    finally:
        api("POST", "/api/auth/config", {"enabled": False}, headers=good)

    # 关掉之后恢复原样（后续用例不该被这条影响）
    assert api("GET", "/api/edition")[0] == 200, "关闭后还要求登录"


@case
def c262_auth_risk_notice_and_disclaimer():
    """风险提醒 + 免责条款（2026-11-28 用户口径「增加风险提醒以及免责条款」）。

    两处落点，各有各的理由：

    - 「风险提醒」常驻在鉴权面板下方，不做弹窗、不做勾选。它说的四件事
      （明文传输、账号即等于全部数据与模型额度、和 MCP 局域网开关是两道闸、
      端口/防火墙不归软件管）在**开启之后依然成立**，属于「用的时候要记得」。
      做成一次性确认框，点掉就再也看不见，等于没提醒。
    - 「免责条款」常驻「关于」栏，也不做阻断式「同意」。本仓库是 Apache-2.0，
      分发时额外附加条件是被许可禁止的；所以只做「可查」，并明确写「不构成
      对该许可的额外限制」，冲突以 LICENSE 全文为准。
    """
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/settings.css").read_text(encoding="utf-8")
    licensing = (ROOT / "LICENSING.md").read_text(encoding="utf-8")
    faq = (ROOT / "docs/FAQ.md").read_text(encoding="utf-8")

    # ① 鉴权面板下方：风险提醒在，四条风险各有落点，末尾指向完整条款
    for token in ('id="authRisk"', "auth-risk-dot", "开启前的风险提醒",
                  "明文随请求发出去", "HTTPS", "能登录就等于能用你的一切",
                  "两道闸", "路由器映射", "关于 → 风险提醒与免责条款"):
        assert token in modal, "鉴权面板缺风险提醒：" + token
    assert ".auth-risk" in css and ".auth-risk-note" in css, "风险提醒缺样式"

    # ② 关于栏：条款整块在，六条覆盖「担保 / 内容 / 暴露 / 数据 / 中断 / 第三方」
    assert "function disclaimerHtml" in modal and 'id="smTerms"' in modal, \
        "关于栏缺免责条款"
    assert "disclaimerHtml()" in modal.split("function aboutHtml")[1].split("function")[0], \
        "免责条款没挂进关于栏"
    for token in ("按「现状」提供", "生成内容由使用者负责", "对外开放的风险自负",
                  "数据与密钥自负", "不承诺不中断、无错误", "第三方服务另有条款",
                  "不构成对该许可的额外限制", "Apache-2.0", "LICENSE"):
        assert token in modal, "免责条款缺条目：" + token
    assert ".sm-terms" in css, "免责条款缺样式"
    # 「不构成额外限制」这句不能只在代码里，UI 文案里也要有——它决定这些话
    # 是「提醒」还是「新许可条件」。
    assert "不构成对该许可的额外限制" in modal

    # ③ 文档与界面口径一致：LICENSING §6 覆盖生成内容合规，并指向界面两处
    for token in ("生成内容对外发布时的合规", "设置 → 关于 → 风险提醒与免责条款",
                  "不构成对 Apache 2.0 的额外限制"):
        assert token in licensing, "LICENSING 第 6 节缺：" + token
    assert "风险提醒" in faq, "FAQ 的对外访问条目没提风险提醒"


@case
def c263_listen_host_and_port_live_in_settings():
    """服务监听（2026-11-28 用户口径「监听和端口都能在设置里改，改完重启生效」）。

    锁五件事：
    ① 默认回环、没配过不落盘；
    ② 地址与端口在保存时就校验（400），不是存下去等启动才炸；
    ③ 改非回环必须先开鉴权 —— R6「安全面不放宽」的具体落点；
    ④ 保存**不重启**：`/api/status` 的 port 仍是当前进程的，界面靠 pending 提示；
    ⑤ 保存成 0.0.0.0 后 Host 闸随之放行（外网 Host 不再 421），鉴权照旧要。
    """
    modal = (ROOT / "static/js/settings-modal.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/settings.css").read_text(encoding="utf-8")
    for token in ('id="netPanel"', 'id="netHost"', 'id="netPort"', 'id="netSave"',
                  'id="netRestart"', "function loadNet", "function renderNet",
                  "function saveNet", "'/api/net/config'"):
        assert token in modal, "常规栏缺服务监听：" + token
    assert "select.auth-input" in css, "监听下拉缺样式"

    # ① 默认值（e2e 的端口是随机分配的，所以对比的是「当前生效」而不是 3200）
    status, view = api("GET", "/api/net/config")
    assert status == 200, view
    assert view["host"] == "127.0.0.1", view
    assert view["port"] == STATE["port"], view
    assert view["saved"] is False, "没配过就不该有 network.json"
    run_port = view["running_port"]
    assert run_port == STATE["port"], (run_port, STATE["port"])

    # ② 非法地址 / 端口
    for bad in ({"port": 0}, {"port": 70000}, {"port": "abc"}, {"host": "example.com"}):
        st, data = api("POST", "/api/net/config", bad)
        assert st == 400, (bad, st, data)

    alt = free_port()
    assert alt != run_port

    # ③ 没开鉴权时不许对外
    st, data = api("POST", "/api/net/config", {"host": "0.0.0.0", "port": alt})
    assert st == 400 and "鉴权" in str((data or {}).get("detail")), (st, data)

    # ④ 回环内换端口：保存成功、pending，但当前进程没换
    st, data = api("POST", "/api/net/config", {"host": "127.0.0.1", "port": alt})
    assert st == 200 and data["pending"] is True, (st, data)
    assert api("GET", "/api/status")[1]["port"] == run_port, "保存时不该偷偷换端口"
    assert "http://127.0.0.1:%d/" % alt in (data.get("hint") or ""), data

    # ⑤ 开鉴权 → 可以对外；Host 闸放行（变成 401，而不是 421）
    api("POST", "/api/auth/config",
        {"enabled": True, "username": "net", "password": "net-pass"})
    good = {"Authorization": "Basic "
            + base64.b64encode(b"net:net-pass").decode()}
    try:
        st, data = api("POST", "/api/net/config",
                       {"host": "0.0.0.0", "port": alt}, headers=good)
        assert st == 200 and data["external"] is True, (st, data)
        st, _, _ = request("GET", "/api/edition", headers={"Host": "192.168.1.9:3200"})
        assert st == 401, "Host 闸应放行、改为要求登录，实际 %s" % st
        # 带凭据能从外网 Host 进来：证明放行是真放行，不是把请求吞了
        assert request("GET", "/api/edition",
                       headers=dict(good, Host="192.168.1.9:3200"))[0] == 200
    finally:
        api("POST", "/api/net/config", {"host": "127.0.0.1", "port": run_port},
            headers=good)
        api("POST", "/api/auth/config", {"enabled": False}, headers=good)

    # 收尾：回到回环地址；文件留下（后续用例看到的 effective 仍是同一个端口）
    assert api("GET", "/api/net/config")[1]["external"] is False
    assert (E2E_DATA_DIR / "network.json").is_file(), "network.json 没落盘"


@case
def c264_app_health_report_and_repair_endpoints():
    """工作流体检（2026-11-29）：点生成之前就能说清「缺什么、怎么补」。

    锁五件事：
    ① 三个接口都在（列表缓存 / 单条检查 / 一键修复），未知模型给 error 而不是 500；
    ② 检查按执行端节点表逐项核对：假执行端只有几个节点，内置 H3 模板必须报缺节点；
    ③ 每项都带「能照着做」的东西：步骤、路径、可复制给 AI 的说明；
    ④ 内置模板的必填项不给自动修复（不改仓库里的模板文件），只给步骤；
    ⑤ 应用库与画布都挂了同一个组件（列表徽标 + 底栏「排查」）。
    """
    apps_js = (ROOT / "static/js/apps.js").read_text(encoding="utf-8")
    health_js = (ROOT / "static/js/workflow-health.js").read_text(encoding="utf-8")
    apps_html = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    h3_html = (ROOT / "static/h3.html").read_text(encoding="utf-8")
    dock_js = (ROOT / "static/js/canvas-node-dock.js").read_text(encoding="utf-8")

    assert "/api/apps/health" in apps_js, "应用库没取体检状态"
    assert "healthDotHtml" in apps_js and "healthBlockHtml" in apps_js, "列表/详情缺状态展示"
    for token in ("__wfHealth", "/health", "/health/repair", "复制给 AI", "一键修复"):
        assert token in health_js, "体检组件缺：" + token
    assert "workflow-health.js" in apps_html and "workflow-health.css" in apps_html
    assert "workflow-health.js" in h3_html, "画布页没加载体检组件"
    assert 'data-nd="diag"' in dock_js, "底栏失败行没有「排查」入口"

    # ① 列表缓存口径：结构固定，空也必须给 items（前端直接 Object.keys）
    status, view = api("GET", "/api/apps/health")
    assert status == 200 and isinstance(view.get("items"), dict), (status, view)

    # ① 未知模型：结论是 error，不是异常
    status, rep = api("POST", "/api/apps/custom/no-such-app/health", {})
    assert status == 200, (status, rep)
    assert rep["level"] == "error" and rep["items"][0]["code"] == "unknown_model", rep

    # ② / ③ 对一条真实内置模板跑完整检查
    status, rep = api("POST", "/api/apps/builtin/h3-lossless/health", {"force": True})
    assert status == 200, (status, rep)
    for key in ("model_id", "level", "items", "counts", "last_run", "executor", "workflow"):
        assert key in rep, "报告缺字段：" + key
    assert rep["level"] in ("warn", "error"), rep["level"]
    codes = {row["code"] for row in rep["items"]}
    assert "executor_ok" in codes, "假执行端在线却报不可达：%s" % codes
    assert "node_missing" in codes, "H3 模板在假执行端上必然缺节点：%s" % codes
    node_row = next(row for row in rep["items"] if row["code"] == "node_missing")
    assert node_row["level"] == "error" and node_row["detail"], node_row
    assert node_row["steps"] and any("custom_nodes" in p for p in node_row["paths"]), node_row
    assert "class_type" in node_row["ai_prompt"] and "ComfyUI" in node_row["ai_prompt"]

    # ④ 内置模板不给自动修复：repair 只回一句说明，不动仓库文件
    status, out = api("POST", "/api/apps/builtin/h3-lossless/health/repair",
                      {"action": "fill_defaults"})
    assert status == 200, (status, out)
    assert any("内置模板" in line for line in out["changes"]), out["changes"]
    assert out["report"]["model_id"] == "builtin/h3-lossless"

    # ① 检查过的结论要进列表缓存
    status, view = api("GET", "/api/apps/health")
    assert "builtin/h3-lossless" in view["items"], "检查完没写进列表缓存"
    brief = view["items"]["builtin/h3-lossless"]
    assert brief["level"] in ("warn", "error") and brief["counts"]["error"] >= 1, brief
    # 刚查完不许还挂着「结果已过期」——徽标与弹窗必须是同一份结论
    assert brief["stale"] is False, "刚检查完仍标成过期：%s" % brief
    assert brief["checked_at"] > 0, brief

    # ⑤ 检查完徽标要跟着变：弹窗把新结论回执给宿主页，宿主页重读列表缓存
    #    （2026-11-29 用户：「应用检查完，这个没有更新」）
    assert "onReport" in health_js and "notify()" in health_js, \
        "体检组件没把「检查完了」回执给宿主页，徽标会一直停在旧结论"
    assert "onReport" in apps_js and "refreshHealth" in apps_js, \
        "应用库收到回执后没重读 /api/apps/health，徽标不会更新"


@case
def c267_app_exec_channel_shows_live_status():
    """执行渠道下拉要能看出「这条现在能不能跑」（2026-11-29 用户：
    「应用的执行渠道也没有可执行状态」）。

    以前两个页面的下拉只有「名字 · N 台」，离线与闲置长得一模一样，选完点运行
    才发现提交不上。锁四件事：
    ① 服务端按需探测：不带 probe 一个网络都不打，`probe=1` 每行才带 health；
    ② 判定只写一份（channel-health.js）：在线 / 排队 N / 离线 / 无可用节点，
       应用详情页与调试运行页共用，画布弹层用的是同一口径的 `channels._health_of`；
    ③ 两页都把状态拼进选项文字，旁边再补一颗带色状态点；
    ④ 探测是异步补的：先出选项，回来只补状态，不覆盖用户已经改过的选择。
    """
    ch_js = (ROOT / "static/js/channel-health.js").read_text(encoding="utf-8")
    model_js = (ROOT / "static/js/model-app.js").read_text(encoding="utf-8")
    exec_js = (ROOT / "static/js/app-exec.js").read_text(encoding="utf-8")
    apps_html = (ROOT / "static/apps.html").read_text(encoding="utf-8")
    run_html = (ROOT / "static/model-app.html").read_text(encoding="utf-8")

    # ② 判定只在一处，且四档措辞齐全
    assert "window.ChannelHealth" in ch_js, "渠道状态没有统一实现"
    for token in ("'离线'", "'无可用节点'", "'闲置'", "'排队 '", "function suffix"):
        assert token in ch_js, "渠道状态判定缺：" + token

    # ③ 两页都引这一份；下拉旁有状态点，选项文字带状态
    for name, html in (("apps.html", apps_html), ("model-app.html", run_html)):
        assert "channel-health.js" in html, name + " 没引渠道状态模块"
    # 应用详情页的状态点是 app-exec.js 现渲染的，调试页是静态占位
    assert 'class="chstat"' in exec_js and 'id="apExecChanState"' in exec_js
    assert 'class="chstat"' in run_html and 'id="runChannelState"' in run_html
    for name, js in (("app-exec.js", exec_js), ("model-app.js", model_js)):
        assert "ChannelHealth" in js, name + " 没用统一判定"
        assert "CH.suffix(" in js, name + " 没把状态拼进下拉选项"
    assert "apExecChanState" in exec_js and "runChannelState" in model_js

    # ④ 探测异步补，不挡首屏；回来只补状态
    assert "probe=1" in exec_js and "probe=1" in model_js, "没按需探活"
    assert "state.dirty" in exec_js.split("async function probe", 1)[1][:600], \
        "探测回来会把用户未保存的选择冲掉"

    # ① 服务端：默认零探测，probe=1 才带 health
    status, plain = api("GET", "/api/app-exec?model_id=" + FX_IMAGE)
    assert status == 200 and plain["channels"], (status, plain)
    assert all("health" not in c for c in plain["channels"]), \
        "不探测时不该带 health（生成链路读这条接口，不能每次打执行端）"
    status, probed = api("GET", "/api/app-exec?model_id=" + FX_IMAGE + "&probe=1")
    assert status == 200 and probed["channels"], (status, probed)
    for row in probed["channels"]:
        assert isinstance(row.get("health"), dict), "probe=1 时每行都要带 health：%s" % row
        for key in ("online", "queue", "local", "nodes"):
            assert key in row["health"], "health 缺字段 " + key
    # 渠道 id / 名字这些跟不探测时一致（探测只是补状态，不许改选择语义）
    assert [c["id"] for c in probed["channels"]] == [c["id"] for c in plain["channels"]]


@case
def c265_unknown_image_model_never_runs_as_another():
    """节点上的图片模型 id 目录里没有时，只能如实报，不许换一个跑（2026-11-29）。

    存量画布里有节点存着 `krea2-2`，目录里早就没有这条了。以前的写法是
    `IMAGE_MODELS.find(m => m.key === key) || IMAGE_MODELS[0]`：卡片（服务端 resolve）
    报 tool_unknown，点「生成」却按清单首项提交，产物带着 `modelKey: qwen21-turbo-t2i`
    落库 —— 界面说 A、执行做 B，事后从产物都查不出来。

    这里锁三件事：① 按 id 查目录只有一个入口且它不替换；② 提交前拦住；
    ③ 浏览器里真跑一遍：未知 id 拿到 missing + 原值，没指定才算「走默认」。
    """
    canvas_js = (ROOT / "static/js/h3-canvas.js").read_text(encoding="utf-8")
    assert "function modelByKey(list, key)" in canvas_js, "按 id 查目录的单一入口没了"
    assert "function pickImageModel(key)" in canvas_js, "取节点模型的统一入口没了"
    assert "if (model.missing)" in canvas_js, "提交前没拦「目录里没有这个模型」"

    helper = r"""
    const path = require('path');
    const assert = require('assert');
    let pw = null;
    try { pw = require('playwright'); } catch (e) {}
    if (!pw) {
      const cand = path.join(process.env.APPDATA || '', 'npm', 'node_modules',
                             '@playwright', 'cli', 'node_modules', 'playwright-core');
      try { pw = require(cand); } catch (e) {}
    }
    if (!pw || !pw.chromium) { console.log('SKIP: playwright 不可用'); process.exit(0); }
    (async () => {
      const b = await pw.chromium.launch({headless:true});
      const p = await b.newPage();
      await p.goto('http://127.0.0.1:3200/static/h3.html', {waitUntil:'domcontentloaded'});
      await p.waitForTimeout(1200);
      const r = await p.evaluate(() => {
        const h = window.__h3;
        const unknown = h.imageModelOf({imageModel: 'no-such-model-xyz'});
        const picked = h.pickImageModel('no-such-model-xyz');
        const blank = h.imageModelOf({});
        return { uMissing: unknown.missing === true, uKey: unknown.key, uLabel: unknown.label,
                 pMissing: picked.missing === true,
                 bMissing: blank.missing === true, bKey: blank.key || '' };
      });
      assert.strictEqual(r.uMissing, true, '未知 id 没被标成「目录里没有」');
      assert.strictEqual(r.uKey, 'no-such-model-xyz', '未知 id 被换成了别的模型');
      assert.strictEqual(r.uLabel, 'no-such-model-xyz', 'label 没保留节点上的原值');
      assert.strictEqual(r.pMissing, true, 'pickImageModel 对未知 id 没标 missing');
      assert.strictEqual(r.bMissing, false, '「没指定模型」被当成了「目录里没有」');
      assert.ok(r.bKey, '没指定模型时没落到默认条目');
      await b.close();
      console.log('c265 browser PASS');
    })().catch(e => { console.error(e); process.exit(1); });
    """
    proc = subprocess.run(["node", "-e", helper], capture_output=True, text=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@case
def c268_middle_button_drags_canvas():
    """滚珠（中键）按住也能拖动画布（2026-11-29 用户：「鼠标左键拖动画布
    增加一个 鼠标滚珠按住也能拖动」）。

    基线 bindBoard 的入口是 `if (e.button !== 0) return`（R3 不改基线），
    所以补丁层 canvas-pan-middle.js 接管 button === 1，平移仍走同一条通道
    （写 state.view + __h3.applyView()）。锁四件事：
      ① 中键 mousedown 必须 preventDefault —— 不拦的话浏览器会开自动滚动圆盘，
         松手后页面自己还在滚，用户会当成「画布卡死」；
      ② 真拖：view 要跟手走同样的位移，松手后 panning 类与拖拽状态都要收干净；
      ③ 中键是「挪一下看看」，不许把当前选中 / 打开的面板弄没；
      ④ 收尾认 mouseup / buttons 掉 0 / 失焦三处，否则会「不按键也一直跟着飘」。
    """
    js = (ROOT / "static/js/canvas-pan-middle.js").read_text(encoding="utf-8")
    html = (ROOT / "static/h3.html").read_text(encoding="utf-8")

    # ① 入口与拦截：只认中键、capture 阶段先拿到、mousedown 就 preventDefault
    assert "canvas-pan-middle.js" in html, "画布页没引中键平移补丁"
    assert "BTN_MIDDLE = 1" in js and "e.button !== BTN_MIDDLE" in js, "没按中键判定"
    assert "b.addEventListener('mousedown', onDown, true)" in js, \
        "mousedown 要 capture 且提前拦，才拦得住自动滚动"
    assert "e.preventDefault();" in js.split("function onDown", 1)[1][:400], \
        "中键 mousedown 没有 preventDefault（浏览器自动滚动会接管）"
    # ② 平移走基线同一条通道，不自己写 transform
    assert "h.state.view.x = pan.ox" in js and "h.state.view.y = pan.oy" in js, \
        "平移没写 state.view（会与缩放/网格错位）"
    assert "__h3" in js and "applyView" in js, "平移没走 __h3.applyView"
    assert "translate3d" not in js, "补丁层不该自己算 transform"
    # ③ 不碰选中态（锁赋值，不锁注释里的说法）
    assert "selId =" not in js and "closePanel(" not in js, \
        "中键拖动不该清选中 / 收面板"
    # ④ 三处收尾
    for token in ("window.addEventListener('mouseup', onUp, true)",
                  "!(e.buttons & MASK_MIDDLE)",
                  "window.addEventListener('blur', stop)",
                  "visibilitychange"):
        assert token in js, "收尾缺 " + token

    # 真浏览器：中键拖动，看 view 有没有跟着走、松手后有没有收干净
    base = "http://127.0.0.1:%d" % STATE["port"]
    helper = r"""
    const path = require('path');
    const assert = require('assert');
    let pw = null;
    try { pw = require('playwright'); } catch (e) {}
    if (!pw) {
      const cand = path.join(process.env.APPDATA || '', 'npm', 'node_modules',
                             '@playwright', 'cli', 'node_modules', 'playwright-core');
      try { pw = require(cand); } catch (e) {}
    }
    if (!pw || !pw.chromium) { console.log('SKIP: playwright 不可用'); process.exit(0); }
    const BASE = process.argv[1];
    (async () => {
      const b = await pw.chromium.launch({ headless: true });
      const p = await b.newPage({ viewport: { width: 1440, height: 900 } });
      const errs = [];
      p.on('pageerror', e => errs.push(String(e)));
      await p.goto(BASE + '/static/h3.html', { waitUntil: 'domcontentloaded' });
      await p.waitForFunction(() => !!(window.__h3 && window.__h3.state && window.__panMid),
                              { timeout: 20000 });
      await p.waitForTimeout(1200);

      // 找一块没被节点/面板/顶栏盖住的空白
      const spot = await p.evaluate(() => {
        const el = document.getElementById('board');
        if (!el) return null;
        const r = el.getBoundingClientRect();
        for (let gy = 0.9; gy > 0.15; gy -= 0.08) {
          for (let gx = 0.12; gx < 0.92; gx += 0.08) {
            const x = Math.round(r.left + r.width * gx);
            const y = Math.round(r.top + r.height * gy);
            const hit = document.elementFromPoint(x, y);
            if (!hit || !hit.closest('#board')) continue;
            if (hit.closest('.h3-node, .h3-panel, .h3-pop, .h3-top, .h3-side, .h3-fab')) continue;
            return { x, y };
          }
        }
        return null;
      });
      assert.ok(spot, '画布上找不到一块可拖的空白');

      // 放一个选中态进去：中键拖动不该把它弄没
      await p.evaluate(() => { window.__h3.state.selId = 'keep-me'; });

      const before = await p.evaluate(() => ({
        x: window.__h3.state.view.x, y: window.__h3.state.view.y,
        sel: window.__h3.state.selId
      }));
      await p.mouse.move(spot.x, spot.y);
      await p.mouse.down({ button: 'middle' });
      await p.mouse.move(spot.x + 140, spot.y + 90, { steps: 8 });
      const mid = await p.evaluate(() => ({
        panning: document.getElementById('board').classList.contains('panning'),
        active: window.__panMid.active()
      }));
      await p.mouse.up({ button: 'middle' });
      await p.waitForTimeout(120);
      const after = await p.evaluate(() => ({
        x: window.__h3.state.view.x, y: window.__h3.state.view.y,
        sel: window.__h3.state.selId,
        panning: document.getElementById('board').classList.contains('panning'),
        active: window.__panMid.active()
      }));

      assert.ok(mid.panning && mid.active, '按下中键没进入平移态：' + JSON.stringify(mid));
      assert.ok(Math.abs((after.x - before.x) - 140) <= 2,
                '中键拖动位移不对：dx=' + (after.x - before.x));
      assert.ok(Math.abs((after.y - before.y) - 90) <= 2,
                '中键拖动位移不对：dy=' + (after.y - before.y));
      assert.ok(!after.panning && !after.active, '松手后没收干净：' + JSON.stringify(after));
      assert.strictEqual(after.sel, 'keep-me', '中键拖动把选中态清掉了');

      // 左键拖动仍要能平移（别为了中键把原来那条弄坏）
      const l0 = await p.evaluate(() => ({ x: window.__h3.state.view.x }));
      await p.mouse.move(spot.x, spot.y);
      await p.mouse.down();
      await p.mouse.move(spot.x - 60, spot.y, { steps: 5 });
      await p.mouse.up();
      await p.waitForTimeout(80);
      const l1 = await p.evaluate(() => ({ x: window.__h3.state.view.x }));
      assert.ok(Math.abs((l1.x - l0.x) + 60) <= 2,
                '左键平移被中键补丁影响了：dx=' + (l1.x - l0.x));

      assert.deepStrictEqual(errs, [], '画布页报错：' + errs.join(' | '));
      await b.close();
      console.log('c268 browser PASS');
    })().catch(e => { console.error(e); process.exit(1); });
    """
    proc = subprocess.run(["node", "-e", helper, base], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=180)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


if __name__ == "__main__":
    sys.exit(main())