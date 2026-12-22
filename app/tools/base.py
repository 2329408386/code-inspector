"""L1 工具适配器接口。新增工具：在 tools/ 下加一个文件，实现下面两个方法，用 @register 注册。"""
from __future__ import annotations

import shutil
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..domain.topic import L1Rule


@dataclass
class ToolResult:
    rule_id: str                   # 对应的 L1Rule.id
    file: str                      # 相对代码仓根目录的路径
    line: int
    message: str


@dataclass
class ToolJob:
    workdir: Path                  # 代码 worktree
    files: list[str]               # 要扫描的文件（相对路径）
    rules: list[L1Rule]
    out_dir: Path                  # 中间文件目录
    build_command: str = ""        # 代码仓的编译命令


class ToolAdapter(ABC):
    name: str
    command: str = ""
    needs_build: bool = False      # 需要编译产物（扫描前必须先构建）
    builds_itself: bool = False    # 自己接管构建（如 Infer），构建产物可供其它工具复用
    timeout: int = 3600

    def unavailable_reason(self, job: ToolJob) -> str | None:
        """工具不可用时返回原因（如未安装），可用时返回 None。"""
        if self.command and shutil.which(self.command) is None:
            return f"未安装 {self.command}"
        if (self.needs_build or self.builds_itself) and not job.build_command:
            return "代码仓未配置编译命令（build_command）"
        return None

    @abstractmethod
    def run(self, job: ToolJob) -> list[ToolResult]:
        """执行规则，返回结果。结果的 file 需是相对代码仓根目录的路径。"""

    def exec(self, command: list[str], cwd: Path, ok_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        proc = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=self.timeout)
        if proc.returncode not in ok_codes:
            raise RuntimeError(f"{self.name} 执行失败（退出码 {proc.returncode}）："
                               f"{(proc.stderr or proc.stdout).strip()[-2000:]}")
        return proc


class PathResolver:
    """把工具报告的路径（绝对路径、相对源码根目录的包路径等）还原为代码仓内的相对路径。"""

    def __init__(self, workdir: Path, files: list[str]):
        self.workdir = workdir.resolve()
        self.files = set(files)
        self.by_name: dict[str, list[str]] = {}
        for f in files:
            self.by_name.setdefault(PurePosixPath(f).name, []).append(f)

    def __call__(self, reported: str) -> str | None:
        path = reported.removeprefix("file://")
        if path.startswith("/"):
            try:
                path = Path(path).resolve().relative_to(self.workdir).as_posix()
            except ValueError:
                pass
        path = path.removeprefix("./")
        if path in self.files:
            return path
        matches = [f for f in self.by_name.get(PurePosixPath(path).name, []) if f.endswith("/" + path)]
        return matches[0] if len(matches) == 1 else None


REGISTRY: dict[str, ToolAdapter] = {}


def register(cls: type[ToolAdapter]) -> type[ToolAdapter]:
    adapter = cls()
    REGISTRY[adapter.name] = adapter
    return cls
