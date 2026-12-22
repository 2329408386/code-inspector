"""重复执行：同一配置版本、同一 commit，把同一个扫描任务跑 N 轮。"""
from __future__ import annotations

from ..domain.task import Task
from ..storage.tasks import TaskStore
from ..util import new_id, now_iso


def create_batch(tasks: TaskStore, *, repo: str, branch: str, commit_sha: str, include: list[str],
                 exclude: list[str], rulesets: list[str], config_revision: int, rounds: int,
                 created_by: str) -> str:
    batch = new_id()
    created_at = now_iso()
    for index in range(1, rounds + 1):
        tasks.create(Task(
            id=new_id(), repo=repo, branch=branch, commit_sha=commit_sha, include=include, exclude=exclude,
            rulesets=rulesets, config_revision=config_revision, eval_batch=batch, round=index,
            created_by=created_by, created_at=created_at,
        ))
    return batch
