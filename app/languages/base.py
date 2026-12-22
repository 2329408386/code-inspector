"""语言适配：把源文件切成适合一次 LLM 调用的片段，并定位某一行所在的方法。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass
class Unit:
    name: str          # 如 OrderService、OrderService#2
    start_line: int
    end_line: int
    code: str          # 带真实行号的代码；不连续的行之间用 “...” 分隔


class Slicer(ABC):
    language: str
    extensions: tuple[str, ...]

    @abstractmethod
    def split(self, path: str, text: str) -> list[Unit]:
        """切分一个源文件。"""

    def enclosing_method(self, text: str, line: int) -> str:
        """返回某一行所在的方法名，找不到时返回空字符串。用于去重指纹，让 L1 与 L2 的结果能合并。"""
        return ""

    def referenced_names(self, text: str) -> set[str]:
        """文件中声明的类型名，增量扫描时用于查找调用方。"""
        return set()


_REGISTRY: list[Slicer] = []


def register(cls: type[Slicer]) -> type[Slicer]:
    _REGISTRY.append(cls())
    return cls


def for_file(path: str) -> Slicer | None:
    suffix = PurePosixPath(path).suffix
    return next((s for s in _REGISTRY if suffix in s.extensions), None)


def numbered(lines: list[str], ranges: list[tuple[int, int]]) -> str:
    """按行号区间（1 起、闭区间）输出带行号的代码，区间之间不连续时插入 “...”。"""
    out: list[str] = []
    last = 0
    for start, end in sorted(ranges):
        start = max(start, last + 1)
        if start > end:
            continue
        if last and start > last + 1:
            out.append("  ... |")
        out += [f"{n:>5} | {lines[n - 1]}" for n in range(start, min(end, len(lines)) + 1)]
        last = end
    return "\n".join(out)
