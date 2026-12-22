from app.domain.finding import Candidate
from app.evaluation.metrics import consistency, l3_accuracy, rule_effectiveness
from app.languages import for_file
from app.llm.output import extract_json
from app.pipeline.dedup import merge
from app.pipeline.prepare import in_scope
from app.tools.sarif import parse_sarif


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
    slicer = for_file("a/A.java")
    assert slicer.enclosing_method(text, 5) == "inc"
    assert slicer.enclosing_method(text, 9) == "A"
    assert slicer.enclosing_method(text, 2) == ""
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
    [r] = parse_sarif(doc, tmp_path)
    assert (r.rule, r.file, r.line) == ("a.b.rule", "src/A.java", 7)


def test_metrics():
    assert consistency([{"a", "b"}, {"a", "c"}]) == 1 / 3
    assert consistency([{"a"}]) is None
    issues = [
        {"fingerprint": "1", "rule_ids": ["R1", "R2"], "review_decision": "confirmed", "verdict": "valid"},
        {"fingerprint": "2", "rule_ids": ["R1"], "review_decision": "rejected", "verdict": "valid"},
        {"fingerprint": "3", "rule_ids": ["R1"], "review_decision": None, "verdict": None},
    ]
    stats = {s["rule_id"]: s for s in rule_effectiveness(issues)}
    assert stats["R1"]["hits"] == 3 and stats["R1"]["rate"] == 0.5 and stats["R2"]["rate"] == 1.0
    assert l3_accuracy(issues) == 0.5
