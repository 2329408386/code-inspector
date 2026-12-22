"""训练面指标：一致性、规则有效率、L3 准确率。"""
from __future__ import annotations


def consistency(rounds: list[set[str]]) -> float | None:
    """各轮问题指纹的交集 / 并集。少于两轮时无意义，返回 None。"""
    if len(rounds) < 2:
        return None
    union = set().union(*rounds)
    if not union:
        return 1.0
    return len(set.intersection(*rounds)) / len(union)


def rule_effectiveness(issues: list[dict]) -> list[dict]:
    """按规则统计：已人工判断的问题中被确认的比例。issues 需带 rule_ids 和 review_decision。"""
    stats: dict[str, dict] = {}
    seen: set[tuple[str, str]] = set()
    for issue in issues:
        decision = issue.get("review_decision")
        for rule_id in issue["rule_ids"]:
            key = (rule_id, issue["fingerprint"])
            if key in seen:
                continue
            seen.add(key)
            item = stats.setdefault(rule_id, {"rule_id": rule_id, "hits": 0, "reviewed": 0, "confirmed": 0})
            item["hits"] += 1
            if decision:
                item["reviewed"] += 1
                item["confirmed"] += decision == "confirmed"
    for item in stats.values():
        item["rate"] = item["confirmed"] / item["reviewed"] if item["reviewed"] else None
    return sorted(stats.values(), key=lambda x: x["rule_id"])


def l3_accuracy(issues: list[dict]) -> float | None:
    """L3 结论与人工结论一致的比例：有效 ↔ 确认，无效 ↔ 驳回；存疑不计。"""
    expected = {"valid": "confirmed", "invalid": "rejected"}
    judged = [i for i in issues if i.get("review_decision") and i.get("verdict") in expected]
    if not judged:
        return None
    return sum(expected[i["verdict"]] == i["review_decision"] for i in judged) / len(judged)
