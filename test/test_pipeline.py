"""端到端：本地 git 仓库 + 假模型 / 假 Agent，走完整条流水线。"""
import json
import re
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from src.engine import evaluation
from src.engine.context import Context, Stage
from src.engine.l2_scan import L2Stage
from src.engine.l3_judge import L3Stage
from src.engine.prepare import PrepareStage
from src.engine.runtime import default_stages
from src.model.task import Issue, Task
from src.util import proc
from src.util.llm import ModelTimeout, ModelUnavailable, Reply

from .conftest import login


class FakeChat:
    def __init__(self):
        self.prompts = []

    def __call__(self, route, gateway, prompt, **_):
        self.prompts.append(prompt)
        if "OrderCache.java" not in prompt:
            return Reply('{"findings": []}')
        return Reply("结果如下：" + json.dumps({"findings": [
            {"rule_id": "L2-CHECK-THEN-ACT", "line": 11, "title": "cache 先查后改", "reason": "两步非原子",
             "attrs": {"field": "cache"}},
            {"rule_id": "NOT-A-RULE", "line": 1, "title": "忽略"},
        ]}), 100, 20)


class FakeAgent:
    """每批第一次输出非法内容，带着重试提示的第二次给出结论（多批并行时也确定）。"""

    def __init__(self, verdict="valid", scenario="两个请求线程同时调用 get，都未命中后各自 put，后写覆盖先写"):
        self.verdict = verdict
        self.scenario = scenario
        self.prompts = []

    def __call__(self, route, gateway, prompt, *, workdir, **_):
        self.prompts.append(prompt)
        assert (workdir / "order" / "OrderCache.java").exists()
        if "上一次输出不是合法的 JSON" not in prompt:
            return Reply("我看完了，没有 JSON", 10, 1)
        fingerprints = re.findall(r"\[([0-9a-f]{16})\]", prompt)
        return Reply(json.dumps({"verdicts": [
            {"fingerprint": fp, "verdict": self.verdict, "reason": "单例 Bean 被多个请求线程调用",
             "evidence": [{"file": "order/OrderCache.java", "line": "8", "note": "HashMap 成员"}],
             "scenario": self.scenario, "fix": "改用 computeIfAbsent", "likelihood": "常规", "impact": "严重",
             "title": "cache 先查后改", "description": "get 中 containsKey 与 put 之间没有加锁"}
            for fp in fingerprints]}), 50, 10)


def setup_stages(runtime, chat=None, agent=None):
    """把 L2、L3 的模型调用换成假的（参数同 context.invoke）。"""
    stages = []
    for stage in default_stages():
        if stage.name == "l2":
            stage = L2Stage(chat or FakeChat())
        elif stage.name == "l3":
            stage = L3Stage(agent or FakeAgent())
        stages.append(stage)
    runtime.runner.stages = stages


def configure(client, admin, git_repo):
    client.put("/api/configs/repo/demo", headers=admin,
               json={"body": {"url": str(git_repo), "browse_url": "https://git.example/{commit}/{file}#L{line}"}})
    # L2 用 chat 模型；L3 没配模型，兜底用本机 codex（测试中替换为假 Agent）
    res = client.put("/api/configs/model/chat-a", headers=admin, json={"body": {
        "use_for": "l2", "engine": "chat", "model": "fake", "base_url": "http://fake.local/v1"}})
    assert res.status_code == 200, res.text


