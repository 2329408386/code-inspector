"""端到端：本地 git 仓库 + 假模型，走完整条流水线。"""
import json

from app.pipeline.l2_llm import L2Stage
from app.pipeline.runner import default_stages

from .conftest import login


class FakeClient:
    def __init__(self):
        self.prompts = []

    def available(self):
        return True

    def complete(self, system, user):
        self.prompts.append(user)
        if "OrderCache.java" not in user:
            return '{"findings": []}'
        return "结果如下：" + json.dumps({"findings": [
            {"rule_id": "L2-CHECK-THEN-ACT", "line": 11, "title": "cache 先查后改", "reason": "两步非原子",
             "attrs": {"field": "cache"}},
            {"rule_id": "NOT-A-RULE", "line": 1, "title": "忽略"},
        ]})


def test_full_scan(client, git_repo):
    admin = login(client)
    runtime = client.app.state.runtime
    fake = FakeClient()
    runtime.runner.stages = [L2Stage(lambda ctx: fake) if s.name == "l2" else s for s in default_stages()]

    client.put("/api/configs/repo/demo", headers=admin, json={"body": {"url": str(git_repo)}})
    client.put("/api/configs/binding/demo", headers=admin,
               json={"body": {"repo": "demo", "rulesets": ["concurrency-default"]}})
    res = client.post("/api/tasks", headers=admin, json={"repo": "demo", "include": ["order/"]})
    assert res.status_code == 200, res.text
    task_id = res.json()["id"]
    assert res.json()["branch"] == "master"

    runtime.execute(task_id)

    detail = client.get(f"/api/tasks/{task_id}", headers=admin).json()
    assert detail["task"]["status"] == "success", detail
    assert len(detail["task"]["commit_sha"]) == 40
    stages = {e["stage"]: e for e in detail["events"]}
    assert stages["prepare"]["message"].endswith("范围内 1 个文件")
    assert stages["l3"]["status"] == "skipped"
    assert len(fake.prompts) == 1 and "L2-CHECK-THEN-ACT" in fake.prompts[0] and "   11 |" in fake.prompts[0]

    issues = client.get(f"/api/tasks/{task_id}/issues", headers=admin).json()
    [issue] = [i for i in issues if "l2:llm" in i["sources"]]
    assert issue["method"] == "get" and issue["attrs"] == {"field": "cache"}

    # 人工判断
    fp = issue["fingerprint"]
    assert client.post(f"/api/issues/{fp}/review", headers=admin, json={"decision": "rejected"}).status_code == 422
    assert client.post(f"/api/issues/{fp}/review", headers=admin,
                       json={"decision": "confirmed", "comment": "确实有问题"}).status_code == 200
    issues = client.get(f"/api/tasks/{task_id}/issues", headers=admin).json()
    assert next(i for i in issues if i["fingerprint"] == fp)["review_decision"] == "confirmed"

    # worktree 已清理
    assert not (runtime.settings.data_dir / "worktrees" / task_id).exists()


def test_eval_batch(client, git_repo):
    admin = login(client)
    runtime = client.app.state.runtime
    fake = FakeClient()
    runtime.runner.stages = [L2Stage(lambda ctx: fake) if s.name == "l2" else s for s in default_stages()]
    client.put("/api/configs/repo/demo", headers=admin, json={"body": {"url": str(git_repo)}})

    res = client.post("/api/evals", headers=admin,
                      json={"repo": "demo", "rulesets": ["concurrency-default"], "rounds": 2})
    assert res.status_code == 200, res.text
    batch = res.json()["batch"]
    while (task := runtime.tasks.claim_next()) is not None:
        runtime.execute(task.id)

    data = client.get(f"/api/evals/{batch}", headers=admin).json()
    assert [t["status"] for t in data["tasks"]] == ["success", "success"]
    assert len({t["commit_sha"] for t in data["tasks"]}) == 1
    assert data["consistency"] == 1.0


def test_cancel_pending(client, admin):
    client.put("/api/configs/repo/demo", headers=admin, json={"body": {"url": "/nonexistent"}})
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo"}).json()["id"]
    assert client.post(f"/api/tasks/{task_id}/cancel", headers=admin).json() == {"status": "cancelled"}
    assert client.app.state.runtime.tasks.claim_next() is None


def test_failed_task_records_error(client, admin):
    runtime = client.app.state.runtime
    client.put("/api/configs/repo/demo", headers=admin, json={"body": {"url": "/nonexistent/repo"}})
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo"}).json()["id"]
    runtime.execute(task_id)
    detail = client.get(f"/api/tasks/{task_id}", headers=admin).json()
    assert detail["task"]["status"] == "failed" and "GitError" in detail["task"]["error"]
    assert detail["events"][-1]["status"] == "failed"
