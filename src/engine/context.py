"""流水线的共享上下文、阶段接口，以及各阶段共用的模型调用。

每个阶段实现 Stage.run(ctx) -> str，返回一句话结果记入任务事件。
L2、L3 都通过 ask() 调用模型：经模型池分配，输出不合法时在同一模型上追加提示重试一次，每次调用记入 model_calls。
成功的结果缓存在任务目录下：服务重启后任务从头重跑时，已完成的调用直接复用，不再请求模型。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, TypeVar

from ..model.config import ModelRoute, Repo, ResolvedRules, Snapshot
from ..model.task import Candidate, Issue, Task
from ..model.topic import L2Rule
from ..util import agent, llm
from ..util.llm import Gateway, ModelPool, ModelTimeout, ModelUnavailable, Reply
from ..util.proc import Cancelled as Cancelled  # 各阶段从这里引用
from ..util.settings import Settings

T = TypeVar("T")


class StageSkipped(Exception):
    """阶段无事可做或条件不满足时抛出，流水线继续执行后续阶段。"""


@dataclass
class Slice:
    """一次 L2 调用看到的代码：一个完整的文件、一个文件的一部分（part），或合并的多个小文件（files）。"""

    file: str
    language: str
    topic: str
    code: str                                         # 带行号的代码（原文件行号）
    l2_rules: list[L2Rule]
    files: list[str] = field(default_factory=list)   # 合并切片中的全部文件；单文件切片为空
    part: str = ""                                    # 拆分切片的序号，如 2/3

    @property
    def label(self) -> str:
        if self.files:
            return f"{self.file} 等 {len(self.files)} 个文件"
        return f"{self.file}#{self.part}" if self.part else self.file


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
    progress: Callable[..., None] = lambda stage, done, total, note="": None   # 阶段进度（L2、L3 页面进度条）
    baseline: Callable[[], set[str] | None] = lambda: None   # 增量扫描的基线指纹（上次全量）
    rejected: Callable[[], dict[str, str]] = dict     # 同一代码仓中最近被人工驳回的问题：指纹 → 代码快照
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

    def rules(self) -> list[ResolvedRules]:
        """本任务各检查主题中启用的规则。"""
        return self.config.rules(self.task.topics)

    def routes(self, layer: str) -> list[ModelRoute]:
        """某层参与的模型：任务选了模型的只用选中的，没选的用该层全部；配置中心一个也没配时用本机 codex。"""
        routes = self.config.routes(layer)
        chosen = set(self.task.models.get(layer) or [])
        if chosen:
            routes = [r for r in routes if r.name in chosen] or routes     # 选中的模型都被删了时退回全部
        return routes or [ModelRoute(name="codex-local", engine="codex")]

    def counter(self, stage: str, total: int, note: str = "") -> Callable[[T], T]:
        """返回一个计数函数：线程池中每完成一项调用一次（原样返回参数），更新阶段进度 done / total；
        note 说明总数怎么来的（如 L2 的“片数 × 规则批数 × 扫描次数”）。"""
        done = 0
        lock = threading.Lock()
        self.progress(stage, 0, total, note)

        def tick(value: T) -> T:
            nonlocal done
            with lock:
                done += 1
                self.progress(stage, done, total, note)
            return value
        return tick

    def capacity(self, layer: str) -> int:
        """L2 / L3 的线程数：某层所有模型、所有启用的 key 的并发数之和（忙时、闲时取大的），key 越多并行度越高；
        当前时段的实际并发由模型池限制。"""
        return sum(route.peak for route in self.routes(layer))

    def read(self, path: str) -> str:
        assert self.workdir is not None
        return (self.workdir / path).read_text(encoding="utf-8", errors="replace")


class Stage(ABC):
    name: str
    title: str

    @abstractmethod
    def run(self, ctx: Context) -> str:
        """执行本阶段，返回一句话结果，记入任务事件。"""


# ---------------------------------------------------------------- 模型调用

class Invoke(Protocol):
    def __call__(self, route: ModelRoute, gateway: Gateway, prompt: str, *, system: str, workdir: Path,
                 log_prefix: Path, cancelled: Callable[[], bool], timeout: float) -> Reply: ...


def invoke(route: ModelRoute, gateway: Gateway, prompt: str, *, system: str, workdir: Path, log_prefix: Path,
           cancelled: Callable[[], bool], timeout: float) -> Reply:
    """按引擎调用一次模型：chat 走 OpenAI 兼容对话接口；codex / opencode 在 workdir 中运行 Agent（system 拼在最前）。"""
    if route.engine == "chat":
        return llm.complete(gateway, route.model, system, prompt, timeout, cancelled)
    return agent.run(route, gateway, workdir, f"{system}\n\n{prompt}" if system else prompt, log_prefix,
                     cancelled, timeout)


def ask(ctx: Context, call: Invoke, *, layer: str, label: str, log_name: str, prompt: str, parse: Callable[[str], T],
        retry_hint: str, system: str = "", raise_timeout: bool = False, cache_key: str = "") -> tuple[str, T | None]:
    """经模型池调用某层的模型，返回 (实际使用的模型名, parse 的结果)。

    parse 抛 ValueError 表示输出不合法：在同一模型上追加 retry_hint 重试一次，仍不合法返回 None。
    调用本身失败（ModelUnavailable）由模型池换下一个模型；全部失败时抛出。单次超时按模型的 timeout_minutes。
    raise_timeout：Agent 没做完就超时（ModelTimeout）时不换模型、直接抛出，供能缩小任务的调用方处理。
    合法的结果按 cache_key（默认 log_name）+ 提示词缓存，命中时重放当时的调用记录；
    cache_key 区分同一提示词的多次扫描，不随派发顺序变化，任务中断后重跑时已完成的调用不再重复。
    """
    digest = hashlib.sha1(f"{system}\n{prompt}".encode()).hexdigest()[:16]
    cache = ctx.work_root / layer / "cache" / f"{cache_key or log_name}-{digest}.json"
    if cache.exists():
        saved = json.loads(cache.read_text(encoding="utf-8"))
        ctx.record_call(**saved["record"])
        return saved["model"], parse(saved["text"])

    def attempt(route: ModelRoute, gateway: Gateway) -> T | None:
        slot = (gateway.slot or route.name).replace("/", "_")
        for n in (1, 2):
            started = time.monotonic()
            record = dict(layer=layer, label=label, route=gateway.slot or route.name, engine=route.engine,
                          model=route.model)
            try:
                reply = call(route, gateway, prompt + (retry_hint if n > 1 else ""), system=system,
                             workdir=ctx.workdir, log_prefix=ctx.work_root / layer / f"{log_name}-{slot}-{n}",
                             cancelled=ctx.cancelled, timeout=route.timeout_minutes * 60)
            except ModelUnavailable as exc:
                ctx.record_call(**record, ok=False, error=str(exc), duration=time.monotonic() - started)
                if isinstance(exc, ModelTimeout) and not raise_timeout:
                    raise ModelUnavailable(str(exc)) from exc
                raise
            try:
                value, error = parse(reply.text), ""
            except ValueError as exc:
                value, error = None, f"输出不合法：{exc}"
            record |= dict(ok=value is not None, error=error, input_tokens=reply.input_tokens,
                           output_tokens=reply.output_tokens, duration=time.monotonic() - started)
            ctx.record_call(**record)
            if value is not None:
                _save(cache, {"model": route.model or route.name, "text": reply.text, "record": record})
                return value
        return None

    route, value = ctx.pool.call(ctx.routes(layer), attempt, ctx.cancelled)
    return route.model or route.name, value


def _save(path: Path, data: dict) -> None:
    """先写临时文件再改名：进程中途被杀时不会留下半个缓存文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".part")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)