def test_full_scan(client, git_repo):
    admin = login(client)
    runtime = client.app.state.runtime
    chat, agent = FakeChat(), FakeAgent()
    setup_stages(runtime, chat, agent)
    configure(client, admin, git_repo)
    res = client.post("/api/tasks", headers=admin, json={"repo": "demo", "include": ["order/"], "l2_passes": 1,
                                                         "l2_style": "rules"})
    assert res.status_code == 200, res.text
    task_id = res.json()["id"]
    assert res.json()["branch"] == "master" and res.json()["topics"] == ["concurrency"]   # 代码仓默认主题

    runtime.execute(task_id)

    detail = client.get(f"/api/tasks/{task_id}", headers=admin).json()
    assert detail["task"]["status"] == "success", detail
    assert len(detail["task"]["commit_sha"]) == 40
    assert detail["browse_url"].startswith("https://git.example/")
    stages = {e["stage"]: e for e in detail["events"]}
    assert stages["prepare"]["message"].endswith("范围内 1 个文件")
    assert stages["l3"]["status"] == "success", stages["l3"]
    assert len(chat.prompts) == 1 and "L2-CHECK-THEN-ACT" in chat.prompts[0] and "   11 |" in chat.prompts[0]
    assert len(agent.prompts) == 2 and "上一次输出不是合法的 JSON" in agent.prompts[1]
    calls = {c["layer"]: c for c in detail["calls"]}
    assert calls["l2"]["calls"] == 1 and calls["l2"]["input_tokens"] == 100
    assert calls["l3"]["calls"] == 2 and calls["l3"]["failed"] == 1

    issues = client.get(f"/api/tasks/{task_id}/issues", headers=admin).json()
    [issue] = [i for i in issues if "l2:llm" in i["sources"]]
    assert issue["method"] == "OrderCache.get" and issue["attrs"] == {"field": "cache"}
    assert issue["verdict"] == "valid" and issue["fix"] == "改用 computeIfAbsent"
    assert issue["evidence"] == [{"file": "order/OrderCache.java", "line": 8, "note": "HashMap 成员"}]
    assert issue["scenario"].startswith("两个请求线程") and issue["group"] == "C2" and not issue["existing"]
    assert issue["level"] == "C2" and issue["reason"] == "get 中 containsKey 与 put 之间没有加锁"
    assert (issue["likelihood"], issue["impact"]) == ("common", "serious")             # 常规 × 严重 → C2
    assert issue["original"]["reason"] == "两步非原子" and issue["duplicates"] == []

    stats = detail["stats"]
    assert stats["l2"]["candidates"] == 1 and stats["l2"]["issues"] == 1
    assert stats["merged"]["new"] == len(issues) and stats["l3"]["manual"] == len(issues)
    assert stats["l3"]["intercepted"] == 0 and stats["review"]["manual"]["total"] == len(issues)

    # 人工判断
    fp = issue["fingerprint"]
    review = f"/api/tasks/{task_id}/issues/{fp}/review"
    assert client.post(review, headers=admin, json={"decision": "rejected"}).status_code == 422
    assert client.post(f"/api/tasks/{task_id}/issues/nope/review", headers=admin,
                       json={"decision": "confirmed"}).status_code == 404
    confirm = {"decision": "confirmed", "comment": "确实有问题"}
    assert client.post(review, headers=admin, json=confirm).status_code == 200
    issues = client.get(f"/api/tasks/{task_id}/issues", headers=admin).json()
    assert next(i for i in issues if i["fingerprint"] == fp)["review_decision"] == "confirmed"
    stats = client.get(f"/api/tasks/{task_id}", headers=admin).json()["stats"]
    assert stats["review"]["manual"]["confirmed"] == 1 and stats["review"]["manual"]["precision"] == 1.0

    # 趋势：每次扫描一个点
    [point] = client.get("/api/stats/trend?repo=demo", headers=admin).json()
    assert point["task"] == task_id and point["valid"] == 1.0 and point["l2_found"] == 1
    assert sum(stats["confirmed_by"].values()) == 1

    summary = client.get("/api/stats?repo=demo", headers=admin).json()
    assert summary["tasks"] == 1 and summary["funnel"]["l3"]["manual"] == len(issues)
    assert any(r["rule_id"] == "L2-CHECK-THEN-ACT" and r["confirmed"] == 1 for r in summary["rules"])
    assert summary["trend"] == [point]
    # 统计用的精简查询与完整查询算出的结果一致
    full, light = (runtime.findings.issues_by_task([task_id], light=flag)[task_id] for flag in (False, True))
    assert "evidence" not in light[0]
    for calc in (evaluation.rates, evaluation.rule_stats, lambda i: evaluation.funnel(i, {})):
        assert calc(light) == calc(full)

    # worktree 已清理
    assert not (runtime.settings.data_dir / "worktrees" / task_id).exists()


def test_rejected_issue_not_reported_again(client, admin, git_repo):
    """驳回必须写理由；同一代码仓再扫到同样的代码不再报、不送 L3；代码改了重新报出；其它代码仓不受影响。"""
    runtime = client.app.state.runtime
    agent = FakeAgent()
    setup_stages(runtime, FakeChat(), agent)
    configure(client, admin, git_repo)

    def scan(repo="demo"):
        task_id = client.post("/api/tasks", headers=admin, json={"repo": repo, "include": ["order/"]}).json()["id"]
        runtime.execute(task_id)
        issues = client.get(f"/api/tasks/{task_id}/issues", headers=admin).json()
        return task_id, next(i for i in issues if i["line"] == 11)        # cache 先查后改

    task_id, issue = scan()
    fp = issue["fingerprint"]
    review = f"/api/tasks/{task_id}/issues/{fp}/review"
    reject = {"decision": "rejected", "reason": "已有保护", "comment": "有锁"}
    assert client.post(review, headers=admin, json=reject).status_code == 422          # 理由太短
    assert client.post(review, headers=admin, json=reject | {"comment": "调用方已持有同一把锁"}).status_code == 200

    seen = len(agent.prompts)
    task_id, issue = scan()
    assert issue["group"] == "dismissed" and issue["review_decision"] == "rejected"
    assert all(fp not in prompt for prompt in agent.prompts[seen:])                     # 不送 L3
    events = {e["stage"]: e for e in client.get(f"/api/tasks/{task_id}", headers=admin).json()["events"]}
    assert "跳过已驳回 1 个" in events["dedup"]["message"]
    stats = client.get(f"/api/tasks/{task_id}", headers=admin).json()["stats"]
    assert stats["merged"]["dismissed"] == 1

    body = client.get("/api/configs/repo/demo", headers=admin).json()["body"]
    client.put("/api/configs/repo/demo-copy", headers=admin, json={"body": body})
    _, other = scan("demo-copy")
    assert other["group"] == "C2" and other["review_decision"] is None                  # 其它代码仓不受影响

    source = git_repo / "order" / "OrderCache.java"
    source.write_text(source.read_text().replace("load(id));", "load(id).trim());"))
    _commit(git_repo, "改动问题所在的代码")
    task_id, issue = scan()
    assert issue["dismissed"] == "changed" and issue["group"] == "C2"                   # 代码改了，重新报出

    review = f"/api/tasks/{task_id}/issues/{fp}/review"
    assert client.post(review, headers=admin, json=reject | {"comment": "改动后仍然有锁保护"}).status_code == 200
    assert scan()[1]["group"] == "dismissed"
    assert client.post(review, headers=admin, json={"decision": "confirmed"}).status_code == 200
    assert scan()[1]["group"] == "C2"                                                  # 改判确认后照常报出


