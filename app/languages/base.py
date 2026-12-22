"""语言适配：把源文件切成适合一次 LLM 调用的片段，并定位某一行所在的方法。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass
class Unit:
    name: str
    start_line: int
    end_line: int
    code: str


class Slicer(ABC):
    language: str
    extensions: tuple[str, ...]

    @abstractmethod
    def split(self, path: str, text: str) -> list[Unit]:
        """切分一个源文件。"""

    def enclosing_method(self, text: str, line: int) -> str:
        """返回某一行所在的方法名，找不到时返回空字符串。用于去重指纹，让 L1 与 L2 的结果能合并。"""
        return ""


_REGISTRY: list[Slicer] = []


def register(cls: type[Slicer]) -> type[Slicer]:
    _REGISTRY.append(cls())
    return cls


def for_file(path: str) -> Slicer | None:
    suffix = PurePosixPath(path).suffix
    return next((s for s in _REGISTRY if suffix in s.extensions), None)


def numbered(code: str, start_line: int) -> str:
    return "\n".join(f"{start_line + i:>5} | {line}" for i, line in enumerate(code.splitlines()))
