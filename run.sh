#!/usr/bin/env bash
# code-inspector 启动脚本。所有依赖都放在项目目录内，整个目录可以拷到任何位置直接运行。
#
#   ./run.sh           下载缺少的依赖（首次较慢），然后启动服务；首次启动会生成 config/config.json
#   ./run.sh setup     只下载依赖：tools/ 下的 uv、Python、JDK、Maven、PMD、SpotBugs、Infer
#   ./run.sh test ...  运行测试，参数传给 pytest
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
case "${1:-start}" in
  setup) exec "$UV" run python -m src.util.install ;;
  start | test) "$UV" run python -m src.util.install --quiet \
    || echo "部分工具下载失败，对应的 L1 工具会被跳过；可稍后执行 ./run.sh setup 重试" >&2 ;;
  *) echo "用法：./run.sh [start|setup|test]" >&2; exit 2 ;;
esac

if [ "${1:-start}" = test ]; then
  shift
  exec "$UV" run pytest "$@"
fi
exec "$UV" run main.py
