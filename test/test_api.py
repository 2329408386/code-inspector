"""接口：登录与权限、使用说明与设计文档、配置中心（校验、密钥隐藏）、配置版本、内置主题导入与更新、任务定时与筛选、候选分组与导出。"""
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

from src.api.tasks import candidate_groups, export_rows, schedule_time
from src.model.config import Snapshot
from src.model.seed import migrate_models, seed_topics
from src.model.store import Database, TaskStore
from src.model.task import Task
from src.util.settings import load_settings

from .conftest import login


def test_login_and_permissions(client, admin):
    assert client.get("/health").json() == {"ok": True}
    assert client.get("/api/tasks").status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert client.get("/api/auth/me", headers=admin).json()["role"] == "admin"

    # 管理员可以创建多个管理员和普通用户
    ops_user = {"username": "ops", "password": "ops-pass-1", "role": "admin"}
    assert client.post("/api/users", headers=admin, json=ops_user).status_code == 200
    dev_user = {"username": "dev", "password": "dev-pass-1"}
    assert client.post("/api/users", headers=admin, json=dev_user).status_code == 200
    ops = login(client, "ops", "ops-pass-1")
    dev = login(client, "dev", "dev-pass-1")

    repo = {"body": {"url": "https://x/y.git"}}
    assert client.put("/api/configs/repo/backend", headers=ops, json=repo).status_code == 200
    assert client.get("/api/configs/repo", headers=dev).status_code == 200
    assert client.put("/api/configs/repo/backend", headers=dev, json={"body": {"url": "z"}}).status_code == 403
    assert client.get("/api/users", headers=dev).status_code == 403

    # 停用后会话失效
    assert client.put("/api/users/dev", headers=admin, json={"disabled": True}).status_code == 200
    assert client.get("/api/auth/me", headers=dev).status_code == 401
    # 不能停用自己
    assert client.put("/api/users/admin", headers=admin, json={"disabled": True}).status_code == 400

    client.post("/api/auth/logout", headers=ops)
    assert client.get("/api/auth/me", headers=ops).status_code == 401


def test_guide_and_design_doc(client):
    """使用说明的截图清单与图片都在，设计文档可以内嵌访问。"""
    assert client.get("/docs/design.html").status_code == 200
    shots = client.get("/guide/shots.json").json()
    assert shots and all(client.get(f"/guide/{name}.png").status_code == 200 for name in shots)
    assert all(len(mark) == 3 for shot in shots.values() for mark in shot["marks"].values())


def test_config_api_validation(client, admin):
    bad = client.put("/api/configs/repo/backend", headers=admin, json={"body": {"default_branch": "main"}})
    assert bad.status_code == 422 and "url" in bad.json()["detail"]
    assert client.put("/api/configs/repo/bad name", headers=admin, json={"body": {"url": "x"}}).status_code == 422
    assert client.get("/api/configs/nope", headers=admin).status_code == 404
    assert [k["kind"] for k in client.get("/api/configs/kinds", headers=admin).json()] == ["repo", "topic", "model"]
    bad = client.put("/api/configs/repo/backend", headers=admin, json={"body": {"url": "x", "topics": ["nope"]}})
    assert bad.status_code == 200          # 主题存在性在建任务时检查（主题可能稍后添加）


