"""扫描任务、候选问题（L1 / L2 的原始结果）与去重后的问题。主题特有的信息放在 attrs。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .topic import Level

Verdict = Literal["valid", "uncertain", "invalid"]   # uncertain 只出现在旧数据中，现在按 C4 处理

TaskStatus = Literal["pending", "running", "success", "failed", "cancelled"]


Layers = Literal["auto", "l1", "l2", "both"]
L2Style = Literal["rules", "free"]   # 按规则检查 / 极简：不给规则，让模型自己找主题范围内的所有问题
SliceStrategy = Literal["file", "split", "methods", "merge"]
# 各切片策略的默认行数上限
SLICE_DEFAULT_LINES = {"file": 0, "split": 1500, "methods": 400, "merge": 2000}


class Slicing(BaseModel):
    """L2 切片策略：
    file     一个文件一片（默认）
    split    大文件拆分：超过 max_lines 的文件按方法拆成多片，其余整文件
    methods  按方法组：每片 = 类的字段声明 + 若干方法，不超过 max_lines，模型更聚焦，调用次数多
    merge    小文件合并：同目录的小文件合并成一片，不超过 max_lines，调用次数少
    """

    strategy: SliceStrategy = "file"
    max_lines: int = Field(0, ge=0, le=20000)        # 0 表示用该策略的默认值

    @property
    def limit(self) -> int:
        return self.max_lines or SLICE_DEFAULT_LINES[self.strategy]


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
    name: str = ""                                    # 任务名称；未填时创建时自动生成
    # 跑哪些层：auto 按主题有没有对应规则决定；l1 / l2 只跑一层；both 两层都跑（L3 总是执行）
    layers: Layers = "auto"
    # 参与的模型：层（l2 / l3）→ 模型名列表；某层不填表示该层所有模型都参与
    models: dict[str, list[str]] = Field(default_factory=dict)
    l2_style: L2Style = "rules"     # 默认的 L2 模式；l2_styles 中没有的主题用它
    l2_styles: dict[str, L2Style] = Field(default_factory=dict)   # 检查主题 → L2 模式
    l2_passes: int = 1              # L2 扫描次数：同一批切片独立扫 N 次取合集（去重阶段合并），提高检出率
    l3_batch: int = 8               # L3 每次会话最多判别几个问题（同一文件的放在一起）
    # 检查主题的版本：主题名 → 配置版本号；不在其中的主题用任务创建时的最新版本
    topic_revisions: dict[str, int] = Field(default_factory=dict)
    slicing: Slicing = Field(default_factory=lambda: Slicing())
    # 扫描范围的规模（准备代码后填入）：files、bytes、lines，供预估耗时
    scope: dict[str, int] = Field(default_factory=dict)
    scheduled_at: str | None = None   # 定时扫描：到这个时间（UTC，ISO 格式）才开始执行
    started_at: str | None = None
    finished_at: str | None = None
    stopping: bool = False            # 执行中且已点停止，正在停下（只读，来自取消标记）

    def style(self, topic: str) -> L2Style:
        """某个检查主题的 L2 模式。"""
        return self.l2_styles.get(topic, self.l2_style)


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
    level: Level | None = None        # 等级 C1 致命 / C2 严重 / C3 一般 / C4 提示；被拦截的为空
    likelihood: str = ""              # L3 判断的触发难度：common / conditional / extreme / unknown（topic.LIKELIHOOD）
    impact: str = ""                  # L3 判断的影响：fatal / serious / minor
    level_rule: str = ""              # 等级来自哪条分级规则（为空表示 L3 给出）
    # L3 改写标题和说明后，保留 L1 / L2 的原始标题和说明：{"title": ..., "reason": ...}
    original: dict[str, str] = Field(default_factory=dict)
    # L3 认定为同一根因、合并进来的其它问题：[{fingerprint, file, line, method, title}]
    duplicates: list[dict[str, Any]] = Field(default_factory=list)
    existing: bool = False         # 增量扫描中，上次全量已报出（存量）
    # 同一代码仓中曾被人工驳回：skipped 代码没变，不再报（不送 L3）；changed 代码已改动，照常报出
    dismissed: Literal["", "skipped", "changed"] = ""

    @property
    def reported(self) -> bool:
        """是否交给 L3 和用户：存量和驳回后代码没变的不再报。"""
        return not self.existing and self.dismissed != "skipped"
