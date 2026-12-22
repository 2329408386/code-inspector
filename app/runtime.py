"""运行时：组装各组件，启动工作线程执行扫描任务。"""
from __future__ import annotations

import logging
import threading

from .llm.registry import ModelPool
from .pipeline.context import Cancelled, Context
from .pipeline.runner import PipelineRunner
from .seed import seed_topics
from .settings import Settings
from .storage.configs import ConfigStore
from .storage.db import Database
from .storage.findings import FindingStore
from .storage.tasks import TaskStore
from .storage.users import UserStore

LOGGER = logging.getLogger(__name__)
POLL_SECONDS = 2.0


class Runtime:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.db = Database(settings.db_path)
        self.users = UserStore(self.db)
        self.configs = ConfigStore(self.db)
        self.tasks = TaskStore(self.db)
        self.findings = FindingStore(self.db)
        self.runner = PipelineRunner(self.tasks, self.findings)
        self.pool = ModelPool(settings)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        self.db.migrate()
        seed_topics(self.configs, self.settings.topics_dir)
        if self.users.count() == 0 and self.settings.admin_password:
            self.users.create(self.settings.admin_username, self.settings.admin_password, "admin")
            LOGGER.info("已创建初始管理员 %s", self.settings.admin_username)
        recovered = self.tasks.recover()
        if recovered:
            LOGGER.info("重新排队 %d 个中断的任务", recovered)
        for index in range(self.settings.workers):
            thread = threading.Thread(target=self._work, name=f"worker-{index}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=5)

    def _work(self) -> None:
        while not self._stop.is_set():
            task = self.tasks.claim_next()
            if task is None:
                self._stop.wait(POLL_SECONDS)
                continue
            self.execute(task.id)

    def execute(self, task_id: str) -> None:
        task = self.tasks.get(task_id)

        def baseline() -> set[str] | None:
            base = self.tasks.latest_full(task.repo, task.base_branch, task.created_at)
            return self.findings.fingerprints(base.id) if base else None

        ctx = Context(
            task=task, config=self.configs.snapshot(task.config_revision), settings=self.settings,
            work_root=self.settings.data_dir / "runs" / task.id, pool=self.pool,
            cancelled=lambda: self.tasks.cancel_requested(task.id),
            record_call=lambda **call: self.findings.record_call(task.id, **call),
            baseline=baseline,
        )
        try:
            self.runner.run(ctx)
        except Cancelled:
            self.tasks.finish(task.id, "cancelled")
        except Exception as exc:
            LOGGER.exception("任务失败 task=%s", task.id)
            self.tasks.finish(task.id, "failed", f"{type(exc).__name__}: {exc}")
        else:
            self.tasks.finish(task.id, "success")
