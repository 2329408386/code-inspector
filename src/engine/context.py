"""流水线的共享上下文与阶段接口。每个阶段实现 Stage.run(ctx) -> str，返回一句话结果记入任务事件。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..model.config import ModelRoute, Repo, ResolvedRules, Snapshot
from ..model.task import Candidate, Issue, Task
from ..model.topic import L2Rule
from ..util.lang import Unit
from ..util.llm import ModelPool
from ..util.settings import Settings


class StageSkipped(Exception):
    """阶段无事可做或条件不满足时抛出，流水线继续执行后续阶段。"""


class Cancelled(Exception):
    pass


@dataclass
class Slice:
    file: str
    language: str
    topic: str
    unit: Unit
    l2_rules: list[L2Rule]


def _no_record(**_: object) -> None:
    return None


@dataclass
class Context:
    task: Task
    config: Snapshot
    settings: Settings
    work_root: Path                                   # 本任务的中间文件目录
    pool: ModelPool
    cancelled: Callable[[], bool] = lambda: False
    record_call: Callable[..., None] = _no_record     # 记录一次模型调用（层、路由、token、耗时……）
    baseline: Callable[[], set[str] | None] = lambda: None   # 增量扫描的基线指纹（上次全量）
    workdir: Path | None = None                       # 代码 worktree
    files: list[str] = field(default_factory=list)   # 扫描范围内的文件
    changed: list[str] = field(default_factory=list) # 增量扫描：改动的文件（files 中其余为调用方）
    slices: list[Slice] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    cleanups: list[Callable[[], None]] = field(default_factory=list)

    @property
    def repo(self) -> Repo:
        return self.config.repo(self.task.repo)

    def rules_for(self, path: str) -> list[ResolvedRules]:
        return self.config.resolve(self.task.repo, path, self.task.rulesets)

    def routes(self, layer: str) -> list[ModelRoute]:
        """某层的模型路由；未配置时兜底：L2 用 config.json 的 llm，L3 用本机 codex。"""
        routes = self.config.routes(layer, self.task.repo)
        if routes:
            return routes
        if layer == "l2" and self.settings.llm.base_url and self.settings.llm.model:
            return [ModelRoute(name="config-llm", engine="chat", model=self.settings.llm.model)]
        if layer == "l3":
            return [ModelRoute(name="codex-local", engine="codex")]
        return []

    def read(self, path: str) -> str:
        assert self.workdir is not None
        return (self.workdir / path).read_text(encoding="utf-8", errors="replace")


class Stage(ABC):
    name: str
    title: str

    @abstractmethod
    def run(self, ctx: Context) -> str:
        """执行本阶段，返回一句话结果，记入任务事件。"""
