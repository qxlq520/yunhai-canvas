# -*- coding: utf-8 -*-
"""模型权重下载：按清单里声明的来源下载，落到本机 models 目录。

约定来自 ComfyUI 官方模板——工作流节点的 `properties.models[]` 带
`name` / `url` / `directory`。云海自己的 UI 工作流也带这三个字段，所以
「导入后一键补齐权重」不需要再让用户手填链接。

四条硬规矩
----------
  * **只下声明过的**：不搜索、不猜、「这个文件名大概是那个模型」这类匹配
    一律不做。同名的量化版/微调版是完全不同的东西，猜错比缺文件更糟。
  * **白名单**：域名与扩展名都在 `dependency_layout.json` 的 `download` 段
    （本机可用 COMFY_MODEL_HOSTS 追加）。模型文件是会被加载执行的资产，
    不让任意 URL 落进 models 目录。
  * **不覆盖**：目标文件已存在时默认直接拒绝。用户可能特意换成了同名的另一个
    权重，下载器没有资格替他决定；真要用新的，得显式选「覆盖」或「旧文件改名备份」。
  * **不留半个文件**：先写 `<file>.part`，支持 Range 续传，完成后原子改名。
    中途断电/取消，下次点下载会从断点继续，而不是从头再来一遍几个 G。
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse, urlunparse

import httpx

from . import config, dependency_check, workflow_probe

LOCK = threading.RLock()
JOBS: dict[str, dict] = {}
MAX_JOBS = 40
CHUNK = 1024 * 256
# 连接/读取分开设：大文件读很慢很正常，连不上要尽快失败（好换镜像重试）
TIMEOUT = httpx.Timeout(connect=15.0, read=90.0, write=60.0, pool=15.0)


def _cfg() -> dict:
    return dependency_check.layout().get("download") or {}


def allowed_hosts() -> list[str]:
    from_layout = [str(item).lower().lstrip(".")
                   for item in (_cfg().get("allowed_hosts") or [])]
    extra = [item for item in config.COMFY_MODEL_HOSTS if item not in from_layout]
    return from_layout + extra


def safe_exts() -> set[str]:
    return {str(item).lower() for item in (_cfg().get("safe_ext") or [])}


def check_url(url: str) -> tuple[bool, str]:
    """来源是否可信；返回 (是否放行, 拒绝原因)。"""
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return False, "只支持 http/https 链接"
    host = (parsed.hostname or "").lower()
    if not host:
        return False, "链接里没有主机名"
    if not any(host == item or host.endswith("." + item) for item in allowed_hosts()):
        return False, f"来源不在白名单：{host}（可在 COMFY_MODEL_HOSTS 追加）"
    return True, ""


def _mirror_url(url: str) -> str:
    """按镜像表换主机；表是数据，不写死。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    for source, target in (_cfg().get("mirror_hosts") or {}).items():
        source = str(source).lower().lstrip(".")
        if host == source or host.endswith("." + source):
            return urlunparse(parsed._replace(netloc=str(target)))
    if config.COMFY_MODEL_MIRROR:
        parsed_mirror = urlparse(config.COMFY_MODEL_MIRROR)
        if parsed_mirror.netloc:
            return urlunparse(parsed._replace(
                netloc=parsed_mirror.netloc,
                path=parsed_mirror.path.rstrip("/") + parsed.path))
    return ""


def candidates(url: str) -> list[str]:
    """先直连，再镜像；同一个地址只留一份。"""
    rows = [url]
    mirror = _mirror_url(url)
    if mirror and mirror != url:
        rows.append(mirror)
    return rows


def plan(file_name: str, role: str, declared_dir: str = "") -> Path:
    """目标落盘路径：本机第一个模型根 + 清单里的子目录 + 原文件名。"""
    roots = dependency_check.model_roots()
    if not roots:
        raise ValueError("没找到模型目录：先配置 COMFY_MODEL_ROOT 或 COMFY_MODEL_DIRS")
    clean = Path(str(file_name or "").replace("\\", "/")).name.strip()
    if not clean or clean in (".", ".."):
        raise ValueError("文件名不合法")
    sub = dependency_check.target_dir(declared_dir or clean, role)
    root = roots[0]
    dest = (root / sub / clean) if sub else (root / clean)
    resolved = dest.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("目标路径越出了模型目录") from exc
    return resolved


