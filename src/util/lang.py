"""语言支持：定位某一行所在的方法（去重指纹用）、列出文件声明的类型名（增量扫描找调用方）。

新增语言：实现一个 Language 子类并用 @register 注册。

Java 用轻量的括号扫描识别类型与方法（先把注释、字符串替换成空白），不依赖编译。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath


class Language:
    language: str
    extensions: tuple[str, ...]

    def enclosing_method(self, text: str, line: int) -> str:
        """返回某一行所在的方法名，找不到时返回空字符串。用于去重指纹，让 L1 与 L2 的结果能合并。"""
        return ""

    def declared_types(self, text: str) -> set[str]:
        """文件中声明的类型名，增量扫描时用于查找调用方。"""
        return set()


_REGISTRY: list[Language] = []


def register(cls: type[Language]) -> type[Language]:
    _REGISTRY.append(cls())
    return cls


def for_file(path: str) -> Language | None:
    suffix = PurePosixPath(path).suffix
    return next((s for s in _REGISTRY if suffix in s.extensions), None)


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
class JavaLanguage(Language):
    language = "java"
    extensions = (".java",)

    def enclosing_method(self, text: str, line: int) -> str:
        return _innermost_method(parse(text), line)

    def declared_types(self, text: str) -> set[str]:
        return {m.name for m in _walk(parse(text)) if m.kind == "type"}
