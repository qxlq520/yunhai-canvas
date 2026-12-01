# -*- coding: utf-8 -*-
"""PyInstaller 冻结入口：把 `python run.py` 换成 `yunhai-canvas-backend.exe`。

为什么不能直接冻结 `run.py`：它用 `runpy.run_path(ROOT/"serve.py")` 起服务，
冻结后磁盘上没有 serve.py，这条路必然失败。而且 run.py 里的
「检查依赖 / 建 .venv / 打开浏览器」在打包环境里都是多余的。

这里只保留壳需要的最小契约：
  --port <n>      监听端口（壳也会用 SIMPLE_PORT 传一次，两者一致）
  --no-browser    兼容壳的调用参数，冻结版本来就不开浏览器
  --check         环境体检（依赖 / 数据根 / ComfyUI / 缺节点），不启动服务
  SIMPLE_HOME     数据根，必须由壳注入；缺失直接报错，不猜路径

启动方式与 serve.py 保持一致（自己建 loop 再跑 serve_forever），
因为那里装了「客户端断开不作为异常」的过滤器——拖动播放头时
Windows 会抛 WinError 10054，不装过滤器日志会被刷屏。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys


def fail(message: str, code: int = 2) -> "NoReturn":  # noqa: F821
    print(f"[yunhai-canvas-backend] {message}", flush=True)
    raise SystemExit(code)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="云海 后端（冻结版）")
    parser.add_argument("--port", type=int, default=0)
    # 壳固定带这个参数；冻结版不打开浏览器，接受但忽略，避免参数报错。
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--kill", action="store_true")
    parser.add_argument("--check", action="store_true", help="环境体检，不启动服务")
    parser.add_argument("--json", action="store_true", help="配 --check 用")
    parser.add_argument("--quick", action="store_true", help="配 --check 用：跳过节点表")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    # 冻结后子进程（例如将来用 multiprocessing）不会重复执行入口逻辑。
    import multiprocessing

    multiprocessing.freeze_support()

    args = parse_args(sys.argv[1:] if argv is None else argv)

    # 必须在导入 app.config 之前定好环境变量：config 在 import 期就算好所有路径。
    if args.port:
        os.environ["SIMPLE_PORT"] = str(args.port)
    os.environ["SIMPLE_OPEN_BROWSER"] = "0"

    # 体检不启动服务，也不该因为「壳没注入 SIMPLE_HOME」就退出 —— 那正是要报的问题之一。
    if args.check:
        from app import depcheck  # noqa: PLC0415

        forwarded = ["--json"] if args.json else []
        if args.quick:
            forwarded.append("--quick")
        return depcheck.main(forwarded)

    home = (os.environ.get("SIMPLE_HOME") or "").strip()
    if not home:
        fail(
            "缺少 SIMPLE_HOME：冻结版不知道该把 data/assets/logs 放哪。\n"
            "  由桌面壳启动时会自动注入；手动运行请先设置该环境变量。"
        )

    from app import config, sysenv  # noqa: PLC0415  (延迟导入，确保环境变量先生效)

    # 冻结版的 stdout 被壳重定向到日志文件，不重设编码就会按系统代码页（GBK）写，
    # 中文日志全是乱码。serve.py 的 main() 里也调这个，但我们不走它的 main。
    sysenv.setup_console()

    if args.kill:
        from app import procutil

        for pid in procutil.listening_pids(config.PORT):
            print(f"[yunhai-canvas-backend] 结束占用 {config.PORT} 的 PID {pid}", flush=True)
            procutil.kill_pid(pid)

    print("=" * 62, flush=True)
    print("  云海 后端（冻结版）", flush=True)
    print(f"  监听: http://{config.HOST}:{config.PORT}/", flush=True)
    print(f"  数据根: {config.HOME_ROOT}", flush=True)
    print(f"  静态资源: {config.STATIC_DIR}", flush=True)
    print("=" * 62, flush=True)

    import serve  # noqa: PLC0415  复用 serve.py 的 loop 与异常过滤

    try:
        asyncio.run(serve.serve_forever(config.HOST, config.PORT))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