def test_l2_failover_and_all_failed(client, git_repo):
    admin = login(client)
    runtime = client.app.state.runtime
    configure(client, admin, git_repo)
    client.put("/api/configs/model/chat-b", headers=admin, json={"body": {
        "use_for": "l2", "engine": "chat", "model": "other", "base_url": "http://b.local/v1"}})
    used = []

    def flaky(route, gateway, prompt, **_):
        used.append(route.model)
        if route.model == "fake":
            raise ModelUnavailable("网关 502")
        return Reply('{"findings": []}')

    setup_stages(runtime, chat=flaky)
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo"}).json()["id"]
    runtime.execute(task_id)
    assert used[:2] == ["fake", "other"]
    events = {e["stage"]: e for e in client.get(f"/api/tasks/{task_id}", headers=admin).json()["events"]}
    assert "失败 0 次" in events["l2"]["message"]

    def broken(*_, **__):
        raise ModelUnavailable("down")

    setup_stages(runtime, chat=broken)
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo"}).json()["id"]
    runtime.execute(task_id)
    detail = client.get(f"/api/tasks/{task_id}", headers=admin).json()
    assert detail["task"]["status"] == "failed" and "全部失败" in detail["task"]["error"]


def _commit(repo, message):
    env = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", *env, "-C", str(repo), "commit", "-qm", message], check=True)


def test_incremental_scan(client, git_repo):
    admin = login(client)
    runtime = client.app.state.runtime
    setup_stages(runtime)
    configure(client, admin, git_repo)

    full = client.post("/api/tasks", headers=admin, json={"repo": "demo"}).json()["id"]
    runtime.execute(full)
    assert client.get(f"/api/tasks/{full}", headers=admin).json()["task"]["status"] == "success"

    subprocess.run(["git", "-C", str(git_repo), "checkout", "-qb", "feature"], check=True)
    (git_repo / "order" / "Counter.java").write_text(
        "package order;\npublic class Counter {\n    private volatile int n;\n    void hit() { n++; }\n}\n",
        encoding="utf-8")
    (git_repo / "order" / "UseCounter.java").write_text(
        "package order;\npublic class UseCounter {\n    Counter c = new Counter();\n}\n", encoding="utf-8")
    (git_repo / "order" / "Other.java").write_text("package order;\nclass Other {}\n", encoding="utf-8")
    _commit(git_repo, "add counter")
    (git_repo / "order" / "OrderCache.java").write_text(
        (git_repo / "order" / "OrderCache.java").read_text(encoding="utf-8") + "// touched\n", encoding="utf-8")
    _commit(git_repo, "touch cache")

    assert client.post("/api/tasks", headers=admin, json={"repo": "demo", "kind": "incremental",
                                                          "branch": "feature"}).status_code == 422
    inc = client.post("/api/tasks", headers=admin, json={"repo": "demo", "kind": "incremental", "branch": "feature",
                                                         "base_branch": "master",
                                                         "exclude": ["order/UseCounter.java"]}).json()["id"]
    runtime.execute(inc)
    detail = client.get(f"/api/tasks/{inc}", headers=admin).json()
    assert detail["task"]["status"] == "success", detail
    assert len(detail["task"]["base_sha"]) == 40
    events = {e["stage"]: e for e in detail["events"]}
    # Counter、Other、OrderCache；UseCounter 被排除，也就不算调用方
    assert "改动 3 个文件，调用方 0 个文件" in events["prepare"]["message"]
    assert "存量" in events["dedup"]["message"]
    issues = client.get(f"/api/tasks/{inc}/issues", headers=admin).json()
    cache_issue = next(i for i in issues if i["file"] == "order/OrderCache.java" and "l2:llm" in i["sources"])
    assert cache_issue["existing"] and cache_issue["group"] == "existing" and cache_issue["verdict"] is None


def test_incremental_finds_callers(runtime, git_repo):
    runtime.configs.save("repo", "demo", {"url": str(git_repo)}, "t")
    subprocess.run(["git", "-C", str(git_repo), "checkout", "-qb", "feature"], check=True)
    (git_repo / "order" / "Counter.java").write_text("package order;\npublic class Counter {}\n", encoding="utf-8")
    (git_repo / "order" / "UseCounter.java").write_text(
        "package order;\nclass UseCounter { Counter c; }\n", encoding="utf-8")
    _commit(git_repo, "base")
    (git_repo / "order" / "Counter.java").write_text("package order;\npublic class Counter { int n; }\n",
                                                     encoding="utf-8")
    _commit(git_repo, "change")
    head = subprocess.run(["git", "-C", str(git_repo), "rev-parse", "HEAD~1"], capture_output=True, text=True,
                          check=True).stdout.strip()
    task = Task(id="t1", kind="incremental", repo="demo", branch="feature", base_branch="x", base_sha=head,
                config_revision=runtime.configs.revision(), created_by="t", created_at="2026-01-01")
    ctx = Context(task=task, config=runtime.configs.snapshot(), settings=runtime.settings,
                  work_root=runtime.settings.data_dir / "runs" / "t1", pool=runtime.pool)
    try:
        PrepareStage().run(ctx)
        assert ctx.changed == ["order/Counter.java"]
        assert ctx.files == ["order/Counter.java", "order/UseCounter.java"]
    finally:
        for cleanup in ctx.cleanups:
            cleanup()


def test_eval_batch(client, git_repo):
    admin = login(client)
    runtime = client.app.state.runtime
    setup_stages(runtime)
    configure(client, admin, git_repo)

    res = client.post("/api/evals", headers=admin,
                      json={"repo": "demo", "topics": ["concurrency"], "rounds": 2})
    assert res.status_code == 200, res.text
    batch = res.json()["batch"]
    while (task := runtime.tasks.claim_next()) is not None:
        runtime.execute(task.id)

    data = client.get(f"/api/evals/{batch}", headers=admin).json()
    assert [t["status"] for t in data["tasks"]] == ["success", "success"]
    assert len({t["commit_sha"] for t in data["tasks"]}) == 1
    assert data["consistency"] == 1.0 and data["layers"]["l2"] == 1.0 and data["layers"]["l3"] == 1.0
    assert data["layers"]["l1"] in (None, 1.0)      # 没有 L1 结果时为 None
    assert {c["layer"] for c in data["cost"]} == {"l2", "l3"}
    assert any(a["target"] == "人工" for a in data["advice"])


