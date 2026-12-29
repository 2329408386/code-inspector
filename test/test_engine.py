"""引擎单元测试：范围、切片、去重、输出解析、L1 工具结果、预估、规则导入、指标与 L4 建议。"""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.engine import rule_io
from src.engine.context import Context, Slice
from src.engine.dedup import merge, snippet, snippets
from src.engine.estimate import History, estimate, l2_groups, slice_count
from src.engine.evaluation import (
    Round,
    TaskResult,
    analyze,
    compare,
    consistency,
    funnel,
    l3_accuracy,
    rates,
    rule_stats,
)
from src.engine.l2_scan import describe_calls, finding_file, output_format
from src.engine.l3_judge import apply_level_rules, merge_across_topics, merge_same_cause, parse_verdicts
from src.engine.prepare import in_scope
from src.engine.slicing import SliceStage, method_groups, numbered, numbered_lines
from src.engine.tools import PathResolver, SarifResult, describe_spotbugs, parse_sarif
from src.model.config import ResolvedRules
from src.model.task import Candidate, Issue, Slicing
from src.model.topic import LevelRule, Topic, grade
from src.util.lang import for_file

from .conftest import SOURCE


def test_scope():
    assert in_scope("order/A.java", [], [])
    assert in_scope("order/A.java", ["order/"], [])
    assert not in_scope("orders/A.java", ["order"], [])
    assert not in_scope("order/test/A.java", ["order"], ["**/test/**"])
    assert not in_scope("docs/A.java", [], ["docs"])


def _c(layer, rule, category, line, method="get", attrs=None):
    return Candidate(layer=layer, source="x", topic="t", rule_id=rule, category=category, file="A.java",
                     line=line, method=method, title=f"{layer}-{rule}", attrs=attrs or {})


def test_merge_l1_l2_same_method():
    issues = merge([_c("l1", "S1", "cta", 11), _c("l2", "L1", "cta", 12, attrs={"field": "cache"}),
                    _c("l2", "L2", "other", 12)], {})
    assert len(issues) == 2
    merged = next(i for i in issues if i.category == "cta")
    assert merged.rule_ids == ["L1", "S1"] and merged.title == "l2-L1" and merged.attrs == {"field": "cache"}
    assert merged.sources == ["l1:x", "l2:x"]


def test_fingerprint_without_method_uses_line():
    issues = merge([_c("l1", "S", "c", 3, method=""), _c("l1", "S", "c", 9, method="")], {})
    assert len(issues) == 2


def test_sarif(tmp_path):
    doc = {"runs": [{"results": [
        {"ruleId": "a.b.rule", "message": {"text": "m"},
         "locations": [{"physicalLocation": {"artifactLocation": {"uri": "src/A.java"}, "region": {"startLine": 7}}}]},
        {"ruleId": "nolocation", "message": {"text": "m"}},
    ]}]}
    [r] = parse_sarif(doc)
    assert (r.rule, r.file, r.line) == ("a.b.rule", "src/A.java", 7)


def test_metrics():
    assert consistency([{"a", "b"}, {"a", "c"}]) == 1 / 3
    assert consistency([{"a"}]) is None
    issues = [
        {"fingerprint": "1", "rule_ids": ["R1", "R2"], "review_decision": "confirmed", "verdict": "valid",
         "group": "C2"},
        {"fingerprint": "2", "rule_ids": ["R1"], "review_decision": "rejected", "verdict": "valid", "group": "C2"},
        {"fingerprint": "3", "rule_ids": ["R1"], "review_decision": None, "verdict": None, "group": "C4"},
    ]
    stats = {s["rule_id"]: s for s in rule_stats(issues)}
    assert stats["R1"]["hits"] == 3 and stats["R1"]["precision"] == 0.5 and stats["R2"]["precision"] == 1.0
    assert l3_accuracy(issues) == 0.5


def test_numbered():
    code = numbered(SOURCE)
    assert code.splitlines()[0] == "    1 | package a;" and code.splitlines()[-1] == "   23 | }"


