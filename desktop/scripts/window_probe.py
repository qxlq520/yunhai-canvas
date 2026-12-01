# -*- coding: utf-8 -*-
"""窗口探针：给自动化验收用 —— 截图、前置、关窗。

为什么需要：桌面壳是原生窗口，Playwright 那套够不着；手工截图又没法写进验收记录。
这里只用 ctypes + Pillow（两个都在 .venv 里），不起浏览器也不装额外依赖。

    .venv\\Scripts\\python.exe desktop\\scripts\\window_probe.py shot  --title 云海 --out shot.png
    .venv\\Scripts\\python.exe desktop\\scripts\\window_probe.py close --title 云海

`close` 只给**顶层且有标题**的窗口发 WM_CLOSE —— 以前把消息发给子窗口，
窗口纹丝不动，却让人以为「关不掉」。
"""
from __future__ import annotations

import argparse
import ctypes
import sys
import time
from ctypes import wintypes

WM_CLOSE = 0x0010
GWL_STYLE = -16
WS_CHILD = 0x40000000
SW_RESTORE = 9

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]

_EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def find_windows(title: str) -> list[tuple[int, str]]:
    """标题包含 `title` 的可见顶层窗口。"""
    hits: list[tuple[int, str]] = []

    def _enum(hwnd, _param):
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowLongW(hwnd, GWL_STYLE) & WS_CHILD:
            return True
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        if title in buf.value:
            hits.append((hwnd, buf.value))
        return True

    user32.EnumWindows(_EnumProc(_enum), 0)
    return hits


def shot(title: str, out: str) -> int:
    from PIL import ImageGrab

    hits = find_windows(title)
    if not hits:
        print(f"没找到标题包含「{title}」的顶层窗口")
        return 1
    hwnd, text = hits[0]
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    time.sleep(1.2)                    # 等 WebView 重绘完再抓

    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    box = (rect.left, rect.top, rect.right, rect.bottom)
    ImageGrab.grab(bbox=box, all_screens=True).save(out)
    print(f"{text} → {out} {box}")
    return 0


def close(title: str) -> int:
    hits = find_windows(title)
    for hwnd, text in hits:
        print(f"WM_CLOSE → {hwnd} {text}")
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        time.sleep(0.4)
    if not hits:
        print(f"没找到标题包含「{title}」的顶层窗口")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="桌面壳窗口探针")
    parser.add_argument("action", choices=["shot", "close"])
    parser.add_argument("--title", default="云海", help="窗口标题（包含匹配）")
    parser.add_argument("--out", default="shot.png", help="shot 的保存路径")
    args = parser.parse_args(argv)

    if sys.platform != "win32":
        print("只支持 Windows")
        return 2
    return shot(args.title, args.out) if args.action == "shot" else close(args.title)


if __name__ == "__main__":
    raise SystemExit(main())
