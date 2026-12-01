# -*- coding: utf-8 -*-
"""画布工具包（canvas tool pack）：zip 里声明「一个节点 + 一份 ffmpeg 配方」，
装到本机后画布多一个自定义节点，把视频片段连进来即可用**本机 ffmpeg** 合成出片。

为什么要有这层：
  云海的自定义节点能声明 driver=http（把上游连线素材收集成 refs.videos 打到本地
  端点），但一直缺一个「能合成视频的本地端点」——合成能力先前全压在 ComfyUI 上。
  这里补一个通用的本地 ffmpeg 端点 + 工具包安装入口：
    * 工具包 = 一个 zip：manifest.json（节点声明 + 声明式配方 steps）
    * 安装 = 校验 manifest → 存配方到 data/canvas-tools/<id>/ → 节点声明落进
      node_spec 的扩展目录（画布下次读目录就能看见）
    * 执行 = 自定义节点点生成 → /api/canvas/resources/compose 按 bind 组装 body →
      前端 fetch 到 /api/canvas/tools/compose → 本机 ffmpeg 拼接/字幕/封面 →
      产物落 assets/output，按 items 回写节点。

安全边界：
  * 配方是声明式的（step 名 + 白名单参数），**不执行 zip 里的任何脚本 / shell**；
  * 片段只接受本机素材（/assets/... 或 /api/view?...），远程 URL 不下载；
  * 没有 ffmpeg 明确回 501，不做假成功。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, File, HTTPException, UploadFile

from . import config, diag, import_guard, media, media_tools, node_spec

router = APIRouter()

FORMAT = "storyboard-canvas-tool"
VERSION = 1
# 1 = 旧字符串 steps、无 x-compose；2 = 对象 steps + x-compose 配方。两版都能装。
SUPPORTED_VERSIONS = frozenset({1, 2})
MAX_PACK_BYTES = 8 * 1024 * 1024
MAX_CLIPS = 24
RESOLUTIONS = {
    "keep": None,
    "1080x1920": (1080, 1920),
    "1920x1080": (1920, 1080),
    "1280x720": (1280, 720),
    "720x1280": (720, 1280),
    "1080x1080": (1080, 1080),
}
TRANSITIONS = {"none", "fade"}


def tool_root() -> Path:
    return Path(config.DATA_DIR) / "canvas-tools"


def _safe_id(raw: Any) -> str:
    text = re.sub(r"[^a-z0-9._-]+", "-", str(raw or "").lower()).strip("-.")
    return text[:64]


def _run(cmd: list[str], timeout: float = 300.0, cwd: Optional[str] = None):
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=cwd)
    except (OSError, subprocess.SubprocessError) as exc:
        diag.note("canvas_tools.run", exc, cmd[0] if cmd else "")
        return None


# ---------------------------------------------------------------- 工具包读写

def _read_manifest(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail=f"manifest.json 不是合法 JSON：{exc}")
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="manifest.json 必须是对象")
    if str(raw.get("format") or "") != FORMAT:
        raise HTTPException(status_code=400, detail=f"format 必须是 {FORMAT}")
    version = int(raw.get("version") or 0)
    # 版本白名单：1 = 旧字符串 steps；2 = 对象 steps + x-compose 配方。
    # 不能用 != VERSION，否则新包在旧端、旧包在新端会互相拒绝安装。
    if version not in SUPPORTED_VERSIONS:
        raise HTTPException(status_code=400, detail=f"version 必须是 {sorted(SUPPORTED_VERSIONS)} 之一")
    tid = _safe_id(raw.get("id"))
    if not tid:
        raise HTTPException(status_code=400, detail="工具包缺 id")
    node = raw.get("node")
    if not isinstance(node, dict):
        raise HTTPException(status_code=400, detail="工具包缺 node 节点声明")
    try:
        item = node_spec.validate(node)
    except node_spec.NodeSpecError as exc:
        raise HTTPException(status_code=400, detail={
            "code": exc.code, "message": "节点声明不合规：" + exc.message})
    if item["id"] in node_spec.builtin_ids():
        raise HTTPException(status_code=400, detail="节点 id 与内置类型冲突")
    recipe = raw.get("recipe") or {}
    if not isinstance(recipe, dict):
        raise HTTPException(status_code=400, detail="recipe 必须是对象")
    # ---- 沙箱：消毒 manifest（拒脚本字段、外链 endpoint、危险 style、非法 steps、超大值） ----
    raw = import_guard.scrub_manifest(raw)
    # 工作台页面：安全起见不再挂同源可执行 HTML（会被恶意包用来以本站身份执行任意 JS）。
    # 历史 studio 字段接受但忽略，list_tools 会如实报 has_studio=false。
    return raw


def list_tools() -> list[dict]:
    root = tool_root()
    rows: list[dict] = []
    if not root.is_dir():
        return rows
    disabled = node_spec.disabled_ids()
    for path in sorted(root.glob("*/manifest.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        node = raw.get("node") if isinstance(raw.get("node"), dict) else {}
        tid = _safe_id(raw.get("id"))
        node_id = str(node.get("id") or "")[:64]
        rows.append({
            "id": tid,
            "name": str(raw.get("name") or raw.get("id") or "")[:40],
            "description": str(raw.get("description") or "")[:200],
            "node_id": node_id,
            # 工具包的启停状态派生自节点类型：用户能感知的入口只有画布上那个节点，
            # 两处各存一份「禁用」必然会漂。这里只是把它读出来给界面显示。
            "disabled": bool(node_id) and node_id in disabled,
            "steps": list((raw.get("recipe") or {}).get("steps") or []),
            "studio_url": "",   # 工具包自带工作台已禁用（避免同源可执行页面越沙箱）
            "installed_at": str(raw.get("installed_at") or ""),
            "dir": path.parent.as_posix(),
        })
    return rows


@router.get("/api/canvas/tools")
def api_list_tools():
    return {"format": FORMAT, "tools": list_tools()}


@router.post("/api/canvas/tools/install")
async def api_install_tool(file: UploadFile = File(...)):
    """上传工具包 zip：校验 → 存配方 → 节点声明落进扩展目录，画布立即可见。"""
    raw = await file.read()
    with tempfile.TemporaryDirectory(prefix="libtv_tool_") as td:
        base = Path(td)
        # 沙箱解压：路径穿越 / zip 炸弹 / 符号链接 / 超大条目统一在入口挡住。
        try:
            manifest_path = import_guard.safe_extract_zip(raw, base / "pkg")
        except zipfile.BadZipFile as exc:
            raise HTTPException(status_code=400, detail=f"zip 读不出来：{exc}")
        # 落盘必须在 with 块内：临时目录一退出就清空，出去再 copy 复制的是空气。
        pkg = manifest_path.parent
        manifest = _read_manifest(manifest_path)

        tid = _safe_id(manifest["id"])
        node = manifest["node"]
        node_id = str(node.get("id") or "")
        root = tool_root()
        dest = root / tid
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        # 只收 manifest + README：不落盘任何可执行内容（ui/ html、脚本一律不收）。
        for name in ("manifest.json", "README.md"):
            src = pkg / name
            if src.is_file():
                shutil.copy2(src, dest / name)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        stamped = dict(manifest)
        stamped["installed_at"] = stamp
        (dest / "manifest.json").write_text(
            json.dumps(stamped, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 节点声明落进扩展目录（与「上传节点类型」同一口径，画布下次读目录就看见）
    ext = node_spec.ext_dir()
    ext.mkdir(parents=True, exist_ok=True)
    body = {"format": node_spec.FORMAT, "version": node_spec.VERSION, "types": [node]}
    (ext / f"{node_id}.json").write_text(
        json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    node_spec.reset_cache()

    return {"ok": True, "installed": tid, "node_id": node_id,
            "name": str(manifest.get("name") or tid)[:40],
            # 先禁用、后装同一个类型是合法顺序：装上了但不上架，如实告诉前端，
            # 否则用户会以为「装了却没出现」是坏了。
            "node_disabled": node_id in node_spec.disabled_ids(),
            "steps": list((manifest.get("recipe") or {}).get("steps") or [])}


def _tool_node_id(tool_id: str) -> str:
    try:
        raw = json.loads((tool_root() / tool_id / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    node = raw.get("node") if isinstance(raw, dict) else None
    return str(node.get("id") or "")[:64] if isinstance(node, dict) else ""


@router.post("/api/canvas/tools/{tool_id}/disable")
def api_disable_tool(tool_id: str):
    """禁用一个工具包 = 禁用它的节点类型（文件都留着，随时可恢复）。"""
    return _toggle_tool(tool_id, True)


@router.post("/api/canvas/tools/{tool_id}/enable")
def api_enable_tool(tool_id: str):
    return _toggle_tool(tool_id, False)


def _toggle_tool(tool_id: str, on: bool):
    tid = _safe_id(tool_id)
    if not (tool_root() / tid).is_dir():
        raise HTTPException(status_code=404, detail=f"没有装过这个工具包：{tid}")
    node_id = _tool_node_id(tid)
    if not node_id:
        raise HTTPException(status_code=400, detail={
            "code": "no_node", "message": "这个工具包的 manifest 里没有 node.id，无法启停"})
    try:
        node_spec.set_disabled(node_id, on, label=tid)
    except node_spec.NodeSpecError as exc:
        raise HTTPException(status_code=400, detail={
            "code": exc.code, "message": exc.message}) from exc
    return {"ok": True, "tool": tid, "node_id": node_id, "disabled": on}


# ---------------------------------------------------------------- 工作台页面（已禁用）
#
# 原设计把工具包自带的 ui/*.html 挂到本站同源路由 /tools/<id>，页面里的 JS 因此能以
# 本站身份执行：读全部画布/素材/配置、调所有 API、外发数据。这是不受控的持久化 XSS，
# 与「导入沙箱」直接冲突。现改为一律不提供同源可执行页面：
#   * 安装时不再落盘 ui/（见 api_install_tool）；
#   * 这两个路由恒 410，历史残留的 ui/ 也不会被访问。
# 工具包的合成能力走画布节点 + /api/canvas/tools/compose 数据配方，无需同源页面。

@router.get("/tools/{tool_id}")
@router.get("/tools/{tool_id}/")
def tool_studio_page(tool_id: str):
    raise HTTPException(status_code=410, detail={
        "code": "studio_disabled",
        "message": "工具包自带工作台页面出于安全原因已禁用；请在画布节点里使用本工具。"})


@router.get("/tools/{tool_id}/ui/{rel:path}")
def tool_studio_asset(tool_id: str, rel: str):
    raise HTTPException(status_code=410, detail={
        "code": "studio_disabled",
        "message": "工具包自带工作台资源出于安全原因已禁用。"})


@router.delete("/api/canvas/tools/{tool_id}")
def api_uninstall_tool(tool_id: str):
    tid = _safe_id(tool_id)
    dest = tool_root() / tid
    if not dest.is_dir():
        raise HTTPException(status_code=404, detail=f"没有装过这个工具包：{tid}")
    try:
        manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
        node_id = str((manifest.get("node") or {}).get("id") or "")
    except (OSError, ValueError):
        node_id = ""
    shutil.rmtree(dest, ignore_errors=True)
    if node_id:
        try:
            (node_spec.ext_dir() / f"{node_id}.json").unlink(missing_ok=True)
        except OSError:
            pass
        # 与「按类型卸载」保持同一口径：文件都删了，禁用记录不能留着，
        # 否则以后重装同一个工具包会「装上却不在菜单里」。
        if node_id in node_spec.disabled_ids():
            try:
                node_spec.set_disabled(node_id, False)
            except node_spec.NodeSpecError:
                pass
    node_spec.reset_cache()
    return {"ok": True, "removed": tid, "node_id": node_id}


# ---------------------------------------------------------------- ffmpeg 合成

def _cleanup_prev_outputs(prev_urls: Any, keep_urls: set[str]) -> int:
    """删除上一次自动合成的旧成片/封面磁盘文件，避免反复合成堆积。

    安全边界（绝不能删用户素材）：
      * 只处理前端回传的 prev_outputs，且解析出的路径必须落在 OUTPUT_DIR 内；
      * 文件名必须以 compose_ 开头（本模块自动合成产物的固定前缀）；
      * 必须是普通文件、非目录、非符号链接；
      * keep_urls 里的文件是本次刚生成的，绝不删。
    返回实际删除的文件数。任何异常都吞掉——清理失败不影响出片。
    """
    if not isinstance(prev_urls, list) or not prev_urls:
        return 0
    try:
        out_dir = Path(config.OUTPUT_DIR).resolve()
    except OSError:
        return 0
    removed = 0
    seen: set[str] = set()
    for url in prev_urls[:16]:  # 上限，防止被塞超大数组做 DoS
        try:
            path = media.resolve_local_media(str(url))
        except (OSError, ValueError):
            continue
        if not path:
            continue
        try:
            rp = path.resolve()
            # 白名单：output 目录内 + compose_ 前缀 + 普通文件 + 非本次产物
            if (rp.parent == out_dir and rp.name.startswith("compose_")
                    and rp.name not in keep_urls and rp.is_file() and not rp.is_symlink()):
                key = rp.name
                if key in seen:
                    continue
                seen.add(key)
                rp.unlink()
                removed += 1
        except (OSError, SystemExit):
            # SystemExit：安全钩子（WorkBuddy 的 safe-delete 注入）拦删除时抛的。
            # 只捕 OSError 会让它一路穿过 threadpool 把整个服务掀掉 —— 实测
            # 合成接口连删两次旧产物，进程 exit 1，端口直接没了。
            continue
    if removed:
        diag.note("canvas_tools.cleanup_prev", f"removed={removed}")
    return removed


def _has_audio(path: Path) -> bool:
    probe = media_tools.ffprobe_exe()
    if not probe:
        return True  # 没有 ffprobe 时按有音频处理，最多静音轨告警
    proc = _run([probe, "-v", "error", "-select_streams", "a",
                 "-show_entries", "stream=index", "-of", "csv=p=0", str(path)], 20)
    return bool(proc and proc.returncode == 0 and (proc.stdout or b"").strip())


def _fmt_srt_time(seconds: float) -> str:
    s = max(0.0, float(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(sec):02d},{int((sec % 1) * 1000):03d}"


def _make_srt(text: str, duration: float) -> str:
    text = str(text or "").strip()
    if not text:
        return ""
    if "-->" in text:  # 用户直接给了 SRT
        return text
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    n = len(lines)
    seg = duration / n if duration > 0 else 3.0
    rows = []
    for i, line in enumerate(lines):
        rows.append(f"{i + 1}\n{_fmt_srt_time(i * seg)} --> {_fmt_srt_time((i + 1) * seg)}\n{line}\n")
    return "\n".join(rows)


def _aligned_duration(src: Path, fps: int) -> float:
    """把片段时长对齐到整帧。

    接缝顿感的根在这里：可变帧率素材按 `-shortest` 收口时最后半帧会被截掉，
    这段的视频流就比帧网格多出几十毫秒；下一段又从自己的 0 起算，两段之间
    于是空出一格 —— 实测 1.7s + 1.3s 两段（30fps 转 24fps），接缝处视频帧
    间隔 75ms 而不是 41.7ms，肉眼看就是「卡一下」。先算成
    round(dur * fps) / fps，视频与音频都按这个长度收口，帧与帧之间才等距。
    """
    try:
        fps = max(1, int(fps or 24))
    except (TypeError, ValueError):
        fps = 24
    dur = media_tools.probe_duration(src)
    if not dur or dur <= 0:
        return 0.0
    return max(1, round(float(dur) * fps)) / fps


def _normalize(ff: str, src: Path, index: int, w: int, h: int, fps: int,
               tdir: Path) -> Optional[Path]:
    out = tdir / f"n{index}.mp4"
    has_audio = _has_audio(src)
    target = _aligned_duration(src, fps)
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y"]
    if not has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
    cmd += ["-i", str(src)]
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
          f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={fps},format=yuv420p")
    if target:                                  # 收口到整帧，接缝才对得齐
        vf += f",trim=duration={target:.6f}"
    cmd += ["-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-ac", "2"]
    if target:
        # 音轨也按同一长度补齐再切：短了 apad 补静音，长了 atrim 截掉
        cmd += ["-af", f"apad,atrim=0:{target:.6f},asetpts=N/SR/TB", "-t", f"{target:.6f}"]
    else:
        cmd += ["-shortest"]
    cmd.append(str(out))
    proc = _run(cmd, 180)
    if proc is None or proc.returncode != 0 or not out.is_file() or out.stat().st_size < 1024:
        diag.note("canvas_tools.normalize", (proc.stderr or b"").decode("utf-8", "ignore")[-800:]
                  if proc else "no ffmpeg", src.name)
        return None
    return out


def _concat_copy(ff: str, norms: list[Path], tdir: Path) -> Optional[Path]:
    """老路子：concat demuxer + 流拷贝。只在滤镜拼接失败时兜底。"""
    lst = tdir / "concat.txt"
    lst.write_text("".join(f"file '{p.name}'\n" for p in norms), encoding="utf-8")
    out = tdir / "merged_copy.mp4"
    proc = _run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
                 "-safe", "0", "-i", "concat.txt", "-c", "copy", str(out)], 180,
                cwd=str(tdir))
    if proc is None or proc.returncode != 0 or not out.is_file() or out.stat().st_size < 1024:
        diag.note("canvas_tools.concat_copy", (proc.stderr or b"").decode("utf-8", "ignore")[-800:]
                  if proc else "no ffmpeg")
        return None
    return out


def _concat(ff: str, norms: list[Path], tdir: Path) -> Optional[Path]:
    """按顺序硬接（不带转场）。

    不用 concat demuxer + `-c copy`：它保留每个文件自己的时间戳网格，只要某段
    时长不是整帧、或音轨末尾不是 AAC 帧的整数倍，接缝处就会重出一帧/丢一帧
    （实测 1.7s + 1.3s 两段：视频接缝空一格 75ms、音频多一个同 pts 包，听感
    就是「顿一下」）。改成 concat 滤镜重编码：一进一出连续时间轴，帧距恒为
    1/fps，音频也按采样连续切分，接缝处不再有断点。代价是多一次 veryfast 编码。
    滤镜失败（比如上游没跑 normalize、参数不一致）才退回流拷贝，宁可可能有
    接缝也别整单失败。
    """
    if len(norms) == 1:                 # 只有一段：没有接缝可言，直接搬过去
        out = tdir / "merged.mp4"
        try:
            shutil.copyfile(norms[0], out)
        except OSError:
            return None
        return out
    out = tdir / "merged.mp4"
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y"]
    for p in norms:
        cmd += ["-i", str(p)]
    n = len(norms)
    chain = "".join(f"[{i}:v][{i}:a]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
    cmd += ["-filter_complex", chain, "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", str(out)]
    proc = _run(cmd, 300, cwd=str(tdir))
    if proc is None or proc.returncode != 0 or not out.is_file() or out.stat().st_size < 1024:
        diag.note("canvas_tools.concat_filter",
                  (proc.stderr or b"").decode("utf-8", "ignore")[-800:] if proc else "no ffmpeg")
        return _concat_copy(ff, norms, tdir)
    return out


def _xfade(ff: str, norms: list[Path], sec: float, tdir: Path) -> Optional[Path]:
    """相邻片段交叉淡化转场；多段时偏移按已并入时长累加。失败返回 None 让调用方降级。"""
    durs = [media_tools.probe_duration(p) for p in norms]
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y"]
    for p in norms:
        cmd += ["-i", str(p)]
    filters: list[str] = []
    vlabel, alabel = "0:v", "0:a"
    offset = 0.0
    for i in range(1, len(norms)):
        offset += durs[i - 1] - sec
        vo, ao = f"v{i}", f"a{i}"
        filters.append(f"[{vlabel}][{i}:v]xfade=transition=fade:duration={sec}:offset={max(0, offset):.3f}[{vo}]")
        filters.append(f"[{alabel}][{i}:a]acrossfade=d={sec}:c1=tri:c2=tri[{ao}]")
        vlabel, alabel = vo, ao
    out = tdir / "merged.mp4"
    cmd += ["-filter_complex", ";".join(filters), "-map", f"[{vlabel}]", "-map", f"[{alabel}]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-shortest", str(out)]
    proc = _run(cmd, 240, cwd=str(tdir))
    if proc is None or proc.returncode != 0 or not out.is_file() or out.stat().st_size < 1024:
        diag.note("canvas_tools.xfade", (proc.stderr or b"").decode("utf-8", "ignore")[-800:]
                  if proc else "no ffmpeg")
        return None
    return out


# 音轨比片短时怎么办 —— 这是「换整片音轨」真正的边界，不是可选细节。
#
# 真实背景（2026-11-20 笑看人间）：母带 25.124s，第二段从 8.95s 起只剩 16.174s，
# 而片长 20.759s（13.667 对口型 + 7.083 尾声镜头）。缺口 4.585s 在母带里**不
# 存在任何素材**：实测母带 23.5s 起就在自然衰减（-8 → -11 → -14 → -30dB），
# 25.124s 归零。所以没有「正确答案」，只有取舍：
#   tail   原声接管 —— 母带播到尽头（此时已衰减到 -25dB）后，交叉淡化回**原片
#                     自带音轨**（第 2 段的环境声/尾奏）。音乐自然收，剩下的
#                     空档由同期声填，是全片都有真实素材的唯一解
#   pad    补静音   —— 简单，但那 4.6s 是数字静音，一耳朵听得出断了
#   extend 尾段延展 —— 把母带最后一小段交叉淡化后再铺一遍 + 末尾淡出。实测
#                      母带结尾已衰减到近静音，重铺会「淡出后又涨回来」，是
#                      假结尾，只在母带尾部本身没有衰减时才合适
#   loop   整段循环 —— 歌会从头再来一遍，最容易出戏，只在音轨是循环素材时才用
# 变速拉伸没进白名单：整段拉伸会把 13.667s 的对口型拉偏（唇形全废），只拉尾段
# 又要 2.8x，听不成；裁短成片是另一种取舍（丢掉尾声镜头），需要就剪片段。
AUDIO_FITS = ("tail", "pad", "extend", "loop")
AUDIO_FIT_ALIASES = {"": "tail", "none": "tail", "orig": "tail", "native": "tail",
                     "silence": "pad", "repeat": "loop", "fill": "tail"}


def _audio_fit(raw: Any) -> str:
    word = str(raw or "").strip().lower()
    word = AUDIO_FIT_ALIASES.get(word, word)
    return word if word in AUDIO_FITS else "tail"


def _mux_audio(ff: str, merged: Path, audio: Path, start: float, mode: str,
               gain: float, tdir: Path, fit: str = "tail",
               fade: float = 0.0) -> Optional[Path]:
    """把整片音轨换成指定音频（replace）或与段内原音轨混音（mix）。

    - start：从音频第几秒开始取（母带版常用，比如第二段从 8.95s 起）
    - fit：音频不够铺满片长时的策略，见 AUDIO_FITS；**任何策略都不改变片长**
      （-shortest 在这里是陷阱：音频短会把视频一起截短）
    - fade：片尾淡出秒数；extend 不填时默认 1.5s（延展出来的音尾不能硬切）
    - 视频流 copy 不重编码，这一步只换音轨，画质零损失
    """
    dur = media_tools.probe_duration(merged)
    adur = media_tools.probe_duration(audio)
    if not dur or dur <= 0 or not adur or adur <= 0:
        return None
    start = max(0.0, float(start or 0))
    D = dur
    avail = max(0.0, adur - start)          # 从 start 开始还剩多少
    need = max(0.0, D - avail)              # 还差多少才铺满
    fit = _audio_fit(fit)
    try:
        fade = max(0.0, float(fade or 0))
    except (TypeError, ValueError):
        fade = 0.0
    if fit == "extend" and fade <= 0:
        fade = 1.5
    fade = min(fade, D * 0.5)
    tail = f",afade=t=out:st={D - fade:.3f}:d={fade:.3f}" if fade > 0 else ""
    short = need > 0.05 and avail > 0.2
    if mode == "mix" and fit == "tail":
        # mix 已经把原片音轨按 gain 混在底下了，再让原声接管会重复计入；
        # 缺口交给 mix 后的原声（pad 只补到片长，不额外压电平）
        fit = "pad"

    extra: list[str] = []
    if fit == "tail" and short and _has_audio(merged):
        # 接缝落在母带已经衰减到近静音的位置，所以两段是「淡出→淡入」自然交接，
        # 不是两条音乐打架：交叉窗一过，就只剩原片的同期声。
        xf = min(1.0, need * 0.5, avail * 0.4)
        # 两条链来源不同（母带 vs 原片音轨），采样率可能不一致，先对齐再交叉淡化
        fmt = "aformat=sample_rates=44100:channel_layouts=stereo"
        body = (f"[1:a]atrim=0:{avail:.3f},asetpts=N/SR/TB,{fmt}[b];"
                f"[0:a]atrim={max(0.0, avail - xf):.3f}:{D:.3f},asetpts=N/SR/TB,{fmt}[o];"
                f"[b][o]acrossfade=d={xf:.3f}:c1=tri:c2=tri,"
                f"atrim=0:{D:.3f},asetpts=N/SR/TB{tail}[fill]")
    elif fit in ("extend", "loop") and short:
        # 循环窗口取「文件尾巴」：从 win_start 一直读到文件结束，长度恰好 win，
        # 这样 -stream_loop -1 每轮回放长度一致，跨轮 atrim 才有确定的边界。
        win, win_start = (avail, 0.0) if fit == "loop" else (min(avail, need + 1.0), None)
        if win_start is None:
            win_start = avail - win
        xf = min(1.0, win * 0.4, max(0.1, need))
        extra = ["-stream_loop", "-1", "-ss", f"{start + win_start:.3f}", "-i", str(audio)]
        body = (f"[1:a]atrim=0:{avail:.3f},asetpts=N/SR/TB[b];"
                f"[2:a]atrim=0:{need + xf:.3f},asetpts=N/SR/TB[e];"
                f"[b][e]acrossfade=d={xf:.3f}:c1=nofade:c2=tri,"
                f"atrim=0:{D:.3f},asetpts=N/SR/TB{tail}[fill]")
    else:
        body = (f"[1:a]atrim=0:{D:.3f},asetpts=N/SR/TB,apad=whole_dur={D:.3f},"
                f"atrim=0:{D:.3f}{tail}[fill]")

    if mode == "mix":
        g = max(0.0, min(1.0, float(gain or 0.3)))
        chain = (f"{body};[0:a]volume={g:.2f}[a0];"
                 f"[a0][fill]amix=inputs=2:duration=longest:normalize=0,atrim=0:{D:.3f}[a]")
    else:
        chain = f"{body.replace('[fill]', '[a]')}"

    out = tdir / "muxed.mp4"
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(merged), "-ss", f"{start:.3f}", "-i", str(audio)] + extra + [
           "-filter_complex", chain, "-map", "0:v:0", "-map", "[a]",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2"]
    if extra:
        cmd += ["-t", f"{D:.3f}"]           # 循环输入是无限流，靠 -t 收口
    cmd.append(str(out))
    proc = _run(cmd, 240, cwd=str(tdir))
    if proc is None or proc.returncode != 0 or not out.is_file() or out.stat().st_size < 1024:
        diag.note("canvas_tools.mux_audio",
                  (proc.stderr or b"").decode("utf-8", "ignore")[-800:] if proc else "no ffmpeg",
                  audio.name)
        return None
    return out


# ---------------------------------------------------------------- 配方 step 解释器
#
# 配方是随节点/工具包走的声明式数据（早期 workflowInline 思路的延续），
# 执行器只认 step 契约、不认具体工具。前端把节点的 steps 注入请求体，
# 后端按白名单 op 依次解释；没有 steps 时用 DEFAULT_STEPS 保持老请求行为不变。
#
# step 两种写法都收：
#   字符串 "normalize" / "concat" / "xfade" / "concat|xfade" / "subtitle" / "cover"
#   对象   {"op": "join", "mode": "xfade", "duration": 0.5}
# "concat|xfade" = 看 body.transition 二选一（fade→xfade，其余→concat）。

DEFAULT_STEPS = ["normalize", "concat|xfade", "audio", "subtitle", "cover"]
MAX_STEPS = 32
STEP_OPS = {"normalize", "join", "audio", "subtitle", "cover"}


def _parse_step(raw: Any) -> Optional[dict]:
    """把一个 step 声明归一化成 {op, ...params}；非法返回 None。"""
    if isinstance(raw, str):
        word = raw.strip().lower()
        if not word:
            return None
        if word == "normalize":
            return {"op": "normalize"}
        if word == "subtitle":
            return {"op": "subtitle"}
        if word == "cover":
            return {"op": "cover"}
        if word == "audio":
            return {"op": "audio"}
        if word in ("concat", "xfade"):
            return {"op": "join", "mode": word}
        if word == "concat|xfade":
            return {"op": "join", "mode": "auto"}
        return None
    if isinstance(raw, dict):
        op = str(raw.get("op") or "").strip().lower()
        if op not in STEP_OPS:
            return None
        out = dict(raw)
        out["op"] = op
        if op == "join":
            mode = str(raw.get("mode") or "auto").strip().lower()
            out["mode"] = mode if mode in ("concat", "xfade", "auto") else "auto"
        return out
    return None


def _steps_from(body: dict, tool_id: str) -> list[dict]:
    """steps 来源优先级：请求体（节点配方注入）> 工具包 manifest > 默认流程。"""
    raw = body.get("steps")
    if not isinstance(raw, list) or not raw:
        if tool_id:
            try:
                mf = tool_root() / tool_id / "manifest.json"
                raw = ((json.loads(mf.read_text(encoding="utf-8")).get("recipe") or {}).get("steps"))
            except (OSError, ValueError):
                raw = None
    if not isinstance(raw, list) or not raw:
        raw = DEFAULT_STEPS
    out, dropped = [], []
    for item in raw[:MAX_STEPS]:
        step = _parse_step(item)
        if step:
            out.append(step)
        else:
            dropped.append(str(item)[:40])
    if dropped:
        diag.note("canvas_tools.steps_dropped", "非法配方步骤已忽略：" + ", ".join(dropped))
    if not out:
        out = [_parse_step(s) for s in DEFAULT_STEPS]
    return out


def _compose_by_steps(paths: list[Path], body: dict, steps: list[dict], style: str) -> dict:
    """按 step 序列执行合成。每个 handler 读写同一份 state，产物写进 items。"""
    ff = media_tools.ffmpeg_exe()
    if not ff:
        raise HTTPException(status_code=501, detail="本机没有 ffmpeg，无法合成视频")

    subtitle = str(body.get("subtitle") or "")
    transition = str(body.get("transition") or "none").strip().lower()
    resolution = str(body.get("resolution") or "keep")
    try:
        fps = int(body.get("fps") or 24)
    except (TypeError, ValueError):
        fps = 24

    with tempfile.TemporaryDirectory(prefix="libtv_compose_") as td:
        tdir = Path(td)
        wanted = RESOLUTIONS.get(resolution)
        if wanted:
            w, h = wanted
        else:
            w, h = media_tools.probe_size(paths[0])
            if not w or not h:
                w, h = media_tools.probe_size(paths[-1])
            if not w or not h:
                w, h = 1080, 1920
        w, h = max(2, int(w) - int(w) % 2), max(2, int(h) - int(h) % 2)
        fps = max(1, min(60, int(fps or 24)))

        state: dict[str, Any] = {"norms": [], "merged": None, "final": None}
        items: list[dict] = []

        for step in steps:
            op = step["op"]

            if op == "normalize":
                norms = []
                for i, p in enumerate(paths):
                    norm = _normalize(ff, p, i, w, h, fps, tdir)
                    if not norm:
                        raise HTTPException(status_code=415, detail=f"片段无法处理：{p.name}")
                    norms.append(norm)
                state["norms"] = norms

            elif op == "join":
                norms = state["norms"] or paths
                mode = step.get("mode", "auto")
                if mode == "auto":
                    mode = "xfade" if transition == "fade" else "concat"
                merged = None
                if mode == "xfade" and len(norms) >= 2:
                    sec = step.get("duration", 0.5)
                    try:
                        sec = max(0.1, min(5.0, float(sec)))
                    except (TypeError, ValueError):
                        sec = 0.5
                    merged = _xfade(ff, norms, sec, tdir)
                if merged is None:
                    merged = _concat(ff, norms, tdir)
                if merged is None:
                    raise HTTPException(status_code=415, detail="视频拼接失败")
                state["merged"] = merged

            elif op == "audio":
                # 整片音轨：body.audio 为空时等于「保持各段原音轨」，老请求行为不变
                merged = state["merged"]
                raw_audio = str(body.get("audio") or "").strip()
                if merged is None or not raw_audio:
                    continue
                apath = media.resolve_local_media(raw_audio)
                if not apath or not apath.is_file():
                    raise HTTPException(status_code=404,
                                        detail=f"音轨素材不存在或不是本机文件：{raw_audio[:80]}")
                if config.kind_of(apath.name) != "audio":
                    raise HTTPException(status_code=400, detail=f"这个素材不是音频：{apath.name}")
                try:
                    astart = max(0.0, float(body.get("audio_from") or 0))
                except (TypeError, ValueError):
                    astart = 0.0
                amode = str(body.get("audio_mode") or "replace").strip().lower()
                if amode not in ("replace", "mix"):
                    amode = "replace"
                try:
                    again = float(body.get("audio_gain") or 0.3)
                except (TypeError, ValueError):
                    again = 0.3
                # step 内联优先，其次 body；都没写就用 tail（原声接管，见 AUDIO_FITS）
                fit = step.get("fit", body.get("audio_fit") or "tail")
                fade = step.get("fade", body.get("audio_fade") or 0)
                muxed = _mux_audio(ff, merged, apath, astart, amode, again, tdir,
                                   fit=fit, fade=fade)
                if muxed is not None:
                    state["merged"] = muxed
                # 失败时保留原音轨继续出片（音轨是锦上添花，不该整单失败）

            elif op == "subtitle":
                merged = state["merged"]
                if merged is None:
                    continue
                text = str(step.get("text", subtitle) if "text" in step else subtitle)
                text = str(text or "")
                srt = _make_srt(text, media_tools.probe_duration(merged))
                final = tdir / "final.mp4"
                if srt:
                    # 防御纵深：step 内联 style 即使绕过安装校验，执行前再消毒一次
                    step_style = import_guard.scrub_style(step.get("style") or style)
                    (tdir / "sub.srt").write_text(srt, encoding="utf-8")
                    vf = f"subtitles=sub.srt:force_style='{step_style}'"
                    proc = _run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(merged),
                                 "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                                 "-c:a", "copy", str(final)], 240, cwd=str(tdir))
                    if proc is None or proc.returncode != 0 or not final.is_file():
                        diag.note("canvas_tools.subtitle",
                                  (proc.stderr or b"").decode("utf-8", "ignore")[-800:] if proc else "no ffmpeg")
                        shutil.copy2(merged, final)  # 字幕失败退回无字幕成片，不整单失败
                else:
                    shutil.copy2(merged, final)
                state["final"] = final

            elif op == "cover":
                # 封面取最终成片（没有 subtitle step 时取拼接结果）。抽帧暂存，出片后落盘。
                source = state["final"] or state["merged"]
                if source is None:
                    continue
                at = step.get("at", 0.5)
                try:
                    at = max(0.0, float(at))
                except (TypeError, ValueError):
                    at = 0.5
                frame = (media_tools.extract_frame(source, "time", at)
                         or media_tools.extract_frame(source, "first"))
                if frame:
                    state.setdefault("covers", []).append(frame)

        final = state["final"]
        if final is None:
            merged = state["merged"]
            if merged is None:
                raise HTTPException(status_code=415, detail="配方没有产出成片（检查 steps）")
            final = merged

        name = f"compose_{int(time.time())}_{uuid.uuid4().hex[:6]}.mp4"
        target = media.media_path_for_save(name, "output")
        shutil.copy2(final, target)
        items = [{"kind": "video", "url": media.output_url(name, "output"), "name": name}]
        for idx, frame in enumerate(state.get("covers") or []):
            cname = f"{Path(name).stem}_cover{idx if idx else ''}.png"
            ctarget = media.media_path_for_save(cname, "output")
            shutil.copy2(frame, ctarget)
            try:
                frame.unlink(missing_ok=True)
            except (OSError, SystemExit):   # 同上：删不掉临时帧不影响出片
                pass
            items.append({"kind": "image", "url": media.output_url(cname, "output"),
                          "name": cname})
        return {"items": items}


def _compose(paths: list[Path], subtitle: str, transition: str, resolution: str,
             fps: int, style: str, cover: bool) -> dict:
    """兼容旧调用方：用默认 step 序列跑解释器。"""
    body = {"subtitle": subtitle, "transition": transition,
            "resolution": resolution, "fps": fps}
    steps = list(DEFAULT_STEPS)
    if not cover:
        steps = [s for s in steps if (s if isinstance(s, str) else s.get("op")) != "cover"]
    return _compose_by_steps(paths, body, steps, style)


@router.post("/api/canvas/tools/compose")
def api_compose(payload: dict = Body(default={})):
    """自定义节点 driver=http 的执行端点：拼接 / 排序 / 字幕 / 转场 / 封面。"""
    body = payload if isinstance(payload, dict) else {}
    # 禁用的工具不执行：前端在类型被禁用后已经不接管这类节点，但请求可以手写，
    # 服务端再挡一次才算真拦住（禁用是用户明确表达的「别让它跑」）。
    # 放在最前面：这是「这个工具整体不可用」，比「素材参数不对」更根本，
    # 也不该依赖素材是否合法才能判出来。
    tool_id = _safe_id(body.get("tool") or "")
    if tool_id:
        node_id = _tool_node_id(tool_id)
        if node_id and node_id in node_spec.disabled_ids():
            raise HTTPException(status_code=403, detail={
                "code": "tool_disabled",
                "message": "这个工具已被禁用：在「添加节点」菜单里恢复后再执行"})
    clips = body.get("clips")
    if not isinstance(clips, list) or not clips:
        raise HTTPException(status_code=400, detail="没有收到视频片段（检查节点的上游连线）")
    clips = clips[:MAX_CLIPS]
    paths: list[Path] = []
    for url in clips:
        path = media.resolve_local_media(str(url))
        if not path or not path.is_file():
            raise HTTPException(status_code=404, detail=f"素材不存在或不是本机文件：{str(url)[:80]}")
        if config.kind_of(path.name) != "video":
            raise HTTPException(status_code=400, detail=f"这个素材不是视频：{path.name}")
        paths.append(path)

    order = str(body.get("order") or "").strip()
    if order:
        idxs = [int(x) for x in re.split(r"[,\s]+", order) if x.isdigit()]
        ordered = [paths[i] for i in idxs if 0 <= i < len(paths)]
        if ordered:
            missing = [p for p in paths if p not in ordered]
            paths = ordered + missing  # 用户漏写的片段补到末尾，不静默丢弃

    subtitle = str(body.get("subtitle") or "")
    transition = str(body.get("transition") or "none").strip().lower()
    if transition not in TRANSITIONS:
        transition = "none"
    resolution = str(body.get("resolution") or "keep")
    try:
        fps = int(body.get("fps") or 24)
    except (TypeError, ValueError):
        fps = 24
    # 注意不能用 `body.get("cover") or "true"`：布尔 False 会被 or 吞掉当成没传，
    # 于是关不掉的封面。显式判空，False / 0 / "false" 都要如实识别。
    raw_cover = body.get("cover")
    if raw_cover is None or raw_cover == "":
        cover = True
    elif isinstance(raw_cover, bool):
        cover = raw_cover
    else:
        cover = str(raw_cover).strip().lower() not in {"0", "false", "no", "off", "none"}

    # 配方里的字幕样式（工具包可自定义），没有就用微软雅黑
    style = "FontName=Microsoft YaHei,FontSize=28,PrimaryColour=&H00FFFFFF,Outline=2,Shadow=1"
    tool_id = _safe_id(body.get("tool") or "")
    if tool_id:
        mf = tool_root() / tool_id / "manifest.json"
        try:
            recipe = (json.loads(mf.read_text(encoding="utf-8")).get("recipe") or {})
            if recipe.get("subtitle_style"):
                style = import_guard.scrub_style(recipe["subtitle_style"])
        except (OSError, ValueError):
            pass
        except HTTPException:
            # 历史包里若有危险 style，执行点不因它失败——退回安全默认值
            pass

    # 配方 steps：请求体（前端按节点注入）> 工具包 manifest > 默认流程。
    # body.cover 是兼容覆盖开关：显式关封面时从序列里摘掉 cover step；
    # 其余参数沿用请求体的值，由解释器按 step 顺序消费。
    steps = _steps_from(body, tool_id)
    if raw_cover is not None and raw_cover != "" and not cover:
        steps = [s for s in steps
                 if (s if isinstance(s, str) else s.get("op")) != "cover"]
    body["transition"] = transition
    body["fps"] = fps

    result = _compose_by_steps(paths, body, steps, style)
    videos = [it["url"] for it in result["items"] if it.get("kind") == "video"]
    images = [it["url"] for it in result["items"] if it.get("kind") == "image"]

    # 出片成功后删掉同节点上一次自动合成的旧文件（磁盘防堆积）。
    # keep 用本次产出的文件名，避免误删刚生成的东西；清理失败不影响出片。
    keep_names: set[str] = set()
    for it in result["items"]:
        name = Path(str(it.get("url") or "")).name
        if name:
            try:
                keep_names.add(media.resolve_local_media(it["url"]).name)  # type: ignore[union-attr]
            except (OSError, ValueError, AttributeError):
                keep_names.add(name)
    cleaned = _cleanup_prev_outputs(body.get("prev_outputs"), keep_names)

    # 回显实际执行的步骤，配方写错时前端/用户能发现（附加字段，不影响老客户端）
    applied = [(s["op"] if isinstance(s, dict) else str(s)) for s in steps]
    return {"ok": True, "items": result["items"], "videos": videos, "images": images,
            "applied_ops": applied, "cleaned_prev": cleaned}


# ---------------------------- 视频插帧（RIFE） ----------------------------
#
# 与上面「工具包配方」不是一回事：那条路只跑本机 ffmpeg，插帧要 GPU 上的
# RIFE 节点，必须过 ComfyUI。所以这里只做参数校验 + 入队，产物与进度全走
# 任务通道（前端拿 task_id 轮询 /api/gen/tasks/<id>）。

@router.post("/api/canvas/tools/interpolate")
def api_interpolate(payload: dict = Body(default={})):
    """帧率 ×2 / ×3 插帧。返回任务号，产物在 result.videos[0]。"""
    from . import video_interpolate

    try:
        multiplier = int(payload.get("multiplier") or 2)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="插帧倍率只支持 2× 或 3×")
    snapshot = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else None
    try:
        return video_interpolate.submit(str(payload.get("video") or ""),
                                        multiplier, snapshot=snapshot)
    except video_interpolate.InterpolateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