def test_parse_verdicts():
    text = 'xx {"verdicts": [{"fingerprint": "aa", "verdict": "Invalid", "reason": "有锁", ' \
           '"evidence": [{"file": "A.java", "line": 3, "note": "synchronized"}]}, ' \
           '{"fingerprint": "zz", "verdict": "valid"}, {"fingerprint": "bb", "verdict": "maybe"}]}'
    result = parse_verdicts(text, {"aa", "bb"})
    assert list(result) == ["aa"] and result["aa"]["verdict"] == "invalid"
    assert result["aa"]["evidence"] == [{"file": "A.java", "line": 3, "note": "synchronized"}]
    with pytest.raises(ValueError):
        parse_verdicts('{"verdicts": []}', {"aa"})
    with pytest.raises(ValueError):
        parse_verdicts("no json", {"aa"})


def _issue(fp, rule, verdict=None, decision=None, reason=""):
    group = {"valid": "C2", "invalid": "intercepted"}.get(verdict, "C4")
    return {"fingerprint": fp, "rule_ids": [rule], "verdict": verdict, "group": group, "review_decision": decision,
            "review_reason": reason}


def test_advisor():
    bad = [_issue(f"b{i}", "R-BAD", "valid", "rejected", "已有保护") for i in range(5)]
    good = [_issue(f"g{i}", "R-GOOD", "valid", "confirmed") for i in range(5)]
    missed = [_issue("m0", "R-GOOD", "invalid", "confirmed")]
    round1 = Round(bad + good + missed, {"x", "y"}, {"p", "q"})
    round2 = Round([dict(i, verdict="uncertain") if i["fingerprint"] == "b0" else i for i in bad + good + missed],
                   {"x", "y"}, {"p"})
    result = analyze([round1, round2], [{"layer": "l2", "calls": 10, "failed": 5, "input_tokens": 0,
                                         "output_tokens": 0, "duration": 1}])
    assert result["layers"]["l1"] == 1.0 and result["layers"]["l2"] == 0.5
    assert result["layers"]["l3"] == 10 / 11
    advice = {(a["target"], a["level"]): a["text"] for a in result["advice"]}
    assert "已有保护" in advice[("R-BAD", "warn")] and "调用方已持锁" in advice[("R-BAD", "warn")]
    assert ("R-GOOD", "ok") in advice
    assert "误杀" in advice[("L3", "warn")]
    assert ("L2", "warn") in advice
    assert analyze([Round([], set(), set()), Round([], set(), set())], [])["layers"]["l2"] is None
    assert any("调用失败" in text for (target, _), text in advice.items() if target == "L2")


def test_path_resolver(tmp_path):
    resolve = PathResolver(tmp_path, ["mod/src/main/java/com/x/A.java", "B.java", "x/B.java"])
    assert resolve("com/x/A.java") == "mod/src/main/java/com/x/A.java"
    assert resolve(str(tmp_path / "mod/src/main/java/com/x/A.java")) == "mod/src/main/java/com/x/A.java"
    assert resolve("file://" + str(tmp_path / "B.java")) == "B.java"
    assert resolve("B.java") == "B.java"
    assert resolve("y/B.java") is None


def test_parse_verdicts_requires_scenario():
    text = '{"verdicts": [{"fingerprint": "aa", "verdict": "valid", "reason": "r"}, ' \
           '{"fingerprint": "bb", "verdict": "valid", "scenario": "线程 A、B 同时 put", ' \
           '"evidence": [{"file": "A.java", "line": 5, "note": "put"}]}]}'
    result = parse_verdicts(text, {"aa", "bb"})
    assert (result["aa"]["verdict"], result["aa"]["level"]) == ("valid", "C4")      # 说不清触发场景的只作提示
    assert result["bb"]["level"] == "C3" and result["bb"]["scenario"] == "线程 A、B 同时 put"   # 没给等级按 C3


