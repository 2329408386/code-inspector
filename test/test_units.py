"""单元测试：范围、切片、去重、输出解析、指标与 L4 建议、模型路由池、路径还原。"""
import json

import pytest

from src.engine.dedup import merge
from src.engine.evaluation import Round, analyze, consistency, funnel, l3_accuracy, rates, rule_stats
from src.engine.l3_judge import merge_same_cause, parse_verdicts
from src.engine.prepare import in_scope
from src.engine.tools import PathResolver, SarifResult, describe_spotbugs, parse_sarif
from src.model.config import ModelRoute
from src.model.task import Candidate, Issue
from src.util import lang, llm
from src.engine.slicing import numbered
from src.util.lang import JavaLanguage, for_file, parse
from src.util.llm import ModelPool, ModelUnavailable, extract_json


def test_scope():
    assert in_scope("order/A.java", [], [])
    assert in_scope("order/A.java", ["order/"], [])
    assert not in_scope("orders/A.java", ["order"], [])
    assert not in_scope("order/test/A.java", ["order"], ["**/test/**"])
    assert not in_scope("docs/A.java", [], ["docs"])


def test_enclosing_method():
    text = (
        "public class A {\n"
        "    private int n;\n"
        "    public synchronized void inc(int x) {\n"
        "        if (x > 0) {\n"
        "            n++;\n"
        "        }\n"
        "    }\n"
        "    public A() {\n"
        "        n = 0;\n"
        "    }\n"
        "}\n"
    )
    java = for_file("a/A.java")
    assert java.enclosing_method(text, 5) == "A.inc"
    assert java.enclosing_method(text, 9) == "A.A"
    assert java.enclosing_method(text, 2) == ""
    assert for_file("a.py") is None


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


def test_extract_json():
    assert extract_json('好的\n```json\n{"findings": [{"line": 1}]}\n```') == {"findings": [{"line": 1}]}
    assert extract_json('x {bad} {"a": 1}') == {"a": 1}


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
        {"fingerprint": "1", "rule_ids": ["R1", "R2"], "review_decision": "confirmed", "verdict": "valid", "group": "C2"},
        {"fingerprint": "2", "rule_ids": ["R1"], "review_decision": "rejected", "verdict": "valid", "group": "C2"},
        {"fingerprint": "3", "rule_ids": ["R1"], "review_decision": None, "verdict": None, "group": "C4"},
    ]
    stats = {s["rule_id"]: s for s in rule_stats(issues)}
    assert stats["R1"]["hits"] == 3 and stats["R1"]["precision"] == 0.5 and stats["R2"]["precision"] == 1.0
    assert l3_accuracy(issues) == 0.5


SOURCE = """package a;
import java.util.*;

/** 注释里的 { 不影响 */
@Service
public class A {
    private final Map<String, String> m = new HashMap<>();
    private final Runnable r = new Runnable() {
        public void run() { System.out.println("}"); }
    };
    static { init(); }
    @Override
    public synchronized void put(String k, String v) throws Exception {
        if (!m.containsKey(k)) {
            m.put(k, v);
        }
        new Thread(() -> { m.clear(); }).start();
    }
    public A() { }
    static class Inner {
        void go() { }
    }
}
"""


def test_java_structure():
    [a] = parse(SOURCE)
    assert (a.name, a.start, a.end) == ("A", 5, 23)
    methods = {m.name: (m.start, m.end) for m in a.children if m.kind == "method"}
    assert methods == {"put": (12, 18), "A": (19, 19)}
    java = JavaLanguage()
    assert java.enclosing_method(SOURCE, 17) == "A.put"
    assert java.enclosing_method(SOURCE, 9) == ""          # 字段初始化里的匿名类不算方法
    assert java.enclosing_method(SOURCE, 21) == "Inner.go"
    assert java.declared_types(SOURCE) == {"A", "Inner"}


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


