"""Java 切片器。

当前按文件切分，超长文件按行数分段；按类、按方法切分（并在每段附上字段声明）待实现。
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from .base import Slicer, Unit, register

MAX_LINES = 600

_MODIFIERS = r"(?:(?:public|protected|private|static|final|synchronized|abstract|native|default|strictfp)\s+)*"
_METHOD = re.compile(r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*" + _MODIFIERS + r"(?:<[^>]+>\s+)?[\w$.<>\[\]?, ]+\s+(\w+)\s*\(")
_CONSTRUCTOR = re.compile(r"^\s*(?:public|protected|private)\s+(\w+)\s*\(")
_NOT_METHODS = {"if", "for", "while", "switch", "catch", "return", "new", "else", "try", "synchronized", "throw"}


@register
class JavaSlicer(Slicer):
    language = "java"
    extensions = (".java",)

    def split(self, path: str, text: str) -> list[Unit]:
        lines = text.splitlines()
        stem = PurePosixPath(path).stem
        if len(lines) <= MAX_LINES:
            return [Unit(stem, 1, max(len(lines), 1), text)]
        return [
            Unit(f"{stem}#{i // MAX_LINES + 1}", i + 1, min(i + MAX_LINES, len(lines)),
                 "\n".join(lines[i:i + MAX_LINES]))
            for i in range(0, len(lines), MAX_LINES)
        ]

    def enclosing_method(self, text: str, line: int) -> str:
        lines = text.splitlines()
        for i in range(min(line, len(lines)) - 1, -1, -1):
            source = lines[i]
            match = _METHOD.match(source) or _CONSTRUCTOR.match(source)
            if match and match.group(1) not in _NOT_METHODS and not source.rstrip().endswith(";"):
                return match.group(1)
        return ""
