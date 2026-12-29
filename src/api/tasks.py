"""扫描任务（管理员新建、取消，登录用户查看）与人工判断（登录用户提交，结论按指纹记录，跨轮次、跨版本复用）。"""
from __future__ import annotations

import csv
import io
import json
import time
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field

from ..engine import evaluation
from ..engine.estimate import History, estimate, l2_groups, line_count
from ..engine.prepare import in_scope
from ..engine.runtime import Runtime
from ..model.task import L2Style, Layers, Slicing, Task
from ..model.topic import IMPACT, LIKELIHOOD
from ..util import git
from ..util.lang import for_file
from ..util.settings import new_id, now_iso
from .deps import AdminUser, CurrentUser, RuntimeDep

router = APIRouter()


class TaskCreate(BaseModel):
    kind: Literal["full", "incremental"] = "full"
    repo: str
    branch: str = ""               # 为空用代码仓默认分支；增量扫描时为 MR 源分支
    commit_sha: str = ""           # 导入的代码：选中的版本
    base_branch: str = ""          # 增量扫描：MR 目标分支；导入的代码为对比的版本（commit）
    # 以下不传时用代码仓的默认值
    include: list[str] | None = None
    exclude: list[str] | None = None
    topics: list[str] | None = None
    scheduled_at: datetime | None = None   # 定时扫描的开始时间（带时区）；为空或已过去则立即执行
    # 依赖仓的分支（导入的依赖为版本 commit），按放置目录指定，只对这次任务生效；不传的用代码仓配置的分支
    dependency_branches: dict[str, str] = Field(default_factory=dict)
    dependencies: list[dict[str, str]] = Field(default_factory=list, exclude=True)   # 补全后填入，不接受外部传入
    layers: Layers = "auto"
    l2_style: L2Style = "free"     # free 极简（不给规则，实测一致性和检出都最好）/ rules 按规则
    l2_styles: dict[str, L2Style] = Field(default_factory=dict)   # 检查主题 → L2 模式；没填的主题用 l2_style
    l2_passes: int = Field(default=2, ge=1, le=5)    # L2 扫描次数，取合集；多一次多一倍 L2 调用
    l3_batch: int = Field(default=4, ge=1, le=8)     # L3 每次会话最多判别几个问题
    name: str = Field(default="", max_length=100)    # 任务名称；留空自动生成
    models: dict[str, list[str]] = Field(default_factory=dict)   # 层 → 参与的模型；不填表示全部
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
    for layer, names in body.models.items():
        if layer not in ("l2", "l3"):
            raise HTTPException(422, f"未知的层：{layer}")
        usable = {r.name for r in snapshot.routes(layer)}
        if unknown := [n for n in names if n not in usable]:
            raise HTTPException(422, f"{layer.upper()} 不能使用这些模型（不存在或未用于该层）：{', '.join(unknown)}")
    styles = {name: body.l2_styles.get(name, body.l2_style) for name in body.topics}
    rules = pinned.rules(body.topics)
    for layer, title in (("l1", "L1"), ("l2", "L2")):
        # 极简模式不需要 L2 规则
        usable = [r for r in rules if getattr(r, layer) or layer == "l2" and styles[r.topic.name] == "free"]
        if body.layers in (layer, "both") and not usable:
            raise HTTPException(422, f"所选检查主题（及版本）没有启用的 {title} 规则，不能选择跑 {title}")
    models = {layer: names for layer, names in body.models.items() if names}
    update = {"topic_revisions": pins, "models": models, "l2_styles": styles}
    return body.model_copy(update=update), snapshot.revision


def task_options(body: TaskCreate) -> dict:
    """新建任务（扫描、评测）时从请求带过去的选项。"""
    return {"layers": body.layers, "topic_revisions": body.topic_revisions, "slicing": body.slicing,
            "l2_style": body.l2_style, "l2_styles": body.l2_styles, "l2_passes": body.l2_passes,
            "l3_batch": body.l3_batch, "models": body.models}


