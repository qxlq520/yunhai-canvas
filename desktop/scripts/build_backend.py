# -*- coding: utf-8 -*-
"""把 Python 后端打成 `yunhai-canvas-backend.exe`（PyInstaller onedir），供 Tauri 打包进安装包。

用法（在工程根执行）：
  .venv\\Scripts\\python.exe desktop\\scripts\\build_backend.py            # 构建 + 复制到 resources
  .venv\\Scripts\\python.exe desktop\\scripts\\build_backend.py --check    # 构建后自检（起进程探端口）

产物：
  desktop/src-tauri/resources/backend/yunhai-canvas-backend.exe
  desktop/src-tauri/resources/backend/_internal/...
壳的 `resolve_command()` 找的就是这个 exe（见 src-tauri/src/backend.rs）。

为什么 onedir 不是 onefile：
  - onefile 每次启动把几十 MB 解压到 %TEMP%，冷启 5–10 秒，用户会以为卡住；
  - onefile 的「自解压 + 执行」行为被杀软误判的概率明显更高。
  代价是目录看着散，但反正要打进 NSIS，用户看不到。

不打包 ffmpeg：含 libx264 的构建是 GPL，会把整个分发拖进 GPL 约束。
沿用现有的「外部路径」模式（SIMPLE_COMCO_* 那一套），首次用时由用户指定。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "desktop"
BUILD_DIR = DESKTOP / "build"
DIST_DIR = BUILD_DIR / "dist"
WORK_DIR = BUILD_DIR / "work"
RESOURCES = DESKTOP / "src-tauri" / "resources" / "backend"
ENTRY = DESKTOP / "scripts" / "backend_entry.py"
EXE_NAME = "yunhai-canvas-backend"

# 运行时按 config.ROOT / STATIC_DIR 读的资源，必须随包（否则冻结后 ROOT 指向 _internal，
# 里面没有 static 就是一片 404）。
#
# `workflows/` 分两类，务必按目录区分：
#
#   canvas/   产品内置模板，但**不整目录带**：按 `_spec/builtin_apps.json` 里
#             `ship: true` 逐文件收（见 shipped_canvas）。仓库里有作者的实验模板，
#             它们依赖私有节点与未公开模型，发给用户只会变成点开就报错的条目。
#             缺了要发的那几个，内置应用库就是空的 —— 而且不是报错，是
#             `workflow_builtin` 按「文件不存在就跳过」静默略过，装完才发现。
#   _spec/    变量表、节点表、能力画像、画布 UI 规格等契约数据。
#
#   imported / custom / ui / comfyui / _backup  一律不随包：先是用户导入的模板，
#             再是本机原始导出与抓包。早先整目录打包，安装包里混进了测试夹具
#             （apps-e2e、c100-guide）和社区来源的模板，既泄露内部用例，
#             又替来路不明的 JSON 承担分发责任。
#
# `scripts/` 只收 `listening_bridge.py`：它是 `app/mcp_server.py` 运行时要 import 的
# 工具表（`bridge()` 里按路径加 sys.path），其余二十来个是构建与审计脚本 ——
# 发给用户既没用，也等于把内部检查规则一起公开。
DATA_DIRS = [
    ("static", "static"),
    ("workflows/_spec", "workflows/_spec"),
    ("scripts/listening_bridge.py", "scripts"),
]

# canvas/ 收哪些模板由 `builtin_apps.json` 的 `ship` 决定，见 shipped_canvas()。
CANVAS_DIR = "workflows/canvas"


def shipped_canvas() -> list[Path]:
    """要打进包的模板文件：清单里 `ship: true` 的那批 + 同名 `.config.json`。

    为什么逐文件收、不整目录带：`_internal` 是用户能直接翻的目录，整目录带等于把
    作者的实验模板（私有节点、内部项目、未公开模型）一起发给用户；而这些模板在
    用户机器上跑不起来，只会让应用库出现一堆点进去就报缺模型的条目。

    清单读不出来时退回整目录：打包宁可多带，也不能产出一个「内置应用库是空的」
    安装包 —— 那种包安装完不报错，只是功能没了。
    """
    src = ROOT / CANVAS_DIR
    names = None
    sys.path.insert(0, str(ROOT))
    try:
        from app.workflow_seed import shipped     # 纯 stdlib，不拉运行时依赖
        names = shipped(ROOT / "workflows")
    except Exception as exc:                      # noqa: BLE001 - 打包不能因它中断
        print(f"[build] 读不到 ship 清单，canvas 整目录打包：{exc}")
    files = sorted(p for p in src.glob("*.json") if p.is_file())
    return [p for p in files if p.name in names] if names else files

# 从产物里删掉的二进制：名字与 Windows 系统 DLL 同名时，某些机器上的安全策略
# 会拒绝把它写进 target/release/resources（CopyFileW 返回 ERROR_ACCESS_DENIED），
# 直接卡死 tauri-build 的资源复制。实测同一文件写 %TEMP% 正常、写该目录被拒。
# 删掉后冻结 exe 会从 System32 加载同名 DLL，自检通过；代价是目标机需要
# VC++ 2015-2022 运行时（M3.5 用 NSIS 附带 vc_redist 解决）。
STRIP_BINARIES = ["VCRUNTIME140.dll", "VCRUNTIME140_1.dll"]

# uvicorn 的协议实现是运行时字符串拼出来的，静态分析看不到，得点名。
HIDDEN_IMPORTS = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "serve",
]

# 明确不用的重家伙：万一环境里装了也不让它们进来。
EXCLUDES = [
    "tkinter",
    "matplotlib",
    "numpy",
    "pandas",
    "scipy",
    "torch",
    "pytest",
    "IPython",
    "PySide6",
    "PyQt5",
]


def build() -> Path:
    for old in (DIST_DIR, WORK_DIR):
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--console",
        "--name",
        EXE_NAME,
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(WORK_DIR),
        "--specpath",
        str(BUILD_DIR),
        "--paths",
        str(ROOT),
    ]
    for hidden in HIDDEN_IMPORTS:
        cmd += ["--hidden-import", hidden]
    for module in EXCLUDES:
        cmd += ["--exclude-module", module]
    for src_name, dst_name in DATA_DIRS:
        src = ROOT / src_name
        # 可以是目录，也可以是单个文件（`scripts/listening_bridge.py`）：
        # PyInstaller 的 --add-data 对两者都支持，文件会被放进 dst_name 目录。
        if not src.exists():
            raise SystemExit(f"缺少资源：{src}")
        # Windows 用 ; 分隔，别改成 : 否则会当成「源名里有冒号」。
        cmd += ["--add-data", f"{src}{os.pathsep}{dst_name}"]
    canvas = shipped_canvas()
    if not canvas:
        raise SystemExit(f"没有可打包的模板：{ROOT / CANVAS_DIR}")
    for path in canvas:
        cmd += ["--add-data", f"{path}{os.pathsep}{CANVAS_DIR}"]
    print(f"[build] 模板 {len(canvas)} 个：{', '.join(p.name for p in canvas)}")
    cmd.append(str(ENTRY))

    print("[build] PyInstaller 参数：")
    print("        " + " ".join(cmd))
    started = time.time()
    code = subprocess.call(cmd, cwd=str(ROOT))
    if code != 0:
        raise SystemExit(f"PyInstaller 失败，退出码 {code}")
    print(f"[build] PyInstaller 完成，耗时 {time.time() - started:.0f}s")

    return publish(DIST_DIR / EXE_NAME)


def publish(out: Path) -> Path:
    """把 PyInstaller 产物放到 tauri 的资源目录（tauri-build 从这里打包）。

    单独抽出来是为了 `--skip-build` 也能真的复制：PyInstaller 跑一次要几十秒，
    失败重来时不该被迫重编。
    """
    exe = out / f"{EXE_NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"没找到产物：{exe}")

    strip_binaries(out)

    if RESOURCES.exists():
        shutil.rmtree(RESOURCES, ignore_errors=True)
    RESOURCES.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(out, RESOURCES)
    print(f"[build] 已复制到 {RESOURCES}")
    print(f"[build] 体积 {dir_size(RESOURCES) / 1024 / 1024:.1f} MB")
    return exe


def strip_binaries(out: Path) -> None:
    """删掉会卡住 tauri-build 的同名系统 DLL，见文件头 STRIP_BINARIES 的说明。"""
    for name in STRIP_BINARIES:
        for path in out.rglob(name):
            path.unlink()
            print(f"[build] 剥离 {path.relative_to(out)}（改用系统同名 DLL）")


def dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def check(exe: Path, port: int = 39877) -> None:
    """起一次冻结后的后端，确认它真的能监听并返回画布列表页。"""
    import tempfile

    home = Path(tempfile.mkdtemp(prefix="libtvs-smoke-"))
    env = dict(os.environ, SIMPLE_HOME=str(home), SIMPLE_PORT=str(port))
    log = BUILD_DIR / "smoke-backend.log"
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    print(f"[check] 启动 {exe.name}（SIMPLE_HOME={home}, port={port}）")
    with open(log, "wb") as fh:
        proc = subprocess.Popen(
            [str(exe), "--port", str(port), "--no-browser"],
            env=env,
            stdout=fh,
            stderr=subprocess.STDOUT,
            cwd=str(exe.parent),
        )
    try:
        url = f"http://127.0.0.1:{port}/canvas-list.html"
        deadline = time.time() + 60
        while time.time() < deadline:
            if proc.poll() is not None:
                print(log.read_text(encoding="utf-8", errors="replace")[-2000:])
                raise SystemExit(f"[check] 后端进程提前退出，退出码 {proc.returncode}")
            try:
                with urllib.request.urlopen(url, timeout=3) as resp:
                    body = resp.read()
                print(f"[check] HTTP {resp.status}，{len(body)} 字节")
                if resp.status == 200 and b"<html" in body.lower():
                    print("[check] 通过：冻结后端可独立提供画布页面")
                    return
            except (urllib.error.URLError, OSError):
                time.sleep(0.5)
        raise SystemExit(f"[check] 60 秒内没等到 {url} 可访问")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(home, ignore_errors=True)


def main() -> int:
    # 先切 UTF-8 再 print：Windows 英文区域（CI runner）控制台默认 cp1252，
    # 输出里带中文会 UnicodeEncodeError 直接退出 1。
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.sysenv import setup_console

    setup_console()

    parser = argparse.ArgumentParser(description="构建冻结后端")
    parser.add_argument("--check", action="store_true", help="构建后起进程自检")
    parser.add_argument("--skip-build", action="store_true", help="跳过构建，只复制已有产物")
    args = parser.parse_args()

    if args.skip_build:
        exe = publish(DIST_DIR / EXE_NAME)
    else:
        exe = build()

    if args.check:
        check(RESOURCES / f"{EXE_NAME}.exe")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