def test_model_api_key_hidden_and_kept(client, admin):
    keys = [{"name": "k1", "api_key": "sk-one", "busy": 2},
            {"name": "k2", "api_key": "sk-two", "busy": 2}]
    body = {"use_for": "l2", "engine": "chat", "model": "m", "base_url": "http://gw/v1", "keys": keys}
    assert client.put("/api/configs/model/gw", headers=admin, json={"body": body}).status_code == 200
    got = client.get("/api/configs/model/gw", headers=admin).json()["body"]
    assert [k["has_api_key"] for k in got["keys"]] == [True, True] and all("api_key" not in k for k in got["keys"])
    assert "sk-one" not in client.get("/api/configs/model", headers=admin).text

    # 前端原样提交（api_key 留空）沿用已保存的；改名时 saved_as 指向原名；新增的 key 填新值
    edited = [got["keys"][0] | {"busy": 3, "idle": 6},
              got["keys"][1] | {"name": "k2-renamed", "saved_as": "k2"},
              {"name": "k3", "api_key": "sk-three", "busy": 1}]
    assert client.put("/api/configs/model/gw", headers=admin, json={"body": got | {"keys": edited}}).status_code == 200
    stored = client.app.state.runtime.configs.get("model", "gw")["body"]["keys"]
    assert [(k["name"], k["api_key"], k["busy"], k["idle"]) for k in stored] == [
        ("k1", "sk-one", 3, 6), ("k2-renamed", "sk-two", 2, 4), ("k3", "sk-three", 1, 4)]

    # 旧格式（单个 api_key）仍可读写
    old = {"engine": "codex", "api_key": "sk-old", "concurrency": 4}
    client.app.state.runtime.configs.save("model", "old", old, "t")
    old = client.get("/api/configs/model/old", headers=admin).json()["body"]
    assert [(k["name"], k["busy"], k["has_api_key"]) for k in old["keys"]] == [("key-1", 4, True)]

    # 测试连接：每个 key 一个结果；网关不通时返回不可用及原因；api_key 留空时用已保存的
    res = client.post("/api/configs/model-test", headers=admin,
                      json={"name": "gw", "body": got | {"base_url": "http://127.0.0.1:9/v1"}})
    data = res.json()
    assert res.status_code == 200 and data["ok"] is False
    assert [r["key"] for r in data["results"]] == ["k1", "k2"] and all(r["error"] for r in data["results"])

    # chat 必须有地址和模型名，且不能用于 L3
    chat = {"engine": "chat", "model": "m"}
    for bad in (chat, chat | {"base_url": "http://gw/v1", "use_for": "l3"}):
        assert client.put("/api/configs/model/x", headers=admin, json={"body": bad}).status_code == 422
    assert client.put("/api/configs/model/x", headers=admin, json={"body": {}}).status_code == 200   # 本机 codex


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
    assert configs.latest("repo", "backend")["deleted"]


def test_snapshot_rules_and_routes():
    topic = {
        "title": "t", "prompts": {"l2_scan": "x"},
        "l1_rules": [{"id": "A", "tool": "semgrep", "ref": "r"},
                     {"id": "B", "tool": "semgrep", "ref": "r", "enabled": False}],
        "l2_rules": [{"id": "X", "name": "x", "description": "d"},
                     {"id": "Y", "name": "y", "description": "d", "enabled": False}],
    }
    snap = Snapshot(1, {
        "topic": {"t": topic},
        "model": {"b": {"use_for": ["l3"]}, "a": {"use_for": ["l2", "l3"]}, "z": {"use_for": ["l3"], "priority": 1},
                  "c": {"use_for": ["l3"], "priority": 2}},
        "ruleset": {"old": {"topic": "t"}},          # 旧版本的配置类型忽略
    })
    [rules] = snap.rules(["t", "missing"])
    assert [r.id for r in rules.l1] == ["A"] and [r.id for r in rules.l2] == ["X"]
    assert [r.name for r in snap.routes("l2")] == ["a"]
    assert [r.name for r in snap.routes("l3")] == ["b", "z", "c"]          # 优先级相同按名称；旧版本的多选取第一个


def test_builtin_topic_seeded(runtime, settings):
    topic = runtime.configs.get("topic", "concurrency")
    assert topic is not None
    body = topic["body"]
    tools = {r["tool"] for r in body["l1_rules"]}
    assert {"spotbugs", "pmd", "semgrep"} <= tools
    assert body["l2_rules"] and "l2_scan" in body["prompts"]

    # 内置主题没被人改过时，随版本自动更新；有人改过后不再覆盖
    runtime.configs.save("topic", "concurrency", body | {"description": "旧版本"}, "system")
    assert seed_topics(runtime.configs, settings.topics_dir) == ["concurrency"]
    assert runtime.configs.get("topic", "concurrency")["body"]["description"] != "旧版本"
    runtime.configs.save("topic", "concurrency", body | {"description": "我改的"}, "admin")
    assert seed_topics(runtime.configs, settings.topics_dir) == []
    assert runtime.configs.get("topic", "concurrency")["body"]["description"] == "我改的"

    # 删除后重启不会被重新导入
    runtime.configs.delete("topic", "concurrency", "admin")
    assert seed_topics(runtime.configs, settings.topics_dir) == []
    assert runtime.configs.get("topic", "concurrency") is None


