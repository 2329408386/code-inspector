"""配置中心的配置类型（代码仓、检查主题、规则集、绑定、扫描模板、模型路由）与配置快照。

快照对应某个全局配置版本，扫描任务全程只读它；绑定解析（文件 → 适用规则）也在这里。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from .topic import L1Rule, L2Rule, RuleSet, Topic

NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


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
