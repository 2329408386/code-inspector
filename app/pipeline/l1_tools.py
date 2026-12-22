"""L1 工具扫描：按规则集把规则分发给各工具适配器，结果只保留文件适用的规则。

构建：接管构建的工具（Infer）先执行，它的编译产物供其它需要字节码的工具（SpotBugs）使用；
没有这类工具时，若有工具需要字节码，先执行代码仓的编译命令。
"""
from __future__ import annotations

import logging
import subprocess

from ..domain.finding import Candidate
from ..domain.topic import L1Rule
from ..tools import REGISTRY, ToolJob
from .context import Cancelled, Context, Stage, StageSkipped

LOGGER = logging.getLogger(__name__)
BUILD_TIMEOUT_SECONDS = 3600


def build(ctx: Context) -> None:
    proc = subprocess.run(ctx.repo.build_command, shell=True, cwd=ctx.workdir, capture_output=True, text=True,
                          timeout=BUILD_TIMEOUT_SECONDS)
    (ctx.work_root / "build.log").parent.mkdir(parents=True, exist_ok=True)
    (ctx.work_root / "build.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"编译失败：{(proc.stderr or proc.stdout).strip()[-1500:]}")


class L1Stage(Stage):
    name = "l1"
    title = "L1 工具扫描"

    def run(self, ctx: Context) -> str:
        by_tool: dict[str, dict[str, tuple[L1Rule, str]]] = {}   # 工具 → 规则 id → (规则, 主题)
        allowed: dict[str, set[str]] = {}                        # 文件 → 适用的规则 id
        for path in ctx.files:
            for rules in ctx.rules_for(path):
                for rule in rules.l1:
                    by_tool.setdefault(rule.tool, {})[rule.id] = (rule, rules.topic.name)
                    allowed.setdefault(path, set()).add(rule.id)
        if not by_tool:
            raise StageSkipped("没有适用的 L1 规则")

        notes: list[str] = []
        runnable = []
        for tool, rules in by_tool.items():
            adapter = REGISTRY.get(tool)
            files = [p for p, ids in allowed.items() if ids & rules.keys()]
            job = ToolJob(ctx.workdir, files, [r for r, _ in rules.values()], ctx.work_root / "l1" / tool,
                          ctx.repo.build_command)
            reason = "没有适配器" if adapter is None else adapter.unavailable_reason(job)
            if reason:
                notes.append(f"{tool} 跳过 {len(rules)} 条规则：{reason}")
            else:
                runnable.append((adapter, job, rules))
        runnable.sort(key=lambda item: not item[0].builds_itself)

        built, found = False, 0
        for adapter, job, rules in runnable:
            if ctx.cancelled():
                raise Cancelled
            try:
                if adapter.needs_build and not built:
                    build(ctx)
                results = adapter.run(job)
            except Exception as exc:   # 单个工具失败不影响其它工具和后续阶段
                LOGGER.warning("L1 工具 %s 失败 task=%s: %s", adapter.name, ctx.task.id, exc)
                notes.append(f"{adapter.name} 失败：{exc}"[:600])
                continue
            built = built or adapter.needs_build or adapter.builds_itself
            count = 0
            for result in results:
                if result.rule_id not in allowed.get(result.file, set()):
                    continue
                rule, topic = rules[result.rule_id]
                ctx.candidates.append(Candidate(
                    layer="l1", source=adapter.name, topic=topic, rule_id=rule.id, category=rule.cat,
                    file=result.file, line=result.line, title=rule.title or result.message[:80],
                    reason=result.message,
                ))
                count += 1
            notes.append(f"{adapter.name} 发现 {count} 条")
            found += count
        return "；".join([f"共 {found} 条", *notes])
