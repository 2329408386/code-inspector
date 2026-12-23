"""数据模型：检查主题与规则、配置类型与配置快照、扫描任务、候选问题与问题。

“多线程”只是一个检查主题。流水线只读主题数据，不认识具体问题类型；要检查新的一类问题，新建一个主题即可。
配置快照对应某个全局配置版本，扫描任务全程只读它。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
Severity = Literal["high", "medium", "low"]
Verdict = Literal["valid", "uncertain", "invalid"]


# ---------------------------------------------------------------- 检查主题

class L1Rule(BaseModel):
    """一条 L1 工具规则：某个工具的检测器，或一份 Semgrep 规则。"""

    id: str
    tool: str                      # spotbugs / infer / semgrep / pmd，对应 scanners.py 中的适配器
    ref: str                       # 检测器标识；Semgrep 为规则 YAML 全文
    category: str = ""             # 问题类别，L1 与 L2 用同一套类别才能去重合并；为空时用 id
    title: str = ""
    severity: Severity = "medium"
    language: str = "java"
    enabled: bool = True

    @property
    def cat(self) -> str:
        return self.category or self.id


class L2Rule(BaseModel):
    """一条 L2 规则：写进提示词的检查要点。"""

    id: str
    name: str
    category: str = ""
    description: str
    positive: str = ""             # 应当报出的写法
    negative: str = ""             # 看起来像、但不应报出的写法
    hint: str = ""
    severity: Severity = "medium"
    languages: list[str] = Field(default_factory=lambda: ["java"])
    enabled: bool = True

    @property
    def cat(self) -> str:
        return self.category or self.id


class Prompts(BaseModel):
    l2_scan: str                   # Jinja2 模板，可用变量见 stages.py 的 L2Stage
    l3_judge: str = ""


class Topic(BaseModel):
    name: str
    title: str
    description: str = ""
    languages: list[str] = Field(default_factory=lambda: ["java"])
    # 要求 L2 在 attrs 中额外输出的字段：字段名 → 说明
    attrs: dict[str, str] = Field(default_factory=dict)
    # 参与指纹计算的 attrs 字段（通用部分为：主题、类别、文件、方法）
    fingerprint_keys: list[str] = Field(default_factory=list)
    reject_reasons: list[str] = Field(default_factory=lambda: ["其他"])
    prefilter: dict[str, list[str]] = Field(default_factory=dict)   # 语言 → 关键字；为空表示不预筛
    l1_rules: list[L1Rule] = Field(default_factory=list)
    l2_rules: list[L2Rule] = Field(default_factory=list)
    prompts: Prompts

    @model_validator(mode="after")
    def _unique_ids(self) -> Topic:
        ids = [r.id for r in self.l1_rules] + [r.id for r in self.l2_rules]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"规则 id 重复：{', '.join(dup)}")
        return self


class RuleSet(BaseModel):
    """从一个主题中挑选规则；列表为空表示该主题全部启用的规则。"""

    name: str
    topic: str
    l1: list[str] = Field(default_factory=list)
    l2: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- 其它配置类型

class Repo(BaseModel):
    name: str
    url: str
    default_branch: str = "master"
    language: str = "java"
    build_command: str = ""        # 编译命令，如 mvn -q -DskipTests compile；SpotBugs、Infer 需要
    # 代码浏览链接模板，用于从问题跳转到代码，如 https://git.example.com/g/r/blob/{commit}/{file}#L{line}
    browse_url: str = ""
    prefilter: bool = True         # 是否按主题关键字预筛文件；定期关掉跑一次，可评估预筛漏掉了多少


class Binding(BaseModel):
    """代码仓（可细到目录）→ 规则集。目录越具体越优先。"""

    name: str
    repo: str
    path: str = ""
    rulesets: list[str]


class ScanPreset(BaseModel):
    """全量扫描模板：代码仓 + 分支 + 目录范围。"""

    name: str
    repo: str
    branch: str = ""
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)


class ModelRoute(BaseModel):
    """模型路由。engine 为 chat 的路由供 L2 使用，codex / opencode 供 L3 使用。

    同一层有多条路由时：绑定了该代码仓的优先，其次是未绑定的；调用失败自动切换到下一条，
    连续失败的路由冷却一段时间。
    base_url 为空时：chat 使用 config.json 的 llm 网关；codex / opencode 使用 CLI 本机配置（如 ~/.codex）。
    密钥不进配置库：key 是 config.json 中 keys 的名称（小写），为空时用 llm.api_key。
    """

    name: str
    engine: Literal["chat", "codex", "opencode"]
    model: str = ""                # codex 为空表示使用本机 ~/.codex 的默认模型
    reasoning_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    concurrency: int = Field(default=4, ge=1, le=64)
    base_url: str = Field(default="", pattern=r"^(https?://\S+)?$")
    # 只允许短的小写名称，避免把真实密钥误填进配置（配置所有登录用户可见）
    key: str = Field(default="", pattern=r"^([a-z][a-z0-9_-]{0,31})?$")
    repos: list[str] = Field(default_factory=list)                  # 为空表示所有代码仓
    timeout: int = Field(default=1800, ge=30, le=7200)              # 单次调用最长秒数

    @property
    def layer(self) -> str:
        return "l2" if self.engine == "chat" else "l3"


KINDS: dict[str, tuple[str, type[BaseModel]]] = {
    "repo": ("代码仓", Repo),
    "topic": ("检查主题", Topic),
    "ruleset": ("规则集", RuleSet),
    "binding": ("绑定", Binding),
    "scan_preset": ("扫描模板", ScanPreset),
    "model": ("模型路由", ModelRoute),
}


def validate_doc(kind: str, name: str, body: dict) -> BaseModel:
    if kind not in KINDS:
        raise ValueError(f"未知配置类型：{kind}")
    if not NAME_PATTERN.match(name):
        raise ValueError("名称只能包含字母、数字、下划线、点和横线，最长 64 个字符")
    return KINDS[kind][1].model_validate({**body, "name": name})


def path_under(path: str, prefix: str) -> bool:
    prefix = prefix.strip("/")
    return not prefix or path == prefix or path.startswith(prefix + "/")


@dataclass
class ResolvedRules:
    """某个文件在某个主题下适用的规则。"""

    topic: Topic
    l1: list[L1Rule]
    l2: list[L2Rule]


class Snapshot:
    def __init__(self, revision: int, docs: dict[str, dict[str, dict]]):
        self.revision = revision

        def parse(kind: str) -> dict:
            model = KINDS[kind][1]
            return {name: model.model_validate({**body, "name": name}) for name, body in docs.get(kind, {}).items()}

        self.repos: dict[str, Repo] = parse("repo")
        self.topics: dict[str, Topic] = parse("topic")
        self.rulesets: dict[str, RuleSet] = parse("ruleset")
        self.bindings: dict[str, Binding] = parse("binding")
        self.presets: dict[str, ScanPreset] = parse("scan_preset")
        self.models: dict[str, ModelRoute] = parse("model")

    def routes(self, layer: str, repo: str) -> list[ModelRoute]:
        """某层可用于该代码仓的模型路由，按优先级排列：绑定该仓的在前，通用的在后。"""
        usable = [r for r in self.models.values() if r.layer == layer and (not r.repos or repo in r.repos)]
        return sorted(usable, key=lambda r: (not r.repos, r.name))

    def repo(self, name: str) -> Repo:
        if name not in self.repos:
            raise KeyError(f"代码仓不存在：{name}")
        return self.repos[name]

    def bound_rulesets(self, repo: str, path: str) -> list[str]:
        """按绑定查找文件适用的规则集：取路径前缀最长的那一级绑定。"""
        matches = [b for b in self.bindings.values() if b.repo == repo and path_under(path, b.path)]
        if not matches:
            return []
        depth = max(len(b.path.strip("/")) for b in matches)
        names: list[str] = []
        for b in matches:
            if len(b.path.strip("/")) == depth:
                names += [n for n in b.rulesets if n not in names]
        return names

    def resolve(self, repo: str, path: str, override: list[str] | None = None) -> list[ResolvedRules]:
        names = override or self.bound_rulesets(repo, path)
        merged: dict[str, tuple[dict[str, L1Rule], dict[str, L2Rule]]] = {}
        for name in names:
            ruleset = self.rulesets.get(name)
            topic = self.topics.get(ruleset.topic) if ruleset else None
            if topic is None:
                continue
            l1, l2 = merged.setdefault(topic.name, ({}, {}))
            l1.update({r.id: r for r in topic.l1_rules if r.enabled and (not ruleset.l1 or r.id in ruleset.l1)})
            l2.update({r.id: r for r in topic.l2_rules if r.enabled and (not ruleset.l2 or r.id in ruleset.l2)})
        return [ResolvedRules(self.topics[t], list(l1.values()), list(l2.values())) for t, (l1, l2) in merged.items()]


# ---------------------------------------------------------------- 任务与问题

TaskStatus = Literal["pending", "running", "success", "failed", "cancelled"]


class Task(BaseModel):
    id: str
    kind: Literal["full", "incremental"] = "full"
    repo: str
    branch: str
    commit_sha: str = ""
    base_branch: str = ""          # 增量扫描：对比的目标分支
    base_sha: str = ""
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    rulesets: list[str] = Field(default_factory=list)   # 临时指定，覆盖绑定
    config_revision: int
    eval_batch: str | None = None
    round: int = 1
    status: TaskStatus = "pending"
    error: str = ""
    created_by: str
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None


class Candidate(BaseModel):
    """L1 / L2 的一条原始结果。"""

    layer: Literal["l1", "l2"]
    source: str                    # 工具名，或 llm
    topic: str
    rule_id: str
    category: str
    file: str
    line: int
    method: str = ""
    title: str
    reason: str = ""
    attrs: dict[str, Any] = Field(default_factory=dict)
    fingerprint: str = ""


class Issue(BaseModel):
    """去重后的问题，交给 L3 和人工判断。"""

    fingerprint: str
    topic: str
    category: str
    file: str
    line: int
    method: str = ""
    title: str
    reason: str = ""
    rule_ids: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    attrs: dict[str, Any] = Field(default_factory=dict)
    verdict: Verdict | None = None
    verdict_reason: str = ""
    evidence: list[dict[str, Any]] = Field(default_factory=list)   # [{file, line, note}]
    fix: str = ""
    verdict_model: str = ""
    existing: bool = False         # 增量扫描中，上次全量已报出（存量）