def test_funnel_and_rule_stats():
    def issue(fp, sources, group, decision=None, audit=False, rules=("R1",)):
        return {"fingerprint": fp, "sources": sources, "group": group, "review_decision": decision,
                "audit": audit, "rule_ids": list(rules)}

    issues = [
        issue("1", ["l1:pmd"], "C1", "confirmed"),
        issue("2", ["l1:pmd", "l2:llm"], "C2", "rejected", rules=("R1", "R2")),
        issue("3", ["l2:llm"], "C4", rules=("R2",)),
        issue("4", ["l2:llm"], "intercepted", "confirmed", audit=True, rules=("R2",)),
        issue("5", ["l2:llm"], "intercepted", rules=("R2",)),
        issue("6", ["l1:pmd"], "existing"),
    ]
    s = funnel(issues, {"l1": {"pmd": 4, "semgrep": 1}, "l2": {"llm": 6}})
    assert s["l1"] == {"candidates": 5, "by_tool": {"pmd": 4, "semgrep": 1}, "issues": 2, "only": 1}
    assert s["l2"] == {"candidates": 6, "issues": 4, "only": 3}
    assert s["merged"] == {"issues": 6, "new": 5, "existing": 1, "dismissed": 0, "both": 1}
    assert s["l3"] == {"C1": 1, "C2": 1, "C3": 0, "C4": 1, "manual": 2, "intercepted": 2, "intercept_rate": 0.4}
    assert s["review"]["manual"] == {"total": 2, "confirmed": 1, "rejected": 1, "precision": 0.5}
    assert s["review"]["audited"] == {"total": 1, "confirmed": 1, "rejected": 0, "precision": 1.0}   # 误拦截 1 个
    assert s["confirmed_by"] == {"l1_only": 1, "l2_only": 1, "both": 0}

    by_rule = {r["rule_id"]: r for r in rule_stats(issues, {"R2": "l2"})}
    assert by_rule["R1"] == {"rule_id": "R1", "layer": "l1", "hits": 2, "C1": 1, "C2": 1, "C3": 0, "C4": 0,
                            "intercepted": 0, "confirmed": 1, "rejected": 1, "manual": 2, "intercept_rate": 0.0,
                            "precision": 0.5}
    assert by_rule["R2"]["layer"] == "l2"
    assert by_rule["R2"]["hits"] == 4 and by_rule["R2"]["intercepted"] == 2


def test_describe_spotbugs():
    field = "org.x.SoftReferenceObjectPool.createCount"
    item = SarifResult("IS2_INCONSISTENT_SYNC", "A.java", 1, "Inconsistent synchronization", [field, "80"],
                       member=field)
    assert describe_spotbugs(item) == ("字段 createCount 的访问约 80% 在锁内，其余未加锁，可能读到不一致的值。",
                                       "createCount")
    item = SarifResult("XX", "A.java", 1, "short", ["org.x.A.f", "org.x.A.m()"], template="Bad {0} in {1}.")
    assert describe_spotbugs(item) == ("Bad A.f in A.m().", "")


def test_parse_verdicts_rewrite_and_level():
    ev = '"evidence": [{"file": "A.java", "line": 3, "note": "入口"}]'
    text = ('{"verdicts": [{"fingerprint": "aa", "verdict": "valid", "scenario": "s", "level": "c1", '
            f'"title": "标题", "description": "说明", "same_as": "bb", {ev}}}, '
            f'{{"fingerprint": "bb", "verdict": "valid", "scenario": "s", "same_as": "zz", {ev}}}, '
            '{"fingerprint": "cc", "verdict": "invalid", "level": "C1", "same_as": "cc"}, '
            '{"fingerprint": "dd", "verdict": "valid", "scenario": "s", "level": "C1"}, '
            f'{{"fingerprint": "ee", "verdict": "uncertain", "scenario": "s", "reason": "缺部署信息", {ev}}}]}}')
    r = parse_verdicts(text, {"aa", "bb", "cc", "dd", "ee"})
    assert (r["dd"]["verdict"], r["dd"]["level"]) == ("valid", "C4")      # 没有代码位置作证据：只作提示
    assert (r["ee"]["verdict"], r["ee"]["level"]) == ("valid", "C4")      # 旧格式的存疑
    assert (r["aa"]["level"], r["aa"]["title"], r["aa"]["same_as"]) == ("C1", "标题", "bb")
    assert r["bb"]["level"] == "C3" and r["bb"]["same_as"] == ""          # 缺省 C3；指向本批之外的忽略
    assert r["cc"]["level"] is None and r["cc"]["same_as"] == ""          # 无效的不带等级；不能指向自己


