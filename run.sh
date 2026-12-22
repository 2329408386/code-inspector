#!/usr/bin/env bash
# 启动 code-inspector。端口默认 8090（PORT=... 可改）。
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv .venv && uv pip install -p .venv/bin/python -r requirements-dev.txt
  else
    python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
  fi
fi
# L1 工具：semgrep 装在 .venv，PMD / SpotBugs / Infer 装在 .tools（scripts/install-tools.sh）
for bin in "$PWD"/.tools/*/bin; do [ -d "$bin" ] && PATH="$bin:$PATH"; done
export PATH="$PWD/.venv/bin:$PATH"
PORT="${PORT:-8090}"
HOST="${HOST:-0.0.0.0}"
exec .venv/bin/python -m uvicorn app.main:app --host "$HOST" --port "$PORT" "$@"
