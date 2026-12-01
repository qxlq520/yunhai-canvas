# -*- coding: utf-8 -*-
"""跨平台环境适配层：平台常量、路径、控制台、字体、浏览器。

设计约定（Windows / Linux / macOS 三平台都要能跑）：

1. **先显式、后约定、最后兜底**：任何探测都支持环境变量覆盖，探测不到时
   返回 ``None``/空列表，由调用方给出「装什么、配哪个变量」的可执行提示，
   不在导入期抛异常。
2. **只用标准库**：不为一个路径判断增加依赖。
3. **路径分隔符不写死**：多路径环境变量统一走 :func:`split_paths`
   （优先 ``os.pathsep``，同时兼容手写的 ``;``）。
4. **平台相关文案放调用方**：本模块只提供能力与候选列表。

进程/网络部分见 ``app/procutil.py``。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import diag

IS_WINDOWS = os.name == "nt"
IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

PLATFORM_NAME = "windows" if IS_WINDOWS else ("macos" if IS_MACOS else "linux")


# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------
def split_paths(value: str | None) -> list[Path]:
    """解析「多个路径」型环境变量。

    - 首选 ``os.pathsep``（Windows ``;`` / POSIX ``:``）；
    - 同时接受 ``;``：用户从 Windows 文档复制到 Linux 不该报错；
    - 换行也能分隔，便于用多行写法维护。
    """
    if not value:
        return []
    result: list[Path] = []
    for line in str(value).replace("\r", "\n").split("\n"):
        if not line.strip():
            continue
        sep = ";" if ";" in line else os.pathsep
        for item in line.split(sep):
            item = item.strip().strip('"').strip("'")
            if item:
                result.append(Path(item).expanduser())
    return result


def norm_key(path: Path | str) -> str:
    """路径去重用的键：Windows 归一大小写，Linux/macOS 保持原样。

    历史上这里是 ``str(path).lower()``，在大小写敏感的 Linux 上会把
    ``Data`` 与 ``data`` 误判成同一个目录。
    """
    return os.path.normcase(os.path.normpath(str(path)))


def user_data_home(app_name: str = "yunhai-canvas") -> Path:
    """按平台约定给出用户级数据目录（SIMPLE_HOME 的建议值）。

    - Windows: ``%LOCALAPPDATA%\\yunhai-canvas``
    - macOS:   ``~/Library/Application Support/yunhai-canvas``
    - Linux:   ``$XDG_DATA_HOME/yunhai-canvas`` 或 ``~/.local/share/yunhai-canvas``
    """
    if IS_WINDOWS:
        base = os.getenv("LOCALAPPDATA") or os.getenv("APPDATA")
        if base:
            return Path(base) / app_name
        return Path.home() / "AppData" / "Local" / app_name
    if IS_MACOS:
        return Path.home() / "Library" / "Application Support" / app_name
    base = os.getenv("XDG_DATA_HOME")
    if base:
        return Path(base) / app_name
    return Path.home() / ".local" / "share" / app_name


def user_config_home(app_name: str = "yunhai-canvas") -> Path:
    """按平台约定给出用户级配置目录（文档与 doctor 用）。"""
    if IS_WINDOWS:
        base = os.getenv("APPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Roaming") / app_name
    if IS_MACOS:
        return Path.home() / "Library" / "Application Support" / app_name
    base = os.getenv("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / app_name


def default_data_home_hint() -> str:
    """文档/提示里展示「建议把数据放哪」。"""
    return str(user_data_home())


# ---------------------------------------------------------------------------
# 控制台
# ---------------------------------------------------------------------------
def setup_console() -> None:
    """让输出不因控制台代码页（Windows GBK）而 UnicodeEncodeError。

    项目里已有多个脚本各写一遍，统一到这里；不支持的流用 ``replace`` 兜底。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError) as exc:
            diag.note("sysenv.setup_console", exc)


# ---------------------------------------------------------------------------
# 字体（PIL 画中文用）
# ---------------------------------------------------------------------------
_FONT_CANDIDATES = {
    "windows": [
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
    ],
    "macos": [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
    ],
    "linux": [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    ],
}


