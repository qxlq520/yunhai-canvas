# -*- coding: utf-8 -*-
"""安装包从哪下载：网站与桌面版共用的**唯一**配置源。

为什么要有这个文件：安装包不在仓库里，也不在 HTTP 服务器上（签名与体积都不适合
塞进静态目录），实际是放在网盘共享目录里的。以前「最新安装包在哪」只散落在
README、发布记录和人的记忆里，于是每换一次包就要改若干处文案，还容易漏。

两条规矩：

  1. **改文件不改代码**。默认值写在 `DEFAULTS`（跟着代码走，保证新装的机器一开机
     就有正确的下载入口），实际生效的是 `<数据目录>/distribution.json`。那份文件
     首次读取时自动生成，之后用户（或发布流程）只改它，前端刷新即生效。
  2. **只做只读下发**。这个模块不发网络请求、不校验签名、不下载任何东西。
     「版本核对」是 `scripts/dist_check.py` 的活，它会在发布前跑。

配置形状（`<数据目录>/distribution.json`）::

    {
      "windows": {
        "share_url": "https://pan.quark.cn/s/xxxxxxxx",
        "passcode": "<你的提取码>",
        "folder": "云海画布-分享版/windows安装包",
        "latest": {"version": "0.2.3", "file": "YunHaiCanvas_0.2.3_x64-setup.exe",
                   "size": 50377163, "sha256": "…", "released_at": "2026-11-22 12:25"},
        "archive": [{"version": "0.2.2", "file": "…", "size": 50379823}],
        "notes": ""
      }
    }

`share_url` 只放行 http(s)：它最终会变成前端一个可点的链接，`javascript:` 之类的
一旦漏进去就是一个可点的脚注。
"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

from . import __version__, config, update_check

FILE_NAME = "distribution.json"

# 安装包实际落脚处（发布构建的产物目录）。冻结版后端里没有这个目录 —— 它只在
# 打包机上存在，`status()` 会如实报 present=False，这不是错误。
BUNDLE_DIR = config.ROOT / "desktop" / "src-tauri" / "target" / "release" / "bundle" / "nsis"

DEFAULTS: dict[str, Any] = {
    "windows": {
        # 真实分享地址与提取码只放 <数据目录>/distribution.json（用户数据，不进仓库）。
        # 这里只留一个显然不可用的占位地址，开源后不能把作者的网盘链接写进代码里。
        "share_url": "https://pan.quark.cn/s/xxxxxxxx",
        "passcode": "",
        "folder": "云海画布-分享版/windows安装包",
        # size / sha256 留空表示「未知」：写死在代码里会和真实产物差几十字节
        # （改这几行本身就会改变包内容），于是永远对不上。发版后用
        # `scripts/dist_check.py --write` 把真实值写进 data/distribution.json（用户数据，
        # 不进包），代码里只保证「版本 + 文件名」永远跟着 app.__version__ 走。
        "latest": {
            # 跟着 app.__version__ 走，不再手改：这一版漏改过一次（代码 0.2.6、
            # 默认值还写着 0.2.5），设置页就会挂着一份对不上的包。
            "version": __version__,
            "file": f"YunHaiCanvas_{__version__}_x64-setup.exe",
            "size": 0,
            "sha256": "",
            "released_at": "",
        },
        "archive": [
            {"version": "0.2.3", "file": "YunHaiCanvas_0.2.3_x64-setup.exe", "size": 50377163},
            {"version": "0.2.2", "file": "YunHaiCanvas_0.2.2_x64-setup.exe", "size": 50379823},
            {"version": "0.2.1", "file": "YunHaiCanvas_0.2.1_x64-setup.exe", "size": 50321382},
        ],
        "notes": "",
    }
}


def path() -> Path:
    """配置文件位置。放数据目录而不是仓库：升级冲不掉，用户也好找。"""
    return Path(config.DATA_DIR) / FILE_NAME


def defaults() -> dict:
    return deepcopy(DEFAULTS)


def _merge(base: Any, extra: Any) -> Any:
    """深合并：字典逐键覆盖，其它（含列表）整体替换。

    用「覆盖」而不是「追加」：用户把 archive 里旧包删掉，就该真的删掉，
    不能被代码里的默认值又补回来。
    """
    if isinstance(base, dict) and isinstance(extra, dict):
        out = dict(base)
        for key, value in extra.items():
            out[key] = _merge(base[key], value) if key in base else value
        return out
    return deepcopy(extra)


def load(where: Optional[Path] = None) -> dict:
    """读配置。文件不存在或坏了都返回默认值 —— 下载入口不该因为一个坏 JSON 消失。"""
    target = Path(where) if where else path()
    data = defaults()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if not isinstance(raw, dict):
        return data
    return _merge(data, raw)


def ensure_file(where: Optional[Path] = None) -> Path:
    """把默认值落成一份可编辑的文件（已存在则不动，绝不覆盖用户的修改）。"""
    target = Path(where) if where else path()
    if target.exists():
        return target
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    except OSError:
        # 数据目录只读（比如装在 Program Files 里）：不写文件也要能跑，用默认值顶着
        pass
    return target


def _safe_url(url: Any) -> str:
    text = str(url or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else ""


def build_link(win: dict) -> str:
    """给用户的完整链接：`share_url` + 提取码（网盘提取码既在 URL 里也在页面上）。

    URL 里已经带了 `pwd` 就以 URL 为准（那是用户手贴的原文），不再重复拼一次；
    提取码为空同样不加，避免拼出 `?pwd=` 这种空参数。
    """
    share = _safe_url(win.get("share_url"))
    if not share:
        return ""
    code = str(win.get("passcode") or "").strip()
    if not code:
        return share
    query = urlsplit(share).query
    if "pwd" in parse_qs(query):
        return share
    return share + ("&" if query else "?") + "pwd=" + code


def status() -> dict:
    """给前端/脚本用的一份快照：配置 + 本机版本 + 本机构建产物是否对得上。

    `stale=True` 表示配置文件里的最新安装包比本机版本旧 —— 这几乎总是「发了新版本
    忘了传包 / 忘了改这一行」，属于必须在发布前修掉的偏差，所以单独标出来。
    """
    cfg = load()
    win = dict(cfg.get("windows") or {})
    latest = dict(win.get("latest") or {})
    version = str(latest.get("version") or "").strip()
    win["link"] = build_link(win)

    delta = update_check.compare(version, __version__) if version else 0
    stale = delta < 0          # 包比本机旧
    ahead = delta > 0          # 包比本机新（本机没跟上，或刚发完还没升版本号）

    bundle = BUNDLE_DIR / str(latest.get("file") or "")
    local = {
        "path": str(bundle),
        "present": bundle.exists(),
        "size": bundle.stat().st_size if bundle.exists() else 0,
    }
    if local["present"] and latest.get("size"):
        local["size_ok"] = int(local["size"]) == int(latest["size"])

    return {
        "windows": win,
        "config_path": str(path()),
        "current": __version__,
        "stale": stale,
        "ahead": ahead,
        "local": local,
    }
