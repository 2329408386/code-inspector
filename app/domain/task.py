from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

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
    rulesets: list[str] = Field(default_factory=list)   # 临时指定，覆盖绑定
    config_revision: int
    eval_batch: str | None = None
    round: int = 1
    status: TaskStatus = "pending"
    error: str = ""
    created_by: str
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
