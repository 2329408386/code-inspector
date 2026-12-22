"""SpotBugs：分析编译后的字节码。规则引用为 bug pattern，如 IS2_INCONSISTENT_SYNC。

依赖构建产物：在 worktree 中查找 Maven（target/classes）和 Gradle（build/classes/java/main）的输出目录。
依赖库没有加入 auxclasspath，部分跨库推断会变弱，但并发类检测器基本不受影响。
"""
from __future__ import annotations

import json
from pathlib import Path
from xml.sax.saxutils import quoteattr

from .base import PathResolver, ToolAdapter, ToolJob, ToolResult, register
from .sarif import parse_sarif

CLASS_DIRS = ("target/classes", "build/classes/java/main")
SOURCE_DIRS = ("src/main/java", "src")


def _find_dirs(workdir: Path, suffixes: tuple[str, ...]) -> list[Path]:
    found = []
    for suffix in suffixes:
        found += [p for p in workdir.glob(f"**/{suffix}") if p.is_dir() and ".git" not in p.parts]
    return sorted(set(found))


@register
class SpotBugsAdapter(ToolAdapter):
    name = "spotbugs"
    command = "spotbugs"
    needs_build = True

    def run(self, job: ToolJob) -> list[ToolResult]:
        classes = _find_dirs(job.workdir, CLASS_DIRS)
        if not classes:
            raise RuntimeError("没有找到编译产物（target/classes 或 build/classes/java/main），请检查编译命令")
        job.out_dir.mkdir(parents=True, exist_ok=True)
        include = job.out_dir / "include.xml"
        include.write_text(
            "<FindBugsFilter>\n"
            + "".join(f"  <Match><Bug pattern={quoteattr(r.ref)}/></Match>\n" for r in job.rules)
            + "</FindBugsFilter>\n", encoding="utf-8")
        output = job.out_dir / "spotbugs.sarif"
        sources = _find_dirs(job.workdir, SOURCE_DIRS)
        command = [self.command, "-textui", "-quiet", "-effort:max", "-low", "-include", str(include),
                   f"-sarif={output}"]
        if sources:
            command += ["-sourcepath", ":".join(str(s) for s in sources)]
        self.exec(command + [str(c) for c in classes], job.workdir)

        by_pattern = {rule.ref: rule.id for rule in job.rules}
        resolve = PathResolver(job.workdir, job.files)
        results = []
        for item in parse_sarif(json.loads(output.read_text(encoding="utf-8"))):
            rule_id, file = by_pattern.get(item.rule), resolve(item.file)
            if rule_id and file:
                results.append(ToolResult(rule_id, file, item.line, item.message))
        return results
