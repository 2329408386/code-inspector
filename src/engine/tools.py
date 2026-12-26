"""L1 工具适配器：Semgrep、PMD、SpotBugs。

新增工具：实现一个 ToolAdapter 子类（unavailable_reason 可选，run 必须），用 @register 注册。
L1 阶段（l1_scan.py）按规则的 tool 字段找到适配器。工具从 PATH 查找，./run.sh 会把 tools/ 下下载好的工具加入 PATH。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from xml.sax.saxutils import quoteattr

import yaml

from ..model.topic import L1Rule
from ..util import proc


@dataclass
class ToolResult:
    rule_id: str                   # 对应的 L1Rule.id
    file: str                      # 相对代码仓根目录的路径
    line: int
    message: str                   # 说明；能解析的工具输出转成中文，否则为工具原文
    title: str = ""                # 解析出的标题（如“index 读写竞争：…”），为空时用规则标题
    field: str = ""                # 涉及的字段名，能解析时填写


@dataclass
class ToolJob:
    workdir: Path                  # 代码 worktree
    files: list[str]               # 要扫描的文件（相对路径）
    rules: list[L1Rule]
    out_dir: Path                  # 中间文件目录
    build_command: str = ""        # 代码仓的编译命令
    cancelled: Callable[[], bool] = proc.never     # 任务取消时立即结束正在执行的工具


class ToolAdapter(ABC):
    """一种 L1 工具。子类用 @register 登记，L1 按规则的 tool 字段找到对应的适配器。"""
    name: str
    command: str = ""
    needs_build: bool = False      # 需要编译产物（扫描前必须先构建）
    timeout: int = 3600

    def unavailable_reason(self, job: ToolJob) -> str | None:
        """工具不可用时返回原因（如未安装），可用时返回 None。"""
        if self.command and shutil.which(self.command) is None:
            return f"未安装 {self.command}"
        if self.needs_build and not job.build_command:
            return "代码仓未配置编译命令（build_command）"
        return None

    @abstractmethod
    def run(self, job: ToolJob) -> list[ToolResult]:
        """执行规则，返回结果。结果的 file 需是相对代码仓根目录的路径。"""

    def exec(self, job: ToolJob, command: list[str], ok_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        """在代码目录中执行工具命令；退出码不在 ok_codes 中时抛错（有的工具发现问题时退出码非 0）。
        任务取消时立即结束并抛 proc.Cancelled。"""
        result = proc.run(command, cwd=job.workdir, timeout=self.timeout, cancelled=job.cancelled)
        if result.returncode not in ok_codes:
            raise RuntimeError(f"{self.name} 执行失败（退出码 {result.returncode}）："
                               f"{(result.stderr or result.stdout).strip()[-2000:]}")
        return result


class PathResolver:
    """把工具报告的路径（绝对路径、相对源码根目录的包路径等）还原为代码仓内的相对路径。"""

    def __init__(self, workdir: Path, files: list[str]):
        self.workdir = workdir.resolve()
        self.files = set(files)
        self.by_name: dict[str, list[str]] = {}
        for f in files:
            self.by_name.setdefault(PurePosixPath(f).name, []).append(f)

    def __call__(self, reported: str) -> str | None:
        """找不到或匹配到多个文件时返回 None，调用方丢弃该结果。"""
        path = reported.removeprefix("file://")
        if path.startswith("/"):
            try:
                path = Path(path).resolve().relative_to(self.workdir).as_posix()
            except ValueError:
                pass
        path = path.removeprefix("./")
        if path in self.files:
            return path
        matches = [f for f in self.by_name.get(PurePosixPath(path).name, []) if f.endswith("/" + path)]
        return matches[0] if len(matches) == 1 else None


REGISTRY: dict[str, ToolAdapter] = {}


def register(cls: type[ToolAdapter]) -> type[ToolAdapter]:
    adapter = cls()
    REGISTRY[adapter.name] = adapter
    return cls


# ---------------------------------------------------------------- SARIF（多数工具都能输出，统一从这里转换）

@dataclass
class SarifResult:
    rule: str
    file: str                      # 工具报告的原始路径
    line: int
    message: str
    arguments: list[str] = field(default_factory=list)   # 消息参数（SpotBugs：字段、方法、比例等）
    template: str = ""             # 规则的消息模板，{0} {1} 对应 arguments
    member: str = ""               # 逻辑位置中的成员（字段）全名


def _first_location(item: dict) -> tuple[str, int, str] | None:
    """结果的第一个带文件路径的位置：(路径, 行号, 成员全名)。"""
    for location in item.get("locations") or []:
        physical = location.get("physicalLocation", {})
        uri = physical.get("artifactLocation", {}).get("uri", "")
        if not uri:
            continue
        member = next((loc.get("fullyQualifiedName", "") for loc in location.get("logicalLocations") or []
                       if loc.get("kind") == "member"), "")
        return unquote(uri), int(physical.get("region", {}).get("startLine", 1)), member
    return None


def _message_template(item: dict, rules: list[dict]) -> str:
    """结果对应规则的消息模板（SpotBugs 用 {0} {1} 占位），没有时返回空。"""
    index = item.get("ruleIndex")
    rule = rules[index] if isinstance(index, int) and 0 <= index < len(rules) else {}
    return rule.get("messageStrings", {}).get(item.get("message", {}).get("id", ""), {}).get("text", "")


def parse_sarif(doc: dict) -> list[SarifResult]:
    """SARIF 文档 → 结果列表；没有文件位置的结果跳过。路径仍是工具报告的原样，需再经 PathResolver 还原。"""
    results = []
    for run in doc.get("runs", []):
        rules = run.get("tool", {}).get("driver", {}).get("rules") or []
        for item in run.get("results", []):
            location = _first_location(item)
            if location is None:
                continue
            file, line, member = location
            message = item.get("message", {})
            results.append(SarifResult(
                rule=item.get("ruleId", ""),
                file=file,
                line=line,
                message=message.get("text", ""),
                arguments=[str(a) for a in message.get("arguments") or []],
                template=_message_template(item, rules),
                member=member,
            ))
    return results


# ---------------------------------------------------------------- 工具原文 → 可读说明

def short_name(name: str) -> str:
    """org.x.A$B.m(...) → B.m(...)；this.f、pkg.A.f → 去掉包名，只保留类名.成员。"""
    name = name.strip("`").removeprefix("this.")
    head, paren, rest = name.partition("(")
    parts = head.replace("$", ".").split(".")
    return ".".join(parts[-2:]) + paren + rest


def field_name(name: str) -> str:
    """成员全名 → 字段名：org.x.A.count → count。"""
    return name.strip("`").split("(")[0].split(".")[-1]


def describe_spotbugs(item: SarifResult) -> tuple[str, str]:
    """SpotBugs 结果转成 (说明, 字段)：常见并发模式给中文说明，其余用规则模板填入参数。"""
    args = [short_name(a) if "." in a else a for a in item.arguments]
    name = field_name(item.member) if item.member else ""
    if item.rule == "IS2_INCONSISTENT_SYNC" and len(args) >= 2:
        return f"字段 {name or args[0]} 的访问约 {args[1]}% 在锁内，其余未加锁，可能读到不一致的值。", name
    if item.rule == "VO_VOLATILE_INCREMENT" and len(args) >= 2:
        return f"{args[1]} 中对 volatile 字段 {args[0]} 做自增 / 自减，不是原子操作，并发时会丢失更新。", name
    if item.template:
        text = re.sub(r"\{(\d+)\}", lambda m: args[int(m[1])] if int(m[1]) < len(args) else m[0], item.template)
        return text, name
    return item.message, name


# ---------------------------------------------------------------- semgrep
# Semgrep：规则全文写入临时目录，按批扫描文件，解析 SARIF。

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
            self.exec(job, [self.command, "scan", "--config", str(rules_dir), "--sarif", "--output", str(output),
                            "--metrics=off", "--disable-version-check", "--quiet",
                            *job.files[start:start + FILES_PER_BATCH]], ok_codes=(0, 1))
            for item in parse_sarif(json.loads(output.read_text(encoding="utf-8"))):
                rule_id, file = _match(item.rule, inner_ids), resolve(item.file)
                if rule_id and file:
                    results.append(ToolResult(rule_id, file, item.line, item.message))
        return results


# ---------------------------------------------------------------- pmd
# PMD：直接分析源码，规则引用形如 category/java/multithreading.xml/DoubleCheckedLocking。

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
        self.exec(job, [self.command, "check", "--no-progress", "--no-cache", "-R", ",".join(r.ref for r in job.rules),
                        "--file-list", str(file_list), "-f", "sarif", "-r", str(output)], ok_codes=(0, 4, 5))
        resolve = PathResolver(job.workdir, job.files)
        results = []
        for item in parse_sarif(json.loads(output.read_text(encoding="utf-8"))):
            rule_id, file = by_name.get(item.rule), resolve(item.file)
            if rule_id and file:
                results.append(ToolResult(rule_id, file, item.line, item.message))
        return results


# ---------------------------------------------------------------- spotbugs
# SpotBugs：分析编译后的字节码。规则引用为 bug pattern，如 IS2_INCONSISTENT_SYNC。
#
# 依赖构建产物：在 worktree 中查找 Maven（target/classes）和 Gradle（build/classes/java/main）的输出目录。
# 依赖库没有加入 auxclasspath，部分跨库推断会变弱，但并发类检测器基本不受影响。

CLASS_DIRS = ("target/classes", "build/classes/java/main")
SOURCE_DIRS = ("src/main/java", "src")


def _find_dirs(workdir: Path, suffixes: tuple[str, ...]) -> list[Path]:
    """worktree 中所有以 suffixes 结尾的目录（多模块项目每个模块各有一个）。"""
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
        self.exec(job, command + [str(c) for c in classes])

        by_pattern = {rule.ref: rule.id for rule in job.rules}
        resolve = PathResolver(job.workdir, job.files)
        results = []
        for item in parse_sarif(json.loads(output.read_text(encoding="utf-8"))):
            rule_id, file = by_pattern.get(item.rule), resolve(item.file)
            if rule_id and file:
                message, name = describe_spotbugs(item)
                results.append(ToolResult(rule_id, file, item.line, message, field=name))
        return results