def cjk_font_path(bold: bool = False) -> Path | None:
    """找一个能画中文的字体文件。

    覆盖顺序：``SIMPLE_FONT`` / ``SIMPLE_FONT_BOLD`` → 平台常见路径 →
    Linux 上 ``fc-match`` 兜底。找不到返回 ``None``：字体只影响出图/出字
    脚本，不该把整个流程带崩。
    """
    env_name = "SIMPLE_FONT_BOLD" if bold else "SIMPLE_FONT"
    explicit = os.getenv(env_name, "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        if path.is_file():
            return path
    for item in _FONT_CANDIDATES.get(PLATFORM_NAME, []):
        path = Path(item)
        if path.is_file():
            return path
    if IS_LINUX:
        return _fc_match()
    return None


def _fc_match() -> Path | None:
    """Linux 兜底：用 fontconfig 问一个中文字体路径。"""
    exe = shutil.which("fc-match")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "-f", "%{file}", "sans-serif:lang=zh"],
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        diag.note("sysenv.fc_match", exc)
        return None
    text = (out.stdout or "").strip()
    return Path(text) if text and Path(text).is_file() else None


def font_error_hint() -> str:
    """字体缺失时给用户的可执行提示（按平台）。"""
    if IS_WINDOWS:
        return "未找到中文字体（尝试过 msyh/simhei）。可用 SIMPLE_FONT 指定 .ttc/.ttf 路径。"
    if IS_MACOS:
        return "未找到中文字体（尝试过 PingFang）。可用 SIMPLE_FONT 指定字体路径。"
    return ("未找到中文字体。Debian/Ubuntu 装 fonts-noto-cjk，"
            "或用 SIMPLE_FONT 指定 .ttc/.otf 路径。")


# ---------------------------------------------------------------------------
# 浏览器（headless 截图 / UI 工作流校验）
# ---------------------------------------------------------------------------
def _playwright_dirs() -> list[Path]:
    if IS_WINDOWS:
        base = os.getenv("LOCALAPPDATA")
        root = (Path(base) if base else Path.home() / "AppData" / "Local") / "ms-playwright"
    elif IS_MACOS:
        root = Path.home() / "Library" / "Caches" / "ms-playwright"
    else:
        root = Path.home() / ".cache" / "ms-playwright"
    return [root]


def _playwright_bins(folder: Path) -> list[Path]:
    """不同 playwright 版本/平台的目录布局不一样，这里都试一遍。"""
    subdirs = ["", "chrome-headless-shell-win64", "chrome-win64",
               "chrome-headless-shell-mac-arm64", "chrome-mac", "chrome-linux64"]
    names = ["chrome-headless-shell", "chrome", "chromium"]
    if IS_WINDOWS:
        names = [f"{name}.exe" for name in names]
    result: list[Path] = []
    for sub in subdirs:
        for name in names:
            result.append(folder / sub / name if sub else folder / name)
    return result


def browser_candidates() -> list[Path]:
    """返回按优先级排列的浏览器可执行文件候选（含不存在的项）。"""
    result: list[Path] = []
    for name in ("SIMPLE_HEADLESS_SHELL", "SIMPLE_BROWSER"):
        explicit = os.getenv(name, "").strip()
        if explicit:
            result.append(Path(explicit).expanduser())
    for root in _playwright_dirs():
        if not root.is_dir():
            continue
        for pattern in ("chromium_headless_shell-*", "chromium-*"):
            for folder in sorted(root.glob(pattern), reverse=True):
                result.extend(_playwright_bins(folder))
    if IS_WINDOWS:
        result += [
            Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
            Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
            Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
            Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe"),
        ]
    elif IS_MACOS:
        result += [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ]
    else:
        result += [Path("/usr/bin/chromium"), Path("/usr/bin/chromium-browser"),
                   Path("/usr/bin/google-chrome"), Path("/usr/bin/microsoft-edge")]
    for name in ("chrome-headless-shell", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            result.append(Path(found))
    return result


def find_browser() -> Path | None:
    for path in browser_candidates():
        try:
            if path.is_file():
                return path
        except OSError as exc:
            diag.note("sysenv.find_browser", exc, str(path))
    return None


def browser_error_hint() -> str:
    base = "未找到 Chrome / Chromium 内核。"
    if IS_LINUX:
        return base + "装 chromium，或用 SIMPLE_BROWSER 指定路径。"
    if IS_MACOS:
        return base + "装 Google Chrome，或用 SIMPLE_BROWSER 指定路径。"
    return base + "设 SIMPLE_BROWSER 指向 chrome.exe。"


# ---------------------------------------------------------------------------
# 显示
# ---------------------------------------------------------------------------
def has_display() -> bool:
    """是否有可用的图形界面（决定要不要自动开浏览器）。"""
    if IS_WINDOWS or IS_MACOS:
        return True
    return bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))