def test_cancel_and_delete(client, admin):
    client.put("/api/configs/repo/demo", headers=admin, json={"body": {"url": "/nonexistent"}})
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo"}).json()["id"]
    assert client.delete(f"/api/tasks/{task_id}", headers=admin).status_code == 409     # 排队中不能删
    assert client.post(f"/api/tasks/{task_id}/cancel", headers=admin).json() == {"status": "cancelled"}
    assert client.app.state.runtime.tasks.claim_next() is None
    assert client.delete(f"/api/tasks/{task_id}", headers=admin).status_code == 200
    assert client.get(f"/api/tasks/{task_id}", headers=admin).status_code == 404
    assert client.delete(f"/api/tasks/{task_id}", headers=admin).status_code == 404


def test_stop_running_task_immediately(client, admin):
    """执行中点停止：显示“停止中”，正在跑的进程立即结束，任务很快变成已取消。"""
    runtime = client.app.state.runtime

    class Busy(Stage):
        name, title = "l1", "L1 工具扫描"

        def run(self, ctx):
            proc.run(["sleep", "30"], timeout=60, cancelled=ctx.cancelled)

    runtime.runner.stages = [Busy()]
    client.put("/api/configs/repo/demo", headers=admin, json={"body": {"url": "/nonexistent"}})
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo"}).json()["id"]
    assert runtime.tasks.claim_next().id == task_id
    worker = threading.Thread(target=runtime.execute, args=(task_id,))
    worker.start()
    time.sleep(0.5)
    started = time.monotonic()
    assert client.post(f"/api/tasks/{task_id}/cancel", headers=admin).json() == {"status": "running"}
    assert client.get(f"/api/tasks/{task_id}", headers=admin).json()["task"]["stopping"] is True
    worker.join(5)
    assert time.monotonic() - started < 3 and runtime.tasks.get(task_id).status == "cancelled"


def test_failed_task_records_error(client, admin):
    runtime = client.app.state.runtime
    client.put("/api/configs/repo/demo", headers=admin, json={"body": {"url": "/nonexistent/repo"}})
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo"}).json()["id"]
    runtime.execute(task_id)
    detail = client.get(f"/api/tasks/{task_id}", headers=admin).json()
    assert detail["task"]["status"] == "failed" and "GitError" in detail["task"]["error"]
    assert detail["events"][-1]["status"] == "failed"


@pytest.mark.parametrize("verdict, scenario, group", [
    ("valid", "", "C4"),                   # 说不清触发场景的有效降为 C4 提示
    ("invalid", "", "intercepted"),
    ("uncertain", "", "C4"),               # 旧格式的存疑按 C4
])
def test_l3_groups(client, git_repo, verdict, scenario, group):
    admin = login(client)
    runtime = client.app.state.runtime
    setup_stages(runtime, agent=FakeAgent(verdict, scenario))
    configure(client, admin, git_repo)
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo", "include": ["order/"]}).json()["id"]
    runtime.execute(task_id)
    issues = client.get(f"/api/tasks/{task_id}/issues", headers=admin).json()
    assert issues and {i["group"] for i in issues} == {group}
    stats = client.get(f"/api/tasks/{task_id}", headers=admin).json()["stats"]
    assert stats["l3"]["manual"] == 0 and stats["l3"][group] == len(issues)
    if group == "intercepted":
        assert stats["l3"]["intercept_rate"] == 1.0
        assert stats["review"]["audited"]["total"] == sum(i["audit"] for i in issues)


def test_l2_with_agent(client, git_repo):
    """L2 也可以用 Agent（codex / opencode）扫描。"""
    admin = login(client)
    runtime = client.app.state.runtime
    client.put("/api/configs/repo/demo", headers=admin, json={"body": {"url": str(git_repo), "include": ["order/"]}})
    assert client.put("/api/configs/model/codex", headers=admin, json={"body": {"use_for": "l2"}}).status_code == 200
    prompts = []

    def l2_agent(route, gateway, prompt, *, system, workdir, **_):
        prompts.append(system)
        assert route.name == "codex" and route.engine == "codex" and (workdir / "order").is_dir()
        return Reply(json.dumps({"findings": [{"rule_id": "L2-CHECK-THEN-ACT", "line": 11, "title": "t"}]}
                                if "OrderCache.java" in prompt else {"findings": []}), 5, 1)

    setup_stages(runtime, chat=l2_agent)
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo", "l2_passes": 1}).json()["id"]
    runtime.execute(task_id)
    detail = client.get(f"/api/tasks/{task_id}", headers=admin).json()
    assert detail["task"]["status"] == "success", detail
    assert prompts and "只输出要求的 JSON" in prompts[0]
    assert detail["stats"]["l2"]["candidates"] == 1


def test_recover_clears_interrupted_run(runtime):
    """服务重启时，执行中的任务重新排队，中断那次的执行记录清掉。"""
    runtime.configs.save("repo", "demo", {"url": "/x"}, "t")
    task = Task(id="t1", repo="demo", branch="master", config_revision=runtime.configs.revision(),
                created_by="t", created_at="2026-01-01")
    runtime.tasks.create(task)
    assert runtime.tasks.claim_next().id == "t1"
    runtime.tasks.add_event("t1", "l1", "success", "旧记录")
    runtime.findings.record_call("t1", layer="l2", label="x", route="r", engine="codex", model="", ok=True)
    assert runtime.tasks.recover() == 1
    assert runtime.tasks.get("t1").status == "pending" and runtime.tasks.events("t1") == []
    assert runtime.findings.call_stats(["t1"]) == []
    # 已请求停止的任务重启后直接取消，不再排队
    assert runtime.tasks.claim_next().id == "t1"
    runtime.tasks.cancel("t1")
    assert runtime.tasks.recover() == 0 and runtime.tasks.get("t1").status == "cancelled"