def test_pool_failover_and_cooldown(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(llm, "_clock", lambda: now[0])
    pool = ModelPool()
    a = ModelRoute(name="a", engine="chat", model="m1", base_url="http://env/v1/", use_for=["l2"])
    b = ModelRoute(name="b", engine="chat", model="m2", base_url="http://b/v1", use_for=["l2"])
    calls = []

    def fn(route, gateway):
        calls.append((route.name, gateway.base_url))
        if route.name == "a":
            raise ModelUnavailable("down")
        return "ok"

    assert pool.call([a, b], fn) == (b, "ok")
    assert calls == [("a", "http://env/v1"), ("b", "http://b/v1")]
    pool.call([a, b], fn)                    # a 连续失败两次 → 冷却
    calls.clear()
    pool.call([a, b], fn)
    assert calls == [("b", "http://b/v1")]   # 冷却期间先试 b
    assert not pool.health()["a/key-1"]["available"]
    now[0] += llm.COOLDOWN_SECONDS + 1
    calls.clear()
    pool.call([a, b], fn)
    assert calls[0][0] == "a"                # 冷却结束后重新优先尝试 a
    with pytest.raises(ModelUnavailable):
        pool.call([a], fn)
    # codex 未配置网关时使用本机配置
    assert not pool.gateway(ModelRoute(name="c", engine="codex")).configured


def test_path_resolver(tmp_path):
    resolve = PathResolver(tmp_path, ["mod/src/main/java/com/x/A.java", "B.java", "x/B.java"])
    assert resolve("com/x/A.java") == "mod/src/main/java/com/x/A.java"
    assert resolve(str(tmp_path / "mod/src/main/java/com/x/A.java")) == "mod/src/main/java/com/x/A.java"
    assert resolve("file://" + str(tmp_path / "B.java")) == "B.java"
    assert resolve("B.java") == "B.java"
    assert resolve("y/B.java") is None


def test_pool_overflow_by_priority():
    """优先用排前面的模型，并发满了分给下一个。"""
    pool = ModelPool()
    a = ModelRoute(name="a", keys=[{"name": "k", "concurrency": 1}])
    b = ModelRoute(name="b", priority=2, keys=[{"name": "k", "concurrency": 1}])
    assert pool.call([a, b], lambda r, g: r.name) == (a, "a")
    held = pool._acquire([(a, a.keys[0])])             # a 的并发占满
    assert pool.call([a, b], lambda r, g: r.name) == (b, "b")
    pool._release(held)
    assert pool.call([a, b], lambda r, g: r.name) == (a, "a")


def test_pool_spreads_over_keys_and_waits():
    """同一优先级内按空闲并发最多的 key 分配；全部占满时等待任意一个空出来。"""
    import threading

    pool = ModelPool()
    a = ModelRoute(name="a", keys=[{"name": "k1", "api_key": "s1", "concurrency": 2},
                                   {"name": "k2", "api_key": "s2", "concurrency": 2},
                                   {"name": "off", "concurrency": 5, "enabled": False}])
    b = ModelRoute(name="b", keys=[{"name": "k1", "concurrency": 1}])            # 同级的另一个模型
    assert (a.capacity, len(a.active_keys)) == (4, 2)
    slots = [(r, k) for r in (a, b) for k in r.active_keys]
    taken = [pool._acquire(slots) for _ in range(5)]
    assert [f"{r.name}/{k.name}" for r, k in taken] == ["a/k1", "a/k2", "b/k1", "a/k1", "a/k2"]
    got = []
    waiter = threading.Thread(target=lambda: got.append(pool.call([a, b], lambda r, g: g.slot)))
    waiter.start()
    waiter.join(0.3)
    assert waiter.is_alive()                          # 全满，排队
    pool._release(taken[1])                           # a/k2 空出一个
    waiter.join(2)
    assert got == [(a, "a/k2")]
    assert ModelPool.gateway(a, a.keys[1]).api_key == "s2"


def test_model_route_keys():
    old = ModelRoute.model_validate({"name": "m", "api_key": "sk", "concurrency": 3})     # 旧格式
    assert [(k.name, k.api_key, k.concurrency) for k in old.keys] == [("key-1", "sk", 3)]
    assert ModelRoute(name="d").capacity == 2                                            # 默认一个 key，并发 2
    with pytest.raises(ValueError):
        ModelRoute(name="x", keys=[{"name": "k"}, {"name": "k"}])                        # 名称重复
    with pytest.raises(ValueError):
        ModelRoute(name="x", keys=[{"name": "k", "enabled": False}])                     # 至少启用一个


def test_pool_gateway():
    gw = ModelPool.gateway(ModelRoute(name="b", engine="codex", base_url="http://b/v1/", keys=[{"name": "k", "api_key": "kb"}]))
    assert (gw.base_url, gw.api_key, gw.slot) == ("http://b/v1", "kb", "b/k") and gw.configured
    with pytest.raises(ValueError):
        ModelRoute(name="c", engine="chat", model="m")             # chat 必须有地址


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
    assert s["merged"] == {"issues": 6, "new": 5, "existing": 1, "both": 1}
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
    item = SarifResult("IS2_INCONSISTENT_SYNC", "A.java", 1, "Inconsistent synchronization",
                       ["org.x.SoftReferenceObjectPool.createCount", "80"], member="org.x.SoftReferenceObjectPool.createCount")
    assert describe_spotbugs(item) == ("字段 createCount 的访问约 80% 在锁内，其余未加锁，可能读到不一致的值。", "createCount")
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


def test_level_rules():
    from src.engine.l3_judge import apply_level_rules
    from src.model.topic import LevelRule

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
    assert [(i.level, i.level_rule) for i in issues] == [("C1", "LV-JOB-LOCK"), ("C2", "LV-WAIT"), (None, ""), ("C3", "")]


def test_merge_same_cause():
    def issue(fp, verdict, level=None, line=1):
        return Issue(fingerprint=fp, topic="t", category="c", file="A.java", line=line, method=f"m{fp}", title=fp,
                     rule_ids=[f"R{fp}"], sources=[f"l2:{fp}"], verdict=verdict, level=level)

    issues = [issue("b", "valid", "C1", 5), issue("a", "valid", "C3", line=9), issue("c", "invalid")]
    assert merge_same_cause(issues, {"b": "a"}) == 1
    assert [i.fingerprint for i in issues] == ["a", "c"]                   # 保留指纹最小的
    keep = issues[0]
    assert (keep.verdict, keep.level) == ("valid", "C1")                     # 结论取最严重的
    assert keep.duplicates == [{"fingerprint": "b", "file": "A.java", "line": 5, "method": "mb", "title": "b"}]
    assert keep.rule_ids == ["Ra", "Rb"] and keep.sources == ["l2:a", "l2:b"]
    assert merge_same_cause(issues, {}) == 0


def test_progress_counter():
    from concurrent.futures import ThreadPoolExecutor
    from src.engine.context import Context

    seen = []
    ctx = Context(task=None, config=None, settings=None, work_root=None, pool=None,
                  progress=lambda stage, done, total: seen.append((stage, done, total)))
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
    from src.engine.slicing import method_groups, numbered_lines

    java = for_file("a/Big.java")
    assert java.units(JAVA_BIG) == [(8, 10), (12, 14), (16, 18)]
    groups = method_groups(JAVA_BIG, java, 8)                 # 骨架 4 行 + 每片一个方法
    assert len(groups) == 3
    first = numbered_lines(JAVA_BIG.splitlines(), groups[0])
    assert "    5 |" in first and "    9 |" in first and "   13 |" not in first and "⋮" in first
    assert method_groups(JAVA_BIG, java, 1000) == []          # 一片放得下：不拆


def test_merged_slices_and_finding_file():
    from src.engine.context import Slice
    from src.engine.l2_scan import finding_file, output_format
    from src.engine.slicing import SliceStage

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
    from src.engine.estimate import History, estimate, slice_count
    from src.model.task import Slicing

    lines = {"a/A.java": 3000, "a/B.java": 100, "a/C.java": 200, "b/D.java": 50}
    assert slice_count(lines, Slicing()) == 4
    assert slice_count(lines, Slicing(strategy="split")) == 2 + 3                      # A 拆成 2 片
    assert slice_count(lines, Slicing(strategy="methods", max_lines=1000)) == 3 + 3
    assert slice_count(lines, Slicing(strategy="merge", max_lines=500)) == 1 + 1 + 1   # A 单独；B+C；D
    sizes = {path: n * 40 for path, n in lines.items()}
    history = [History(10000, 400000, {"prepare": 20, "l1": 30}, {"l2": {"calls": 10, "duration": 2150},
                                                                   "l3": {"calls": 5, "duration": 1000}}, 40)]
    r = estimate(sizes, Slicing(), run_l1=True, run_l2=True, l2_topics=1, l3_batch=8,
                 capacity={"l2": 2, "l3": 1}, history=history)
    by = {s["stage"]: s["seconds"] for s in r["stages"]}
    assert r["lines"] == 3350 and r["slices"] == 4 and "1 次" in r["basis"]
    assert by["prepare"] == 20 and by["l1"] == round(3350 * 0.003)
    assert by["l2"] == round((4 * 15 + 3350 * 0.2) / 2)                               # (2150 - 150) / 10000 = 0.2
    assert by["l3"] == round(2 * 200)                                                 # 13.4 个问题，每次 8 个 → 2 次
    r = estimate(sizes, Slicing(), run_l1=False, run_l2=False, l2_topics=1, capacity={}, history=[])
    assert {s["stage"] for s in r["stages"]} == {"prepare", "dedup", "l3"} and "默认" in r["basis"]


def test_rule_import_parse_repair_merge():
    from src.engine import rule_io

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


def test_candidate_groups_and_export_rows():
    from src.api.tasks import candidate_groups, export_rows

    issues = [
        {"fingerprint": "f1", "title": "t1", "file": "A.java", "line": 3, "group": "C1", "rule_ids": ["R1"], "sources": ["l1:pmd", "l2:llm"],
         "duplicates": [{"fingerprint": "f3"}], "review_decision": "confirmed", "review_comment": "确实会触发"},
        {"fingerprint": "f2", "title": "t2", "file": "B.java", "line": 9, "group": "intercepted", "rule_ids": ["R2"], "sources": ["l2:llm"],
         "duplicates": []},
    ]
    candidates = [{"id": 1, "fingerprint": "f1"}, {"id": 2, "fingerprint": "f1"}, {"id": 3, "fingerprint": "f3"},
                  {"id": 4, "fingerprint": "f2"}, {"id": 5, "fingerprint": "gone"}]
    groups = {g["fingerprint"]: g for g in candidate_groups(candidates, issues)}
    assert groups["f1"]["candidates"] == [1, 2, 3] and groups["f1"]["same_cause"] == ["f3"]
    assert groups["f2"]["candidates"] == [4]
    rows = export_rows(issues, ["C1", "intercepted"], "all")
    assert [r["level"] for r in rows] == ["C1", "L3 拦截"] and rows[0]["review_decision"] == "确认"
    assert rows[0]["sources"] == "l1:pmd, l2:llm" and rows[0]["review_comment"] == "确实会触发"
    assert [r["fingerprint"] for r in export_rows(issues, ["C1", "intercepted"], "reviewed")] == ["f1"]
    assert export_rows(issues, ["C1"], "rejected") == []


def test_compare_dimensions():
    from src.engine.evaluation import TaskResult, compare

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


def test_agent_reasoning_effort_options():
    """推理强度为空时不传（DeepSeek 等不接受 medium）；codex 没有 max 档，按 xhigh 传。"""
    import json as _json
    from pathlib import Path as _Path

    from src.util.agent import codex_command, opencode_command

    gateway = llm.Gateway(base_url="http://gw/v1", api_key="k")

    def opencode_options(effort):
        route = ModelRoute(name="o", engine="opencode", model="dpsk", reasoning_effort=effort)
        config = _json.loads(opencode_command(route, gateway, "t")[1]["OPENCODE_CONFIG_CONTENT"])
        return config["provider"]["inspector-gateway"]["models"]["dpsk"]["options"]

    assert opencode_options("") == {} and opencode_options("max") == {"reasoningEffort": "max"}

    def codex_effort(effort):
        route = ModelRoute(name="c", engine="codex", model="m", reasoning_effort=effort)
        command = codex_command(route, gateway, _Path("/w"), _Path("/o"))[0]
        return [c for c in command if c.startswith("model_reasoning_effort=")]

    assert codex_effort("") == [] and codex_effort("max") == ["model_reasoning_effort=xhigh"]
    assert codex_effort("low") == ["model_reasoning_effort=low"]


def test_pool_activity():
    pool = ModelPool()
    route = ModelRoute(name="m", use_for=["l2"], engine="chat", model="x", base_url="http://g/v1", keys=[{"name": "k", "concurrency": 2}])
    pool.attach("t1", [route])
    pool.attach("t2", [route])
    inside = {}

    def fn(r, gateway):
        inside.update(pool.activity())
        return "ok"

    pool.call([route], fn)
    assert inside["m"] == {"tasks": ["t1", "t2"], "calls": 1}
    pool.detach("t1")
    assert pool.activity()["m"] == {"tasks": ["t2"], "calls": 0}
    assert ModelRoute(name="d").reasoning_effort == "high"


def test_estimate_l2_passes():
    from src.engine.estimate import estimate
    from src.model.task import Slicing

    sizes = {"a/A.java": 3800, "a/B.java": 3800}
    one = estimate(sizes, Slicing(), run_l1=False, run_l2=True, l2_topics=1, l2_passes=1, capacity={"l2": 1}, history=[])
    two = estimate(sizes, Slicing(), run_l1=False, run_l2=True, l2_topics=1, l2_passes=2, capacity={"l2": 1}, history=[])
    l2 = lambda r: next(s for s in r["stages"] if s["stage"] == "l2")
    assert abs(l2(two)["seconds"] - 2 * l2(one)["seconds"]) <= 1 and "× 2 次 = 4 次调用" in l2(two)["note"]


def _fake_codex(tmp_path, monkeypatch, body):
    script = tmp_path / "bin" / "codex"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\ncat >/dev/null\n" + body)
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{script.parent}:/usr/bin:/bin")


@pytest.mark.parametrize("worked", [True, False])
def test_agent_timeout_reports_progress(tmp_path, monkeypatch, worked):
    """执行过命令后超时是 ModelTimeout 并带上命令；没执行过命令是普通失败，带上重连提示。"""
    from src.util import agent

    command = ('echo \'{"type":"item.completed","item":{"type":"command_execution","command":"rg -n FOO"}}\'\n'
               if worked else 'echo \'{"type":"error","message":"Reconnecting... 1/5"}\'\n')
    _fake_codex(tmp_path, monkeypatch, command + "sleep 30\n")
    with pytest.raises(ModelUnavailable) as err:
        agent.run(ModelRoute(name="c"), llm.Gateway(), tmp_path, "p", tmp_path / "log" / "x", timeout=1)
    assert isinstance(err.value, llm.ModelTimeout) is worked
    assert ("已执行 1 条命令" in str(err.value) and "rg -n FOO" in str(err.value)) if worked else \
        "Reconnecting" in str(err.value)


def test_opencode_command_event():
    from src.util.agent import opencode_command_run

    event = {"type": "tool_use", "part": {"tool": "bash", "state": {"status": "completed", "input": {"command": "ls"}}}}
    assert opencode_command_run(event) == 'bash {"command": "ls"}'
    assert opencode_command_run({"type": "text", "part": {"text": "x"}}) is None


def test_pool_timeout_keeps_key_healthy():
    pool, calls = ModelPool(), []
    route = ModelRoute(name="m", keys=[{"name": "a"}, {"name": "b"}])

    def fn(r, gateway):
        calls.append(gateway.slot)
        raise llm.ModelTimeout("太大")

    for _ in range(3):
        with pytest.raises(llm.ModelTimeout):
            pool.call([route], fn)
    assert len(calls) == 3 and pool.health() == {}      # 不换 key、不冷却


def test_estimate_l3_batch():
    from src.engine.estimate import estimate
    from src.model.task import Slicing

    def note(batch):
        r = estimate({"A.java": 380000}, Slicing(), run_l1=True, run_l2=False, l2_topics=0, l3_batch=batch,
                     capacity={}, history=[])
        return next(s["note"] for s in r["stages"] if s["stage"] == "l3")

    assert "40 个问题、10 次会话" in note(4) and "40 个问题、40 次会话" in note(1)


@pytest.fixture
def chat_server():
    """本机假网关：按 path 返回预设的响应体，记录收到的请求。"""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    replies, requests = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            status, kind, body = replies[self.path.split("/")[1]]
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield lambda name: llm.Gateway(f"http://127.0.0.1:{server.server_port}/{name}"), replies, requests
    server.shutdown()


def test_chat_stream(chat_server):
    gateway, replies, requests = chat_server
    sse = "text/event-stream"
    chunk = lambda **d: f"data: {json.dumps(d)}\n\n"  # noqa: E731
    replies["ok"] = (200, sse, chunk(choices=[{"delta": {"role": "assistant"}}]) + chunk(choices=[{"delta": {"content": "你"}}])
                     + chunk(choices=[{"delta": {"content": "好"}}]) + chunk(choices=[], usage={"prompt_tokens": 7, "completion_tokens": 2})
                     + "data: [DONE]\n\n")
    replies["json"] = (200, "application/json", json.dumps({"choices": [{"message": {"content": "ok"}}],
                                                            "usage": {"prompt_tokens": 1, "completion_tokens": 1}}))
    replies["event"] = (200, sse, "event: error\ndata: litellm.BadRequestError: reasoning_effort must be low\n\n")
    replies["bad"] = (400, "application/json", '{"error": {"message": "model not found"}}')

    assert llm.complete(gateway("ok"), "m", "sys", "hi", 30) == llm.Reply("你好", 7, 2)
    assert requests[0]["stream"] is True and requests[0]["messages"][0] == {"role": "system", "content": "sys"}
    assert llm.complete(gateway("json"), "m", "", "hi", 30).text == "ok"           # 网关不支持流式也能用
    for name, text in (("event", "reasoning_effort must be low"), ("bad", "HTTP 400")):
        with pytest.raises(ModelUnavailable, match=text):
            llm.complete(gateway(name), "m", "", "hi", 30)


def test_agent_bin_dirs(tmp_path):
    from src.util.settings import agent_bin_dirs

    for version in ("v9.11.2", "v20.3.0", "v18.19.1"):
        (tmp_path / ".nvm" / "versions" / "node" / version / "bin").mkdir(parents=True)
    dirs = [str(p.relative_to(tmp_path)) for p in agent_bin_dirs(tmp_path)]
    assert dirs[:3] == [".opencode/bin", ".local/bin", ".npm-global/bin"]
    assert [d.split("/")[3] for d in dirs[3:]] == ["v20.3.0", "v18.19.1", "v9.11.2"]      # 新版本的 Node 优先
