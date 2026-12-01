# -*- coding: utf-8 -*-
"""跨平台启动入口：python run.py。

三平台行为一致，run.bat / run.sh 只是它的薄壳：

  python run.py                 # 检查依赖与端口，然后启动
  python run.py --port 3201     # 换端口
  python run.py --kill          # 启动前结束占用端口的旧实例
  python run.py --install       # 建 .venv 并安装 requirements.txt
  python run.py --no-browser    # 不自动打开浏览器（服务器/无桌面环境）
  python run.py --check         # 只体检不启动：依赖、数据根、端口、ComfyUI、缺节点

端口/进程操作走 ``app/procutil.py``，不写死 netstat / taskkill。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app import procutil, sysenv  # noqa: E402

# depcheck（以及它带进来的 config）**故意不在这里 import**：
# config 在导入期就把 SIMPLE_PORT / SIMPLE_HOME 读成常量，还顺手 load_dotenv。
# 早一步导入 = 端口在解析 --port 之前就定死了，后面再设环境变量只改得到 os.environ，
# 服务端照样听旧端口（上一版就是这么翻车的）。所以它只许在参数处理完之后导入。

DEFAULT_PORT = 3200


def missing_modules() -> list[str]:
    """启动必需的依赖清单在 app/depcheck.py（分档：核心 + 出片），这里不另抄一遍。"""
    from app import depcheck  # 延迟导入：见文件头注释

    return (depcheck.missing_modules(depcheck.CORE)
            + depcheck.missing_modules(depcheck.GEN))


def install_hint() -> str:
    if sysenv.IS_WINDOWS:
        venv, pip = r".venv\Scripts\python.exe", r".venv\Scripts\python.exe -m pip"
    else:
        venv, pip = ".venv/bin/python", ".venv/bin/python -m pip"
    create = f"{sys.executable} -m venv .venv"
    return (
        "缺少运行依赖。任选一种：\n"
        f"  1) 自动安装：{sys.executable} run.py --install\n"
        f"  2) 手动安装：{create}\n"
        f"              {pip} install -r requirements.txt\n"
        f"  3) 已有解释器：把 SIMPLE_PYTHON 指到带依赖的 {venv if sysenv.IS_WINDOWS else 'python3'}"
    )


def run_install() -> int:
    print(f"[云海] 创建虚拟环境：{ROOT / '.venv'}")
    code = subprocess.call([sys.executable, "-m", "venv", str(ROOT / ".venv")])
    if code != 0:
        return code
    python = (ROOT / ".venv" / ("Scripts/python.exe" if sysenv.IS_WINDOWS else "bin/python"))
    if not python.is_file():
        print(f"[云海] 虚拟环境创建失败：找不到 {python}")
        return 1
    print("[云海] 安装 requirements.txt（需要联网）")
    subprocess.call([str(python), "-m", "pip", "install", "--upgrade", "pip"])
    code = subprocess.call([str(python), "-m", "pip", "install", "-r",
                            str(ROOT / "requirements.txt")])
    if code == 0:
        print(f"[云海] 完成。用 {python} run.py 启动。")
    return code


def resolve_port(args: argparse.Namespace, config) -> int:
    """--port > 设置里保存的（network.json） > SIMPLE_PORT（含 .env） > 默认。

    真相只有 `net_config.effective()` 一份：它已经按「文件 > 环境变量」算好了。
    这里再自己读一遍环境变量，就会出现「run.py 认为 3311、服务端听 3200」的分叉。
    `--port` 走进程内覆盖（`set_override_port`），不落盘——临时换端口不该改掉
    用户在设置页里存的值。
    """
    from app import net_config  # 延迟导入：见文件头注释

    if args.port:
        net_config.set_override_port(int(args.port))
        return int(args.port)
    return int(net_config.effective_port() or DEFAULT_PORT)


def handle_busy_port(port: int, kill: bool) -> bool:
    """端口被占用时给出可执行提示；--kill 才真的结束旧实例。"""
    pids = procutil.listening_pids(port)
    if not pids:
        return True
    print(f"[云海] 端口 {port} 已被占用（PID: {', '.join(map(str, pids))}）")
    if not kill:
        print("[云海] 换端口：python run.py --port 3201")
        print("[云海] 或先结束旧实例：python run.py --kill")
        return False
    for pid in pids:
        print(f"[云海] 结束 PID {pid}")
        procutil.kill_pid(pid)
    return True


def main() -> int:
    # 先修控制台编码，再解析参数：否则 --help 在 Windows GBK 终端会乱码/报错
    sysenv.setup_console()

    parser = argparse.ArgumentParser(description="云海 启动器")
    parser.add_argument("--port", type=int, default=0,
                        help=f"只覆盖本次启动的端口（不改设置里保存的值；默认取设置或 {DEFAULT_PORT}）")
    parser.add_argument("--kill", action="store_true", help="启动前结束占用端口的旧实例")
    parser.add_argument("--install", action="store_true", help="创建 .venv 并安装依赖")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--check", action="store_true", help="只体检不启动（--json 输出机器可读）")
    parser.add_argument("--json", action="store_true", help="配 --check 用：输出 JSON")
    parser.add_argument("--quick", action="store_true", help="配 --check 用：跳过工作流节点核对")
    args = parser.parse_args()

    # 顺序不能动：--port 必须在 import config 之前落到环境变量里，
    # 否则 config.PORT 按旧值算死，--port 就是个摆设（服务端照样听 3200）。
    if args.port:
        os.environ["SIMPLE_PORT"] = str(args.port)
    from app import config, depcheck  # noqa: PLC0415 - 见上一行

    if args.check:
        forwarded = ["--json"] if args.json else []
        if args.quick:
            forwarded.append("--quick")
        return depcheck.main(forwarded)

    if args.install:
        return run_install()

    missing = missing_modules()
    if missing:
        print(f"[云海] 缺少依赖：{', '.join(missing)}")
        print(install_hint())
        return 1

    port = resolve_port(args, config)
    if not handle_busy_port(port, args.kill):
        return 2
    if args.no_browser or not sysenv.has_display():
        os.environ["SIMPLE_OPEN_BROWSER"] = "0"

    import runpy

    runpy.run_path(str(ROOT / "serve.py"), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
