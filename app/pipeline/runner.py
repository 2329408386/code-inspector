"""按顺序执行各阶段，记录事件和耗时；无论成败都保存已有结果并清理 worktree。"""
from __future__ import annotations

import logging
import time

from ..storage.findings import FindingStore
from ..storage.tasks import TaskStore
from .context import Cancelled, Context, Stage, StageSkipped
from .dedup import DedupStage
from .l1_tools import L1Stage
from .l2_llm import L2Stage
from .l3_agent import L3Stage
from .prepare import PrepareStage
from .slicing import SliceStage

LOGGER = logging.getLogger(__name__)


def default_stages() -> list[Stage]:
    return [PrepareStage(), L1Stage(), SliceStage(), L2Stage(), DedupStage(), L3Stage()]


class PipelineRunner:
    def __init__(self, tasks: TaskStore, findings: FindingStore, stages: list[Stage] | None = None):
        self.tasks = tasks
        self.findings = findings
        self.stages = stages if stages is not None else default_stages()

    def run(self, ctx: Context) -> None:
        task_id = ctx.task.id
        stage: Stage | None = None
        try:
            for stage in self.stages:
                if ctx.cancelled():
                    raise Cancelled
                started = time.monotonic()
                try:
                    message, status = stage.run(ctx) or "", "success"
                except StageSkipped as exc:
                    message, status = str(exc), "skipped"
                self.tasks.add_event(task_id, stage.name, status, message, round(time.monotonic() - started, 2))
                if ctx.task.commit_sha:
                    self.tasks.set_commit(task_id, ctx.task.commit_sha, ctx.task.base_sha)
        except Cancelled:
            self.tasks.add_event(task_id, stage.name if stage else "-", "cancelled", "已取消")
            raise
        except Exception as exc:
            self.tasks.add_event(task_id, stage.name if stage else "-", "failed", f"{type(exc).__name__}: {exc}")
            raise
        finally:
            self.findings.save(task_id, ctx.candidates, ctx.issues)
            for cleanup in reversed(ctx.cleanups):
                try:
                    cleanup()
                except Exception:
                    LOGGER.exception("清理失败 task=%s", task_id)
