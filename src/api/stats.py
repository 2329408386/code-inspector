"""统计：最近若干次成功扫描的阶段漏斗、按规则统计与模型成本（同一问题按指纹只计最近一次）；
某个代码仓每次扫描的拦截率、有效率趋势。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Query

from ..engine import evaluation
from ..engine.slicing import STRATEGY_TITLES
from ..model.task import SLICE_DEFAULT_LINES, Task
from .deps import CurrentUser, RuntimeDep

router = APIRouter()


def rule_layers(runtime) -> dict[str, str]:
    """当前配置中各规则所属的层：规则 id → l1 / l2。"""
    layers = {}
    for topic in runtime.configs.snapshot().topics.values():
        layers.update({r.id: "l1" for r in topic.l1_rules} | {r.id: "l2" for r in topic.l2_rules})
    return layers


def recent(runtime, repo: str, limit: int) -> list[Task]:
    """最近 limit 次成功的扫描（最新的在前）。"""
    return runtime.tasks.list(limit=limit, repo=repo, status="success")


def latest_issues(by_task: dict[str, list[dict]], ids: list[str]) -> list[dict]:
    issues: dict[str, dict] = {}
    for task_id in ids:                       # 任务按时间倒序，同一指纹保留最近一次
        for issue in by_task.get(task_id, []):
            issues.setdefault(issue["fingerprint"], issue)
    return list(issues.values())


def trend_points(tasks: list[Task], issues: dict[str, list[dict]]) -> list[dict]:
    """每次扫描一个点（按时间正序）：L1 / L2 拦截率与最终有效率。"""
    return [{"task": t.id, "name": t.name, "kind": t.kind, "branch": t.branch, "commit_sha": t.commit_sha,
             "eval_batch": t.eval_batch, "round": t.round, "finished_at": t.finished_at,
             **evaluation.rates(issues.get(t.id, []))}
            for t in reversed(tasks)]


@router.get("/stats")
def stats(_: CurrentUser, runtime: RuntimeDep, repo: str = "", limit: int = Query(20, ge=1, le=200)) -> dict:
    """汇总；选了代码仓时一并带上趋势（trend），问题只查一次。"""
    tasks = recent(runtime, repo, limit)
    ids = [t.id for t in tasks]
    by_task = runtime.findings.issues_by_task(ids, light=True)
    unique = latest_issues(by_task, ids)
    return {
        "tasks": len(ids),
        "funnel": evaluation.funnel(unique, runtime.findings.candidate_counts(ids)),
        "rules": evaluation.rule_stats(unique, rule_layers(runtime)),
        "cost": runtime.findings.call_stats(ids),
        "trend": trend_points(tasks, by_task) if repo else [],
    }


@router.get("/stats/trend")
def trend(repo: str, _: CurrentUser, runtime: RuntimeDep, limit: int = Query(30, ge=1, le=200)) -> list[dict]:
    """某个代码仓最近 limit 次成功扫描的趋势。"""
    tasks = recent(runtime, repo, limit)
    return trend_points(tasks, runtime.findings.issues_by_task([t.id for t in tasks], light=True))


RULE_GROUPS = ("C1", "C2", "C3", "C4", "intercepted")


@router.get("/stats/issues")
def rule_issues(rule: str, _: CurrentUser, runtime: RuntimeDep, repo: str = "", group: str = "",
                decision: str = "", batch: str = "", limit: int = Query(20, ge=1, le=200)) -> list[dict]:
    """规则统计里某个数字背后的问题：某条规则命中的问题，可按去向（C1–C4 / intercepted）或人工结论筛选；
    batch 指定时取该评测批次的各轮。"""
    tasks = runtime.tasks.list(limit=100, batch=batch, status="success") if batch else recent(runtime, repo, limit)
    ids = [t.id for t in tasks]
    return [i for i in latest_issues(runtime.findings.issues_by_task(ids), ids)
            if rule in i["rule_ids"] and i["group"] not in evaluation.NOT_REPORTED
            and (not group or i["group"] == group) and (not decision or i.get("review_decision") == decision)]


def slicing_label(task: Task) -> str:
    strategy = task.slicing.strategy
    if strategy == "file":
        return STRATEGY_TITLES[strategy]
    return f"{STRATEGY_TITLES[strategy]} ≤{task.slicing.max_lines or SLICE_DEFAULT_LINES[strategy]} 行"


LAYER_TITLES = {"auto": "自动", "both": "L1 + L2", "l1": "只跑 L1", "l2": "只跑 L2"}
L2_STYLE_TITLES = {"rules": "按规则", "free": "极简（不给规则）"}


@router.get("/stats/compare")
def compare(_: CurrentUser, runtime: RuntimeDep, repo: str = "",
            dimension: Literal["slicing", "topic_version", "layers", "l2_style"] = "slicing",
            limit: int = Query(50, ge=1, le=500)) -> list[dict]:
    """按维度分组对比最近 limit 次成功扫描：稳定性（评测批次内一致性）、拦截率、误报率、问题密度、耗时。"""
    tasks = recent(runtime, repo, limit)
    revisions: dict[str, list[dict]] = {}

    def topic_labels(task: Task) -> list[str]:
        labels = []
        for name in task.topics:
            if name not in revisions:
                revisions[name] = runtime.configs.history("topic", name)
            pinned = task.topic_revisions.get(name)
            revision = pinned or next(
                (v["revision"] for v in revisions[name] if v["revision"] <= task.config_revision), 0)
            note = next((v["note"] for v in revisions[name] if v["revision"] == revision), "")
            labels.append(f"{name} #{revision}" + (f" {note}" if note else ""))
        return labels

    ids = [t.id for t in tasks]
    issues, l2 = runtime.findings.issues_by_task(ids, light=True), runtime.findings.fingerprints_by_task(ids, "l2")
    calls = runtime.findings.call_stats_by_task(ids)
    groups: dict[str, list[evaluation.TaskResult]] = {}
    for task in tasks:
        labels = {"slicing": lambda t: [slicing_label(t)], "topic_version": topic_labels,
                  "layers": lambda t: [LAYER_TITLES.get(t.layers, t.layers)],
                  "l2_style": lambda t: sorted({L2_STYLE_TITLES[t.style(name)] for name in t.topics})}[dimension](task)
        seconds = 0.0
        if task.started_at and task.finished_at:
            elapsed = datetime.fromisoformat(task.finished_at) - datetime.fromisoformat(task.started_at)
            seconds = elapsed.total_seconds()
        result = evaluation.TaskResult(
            issues=issues.get(task.id, []), l2_fingerprints=l2.get(task.id, set()),
            batch=task.eval_batch, lines=task.scope.get("lines", 0), seconds=seconds,
            l2_calls=calls.get(task.id, {}).get("l2", {}).get("calls", 0))
        for label in labels:
            groups.setdefault(label, []).append(result)
    return sorted(evaluation.compare(groups), key=lambda g: -g["tasks"])
