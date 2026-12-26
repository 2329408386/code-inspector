"""L1 工具扫描：把任务所选主题中启用的规则分发给各工具适配器，结果只保留扫描范围内的文件。

有工具需要编译产物（SpotBugs）时，先执行一次代码仓的编译命令，这些工具共用产物。
"""
from __future__ import annotations

import logging

from ..model.task import Candidate
from ..model.topic import L1Rule
from ..util import proc
from .context import Cancelled, Context, Stage, StageSkipped
from .tools import REGISTRY, ToolJob

LOGGER = logging.getLogger(__name__)


BUILD_TIMEOUT_SECONDS = 3600


def build(ctx: Context) -> None:
    result = proc.run(ctx.repo.build_command, shell=True, cwd=ctx.workdir, timeout=BUILD_TIMEOUT_SECONDS,
                      cancelled=ctx.cancelled)
    (ctx.work_root / "build.log").parent.mkdir(parents=True, exist_ok=True)
    (ctx.work_root / "build.log").write_text(result.stdout + result.stderr, encoding="utf-8")
    if result.returncode != 0:
        raise RuntimeError(f"编译失败：{(result.stderr or result.stdout).strip()[-1500:]}")


def field_attr(ctx: Context, topic: str, name: str) -> dict:
    """工具解析出的字段名填到主题声明的 field 属性里；主题没有声明 field 时不填。"""
    return {"field": name} if name and "field" in ctx.config.topics[topic].attrs else {}


RuleIndex = dict[str, tuple[L1Rule, str]]       # 规则 id → (规则, 主题)


def rules_by_tool(ctx: Context) -> dict[str, RuleIndex]:
    by_tool: dict[str, RuleIndex] = {}
    for rules in ctx.rules():
        for rule in rules.l1:
            by_tool.setdefault(rule.tool, {})[rule.id] = (rule, rules.topic.name)
    return by_tool


def to_candidate(ctx: Context, source: str, result, rules: RuleIndex) -> Candidate:
    rule, topic = rules[result.rule_id]
    title = result.title or rule.title or result.message[:80]
    if result.field and not result.title:
        title = f"{title}：{result.field}"
    return Candidate(
        layer="l1", source=source, topic=topic, rule_id=rule.id, category=rule.category,
        file=result.file, line=result.line, title=title, reason=result.message,
        attrs=field_attr(ctx, topic, result.field),
    )


class L1Stage(Stage):
    name = "l1"
    title = "L1 工具扫描"

    def run(self, ctx: Context) -> str:
        if ctx.task.layers == "l2":
            raise StageSkipped("任务选择了只跑 L2")
        by_tool = rules_by_tool(ctx)
        if not by_tool or not ctx.files:
            raise StageSkipped("没有适用的 L1 规则")
        notes: list[str] = []
        runnable = self._runnable(ctx, by_tool, notes)

        in_scope = set(ctx.files)
        built, found = False, 0
        for adapter, job, rules in runnable:
            if ctx.cancelled():
                raise Cancelled
            try:
                if adapter.needs_build and not built:
                    build(ctx)
                results = adapter.run(job)
            except Cancelled:
                raise
            except Exception as exc:   # 单个工具失败不影响其它工具和后续阶段
                LOGGER.warning("L1 工具 %s 失败 task=%s: %s", adapter.name, ctx.task.id, exc)
                notes.append(f"{adapter.name} 失败：{exc}"[:600])
                continue
            built = built or adapter.needs_build
            candidates = [to_candidate(ctx, adapter.name, r, rules) for r in results
                          if r.file in in_scope and r.rule_id in rules]
            ctx.candidates.extend(candidates)
            notes.append(f"{adapter.name} 发现 {len(candidates)} 条")
            found += len(candidates)
        return "；".join([f"共 {found} 条", *notes])

    @staticmethod
    def _runnable(ctx: Context, by_tool: dict[str, RuleIndex], notes: list[str]) -> list:
        """可以运行的 (适配器, 作业, 规则)；不可用的工具记一条跳过原因到 notes。"""
        runnable = []
        for tool, rules in by_tool.items():
            adapter = REGISTRY.get(tool)
            job = ToolJob(ctx.workdir, ctx.files, [r for r, _ in rules.values()], ctx.work_root / "l1" / tool,
                          ctx.repo.build_command, ctx.cancelled)
            reason = "没有适配器" if adapter is None else adapter.unavailable_reason(job)
            if reason:
                notes.append(f"{tool} 跳过 {len(rules)} 条规则：{reason}")
            else:
                runnable.append((adapter, job, rules))
        return runnable
