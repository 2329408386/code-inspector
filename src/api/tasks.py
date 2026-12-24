"""扫描任务（管理员新建、取消，登录用户查看）与人工判断（登录用户提交，结论按指纹记录，跨轮次、跨版本复用）。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..engine import evaluation
from ..engine.estimate import History, estimate
from ..engine.prepare import in_scope
from ..engine.runtime import Runtime
from ..model.task import Layers, Slicing, Task
from ..util import git
from ..util.lang import for_file
from ..util.settings import new_id, now_iso
from .deps import AdminUser, CurrentUser, RuntimeDep

router = APIRouter()


class TaskCreate(BaseModel):
    kind: Literal["full", "incremental"] = "full"
    repo: str
    branch: str = ""               # 为空用代码仓默认分支；增量扫描时为 MR 源分支
    commit_sha: str = ""
    base_branch: str = ""          # 增量扫描：MR 目标分支
    # 以下不传时用代码仓的默认值
    include: list[str] | None = None
    exclude: list[str] | None = None
    topics: list[str] | None = None
    scheduled_at: datetime | None = None   # 定时扫描的开始时间（带时区）；为空或已过去则立即执行
    # 依赖仓的分支，按放置目录指定，只对这次任务生效；不传的用代码仓配置的分支
    dependency_branches: dict[str, str] = Field(default_factory=dict)
    dependencies: list[dict[str, str]] = Field(default_factory=list, exclude=True)   # 补全后填入，不接受外部传入
    layers: Layers = "auto"
    topic_revisions: dict[str, int] = Field(default_factory=dict)   # 检查主题 → 版本号；不填用最新版本
    slicing: Slicing = Field(default_factory=Slicing)


def schedule_time(value: datetime | None) -> str | None:
    """开始时间转成 UTC ISO 字符串（与 now_iso 同格式，可直接比较）；已过去的视为立即执行。"""
    if value is None:
        return None
    if value.tzinfo is None:
        raise HTTPException(422, "开始时间需要带时区")
    text = value.astimezone(UTC).replace(microsecond=0).isoformat()
    return text if text > now_iso() else None


def resolve_request(body: TaskCreate, runtime: Runtime) -> tuple[TaskCreate, int]:
    """用代码仓的默认值补全请求，返回补全后的请求与当前配置版本号。"""
    snapshot = runtime.configs.snapshot()
    try:
        repo = snapshot.repo(body.repo)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    if body.kind == "incremental" and not body.base_branch:
        raise HTTPException(422, "增量扫描需要填写目标分支")
    unknown_deps = set(body.dependency_branches) - {d.path for d in repo.dependencies}
    if unknown_deps:
        raise HTTPException(422, f"代码仓没有这些依赖目录：{', '.join(sorted(unknown_deps))}")
    body = body.model_copy(update={
        "dependencies": [{"url": d.url, "path": d.path,
                          "branch": (body.dependency_branches.get(d.path) or "").strip() or d.branch}
                         for d in repo.dependencies],
        "branch": body.branch or repo.default_branch,
        "include": repo.include if body.include is None else body.include,
        "exclude": repo.exclude if body.exclude is None else body.exclude,
        "topics": repo.topics if body.topics is None else body.topics,
    })
    unknown = [name for name in body.topics if name not in snapshot.topics]
    if unknown:
        raise HTTPException(404, f"检查主题不存在：{', '.join(unknown)}")
    if not body.topics:
        raise HTTPException(422, "请至少选择一个检查主题")
    pins = {name: rev for name, rev in body.topic_revisions.items() if name in body.topics and rev}
    try:
        pinned = runtime.configs.snapshot(snapshot.revision, pins)
    except KeyError as exc:
        raise HTTPException(404, str(exc).strip("'")) from exc
    rules = pinned.rules(body.topics)
    for layer, title in (("l1", "L1"), ("l2", "L2")):
        if body.layers in (layer, "both") and not any(getattr(r, layer) for r in rules):
            raise HTTPException(422, f"所选检查主题（及版本）没有启用的 {title} 规则，不能选择跑 {title}")
    return body.model_copy(update={"topic_revisions": pins}), snapshot.revision


def task_options(body: TaskCreate) -> dict:
    """新建任务（扫描、评测）时从请求带过去的选项。"""
    return {"layers": body.layers, "topic_revisions": body.topic_revisions, "slicing": body.slicing}


@router.get("/tasks")
def list_tasks(_: CurrentUser, runtime: RuntimeDep, repo: str = "", status: str = "", kind: str = "",
               created_by: str = "", topic: str = "", page: int = Query(1, ge=1),
               page_size: int = Query(20, ge=1, le=200)) -> dict:
    """任务列表：按代码仓、状态、类型（full / incremental / eval）、创建人、检查主题筛选，分页；附全部任务的概况。"""
    items, total = runtime.tasks.search(repo=repo, status=status, kind=kind, created_by=created_by, topic=topic,
                                        offset=(page - 1) * page_size, limit=page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size, "summary": runtime.tasks.summary()}


@router.post("/tasks")
def create_task(body: TaskCreate, admin: AdminUser, runtime: RuntimeDep) -> Task:
    body, revision = resolve_request(body, runtime)
    task = Task(
        id=new_id(), kind=body.kind, repo=body.repo, branch=body.branch, commit_sha=body.commit_sha,
        base_branch=body.base_branch, include=body.include, exclude=body.exclude, topics=body.topics,
        dependencies=body.dependencies, config_revision=revision, created_by=admin["username"], created_at=now_iso(),
        scheduled_at=schedule_time(body.scheduled_at), **task_options(body),
    )
    return runtime.tasks.create(task)


def history(runtime: Runtime, limit: int = 10) -> list[History]:
    """最近几次成功的全量扫描的实际耗时，供预估。"""
    result = []
    for task in runtime.tasks.list(limit=200):
        if task.status != "success" or task.kind != "full" or not task.scope.get("lines"):
            continue
        stages = {e["stage"]: e["duration"] for e in runtime.tasks.events(task.id)
                  if e["status"] == "success" and e["duration"] is not None}
        calls = {c["layer"]: c for c in runtime.findings.call_stats([task.id])}
        result.append(History(task.scope["lines"], task.scope.get("bytes", 0), stages, calls,
                              len(runtime.findings.fingerprints(task.id))))
        if len(result) >= limit:
            break
    return result


@router.post("/tasks/estimate")
def estimate_task(body: TaskCreate, _: CurrentUser, runtime: RuntimeDep) -> dict:
    """按代码规模、切片策略、模型并发与历史耗时预估各阶段耗时。需要该代码仓的代码已拉取过（扫描过一次）。"""
    body, revision = resolve_request(body, runtime)
    if body.kind != "full":
        return {"available": False, "reason": "增量扫描的范围取决于改动文件，执行时才能确定，暂不预估"}
    snapshot = runtime.configs.snapshot(revision, body.topic_revisions)
    mirror = git.mirror_path(snapshot.repo(body.repo).url, runtime.settings.data_dir / "repos")
    if not mirror.exists():
        return {"available": False, "reason": "这个代码仓还没有拉取过代码，扫描过一次后才能预估"}
    try:
        sha = body.commit_sha or git.resolve(mirror, body.branch)
        sizes = {path: size for path, size in git.tree_sizes(mirror, sha).items()
                 if in_scope(path, body.include, body.exclude) and for_file(path) is not None}
    except git.GitError as exc:
        return {"available": False, "reason": f"读取代码失败：{exc}"}
    rules = snapshot.rules(body.topics)
    has = {layer: any(getattr(r, layer) for r in rules) for layer in ("l1", "l2")}
    run = {layer: has[layer] and body.layers in ("auto", "both", layer) for layer in ("l1", "l2")}
    capacity = {layer: sum(r.capacity for r in snapshot.routes(layer)) or 1 for layer in ("l2", "l3")}
    return estimate(sizes, body.slicing, run_l1=run["l1"], run_l2=run["l2"], l2_topics=sum(bool(r.l2) for r in rules),
                    capacity=capacity, history=history(runtime))


@router.get("/tasks/{task_id}")
def get_task(task_id: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    task = runtime.tasks.get(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    repo = runtime.configs.snapshot(task.config_revision).repos.get(task.repo)
    stats = evaluation.funnel(runtime.findings.issues(task_id), runtime.findings.candidate_counts([task_id]))
    return {"task": task, "events": runtime.tasks.events(task_id), "stats": stats,
            "calls": runtime.findings.call_stats([task_id]), "browse_url": repo.browse_url if repo else "",
            "progress": runtime.progress.get(task_id)}


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str, _: AdminUser, runtime: RuntimeDep) -> dict:
    task = runtime.tasks.get(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    if not runtime.delete_task(task_id):
        raise HTTPException(409, "排队中或执行中的任务不能删除，请先停止")
    return {"deleted": task_id}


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
