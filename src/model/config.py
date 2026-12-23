"""配置中心的三类配置（代码仓、检查主题、模型）与配置快照。

每次保存生成新的全局配置版本；扫描任务记录创建时的版本，全程只读该版本的快照。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .topic import L1Rule, L2Rule, Topic

NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class Repo(BaseModel):
    """代码仓：地址、编译方式，以及默认用哪些检查主题、扫哪些目录（新建任务时可临时修改）。"""

    name: str
    url: str
    default_branch: str = "master"
    build_command: str = ""        # 编译命令，如 mvn -q -DskipTests compile；SpotBugs、Infer 需要，为空则跳过这两个工具
    topics: list[str] = Field(default_factory=lambda: ["concurrency"])
    include: list[str] = Field(default_factory=list)    # 扫描目录，为空表示整仓
    exclude: list[str] = Field(default_factory=list)    # 排除目录，支持通配符，如 **/test/**
    # 代码浏览链接模板，用于从问题跳转到代码，如 https://git.example.com/g/r/blob/{commit}/{file}#L{line}
    browse_url: str = ""


class ModelRoute(BaseModel):
    """模型：L2 / L3 调用的大模型，全局共用（不按代码仓绑定）。同一层有多个时：按优先级选并发没满的，
    满了溢出到下一个，调用失败换下一个，连续失败的冷却 5 分钟（见 util/llm.py ModelPool.call）。

    engine 为 chat 时调用 OpenAI 兼容接口（需要 base_url）；codex / opencode 时运行 Agent CLI，
    base_url 为空则用 CLI 本机的登录与配置（如 ~/.codex）。一个模型也没配时，L2、L3 都用本机 codex。
    api_key 存在服务端，接口不返回。
    """

    name: str
    use_for: list[Literal["l2", "l3"]] = Field(default_factory=lambda: ["l2", "l3"], min_length=1)
    engine: Literal["chat", "codex", "opencode"] = "codex"
    model: str = ""                # 为空表示用 CLI 本机配置的默认模型（chat 必填）
    base_url: str = Field(default="", pattern=r"^(https?://\S+)?$")
    api_key: str = ""
    concurrency: int = Field(default=4, ge=1, le=64)
    priority: int = Field(default=1, ge=1, le=9)   # 同一层有多个模型时数字小的优先，同级按名称
    reasoning_effort: Literal["low", "medium", "high", "xhigh"] = "medium"

    @model_validator(mode="after")
    def _check_chat(self) -> ModelRoute:
        if self.engine == "chat":
            if not self.base_url or not self.model:
                raise ValueError("OpenAI 兼容接口需要填写网关地址和模型名")
            if "l3" in self.use_for:
                raise ValueError("L3 需要自行查阅代码，只能用 codex / opencode")
        return self


KINDS: dict[str, tuple[str, type[BaseModel]]] = {
    "repo": ("代码仓", Repo),
    "topic": ("检查主题", Topic),
    "model": ("模型", ModelRoute),
}
SECRET_FIELDS = {"model": ("api_key",)}       # 接口不返回、留空表示不修改的字段


def validate_doc(kind: str, name: str, body: dict) -> BaseModel:
    if kind not in KINDS:
        raise ValueError(f"未知配置类型：{kind}")
    if not NAME_PATTERN.match(name):
        raise ValueError("名称只能包含字母、数字、下划线、点和横线，最长 64 个字符")
    return KINDS[kind][1].model_validate({**body, "name": name})


@dataclass
class ResolvedRules:
    """一个检查主题下启用的规则。"""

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
        self.models: dict[str, ModelRoute] = parse("model")

    def routes(self, layer: str) -> list[ModelRoute]:
        """某层可用的模型，按优先级排序（数字小的优先，同级按名称）。"""
        return sorted((r for r in self.models.values() if layer in r.use_for), key=lambda r: (r.priority, r.name))

    def repo(self, name: str) -> Repo:
        if name not in self.repos:
            raise KeyError(f"代码仓不存在：{name}")
        return self.repos[name]

    def rules(self, topics: list[str]) -> list[ResolvedRules]:
        """各主题中启用的规则；不存在的主题忽略。"""
        return [ResolvedRules(t, [r for r in t.l1_rules if r.enabled], [r for r in t.l2_rules if r.enabled])
                for t in (self.topics.get(name) for name in topics) if t is not None]
