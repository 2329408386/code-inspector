"""评测：重复执行同一任务 N 轮，计算一致性和有效性。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import Field

from ..evaluation import metrics
from ..evaluation.repeat import create_batch
from ..vcs import git
from .deps import AdminUser, CurrentUser, RuntimeDep
from .tasks import TaskCreate, resolve_request

router = APIRouter(prefix="/api/evals", tags=["evals"])


class EvalCreate(TaskCreate):
    rounds: int = Field(default=3, ge=2, le=10)


@router.get("")
def list_batches(_: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    return runtime.tasks.batches()


@router.post("")
def create(body: EvalCreate, admin: AdminUser, runtime: RuntimeDep) -> dict:
    request, revision = resolve_request(body, runtime)
    commit = request.commit_sha
    if not commit:
        # 各轮必须扫同一个 commit，创建时就固定下来
        try:
            commit = git.ls_remote(runtime.configs.snapshot(revision).repo(request.repo).url, request.branch)
        except git.GitError as exc:
            raise HTTPException(422, f"无法解析分支 {request.branch}：{exc}") from exc
    batch = create_batch(
        runtime.tasks, repo=request.repo, branch=request.branch, commit_sha=commit, include=request.include,
        exclude=request.exclude, rulesets=request.rulesets, config_revision=revision, rounds=body.rounds,
        created_by=admin["username"],
    )
    return {"batch": batch}


@router.get("/{batch}")
def get_batch(batch: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    tasks = runtime.tasks.list(batch=batch, limit=100)
    if not tasks:
        raise HTTPException(404, "评测不存在")
    done = [t for t in tasks if t.status == "success"]
    issues = [i for t in done for i in runtime.findings.issues(t.id)]
    return {
        "tasks": tasks,
        "consistency": metrics.consistency([runtime.findings.fingerprints(t.id) for t in done]),
        "rules": metrics.rule_effectiveness(issues),
        "l3_accuracy": metrics.l3_accuracy(issues),
    }
