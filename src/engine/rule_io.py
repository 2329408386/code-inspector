"""规则导入导出：主题的 L1 / L2 / 分级规则导出成 JSON；导入时解析 JSON 或 YAML，逐条校验。

导入的格式不对时，可以把原文交给 L2 配置的对话模型改写成正确格式（repair），结果只作预览，
由用户确认后再合并进主题、保存为新版本。
"""
from __future__ import annotations

import json
from collections.abc import Callable

import yaml
from pydantic import BaseModel, ValidationError

from ..model.topic import L1Rule, L2Rule, LevelRule, Topic
from ..util.llm import extract_json

KINDS: dict[str, type[BaseModel]] = {"l1_rules": L1Rule, "l2_rules": L2Rule, "level_rules": LevelRule}
TITLES = {"l1_rules": "L1 规则", "l2_rules": "L2 规则", "level_rules": "分级规则"}

REPAIR_PROMPT = """把下面用户提供的规则内容改写成规定的 JSON 格式。只做格式转换：保留原有的规则 id、含义和文字，
不要新增或删除规则，不要编造缺失的内容（拿不准的可选字段直接省略）。

格式：{{"l1_rules": [...], "l2_rules": [...], "level_rules": [...]}}，没有的类别给空数组。
- L1 规则（工具检测器）：{{"id", "tool": "spotbugs|semgrep|pmd", "ref": "检测器标识或 Semgrep 规则 YAML 全文",
  "category", "title", "severity": "high|medium|low", "language": "java", "enabled": true}}
- L2 规则（写进提示词的检查要点）：{{"id", "name", "description", "category", "positive": "应当报出的写法",
  "negative": "不应报出的写法", "hint", "severity", "languages": ["java"], "enabled": true}}
- 分级规则（命中即定级）：{{"id", "level": "C1|C2|C3|C4", "note", "categories": [], "rule_ids": [], "keywords": [],
  "paths": [], "enabled": true}}
参考的类别（category）：{categories}

上一次解析的错误：
{errors}

用户提供的内容：
{text}

只输出一个 JSON 对象。"""


def export_rules(topic: Topic) -> dict:
    return {"topic": topic.name, **{kind: [r.model_dump() for r in getattr(topic, kind)] for kind in KINDS}}


def _load(text: str) -> object:
    """JSON 或 YAML；都不是时取文本中的第一个 JSON 对象（模型输出常带前后说明）。"""
    try:
        return json.loads(text)
    except ValueError:
        pass
    try:
        data = yaml.safe_load(text)
        if isinstance(data, (dict, list)):
            return data
        error = "内容不是对象或列表"
    except yaml.YAMLError as exc:
        error = str(exc).splitlines()[0]
    try:
        return extract_json(text)
    except ValueError:
        raise ValueError(f"既不是 JSON 也不是 YAML：{error}") from None


def _kind_of(item: dict) -> str:
    """不分类的列表：按字段判断是哪种规则。"""
    if "tool" in item or "ref" in item:
        return "l1_rules"
    if "level" in item:
        return "level_rules"
    return "l2_rules"


def parse(text: str) -> tuple[dict[str, list[dict]], list[str]]:
    """解析导入的内容，返回 (各类合法规则, 错误列表)。接受 {l1_rules, l2_rules, level_rules}、
    规则列表，或整个主题配置。"""
    data = _load(text.strip())
    if isinstance(data, list):
        grouped: dict[str, list] = {kind: [] for kind in KINDS}
        for item in data:
            grouped[_kind_of(item) if isinstance(item, dict) else "l2_rules"].append(item)
        data = grouped
    if not isinstance(data, dict) or not any(k in data for k in KINDS):
        raise ValueError("没有找到规则：需要包含 l1_rules / l2_rules / level_rules 之一，或是规则列表")
    rules: dict[str, list[dict]] = {kind: [] for kind in KINDS}
    errors: list[str] = []
    for kind, model in KINDS.items():
        items = data.get(kind) or []
        if not isinstance(items, list):
            errors.append(f"{kind} 应当是列表")
            continue
        for index, item in enumerate(items, 1):
            rule_id = item.get("id") if isinstance(item, dict) else None
            label = f"{TITLES[kind]}第 {index} 条" + (f"（{rule_id}）" if rule_id else "")
            if not isinstance(item, dict):
                errors.append(f"{label}：不是对象")
                continue
            try:
                rules[kind].append(model.model_validate(item).model_dump())
            except ValidationError as exc:
                problems = (f"{'.'.join(map(str, e['loc']))} {e['msg']}" for e in exc.errors())
                errors.append(f"{label}：" + "；".join(problems))
    return rules, errors


def current_rules(body: dict) -> dict[str, list[dict]]:
    """表单中现有的规则（规范化后，便于和导入的比较）；不合法的条目忽略。"""
    result: dict[str, list[dict]] = {}
    for kind, model in KINDS.items():
        result[kind] = []
        for item in body.get(kind) or []:
            try:
                result[kind].append(model.model_validate(item).model_dump())
            except ValidationError:
                continue
    return result


def preview(existing: dict[str, list[dict]], rules: dict[str, list[dict]]) -> dict[str, dict[str, list[str]]]:
    """与现有规则对比：新增 / 更新 / 不变的规则 id。"""
    result = {}
    for kind in KINDS:
        current = {r["id"]: r for r in existing.get(kind, [])}
        added = [r["id"] for r in rules[kind] if r["id"] not in current]
        updated = [r["id"] for r in rules[kind] if r["id"] in current and current[r["id"]] != r]
        same = [r["id"] for r in rules[kind] if current.get(r["id"]) == r]
        result[kind] = {"added": added, "updated": updated, "unchanged": same}
    return result


def import_rules(text: str, body: dict, repair: Callable[[str], str] | None = None) -> dict:
    """解析导入内容，与 body（表单中当前的主题配置）对比；格式不对且提供了 repair（调用模型、返回模型输出）时，
    让模型改写后再解析一次。"""
    existing = current_rules(body)
    try:
        rules, errors = parse(text)
    except ValueError as exc:
        rules, errors = {kind: [] for kind in KINDS}, [str(exc)]
    repaired = False
    if errors and repair is not None:
        categories = sorted({r["category"] for kind in ("l1_rules", "l2_rules") for r in existing[kind]})
        reply = repair(REPAIR_PROMPT.format(categories="、".join(categories) or "无", errors="\n".join(errors[:20]),
                                            text=text[:60000]))
        try:
            rules, errors = parse(reply)
            repaired = True
        except ValueError as exc:
            errors = errors + [f"模型改写后仍无法解析：{exc}"]
    return {"rules": rules, "errors": errors, "repaired": repaired, "diff": preview(existing, rules)}


def merge(body: dict, rules: dict[str, list[dict]]) -> dict:
    """把导入的规则合并进主题配置：同 id 覆盖，新的追加在后。"""
    body = dict(body)
    for kind in KINDS:
        incoming = {r["id"]: r for r in rules.get(kind, [])}
        kept = [incoming.pop(r["id"], r) for r in body.get(kind, [])]
        body[kind] = kept + list(incoming.values())
    return body
