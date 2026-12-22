"""Semgrep：规则全文写入临时目录，按批扫描文件，解析 SARIF。"""
from __future__ import annotations

import json

import yaml

from .base import PathResolver, ToolAdapter, ToolJob, ToolResult, register
from .sarif import parse_sarif

FILES_PER_BATCH = 500


def _match(sarif_rule: str, mapping: dict[str, str]) -> str | None:
    """Semgrep 输出的 ruleId 会带上配置路径前缀，按后缀匹配回规则内部 id。"""
    for inner, rule_id in mapping.items():
        if sarif_rule == inner or sarif_rule.endswith("." + inner):
            return rule_id
    return None


@register
class SemgrepAdapter(ToolAdapter):
    name = "semgrep"
    command = "semgrep"

    def run(self, job: ToolJob) -> list[ToolResult]:
        rules_dir = job.out_dir / "rules"
        rules_dir.mkdir(parents=True, exist_ok=True)
        inner_ids: dict[str, str] = {}
        for rule in job.rules:
            for inner in (yaml.safe_load(rule.ref) or {}).get("rules", []):
                inner_ids[inner["id"]] = rule.id
            (rules_dir / f"{rule.id}.yaml").write_text(rule.ref, encoding="utf-8")

        resolve = PathResolver(job.workdir, job.files)
        results: list[ToolResult] = []
        for start in range(0, len(job.files), FILES_PER_BATCH):
            output = job.out_dir / f"result-{start // FILES_PER_BATCH}.sarif"
            self.exec([self.command, "scan", "--config", str(rules_dir), "--sarif", "--output", str(output),
                       "--metrics=off", "--disable-version-check", "--quiet",
                       *job.files[start:start + FILES_PER_BATCH]], job.workdir, ok_codes=(0, 1))
            for item in parse_sarif(json.loads(output.read_text(encoding="utf-8"))):
                rule_id, file = _match(item.rule, inner_ids), resolve(item.file)
                if rule_id and file:
                    results.append(ToolResult(rule_id, file, item.line, item.message))
        return results