def _dep_repo(path, files):
    path.mkdir(parents=True)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "master", str(path)], check=True)
    _commit(path, "init")
    subprocess.run(["git", "-C", str(path), "checkout", "-qb", "release"], check=True)
    (path / "VERSION").write_text("release\n", encoding="utf-8")
    _commit(path, "release")
    return path


def test_source_dependencies(client, git_repo, tmp_path):
    """依赖仓按指定分支检出到指定目录（根目录下或同级），不进入扫描范围；分支可按任务修改；目录冲突时报错；结束后清理。"""
    admin = login(client)
    runtime = client.app.state.runtime
    lib = _dep_repo(tmp_path / "common-lib", {"src/Util.java": "class Util {}\n"})
    base = _dep_repo(tmp_path / "base-lib", {"pom.xml": "<project/>\n"})
    deps = [{"url": str(lib), "branch": "master", "path": "libs/common"},
            {"url": str(base), "branch": "release", "path": "../base-lib"}]
    repo = {"body": {"url": str(git_repo), "dependencies": deps}}
    res = client.put("/api/configs/repo/demo", headers=admin, json=repo)
    assert res.status_code == 200, res.text
    # 放置目录校验
    for bad in ("/abs", "../../x", "a/../b", "."):
        assert client.put("/api/configs/repo/bad", headers=admin, json={"body": {
            "url": "x", "dependencies": [{"url": "y", "branch": "m", "path": bad}]}}).status_code == 422
    nested = [{"url": "y", "branch": "m", "path": "libs"}, {"url": "z", "branch": "m", "path": "libs/a"}]
    assert client.put("/api/configs/repo/bad", headers=admin,
                      json={"body": {"url": "x", "dependencies": nested}}).status_code == 422

    # 新建任务：依赖仓的分支可按放置目录临时修改；不存在的目录报错
    later = {"repo": "demo", "scheduled_at": "2099-01-01T00:00:00Z"}
    assert client.post("/api/tasks", headers=admin,
                       json=later | {"dependency_branches": {"nope": "x"}}).status_code == 422
    task = client.post("/api/tasks", headers=admin,
                       json=later | {"dependency_branches": {"libs/common": "release"}}).json()
    assert [(d["path"], d["branch"]) for d in task["dependencies"]] == [("libs/common", "release"),
                                                                        ("../base-lib", "release")]
    client.post(f"/api/tasks/{task['id']}/cancel", headers=admin)

    def prepare(task_id, dependencies):
        t = Task(id=task_id, repo="demo", branch="master", dependencies=dependencies,
                 config_revision=runtime.configs.revision(), created_by="t", created_at="2026-01-01")
        ctx = Context(task=t, config=runtime.configs.snapshot(), settings=runtime.settings,
                      work_root=runtime.settings.data_dir / "runs" / task_id, pool=runtime.pool)
        return ctx

    ctx = prepare("d1", [dict(d) for d in deps])
    try:
        message = PrepareStage().run(ctx)
        root = ctx.workdir
        assert root.name == "demo" and (root / "order" / "OrderCache.java").exists()
        assert (root / "libs" / "common" / "src" / "Util.java").exists()                       # 根目录下
        assert (root.parent / "base-lib" / "VERSION").read_text() == "release\n"               # 同级目录、指定分支
        assert not (root / "libs" / "common" / "VERSION").exists()                             # master 分支没有 VERSION
        assert all(not f.startswith("libs/") for f in ctx.files)                               # 不进入扫描范围
        assert all(len(d["commit"]) == 40 for d in ctx.task.dependencies) and "依赖仓" in message
    finally:
        for cleanup in reversed(ctx.cleanups):
            cleanup()
    assert not (runtime.settings.data_dir / "worktrees" / "d1").exists()

    # 放置目录与主仓已有目录冲突
    ctx = prepare("d2", [{"url": str(lib), "branch": "master", "path": "order"}])
    try:
        with pytest.raises(RuntimeError, match="已存在"):
            PrepareStage().run(ctx)
    finally:
        for cleanup in reversed(ctx.cleanups):
            cleanup()


