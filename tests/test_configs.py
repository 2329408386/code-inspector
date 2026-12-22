from app.domain.config import Snapshot


def test_revision_history_and_tombstone(runtime):
    configs = runtime.configs
    base = configs.revision()
    r1 = configs.save("repo", "backend", {"url": "u1"}, "a")
    r2 = configs.save("repo", "backend", {"url": "u2"}, "b")
    assert r2 > r1 > base
    assert configs.get("repo", "backend")["body"]["url"] == "u2"
    assert configs.get("repo", "backend", r1)["body"]["url"] == "u1"

    r3 = configs.delete("repo", "backend", "a")
    assert configs.get("repo", "backend") is None
    assert configs.get("repo", "backend", r2)["body"]["url"] == "u2"
    assert [d["name"] for d in configs.list("repo")] == []
    assert [d["name"] for d in configs.list("repo", r2)] == ["backend"]
    assert [h["revision"] for h in configs.history("repo", "backend")] == [r3, r2, r1]
    assert configs.known("repo", "backend")


def _snapshot() -> Snapshot:
    topic = {
        "title": "t", "prompts": {"l2_scan": "x"},
        "l1_rules": [{"id": "A", "tool": "semgrep", "ref": "r"}, {"id": "B", "tool": "semgrep", "ref": "r", "enabled": False}],
        "l2_rules": [{"id": "X", "name": "x", "description": "d"}, {"id": "Y", "name": "y", "description": "d"}],
    }
    return Snapshot(1, {
        "topic": {"t": topic},
        "ruleset": {"all": {"topic": "t"}, "only-y": {"topic": "t", "l2": ["Y"], "l1": ["none"]}},
        "binding": {
            "root": {"repo": "r", "path": "", "rulesets": ["all"]},
            "order": {"repo": "r", "path": "order/", "rulesets": ["only-y"]},
        },
    })


def test_resolve_longest_prefix_wins():
    snap = _snapshot()
    [root] = snap.resolve("r", "pay/A.java")
    assert [r.id for r in root.l1] == ["A"]            # 停用的 B 不出现
    assert [r.id for r in root.l2] == ["X", "Y"]

    [order] = snap.resolve("r", "order/sub/B.java")
    assert order.l1 == [] and [r.id for r in order.l2] == ["Y"]

    assert snap.resolve("other", "a.java") == []
    [override] = snap.resolve("r", "order/B.java", ["all"])
    assert [r.id for r in override.l2] == ["X", "Y"]