# 同名冲突的三种处理。默认 skip 是有意的：权重同名不同物太常见（量化/微调/换版），
# 悄悄替用户换掉比直接报错更糟。
CONFLICT_MODES = ("skip", "overwrite", "backup")


class ConflictError(ValueError):
    """目标已存在。带出现有文件信息，前端据此给「覆盖 / 旧文件改名」两个选项。"""

    def __init__(self, message: str, existing: str, size: int = 0):
        super().__init__(message)
        self.existing = existing
        self.size = int(size or 0)


def _size_text(size: int) -> str:
    size = int(size or 0)
    if size >= 1024 * 1024:
        return f"{size // (1024 * 1024)} MB"
    return f"{max(1, size // 1024)} KB"


def _backup_name(dest: Path) -> Path:
    """给旧文件找个没人占的名字：`x (1).safetensors`、`x (2)...`，最多试到 99。"""
    for index in range(1, 100):
        candidate = dest.with_name(f"{dest.stem} ({index}){dest.suffix}")
        if not candidate.exists() and not candidate.with_name(
                candidate.name + ".part").exists():
            return candidate
    raise ValueError("同名备份太多了（已经到 99），先手动清理一下目录")


def start(file_name: str, role: str, url: str, declared_dir: str = "",
          sha256: str = "", on_conflict: str = "skip") -> dict:
    """建一个下载任务并立刻返回；真正的 IO 在后台线程。

    `on_conflict`：`skip`（默认，报冲突）/ `overwrite`（新文件顶掉旧的）/
    `backup`（把旧文件改名成 `x (1).safetensors` 留着，新文件仍用原名——
    这样工作流里的文件名不用改就能加载到新权重）。
    """
    mode = str(on_conflict or "skip").strip().lower()
    if mode not in CONFLICT_MODES:
        raise ValueError(f"不认识的处理方式：{on_conflict}")
    ok, reason = check_url(url)
    if not ok:
        raise ValueError(reason)
    ext = Path(str(file_name or "")).suffix.lower()
    if ext not in safe_exts():
        raise ValueError(f"不接受 {ext or '无扩展名'} 这类文件")
    if not workflow_probe.is_model_file(file_name):
        raise ValueError("这不像一个模型权重文件名")
    dest = plan(file_name, role, declared_dir)
    if dest.is_file() and mode == "skip":
        try:
            size = dest.stat().st_size
        except OSError:
            size = 0
        raise ConflictError(
            f"目标目录已经有 {dest.name}（{_size_text(size)}）。"
            "可以覆盖它，或把旧文件改名备份后放新的", str(dest), size)

    job_id = uuid.uuid4().hex[:12]
    job = {"id": job_id, "file": dest.name, "role": role or "unknown",
           "url": url, "dest": str(dest), "state": "queued",
           "received": 0, "total": 0, "error": "", "mirror": False,
           "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "cancel": False, "sha256": str(sha256 or ""),
           "on_conflict": mode, "backup": ""}
    with LOCK:
        _prune()
        JOBS[job_id] = job
    threading.Thread(target=_run, args=(job_id,), name=f"model-fetch-{job_id}",
                     daemon=True).start()
    return public(job)


def _prune() -> None:
    if len(JOBS) <= MAX_JOBS:
        return
    done = [key for key, job in JOBS.items()
            if job.get("state") in ("done", "failed", "cancelled")]
    for key in done[:max(0, len(JOBS) - MAX_JOBS)]:
        JOBS.pop(key, None)


def public(job: dict) -> dict:
    total = int(job.get("total") or 0)
    received = int(job.get("received") or 0)
    percent = round(received * 100.0 / total, 1) if total > 0 else 0
    return {**{key: job.get(key) for key in
               ("id", "file", "role", "state", "received", "total", "error",
                "mirror", "dest", "started_at", "on_conflict", "backup")},
            "percent": percent}


def get(job_id: str) -> Optional[dict]:
    with LOCK:
        job = JOBS.get(str(job_id or ""))
        return public(job) if job else None


def cancel(job_id: str) -> Optional[dict]:
    with LOCK:
        job = JOBS.get(str(job_id or ""))
        if not job:
            return None
        job["cancel"] = True
        return public(job)


