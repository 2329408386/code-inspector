"""流水线的共享上下文与阶段接口。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..domain.config import ResolvedRules, Snapshot
from ..domain.finding import Candidate, Issue
from ..domain.task import Task
from ..domain.topic import L2Rule
from ..languages import Unit
from ..settings import Settings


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


@dataclass
class Context:
    task: Task
    config: Snapshot
    settings: Settings
    work_root: Path                                   # 本任务的中间文件目录
    cancelled: Callable[[], bool] = lambda: False
    workdir: Path | None = None                       # 代码 worktree
    files: list[str] = field(default_factory=list)   # 扫描范围内的文件
    slices: list[Slice] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    cleanups: list[Callable[[], None]] = field(default_factory=list)

    def rules_for(self, path: str) -> list[ResolvedRules]:
        return self.config.resolve(self.task.repo, path, self.task.rulesets)

    def read(self, path: str) -> str:
        assert self.workdir is not None
        return (self.workdir / path).read_text(encoding="utf-8", errors="replace")


class Stage(ABC):
    name: str
    title: str

    @abstractmethod
    def run(self, ctx: Context) -> str:
        """执行本阶段，返回一句话结果，记入任务事件。"""
