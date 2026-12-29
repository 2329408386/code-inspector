"""建任务前预估耗时：按扫描范围的规模、切片策略、模型并发数，以及最近成功扫描的实际耗时估算每个阶段。

纯计算，不读写存储（代码内容由调用方从镜像读出）。L2 的调用次数与执行时算法一致：
按主题的语言、预筛关键字挑出要扫的文件，按规则模式每次调用最多带 L2_RULES_PER_CALL 条规则，多了分批。
没有历史时用默认值（来自真实扫描的经验数据），结果只是粗略参考。
L2 单次调用耗时按 “固定开销 + 每行耗时 × 行数” 估算：切得越碎，固定开销越多，但单片越快、并发越充分。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from statistics import median

from ..model.config import ResolvedRules
from ..model.task import Slicing
from ..util.lang import for_file
from .l2_scan import L2_RULES_PER_CALL, describe_calls
from .slicing import MAX_FILE_BYTES

CALL_OVERHEAD = 15.0           # L2 每次调用的固定开销（秒）
DEFAULTS = {
    "prepare": 30.0,           # 准备代码（秒）
    "l1_per_line": 0.003,      # L1 每行耗时（含编译）
    "l2_per_line": 0.2,        # L2 每行耗时（扣除固定开销后，单个并发）
    "issues_per_kline": 4.0,   # 每千行去重后的问题数
    "issues_per_batch": 4.0,   # L3 每次会话判别的问题数
    "l3_call": 240.0,          # L3 每次会话耗时
}


@dataclass
class History:
    """一次成功扫描的实际数据。"""

    lines: int
    stages: dict[str, float]                       # 阶段 → 耗时（秒）
    calls: dict[str, dict] = field(default_factory=dict)   # 层 → {calls, duration}
    issues: int = 0
    l2_passes: int = 1                             # L2 扫了几次（L2 每行耗时按总扫描行数算）


def rates(history: list[History]) -> tuple[dict[str, float], int]:
    """从历史数据得到各项速率，返回 (速率, 用到的扫描次数)；某项没有数据时用默认值。"""
    usable = [h for h in history if h.lines > 0]
    r = dict(DEFAULTS)
    if not usable:
        return r, 0
    if prepare := [h.stages["prepare"] for h in usable if "prepare" in h.stages]:
        r["prepare"] = median(prepare)
    if l1 := [(h.stages["l1"], h.lines) for h in usable if "l1" in h.stages]:
        r["l1_per_line"] = sum(t for t, _ in l1) / sum(n for _, n in l1)
    l2 = [(h.calls["l2"], h.lines * h.l2_passes) for h in usable if h.calls.get("l2", {}).get("calls")]
    if l2:
        model_seconds = sum(c["duration"] - CALL_OVERHEAD * c["calls"] for c, _ in l2)   # 去掉每次调用的固定开销
        r["l2_per_line"] = max(0.01, model_seconds / sum(n for _, n in l2))
    per_kline = sum(h.issues for h in usable) / sum(h.lines for h in usable) * 1000
    r["issues_per_kline"] = per_kline or DEFAULTS["issues_per_kline"]
    l3 = [h.calls["l3"] for h in usable if h.calls.get("l3", {}).get("calls")]
    if l3:
        r["l3_call"] = sum(c["duration"] for c in l3) / sum(c["calls"] for c in l3)
        judged = sum(h.issues for h in usable if h.calls.get("l3", {}).get("calls"))
        r["issues_per_batch"] = max(1.0, judged / sum(c["calls"] for c in l3))
    return r, len(usable)


def slice_count(lines: dict[str, int], slicing: Slicing) -> int:
    """按切片策略估算 L2 片数（每个主题）。lines 为文件 → 行数。"""
    limit = slicing.limit
    if slicing.strategy == "file":
        return len(lines)
    if slicing.strategy in ("split", "methods"):
        return sum(math.ceil(n / limit) if n > limit else 1 for n in lines.values())
    by_dir: dict[str, list[int]] = {}
    for path, n in lines.items():
        by_dir.setdefault(str(PurePosixPath(path).parent), []).append(n)
    count = 0
    for sizes in by_dir.values():
        big = [n for n in sizes if n > limit]
        count += len(big) + math.ceil(sum(n for n in sizes if n <= limit) / limit)
    return count


def line_count(text: str) -> int:
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


L2Group = tuple[dict[str, int], int]     # (文件 → 行数, 每片调用几次)


def l2_groups(texts: dict[str, str], rules: list[ResolvedRules], styles: dict[str, str]) -> list[L2Group]:
    """和切片阶段一样挑出 L2 要扫的文件，按（主题, 语言）分组；styles 为主题 → L2 模式。极简模式每片调用 1 次；
    按规则模式只看有 L2 规则的主题，每片的调用次数 = 该语言的规则数 ÷ 每次最多带的条数（向上取整）。"""
    topics = [r for r in rules if styles.get(r.topic.name) == "free" or r.l2]
    groups: dict[tuple[str, str], L2Group] = {}
    for path, text in texts.items():
        language = for_file(path)
        if language is None or not text.strip() or len(text) > MAX_FILE_BYTES:
            continue
        for r in topics:
            keywords = r.topic.prefilter.get(language.language, [])
            if language.language not in r.topic.languages or keywords and not any(k in text for k in keywords):
                continue
            count = sum(language.language in rule.languages for rule in r.l2)
            free = styles.get(r.topic.name) == "free"
            files, _ = groups.setdefault((r.topic.name, language.language),
                                         ({}, 1 if free else math.ceil(count / L2_RULES_PER_CALL)))
            files[path] = line_count(text)
    return list(groups.values())


def estimate(lines: dict[str, int], slicing: Slicing, *, run_l1: bool, l2: list[L2Group], l2_passes: int = 1,
             l3_batch: int = 4, capacity: dict[str, int], history: list[History]) -> dict:
    """lines 为扫描范围内源文件 → 行数，l2 为 L2 要扫的文件分组（见 l2_groups，不跑 L2 时为空）。
    返回各阶段预估秒数与依据。"""
    r, used = rates(history)
    total_lines = sum(lines.values())
    counts = [(slice_count(files, slicing), files, batches) for files, batches in l2]
    slices = sum(n for n, _, _ in counts)
    per_pass = sum(n * batches for n, _, batches in counts)
    calls = per_pass * l2_passes
    scanned = sum(sum(files.values()) * batches for _, files, batches in counts) * l2_passes   # 送给模型的总行数
    issues = total_lines / 1000 * r["issues_per_kline"]
    batches = math.ceil(issues / min(r["issues_per_batch"], l3_batch)) if issues else 0
    cap_l2, cap_l3 = max(1, capacity.get("l2", 1)), max(1, capacity.get("l3", 1))
    l2_rounds = math.ceil(calls / cap_l2) if calls else 0
    stages = [
        ("prepare", "准备代码", r["prepare"], "克隆 / 更新代码、检出"),
        ("l1", "L1 工具扫描", total_lines * r["l1_per_line"] if run_l1 else 0, "按每行耗时（含编译）"),
        ("l2", "L2 LLM 直扫", (calls * CALL_OVERHEAD + scanned * r["l2_per_line"]) / cap_l2,
         f"{describe_calls(slices, per_pass, l2_passes)}，并发 {cap_l2}，约 {l2_rounds} 轮"),
        ("dedup", "归一去重", 5, ""),
        ("l3", "L3 判别", batches * r["l3_call"] / cap_l3,
         f"约 {round(issues)} 个问题、{batches} 次会话，并发 {cap_l3}"),
    ]
    items = [{"stage": key, "title": title, "seconds": round(seconds), "note": note}
             for key, title, seconds, note in stages if seconds or key in ("prepare", "dedup")]
    return {
        "available": True, "files": len(lines), "lines": total_lines, "slices": slices, "l2_calls": calls,
        "stages": items, "total": sum(i["seconds"] for i in items),
        "basis": f"按最近 {used} 次成功扫描的实际耗时估算" if used else "还没有历史扫描，按默认经验值估算",
    }