def test_grading_by_likelihood_and_impact():
    """等级由“触发难度 × 影响”按矩阵算出，模型给的 level 被忽略；只给 level 的旧输出按它给的。"""
    assert [grade(lk, im) for lk, im in [("common", "fatal"), ("conditional", "fatal"), ("common", "serious"),
                                          ("extreme", "fatal"), ("conditional", "serious"), ("extreme", "serious"),
                                          ("unknown", "fatal"), ("conditional", "minor")]] == \
        ["C1", "C2", "C2", "C3", "C3", "C4", "C4", "C4"]
    ev = '"scenario": "s", "evidence": [{"file": "A.java", "line": 3, "note": "入口"}]'

    def verdict(fp, **fields):
        return json.dumps({"fingerprint": fp, "verdict": "valid", **fields}, ensure_ascii=False)[:-1] + f", {ev}}}"

    text = '{"verdicts": [' + ", ".join([
        verdict("aa", likelihood="特定", impact="致命", level="C1"),      # 简写也认得
        verdict("bb", likelihood="极端", impact="严重"),
        verdict("cc", likelihood="common", impact="minor"),
        verdict("dd", level="C2"),                                        # 旧输出
        verdict("ee", likelihood="常规"),                                 # 只给一项：按缺省
    ]) + "]}"
    r = parse_verdicts(text, {"aa", "bb", "cc", "dd", "ee"})
    assert [(r[fp]["level"], r[fp]["likelihood"], r[fp]["impact"]) for fp in ("aa", "bb", "cc")] == [
        ("C2", "conditional", "fatal"), ("C4", "extreme", "serious"), ("C3", "common", "minor")]
    assert r["dd"]["level"] == "C2" and r["ee"]["level"] == "C3"


def test_snippet_survives_moves_but_not_edits():
    lines = ["a", "b", "  if (x) {", "    put(x);", "  }", "c"]
    saved = snippet(lines, 3)
    assert saved in snippets("\n".join(["new line", *lines]))                # 整体下移、只改缩进仍认得
    assert saved in snippets("\n".join(text.strip() for text in lines))
    assert saved not in snippets("\n".join(lines).replace("put(x)", "put(x + 1)"))


def test_level_rules():
    def issue(fp, verdict="valid", level="C3", category="lock-usage", file="a/job/A.java"):
        return Issue(fingerprint=fp, topic="t", category=category, file=file, line=1, title="持锁时等待设备回复",
                     rule_ids=["L2-LOCK-USAGE"], verdict=verdict, level=level)

    topic = type("T", (), {"level_rules": [
        LevelRule(id="LV-EMPTY", level="C1"),                                     # 没有条件：不生效
        LevelRule(id="LV-JOB-LOCK", level="C1", categories=["lock-usage"], paths=["/job/"]),
        LevelRule(id="LV-WAIT", level="C2", keywords=["等待"]),
    ]})()
    issues = [issue("a"), issue("b", file="b/dev/B.java"), issue("c", verdict="invalid", level=None),
              issue("d", category="visibility", file="x.java")]
    issues[3].title = "标志没有 volatile"
    assert apply_level_rules(issues, {"t": topic}) == 2
    expected = [("C1", "LV-JOB-LOCK"), ("C2", "LV-WAIT"), (None, ""), ("C3", "")]
    assert [(i.level, i.level_rule) for i in issues] == expected


def test_merge_same_cause():
    def issue(fp, verdict, level=None, line=1):
        return Issue(fingerprint=fp, topic="t", category="c", file="A.java", line=line, method=f"m{fp}", title=fp,
                     rule_ids=[f"R{fp}"], sources=[f"l2:{fp}"], verdict=verdict, level=level)

    issues = [issue("b", "valid", "C1", 5), issue("a", "valid", "C3", line=9), issue("c", "invalid")]
    assert merge_same_cause(issues, {"b": "a"}) == 1
    assert [i.fingerprint for i in issues] == ["a", "c"]                   # 保留指纹最小的
    keep = issues[0]
    assert (keep.verdict, keep.level) == ("valid", "C1")                     # 结论取最严重的
    assert keep.duplicates == [{"fingerprint": "b", "topic": "t", "file": "A.java", "line": 5, "method": "mb",
                                "title": "b", "level": "C1"}]
    assert keep.rule_ids == ["Ra", "Rb"] and keep.sources == ["l2:a", "l2:b"]
    assert merge_same_cause(issues, {}) == 0


