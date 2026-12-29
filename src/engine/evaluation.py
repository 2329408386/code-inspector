"""统计与训练面（纯计算，不读写存储）：各阶段漏斗、按规则统计；
重复执行（同一配置版本、同一 commit 跑 N 轮）的一致性、L3 准确率与 L4 建议。

L4 只给建议，不自动修改配置；由管理员在配置中心采纳，生成新的配置版本。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass

# ---------------------------------------------------------------- 阶段统计
# 目标：L1、L2 尽量多发现（看各层发现数和独有贡献），L3 尽量拦截非问题（看拦截率、交给用户的准确率、误拦截率）。


def _rate(part: int, total: int) -> float | None:
    return part / total if total else None


def _decisions(items: list[dict]) -> dict:
    confirmed = sum(i.get("review_decision") == "confirmed" for i in items)
    rejected = sum(i.get("review_decision") == "rejected" for i in items)
    return {"total": len(items), "confirmed": confirmed, "rejected": rejected,
            "precision": _rate(confirmed, confirmed + rejected)}


def _origin(issue: dict) -> str:
    layers = {s.split(":", 1)[0] for s in issue.get("sources", [])}
    return "both" if layers == {"l1", "l2"} else f"{layers.pop()}_only" if layers else "none"


LEVELS = ("C1", "C2", "C3", "C4")
MANUAL = ("C1", "C2")          # 需要人工确认的等级
NOT_REPORTED = ("existing", "dismissed")    # 不再报的：增量扫描的存量、曾被人工驳回且代码没变的


def rates(issues: list[dict]) -> dict:
    """一次扫描（或一组问题）的三个比例：
    - l1_intercept / l2_intercept：该层发现的问题（去重后，L1、L2 都发现的两边都算）中被 L3 拦截的比例
    - valid：需要人工确认的问题（C1、C2）中没有被人工驳回的比例（未判断的也算有效）
    """
    new = [i for i in issues if i["group"] not in NOT_REPORTED]
    found = {layer: [i for i in new if any(s.startswith(layer + ":") for s in i["sources"])]
             for layer in ("l1", "l2")}
    manual = [i for i in new if i["group"] in MANUAL]
    rejected = sum(i.get("review_decision") == "rejected" for i in manual)
    result = {}
    for layer, items in found.items():
        intercepted = sum(i["group"] == "intercepted" for i in items)
        result[f"{layer}_found"] = len(items)
        result[f"{layer}_intercepted"] = intercepted
        result[f"{layer}_intercept"] = _rate(intercepted, len(items))
    result.update(manual=len(manual), rejected=rejected, valid=_rate(len(manual) - rejected, len(manual)))
    return result


def by_topic(issues: list[dict], candidates: dict[str, int]) -> list[dict]:
    """按检查主题统计：发现（L1 + L2 候选）、去重后、L3 拦截、L3 有效、与其它主题重复被合并的、最终的问题数。
    最终 = 有效 - 合并；被合并的问题记在保留下来的那个问题的 duplicates 中（带 topic）。"""
    new = [i for i in issues if i["group"] not in NOT_REPORTED]
    merged = Counter(d["topic"] for i in new for d in i.get("duplicates") or []
                     if d.get("topic") and d["topic"] != i.get("topic"))
    stats = []
    for topic in sorted(set(candidates) | {i.get("topic", "") for i in issues} - {""}):
        mine = [i for i in new if i.get("topic") == topic]
        final = sum(i["group"] in LEVELS for i in mine)
        stats.append({"topic": topic, "candidates": candidates.get(topic, 0), "issues": len(mine) + merged[topic],
                      "intercepted": sum(i["group"] == "intercepted" for i in mine),
                      "valid": final + merged[topic], "merged": merged[topic], "final": final,
                      **{lv: sum(i["group"] == lv for i in mine) for lv in LEVELS}})
    return stats


def funnel(issues: list[dict], candidates: dict[str, dict[str, int]], topics: dict[str, int] | None = None) -> dict:
    """一组问题的阶段漏斗。issues 来自 FindingStore.issues（带 group、audit、人工结论），
    candidates 来自 FindingStore.candidate_counts，topics 为各主题候选数（FindingStore.topic_candidate_counts）。"""
    new = [i for i in issues if i["group"] not in NOT_REPORTED]
    origins = Counter(_origin(i) for i in new)
    groups = {g: [i for i in new if i["group"] == g] for g in (*LEVELS, "intercepted")}
    manual = [i for i in new if i["group"] in MANUAL]
    audited = [i for i in groups["intercepted"] if i["audit"]]
    confirmed = [i for i in new if i.get("review_decision") == "confirmed"]
    return {
        "l1": {"candidates": sum(candidates.get("l1", {}).values()), "by_tool": candidates.get("l1", {}),
               "issues": origins["l1_only"] + origins["both"], "only": origins["l1_only"]},
        "l2": {"candidates": sum(candidates.get("l2", {}).values()),
               "issues": origins["l2_only"] + origins["both"], "only": origins["l2_only"]},
        "merged": {"issues": len(issues), "new": len(new),
                   **{g: sum(i["group"] == g for i in issues) for g in NOT_REPORTED},
                   "both": origins["both"]},
        "l3": {**{lv: len(groups[lv]) for lv in LEVELS}, "manual": len(manual),
               "intercepted": len(groups["intercepted"]),
               "intercept_rate": _rate(len(groups["intercepted"]), len(new))},
        "review": {
            "manual": _decisions(manual),                    # C1、C2：precision 即最终准确率
            "other": _decisions(groups["C3"] + groups["C4"]),
            "audited": _decisions(audited),                  # 拦截抽查：confirmed 即误拦截
        },
        "rates": rates(issues),
        # 人工确认的真问题由哪一层发现：衡量 L1、L2 各自的有效贡献
        "confirmed_by": {k: sum(_origin(i) == k for i in confirmed) for k in ("l1_only", "l2_only", "both")},
        "topics": by_topic(issues, topics or {}),
    }


def rule_stats(issues: list[dict], rule_layers: dict[str, str] | None = None) -> list[dict]:
    """按规则统计：命中、各等级、拦截，以及人工确认 / 驳回与准确率。
    rule_layers 为规则 id → 所属层（来自主题配置）；没有时按问题来源推断。"""
    stats: dict[str, Counter] = {}
    layers: dict[str, str] = dict(rule_layers or {})
    for issue in issues:
        if issue["group"] in NOT_REPORTED:
            continue
        for rule_id in issue["rule_ids"]:
            c = stats.setdefault(rule_id, Counter())
            c["hits"] += 1
            c[issue["group"]] += 1
            if issue.get("review_decision"):
                c[issue["review_decision"]] += 1
            if rule_id not in layers:          # 只有一层发现时就是这一层；两层都有时无法区分，按 L1 计
                origin = _origin(issue)
                layers[rule_id] = "l2" if origin == "l2_only" else "l1"
    return [{"rule_id": rule_id, "layer": layers[rule_id],
             **{k: c[k] for k in ("hits", *LEVELS, "intercepted", "confirmed", "rejected")},
             "manual": c["C1"] + c["C2"],
             "intercept_rate": _rate(c["intercepted"], c["hits"]),
             "precision": _rate(c["confirmed"], c["confirmed"] + c["rejected"])}
            for rule_id, c in sorted(stats.items())]


# ---------------------------------------------------------------- 指标

def consistency(rounds: list[set[str]]) -> float | None:
    """各轮问题指纹的交集 / 并集。少于两轮时无意义，返回 None。"""
    if len(rounds) < 2:
        return None
    union = set().union(*rounds)
    if not union:
        return 1.0
    return len(set.intersection(*rounds)) / len(union)


@dataclass
class TaskResult:
    """一次成功扫描用于维度对比的数据。"""

    issues: list[dict]
    l2_fingerprints: set[str]
    batch: str | None = None
    lines: int = 0
    seconds: float = 0.0
    l2_calls: int = 0


def _mean(values: list[float | None]) -> float | None:
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def compare(groups: dict[str, list[TaskResult]]) -> list[dict]:
    """按某个维度（切片策略、主题版本、检视层……）分组对比：
    - stability：同一评测批次内各轮 L2 候选 / 最终问题（C1–C4）指纹的一致性，取各批次平均；没有评测时为空
    - intercept：去重后的新问题被 L3 拦截的比例；l1_intercept / l2_intercept 同 rates
    - false_positive：C1、C2 中人工已判断的问题被驳回的比例
    - per_kline：每千行代码交给用户（C1–C4）的问题数；minutes_per_kline：每千行耗时
    """
    result = []
    for label, tasks in groups.items():
        batches: dict[str, list[TaskResult]] = {}
        for t in tasks:
            if t.batch:
                batches.setdefault(t.batch, []).append(t)
        rounds = [b for b in batches.values() if len(b) >= 2]
        unique: dict[str, dict] = {}
        for t in tasks:
            for issue in t.issues:
                unique.setdefault(issue["fingerprint"], issue)
        issues = list(unique.values())
        new = [i for i in issues if i["group"] not in NOT_REPORTED]
        manual = [i for i in new if i["group"] in MANUAL]
        reviewed = [i for i in manual if i.get("review_decision")]
        lines = sum(t.lines for t in tasks)
        reported = sum(sum(i["group"] in LEVELS for i in t.issues) for t in tasks)
        result.append({
            "label": label, "tasks": len(tasks), "batches": len(rounds),
            "l2_stability": _mean([consistency([t.l2_fingerprints for t in b]) for b in rounds]),
            "issue_stability": _mean([consistency([{i["fingerprint"] for i in t.issues if i["group"] in LEVELS}
                                                   for t in b]) for b in rounds]),
            "intercept": _rate(sum(i["group"] == "intercepted" for i in new), len(new)),
            **{k: v for k, v in rates(issues).items() if k in ("l1_intercept", "l2_intercept", "valid", "manual")},
            "false_positive": _rate(sum(i["review_decision"] == "rejected" for i in reviewed), len(reviewed)),
            "reviewed": len(reviewed),
            "per_kline": reported / lines * 1000 if lines else None,
            "minutes_per_kline": sum(t.seconds for t in tasks) / 60 / lines * 1000 if lines else None,
            "l2_calls": sum(t.l2_calls for t in tasks) / len(tasks) if tasks else None,
        })
    return result


def l3_accuracy(issues: list[dict]) -> float | None:
    """L3 结论与人工结论一致的比例：有效 ↔ 确认，无效 ↔ 驳回；C4（证据不足）不计。"""
    expected = {"valid": "confirmed", "invalid": "rejected"}
    judged = [i for i in issues if i.get("review_decision") and i.get("verdict") in expected and i["group"] != "C4"]
    if not judged:
        return None
    return sum(expected[i["verdict"]] == i["review_decision"] for i in judged) / len(judged)


# ---------------------------------------------------------------- L4 建议
# 基于一次评测的运行记录和人工结论，按层、按规则给出改进建议

MIN_REVIEWED = 5               # 规则至少有多少条人工结论才给出有效率判断
LOW_RATE = 0.3
GOOD_RATE = 0.8
L1_CONSISTENCY = 0.99
LLM_CONSISTENCY = 0.8
FAILURE_RATE = 0.1

# 驳回原因 → 针对性的修改方向
REASON_ADVICE = {
    "已有保护": "在规则反例中补充“调用方已持锁 / 使用并发容器 / 只在初始化时写入”的写法，L3 提示词中强调先查保护",
    "非并发场景": "在规则说明中写清楚并发入口（线程池、@Async、请求线程），并在反例中给出单线程调用的写法",
    "不共享": "在反例中补充局部变量、ThreadLocal、不可变对象、原型作用域 Bean 的写法",
    "重复": "检查该规则与其它规则的类别（category）是否应合并，或调整主题的指纹字段",
}


@dataclass
class Advice:
    level: str                     # warn / info / ok
    target: str                    # 作用对象：L1、L2、L3、规则 id
    text: str


@dataclass
class Round:
    """一轮结果：问题、各层候选指纹。"""

    issues: list[dict]
    l1: set[str]
    l2: set[str]


def verdict_agreement(rounds: list[Round]) -> float | None:
    """各轮都出现的问题中，L3 结论在各轮完全一致的比例。"""
    verdicts = [{i["fingerprint"]: i["verdict"] for i in r.issues if i["verdict"]} for r in rounds]
    if len(verdicts) < 2:
        return None
    common = set.intersection(*(set(v) for v in verdicts))
    if not common:
        return None
    return sum(len({v[fp] for v in verdicts}) == 1 for fp in common) / len(common)


def layer_consistency(sets: list[set[str]]) -> float | None:
    """某层各轮候选的一致性；该层在所有轮次都没有结果（如未运行）时为 None。"""
    return consistency(sets) if any(sets) else None


def analyze(rounds: list[Round], calls: list[dict]) -> dict:
    """返回各项指标与建议列表。"""
    issues = [i for r in rounds for i in r.issues]
    # 同一问题在多轮中出现，人工结论只算一次
    unique = list({i["fingerprint"]: i for i in issues}.values())
    result = {
        "consistency": consistency([{i["fingerprint"] for i in r.issues} for r in rounds]),
        "layers": {
            "l1": layer_consistency([r.l1 for r in rounds]),
            "l2": layer_consistency([r.l2 for r in rounds]),
            "l3": verdict_agreement(rounds),
        },
        "rules": rule_stats(unique),
        "l3_accuracy": l3_accuracy(unique),
        "cost": calls,
    }
    result["advice"] = [asdict(a) for a in advise(result, unique)]
    return result


def advise(result: dict, issues: list[dict]) -> list[Advice]:
    return [*_consistency_advice(result["layers"]), *_rule_advice(result["rules"], issues),
            *_l3_advice(issues), *_cost_advice(result["cost"])]


def _consistency_advice(layers: dict) -> list[Advice]:
    advice = []
    if layers["l1"] is not None and layers["l1"] < L1_CONSISTENCY:
        advice.append(Advice("warn", "L1", f"L1 一致性 {layers['l1']:.0%}，工具结果本应稳定：检查编译是否可重复、"
                                           "工具版本是否在轮次之间变化。"))
    if layers["l2"] is not None and layers["l2"] < LLM_CONSISTENCY:
        advice.append(Advice("warn", "L2", f"L2 一致性 {layers['l2']:.0%}：提示词或模型不稳定。可减少单次调用的规则数、"
                                           "为规则补充正反例，或换用更稳定的模型。"))
    if layers["l3"] is not None and layers["l3"] < LLM_CONSISTENCY:
        advice.append(Advice("warn", "L3", f"L3 结论跨轮一致率 {layers['l3']:.0%}：在判别提示词中把“有效 / 无效”的条件"
                                           "写得更具体，并要求每条结论给出证据位置。"))
    return advice


def _rule_advice(rules: list[dict], issues: list[dict]) -> list[Advice]:
    """人工结论足够多的规则：有效率低给出驳回原因和建议，有效率高给出肯定。"""
    reasons: dict[str, Counter] = {}
    for issue in issues:
        if issue.get("review_decision") != "rejected":
            continue
        for rule_id in issue["rule_ids"]:
            reasons.setdefault(rule_id, Counter())[issue.get("review_reason") or "其他"] += 1
    advice = []
    for rule in rules:
        reviewed = rule["confirmed"] + rule["rejected"]
        if reviewed < MIN_REVIEWED:
            continue
        if rule["precision"] >= GOOD_RATE:
            advice.append(Advice("ok", rule["rule_id"], f"有效率 {rule['precision']:.0%}，表现良好。"))
        elif rule["precision"] < LOW_RATE:
            top = reasons.get(rule["rule_id"], Counter()).most_common(1)
            advice.append(Advice("warn", rule["rule_id"], _low_precision_text(rule, reviewed, top[0] if top else None)))
    return advice


def _low_precision_text(rule: dict, reviewed: int, top_reason: tuple[str, int] | None) -> str:
    text = f"有效率 {rule['precision']:.0%}（{rule['confirmed']}/{reviewed}）"
    if top_reason is None:
        return text + "：建议修改规则描述和反例，或停用该规则。"
    reason, count = top_reason
    return (text + f"，驳回原因多为“{reason}”（{count} 条）："
            + REASON_ADVICE.get(reason, "建议查看驳回说明后修改规则描述和反例") + "。")


def _l3_advice(issues: list[dict]) -> list[Advice]:
    advice = []
    missed = [i for i in issues if i.get("verdict") == "invalid" and i.get("review_decision") == "confirmed"]
    false_valid = [i for i in issues if i.get("verdict") == "valid" and i.get("review_decision") == "rejected"]
    if missed:
        advice.append(Advice("warn", "L3", f"L3 把 {len(missed)} 个人工确认的问题判为无效（误杀）："
                                           "收紧“无效”的判定条件，要求必须找到具体的保护代码才能判无效。"))
    if false_valid:
        top = Counter(i.get("review_reason") or "其他" for i in false_valid).most_common(1)[0][0]
        advice.append(Advice("info", "L3", f"L3 把 {len(false_valid)} 个被驳回的问题判为有效，驳回原因多为“{top}”："
                                           "在判别提示词中强调先检查这一点。"))
    if not any(i.get("review_decision") for i in issues):
        advice.append(Advice("info", "人工", "还没有人工结论，有效率和 L3 准确率暂无法计算。"))
    return advice


def _cost_advice(cost: list[dict]) -> list[Advice]:
    return [Advice("warn", row["layer"].upper(), f"{row['layer'].upper()} 调用失败 {row['failed']}/{row['calls']} 次："
                                                 "检查模型网关和输出格式，失败的部分没有结果。")
            for row in cost if row["calls"] and row["failed"] / row["calls"] > FAILURE_RATE]
