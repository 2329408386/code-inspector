"""Infer：接管编译过程（infer run -- <编译命令>），只开启 RacerD（竞争）和 starvation（死锁）检查。

规则引用为 bug_type，如 THREAD_SAFETY_VIOLATION、LOCK_CONSISTENCY_VIOLATION、DEADLOCK。
编译命令必须是 Infer 能识别的单条命令（mvn、gradle、./gradlew、javac、ant），不能带 && 或管道；
Maven 不能用离线模式（-o）：Infer 会追加 -P infer-capture，需要下载对应插件。
Infer 会真正执行一次编译，产物（target/classes 等）可直接给 SpotBugs 使用。
"""
from __future__ import annotations

import json
import shlex

from .base import PathResolver, ToolAdapter, ToolJob, ToolResult, register

SHELL_SYNTAX = ("&&", "||", "|", ";", ">", "<", "$(", "`")


@register
class InferAdapter(ToolAdapter):
    name = "infer"
    command = "infer"
    builds_itself = True

    def run(self, job: ToolJob) -> list[ToolResult]:
        if any(token in job.build_command for token in SHELL_SYNTAX):
            raise RuntimeError("Infer 需要单条编译命令，不能包含 && | ; 等 shell 语法")
        results_dir = job.out_dir / "infer-out"
        self.exec([self.command, "run", "--results-dir", str(results_dir), "--no-default-checkers", "--racerd",
                   "--starvation", "--keep-going", "--", *shlex.split(job.build_command)], job.workdir)

        wanted = {rule.ref: rule.id for rule in job.rules}
        resolve = PathResolver(job.workdir, job.files)
        results = []
        for item in json.loads((results_dir / "report.json").read_text(encoding="utf-8")):
            rule_id, file = wanted.get(item.get("bug_type", "")), resolve(item.get("file", ""))
            if rule_id and file:
                message = item.get("qualifier", "")
                if item.get("procedure"):
                    message = f"{message}（{item['procedure']}）"
                results.append(ToolResult(rule_id, file, int(item.get("line") or 1), message))
        return results