def test_merge_across_topics():
    """不同主题、同一文件、行号相差不超过 3 的有效问题合并，保留等级高的；同主题、拦截的、离得远的不合并。"""
    def issue(fp, topic, level, line, verdict="valid", file="A.java"):
        return Issue(fingerprint=fp, topic=topic, category="c", file=file, line=line, title=fp,
                     rule_ids=[f"R{fp}"], sources=["l2:llm"], verdict=verdict, level=level)

    issues = [issue("a", "concurrency", "C3", 10), issue("b", "database", "C2", 12),
              issue("c", "database", "C1", 30), issue("d", "concurrency", "C2", 11, verdict="invalid"),
              issue("e", "concurrency", "C3", 13, file="B.java"), issue("f", "database", "C3", 9)]
    assert merge_across_topics(issues) == 1
    assert sorted(i.fingerprint for i in issues) == ["b", "c", "d", "e", "f"]   # a 并入了等级更高的 b
    keep = next(i for i in issues if i.fingerprint == "b")
    assert [(d["fingerprint"], d["topic"]) for d in keep.duplicates] == [("a", "concurrency")]
    assert keep.rule_ids == ["Ra", "Rb"] and merge_across_topics(issues) == 0


def test_progress_counter():
    seen = []
    ctx = Context(task=None, config=None, settings=None, work_root=None, pool=None,
                  progress=lambda stage, done, total, note="": seen.append((stage, done, total)))
    tick = ctx.counter("l2", 5)
    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(lambda n: tick(n * 2), range(5))) == [0, 2, 4, 6, 8]
    assert seen[0] == ("l2", 0, 5) and sorted(seen)[-1] == ("l2", 5, 5) and len(seen) == 6


def test_rates():
    def issue(sources, group, decision=None):
        return {"sources": sources, "group": group, "review_decision": decision}

    issues = [
        issue(["l1:spotbugs"], "intercepted"), issue(["l1:pmd", "l2:llm"], "C1", "rejected"),
        issue(["l2:llm"], "C2"), issue(["l2:llm"], "intercepted"), issue(["l2:llm"], "C3"),
        issue(["l1:pmd"], "existing"),                                   # 存量不计
    ]
    r = rates(issues)
    assert (r["l1_found"], r["l1_intercepted"], r["l1_intercept"]) == (2, 1, 0.5)
    assert (r["l2_found"], r["l2_intercepted"], r["l2_intercept"]) == (4, 1, 0.25)
    assert (r["manual"], r["rejected"], r["valid"]) == (2, 1, 0.5)     # 只看 C1、C2；未判断的算有效
    assert rates([])["valid"] is None


JAVA_BIG = """package a;
import java.util.*;

public class Big {
    private final Map<String, Integer> m = new HashMap<>();
    private int count;

    public void a() {
        m.put("a", 1);
    }

    public void b() {
        count++;
    }

    public void c() {
        m.remove("a");
    }
}
"""


def test_method_groups_keep_skeleton():
    java = for_file("a/Big.java")
    assert java.units(JAVA_BIG) == [(8, 10), (12, 14), (16, 18)]
    groups = method_groups(JAVA_BIG, java, 8)                 # 骨架 4 行 + 每片一个方法
    assert len(groups) == 3
    first = numbered_lines(JAVA_BIG.splitlines(), groups[0])
    assert "    5 |" in first and "    9 |" in first and "   13 |" not in first and "⋮" in first
    assert method_groups(JAVA_BIG, java, 1000) == []          # 一片放得下：不拆


