"""运行时：组装存储、模型路由池与流水线，用工作线程执行排队的扫描任务。"""
from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..model.config import ModelKey, ModelRoute
from ..model.seed import migrate_models, seed_topics
from ..model.store import ConfigStore, Database, FindingStore, TaskStore, UserStore
from ..util import agent, git
from ..util.llm import ModelCancelled, ModelPool, ModelUnavailable
from ..util.settings import Settings
from .context import Cancelled, Context, Stage, StageSkipped, invoke
from .dedup import DedupStage, snippet
from .l1_scan import L1Stage
from .l2_scan import L2Stage
from .l3_judge import L3Stage
from .prepare import PrepareStage
from .slicing import SliceStage

LOGGER = logging.getLogger(__name__)
POLL_SECONDS = 2.0
CLEANUP_SECONDS = 3600         # 多久清理一次过期的中间文件
PROBE_PROMPT = "这是一次连通性测试，不需要查看任何文件，直接回复 OK 两个字母。"
PROBE_TIMEOUT = 180


def default_stages() -> list[Stage]:
    return [PrepareStage(), L1Stage(), SliceStage(), L2Stage(), DedupStage(), L3Stage()]


class PipelineRunner:
    """按顺序执行各阶段，记录事件和耗时；无论成败都保存已有结果并清理 worktree。"""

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
                if stage.name in ("l2", "l3"):         # 记录任务在用哪些模型，配置中心显示
                    ctx.pool.attach(task_id, ctx.routes(stage.name))
                try:
                    message, status = stage.run(ctx) or "", "success"
                except StageSkipped as exc:
                    message, status = str(exc), "skipped"
                finally:
                    ctx.pool.detach(task_id)
                self.tasks.add_event(task_id, stage.name, status, message, round(time.monotonic() - started, 2))
                if ctx.task.commit_sha:
                    self.tasks.set_commit(task_id, ctx.task.commit_sha, ctx.task.base_sha, ctx.task.dependencies,
                                          ctx.task.scope)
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


