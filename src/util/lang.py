"""语言切片：把源文件切成适合一次 LLM 调用的片段，定位某一行所在的方法，列出文件声明的类型名。

新增语言：实现一个 Slicer 子类并用 @register 注册。

Java 用轻量的括号扫描识别类型与方法（先把注释、字符串替换成空白），不依赖编译：
- 一个顶层类型一个切片，带上 package / import。
- 类型超过阈值时按方法拆分，每片都附上类的“骨架”（类声明、字段、初始化块）。
- 单个方法仍超过阈值时按行数分段。
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath

MAX_LINES = 600
MAX_IMPORT_LINES = 80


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


# ---------------------------------------------------------------- Java

_TYPE = re.compile(r"\b(class|interface|enum|record)\s+([A-Za-z_$][\w$]*)")
_METHOD = re.compile(r"([A-Za-z_$][\w$]*)\s*\([^()]*(?:\([^()]*\)[^()]*)*\)\s*(?:throws\s+[\w$.,\s<>]+)?$")
_KEYWORDS = {"if", "for", "while", "switch", "catch", "synchronized", "try", "do", "else", "return", "new",
             "throw", "finally", "static", "assert"}


@dataclass
class Member:
    kind: str                      # type / method / block
    name: str
    start: int
    end: int = 0
    children: list[Member] = field(default_factory=list)


def sanitize(text: str) -> str:
    """把注释、字符串、字符字面量替换为空格，保留换行，方便按括号扫描。"""
    out = list(text)
    i, n = 0, len(text)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif text.startswith('"""', i):
            j = text.find('"""', i + 3)
            j = n if j < 0 else j + 3
            blank(i, j)
            i = j
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            blank(i, j + 1)
            i = j + 1
        else:
            i += 1
    return "".join(out)


@lru_cache(maxsize=32)
def parse(text: str) -> list[Member]:
    """返回顶层类型列表，每个类型带方法、嵌套类型、初始化块等成员（行号 1 起）。"""
    clean = sanitize(text)
    roots: list[Member] = []
    stack: list[Member | None] = []        # 每个 '{' 对应一项；None 表示普通代码块
    line = 1
    boundary = 0                           # 上一个 ; { } 之后的位置，用于取声明头
    for i, c in enumerate(clean):
        if c == "\n":
            line += 1
        elif c == "{":
            header = clean[boundary:i]
            stripped = header.strip()
            start = line - clean[boundary + len(header) - len(header.lstrip()):i].count("\n")
            member = _classify(stripped, start, stack)
            if member is not None:
                parent = next((m for m in reversed(stack) if m is not None), None)
                (parent.children if parent else roots).append(member)
            stack.append(member)
            boundary = i + 1
        elif c == "}":
            if stack:
                member = stack.pop()
                if member is not None:
                    member.end = line
            boundary = i + 1
        elif c == ";":
            boundary = i + 1
    for member in _walk(roots):
        if not member.end:
            member.end = line
    return roots


def _classify(header: str, start: int, stack: list[Member | None]) -> Member | None:
    container = stack[-1] if stack else None
    in_type_body = not stack or (container is not None and container.kind == "type")
    if not in_type_body:
        # 方法体内的匿名类、局部类不单独成员化，归属外层方法
        return None
    header = re.sub(r"@[\w$.]+(\s*\([^)]*\))?", " ", header).strip()   # 去掉注解
    if match := _TYPE.search(header):
        return Member("type", match.group(2), start)
    if not stack:
        return None
    if "=" in header or re.search(r"\bnew\s", header):
        return Member("block", "", start)  # 字段初始化中的匿名类、lambda、数组
    if match := _METHOD.search(header):
        if match.group(1) not in _KEYWORDS:
            return Member("method", match.group(1), start)
    if header in ("", "static"):
        return Member("block", "static" if header else "init", start)
    return Member("block", "", start)      # 枚举常量体、数组初始化等


def _walk(members: list[Member]):
    for m in members:
        yield m
        yield from _walk(m.children)


def _innermost_method(members: list[Member], line: int, owner: str = "") -> str:
    for m in members:
        if m.start <= line <= m.end:
            if m.kind == "method":
                # 方法内的匿名类、lambda 归属外层方法
                return f"{owner}.{m.name}" if owner else m.name
            if m.kind == "type":
                return _innermost_method(m.children, line, m.name)
    return ""


@register
class JavaSlicer(Slicer):
    language = "java"
    extensions = (".java",)

    def split(self, path: str, text: str) -> list[Unit]:
        lines = text.splitlines()
        if not lines:
            return []
        types = parse(text)
        if not types:
            return [Unit(PurePosixPath(path).stem, 1, len(lines), numbered(lines, [(1, len(lines))]))]
        prelude_end = min(types[0].start - 1, MAX_IMPORT_LINES)
        prelude = [(1, prelude_end)] if prelude_end >= 1 else []
        units: list[Unit] = []
        for t in types:
            if t.end - t.start + 1 <= MAX_LINES:
                units.append(Unit(t.name, t.start, t.end, numbered(lines, prelude + [(t.start, t.end)])))
                continue
            units += self._split_type(t, lines, prelude)
        return units

    def _split_type(self, t: Member, lines: list[str], prelude: list[tuple[int, int]]) -> list[Unit]:
        """大类型：骨架（类声明、字段、初始化块）+ 若干方法为一片。"""
        pieces = [m for m in t.children if m.kind in ("method", "type")]
        covered = {n for m in pieces for n in range(m.start, m.end + 1)}
        skeleton = _ranges([n for n in range(t.start, t.end + 1) if n not in covered])
        budget = max(MAX_LINES - sum(b - a + 1 for a, b in skeleton), MAX_LINES // 3)

        groups: list[list[tuple[int, int]]] = [[]]
        used = 0
        for m in pieces:
            chunks = [(a, min(a + budget - 1, m.end)) for a in range(m.start, m.end + 1, budget)]
            for chunk in chunks:
                chunk_size = chunk[1] - chunk[0] + 1
                if used and used + chunk_size > budget:
                    groups.append([])
                    used = 0
                groups[-1].append(chunk)
                used += chunk_size
        units = []
        for index, group in enumerate(g for g in groups if g):
            start, end = group[0][0], group[-1][1]
            units.append(Unit(f"{t.name}#{index + 1}", start, end, numbered(lines, prelude + skeleton + group)))
        return units

    def enclosing_method(self, text: str, line: int) -> str:
        return _innermost_method(parse(text), line)

    def referenced_names(self, text: str) -> set[str]:
        return {m.name for m in _walk(parse(text)) if m.kind == "type"}


def _ranges(numbers: list[int]) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    for n in numbers:
        if result and result[-1][1] == n - 1:
            result[-1] = (result[-1][0], n)
        else:
            result.append((n, n))
    return result