def test_merged_slices_and_finding_file():
    rules = type("R", (), {"topic": type("T", (), {"name": "t"})(), "l2": []})()
    java = for_file("a/A.java")
    files = [(f"d/{n}.java", java, "class X {}\n" * size, rules) for n, size in (("A", 5), ("B", 5), ("C", 30))]
    slices = list(SliceStage._merged(files, "merge", 12))
    assert [s.files for s in slices] == [["d/A.java", "d/B.java"], []]
    assert "===== 文件：d/B.java =====" in slices[0].code and slices[1].file == "d/C.java"
    piece = slices[0]
    assert finding_file({"file": "d/B.java"}, piece) == "d/B.java"
    assert finding_file({"file": "B.java"}, piece) == "d/B.java" and finding_file({}, piece) == "d/A.java"
    assert finding_file({"file": "x"}, Slice("d/C.java", "java", "t", "", [])) == "d/C.java"
    topic = type("T", (), {"attrs": {}})()
    assert '"file"' in output_format(topic, multi_file=True) and '"file"' not in output_format(topic)


def test_estimate_slices_and_history():
    lines = {"a/A.java": 3000, "a/B.java": 100, "a/C.java": 200, "b/D.java": 50}
    assert slice_count(lines, Slicing()) == 4
    assert slice_count(lines, Slicing(strategy="split")) == 2 + 3                      # A 拆成 2 片
    assert slice_count(lines, Slicing(strategy="methods", max_lines=1000)) == 3 + 3
    assert slice_count(lines, Slicing(strategy="merge", max_lines=500)) == 1 + 1 + 1   # A 单独；B+C；D
    history = [History(10000, {"prepare": 20, "l1": 30}, {"l2": {"calls": 10, "duration": 2150},
                                                          "l3": {"calls": 5, "duration": 1000}}, 40)]
    r = estimate(lines, Slicing(), run_l1=True, l2=[(lines, 1)], l3_batch=8, capacity={"l2": 2, "l3": 1},
                 history=history)
    by = {s["stage"]: s["seconds"] for s in r["stages"]}
    assert r["lines"] == 3350 and r["slices"] == 4 and "1 次" in r["basis"]
    assert by["prepare"] == 20 and by["l1"] == round(3350 * 0.003)
    assert by["l2"] == round((4 * 15 + 3350 * 0.2) / 2)                               # (2150 - 150) / 10000 = 0.2
    assert by["l3"] == round(2 * 200)                                                 # 13.4 个问题，每次 8 个 → 2 次
    r = estimate(lines, Slicing(), run_l1=False, l2=[], capacity={}, history=[])
    assert {s["stage"] for s in r["stages"]} == {"prepare", "dedup", "l3"} and "默认" in r["basis"]


def test_rule_import_parse_repair_merge():
    body = {"l2_rules": [{"id": "A", "name": "a", "description": "d"}], "l1_rules": [], "level_rules": []}
    text = """
- id: A
  name: a
  description: 新描述
- id: B
  name: b
  description: d2
- id: X
  tool: semgrep
  ref: "rules: []"
- id: LV
  level: C1
  keywords: [deadlock]
"""
    res = rule_io.import_rules(text, body)
    assert not res["errors"] and not res["repaired"]
    assert res["diff"]["l2_rules"] == {"added": ["B"], "updated": ["A"], "unchanged": []}
    assert [r["id"] for r in res["rules"]["l1_rules"]] == ["X"] and res["rules"]["level_rules"][0]["level"] == "C1"
    merged = rule_io.merge(body, res["rules"])
    assert [r["id"] for r in merged["l2_rules"]] == ["A", "B"] and merged["l2_rules"][0]["description"] == "新描述"

    # 格式不对：交给模型改写；没有模型时只报错
    bad = '{"l2_rules": [{"id": "C", "title": "缺 name 和 description"}]}'
    assert rule_io.import_rules(bad, body)["errors"] and not rule_io.import_rules(bad, body)["rules"]["l2_rules"]
    prompts = []

    def repair(prompt):
        prompts.append(prompt)
        return '好的：{"l2_rules": [{"id": "C", "name": "c", "description": "缺 name 和 description"}]}'

    res = rule_io.import_rules(bad, body, repair)
    assert res["repaired"] and not res["errors"] and res["rules"]["l2_rules"][0]["name"] == "c"
    assert "缺 name" in prompts[0] and "l2_rules" in prompts[0]
    res = rule_io.import_rules("not: [valid", body, lambda p: "还是不行")
    assert res["errors"] and not res["repaired"]