class Runtime:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.db = Database(settings.db_path)
        self.users = UserStore(self.db)
        self.configs = ConfigStore(self.db)
        self.tasks = TaskStore(self.db)
        self.findings = FindingStore(self.db)
        self.runner = PipelineRunner(self.tasks, self.findings)
        self.pool = ModelPool()
        self._stop = threading.Event()
        self.progress: dict[str, dict] = {}         # 执行中任务的阶段进度，只在内存中（任务结束即删除）
        self._cancels: dict[str, threading.Event] = {}   # 执行中任务的取消信号：各阶段随时检查，不用查库
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        self.db.migrate()
        seed_topics(self.configs, self.settings.topics_dir)
        migrate_models(self.configs)
        admin = self.settings.admin
        if self.users.count() == 0 and admin.password:
            self.users.create(admin.username, admin.password, "admin")
            LOGGER.info("已创建初始管理员 %s", admin.username)
        recovered = self.tasks.recover()
        if recovered:
            LOGGER.info("重新排队 %d 个中断的任务", recovered)
        # 只有一个工作线程：同一时间只执行一个任务（模型 key 的并发有限，多个任务同时跑只会互相抢），其余排队
        targets = [self._work, self._housekeep] if self.settings.worker else []
        for index, target in enumerate(targets):
            thread = threading.Thread(target=target, name=f"{target.__name__.lstrip('_')}-{index}", daemon=True)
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

    def _housekeep(self) -> None:
        while True:
            if removed := self.cleanup_runs():
                LOGGER.info("已清理 %d 个任务的中间文件（结束超过 %d 天）", removed, self.settings.keep_runs_days)
            if self._stop.wait(CLEANUP_SECONDS):
                return

    def cleanup_runs(self) -> int:
        """删除结束超过 keep_runs_days 天的任务在 data/runs 下的中间文件，返回清理的任务数。"""
        days = self.settings.keep_runs_days
        if not days:
            return 0
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
        runs = self.settings.data_dir / "runs"
        expired = [runs / task_id for task_id in self.tasks.finished_before(cutoff) if (runs / task_id).exists()]
        for path in expired:
            shutil.rmtree(path, ignore_errors=True)
        return len(expired)

    def delete_task(self, task_id: str) -> bool:
        """删除已结束的任务及其中间文件；排队中、执行中的不能删（先停止）。"""
        if not self.tasks.delete(task_id):
            return False
        for path in (self.settings.data_dir / "runs" / task_id, self.settings.data_dir / "worktrees" / task_id):
            shutil.rmtree(path, ignore_errors=True)
        return True

    def probe_model(self, route: ModelRoute) -> dict:
        """检查模型是否可用：每个启用的 key 并行发一条最简单的请求，返回每个 key 是否成功、耗时和回复（或错误）。
        成功的 key 清除冷却状态。"""
        def probe(key: ModelKey) -> dict:
            started = time.monotonic()
            gateway = ModelPool.gateway(route, key)
            try:
                with tempfile.TemporaryDirectory(prefix="probe-") as tmp:
                    text = invoke(route, gateway, PROBE_PROMPT, system="", workdir=Path(tmp),
                                  log_prefix=Path(tmp) / "logs" / "probe", cancelled=lambda: False,
                                  timeout=PROBE_TIMEOUT).text
            except (ModelUnavailable, ModelCancelled) as exc:
                return {"key": key.name, "ok": False, "seconds": round(time.monotonic() - started, 1),
                        "error": str(exc)[:1000]}
            self.pool.report(gateway.slot, None)
            return {"key": key.name, "ok": True, "seconds": round(time.monotonic() - started, 1),
                    "reply": text.strip()[:200]}

        keys = route.active_keys
        with ThreadPoolExecutor(len(keys)) as pool:
            results = list(pool.map(probe, keys))
        cli = "" if route.engine == "chat" else agent.describe(route.engine)
        return {"ok": all(r["ok"] for r in results), "results": results, "cli": cli}

    def execute(self, task_id: str) -> None:
        task = self.tasks.get(task_id)

        def baseline() -> set[str] | None:
            base = self.tasks.latest_full(task.repo, task.base_branch, task.created_at)
            return self.findings.fingerprints(base.id) if base else None

        try:
            config = self.configs.snapshot(task.config_revision, task.topic_revisions)
        except KeyError as exc:
            self.tasks.finish(task.id, "failed", str(exc))
            return
        cancel = self._cancels[task.id] = threading.Event()
        if self.tasks.cancel_requested(task.id):      # 开始前就点了停止
            cancel.set()
        ctx = Context(
            task=task, config=config, settings=self.settings,
            work_root=self.settings.data_dir / "runs" / task.id, pool=self.pool,
            cancelled=cancel.is_set,
            record_call=lambda **call: self.findings.record_call(task.id, **call),
            progress=lambda stage, done, total, note="": self.progress.__setitem__(
                task.id, {"stage": stage, "done": done, "total": total, "note": note}),
            baseline=baseline, rejected=lambda: self.findings.rejected(task.repo),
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
        finally:
            self.progress.pop(task.id, None)
            self._cancels.pop(task.id, None)

    def review(self, task_id: str, fingerprint: str, decision: str, reason: str, comment: str,
               reviewer: str) -> bool:
        """记录人工结论；驳回时从镜像读出该任务那次 commit 的代码，记下问题所在行的快照。问题不存在时返回 False。"""
        location = self.findings.issue_location(task_id, fingerprint)
        if location is None:
            return False
        repo, file, line = location
        code = ""
        task = self.tasks.get(task_id)
        if decision == "rejected" and task and task.commit_sha:
            try:
                mirror = git.mirror_path(self.configs.snapshot(task.config_revision).repo(repo).url,
                                         self.settings.data_dir)
                code = git.read_files(mirror, task.commit_sha, [file]).get(file, "")
            except (KeyError, git.GitError) as exc:
                LOGGER.warning("读取代码快照失败 task=%s file=%s: %s", task_id, file, exc)
        self.findings.add_review(repo, fingerprint, decision, reason, comment, reviewer, file,
                                 snippet(code.splitlines(), line) if code else "")
        return True

    def cancel(self, task_id: str) -> str | None:
        """停止任务：排队中的直接取消；执行中的记下取消标记（持久化），并通知正在执行的阶段立即停下——
        结束正在运行的编译、工具、git 和 Agent 进程，放弃等待中的模型回复，排队等并发的调用立即退出。"""
        status = self.tasks.cancel(task_id)
        if status == "running" and (event := self._cancels.get(task_id)):
            event.set()
            self.pool.wake()
        return status
