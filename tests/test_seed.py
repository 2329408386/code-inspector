from app.seed import seed_topics


def test_builtin_topic_imported_once(runtime, settings):
    topic = runtime.configs.get("topic", "concurrency")
    assert topic is not None
    body = topic["body"]
    tools = {r["tool"] for r in body["l1_rules"]}
    assert {"spotbugs", "infer", "pmd", "semgrep"} <= tools
    assert body["l2_rules"] and "l2_scan" in body["prompts"]
    assert runtime.configs.get("ruleset", "concurrency-default")["body"]["topic"] == "concurrency"

    # 删除后重启不会被重新导入
    runtime.configs.delete("topic", "concurrency", "admin")
    assert seed_topics(runtime.configs, settings.topics_dir) == []
    assert runtime.configs.get("topic", "concurrency") is None


def test_snapshot_parses_builtin(runtime):
    snap = runtime.configs.snapshot()
    topic = snap.topics["concurrency"]
    l1_categories = {r.cat for r in topic.l1_rules}
    # L2 规则类别都能和 L1 对上，去重时才能合并
    assert {r.cat for r in topic.l2_rules} <= l1_categories | {"check-then-act", "shared-mutable-state"}