def task_name(body: TaskCreate, kind_title: str) -> str:
    """任务名称：填了用填的，否则按“代码仓 类型 月-日 时:分”生成（服务器本地时间）。"""
    return body.name.strip() or f"{body.repo} {kind_title} {datetime.now().strftime('%m-%d %H:%M')}"


@router.get("/tasks")
def list_tasks(_: CurrentUser, runtime: RuntimeDep, repo: str = "", status: str = "", kind: str = "",
               created_by: str = "", topic: str = "", order: Literal["queue", "time"] = "queue",
               page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=200)) -> dict:
    """任务列表：按代码仓、状态、类型（full / incremental / eval）、创建人、检查主题筛选，分页；附全部任务的概况。
    order：queue 执行中、排队中、定时的在前（按执行顺序），time 按创建时间。queue 为排队任务的执行顺序。"""
    items, total = runtime.tasks.search(repo=repo, status=status, kind=kind, created_by=created_by, topic=topic,
                                        order=order, offset=(page - 1) * page_size, limit=page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size, "summary": runtime.tasks.summary(),
            "queue": runtime.tasks.queue()}


class MoveRequest(BaseModel):
    to: Literal["top", "up", "down"]


@router.post("/tasks/{task_id}/move")
def move_task(task_id: str, body: MoveRequest, _: AdminUser, runtime: RuntimeDep) -> dict:
    """插队：调整排队中任务的执行顺序（排到最前、前移、后移一位）。"""
    if not runtime.tasks.move(task_id, body.to):
        raise HTTPException(409, "只有排队中的任务可以调整顺序")
    return {"queue": runtime.tasks.queue()}


@router.post("/tasks")
def create_task(body: TaskCreate, admin: AdminUser, runtime: RuntimeDep) -> Task:
    body, revision = resolve_request(body, runtime)
    task = Task(
        id=new_id(), kind=body.kind, repo=body.repo, branch=body.branch, commit_sha=body.commit_sha,
        base_branch=body.base_branch, include=body.include, exclude=body.exclude, topics=body.topics,
        dependencies=body.dependencies, config_revision=revision, created_by=admin["username"], created_at=now_iso(),
        scheduled_at=schedule_time(body.scheduled_at),
        name=task_name(body, "增量" if body.kind == "incremental" else "全量"), **task_options(body),
    )
    return runtime.tasks.create(task)


def history(runtime: Runtime, limit: int = 10) -> list[History]:
    """最近几次成功的全量扫描的实际耗时，供预估。"""
    tasks = [t for t in runtime.tasks.list(limit=200, status="success", kind="full") if t.scope.get("lines")][:limit]
    ids = [t.id for t in tasks]
    stages, calls = runtime.tasks.stage_durations(ids), runtime.findings.call_stats_by_task(ids)
    issues = runtime.findings.fingerprints_by_task(ids)
    return [History(t.scope["lines"], stages.get(t.id, {}), calls.get(t.id, {}), len(issues.get(t.id, ())),
                    t.l2_passes) for t in tasks]


