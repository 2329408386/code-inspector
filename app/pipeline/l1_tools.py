"""L1 工具扫描：按规则集把规则分发给各工具适配器，结果只保留文件适用的规则。"""
from __future__ import annotations

from ..domain.finding import Candidate
from ..domain.topic import L1Rule
from ..tools import REGISTRY
from .context import Context, Stage, StageSkipped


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
        found = 0
        for tool, rules in by_tool.items():
            adapter = REGISTRY.get(tool)
            if adapter is None:
                notes.append(f"{tool} 尚无适配器，跳过 {len(rules)} 条规则")
                continue
            reason = adapter.unavailable_reason()
            if reason:
                notes.append(f"{tool}：{reason}")
                continue
            files = [p for p, ids in allowed.items() if ids & rules.keys()]
            results = adapter.run(ctx.workdir, files, [rule for rule, _ in rules.values()], ctx.work_root / "l1" / tool)
            for result in results:
                if result.rule_id not in allowed.get(result.file, set()):
                    continue
                rule, topic = rules[result.rule_id]
                ctx.candidates.append(Candidate(
                    layer="l1", source=tool, topic=topic, rule_id=rule.id, category=rule.cat, file=result.file,
                    line=result.line, title=rule.title or result.message[:80], reason=result.message,
                ))
                found += 1
        return "；".join([f"发现 {found} 条", *notes])
