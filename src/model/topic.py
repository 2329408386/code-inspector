"""检查主题与规则。

“多线程”只是一个检查主题。流水线只读主题数据，不认识具体问题类型；要检查新的一类问题，新建一个主题即可。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

Severity = Literal["high", "medium", "low"]


class Rule(BaseModel):
    """L1 / L2 规则的公共字段。category 是问题类别：L1 与 L2 用同一套类别才能去重合并，为空时取 id。"""

    id: str
    category: str = ""
    severity: Severity = "medium"
    enabled: bool = True

    @model_validator(mode="after")
    def _default_category(self) -> Rule:
        self.category = self.category or self.id
        return self


class L1Rule(Rule):
    """一条 L1 工具规则：某个工具的检测器，或一份 Semgrep 规则。"""

    tool: str                      # spotbugs / semgrep / pmd，对应 engine/tools.py 中的适配器
    ref: str                       # 检测器标识；Semgrep 为规则 YAML 全文
    title: str = ""
    language: str = "java"


class L2Rule(Rule):
    """一条 L2 规则：写进提示词的检查要点。"""

    name: str
    description: str
    positive: str = ""             # 应当报出的写法
    negative: str = ""             # 看起来像、但不应报出的写法
    hint: str = ""
    languages: list[str] = Field(default_factory=lambda: ["java"])


Level = Literal["C1", "C2", "C3", "C4"]
LEVELS: tuple[str, ...] = ("C1", "C2", "C3", "C4")

# 定级：L3 对每个有效问题分别判断“触发难度”和“影响”，程序按矩阵算出等级（结果确定，不让模型直接给等级）
LIKELIHOOD = {"common": "常规", "conditional": "特定条件", "extreme": "极端", "unknown": "无法确认"}
IMPACT = {"fatal": "致命", "serious": "严重", "minor": "轻微"}
LEVEL_MATRIX = {
    ("common", "fatal"): "C1",
    ("common", "serious"): "C2", ("conditional", "fatal"): "C2",
    ("common", "minor"): "C3", ("conditional", "serious"): "C3", ("extreme", "fatal"): "C3",
}                              # 其余组合（含无法确认）为 C4


def grade(likelihood: str, impact: str) -> str:
    return LEVEL_MATRIX.get((likelihood, impact), "C4")


# 等级说明：与矩阵一致，显示在配置中心与结果页；可按业务改写文字（等级本身由矩阵和分级规则决定）
DEFAULT_LEVELS = {
    "C1": "致命：常规触发（日常请求、定时任务的正常并发就会碰上）且影响致命（服务挂死、死锁、数据不可逆地损坏或丢失）",
    "C2": "严重：常规触发且影响严重（业务数据错误、请求失败，可人工恢复），或特定条件下触发且影响致命",
    "C3": "一般：常规触发但影响轻微，特定条件下触发且影响严重，或极端情况下触发但影响致命",
    "C4": "提示：其余组合（如极端情况下才触发且影响不致命），或无法确认、证据不足",
}


class LevelRule(BaseModel):
    """分级规则：按业务指定“哪类问题是什么等级”。L3 判为有效后按顺序匹配，第一条命中的覆盖 L3 给的等级。
    各条件之间是“且”，同一条件内是“或”；条件全空的规则不生效。"""

    id: str
    level: Level
    note: str = ""                                    # 说明：为什么是这个等级
    categories: list[str] = Field(default_factory=list)   # 问题类别
    rule_ids: list[str] = Field(default_factory=list)     # 发现它的 L1 / L2 规则
    keywords: list[str] = Field(default_factory=list)     # 标题、说明、L3 结论中出现任一关键字
    paths: list[str] = Field(default_factory=list)        # 文件路径包含任一片段
    enabled: bool = True

    def matches(self, issue) -> bool:
        if not self.enabled or not (self.categories or self.rule_ids or self.keywords or self.paths):
            return False
        text = " ".join([issue.title, issue.reason, issue.verdict_reason, issue.scenario])
        checks = [
            not self.categories or issue.category in self.categories,
            not self.rule_ids or bool(set(issue.rule_ids) & set(self.rule_ids)),
            not self.keywords or any(k in text for k in self.keywords),
            not self.paths or any(p in issue.file for p in self.paths),
        ]
        return all(checks)


class Prompts(BaseModel):
    l2_scan: str                   # Jinja2 模板，可用变量见 engine/l2_scan.py
    l2_free: str = ""              # 极简模式的 L2 模板（不给规则）；为空时用 engine/l2_scan.py 的通用模板
    l3_judge: str = ""


class Topic(BaseModel):
    name: str
    title: str
    description: str = ""
    group: str = ""                # 分组：同组的主题（如 concurrency 和它的几个变体）在列表、新建任务中放在一起
    languages: list[str] = Field(default_factory=lambda: ["java"])
    # 要求 L2 在 attrs 中额外输出的字段：字段名 → 说明
    attrs: dict[str, str] = Field(default_factory=dict)
    # 参与指纹计算的 attrs 字段（通用部分为：主题、类别、文件、方法）
    fingerprint_keys: list[str] = Field(default_factory=list)
    reject_reasons: list[str] = Field(default_factory=lambda: ["其他"])
    prefilter: dict[str, list[str]] = Field(default_factory=dict)   # 语言 → 关键字；为空表示不预筛
    l1_rules: list[L1Rule] = Field(default_factory=list)
    l2_rules: list[L2Rule] = Field(default_factory=list)
    levels: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_LEVELS))   # 等级 → 定义
    level_rules: list[LevelRule] = Field(default_factory=list)
    prompts: Prompts

    @model_validator(mode="after")
    def _unique_ids(self) -> Topic:
        missing = [level for level in LEVELS if not self.levels.get(level, "").strip()]
        if missing:
            raise ValueError(f"缺少等级定义：{', '.join(missing)}")
        self.levels = {level: self.levels[level] for level in LEVELS}
        ids = [r.id for r in self.l1_rules] + [r.id for r in self.l2_rules] + [r.id for r in self.level_rules]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"规则 id 重复：{', '.join(dup)}")
        return self
