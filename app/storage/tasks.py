"""扫描任务与执行事件。"""
from __future__ import annotations

import json

from ..domain.task import Task
from ..util import now_iso
from .db import Database


def _task(row) -> Task:
    data = dict(row)
    data["include"] = json.loads(data.pop("include_paths"))
    data["exclude"] = json.loads(data.pop("exclude_paths"))
    data["rulesets"] = json.loads(data["rulesets"])
    data.pop("cancel_requested", None)
    return Task.model_validate(data)


class TaskStore:
    def __init__(self, db: Database):
        self.db = db

    def create(self, task: Task) -> Task:
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO tasks (id, kind, repo, branch, commit_sha, base_branch, base_sha, include_paths,
                   exclude_paths, rulesets, config_revision, eval_batch, round, status, created_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (task.id, task.kind, task.repo, task.branch, task.commit_sha, task.base_branch, task.base_sha,
                 json.dumps(task.include),
                 json.dumps(task.exclude), json.dumps(task.rulesets), task.config_revision, task.eval_batch,
                 task.round, task.created_by, task.created_at),
            )
        return task

    def get(self, task_id: str) -> Task | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return _task(row) if row else None

    def list(self, limit: int = 100, batch: str | None = None) -> list[Task]:
        sql, args = "SELECT * FROM tasks", []
        if batch:
            sql, args = sql + " WHERE eval_batch = ?", [batch]
        with self.db.connect() as conn:
            rows = conn.execute(sql + " ORDER BY created_at DESC, round LIMIT ?", (*args, limit)).fetchall()
        return [_task(row) for row in rows]

    def batches(self, limit: int = 50) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """SELECT eval_batch AS batch, MIN(repo) AS repo, MIN(branch) AS branch, MIN(commit_sha) AS commit_sha,
                          MIN(config_revision) AS config_revision, COUNT(*) AS rounds, MIN(created_at) AS created_at,
                          SUM(status IN ('success', 'failed', 'cancelled')) AS finished
                   FROM tasks WHERE eval_batch IS NOT NULL GROUP BY eval_batch ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def claim_next(self) -> Task | None:
        """取最早的排队任务并置为执行中；多个工作线程并发调用也只会有一个拿到。"""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE status = 'pending' ORDER BY created_at, round LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE tasks SET status = 'running', started_at = ? WHERE id = ?", (now_iso(), row["id"]))
        return self.get(row["id"])

    def finish(self, task_id: str, status: str, error: str = "") -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE tasks SET status = ?, error = ?, finished_at = ? WHERE id = ?",
                (status, error[:4000], now_iso(), task_id),
            )

    def set_commit(self, task_id: str, sha: str, base_sha: str = "") -> None:
        with self.db.connect() as conn:
            conn.execute("UPDATE tasks SET commit_sha = ?, base_sha = ? WHERE id = ?", (sha, base_sha, task_id))

    def latest_full(self, repo: str, branch: str, before: str) -> Task | None:
        """增量扫描的基线：同一代码仓最近一次成功的全量扫描，优先同一分支。"""
        with self.db.connect() as conn:
            row = conn.execute(
                """SELECT * FROM tasks WHERE repo = ? AND kind = 'full' AND status = 'success' AND created_at <= ?
                   ORDER BY branch = ? DESC, finished_at DESC LIMIT 1""",
                (repo, before, branch),
            ).fetchone()
        return _task(row) if row else None

    def cancel(self, task_id: str) -> str | None:
        """排队中的直接取消；执行中的打上取消标记，由流水线在阶段间检查。返回取消后的状态。"""
        with self.db.transaction() as conn:
            row = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                return None
            if row["status"] == "pending":
                conn.execute(
                    "UPDATE tasks SET status = 'cancelled', finished_at = ? WHERE id = ?", (now_iso(), task_id)
                )
                return "cancelled"
            if row["status"] == "running":
                conn.execute("UPDATE tasks SET cancel_requested = 1 WHERE id = ?", (task_id,))
            return row["status"]

    def cancel_requested(self, task_id: str) -> bool:
        with self.db.connect() as conn:
            row = conn.execute("SELECT cancel_requested FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return bool(row and row[0])

    def recover(self) -> int:
        """服务重启后，把中断的执行中任务放回队列。"""
        with self.db.connect() as conn:
            return conn.execute(
                "UPDATE tasks SET status = 'pending', started_at = NULL WHERE status = 'running'"
            ).rowcount

    def add_event(self, task_id: str, stage: str, status: str, message: str = "",
                  duration: float | None = None) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO task_events (task_id, stage, status, message, duration, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, stage, status, message[:4000], duration, now_iso()),
            )

    def events(self, task_id: str) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT stage, status, message, duration, created_at FROM task_events WHERE task_id = ? ORDER BY id",
                (task_id,),
            ).fetchall()
        return [dict(row) for row in rows]
