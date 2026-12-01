# -*- coding: utf-8 -*-
"""把「云海画布」装进 WorkBuddy 的自定义连接器（MCP stdio）。

为什么要这个脚本而不是让用户手填：`mcp.json` 里要写**本机真实路径**（仓库位置 +
解释器位置），不同人装在不同盘符，抄模板必然抄错。这个脚本读当前仓库位置生成配置，
合并进 `~/.workbuddy/mcp.json`，别动其它连接器。

用法：
    python scripts/install_workbuddy_connector.py            # 写入并打印下一步
    python scripts/install_workbuddy_connector.py --print    # 只打印，不写文件
    python scripts/install_workbuddy_connector.py --target D:/x/mcp.json

装完还要在 WorkBuddy 里点一次「信任」：连接器管理页右上角「自定义连接器」→ 该条
→ Trust。这是 WorkBuddy 的安全闸，脚本不替用户点。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "connectors" / "workbuddy" / "mcp.json"
SERVER_KEY = "listening-canvas"


def python_exe() -> str:
    """优先用仓库自带 venv（依赖齐全），否则退回当前解释器。"""
    for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
        candidate = ROOT / rel
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _port() -> str:
    """服务端口跟着 SIMPLE_PORT 走。

    模板里原来直接写 `http://127.0.0.1:3200`：改过端口的用户装完连接器，桥永远
    连 3200，界面上只看到「连接失败」，看不出是端口。先看环境变量，再看仓库
    `.env`（不 import app.config：这个脚本要能在没装依赖的机器上单独跑）。
    """
    value = (os.getenv("SIMPLE_PORT") or "").strip()
    if value:
        return value
    env_file = ROOT / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("SIMPLE_PORT") and "=" in line:
                parsed = line.split("=", 1)[1].strip().strip("'\"")
                if parsed:
                    return parsed
    return "3200"


def entry() -> dict:
    """按模板生成真实条目：替换解释器、仓库路径、服务端口三个占位符。"""
    raw = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    server = raw["mcpServers"][SERVER_KEY]
    server["command"] = python_exe()
    server["args"] = [str(arg).replace("__CANVAS_ROOT__", ROOT.as_posix())
                      for arg in server["args"]]
    port = _port()
    server["env"] = {key: (value.replace("__PORT__", port) if isinstance(value, str) else value)
                     for key, value in (server.get("env") or {}).items()}
    return {SERVER_KEY: server}


def target_file(explicit: str) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    return Path(os.getenv("WORKBUDDY_HOME") or (Path.home() / ".workbuddy")) / "mcp.json"


def merge(path: Path) -> tuple[dict, str]:
    """读旧配置 → 只替换自己这一条 → 备份后原子写回。"""
    current: dict = {"mcpServers": {}}
    if path.is_file():
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise SystemExit(f"{path} 不是合法 JSON，先手工修好再来（未改动）：{exc}")
    if not isinstance(current.get("mcpServers"), dict):
        current["mcpServers"] = {}
    before = json.dumps(current, ensure_ascii=False, sort_keys=True)
    current["mcpServers"].update(entry())
    after = json.dumps(current, ensure_ascii=False, sort_keys=True)
    backup = ""
    if path.is_file() and before != after:
        backup = f"{path}.bak-{time.strftime('%Y%m%d%H%M%S')}"
        shutil.copy2(path, backup)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return current, backup


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="安装/更新云海画布 WorkBuddy 连接器")
    parser.add_argument("--print", action="store_true", help="只打印配置，不写文件")
    parser.add_argument("--target", default="", help="mcp.json 路径（默认 ~/.workbuddy/mcp.json）")
    args = parser.parse_args(argv)

    config = {"mcpServers": entry()}
    if args.print:
        print(json.dumps(config, ensure_ascii=False, indent=2))
        return 0

    path = target_file(args.target)
    try:
        merged, backup = merge(path)
    except OSError as exc:
        print(f"写不进 {path}：{exc}", file=sys.stderr)
        return 1
    print(f"已写入：{path}")
    if backup:
        print(f"原文件备份：{backup}")
    print(json.dumps({"mcpServers": {SERVER_KEY: merged["mcpServers"][SERVER_KEY]}},
                     ensure_ascii=False, indent=2))
    print("\n下一步：")
    print("  1. 重启 WorkBuddy（或重连连接器），连接器管理页右上角「自定义连接器」找到 "
          f"{SERVER_KEY}，点「信任」。")
    print("  2. 启动画布服务：python run.py，并在浏览器打开 /h3（页面会自动接上实时桥）。")
    print("  3. 在 WorkBuddy 里说：「看一下我现在的画布」——它会先调 canvas_state。")
    print("\n自检（不经过 WorkBuddy）：python scripts/live_tools.py status")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