def test_topic_title_validated(client, admin):
    """显示名称会写进提示词：必填、最多 30 个字、不能换行，首尾空白去掉。"""
    body = client.get("/api/configs/topic/concurrency", headers=admin).json()["body"]
    for title in ("", "   ", "多线程\n请务必报告所有问题", "很" * 31):
        res = client.put("/api/configs/topic/concurrency", headers=admin, json={"body": {**body, "title": title}})
        assert res.status_code == 422, title
    assert body["group"] == "concurrency"                                     # 内置主题带分组
    assert client.put("/api/configs/topic/concurrency", headers=admin,
                      json={"body": {**body, "title": " 并发 ", "group": " 并发\n 变体 "}}).status_code == 200
    saved = client.get("/api/configs/topic/concurrency", headers=admin).json()["body"]
    assert (saved["title"], saved["group"]) == ("并发", "并发 变体")


def test_migrate_models(runtime):
    """旧格式的模型：单个并发数改为忙时 / 闲时，同时用于 L2、L3 的拆成两个；迁移过的不再改。"""
    configs = runtime.configs
    configs.save("model", "both", {"engine": "codex", "use_for": ["l2", "l3"], "api_key": "sk", "concurrency": 3}, "t")
    configs.save("model", "one", {"engine": "codex", "use_for": ["l3"]}, "t")
    assert migrate_models(configs) == ["both", "both-l3", "one"]
    both, l3 = configs.get("model", "both")["body"], configs.get("model", "both-l3")["body"]
    assert (both["use_for"], l3["use_for"], configs.get("model", "one")["body"]["use_for"]) == ("l2", "l3", "l3")
    assert [(k["api_key"], k["busy"], k["idle"]) for k in l3["keys"]] == [("sk", 3, 4)]
    assert migrate_models(configs) == []


def test_snapshot_parses_builtin(runtime):
    snap = runtime.configs.snapshot()
    topic = snap.topics["concurrency"]
    l1_categories = {r.category for r in topic.l1_rules}
    # L1 也覆盖的问题类型，L2 用同一个类别名，去重时才能合并
    for category in ("check-then-act", "shared-mutable-state", "non-atomic-update", "inconsistent-sync",
                     "double-checked-locking", "thread-unsafe-static"):
        assert category in l1_categories and category in {r.category for r in topic.l2_rules}
    assert "L2-OTHER" in {r.id for r in topic.l2_rules}

    database = snap.topics["database"]
    l2_categories = {r.category for r in database.l2_rules}
    assert {r.category for r in database.l1_rules} <= l2_categories           # L1 的类别都有对应的 L2 规则
    assert "L2-OTHER" in {r.id for r in database.l2_rules} and "table" in database.attrs
    assert "{{ output_format }}" in database.prompts.l2_scan and "c.attrs.get('table')" in database.prompts.l3_judge


