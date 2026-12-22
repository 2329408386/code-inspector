#!/usr/bin/env bash
# 安装 L1 扫描工具到 .tools/（run.sh 会把各工具的 bin 目录加入 PATH）。可重复执行，已安装的会跳过。
#   JDK 17 + Maven：系统包（apt），SpotBugs / PMD / Infer 运行和构建 Java 项目需要
#   Semgrep：装进 .venv
#   PMD、SpotBugs、Infer：GitHub 发布包
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$PWD"
TOOLS="$ROOT/.tools"
PMD_VERSION="${PMD_VERSION:-7.30.0}"
SPOTBUGS_VERSION="${SPOTBUGS_VERSION:-4.10.5}"
INFER_VERSION="${INFER_VERSION:-1.3.0}"
mkdir -p "$TOOLS"

step() { printf '\n==> %s\n' "$*"; }

download() {  # url dest
  curl -fsSL --retry 3 --connect-timeout 20 -o "$2.part" "$1" && mv "$2.part" "$2"
}

if ! command -v java >/dev/null 2>&1 || ! command -v mvn >/dev/null 2>&1; then
  step "安装 JDK 17 与 Maven（apt）"
  if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q openjdk-17-jdk-headless maven
  else
    echo "没有 apt-get，请手动安装 JDK 17 与 Maven" >&2
    exit 1
  fi
fi

if [ ! -x .venv/bin/pip ]; then
  echo "请先运行 ./run.sh 创建虚拟环境" >&2
  exit 1
fi
if [ ! -x .venv/bin/semgrep ]; then
  step "安装 Semgrep"
  .venv/bin/pip install -q "semgrep>=1.80"
fi

if [ ! -x "$TOOLS/pmd/bin/pmd" ]; then
  step "安装 PMD $PMD_VERSION"
  download "https://github.com/pmd/pmd/releases/download/pmd_releases%2F$PMD_VERSION/pmd-dist-$PMD_VERSION-bin.zip" "$TOOLS/pmd.zip"
  rm -rf "$TOOLS/pmd" "$TOOLS/pmd-bin-$PMD_VERSION"
  (cd "$TOOLS" && unzip -q pmd.zip && mv "pmd-bin-$PMD_VERSION" pmd && rm pmd.zip)
fi

if [ ! -x "$TOOLS/spotbugs/bin/spotbugs" ]; then
  step "安装 SpotBugs $SPOTBUGS_VERSION"
  download "https://github.com/spotbugs/spotbugs/releases/download/$SPOTBUGS_VERSION/spotbugs-$SPOTBUGS_VERSION.tgz" "$TOOLS/spotbugs.tgz"
  rm -rf "$TOOLS/spotbugs" "$TOOLS/spotbugs-$SPOTBUGS_VERSION"
  (cd "$TOOLS" && tar xzf spotbugs.tgz && mv "spotbugs-$SPOTBUGS_VERSION" spotbugs && rm spotbugs.tgz)
  chmod +x "$TOOLS/spotbugs/bin/spotbugs"
fi

if [ ! -x "$TOOLS/infer/bin/infer" ]; then
  step "安装 Infer $INFER_VERSION（约 260MB）"
  download "https://github.com/facebook/infer/releases/download/v$INFER_VERSION/infer-linux-x86_64-v$INFER_VERSION.tar.xz" "$TOOLS/infer.tar.xz"
  rm -rf "$TOOLS/infer" "$TOOLS/infer-linux-x86_64-v$INFER_VERSION"
  (cd "$TOOLS" && tar xJf infer.tar.xz && mv "infer-linux-x86_64-v$INFER_VERSION" infer && rm infer.tar.xz)
fi

step "版本"
java -version 2>&1 | head -1
mvn -v 2>&1 | head -1
.venv/bin/semgrep --version
"$TOOLS/pmd/bin/pmd" --version 2>&1 | head -1
"$TOOLS/spotbugs/bin/spotbugs" -textui -version 2>&1 | tail -1
"$TOOLS/infer/bin/infer" --version 2>&1 | head -1