def test_task_options_layers_versions_estimate(client, git_repo):
    """只跑 L2、指定主题的历史版本、切片策略；预估耗时。"""
    admin = login(client)
    runtime = client.app.state.runtime
    chat = FakeChat()
    setup_stages(runtime, chat, FakeAgent())
    configure(client, admin, git_repo)
    topic = client.get("/api/configs/topic/concurrency", headers=admin).json()
    old_revision = topic["revision"]
    body = topic["body"] | {"l2_rules": [r | {"enabled": False} for r in topic["body"]["l2_rules"]]}
    res = client.put("/api/configs/topic/concurrency", headers=admin, json={"body": body, "note": "关掉 L2"})
    assert res.status_code == 200
    versions = client.get("/api/configs/topic/concurrency/versions", headers=admin).json()
    assert versions[0]["note"] == "关掉 L2" and versions[0]["l2"] == 0 and versions[1]["revision"] == old_revision

    # 最新版本没有 L2 规则：只跑 L2 不允许；指定旧版本可以
    res = client.post("/api/tasks", headers=admin, json={"repo": "demo", "layers": "l2", "l2_style": "rules"})
    assert res.status_code == 422 and "L2" in res.json()["detail"]
    res = client.post("/api/tasks", headers=admin, json={
        "repo": "demo", "include": ["order/"], "layers": "l2", "topic_revisions": {"concurrency": old_revision},
        "slicing": {"strategy": "methods", "max_lines": 300}, "l2_passes": 1, "l2_style": "rules"})
    assert res.status_code == 200, res.text
    task = res.json()
    assert task["topic_revisions"] == {"concurrency": old_revision} and task["slicing"]["strategy"] == "methods"
    res = client.post("/api/tasks", headers=admin, json={"repo": "demo", "topic_revisions": {"concurrency": 999999}})
    assert res.status_code == 404

    # 还没拉取过代码时不能预估
    assert client.post("/api/tasks/estimate", headers=admin, json={"repo": "demo"}).json()["available"] is False
    runtime.execute(task["id"])
    detail = client.get(f"/api/tasks/{task['id']}", headers=admin).json()
    stages = {e["stage"]: e for e in detail["events"]}
    assert detail["task"]["status"] == "success", detail
    assert stages["l1"]["status"] == "skipped" and "只跑 L2" in stages["l1"]["message"]
    assert "按方法组" in stages["slicing"]["message"] and len(chat.prompts) == 1
    assert detail["task"]["scope"]["files"] == 1 and detail["task"]["scope"]["lines"] > 0

    est = client.post("/api/tasks/estimate", headers=admin, json={"repo": "demo", "include": ["order/"],
                                                                  "l2_style": "rules"}).json()
    assert est["available"] and est["files"] == 1 and est["slices"] == 0       # 最新版本没有 L2 规则
    assert [s["stage"] for s in est["stages"]][0] == "prepare" and est["total"] > 0


def test_candidates_export_stats_endpoints(client, git_repo):
    admin = login(client)
    runtime = client.app.state.runtime
    setup_stages(runtime, FakeChat(), FakeAgent())
    configure(client, admin, git_repo)
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo", "include": ["order/"]}).json()["id"]
    runtime.execute(task_id)

    data = client.get(f"/api/tasks/{task_id}/candidates", headers=admin).json()
    assert data["candidates"] and all(c["layer"] in ("l1", "l2") for c in data["candidates"])
    issue = data["groups"][0]
    assert issue["candidates"] and issue["group"] in ("C1", "C2", "C3", "C4", "intercepted")

    res = client.get(f"/api/tasks/{task_id}/export?groups=C1,C2,C3,C4,intercepted&format=csv", headers=admin)
    assert res.status_code == 200 and res.text.startswith("\ufeff级别,触发难度,影响,问题,文件")
    assert "attachment" in res.headers["content-disposition"] and "cache" in res.text   # 问题标题含 cache
    res = client.get(f"/api/tasks/{task_id}/export?groups=C1,C2,C3,C4,intercepted&format=json", headers=admin)
    assert res.json()["task"] == task_id and len(res.json()["issues"]) == len(data["groups"])

    groups = client.get("/api/stats/compare?repo=demo&dimension=slicing", headers=admin).json()
    assert groups[0]["label"] == "整文件" and groups[0]["tasks"] == 1
    versions = client.get("/api/stats/compare?repo=demo&dimension=topic_version", headers=admin).json()
    assert versions[0]["label"].startswith("concurrency #")
    rule = client.get("/api/stats?repo=demo", headers=admin).json()["rules"][0]["rule_id"]
    found = client.get(f"/api/stats/issues?repo=demo&rule={rule}", headers=admin).json()
    assert found and all(rule in i["rule_ids"] and i["task_id"] == task_id for i in found)

    exported = client.get("/api/configs/topic/concurrency/rules", headers=admin).json()
    assert exported["l2_rules"] and exported["l1_rules"]
    topic = client.get("/api/configs/topic/concurrency", headers=admin).json()["body"]
    res = client.post("/api/configs/topic-rules/import", headers=admin, json={
        "text": json.dumps({"l2_rules": exported["l2_rules"][:1]}), "current": topic, "repair": False}).json()
    assert res["diff"]["l2_rules"]["unchanged"] == [exported["l2_rules"][0]["id"]] and not res["errors"]