@router.post("/tasks/estimate")
def estimate_task(body: TaskCreate, _: CurrentUser, runtime: RuntimeDep) -> dict:
    """按代码规模、切片策略、模型并发与历史耗时预估各阶段耗时。需要该代码仓的代码已拉取过（扫描过一次）。"""
    body, revision = resolve_request(body, runtime)
    if body.kind != "full":
        return {"available": False, "reason": "增量扫描的范围取决于改动文件，执行时才能确定，暂不预估"}
    snapshot = runtime.configs.snapshot(revision, body.topic_revisions)
    mirror = git.mirror_path(snapshot.repo(body.repo).url, runtime.settings.data_dir)
    if not mirror.exists():
        return {"available": False, "reason": "这个代码仓还没有拉取过代码，扫描过一次后才能预估"}
    try:
        sha = body.commit_sha or git.resolve(mirror, body.branch)
        paths = [path for path in git.tree_sizes(mirror, sha)
                 if in_scope(path, body.include, body.exclude) and for_file(path) is not None]
        texts = git.read_files(mirror, sha, paths)
    except git.GitError as exc:
        return {"available": False, "reason": f"读取代码失败：{exc}"}
    rules = snapshot.rules(body.topics)
    styles = {r.topic.name: body.l2_styles.get(r.topic.name, body.l2_style) for r in rules}
    has = {"l1": any(r.l1 for r in rules), "l2": any(r.l2 or styles[r.topic.name] == "free" for r in rules)}
    run = {layer: has[layer] and body.layers in ("auto", "both", layer) for layer in ("l1", "l2")}
    chosen = {layer: [r for r in snapshot.routes(layer) if not body.models.get(layer) or r.name in body.models[layer]]
              for layer in ("l2", "l3")}
    start = body.scheduled_at if body.scheduled_at and body.scheduled_at.timestamp() > time.time() else None
    capacity = {layer: sum(r.capacity(start) for r in routes) or 1 for layer, routes in chosen.items()}
    lines = {path: line_count(text) for path, text in texts.items()}
    return estimate(lines, body.slicing, run_l1=run["l1"], l2=l2_groups(texts, rules, styles) if run["l2"] else [],
                    l2_passes=body.l2_passes, l3_batch=body.l3_batch, capacity=capacity, history=history(runtime))


