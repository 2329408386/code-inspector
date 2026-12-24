"""统计：最近若干次成功扫描的阶段漏斗、按规则统计与模型成本（同一问题按指纹只计最近一次）；
某个代码仓每次扫描的拦截率、有效率趋势。"""
from __future__ import annotations

from fastapi import APIRouter, Query

from ..engine import evaluation
from .deps import CurrentUser, RuntimeDep

router = APIRouter()


def rule_layers(runtime) -> dict[str, str]:
    """当前配置中各规则所属的层：规则 id → l1 / l2。"""
    layers = {}
    for topic in runtime.configs.snapshot().topics.values():
        layers.update({r.id: "l1" for r in topic.l1_rules} | {r.id: "l2" for r in topic.l2_rules})
    return layers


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
        "rules": evaluation.rule_stats(unique, rule_layers(runtime)),
        "cost": runtime.findings.call_stats(ids),
    }


@router.get("/stats/trend")
def trend(repo: str, _: CurrentUser, runtime: RuntimeDep, limit: int = Query(30, ge=1, le=200)) -> list[dict]:
    """某个代码仓最近 limit 次成功扫描（按时间正序），每次的 L1 / L2 拦截率与最终有效率。"""
    tasks = [t for t in runtime.tasks.list(limit=1000) if t.status == "success" and t.repo == repo][:limit]
    return [{"task": t.id, "kind": t.kind, "branch": t.branch, "commit_sha": t.commit_sha,
             "eval_batch": t.eval_batch, "round": t.round, "finished_at": t.finished_at,
             **evaluation.rates(runtime.findings.issues(t.id))}
            for t in reversed(tasks)]