def test_database_topic(client, git_repo):
    """两个主题各选 L2 模式；数据库主题预筛只送访问数据库的文件；L3 按主题分批；同一位置的有效问题跨主题合并。"""
    admin = login(client)
    runtime = client.app.state.runtime
    (git_repo / "order" / "AccountService.java").write_text(
        "package order;\n\n@Service\npublic class AccountService {\n    private AccountMapper accountMapper;\n\n"
        "    @Transactional\n    public void transfer(long from, long to, long amount) {\n        try {\n"
        "            accountMapper.debit(from, amount);\n            accountMapper.credit(to, amount);\n"
        "        } catch (Exception e) {\n            log.error(\"failed\", e);\n        }\n    }\n}\n",
        encoding="utf-8")
    _commit(git_repo, "account")
    prompts = []

    def chat(route, gateway, prompt, **_):
        prompts.append(prompt)
        if "L2-TX-NO-ROLLBACK" in prompt:                 # 数据库主题：按规则
            return Reply(json.dumps({"findings": [
                {"rule_id": "L2-TX-NO-ROLLBACK", "line": 12, "title": "异常被吞掉不回滚",
                 "reason": "credit 失败时扣款已提交", "attrs": {"table": "AccountMapper.debit"}}]}))
        if "AccountService.java" in prompt:                # 并发主题：极简，报在相邻的行
            return Reply(json.dumps({"findings": [
                {"category": "lost-update", "line": 10, "title": "扣款丢失更新", "reason": "并发转账"}]}))
        return Reply('{"findings": []}')

    agent = FakeAgent(scenario="转账时 credit 抛异常被 catch 吞掉，debit 已执行并随事务提交，钱扣了没到账")
    setup_stages(runtime, chat, agent)
    configure(client, admin, git_repo)
    body = {"repo": "demo", "include": ["order/"], "topics": ["concurrency", "database"], "l2_passes": 1,
            "l2_styles": {"concurrency": "free", "database": "rules"}, "layers": "l2"}
    res = client.post("/api/tasks", headers=admin, json=body)
    assert res.status_code == 200, res.text
    assert res.json()["l2_styles"] == {"concurrency": "free", "database": "rules"}
    runtime.execute(res.json()["id"])
    detail = client.get(f"/api/tasks/{res.json()['id']}", headers=admin).json()
    assert detail["task"]["status"] == "success", detail
    database = [p for p in prompts if "L2-TX-NO-ROLLBACK" in p]
    assert len(database) == 1 and "AccountService.java" in database[0] and "OrderCache.java" not in database[0]
    assert not any("L2-CHECK-THEN-ACT" in p for p in prompts)               # 并发主题是极简模式，不带规则
    # L3 按文件 + 主题分批，各用自己主题的提示词
    judged = [p for p in agent.prompts if "上一次输出" not in p]
    assert sorted("数据库访问" in p for p in judged) == [False, True]
    assert any("涉及：AccountMapper.debit" in p and "多线程与多进程" not in p for p in judged)
    # 两个主题报在相邻的行、都有效：合并成一个，保留主题名靠前的
    [issue] = client.get(f"/api/tasks/{res.json()['id']}/issues", headers=admin).json()
    assert issue["topic"] == "concurrency" and issue["level"] == "C2"
    assert [(d["topic"], d["line"]) for d in issue["duplicates"]] == [("database", 12)]
    assert "1 个与其它主题报在同一位置、已合并" in {e["stage"]: e for e in detail["events"]}["l3"]["message"]
    topics = {t["topic"]: t for t in detail["stats"]["topics"]}
    assert (topics["database"]["valid"], topics["database"]["merged"], topics["database"]["final"]) == (1, 1, 0)
    assert (topics["concurrency"]["candidates"], topics["concurrency"]["final"]) == (1, 1)


def test_l2_big_slices_first(client, git_repo):
    """L2 大的切片先跑；扫 2 次时两次各自缓存，互不覆盖。"""
    admin = login(client)
    runtime = client.app.state.runtime
    (git_repo / "order" / "Tiny.java").write_text("@Service class Tiny { static int n; }\n", encoding="utf-8")
    _commit(git_repo, "tiny")
    order = []

    def chat(route, gateway, prompt, **_):
        order.append("Tiny" if "Tiny.java" in prompt else "OrderCache")
        return Reply('{"findings": []}')

    setup_stages(runtime, chat, FakeAgent())
    configure(client, admin, git_repo)
    client.put("/api/configs/model/chat-a", headers=admin, json={"body": {
        "use_for": "l2", "engine": "chat", "model": "fake", "base_url": "http://fake.local/v1",
        "keys": [{"name": "k", "api_key": "x", "busy": 1, "idle": 1}]}})
    res = client.post("/api/tasks", headers=admin, json={"repo": "demo", "include": ["order/"], "l2_passes": 2})
    runtime.execute(res.json()["id"])
    assert order == ["OrderCache", "OrderCache", "Tiny", "Tiny"]
    cache = runtime.settings.data_dir / "runs" / res.json()["id"] / "l2" / "cache"
    assert sorted(p.name.split("-")[0] for p in cache.glob("*.json")) == ["r1", "r1", "r2", "r2"]


def test_l2_free_style(client, git_repo):
    """极简模式：不给规则，模型从主题类别中选 category；规则 id 记为 L2-FREE:类别。"""
    admin = login(client)
    runtime = client.app.state.runtime
    prompts = []

    def chat(route, gateway, prompt, **_):
        prompts.append(prompt)
        if "OrderCache.java" not in prompt:
            return Reply('{"findings": []}')
        return Reply(json.dumps({"findings": [
            {"category": "check-then-act", "line": 11, "title": "cache 先查后改", "reason": "两步非原子"},
            {"category": "不存在的类别", "line": 12, "title": "别的问题"},
        ]}))

    setup_stages(runtime, chat, FakeAgent())
    configure(client, admin, git_repo)
    body = {"repo": "demo", "include": ["order/"], "l2_style": "free", "l2_passes": 1}
    res = client.post("/api/tasks", headers=admin, json=body)
    assert res.status_code == 200 and res.json()["l2_style"] == "free"
    runtime.execute(res.json()["id"])
    detail = client.get(f"/api/tasks/{res.json()['id']}", headers=admin).json()
    assert detail["task"]["status"] == "success", detail
    assert len(prompts) == 1 and "L2-CHECK-THEN-ACT" not in prompts[0] and "category 从这些里选" in prompts[0]
    cands = client.get(f"/api/tasks/{res.json()['id']}/candidates", headers=admin).json()["candidates"]
    l2 = sorted((c["rule_id"], c["category"]) for c in cands if c["layer"] == "l2")
    assert l2 == [("L2-FREE:check-then-act", "check-then-act"), ("L2-FREE:other", "other")]
    groups = client.get("/api/stats/compare?repo=demo&dimension=l2_style", headers=admin).json()
    assert [g["label"] for g in groups] == ["极简（不给规则）"]


