"""扫描任务、候选问题（L1 / L2 的原始结果）与去重后的问题。主题特有的信息放在 attrs。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Verdict = Literal["valid", "uncertain", "invalid"]
Trigger = Literal["common", "rare"]   # L3 给出的触发难度：高发 / 偶发

TaskStatus = Literal["pending", "running", "success", "failed", "cancelled"]


class Task(BaseModel):
    id: str
    kind: Literal["full", "incremental"] = "full"
    repo: str
    branch: str
    commit_sha: str = ""
    base_branch: str = ""          # 增量扫描：对比的目标分支
    base_sha: str = ""
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)     # 检查主题
    config_revision: int
    eval_batch: str | None = None
    round: int = 1
    status: TaskStatus = "pending"
    error: str = ""
    created_by: str
    created_at: str
    # 源码依赖仓：[{url, branch, path, commit}]，新建时按代码仓配置（分支可临时修改），准备代码时填入实际 commit
    dependencies: list[dict[str, str]] = Field(default_factory=list)
    scheduled_at: str | None = None   # 定时扫描：到这个时间（UTC，ISO 格式）才开始执行
    started_at: str | None = None
    finished_at: str | None = None


class Candidate(BaseModel):
    """L1 / L2 的一条原始结果。"""

    layer: Literal["l1", "l2"]
    source: str                    # 工具名，或 llm
    topic: str
    rule_id: str
    category: str
    file: str
    line: int
    method: str = ""
    title: str
    reason: str = ""
    attrs: dict[str, Any] = Field(default_factory=dict)
    fingerprint: str = ""


class Issue(BaseModel):
    """去重后的问题，交给 L3 和人工判断。"""

    fingerprint: str
    topic: str
    category: str
    file: str
    line: int
    method: str = ""
    title: str
    reason: str = ""
    rule_ids: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    attrs: dict[str, Any] = Field(default_factory=dict)
    verdict: Verdict | None = None
    verdict_reason: str = ""
    evidence: list[dict[str, Any]] = Field(default_factory=list)   # [{file, line, note}]
    scenario: str = ""                # L3 给出的触发场景与后果（判为有效时必填）
    fix: str = ""
    verdict_model: str = ""
    trigger: Trigger | None = None    # L3 判为有效时给出：common 高发（正常使用就会触发）/ rare 偶发
    # L3 改写标题和说明后，保留 L1 / L2 的原始标题和说明：{"title": ..., "reason": ...}
    original: dict[str, str] = Field(default_factory=dict)
    # L3 认定为同一根因、合并进来的其它问题：[{fingerprint, file, line, method, title}]
    duplicates: list[dict[str, Any]] = Field(default_factory=list)
    existing: bool = False         # 增量扫描中，上次全量已报出（存量）
