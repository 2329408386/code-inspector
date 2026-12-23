"""接口：登录与权限、配置中心、配置版本与绑定解析、内置主题导入。"""
import json

from src.model.config import Snapshot
from src.model.seed import seed_topics
from src.util.settings import load_settings

from .conftest import login


def test_login_and_permissions(client, admin):
    assert client.get("/health").json() == {"ok": True}
    assert client.get("/api/tasks").status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert client.get("/api/auth/me", headers=admin).json()["role"] == "admin"

    # 管理员可以创建多个管理员和普通用户
    assert client.post("/api/users", headers=admin, json={"username": "ops", "password": "ops-pass-1", "role": "admin"}).status_code == 200
    assert client.post("/api/users", headers=admin, json={"username": "dev", "password": "dev-pass-1"}).status_code == 200
    ops = login(client, "ops", "ops-pass-1")
    dev = login(client, "dev", "dev-pass-1")

    assert client.put("/api/configs/repo/backend", headers=ops, json={"yaml": "url: https://x/y.git"}).status_code == 200
    assert client.get("/api/configs/repo", headers=dev).status_code == 200
    assert client.put("/api/configs/repo/backend", headers=dev, json={"yaml": "url: z"}).status_code == 403
    assert client.get("/api/users", headers=dev).status_code == 403

    # 停用后会话失效
    assert client.put("/api/users/dev", headers=admin, json={"disabled": True}).status_code == 200
    assert client.get("/api/auth/me", headers=dev).status_code == 401
    # 不能停用自己
    assert client.put("/api/users/admin", headers=admin, json={"disabled": True}).status_code == 400

    client.post("/api/auth/logout", headers=ops)
    assert client.get("/api/auth/me", headers=ops).status_code == 401


def test_config_api_validation_and_yaml(client, admin):
    bad = client.put("/api/configs/repo/backend", headers=admin, json={"yaml": "default_branch: main"})
    assert bad.status_code == 422 and "url" in bad.json()["detail"]
    assert client.put("/api/configs/repo/bad name", headers=admin, json={"yaml": "url: x"}).status_code == 422
    assert client.get("/api/configs/nope", headers=admin).status_code == 404

    topic = client.get("/api/configs/topic/concurrency", headers=admin).json()
    assert "l2_scan: |" in topic["yaml"]            # 多行文本用块格式

    exported = client.get("/api/configs/export", headers=admin).text
    res = client.post("/api/configs/import", headers=admin, json={"yaml": exported})
    assert res.status_code == 200 and res.json()["saved"] >= 2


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


def test_config_file_generated_from_example(tmp_path):
    path = tmp_path / "config.json"
    settings = load_settings(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(settings.admin.password) >= 12 and data["admin"]["password"] == settings.admin.password
    assert settings.server.port == 8090 and settings.keys == {}
    assert load_settings(path).admin.password == settings.admin.password      # 已存在时不再改写
