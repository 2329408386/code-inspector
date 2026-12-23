"""扫描任务（管理员新建、取消，登录用户查看）与人工判断（登录用户提交，结论按指纹记录，跨轮次、跨版本复用）。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..engine.runtime import Runtime
from ..model.task import Task
from ..util.settings import new_id, now_iso
from .deps import AdminUser, CurrentUser, RuntimeDep

router = APIRouter()


class TaskCreate(BaseModel):
    kind: Literal["full", "incremental"] = "full"
    preset: str = ""               # 扫描模板名；填写后用模板补全未填写的字段
    repo: str = ""
    branch: str = ""               # 增量扫描时为 MR 源分支
    commit_sha: str = ""
    base_branch: str = ""          # 增量扫描：MR 目标分支
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    rulesets: list[str] = Field(default_factory=list)


def resolve_request(body: TaskCreate, runtime: Runtime) -> tuple[TaskCreate, int]:
    """用扫描模板和代码仓默认值补全请求，返回补全后的请求与当前配置版本号。"""
    snapshot = runtime.configs.snapshot()
    if body.preset:
        preset = snapshot.presets.get(body.preset)
        if preset is None:
            raise HTTPException(404, f"扫描模板不存在：{body.preset}")
        body = body.model_copy(update={
            "repo": body.repo or preset.repo, "branch": body.branch or preset.branch,
            "include": body.include or preset.include, "exclude": body.exclude or preset.exclude,
        })
    if not body.repo:
        raise HTTPException(422, "请选择代码仓")
    try:
        repo = snapshot.repo(body.repo)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if body.kind == "incremental" and not body.base_branch:
        raise HTTPException(422, "增量扫描需要填写目标分支")
    unknown = [r for r in body.rulesets if r not in snapshot.rulesets]
    if unknown:
        raise HTTPException(404, f"规则集不存在：{', '.join(unknown)}")
    return body.model_copy(update={"branch": body.branch or repo.default_branch}), snapshot.revision


@router.get("/tasks")
def list_tasks(_: CurrentUser, runtime: RuntimeDep, batch: str | None = None) -> list[Task]:
    return runtime.tasks.list(batch=batch)


@router.post("/tasks")
def create_task(body: TaskCreate, admin: AdminUser, runtime: RuntimeDep) -> Task:
    body, revision = resolve_request(body, runtime)
    task = Task(
        id=new_id(), kind=body.kind, repo=body.repo, branch=body.branch, commit_sha=body.commit_sha,
        base_branch=body.base_branch, include=body.include, exclude=body.exclude, rulesets=body.rulesets,
        config_revision=revision, created_by=admin["username"], created_at=now_iso(),
    )
    return runtime.tasks.create(task)


@router.get("/tasks/{task_id}")
def get_task(task_id: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    task = runtime.tasks.get(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    repo = runtime.configs.snapshot(task.config_revision).repos.get(task.repo)
    return {"task": task, "events": runtime.tasks.events(task_id), "counts": runtime.findings.counts(task_id),
            "calls": runtime.findings.call_stats([task_id]), "browse_url": repo.browse_url if repo else ""}


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str, _: AdminUser, runtime: RuntimeDep) -> dict:
    status = runtime.tasks.cancel(task_id)
    if status is None:
        raise HTTPException(404, "任务不存在")
    return {"status": status}


@router.get("/tasks/{task_id}/issues")
def task_issues(task_id: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    return runtime.findings.issues(task_id)


class ReviewRequest(BaseModel):
    decision: Literal["confirmed", "rejected"]
    reason: str = ""
    comment: str = ""


@router.post("/issues/{fingerprint}/review")
def review_issue(fingerprint: str, body: ReviewRequest, user: CurrentUser, runtime: RuntimeDep) -> dict:
    if body.decision == "rejected" and not body.reason:
        raise HTTPException(422, "驳回时请选择原因")
    try:
        runtime.findings.add_review(fingerprint, body.decision, body.reason, body.comment, user["username"])
    except KeyError as exc:
        raise HTTPException(404, "问题不存在") from exc
    return {"ok": True}