def test_task_name_and_models(client, git_repo):
    """任务名称留空自动生成；可选择参与的模型（只用选中的），模型不存在或不用于该层时拒绝。"""
    admin = login(client)
    runtime = client.app.state.runtime
    chat = FakeChat()
    setup_stages(runtime, chat, FakeAgent())
    configure(client, admin, git_repo)
    client.put("/api/configs/model/chat-b", headers=admin, json={"body": {
        "use_for": "l2", "engine": "chat", "model": "fake-b", "base_url": "http://fake-b.local/v1"}})
    res = client.post("/api/tasks", headers=admin, json={"repo": "demo", "models": {"l2": ["nope"]}})
    assert res.status_code == 422 and "nope" in res.json()["detail"]
    res = client.post("/api/tasks", headers=admin, json={"repo": "demo", "models": {"l3": ["chat-a"]}})
    assert res.status_code == 422                                   # chat-a 只用于 L2

    seen = []
    original = runtime.pool.call

    def spy(routes, fn, *args):
        seen.append([r.name for r in routes])
        return original(routes, fn, *args)

    runtime.pool.call = spy
    task = client.post("/api/tasks", headers=admin, json={"repo": "demo", "include": ["order/"],
                                                          "models": {"l2": ["chat-b"]}}).json()
    assert task["name"].startswith("demo 全量 ") and task["models"] == {"l2": ["chat-b"]}
    named = client.post("/api/tasks", headers=admin, json={"repo": "demo", "name": "  夜间回归  "}).json()
    assert named["name"] == "夜间回归"
    runtime.execute(task["id"])
    assert client.get(f"/api/tasks/{task['id']}", headers=admin).json()["task"]["status"] == "success"
    assert seen and all(names == ["chat-b"] for names in seen[:1])  # L2 只用选中的模型
    events = client.get(f"/api/tasks/{task['id']}", headers=admin).json()["events"]
    assert any(e["stage"] == "l2" and "× 扫 2 次" in e["message"] for e in events)   # 默认扫 2 次取合集
    assert runtime.pool.activity() == {} or all(not a["tasks"] for a in runtime.pool.activity().values())
    assert client.get("/api/configs/model-activity", headers=admin).status_code == 200


def test_l3_timeout_splits_batch(client, git_repo):
    """L3 会话超时后把这批拆成两半各重试一次；只拆一次，仍超时的那半没有结论。"""
    issues = [Issue(fingerprint=f"{n:016x}", topic="concurrency", category="c", file="A.java", line=n, title="t")
              for n in range(1, 5)]
    sizes = []

    def call(route, gateway, prompt, *, timeout, **_):
        fps = re.findall(r"\[([0-9a-f]{16})\]", prompt)
        sizes.append(len(fps))
        assert timeout == 30 * 60 and "不要重复" in prompt
        if len(fps) == 4 or issues[3].fingerprint in fps:
            raise ModelTimeout("超时")
        verdicts = [{"fingerprint": f, "verdict": "invalid", "reason": "不共享"} for f in fps]
        return Reply(json.dumps({"verdicts": verdicts}))

    runtime = client.app.state.runtime
    snapshot = runtime.configs.snapshot()
    task = Task(id="t", kind="full", repo="demo", branch="master", config_revision=1, l3_batch=4,
                created_by="a", created_at="")
    ctx = Context(task=task, config=snapshot, settings=runtime.settings, work_root=git_repo, pool=runtime.pool,
                  issues=issues)
    assert L3Stage(call)._judge_batch(ctx, "0000", issues, False, {}) == "超时"
    assert sizes == [4, 2, 2]
    assert [i.verdict for i in issues] == ["invalid", "invalid", None, None]


def test_restart_reuses_finished_calls(client, git_repo):
    """服务重启后中断的任务从头重跑：已完成的 L2 / L3 调用直接用缓存，不再请求模型，调用记录和结果与原来一致。"""
    admin = login(client)
    runtime = client.app.state.runtime
    chat, agent = FakeChat(), FakeAgent()
    setup_stages(runtime, chat, agent)
    configure(client, admin, git_repo)
    task_id = client.post("/api/tasks", headers=admin, json={"repo": "demo", "include": ["order/"], "l2_style": "rules",
                                                             "l2_passes": 2}).json()["id"]
    runtime.execute(task_id)
    first = client.get(f"/api/tasks/{task_id}", headers=admin).json()
    issues = client.get(f"/api/tasks/{task_id}/issues", headers=admin).json()
    prompts = (len(chat.prompts), len(agent.prompts))
    assert prompts[0] == 2                                   # 扫 2 次，提示词相同也各调一次

    with runtime.db.connect() as conn:                      # 模拟执行中服务被重启
        conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (task_id,))
    assert runtime.tasks.recover() == 1
    runtime.execute(task_id)

    again = client.get(f"/api/tasks/{task_id}", headers=admin).json()
    assert again["task"]["status"] == "success" and (len(chat.prompts), len(agent.prompts)) == prompts
    def succeeded(calls):                     # 失败的调用不缓存，只比较成功的次数
        return {c["layer"]: c["calls"] - c["failed"] for c in calls}

    assert succeeded(again["calls"]) == succeeded(first["calls"])
    assert client.get(f"/api/tasks/{task_id}/issues", headers=admin).json() == issues


def test_cleanup_expired_runs(runtime):
    old = (datetime.now(UTC) - timedelta(days=40)).isoformat(timespec="seconds")
    base = dict(repo="demo", branch="master", config_revision=1, created_by="a", created_at=old)
    for task_id in ("old", "new", "running"):
        runtime.tasks.create(Task(id=task_id, **base))
        (runtime.settings.data_dir / "runs" / task_id / "l2").mkdir(parents=True)
    runtime.tasks.finish("old", "success")
    runtime.tasks.finish("new", "success")
    with runtime.db.connect() as conn:
        conn.execute("UPDATE tasks SET finished_at = ? WHERE id = 'old'", (old,))
    assert runtime.cleanup_runs() == 1
    assert sorted(p.name for p in (runtime.settings.data_dir / "runs").iterdir()) == ["new", "running"]
    runtime.settings.keep_runs_days = 0                       # 0 表示不清理
    assert runtime.cleanup_runs() == 0
