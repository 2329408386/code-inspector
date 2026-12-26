"""配置中心的三类配置（代码仓、检查主题、模型）与配置快照。

每次保存生成新的全局配置版本；扫描任务记录创建时的版本，全程只读该版本的快照。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from itertools import dropwhile
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ..util import git
from .topic import L1Rule, L2Rule, Topic

NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
# 忙时（服务器本地时间）：星期几（0 为周一）→ [开始, 结束) 点；其余时间为闲时，模型按 key 的闲时并发调用
BUSY_HOURS = {0: (9, 21), 1: (9, 21), 2: (9, 21), 3: (9, 21), 4: (9, 21), 5: (9, 18)}


def is_busy(at: datetime | None = None) -> bool:
    at = (at or datetime.now()).astimezone()
    start, end = BUSY_HOURS.get(at.weekday(), (0, 0))
    return start <= at.hour < end


def _check_upload(url: str) -> None:
    """导入的代码（upload:<编号>）只有一个分支，地址必须是导入时生成的。"""
    if git.is_upload(url) and not git.UPLOAD_PATTERN.match(url):
        raise ValueError(f"导入代码的地址不合法：{url}")


class RepoDependency(BaseModel):
    """源码依赖的另一个代码仓：编译前检出到指定目录（相对项目根目录，可以是子目录或 ../ 同级目录）。
    只用于编译和 L3 查阅，不在扫描范围内。url 可以是 git 地址，也可以是导入的代码（upload:<编号>）。"""

    url: str = Field(min_length=1)
    branch: str = Field(min_length=1)
    path: str = Field(min_length=1)          # 如 common-lib、libs/common、../common-lib

    @model_validator(mode="after")
    def _check_path(self) -> RepoDependency:
        path = PurePosixPath(self.path.strip())
        if path.is_absolute():
            raise ValueError(f"依赖仓的放置目录不能是绝对路径：{self.path}")
        parts = path.parts
        ups = len(parts) - len(list(dropwhile(lambda p: p == "..", parts)))
        if ups > 1 or ".." in parts[ups:] or not parts[ups:] or parts == (".",):
            raise ValueError(f"依赖仓的放置目录只能是项目根目录下的子目录，或 ../名称 这样的同级目录：{self.path}")
        self.path = str(path)
        _check_upload(self.url)
        self.branch = git.UPLOAD_BRANCH if git.is_upload(self.url) else self.branch.strip()
        return self


class Repo(BaseModel):
    """代码仓：地址、编译方式，以及默认用哪些检查主题、扫哪些目录（新建任务时可临时修改）。
    url 为 upload:<编号> 时代码来自导入（压缩包或目录），默认分支固定。"""

    name: str
    url: str = Field(min_length=1)
    default_branch: str = "master"
    build_command: str = ""        # 编译命令，如 mvn -q -DskipTests compile；SpotBugs 需要，为空则跳过 SpotBugs
    topics: list[str] = Field(default_factory=lambda: ["concurrency"])
    include: list[str] = Field(default_factory=list)    # 扫描目录，为空表示整仓
    exclude: list[str] = Field(default_factory=list)    # 排除目录，支持通配符，如 **/test/**
    # 代码浏览链接模板，用于从问题跳转到代码，如 https://git.example.com/g/r/blob/{commit}/{file}#L{line}
    browse_url: str = ""
    dependencies: list[RepoDependency] = Field(default_factory=list)   # 源码依赖的代码仓，编译前检出

    @model_validator(mode="after")
    def _check(self) -> Repo:
        _check_upload(self.url)
        if git.is_upload(self.url):
            self.default_branch = git.UPLOAD_BRANCH
        paths = [PurePosixPath(d.path) for d in self.dependencies]
        for i, a in enumerate(paths):
            for b in paths[i + 1:]:
                if a == b or a in b.parents or b in a.parents:
                    raise ValueError(f"依赖仓的放置目录不能重复或互相嵌套：{a}、{b}")
        return self


class ModelKey(BaseModel):
    """模型的一个 API Key。公司网关通常按 key 限并发，每个 key 单独设置忙时、闲时的并发数（忙时见 BUSY_HOURS），
    模型池按 key 分配调用，到点自动切换。"""

    name: str = Field(min_length=1, max_length=40)   # 便于识别，如 key-1、team-a
    api_key: str = ""              # 为空：codex / opencode 用 CLI 本机的登录；存在服务端，接口不返回
    busy: int = Field(default=2, ge=1, le=64)        # 忙时并发
    idle: int = Field(default=4, ge=1, le=64)        # 闲时并发
    enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: object) -> object:
        """旧版本只有一个并发数 concurrency，读取时作为忙时并发。"""
        if isinstance(data, dict) and "concurrency" in data:
            data = {**data, "busy": data.get("busy", data["concurrency"])}
            data.pop("concurrency")
        return data

    def limit(self, at: datetime | None = None) -> int:
        """某个时刻（默认现在）的并发数。"""
        return self.busy if is_busy(at) else self.idle


class ModelRoute(BaseModel):
    """模型：L2 / L3 调用的大模型，全局共用（不按代码仓绑定）。一个模型可以配多个 key，每个 key 有自己的并发数；
    模型池以“模型 × key”为单位分配：按优先级选，同级挑空闲并发最多的 key，满了溢出到下一级，
    调用失败换别的 key / 模型，连续失败的 key 冷却 5 分钟（见 util/llm.py ModelPool.call）。

    engine 为 chat 时调用 OpenAI 兼容接口（需要 base_url）；codex / opencode 时运行 Agent CLI，
    base_url 为空则用 CLI 本机的登录与配置（如 ~/.codex）。一个模型也没配时，L2、L3 都用本机 codex。
    """

    name: str
    use_for: Literal["l2", "l3"] = "l2"
    engine: Literal["chat", "codex", "opencode"] = "codex"
    model: str = ""                # 为空表示用 CLI 本机配置的默认模型（chat 必填）
    base_url: str = Field(default="", pattern=r"^(https?://\S+)?$")
    keys: list[ModelKey] = Field(default_factory=lambda: [ModelKey(name="key-1")], min_length=1)
    priority: int = Field(default=1, ge=1, le=9)   # 同一层有多个模型时数字小的优先，同级按空闲并发分配
    # 推理强度；"" 表示不传（模型或网关不支持该参数时选它，如 DeepSeek 不接受 medium）
    reasoning_effort: Literal["", "low", "medium", "high", "xhigh", "max"] = "high"
    timeout_minutes: int = Field(default=30, ge=1, le=240)     # 单次调用（Agent 为整个会话）最长时间

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: object) -> object:
        """兼容旧版本：每个模型只有一个 api_key 和 concurrency 时转成只有一个 key 的列表；
        use_for 曾是列表（可同时用于 L2、L3，启动时已拆分，见 seed.migrate_models），旧配置版本读取时取第一个。"""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if "keys" not in data and ("api_key" in data or "concurrency" in data):
            data["keys"] = [{"name": "key-1", "api_key": data.pop("api_key", ""),
                             "concurrency": data.pop("concurrency", 2)}]
        if isinstance(data.get("use_for"), list):
            data["use_for"] = (data["use_for"] or ["l2"])[0]
        return data

    @model_validator(mode="after")
    def _check(self) -> ModelRoute:
        names = [k.name for k in self.keys]
        if len(set(names)) != len(names):
            raise ValueError("key 的名称不能重复")
        if not any(k.enabled for k in self.keys):
            raise ValueError("至少启用一个 key")
        if self.engine == "chat":
            if not self.base_url or not self.model:
                raise ValueError("OpenAI 兼容接口需要填写网关地址和模型名")
            if self.use_for == "l3":
                raise ValueError("L3 需要自行查阅代码，只能用 codex / opencode")
        return self

    @property
    def active_keys(self) -> list[ModelKey]:
        return [k for k in self.keys if k.enabled]

    def capacity(self, at: datetime | None = None) -> int:
        """某个时刻（默认现在）所有启用的 key 的并发数之和。"""
        return sum(k.limit(at) for k in self.active_keys)

    @property
    def peak(self) -> int:
        """忙时、闲时中较大的并发数之和：线程数按它开，实际并发由模型池按当前时段限制。"""
        return sum(max(k.busy, k.idle) for k in self.active_keys)


KINDS: dict[str, tuple[str, type[BaseModel]]] = {
    "repo": ("代码仓", Repo),
    "topic": ("检查主题", Topic),
    "model": ("模型", ModelRoute),
}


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
        return sorted((r for r in self.models.values() if r.use_for == layer), key=lambda r: (r.priority, r.name))

    def repo(self, name: str) -> Repo:
        if name not in self.repos:
            raise KeyError(f"代码仓不存在：{name}")
        return self.repos[name]

    def rules(self, topics: list[str]) -> list[ResolvedRules]:
        """各主题中启用的规则；不存在的主题忽略。"""
        return [ResolvedRules(t, [r for r in t.l1_rules if r.enabled], [r for r in t.l2_rules if r.enabled])
                for t in (self.topics.get(name) for name in topics) if t is not None]
