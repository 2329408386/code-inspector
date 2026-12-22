"""Semgrep 适配器：规则全文写入临时目录，按批扫描文件，解析 SARIF。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import yaml

from ..domain.topic import L1Rule
from .base import ToolAdapter, ToolResult, register
from .sarif import parse_sarif

COMMAND = "semgrep"
TIMEOUT_SECONDS = 3600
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

    def unavailable_reason(self) -> str | None:
        return None if shutil.which(COMMAND) else "未安装 semgrep"

    def run(self, workdir: Path, files: list[str], rules: list[L1Rule], out_dir: Path) -> list[ToolResult]:
        rules_dir = out_dir / "rules"
        rules_dir.mkdir(parents=True, exist_ok=True)
        inner_ids: dict[str, str] = {}
        for rule in rules:
            for inner in (yaml.safe_load(rule.ref) or {}).get("rules", []):
                inner_ids[inner["id"]] = rule.id
            (rules_dir / f"{rule.id}.yaml").write_text(rule.ref, encoding="utf-8")

        results: list[ToolResult] = []
        for start in range(0, len(files), FILES_PER_BATCH):
            output = out_dir / f"result-{start // FILES_PER_BATCH}.sarif"
            command = [COMMAND, "scan", "--config", str(rules_dir), "--sarif", "--output", str(output),
                       "--metrics=off", "--disable-version-check", "--quiet", *files[start:start + FILES_PER_BATCH]]
            proc = subprocess.run(command, cwd=workdir, capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
            if proc.returncode not in (0, 1) or not output.exists():
                raise RuntimeError(f"semgrep 执行失败（退出码 {proc.returncode}）：{proc.stderr[-2000:]}")
            for item in parse_sarif(json.loads(output.read_text(encoding="utf-8")), workdir):
                rule_id = _match(item.rule, inner_ids)
                if rule_id:
                    results.append(ToolResult(rule_id, item.file, item.line, item.message))
        return results
