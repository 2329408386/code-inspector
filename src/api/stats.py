"""统计：最近若干次成功扫描的阶段漏斗、按规则统计与模型成本。同一问题（指纹）只按最近一次计。"""
from __future__ import annotations

from fastapi import APIRouter, Query

from ..engine import evaluation
from .deps import CurrentUser, RuntimeDep

router = APIRouter()


@router.get("/stats")
def stats(_: CurrentUser, runtime: RuntimeDep, repo: str = "", limit: int = Query(20, ge=1, le=200)) -> dict:
    tasks = [t for t in runtime.tasks.list(limit=1000)
             if t.status == "success" and (not repo or t.repo == repo)][:limit]
    ids = [t.id for t in tasks]
    issues: dict[str, dict] = {}
    for task_id in ids:                       # 任务按时间倒序，同一指纹保留最近一次
        for issue in runtime.findings.issues(task_id):
            issues.setdefault(issue["fingerprint"], issue)
    unique = list(issues.values())
    return {
        "tasks": len(ids),
        "funnel": evaluation.funnel(unique, runtime.findings.candidate_counts(ids)),
        "rules": evaluation.rule_stats(unique),
        "cost": runtime.findings.call_stats(ids),
    }
