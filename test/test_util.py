"""公共实现单元测试：Java 结构解析、JSON 提取、模型路由池、chat 流式接口、Agent 命令与超时、PATH。"""
import json
import subprocess
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from src.model.config import ModelKey, ModelRoute, is_busy
from src.util import agent, llm, proc
from src.util.agent import codex_command, opencode_command, opencode_command_run
from src.util.lang import JavaLanguage, for_file, parse
from src.util.llm import ModelCancelled, ModelPool, ModelUnavailable, extract_json
from src.util.settings import agent_bin_dirs

from .conftest import SOURCE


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


def test_extract_json():
    assert extract_json('好的\n```json\n{"findings": [{"line": 1}]}\n```') == {"findings": [{"line": 1}]}
    assert extract_json('x {bad} {"a": 1}') == {"a": 1}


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


def test_pool_failover_and_cooldown(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(llm, "_clock", lambda: now[0])
    pool = ModelPool()
    a = ModelRoute(name="a", engine="chat", model="m1", base_url="http://env/v1/", use_for="l2")
    b = ModelRoute(name="b", engine="chat", model="m2", base_url="http://b/v1", use_for="l2")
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


def test_pool_overflow_by_priority():
    """优先用排前面的模型，并发满了分给下一个。"""
    pool = ModelPool()
    a = ModelRoute(name="a", keys=[{"name": "k", "busy": 1, "idle": 1}])
    b = ModelRoute(name="b", priority=2, keys=[{"name": "k", "busy": 1, "idle": 1}])
    assert pool.call([a, b], lambda r, g: r.name) == (a, "a")
    held = pool._acquire([(a, a.keys[0])])             # a 的并发占满
    assert pool.call([a, b], lambda r, g: r.name) == (b, "b")
    pool._release(held)
    assert pool.call([a, b], lambda r, g: r.name) == (a, "a")


def test_pool_spreads_over_keys_and_waits():
    """同一优先级内按空闲并发最多的 key 分配；全部占满时等待任意一个空出来。"""
    pool = ModelPool()
    a = ModelRoute(name="a", keys=[{"name": "k1", "api_key": "s1", "busy": 2, "idle": 2},
                                   {"name": "k2", "api_key": "s2", "busy": 2, "idle": 2},
                                   {"name": "off", "busy": 5, "idle": 5, "enabled": False}])
    b = ModelRoute(name="b", keys=[{"name": "k1", "busy": 1, "idle": 1}])            # 同级的另一个模型
    assert (a.capacity(), len(a.active_keys)) == (4, 2)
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
    assert [(k.name, k.api_key, k.busy, k.idle) for k in old.keys] == [("key-1", "sk", 3, 4)]   # 旧并发作为忙时
    friday, saturday = datetime(2026, 12, 25, 20, 59), datetime(2026, 12, 26, 18, 0)
    assert is_busy(friday) and not is_busy(saturday) and is_busy(saturday.replace(hour=9))
    assert not is_busy(datetime(2026, 12, 27, 12)) and not is_busy(friday.replace(hour=8))    # 周日、早上 8 点闲时
    route = ModelRoute(name="d")                                                          # 默认一个 key，忙 2 闲 4
    assert (route.capacity(friday), route.capacity(saturday), route.peak) == (2, 4, 4)
    assert ModelKey.model_validate({"name": "k", "busy": 3}).limit(saturday) == 4
    with pytest.raises(ValueError):
        ModelRoute(name="x", keys=[{"name": "k"}, {"name": "k"}])                        # 名称重复
    with pytest.raises(ValueError):
        ModelRoute(name="x", keys=[{"name": "k", "enabled": False}])                     # 至少启用一个


def test_pool_gateway():
    route = ModelRoute(name="b", engine="codex", base_url="http://b/v1/", keys=[{"name": "k", "api_key": "kb"}])
    gw = ModelPool.gateway(route)
    assert (gw.base_url, gw.api_key, gw.slot) == ("http://b/v1", "kb", "b/k") and gw.configured
    with pytest.raises(ValueError):
        ModelRoute(name="c", engine="chat", model="m")             # chat 必须有地址


def test_agent_reasoning_effort_options():
    """推理强度为空时不传（DeepSeek 等不接受 medium）；codex 没有 max 档，按 xhigh 传。"""
    gateway = llm.Gateway(base_url="http://gw/v1", api_key="k")

    def opencode_options(effort):
        route = ModelRoute(name="o", engine="opencode", model="dpsk", reasoning_effort=effort)
        config = json.loads(opencode_command(route, gateway, "t")[1]["OPENCODE_CONFIG_CONTENT"])
        return config["provider"]["inspector-gateway"]["models"]["dpsk"]["options"]

    assert opencode_options("") == {} and opencode_options("max") == {"reasoningEffort": "max"}

    def codex_effort(effort):
        route = ModelRoute(name="c", engine="codex", model="m", reasoning_effort=effort)
        command = codex_command(route, gateway, Path("/w"), Path("/o"))[0]
        return [c for c in command if c.startswith("model_reasoning_effort=")]

    assert codex_effort("") == [] and codex_effort("max") == ["model_reasoning_effort=xhigh"]
    assert codex_effort("low") == ["model_reasoning_effort=low"]


def test_pool_activity():
    pool = ModelPool()
    route = ModelRoute(name="m", use_for="l2", engine="chat", model="x", base_url="http://g/v1",
                       keys=[{"name": "k", "busy": 2, "idle": 2}])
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


def _fake_codex(tmp_path, monkeypatch, body):
    script = tmp_path / "bin" / "codex"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\ncat >/dev/null\n" + body)
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{script.parent}:/usr/bin:/bin")


@pytest.mark.parametrize("worked", [True, False])
def test_agent_timeout_reports_progress(tmp_path, monkeypatch, worked):
    """执行过命令后超时是 ModelTimeout 并带上命令；没执行过命令是普通失败，带上重连提示。"""
    command = ('echo \'{"type":"item.completed","item":{"type":"command_execution","command":"rg -n FOO"}}\'\n'
               if worked else 'echo \'{"type":"error","message":"Reconnecting... 1/5"}\'\n')
    _fake_codex(tmp_path, monkeypatch, command + "sleep 30\n")
    with pytest.raises(ModelUnavailable) as err:
        agent.run(ModelRoute(name="c"), llm.Gateway(), tmp_path, "p", tmp_path / "log" / "x", lambda: False, 1)
    assert isinstance(err.value, llm.ModelTimeout) is worked
    assert ("已执行 1 条命令" in str(err.value) and "rg -n FOO" in str(err.value)) if worked else \
        "Reconnecting" in str(err.value)


def test_opencode_command_event():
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


@pytest.fixture
def chat_server():
    """本机假网关：按 path 返回预设的响应体，记录收到的请求。"""
    replies, requests = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            if self.path.startswith("/slow"):           # 迟迟不回首包
                time.sleep(3)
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
    def chunk(**data):
        return f"data: {json.dumps(data)}\n\n"

    replies["ok"] = (200, sse, chunk(choices=[{"delta": {"role": "assistant"}}])
                     + chunk(choices=[{"delta": {"content": "你"}}]) + chunk(choices=[{"delta": {"content": "好"}}])
                     + chunk(choices=[], usage={"prompt_tokens": 7, "completion_tokens": 2}) + "data: [DONE]\n\n")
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


def cancel_after(seconds: float) -> tuple[threading.Event, float]:
    """seconds 秒后置位的取消信号，以及开始时间。"""
    event = threading.Event()
    threading.Timer(seconds, event.set).start()
    return event, time.monotonic()


def test_chat_cancel_without_waiting_for_gateway(chat_server):
    gateway, replies, _ = chat_server
    replies["slow"] = (200, "text/event-stream", "data: [DONE]\n\n")
    event, started = cancel_after(0.3)
    with pytest.raises(ModelCancelled):
        llm.complete(gateway("slow"), "m", "", "hi", 30, event.is_set)
    assert time.monotonic() - started < 2


def test_pool_queue_cancel():
    """并发占满时排队的调用，取消后被唤醒并立即退出。"""
    pool = ModelPool()
    route = ModelRoute(name="a", keys=[{"name": "k", "busy": 1, "idle": 1}])
    held = pool._acquire([(route, route.keys[0])])
    event, started = cancel_after(0.3)
    threading.Timer(0.35, pool.wake).start()
    with pytest.raises(ModelCancelled):
        pool.call([route], lambda r, g: "never", event.is_set)
    assert time.monotonic() - started < 2
    pool._release(held)


def test_process_cancel_and_timeout(tmp_path):
    """取消时结束整个进程组（含子进程），超时抛 TimeoutExpired；输出照常收集。"""
    assert proc.run(["sh", "-c", "echo out; echo err >&2; exit 3"], timeout=10).stdout == "out\n"
    event, started = cancel_after(0.3)
    marker = tmp_path / "alive"
    with pytest.raises(proc.Cancelled):
        proc.run(f"(sleep 1; touch {marker}) & sleep 30", shell=True, timeout=60, cancelled=event.is_set)
    assert time.monotonic() - started < 3
    time.sleep(1.5)
    assert not marker.exists()                       # 后台子进程也被结束
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run(["sleep", "5"], timeout=0.5)


def test_agent_bin_dirs(tmp_path):
    for version in ("v9.11.2", "v20.3.0", "v18.19.1"):
        (tmp_path / ".nvm" / "versions" / "node" / version / "bin").mkdir(parents=True)
    dirs = [str(p.relative_to(tmp_path)) for p in agent_bin_dirs(tmp_path)]
    assert dirs[:3] == [".opencode/bin", ".local/bin", ".npm-global/bin"]
    assert [d.split("/")[3] for d in dirs[3:]] == ["v20.3.0", "v18.19.1", "v9.11.2"]      # 新版本的 Node 优先
