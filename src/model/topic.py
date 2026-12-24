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

# 等级定义：写进 L3 提示词，L3 按它给每个有效问题定级；可在配置中心按业务修改
DEFAULT_LEVELS = {
    "C1": "致命：正常使用就会触发，导致服务挂死 / 死锁、数据不可逆地损坏或丢失且没有补偿",
    "C2": "严重：特定时序或负载下触发，导致数据错误、状态损坏、静默丢失、线程卡住，但有兜底或可人工恢复",
    "C3": "一般：问题成立，但影响小、概率低或能自行恢复",
    "C4": "提示：隐患或证据不足——依赖部署方式 / 运行时配置、入口在仓库之外，或几乎不会触发",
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