def test_compare_dimensions():
    def issue(fp, group, decision=None):
        return {"fingerprint": fp, "group": group, "sources": ["l2:llm"], "review_decision": decision}

    a1 = TaskResult([issue("x", "C1", "confirmed"), issue("y", "intercepted")], {"x", "y"}, "b1", 1000, 600, 4)
    a2 = TaskResult([issue("x", "C1", "confirmed"), issue("z", "C2", "rejected")], {"x", "z"}, "b1", 1000, 600, 4)
    b = TaskResult([issue("x", "C3")], {"x"}, None, 2000, 60, 1)
    result = {g["label"]: g for g in compare({"整文件": [a1, a2], "按方法组": [b]})}
    a = result["整文件"]
    assert a["tasks"] == 2 and a["batches"] == 1
    assert a["l2_stability"] == 1 / 3 and a["issue_stability"] == 1 / 2
    assert a["false_positive"] == 1 / 2 and a["reviewed"] == 2 and a["intercept"] == 1 / 3
    assert a["per_kline"] == 3 / 2000 * 1000 and a["minutes_per_kline"] == 20 / 2000 * 1000 and a["l2_calls"] == 4
    assert result["按方法组"]["l2_stability"] is None and result["按方法组"]["false_positive"] is None


def test_estimate_l2_passes_and_rule_batches():
    lines = {"a/A.java": 100, "a/B.java": 100}
    common = dict(run_l1=False, capacity={"l2": 1}, history=[])

    def l2(passes, batches):
        result = estimate(lines, Slicing(), l2=[(lines, batches)], l2_passes=passes, **common)
        return result["l2_calls"], next(s for s in result["stages"] if s["stage"] == "l2")

    (calls, one), (_, two) = l2(1, 1), l2(2, 1)
    assert calls == 2 and abs(two["seconds"] - 2 * one["seconds"]) <= 1 and "× 扫 2 次 = 4 次调用" in two["note"]
    calls, batched = l2(2, 2)
    assert calls == 8 and "2 片 × 2 批规则" in batched["note"] and abs(batched["seconds"] - 2 * two["seconds"]) <= 1


def test_l2_groups_follow_slicing_rules():
    """和执行时一样：按语言、预筛关键字挑文件；按规则模式每次最多带 20 条规则，25 条要分 2 批。"""
    topic = Topic(name="t", title="T", prefilter={"java": ["synchronized"]}, prompts={"l2_scan": "x"},
                  l2_rules=[{"id": f"R{i}", "name": "r", "description": "d"} for i in range(25)])
    rules = [ResolvedRules(topic, [], topic.l2_rules)]
    texts = {"A.java": "synchronized\nx\n", "B.java": "plain", "C.py": "synchronized", "D.java": " "}
    assert l2_groups(texts, rules, {"t": "rules"}) == [({"A.java": 2}, 2)]
    assert l2_groups(texts, rules, {"t": "free"}) == [({"A.java": 2}, 1)]
    assert l2_groups(texts, [ResolvedRules(topic, [], [])], {"t": "rules"}) == []
    assert describe_calls(369, 738, 2) == "369 片 × 2 批规则（每批最多 20 条） × 扫 2 次 = 1476 次调用"
    assert describe_calls(10, 10, 1) == "10 次调用" and describe_calls(10, 10, 2) == "10 片 × 扫 2 次 = 20 次调用"


def test_estimate_l3_batch():
    def note(batch):
        r = estimate({"A.java": 10000}, Slicing(), run_l1=True, l2=[], l3_batch=batch, capacity={}, history=[])
        return next(s["note"] for s in r["stages"] if s["stage"] == "l3")

    assert "40 个问题、10 次会话" in note(4) and "40 个问题、40 次会话" in note(1)
