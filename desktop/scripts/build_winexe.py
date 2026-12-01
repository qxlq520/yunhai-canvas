# -*- coding: utf-8 -*-
"""Windows 安装包（winexe）一键构建：把发布链路的四步串成一条命令。

以前是 README 里四段命令手工跑，顺序靠记、漏一步就白等十几分钟编译：

    1. python scripts/third_party_notices.py        # 第三方声明（过期 = 门禁 fail）
    2. python desktop/scripts/build_backend.py      # PyInstaller 冻结后端 → resources
    3. cd desktop && npx tauri build [--config tauri.updater.conf.json]
    4. python scripts/release_check.py              # 发布门禁，红灯不发

现在：

    python desktop/scripts/build_winexe.py                    # 常规安装包
    python desktop/scripts/build_winexe.py --check-only       # 只跑门禁不构建
    python desktop/scripts/build_winexe.py --updater          # 带 .sig 更新包 + latest.json
    python desktop/scripts/build_winexe.py --updater --notes "改了什么"

说明：
  * --updater 需要 TAURI_SIGNING_PRIVATE_KEY 指向 minisign 私钥（默认
    %USERPROFILE%\\.tauri\\libtvs.key），没有就提前失败，不会产出假更新包；
  * 步骤 2 可用 --skip-backend 跳过（后端没改、只改壳时省 1~2 分钟）；
  * NSIS 工具集缺失 / 网络受限时 tauri build 会自己下，国内断 TLS 的话
    见 desktop/README.md「预置 NSIS 工具集」一节手工预置；
  * 产物：desktop/src-tauri/target/release/bundle/nsis/YunHaiCanvas_<版本>_x64-setup.exe
    （--updater 时另有 .sig 与 latest.json）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
PY = VENV_PY if VENV_PY.is_file() else Path(sys.executable)
TAURI_DIR = ROOT / "desktop"
NSIS_DIR = TAURI_DIR / "src-tauri" / "target" / "release" / "bundle" / "nsis"
DEFAULT_KEY = Path(os.environ.get("USERPROFILE") or Path.home()) / ".tauri" / "libtvs.key"


def run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None) -> None:
    """跑一步；失败即退出（打包链路里下一步依赖上一步的产物，没有继续的意义）。

    Windows 上 `npx` 实际是 `npx.cmd`：`subprocess` 走 CreateProcess，不认 PATHEXT，
    也不会自己套 cmd —— 直接传 "npx" 会 `WinError 2 系统找不到指定的文件`。所以先
    `shutil.which` 解析成绝对路径，落在 .cmd/.bat 上的再交给 `cmd /c` 执行。
    """
    argv = [str(c) for c in cmd]
    resolved = shutil.which(argv[0])
    if resolved:
        argv[0] = resolved
        if os.name == "nt" and resolved.lower().endswith((".cmd", ".bat")):
            argv = [os.environ.get("COMSPEC", "cmd.exe"), "/c"] + argv
    print(f"\n=== {' '.join(str(c) for c in cmd)}" + (f"  (cwd={cwd})" if cwd else ""))
    code = subprocess.call(argv, cwd=str(cwd) if cwd else None, env=env)
    if code != 0:
        raise SystemExit(f"[build-winexe] 这一步失败（退出码 {code}），链路中止：\n"
                         f"  {' '.join(str(c) for c in cmd)}")


def conf_version() -> str:
    import json
    conf = json.loads((TAURI_DIR / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    return str(conf.get("version") or "?")


def precheck_updater() -> None:
    """--updater 的前置：私钥在不在、updater 配置齐不齐。缺了现在就停，别等编译完。"""
    key = Path(os.environ.get("TAURI_SIGNING_PRIVATE_KEY") or DEFAULT_KEY)
    if not key.is_file():
        raise SystemExit(
            f"[build-winexe] --updater 需要 minisign 私钥，没找到：{key}\n"
            f"  生成：npx tauri signer generate -w {key}\n"
            f"  或：set TAURI_SIGNING_PRIVATE_KEY=<私钥路径>")
    env_key = os.environ.get("TAURI_SIGNING_PRIVATE_KEY")
    if env_key:
        os.environ["TAURI_SIGNING_PRIVATE_KEY"] = str(Path(env_key))
    else:
        os.environ["TAURI_SIGNING_PRIVATE_KEY"] = str(key)


def main() -> int:
    parser = argparse.ArgumentParser(description="Windows 安装包一键构建")
    parser.add_argument("--updater", action="store_true",
                        help="带自动更新产物（.sig + latest.json），需签名私钥")
    parser.add_argument("--notes", default="", help="更新说明（写入 latest.json）")
    parser.add_argument("--skip-backend", action="store_true",
                        help="跳过冻结后端（后端没改时省时间）")
    parser.add_argument("--skip-notices", action="store_true",
                        help="跳过第三方声明（依赖没变时可以跳）")
    parser.add_argument("--check-only", action="store_true",
                        help="只跑发布门禁，不构建")
    parser.add_argument("--full", action="store_true",
                        help="发布门禁额外跑冻结后端自检（起进程，慢几秒）")
    args = parser.parse_args()

    if args.check_only:
        run([PY, ROOT / "scripts" / "release_check.py", "--full"] if args.full
            else [PY, ROOT / "scripts" / "release_check.py"])
        return 0

    print(f"[build-winexe] 版本 {conf_version()}  模式：{'updater' if args.updater else '常规'}")

    if args.updater:
        precheck_updater()

    # 1. 第三方声明（依赖变了就要重跑；release_check 会比对过期）
    if not args.skip_notices:
        run([PY, ROOT / "scripts" / "third_party_notices.py"])

    # 2. 冻结后端 + 自检（起一次进程确认真能监听）
    if not args.skip_backend:
        run([PY, TAURI_DIR / "scripts" / "build_backend.py", "--check"])
    else:
        run([PY, TAURI_DIR / "scripts" / "build_backend.py", "--skip-build"])

    # 3. Tauri Release 编译 + NSIS 打包（首次 15~25 分钟）
    updater_conf = TAURI_DIR / "src-tauri" / "tauri.updater.conf.json"
    if args.updater:
        run(["npx", "tauri", "build", "--config", "src-tauri/tauri.updater.conf.json"],
            cwd=TAURI_DIR)
        # 3.5 更新清单（缺 .sig 会自己报错，不产假清单）
        cmd = [PY, ROOT / "scripts" / "make_latest_json.py"]
        if args.notes:
            cmd += ["--notes", args.notes]
        run(cmd)
    else:
        run(["npx", "tauri", "build"], cwd=TAURI_DIR)

    # 4. 发布门禁（版本一致性 / 声明 / 内置应用 / 更新器 / 硬编码 / 开源合规 / 产物）
    run([PY, ROOT / "scripts" / "release_check.py", "--full"] if args.full
        else [PY, ROOT / "scripts" / "release_check.py"])

    setups = sorted(NSIS_DIR.glob("*setup.exe"), key=lambda p: p.stat().st_mtime)
    print("\n[build-winexe] 完成。产物：")
    for p in NSIS_DIR.glob(f"YunHaiCanvas_{conf_version()}*"):
        size = p.stat().st_size / 1024 / 1024
        unit = "MiB" if size > 1 else "KiB"
        print(f"  {p.name}  {size:.1f} {unit}")
    if args.updater:
        print("\n[build-winexe] 发版：python scripts/publish_update.py "
              "--host <user@server> --dest </var/www/...> --notes \"...\"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
