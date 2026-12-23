"""下载扫描用到的工具到项目内的 tools/ 目录：python -m src.util.install [--quiet] [工具名 ...]

可重复执行，已下载的跳过；要升级某个工具，删掉 tools/<工具名> 后重新执行。
uv、Python 由 run.sh 下载；Semgrep 是 Python 依赖，由 uv sync 装进 .venv。
"""
from __future__ import annotations

import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

from .settings import TOOLS_DIR, use_tools

ARCH = {"x86_64": "x64", "amd64": "x64", "aarch64": "aarch64", "arm64": "aarch64"}.get(platform.machine().lower(), "")
TRIPLE = {"x64": "x86_64", "aarch64": "aarch64"}.get(ARCH, "")

JDK_URL = f"https://api.adoptium.net/v3/binary/latest/17/ga/linux/{ARCH}/jdk/hotspot/normal/eclipse"
MAVEN_VERSION = "3.9.11"
PMD_VERSION = "7.30.0"
SPOTBUGS_VERSION = "4.10.5"
INFER_VERSION = "1.3.0"
CODEX_VERSION = "0.179.0"
OPENCODE_VERSION = "2.6.7"

# 工具名 → (可执行文件, 下载地址；为空表示当前平台没有发布包)
TOOLS: dict[str, tuple[str, str]] = {
    "jdk": ("java", JDK_URL),
    "maven": ("mvn", f"https://archive.apache.org/dist/maven/maven-3/{MAVEN_VERSION}/binaries/"
                     f"apache-maven-{MAVEN_VERSION}-bin.tar.gz"),
    "pmd": ("pmd", f"https://github.com/pmd/pmd/releases/download/pmd_releases%2F{PMD_VERSION}/"
                   f"pmd-dist-{PMD_VERSION}-bin.zip"),
    "spotbugs": ("spotbugs", f"https://github.com/spotbugs/spotbugs/releases/download/{SPOTBUGS_VERSION}/"
                             f"spotbugs-{SPOTBUGS_VERSION}.tgz"),
    "infer": ("infer", f"https://github.com/facebook/infer/releases/download/v{INFER_VERSION}/"
                       f"infer-linux-x86_64-v{INFER_VERSION}.tar.xz" if ARCH == "x64" else ""),
    "codex": ("codex", f"https://github.com/openai/codex/releases/download/rust-v{CODEX_VERSION}/"
                       f"codex-{TRIPLE}-unknown-linux-musl.tar.gz" if TRIPLE else ""),
    "opencode": ("opencode", f"https://github.com/anomalyco/opencode/releases/download/v{OPENCODE_VERSION}/"
                             f"opencode-linux-{'x64' if ARCH == 'x64' else 'arm64'}.tar.gz" if ARCH else ""),
}
VERSION_ARGS = {"jdk": ["-version"], "spotbugs": ["-textui", "-version"]}


def download(url: str, dest: Path) -> None:
    part = dest.with_suffix(dest.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "code-inspector-installer"})
    with urllib.request.urlopen(request, timeout=60) as response, part.open("wb") as out:
        shutil.copyfileobj(response, out, length=1 << 20)
    part.rename(dest)


def extract(archive: Path, target: Path) -> None:
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(target)
            # zipfile 不保留可执行权限
            for info in zf.infolist():
                if info.external_attr >> 16 & 0o111:
                    (target / info.filename).chmod(0o755)
    else:
        with tarfile.open(archive) as tf:
            tf.extractall(target, filter="tar")


def install(name: str) -> str:
    exe, url = TOOLS[name]
    home = TOOLS_DIR / name
    if (home / "bin" / exe).exists():
        return "已存在"
    if platform.system() != "Linux" or not url:
        return f"跳过：没有 {platform.system()} {platform.machine()} 的发布包"
    staging = TOOLS_DIR / f".{name}.tmp"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    archive = staging / url.rsplit("/", 1)[-1].replace("%2F", "-")
    if name == "jdk":
        archive = staging / "jdk.tar.gz"
    print(f"下载 {name}：{url}", flush=True)
    download(url, archive)
    unpacked = staging / "unpacked"
    extract(archive, unpacked)
    entries = list(unpacked.iterdir())
    shutil.rmtree(home, ignore_errors=True)
    if len(entries) == 1 and entries[0].is_dir():
        entries[0].rename(home)                       # 发布包里是一个顶层目录：整体作为 tools/<name>
    else:
        (home / "bin").mkdir(parents=True)            # 发布包里只有可执行文件（codex、opencode）
        binary = next(p for p in entries if p.name.startswith(exe))
        binary.rename(home / "bin" / exe)
    (home / "bin" / exe).chmod(0o755)
    shutil.rmtree(staging, ignore_errors=True)
    return "已安装"


def version(name: str) -> str:
    exe = TOOLS_DIR / name / "bin" / TOOLS[name][0]
    if not exe.exists():
        return "-"
    proc = subprocess.run([str(exe), *VERSION_ARGS.get(name, ["--version"])], capture_output=True, text=True,
                          timeout=120)
    lines = [line.strip() for line in (proc.stdout + proc.stderr).splitlines()]
    return next((line for line in lines if re.search(r"\d+\.\d+", line)), "-")


def main(args: list[str]) -> int:
    """--quiet：只输出新安装或失败的工具，不列版本（run.sh 每次启动时调用）。"""
    quiet = "--quiet" in args
    names = [a for a in args if a != "--quiet"]
    TOOLS_DIR.mkdir(exist_ok=True)
    unknown = [n for n in names if n not in TOOLS]
    if unknown:
        print(f"未知工具：{', '.join(unknown)}；可选：{', '.join(TOOLS)}", file=sys.stderr)
        return 2
    failed = False
    for name in names or TOOLS:
        try:
            result = install(name)
        except Exception as exc:   # 一个工具失败不影响其它工具
            result, failed = f"失败：{type(exc).__name__}: {exc}", True
        if not (quiet and result == "已存在"):
            print(f"{name:<9} {result}", flush=True)
    if quiet:
        return 1 if failed else 0
    use_tools()
    print("\n版本：")
    for name in names or TOOLS:
        print(f"  {name:<9} {version(name)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
