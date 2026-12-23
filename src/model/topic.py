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

    tool: str                      # spotbugs / infer / semgrep / pmd，对应 engine/tools.py 中的适配器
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


class Prompts(BaseModel):
    l2_scan: str                   # Jinja2 模板，可用变量见 engine/l2_scan.py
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
    prompts: Prompts

    @model_validator(mode="after")
    def _unique_ids(self) -> Topic:
        ids = [r.id for r in self.l1_rules] + [r.id for r in self.l2_rules]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"规则 id 重复：{', '.join(dup)}")
        return self
