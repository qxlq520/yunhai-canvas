# -*- coding: utf-8 -*-
"""数据根搬家：把画布 / 素材 / 素材库索引整份复制到新目录。

谁在用：桌面版「设置 → 关于 → 数据目录 → 更改」。安装时选的数据目录写进
`%APPDATA%\\com.yunhai.canvas\\data-dir.txt`，壳启动时读它决定 `SIMPLE_HOME`；
运行中改路径要三件事按顺序做，缺一件都会让用户以为数据丢了：

1. **复制**（这个模块）：新目录里得先有东西，否则切过去就是一片空白；
2. **改指针**（壳的 `desktop_set_home`）：写同一个 txt，下次启动按它找；
3. **重启**（壳 `app.restart`）：后端进程的 `SIMPLE_HOME` 是启动时注入的，
   不重启改不了。

只负责第 1 步，且**只复制不删除**：旧目录原样留着，用户反悔时把指针改回去即可。
这条比「搬完删源」重要得多——复制中断、磁盘满、用户改主意，都不该有不可逆后果。

复制口径：
- 复制 `data/`、`assets/`、`workflows/` 三个顶层目录（画布、媒体、导入模板）；
- **跳过** `data/tmp`（中间产物，可能几个 GB 且没有保留价值）、`logs/`、`runtime/`、
  `__pycache__`、`.cache`；
- `library.db` 用 SQLite 的在线备份接口，而不是 `copy2`：后端此时正在跑，
  直接拷主文件可能拿到「主文件 + 未合并的 wal」这种半截状态，标签和收藏会丢。

为什么不整体 `copytree` 数据根：`SIMPLE_HOME` 下面还有用户自己放的东西（比如
`.env`、他们手工解压的后端），那些属于「用户环境」，跟着业务数据搬家反而危险。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path
from typing import Iterable, Optional

# 顶层目录：都在 HOME_ROOT 下。
TOP_DIRS = ("data", "assets", "workflows")

# 任意层级都要跳过的目录名。
SKIP_NAMES = {"tmp", "logs", "runtime", "__pycache__", ".cache", "node_modules"}

# 单独处理（在线备份）的文件名。
DB_NAMES = ("library.db",)

# 磁盘余量低于这个数就不搬（留点余量给 SQLite 的临时文件与系统）。
MIN_FREE_BYTES = 64 * 1024 * 1024


class MoveError(RuntimeError):
    """参数不合法或环境不满足；路由层据此回 400。"""


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def check_target(home: Path, target: Path) -> Path:
    """校验目标目录，返回规范化后的绝对路径。

    挡住三类会出事的目标：自己、自己的上级、自己的下级。前两个是「复制到自己」，
    第三个是 `copytree` 的经典无限递归（`assets/` 里再出现一个 `assets/`）。
    """
    home = home.resolve()
    raw = str(target or "").strip().strip('"')
    if not raw:
        raise MoveError("目标目录为空")
    try:
        dst = Path(raw).expanduser().resolve()
    except OSError as err:
        raise MoveError(f"目标路径无法解析：{err}") from err

    if dst == home:
        raise MoveError("目标目录与当前数据目录相同")
    if _is_within(dst, home):
        raise MoveError("目标目录在当前数据目录内部，会互相覆盖")
    if _is_within(home, dst):
        raise MoveError("目标目录包含当前数据目录，无法安全复制")
    if dst.exists() and not dst.is_dir():
        raise MoveError("目标路径已存在且不是目录")
    return dst


def _iter_files(src: Path) -> Iterable[Path]:
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_NAMES]
        for name in files:
            yield Path(root) / name


def measure(home: Path) -> dict:
    """统计要复制的文件数与字节数（用于进度预估和磁盘空间检查）。"""
    files = 0
    total = 0
    for top in TOP_DIRS:
        src = home / top
        if not src.is_dir():
            continue
        for path in _iter_files(src):
            files += 1
            try:
                total += path.stat().st_size
            except OSError:
                pass
    return {"files": files, "bytes": total}


def _copy_db(src: Path, dst: Path) -> str:
    """SQLite 在线备份。返回 `copied` / `missing` / `skipped:原因`。

    用 `Connection.backup()` 而不是复制文件：后端进程正在写这个库，备份接口会
    自己拿读锁、生成一致快照，拷文件则可能拷到「页缓存还没落盘」的半截状态。
    """
    if not src.is_file():
        return "missing"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        with sqlite3.connect(str(src), timeout=15) as s, sqlite3.connect(str(dst)) as d:
            s.backup(d)
        return "copied"
    except Exception as err:                      # noqa: BLE001 - 备份失败不该炸掉整个搬家
        try:
            if dst.exists():
                dst.unlink()
        except OSError:
            pass
        return f"skipped:{err}"


def run(home: Path, target: Path, *, migrate: bool = True) -> dict:
    """执行复制。`migrate=False` 只做校验与统计，不落盘（前端用来先问确认）。

    返回结构直接给前端渲染，字段名固定：
      `target` 规范化路径、`files` / `bytes` 复制量、`db` 索引状态、
      `skipped` 跳过的顶层项、`empty` 目标目录原本是否为空。
    """
    home = home.resolve()
    dst = check_target(home, target)

    plan = measure(home)
    existed = dst.exists()
    empty = True
    if existed:
        try:
            empty = not any(dst.iterdir())
        except OSError:
            empty = False

    result = {
        "target": str(dst),
        "files": plan["files"],
        "bytes": plan["bytes"],
        "db": "missing",
        "skipped": [],
        "empty": empty,
        "existing": existed,
        "migrated": False,
    }
    if not migrate:
        return result

    # 目标可能不存在，先建出来才能查磁盘余量。
    try:
        dst.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise MoveError(f"创建目标目录失败：{err}") from err

    free = shutil.disk_usage(dst).free
    if free < plan["bytes"] + MIN_FREE_BYTES:
        raise MoveError(
            "目标磁盘空间不足：需要 %.1f GB，剩余 %.1f GB"
            % (plan["bytes"] / 1024 ** 3, free / 1024 ** 3)
        )

    for top in TOP_DIRS:
        src = home / top
        if not src.is_dir():
            result["skipped"].append(top)
            continue
        shutil.copytree(
            src,
            dst / top,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(*SKIP_NAMES),
        )

    # library.db 在 data/ 下，上面 copytree 已经带了主文件；这里覆盖成一致快照。
    result["db"] = _copy_db(home / "data" / "library.db", dst / "data" / "library.db")
    # wal / shm 属于运行期文件，带着反而可能把旧事务重放到新库上。
    for suffix in ("-wal", "-shm"):
        stale = dst / "data" / f"library.db{suffix}"
        try:
            if stale.exists():
                stale.unlink()
        except OSError:
            pass

    result["migrated"] = True
    return result


def resolve_home() -> Path:
    """后端自己的数据根（与 config.HOME_ROOT 同一个值，这里单独取是为了单测好替换）。"""
    from . import config

    return Path(config.HOME_ROOT)


def status(home: Optional[Path] = None) -> dict:
    """给设置页的一次性快照：当前数据根、要复制的量、磁盘余量。"""
    home = Path(home) if home else resolve_home()
    plan = measure(home)
    try:
        free = shutil.disk_usage(home).free
    except OSError:
        free = 0
    return {
        "home": str(home),
        "files": plan["files"],
        "bytes": plan["bytes"],
        "free": free,
        "desktop": os.environ.get("LIBTVS_DESKTOP") == "1",
    }
