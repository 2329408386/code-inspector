"""归一去重：计算指纹，同一指纹的结果合并为一个问题。

指纹 = 主题 + 问题类别 + 文件 + 所在方法 + 主题指定的 attrs 字段，不含行号，代码上下移动时保持稳定。
所在方法由语言切片器按行号定位，不依赖模型输出，L1 和 L2 的结果因此能合并。
"""
from __future__ import annotations

import hashlib

from .. import languages
from ..domain.finding import Candidate, Issue
from ..domain.topic import Topic
from .context import Context, Stage, StageSkipped


def fingerprint(candidate: Candidate, keys: list[str]) -> str:
    parts = [candidate.topic, candidate.category, candidate.file, candidate.method or f"L{candidate.line}",
             *(str(candidate.attrs.get(k, "")) for k in keys)]
    return hashlib.sha1("\x1f".join(parts).encode()).hexdigest()[:16]


def merge(candidates: list[Candidate], topics: dict[str, Topic]) -> list[Issue]:
    groups: dict[str, list[Candidate]] = {}
    for c in candidates:
        topic = topics.get(c.topic)
        c.fingerprint = fingerprint(c, topic.fingerprint_keys if topic else [])
        groups.setdefault(c.fingerprint, []).append(c)
    issues = []
    for fp, group in groups.items():
        # 优先用 L2 的描述，通常比工具输出更易读
        main = next((c for c in group if c.layer == "l2"), group[0])
        attrs: dict = {}
        for c in group:
            attrs |= c.attrs
        issues.append(Issue(
            fingerprint=fp, topic=main.topic, category=main.category, file=main.file, line=main.line,
            method=main.method, title=main.title, reason=main.reason, attrs=attrs,
            rule_ids=sorted({c.rule_id for c in group}), sources=sorted({f"{c.layer}:{c.source}" for c in group}),
        ))
    return sorted(issues, key=lambda i: (i.file, i.line))


class DedupStage(Stage):
    name = "dedup"
    title = "归一去重"

    def run(self, ctx: Context) -> str:
        if not ctx.candidates:
            raise StageSkipped("没有候选问题")
        texts: dict[str, str] = {}
        for c in ctx.candidates:
            slicer = languages.for_file(c.file)
            if slicer and ctx.workdir and (ctx.workdir / c.file).exists():
                if c.file not in texts:
                    texts[c.file] = ctx.read(c.file)
                c.method = slicer.enclosing_method(texts[c.file], c.line) or c.method
        ctx.issues = merge(ctx.candidates, ctx.config.topics)
        message = f"{len(ctx.candidates)} 条候选合并为 {len(ctx.issues)} 个问题"
        if ctx.task.kind != "incremental":
            return message
        baseline = ctx.baseline()
        if baseline is None:
            return message + "；没有可对比的全量扫描，全部按新增处理"
        for issue in ctx.issues:
            issue.existing = issue.fingerprint in baseline
        existing = sum(i.existing for i in ctx.issues)
        return message + f"；其中 {existing} 个为存量（上次全量已报出），不再提示"
