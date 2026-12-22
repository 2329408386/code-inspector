"""PMD：直接分析源码，规则引用形如 category/java/multithreading.xml/DoubleCheckedLocking。"""
from __future__ import annotations

import json

from .base import PathResolver, ToolAdapter, ToolJob, ToolResult, register
from .sarif import parse_sarif


@register
class PmdAdapter(ToolAdapter):
    name = "pmd"
    command = "pmd"

    def run(self, job: ToolJob) -> list[ToolResult]:
        job.out_dir.mkdir(parents=True, exist_ok=True)
        file_list = job.out_dir / "files.txt"
        file_list.write_text("\n".join(str(job.workdir / f) for f in job.files if f.endswith(".java")),
                             encoding="utf-8")
        output = job.out_dir / "pmd.sarif"
        by_name = {rule.ref.rsplit("/", 1)[-1]: rule.id for rule in job.rules}
        # 退出码：0 无问题，4 有问题，5 有可恢复的错误（如个别文件解析失败）
        self.exec([self.command, "check", "--no-progress", "--no-cache", "-R", ",".join(r.ref for r in job.rules),
                   "--file-list", str(file_list), "-f", "sarif", "-r", str(output)], job.workdir, ok_codes=(0, 4, 5))
        resolve = PathResolver(job.workdir, job.files)
        results = []
        for item in parse_sarif(json.loads(output.read_text(encoding="utf-8"))):
            rule_id, file = by_name.get(item.rule), resolve(item.file)
            if rule_id and file:
                results.append(ToolResult(rule_id, file, item.line, item.message))
        return results
