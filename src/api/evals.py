"""评测：同一全量任务重复执行 N 轮，返回一致性、有效性、成本与 L4 建议。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import Field

from ..engine import evaluation
from ..model.task import Task
from ..util import git
from ..util.settings import new_id, now_iso
from .deps import AdminUser, CurrentUser, RuntimeDep
from .tasks import TaskCreate, resolve_request, schedule_time, task_name, task_options

router = APIRouter()


class EvalCreate(TaskCreate):
    rounds: int = Field(default=3, ge=2, le=10)


@router.get("/evals")
def list_evals(_: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    return runtime.tasks.batches()


@router.post("/evals")
def create_eval(body: EvalCreate, admin: AdminUser, runtime: RuntimeDep) -> dict:
    if body.kind != "full":
        raise HTTPException(422, "评测只支持全量扫描")
    request, revision = resolve_request(body, runtime)
    commit, data_dir = request.commit_sha, runtime.settings.data_dir
    if not commit:
        # 各轮必须扫同一个 commit，创建时就固定下来
        try:
            url = runtime.configs.snapshot(revision).repo(request.repo).url
            commit = git.latest_commit(url, request.branch, data_dir)
        except git.GitError as exc:
            raise HTTPException(422, f"无法解析分支 {request.branch}：{exc}") from exc
    dependencies = []
    for dep in request.dependencies:          # 依赖仓也固定到 commit，各轮编译同一份代码
        try:
            dependencies.append(dep | {"commit": git.latest_commit(dep["url"], dep["branch"], data_dir)})
        except git.GitError as exc:
            raise HTTPException(422, f"无法解析依赖仓 {dep['path']} 的分支 {dep['branch']}：{exc}") from exc
    batch, created_at, scheduled = new_id(), now_iso(), schedule_time(body.scheduled_at)
    name = task_name(request, "评测")
    for index in range(1, body.rounds + 1):
        runtime.tasks.create(Task(
            id=new_id(), repo=request.repo, branch=request.branch, commit_sha=commit, include=request.include,
            exclude=request.exclude, topics=request.topics, dependencies=dependencies, config_revision=revision,
            eval_batch=batch,
            round=index, created_by=admin["username"], created_at=created_at, scheduled_at=scheduled,
            name=name, **task_options(request),
        ))
    return {"batch": batch}


@router.get("/evals/{batch}")
def get_eval(batch: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    tasks = runtime.tasks.list(batch=batch, limit=100)
    if not tasks:
        raise HTTPException(404, "评测不存在")
    done = [t for t in tasks if t.status == "success"]
    ids = [t.id for t in done]
    issues = runtime.findings.issues_by_task(ids, light=True)
    l1, l2 = (runtime.findings.fingerprints_by_task(ids, layer) for layer in ("l1", "l2"))
    rounds = [evaluation.Round(issues.get(i, []), l1.get(i, set()), l2.get(i, set())) for i in ids]
    calls = runtime.findings.call_stats([t.id for t in tasks])
    return {"tasks": tasks, **evaluation.analyze(rounds, calls)}
