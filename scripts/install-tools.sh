#!/usr/bin/env bash
# 安装 L1 扫描工具。目前只有 Semgrep 有适配器；SpotBugs、Infer、PMD 的适配器实现后再补安装步骤。
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/pip ]; then
  echo "请先运行 ./run.sh 创建虚拟环境" >&2
  exit 1
fi

.venv/bin/pip install "semgrep>=1.80"
echo "semgrep 已安装到 .venv/bin/semgrep；运行服务时 .venv/bin 需在 PATH 中（run.sh 已处理）"
