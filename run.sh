#!/usr/bin/env bash
# code-inspector 启动脚本。所有依赖都放在项目目录内，整个目录可以拷到任何位置直接运行。
#
#   ./run.sh           后台启动服务（nohup + 新会话，关掉终端也照常运行），日志 logs/service.out
#   ./run.sh stop      停止后台服务；./run.sh restart 重启；./run.sh status 查看是否在运行
#   ./run.sh run       前台运行（调试用）：下载缺少的依赖（首次较慢）后启动；首次启动会生成 config/config.json
#   ./run.sh setup     只下载依赖：tools/ 下的 uv、Python、JDK、Maven、PMD、SpotBugs
#   ./run.sh test ...  运行测试，参数传给 pytest
#   ./run.sh lint      检查 Python 代码格式（ruff，规则见 pyproject.toml）
#
# 系统只需要 bash、curl、tar、git；L2 / L3 的 Agent 用系统安装的 codex（或 opencode）。
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$PWD"
UV_VERSION=0.14.0

export UV_PYTHON_INSTALL_DIR="$ROOT/tools/python"
export UV_CACHE_DIR="$ROOT/tools/uv-cache"
export UV_PYTHON_PREFERENCE=only-managed
UV="$ROOT/tools/uv/uv"
PID_FILE="$ROOT/logs/service.pid"
LOG_FILE="$ROOT/logs/service.out"

running() { [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; }

stop() {
  if ! running; then echo "服务未在运行"; rm -f "$PID_FILE"; return 0; fi
  local pid; pid="$(cat "$PID_FILE")"
  kill -- "-$pid" 2>/dev/null || kill "$pid"          # 整个进程组：run.sh → uv → python
  for _ in $(seq 30); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  if kill -0 "$pid" 2>/dev/null; then kill -9 -- "-$pid" 2>/dev/null || kill -9 "$pid"; fi
  rm -f "$PID_FILE"
  echo "已停止（PID $pid）"
}

start() {
  if running; then echo "服务已在运行（PID $(cat "$PID_FILE")），日志：$LOG_FILE"; return 0; fi
  mkdir -p "$ROOT/logs"
  # setsid：新会话、脱离终端；nohup：忽略挂断信号。关掉终端或 ssh 断开后服务照常运行
  setsid nohup "$ROOT/run.sh" run >> "$LOG_FILE" 2>&1 < /dev/null &
  echo $! > "$PID_FILE"
  sleep 3
  if running; then
    echo "已在后台启动（PID $(cat "$PID_FILE")），日志：$LOG_FILE"
  else
    echo "启动失败，最近的日志：" >&2; tail -20 "$LOG_FILE" >&2; rm -f "$PID_FILE"; exit 1
  fi
}

case "${1:-start}" in
  start) start; exit 0 ;;
  stop) stop; exit 0 ;;
  restart) stop; start; exit 0 ;;
  status) if running; then echo "运行中（PID $(cat "$PID_FILE")），日志：$LOG_FILE"; else echo "未运行"; exit 1; fi; exit 0 ;;
  run | setup | test | lint) ;;
  *) echo "用法：./run.sh [start|stop|restart|status|run|setup|test|lint]" >&2; exit 2 ;;
esac

if [ ! -x "$UV" ]; then
  case "$(uname -m)" in
    x86_64 | amd64) arch=x86_64 ;;
    aarch64 | arm64) arch=aarch64 ;;
    *) echo "不支持的 CPU 架构：$(uname -m)" >&2; exit 1 ;;
  esac
  echo "下载 uv $UV_VERSION"
  mkdir -p "$ROOT/tools/uv"
  curl -fsSL --retry 3 "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$arch-unknown-linux-gnu.tar.gz" \
    | tar xz -C "$ROOT/tools/uv" --strip-components=1
fi

# 安装 Python 与依赖到 .venv（目录移动过时会自动重建），再下载缺少的扫描工具
"$UV" sync --quiet
case "$1" in
  lint) exec "$UV" run ruff check . ;;
  setup) exec "$UV" run python -m src.util.install ;;
  *) "$UV" run python -m src.util.install --quiet \
    || echo "部分工具下载失败，对应的 L1 工具会被跳过；可稍后执行 ./run.sh setup 重试" >&2 ;;
esac

if [ "$1" = test ]; then
  shift
  exec "$UV" run pytest "$@"
fi
exec "$UV" run main.py
