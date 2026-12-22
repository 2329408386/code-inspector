"""L1 工具适配器接口。新增工具：在 tools/ 下加一个文件，实现下面两个方法，用 @register 注册。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from ..domain.topic import L1Rule


@dataclass
class ToolResult:
    rule_id: str                   # 对应的 L1Rule.id
    file: str                      # 相对代码仓根目录的路径
    line: int
    message: str


class ToolAdapter(ABC):
    name: str
    needs_build: bool = False      # 是否需要整仓构建后才能运行

    @abstractmethod
    def unavailable_reason(self) -> str | None:
        """工具不可用时返回原因（如未安装），可用时返回 None。"""

    @abstractmethod
    def run(self, workdir: Path, files: list[str], rules: list[L1Rule], out_dir: Path) -> list[ToolResult]:
        """对 files 执行 rules，返回结果。out_dir 用于存放中间文件。"""


REGISTRY: dict[str, ToolAdapter] = {}


def register(cls: type[ToolAdapter]) -> type[ToolAdapter]:
    adapter = cls()
    REGISTRY[adapter.name] = adapter
    return cls
