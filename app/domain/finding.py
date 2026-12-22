"""统一问题格式：只有通用字段，主题特有的信息放在 attrs。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Verdict = Literal["valid", "uncertain", "invalid"]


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
    fix: str = ""
    verdict_model: str = ""
    existing: bool = False         # 增量扫描中，上次全量已报出（存量）
