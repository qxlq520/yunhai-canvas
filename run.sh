#!/usr/bin/env bash
# Linux / macOS 启动入口。真正的逻辑在 run.py（三平台共用）。
#
#   ./run.sh                 启动
#   ./run.sh --install       建 .venv 并安装依赖
#   ./run.sh --port 3201     换端口
#   ./run.sh --kill          结束占用端口的旧实例
#
# 解释器优先级：SIMPLE_PYTHON → .venv → python3 → python
set -euo pipefail
cd "$(dirname "$0")"

PY="${SIMPLE_PYTHON:-}"
if [ -z "$PY" ] && [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
fi
if [ -z "$PY" ] && command -v python3 >/dev/null 2>&1; then
  PY="python3"
fi
if [ -z "$PY" ] && command -v python >/dev/null 2>&1; then
  PY="python"
fi
if [ -z "$PY" ]; then
  echo "[云海] 没找到 Python 3.10+。装好后重试，或用 SIMPLE_PYTHON 指定解释器。" >&2
  exit 1
fi

exec "$PY" run.py "$@"