def _update(job_id: str, **fields: Any) -> None:
    with LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            job.update(fields)


def _run(job_id: str) -> None:
    job = JOBS.get(job_id)
    if not job:
        return
    dest = Path(job["dest"])
    part = dest.with_name(dest.name + ".part")
    errors: list[str] = []
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        for url in candidates(job["url"]):
            if job.get("cancel"):
                _update(job_id, state="cancelled")
                return
            try:
                _update(job_id, state="running", mirror=(url != job["url"]),
                        error="")
                _stream(job_id, url, part)
                if job.get("cancel"):
                    _update(job_id, state="cancelled")
                    return
                _finish(job_id, part, dest)
                return
            except Exception as exc:  # noqa: BLE001 - 换镜像/续传，最后统一报错
                errors.append(f"{urlparse(url).hostname}: {exc}")
                if job.get("cancel"):
                    _update(job_id, state="cancelled")
                    return
        _update(job_id, state="failed", error="；".join(errors)[:400])
    except Exception as exc:  # noqa: BLE001 - 线程尽头，不能让异常逃逸
        _update(job_id, state="failed", error=str(exc)[:400])


def _stream(job_id: str, url: str, part: Path) -> None:
    """断点续传写 .part；服务器不支持 Range（回 200）就从零写。"""
    offset = part.stat().st_size if part.is_file() else 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    with httpx.stream("GET", url, headers=headers, timeout=TIMEOUT,
                      follow_redirects=True) as response:
        response.raise_for_status()
        resume = offset > 0 and response.status_code == 206
        total = int(response.headers.get("content-length") or 0)
        _update(job_id, total=total + (offset if resume else 0),
                received=offset if resume else 0)
        mode = "ab" if resume else "wb"
        written = offset if resume else 0
        with open(part, mode) as handle:
            for chunk in response.iter_bytes(CHUNK):
                job = JOBS.get(job_id) or {}
                if job.get("cancel"):
                    return
                handle.write(chunk)
                written += len(chunk)
                _update(job_id, received=written)
        expected = int(response.headers.get("content-length") or 0)
        if expected and written - (offset if resume else 0) != expected:
            raise IOError("下载不完整，下次会从断点续传")


def _finish(job_id: str, part: Path, dest: Path) -> None:
    job = JOBS.get(job_id) or {}
    want = str(job.get("sha256") or "").lower()
    if want:
        got = dependency_check.sha256_of(str(part))
        if got and got != want:
            try:
                part.unlink()
            except (OSError, SystemExit):
                pass
            raise ValueError("校验不通过：文件的 sha256 和清单声明不一致")
    mode = str(job.get("on_conflict") or "skip")
    backup = ""
    if dest.exists():
        if mode == "backup":
            # 先给旧文件改名再落新的：中间任一步失败，旧文件都还在（只是换了名字），
            # 不会出现「旧的没了、新的没到」这种两头空。
            backup = str(_backup_name(dest))
            os.replace(dest, backup)
        elif mode != "overwrite":
            raise ValueError("目标文件已被占用，不会覆盖")
    os.replace(part, dest)
    _update(job_id, state="done",
            received=int(job.get("total") or job.get("received") or 0),
            dest=str(dest), backup=backup)


def cleanup_part(file_name: str, role: str, declared_dir: str = "") -> bool:
    """删掉上次中断留下的 .part（用户主动放弃时用）。"""
    try:
        dest = plan(file_name, role, declared_dir)
    except ValueError:
        return False
    part = dest.with_name(dest.name + ".part")
    if not part.is_file():
        return False
    try:
        part.unlink()
        return True
    except (OSError, SystemExit):
        return False


def pending_size(file_name: str, role: str, declared_dir: str = "") -> int:
    """.part 已有多少字节——用于前端显示「可续传」。"""
    try:
        dest = plan(file_name, role, declared_dir)
    except ValueError:
        return 0
    part = dest.with_name(dest.name + ".part")
    try:
        return part.stat().st_size if part.is_file() else 0
    except OSError:
        return 0


__all__ = ["start", "get", "cancel", "public", "check_url", "candidates",
           "plan", "cleanup_part", "pending_size", "allowed_hosts", "safe_exts"]
