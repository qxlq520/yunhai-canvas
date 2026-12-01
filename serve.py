# -*- coding: utf-8 -*-
"""云海 服务入口：推荐用 ``python run.py``（跨平台、带依赖与端口检查）。

直接运行 ``python serve.py`` 也可以。两个入口最终都落到这里。
"""
from __future__ import annotations

import asyncio
import os
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from app import config, net_config, procutil, sysenv  # noqa: E402
from app.main import app  # noqa: E402


# ---------------------------------------------------------------------------
# Windows 上「浏览器掐断连接」不是故障，别让它在日志里刷成异常
# ---------------------------------------------------------------------------
# 复现：分镜台里拖动播放头 / 切到下一个镜头 / 关标签页，浏览器会直接丢掉视频的
# 206 分片连接。asyncio 的 Proactor 传输层在 _call_connection_lost 里做
# socket.shutdown(SHUT_RDWR)，对一个已经被对端 RESET 的 socket 调用会抛
# ConnectionResetError(10054)，于是每次 seek 都打印：
#   Exception in callback _ProactorBasePipeTransport._call_connection_lost()
#   ConnectionResetError: [WinError 10054] 远程主机强迫关闭了一个现有的连接。
# 这是客户端主动断开，服务端无事可做，也不是错误——直接忽略，别的异常照常打。
_DISCONNECT_CODES = {
    6,      # WSAECONNRESET 的另一个别名
    64,     # Windows 网络名不再可用（对端已关）
    995,    # ERROR_OPERATION_ABORTED（重叠 I/O 被取消）
    10053,  # WSAECONNABORTED
    10054,  # WSAECONNRESET
}


def is_client_disconnect(exc: BaseException | None) -> bool:
    """这个异常是不是「客户端自己把连接关了」。"""
    if exc is None:
        return False
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return True
    if isinstance(exc, OSError):
        code = getattr(exc, "winerror", None)
        if code is None:
            code = getattr(exc, "errno", None)
        if code in _DISCONNECT_CODES:
            return True
    return False


def quiet_loop_exceptions(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    if is_client_disconnect(context.get("exception")):
        return                      # 静默：浏览器 seek / 关页的正常副作用
    loop.default_exception_handler(context)


async def serve_forever(host: str, port: int) -> None:
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(quiet_loop_exceptions)
    uv_config = uvicorn.Config(app, host=host, port=port, log_level="info")
    await uvicorn.Server(uv_config).serve()


def warn_loopback(state: str) -> None:
    print("=" * 62)
    if state == "blocked":
        print("  启动失败：本机连不进本程序（入站回环被拦截）。")
        print("  现象：端口能监听，但 127.0.0.1 连过来没有任何回应（一直等到超时）。")
        if sysenv.IS_WINDOWS:
            print("  原因：360「流量防火墙/程序联网控制」、火绒「联网控制」这类策略")
            print("  会把新装出来的 python.exe 当成陌生程序，禁止它对外提供服务。")
            print(f"  放行：把下面目录加进信任区，或给解释器点「允许」")
            print(f"       {Path(sys.executable).parent}")
        elif sysenv.IS_MACOS:
            print("  原因：macOS 防火墙或安全软件拦截了本机回环连接。")
            print("  放行：系统设置 → 网络 → 防火墙 → 选项，允许 Python 接收传入连接。")
        else:
            print("  原因：本机防火墙（ufw/firewalld/nftables）或安全软件拦截了回环。")
            print("  检查：sudo ufw status；sudo nft list ruleset")
        print(f"  也可以先换端口验证：{Path(sys.executable).name} run.py --port 3201")
    else:
        print("  启动失败：本机回环可用，但自检端口被拒绝（ConnectionRefused）。")
        print("  常见原因：安全软件只放行了监听、没有放行连接，或本机网络组件异常。")
    print("=" * 62)


def describe_data_location() -> None:
    """把「数据放在哪」打出来：最常被问的就是这个。"""
    inside_repo = config.HOME_ROOT == ROOT
    print(f"  数据目录:      {config.HOME_ROOT}")
    if inside_repo:
        print("                  （在仓库内；长期使用建议用 SIMPLE_HOME 指到仓库外）")


def main() -> None:
    sysenv.setup_console()
    state = procutil.loopback_state()
    if state != "ok":
        warn_loopback(state)
        try:
            if sys.stdin and sys.stdin.isatty():
                input("按回车退出……")
        except (EOFError, OSError):
            print()
        sys.exit(1)

    host, port = net_config.effective()
    # 记下「这一次真的监听在哪」：设置面板靠它算「改了但还没重启」。
    net_config.mark_running(host, port)
    if not procutil.port_free(host, port):
        print(f"[云海] 端口 {port} 已被占用。换端口：python run.py --port 3201")
        print("[云海] 或结束旧实例：python run.py --kill")
        sys.exit(1)

    print("=" * 62)
    print("  云海")
    print(f"  首页（画布管理）: http://{host}:{port}/")
    print(f"  分镜台:           http://{host}:{port}/h3/<canvasId>")
    print("  生成链路:         不含（本版本只有画布与画布管理）")
    describe_data_location()
    if host not in config.LOOPBACK_HOSTS:
        print("  警告：HOST 不是回环地址，服务将暴露到网络。")
        print("        请确认「设置 → 常规 → 访问鉴权」已设好账号密码并打开；")
        print("        Host 白名单已随这次的监听地址一起放行。")
    print("=" * 62)

    if os.getenv("SIMPLE_OPEN_BROWSER", "1") == "1" and sysenv.has_display():
        # 监听 0.0.0.0 / :: 时浏览器要连回环地址，不能直接开 0.0.0.0
        open_host = "127.0.0.1" if net_config.is_wildcard(host) else host
        try:
            webbrowser.open(f"http://{open_host}:{port}/canvas-list.html")
        except (OSError, webbrowser.Error):
            print("[云海] 打开浏览器失败，请手动访问上面的地址。")
    # 自己拿 loop 再起 uvicorn：uvicorn.run() 内部自建 loop，装不上异常过滤，
    # 视频每次 seek 都会刷一条 WinError 10054（见文件头的说明）。
    try:
        asyncio.run(serve_forever(host, port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