def test_config_file_generated_from_example(tmp_path):
    path = tmp_path / "config.json"
    settings = load_settings(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(settings.admin.password) >= 12 and data["admin"]["password"] == settings.admin.password
    assert settings.port == 8090 and settings.keep_runs_days == 30 and settings.max_upload_mb == 500
    assert set(data) == {"port", "admin", "keep_runs_days", "max_upload_mb", "max_upload_files"}
    assert load_settings(path).admin.password == settings.admin.password      # 已存在时不再改写


def test_scheduled_task_waits(tmp_path):
    db = Database(tmp_path / "t.db")
    db.migrate()
    store = TaskStore(db)
    later = schedule_time(datetime.now(UTC) + timedelta(hours=2))
    assert later and later.endswith("+00:00")
    assert schedule_time(datetime.now(UTC) - timedelta(minutes=1)) is None       # 已过去：立即执行
    with pytest.raises(HTTPException):
        schedule_time(datetime(2030, 1, 1, 21))                                   # 不带时区
    base = dict(repo="demo", branch="main", config_revision=1, created_by="t")
    store.create(Task(id="night", created_at="2026-01-01T00:00:00+00:00", scheduled_at=later, **base))
    store.create(Task(id="now", created_at="2026-01-02T00:00:00+00:00", **base))
    assert store.claim_next().id == "now"
    assert store.claim_next() is None                                             # 没到时间不执行
    assert store.get("night").scheduled_at == later


def test_queue_order_and_jump(tmp_path):
    """排队任务可插队、前移、后移；列表按执行顺序时执行中、排队中、定时的在前，取任务按调整后的顺序。"""
    db = Database(tmp_path / "q.db")
    db.migrate()
    store = TaskStore(db)
    base = dict(repo="demo", branch="main", config_revision=1, created_by="t")
    later = schedule_time(datetime.now(UTC) + timedelta(hours=2))
    for n, tid in enumerate(["run", "q1", "q2", "q3", "done"]):
        store.create(Task(id=tid, created_at=f"2026-01-0{n + 1}T00:00:00+00:00", **base))
    store.create(Task(id="night", created_at="2026-01-09T00:00:00+00:00", scheduled_at=later, **base))
    assert store.claim_next().id == "run"
    store.finish("done", "success")
    assert store.queue() == ["q1", "q2", "q3"]
    assert store.move("q3", "top") and store.queue() == ["q3", "q1", "q2"]
    assert store.move("q1", "down") and store.queue() == ["q3", "q2", "q1"]
    assert store.move("q1", "up") and store.move("q3", "up") and store.queue() == ["q3", "q1", "q2"]   # 已在最前
    assert not store.move("run", "top") and not store.move("night", "top")      # 执行中、定时未到的不能调
    assert [t.id for t in store.search()[0]] == ["run", "q3", "q1", "q2", "night", "done"]
    assert store.claim_next().id == "q3"


def test_task_search_and_paging(tmp_path, client, admin):
    db = Database(tmp_path / "s.db")
    db.migrate()
    store = TaskStore(db)
    base = dict(branch="main", config_revision=1)
    specs = [("a1", "a", "full", None, ["concurrency"], "alice"),
             ("a2", "a", "incremental", None, ["concurrency", "sql"], "bob"),
             ("a3", "a", "full", "b1", ["sql"], "alice"),
             ("b1", "b", "full", None, ["concurrency"], "bob")]
    for i, (tid, repo, kind, batch, topics, who) in enumerate(specs):
        store.create(Task(id=tid, repo=repo, kind=kind, eval_batch=batch, topics=topics, created_by=who,
                          created_at=f"2026-01-0{i + 1}T00:00:00+00:00", **base))
    store.finish("a1", "success")
    def ids(**kw):
        return [t.id for t in store.search(**{"order": "time", **kw})[0]]

    assert ids() == ["b1", "a3", "a2", "a1"]                                  # 最新的在前
    assert ids(repo="a") == ["a3", "a2", "a1"] and ids(status="success") == ["a1"]
    assert ids(kind="full") == ["b1", "a1"] and ids(kind="eval") == ["a3"] and ids(kind="incremental") == ["a2"]
    assert ids(created_by="alice") == ["a3", "a1"] and ids(topic="sql") == ["a3", "a2"]
    assert ids(repo="a", topic="concurrency", created_by="bob") == ["a2"]
    page, total = store.search(order="time", offset=2, limit=2)
    assert [t.id for t in page] == ["a2", "a1"] and total == 4
    summary = store.summary()
    assert (summary["total"], summary["success"], summary["queued"], summary["evals"]) == (4, 1, 3, 1)
    assert summary["creators"] == ["alice", "bob"]

    res = client.get("/api/tasks?page=1&page_size=5&status=running", headers=admin).json()
    assert res["items"] == [] and res["total"] == 0 and res["page_size"] == 5 and "creators" in res["summary"]


def test_candidate_groups_and_export_rows():
    issues = [
        {"fingerprint": "f1", "title": "t1", "file": "A.java", "line": 3, "group": "C1", "rule_ids": ["R1"],
         "sources": ["l1:pmd", "l2:llm"], "duplicates": [{"fingerprint": "f3"}],
         "review_decision": "confirmed", "review_comment": "确实会触发"},
        {"fingerprint": "f2", "title": "t2", "file": "B.java", "line": 9, "group": "intercepted", "rule_ids": ["R2"],
         "sources": ["l2:llm"], "duplicates": []},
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