@router.get("/tasks/{task_id}")
def get_task(task_id: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    task = runtime.tasks.get(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    repo = runtime.configs.snapshot(task.config_revision).repos.get(task.repo)
    findings = runtime.findings
    stats = evaluation.funnel(findings.issues(task_id), findings.candidate_counts([task_id]),
                              findings.topic_candidate_counts([task_id]))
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
    status = runtime.cancel(task_id)
    if status is None:
        raise HTTPException(404, "任务不存在")
    return {"status": status}


@router.get("/tasks/{task_id}/issues")
def task_issues(task_id: str, _: CurrentUser, runtime: RuntimeDep) -> list[dict]:
    return runtime.findings.issues(task_id)


def candidate_groups(candidates: list[dict], issues: list[dict]) -> list[dict]:
    """去重分组：每个问题由哪些原始候选合并而来（同一位置、同一类别的归一去重，加上 L3 认定同一根因的合并）。"""
    owner = {i["fingerprint"]: i["fingerprint"] for i in issues}
    owner |= {d["fingerprint"]: i["fingerprint"] for i in issues for d in i.get("duplicates", [])}
    members: dict[str, list[int]] = {}
    for c in candidates:
        if c["fingerprint"] in owner:
            members.setdefault(owner[c["fingerprint"]], []).append(c["id"])
    return [{"fingerprint": i["fingerprint"], "title": i["title"], "file": i["file"], "line": i["line"],
             "group": i["group"], "candidates": members.get(i["fingerprint"], []),
             "same_cause": [d["fingerprint"] for d in i.get("duplicates", [])]}
            for i in issues]


@router.get("/tasks/{task_id}/candidates")
def task_candidates(task_id: str, _: CurrentUser, runtime: RuntimeDep) -> dict:
    """L1 / L2 的原始候选与去重分组。"""
    if runtime.tasks.get(task_id) is None:
        raise HTTPException(404, "任务不存在")
    candidates = runtime.findings.candidates(task_id)
    return {"candidates": candidates, "groups": candidate_groups(candidates, runtime.findings.issues(task_id))}


EXPORT_FIELDS = [
    ("level", "级别"), ("likelihood", "触发难度"), ("impact", "影响"), ("title", "问题"), ("file", "文件"),
    ("line", "行"), ("method", "方法"), ("category", "类别"),
    ("rule_ids", "规则"), ("sources", "来源"), ("reason", "问题说明"), ("scenario", "触发场景"), ("fix", "修复建议"),
    ("verdict_reason", "L3 结论"), ("review_decision", "人工结论"), ("review_reason", "人工原因"),
    ("review_comment", "人工理由"), ("reviewer", "判断人"), ("fingerprint", "指纹"),
]
DECISIONS = {"confirmed": "确认", "rejected": "驳回", None: "未判断"}
GROUP_LABELS = {"intercepted": "L3 拦截", "existing": "存量", "dismissed": "已驳回"}


def export_rows(issues: list[dict], groups: list[str], reviewed: str) -> list[dict]:
    """按去向（C1–C4 / intercepted / existing）与人工结论筛选，转成导出的行。"""
    rows = []
    for issue in issues:
        if issue["group"] not in groups:
            continue
        if reviewed == "reviewed" and not issue.get("review_decision") or reviewed in ("confirmed", "rejected") \
                and issue.get("review_decision") != reviewed:
            continue
        row = {key: issue.get(key) for key, _ in EXPORT_FIELDS}
        row["level"] = GROUP_LABELS.get(issue["group"], issue["group"])
        row["likelihood"] = LIKELIHOOD.get(issue.get("likelihood") or "", "")
        row["impact"] = IMPACT.get(issue.get("impact") or "", "")
        row["rule_ids"] = ", ".join(issue.get("rule_ids") or [])
        row["sources"] = ", ".join(issue.get("sources") or [])
        row["review_decision"] = DECISIONS.get(issue.get("review_decision"), issue.get("review_decision"))
        rows.append(row)
    order = {g: n for n, g in enumerate(["C1", "C2", "C3", "C4", *GROUP_LABELS.values()])}
    return sorted(rows, key=lambda r: (order.get(r["level"], 9), r["file"], r["line"]))


def attachment(filename: str) -> dict[str, str]:
    """下载头：文件名可能含中文，用 RFC 5987 编码。"""
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}


@router.get("/tasks/{task_id}/export")
def export_task(task_id: str, _: CurrentUser, runtime: RuntimeDep, groups: str = "C1,C2",
                reviewed: Literal["all", "reviewed", "confirmed", "rejected"] = "all",
                format: Literal["csv", "json"] = "csv") -> Response:
    """导出问题与人工分析结果：groups 为逗号分隔的级别（C1–C4、intercepted、existing），可多选。"""
    task = runtime.tasks.get(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    rows = export_rows(runtime.findings.issues(task_id), [g for g in groups.split(",") if g], reviewed)
    name = f"{task.repo}-{task.id[:8]}-{groups.replace(',', '_')}"
    if format == "json":
        body = json.dumps({"task": task.id, "repo": task.repo, "branch": task.branch, "commit": task.commit_sha,
                           "issues": rows}, ensure_ascii=False, indent=2)
        return Response(body, media_type="application/json", headers=attachment(f"{name}.json"))
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([title for _, title in EXPORT_FIELDS])
    writer.writerows([[row[key] if row[key] is not None else "" for key, _ in EXPORT_FIELDS] for row in rows])
    # 带 BOM，Excel 直接打开不乱码
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8", headers=attachment(f"{name}.csv"))


MIN_REJECT_COMMENT = 5          # 驳回理由至少几个字


class ReviewRequest(BaseModel):
    decision: Literal["confirmed", "rejected"]
    reason: str = ""
    comment: str = ""


@router.post("/tasks/{task_id}/issues/{fingerprint}/review")
def review_issue(task_id: str, fingerprint: str, body: ReviewRequest, user: CurrentUser,
                 runtime: RuntimeDep) -> dict:
    """人工确认或驳回：结论只在这个任务的代码仓内生效。驳回必须选原因、写理由，
    驳回后同一代码仓再扫到同样的代码不再报。"""
    comment = body.comment.strip()
    if body.decision == "rejected" and (not body.reason or len(comment) < MIN_REJECT_COMMENT):
        raise HTTPException(422, f"驳回时请选择原因，并填写至少 {MIN_REJECT_COMMENT} 个字的理由")
    if not runtime.review(task_id, fingerprint, body.decision, body.reason, comment, user["username"]):
        raise HTTPException(404, "问题不存在")
    return {"ok": True}
