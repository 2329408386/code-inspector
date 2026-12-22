"""配置对象与配置快照。快照对应某个全局配置版本，扫描任务全程只读它。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel, Field

from .topic import L1Rule, L2Rule, RuleSet, Topic

NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class Repo(BaseModel):
    name: str
    url: str
    default_branch: str = "master"
    language: str = "java"
    build_command: str = ""        # 需要编译产物的 L1 工具（SpotBugs、Infer）使用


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


KINDS: dict[str, tuple[str, type[BaseModel]]] = {
    "repo": ("代码仓", Repo),
    "topic": ("检查主题", Topic),
    "ruleset": ("规则集", RuleSet),
    "binding": ("绑定", Binding),
    "scan_preset": ("扫描模板", ScanPreset),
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
