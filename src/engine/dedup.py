"""归一去重：计算指纹，同一指纹的结果合并为一个问题。

指纹 = 主题 + 问题类别 + 文件 + 所在方法 + 主题指定的 attrs 字段，不含行号，代码上下移动时保持稳定。
所在方法由语言切片器按行号定位，不依赖模型输出，L1 和 L2 的结果因此能合并。
同一代码仓中被人工驳回过的问题：驳回时那几行代码（快照）还在就不再报（不送 L3），代码改过就照常报出。
"""
from __future__ import annotations

import hashlib

from ..model.task import Candidate, Issue
from ..model.topic import Topic
from ..util.lang import for_file
from .context import Context, Stage, StageSkipped


def fingerprint(candidate: Candidate, keys: list[str]) -> str:
    parts = [candidate.topic, candidate.category, candidate.file, candidate.method or f"L{candidate.line}",
             *(str(candidate.attrs.get(k, "")) for k in keys)]
    return hashlib.sha1("\x1f".join(parts).encode()).hexdigest()[:16]


SNIPPET_RADIUS = 2             # 代码快照：问题所在行前后各取几行


def snippet(lines: list[str], line: int) -> str:
    """第 line 行（从 1 开始）前后各 SNIPPET_RADIUS 行去掉空白后的哈希：只改空格、缩进或整体挪动位置时不变。"""
    window = lines[max(0, line - 1 - SNIPPET_RADIUS):line + SNIPPET_RADIUS]
    return hashlib.sha1("\n".join("".join(text.split()) for text in window).encode()).hexdigest()[:16]


def snippets(text: str) -> set[str]:
    """文件中每一行的代码快照，用来查驳回时的快照还在不在（允许行号变化）。"""
    lines = text.splitlines()
    return {snippet(lines, n) for n in range(1, len(lines) + 1)}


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
            language = for_file(c.file)
            if language and ctx.workdir and (ctx.workdir / c.file).exists():
                if c.file not in texts:
                    texts[c.file] = ctx.read(c.file)
                c.method = language.enclosing_method(texts[c.file], c.line) or c.method
        ctx.issues = merge(ctx.candidates, ctx.config.topics)
        notes = [f"{len(ctx.candidates)} 条候选合并为 {len(ctx.issues)} 个问题"]
        if ctx.task.kind == "incremental":
            baseline = ctx.baseline()
            if baseline is None:
                notes.append("没有可对比的全量扫描，全部按新增处理")
            else:
                for issue in ctx.issues:
                    issue.existing = issue.fingerprint in baseline
                notes.append(f"其中 {sum(i.existing for i in ctx.issues)} 个为存量（上次全量已报出），不再提示")
        skipped, changed = self.mark_dismissed(ctx, texts)
        if skipped or changed:
            again = f"，{changed} 个曾被驳回但代码已改动，重新报出" if changed else ""
            notes.append(f"跳过已驳回 {skipped} 个{again}")
        return "；".join(notes)

    @staticmethod
    def mark_dismissed(ctx: Context, texts: dict[str, str]) -> tuple[int, int]:
        """标出同一代码仓中最近一次被人工驳回的问题：驳回时的代码快照还在（或旧记录没有快照）的不再报，
        找不到了（代码改过）的照常报出。返回 (不再报的个数, 代码已改动的个数)。"""
        rejected = ctx.rejected()
        found: dict[str, set[str]] = {}
        for issue in ctx.issues:
            saved = rejected.get(issue.fingerprint)
            if issue.existing or saved is None:
                continue
            if saved and issue.file not in found:
                exists = ctx.workdir is not None and (ctx.workdir / issue.file).exists()
                found[issue.file] = snippets(texts.get(issue.file) or ctx.read(issue.file)) if exists else set()
            issue.dismissed = "skipped" if not saved or saved in found[issue.file] else "changed"
        return (sum(i.dismissed == "skipped" for i in ctx.issues), sum(i.dismissed == "changed" for i in ctx.issues))
