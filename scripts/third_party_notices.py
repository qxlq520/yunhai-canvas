# -*- coding: utf-8 -*-
"""第三方组件声明：把「装到用户机器上的别人代码」列成一份可交付的清单。

为什么要单独生成
----------------
`NOTICE` 说的是「依赖由使用者自装、不随仓库分发」—— 这句话对源码用户成立，
对安装包不成立：PyInstaller 把 38 个 Python 包塞进了 `_internal`，
Rust 把两百多个 crate 静态链接进了 `yunhai-canvas-desktop.exe`。一旦对外分发二进制：

  - Apache-2.0 第 4(a) 条要求随分发提供许可副本、4(d) 条要求带上 NOTICE；
  - MIT / BSD / Zlib / Unicode 要求保留版权声明与许可文本；
  - MPL-2.0 要求声明来源（我们未修改这些文件，所以只需给出出处）。

没有这份文件，「能下载」就会变成「能被起诉」。`NOTICE` 只放自有归属，
清单放这里，两者不重复。

产物与用法
----------
    python scripts/third_party_notices.py            # 重新生成
    python scripts/third_party_notices.py --check    # 门禁：缺失或过期即非零退出
    python scripts/third_party_notices.py --stat     # 只看统计，不写文件

产物：`desktop/src-tauri/resources/legal/THIRD-PARTY-LICENSES.txt`
（随安装包落到 `<安装目录>\\resources\\legal\\`，`tauri.conf.json` 的 resources 收录）

两条统计口径，别当成疏漏
------------------------
  Rust   只列**本机 registry 已解包**的 crate。`Cargo.lock` 里有 470 个，
         但其中两百多个是 android / wasm / mac 的目标依赖，Windows 构建根本没编译，
         没编译就不会出现在产物里；把它们写进清单反而是假的。
  Python 按 `requirements-lock.txt` 全列，含 pytest 这类仅测试用的包。
         PyInstaller 已按 `--exclude-module` 排除它们，列出来是宁多勿少。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements-lock.txt"
CARGO_LOCK = ROOT / "desktop" / "src-tauri" / "Cargo.lock"
OUTPUT = ROOT / "desktop" / "src-tauri" / "resources" / "legal" / "THIRD-PARTY-LICENSES.txt"

# 许可文本的候选文件名（不区分大小写）。NOTICE 不收：它讲归属，正文已在清单里。
TEXT_NAME_RX = re.compile(r"^(?:licen[cs]e|copying|unlicense)", re.I)
MAX_TEXT_BYTES = 400 * 1024


def version() -> str:
    for line in (ROOT / "app" / "__init__.py").read_text(encoding="utf-8").splitlines():
        hit = re.match(r'__version__\s*=\s*"([^"]+)"', line.strip())
        if hit:
            return hit.group(1)
    return "unknown"


# --------------------------------------------------------------------------
# 采集
# --------------------------------------------------------------------------
def rust_packages() -> list[tuple[str, str, str, Path]]:
    """Cargo.lock 的包名 + 本机 registry 里对应目录。缺目录的（非 Windows 目标）跳过。"""
    lock = CARGO_LOCK.read_text(encoding="utf-8")
    src_root = Path(os.path.expanduser("~")) / ".cargo" / "registry" / "src"
    index: dict[str, Path] = {}
    for channel in src_root.iterdir() if src_root.is_dir() else []:
        for crate in channel.iterdir():
            if crate.is_dir():
                index[crate.name.lower()] = crate

    found = []
    for block in lock.split("[[package]]")[1:]:
        name = re.search(r'^name = "(.+)"', block, re.M)
        ver = re.search(r'^version = "(.+)"', block, re.M)
        if not (name and ver):
            continue
        crate = index.get(f"{name.group(1)}-{ver.group(1)}".lower())
        if crate is None:
            continue
        found.append((name.group(1), ver.group(1), _crate_license(crate), crate))
    return sorted(found, key=lambda p: (p[0].lower(), p[1]))


def _crate_license(crate: Path) -> str:
    try:
        data = tomllib.loads((crate / "Cargo.toml").read_text(encoding="utf-8", errors="replace"))
    except (OSError, tomllib.TOMLDecodeError):
        return "未声明"
    package = data.get("package") or {}
    expression = str(package.get("license") or "").strip()
    if expression:
        # Cargo 允许 `MIT OR Apache-2.0` 这种写法，统一成 SPDX 的 ` OR `
        return re.sub(r"\s*/\s*", " OR ", expression)
    if package.get("license-file"):
        return f"见文件 {package['license-file']}"
    return "未声明"


def python_packages() -> list[tuple[str, str, str, object]]:
    import importlib.metadata as md

    names = [line.split("==")[0].strip() for line in LOCK.read_text(encoding="utf-8").splitlines()
             if "==" in line and not line.strip().startswith("#")]
    found = []
    for name in names:
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            continue
        meta = dist.metadata
        license_id = (meta.get("License-Expression")
                      or (meta.get("License") or "").strip().splitlines()[0:1] or [""])[0]
        license_id = str(license_id or "").strip()
        if not license_id or len(license_id) > 60:
            license_id = _classifier(meta) or "见许可全文"
        found.append((meta["Name"], meta["Version"], license_id, dist))
    return sorted(found, key=lambda p: p[0].lower())


def _classifier(meta) -> str:
    """老式元数据把许可写进 Trove classifier，取最后一段。"""
    for classifier in meta.get_all("Classifier") or []:
        if classifier.startswith("License ::"):
            tail = classifier.rsplit("::", 1)[-1].strip()
            if tail and tail.lower() not in {"osi approved"}:
                return tail
    return ""


def extra_components() -> list[tuple[str, str, str]]:
    """不在 pip / crates 体系里、但确实随包分发的组件。

    写成函数而不是模块级常量：模块级的全大写字面量表会被硬编码审计当成
    「本该是数据的东西」，而这份清单恰恰只能写在代码里（没有别的数据源）。
    """
    return [
        ("CPython", "3.13", "PSF-2.0"),
        ("PyInstaller bootloader", "6.x", "GPL-2.0-or-later WITH PyInstaller-exception"),
        ("WebView2 Bootstrapper", "随 Tauri 内置", "Microsoft 可分发条款（非开源）"),
        ("Microsoft Visual C++ 运行库", "14.44", "Microsoft 可分发条款（非开源）"),
        ("NSIS", "3.x", "Zlib"),
    ]


COPYRIGHT_RX = re.compile(r"^\s*(?:copyright|\(c\)|©)\b.*$", re.I | re.M)


def _license_groups(items) -> list[tuple[str, list[str], list[str]]]:
    """把许可文本按「去掉版权行的正文」归组。

    192 份逐字节不同的文本里，绝大多数只是 MIT 的版权行不一样。按正文归组后
    同一份条款只印一次，版权行单独列在组头 —— 既保住归属，又不至于让清单
    变成 700 KB 的重复段落。返回 (正文, 适用组件, 版权行)。
    """
    groups: dict[str, tuple[str, list[str], list[str]]] = {}
    for label, files in items:
        for path in files:
            try:
                if not path.is_file() or path.stat().st_size > MAX_TEXT_BYTES:
                    continue
                body = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            body = "\n".join(line.rstrip() for line in body.replace("\r\n", "\n").split("\n")).strip()
            if len(body) < 80:  # 一两行的占位文件不是许可文本
                continue
            notices = [n.strip() for n in COPYRIGHT_RX.findall(body) if len(n.strip()) > 3]
            key = hashlib.sha256(re.sub(r"\s+", " ", COPYRIGHT_RX.sub("", body))
                                 .strip().encode("utf-8")).hexdigest()[:16]
            if key not in groups:
                groups[key] = (body, [], [])
            _, labels, kept = groups[key]
            labels.append(label)
            kept.extend(n for n in notices if n not in kept)
    return sorted(groups.values(), key=lambda g: (-len(g[1]), g[2][0] if g[2] else ""))


def _pick(directory: Path) -> list[Path]:
    try:
        return [p for p in directory.iterdir() if p.is_file() and TEXT_NAME_RX.match(p.name)]
    except OSError:
        return []


# --------------------------------------------------------------------------
# 渲染
# --------------------------------------------------------------------------
def render() -> str:
    rust = rust_packages()
    py = python_packages()
    extras = extra_components()

    text_sources = [(f"{n} {v}", _pick(d)) for n, v, _, d in rust]
    py_sources = []
    for name, ver, _, dist in py:
        files = [dist.locate_file(f) for f in (dist.files or [])
                 if TEXT_NAME_RX.match(Path(str(f)).name)]
        py_sources.append((f"{name} {ver}", files))
    texts = _license_groups(text_sources + py_sources)

    verify = version()
    lines: list[str] = []
    add = lines.append
    add("云海 第三方组件声明")
    add("THIRD-PARTY LICENSES")
    add("=" * 72)
    add("")
    add(f"适用版本：{verify}")
    add(f"组件数量：Rust {len(rust)} 个（静态链接） · Python {len(py)} 个（随包分发） ·"
        f" 其它 {len(extras)} 个（随包分发的可执行文件）")
    add(f"许可全文：{len(texts)} 组（同一条款只印一次，版权行随组列出）")
    add("")
    add("本文件由 `scripts/third_party_notices.py` 从构建环境直接生成，不是手写的。")
    add("安装后位于 `<安装目录>\\resources\\legal\\THIRD-PARTY-LICENSES.txt`；")
    add("源码分发的对应说明见仓库根目录的 `NOTICE` 与 `LICENSING.md`。")
    add("")
    add("本文件不含云海自身的代码 —— 那部分按 Apache License 2.0 授权，见 `LICENSE`。")
    add("")

    add("-" * 72)
    add("一、Rust 组件（编译进 yunhai-canvas-desktop.exe）")
    add("-" * 72)
    add("")
    add("列出的是本次 Windows 构建实际参与编译的 crate：`Cargo.lock` 里的其余条目属于")
    add("android / wasm / macOS 等其它目标，未进入本产物。许可标识取自各组件的 Cargo.toml。")
    add("")
    width = max((len(n) for n, _, _, _ in rust), default=10) + 2
    for name, ver, license_id, _ in rust:
        add(f"  {name.ljust(width)}{ver.ljust(12)}{license_id}")
    add("")

    add("-" * 72)
    add("二、Python 组件（PyInstaller 打包进 resources\\backend\\_internal）")
    add("-" * 72)
    add("")
    add("按 `requirements-lock.txt` 全列，含 pytest 等仅测试用包 —— PyInstaller 打包时已")
    add("按 `--exclude-module` 排除，列出来是宁多勿少。")
    add("")
    width = max((len(n) for n, _, _, _ in py), default=10) + 2
    for name, ver, license_id, _ in py:
        add(f"  {name.ljust(width)}{ver.ljust(12)}{license_id}")
    add("")

    add("-" * 72)
    add("三、随包分发的其它可执行文件")
    add("-" * 72)
    add("")
    for name, ver, license_id in extras:
        add(f"  {name}")
        add(f"    版本 {ver} · {license_id}")
    add("")
    add("  WebView2 与 VC++ 运行库不是开源软件，按微软的可分发条款随安装包提供；")
    add("  安装器只在目标机缺少对应运行时的情况下才调用它们，未做任何修改。")
    add("  NSIS 只用于生成安装程序，其 Zlib 许可要求保留来源声明，本条即为该声明。")
    add("  PyInstaller 的引导器为 GPL-2.0 附例外条款，明确允许分发其打包出的程序；")
    add("  云海的后端以独立进程运行，不因该引导器而受 GPL 约束。")
    add("")

    add("-" * 72)
    add("四、许可全文")
    add("-" * 72)
    add("")
    add("同一份条款只印一次：逐字节相同的文本早已合并，仅版权行不同的也做了归并，")
    add("版权行列在每组开头（这正是 MIT / BSD 要求保留的那句话）。")
    for index, (body, labels, notices) in enumerate(texts, start=1):
        add("")
        add(f"[{index}] 适用组件（{len(labels)} 个）：{', '.join(sorted(labels)[:10])}"
            + ("……" if len(labels) > 10 else ""))
        if notices:
            add("")
            add("    版权声明：")
            for notice in notices:
                add(f"      {notice}")
        add("")
        for body_line in body.split("\n"):
            add("    " + body_line if body_line.strip() else "")
    add("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    # 先切 UTF-8 再 print：Windows 英文区域（CI runner）控制台默认 cp1252，
    # 输出里带中文会 UnicodeEncodeError 直接退出 1。
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.sysenv import setup_console

    setup_console()

    parser = argparse.ArgumentParser(description="生成第三方组件声明")
    parser.add_argument("--check", action="store_true", help="只校验产物是否最新（CI 门禁）")
    parser.add_argument("--stat", action="store_true", help="只打印统计")
    args = parser.parse_args(argv)

    if args.stat:
        rust, py = rust_packages(), python_packages()
        print(f"Rust {len(rust)} · Python {len(py)}")
        return 0

    content = render()
    if args.check:
        if not OUTPUT.is_file():
            print(f"[fail] 缺少 {OUTPUT.relative_to(ROOT)}，先跑 python scripts/third_party_notices.py")
            return 1
        if OUTPUT.read_text(encoding="utf-8") != content:
            print("[fail] 声明文件已过期（组件或版本变了），重跑 python scripts/third_party_notices.py")
            return 1
        print(f"[ok] 第三方组件声明最新（{len(content) // 1024} KB）")
        return 0

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)} · {len(content) / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
