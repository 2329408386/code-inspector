"""Agent 执行引擎（L3 使用）：在只读 worktree 中运行 `codex exec` 或 `opencode run`，流式解析事件。

迁移自 code-review-service 的 llm/codex.py 与 llm/opencode.py，去掉了与 MR 检视相关的部分：
- Prompt 走 stdin；子进程环境变量去掉服务自身的凭据，网关密钥单独注入。
- 只读：codex 使用 read-only 沙箱；opencode 禁止编辑与联网，允许执行命令（git、grep 等）。
- 进程级失败（启动失败、非 0 退出、超时）抛 ModelUnavailable，由路由池切换；任务取消时结束整个进程组。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..model.config import ModelRoute
from .llm import Gateway, ModelCancelled, ModelUnavailable

LOGGER = logging.getLogger(__name__)
KEY_ENV = "INSPECTOR_AGENT_GATEWAY_KEY"
PROVIDER_ID = "inspector-gateway"
POLL_SECONDS = 2.0
MAX_OUTPUT_CHARS = 2_000_000
_SECRET_MARKERS = (
    "TOKEN", "SECRET", "PASSWORD", "PRIVATE_KEY", "API_KEY", "ACCESS_KEY", "AUTH", "COOKIE", "CREDENTIAL",
    "SESSION_KEY", "INSPECTOR_",
)
COMMANDS = {"codex": "codex", "opencode": "opencode"}


@dataclass
class AgentResult:
    text: str
    input_tokens: int
    output_tokens: int
    duration: float


def safe_environment(gateway_key: str = "") -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not any(m in k.upper() for m in _SECRET_MARKERS)}
    if gateway_key:
        env[KEY_ENV] = gateway_key
    return env


def available(engine: str) -> bool:
    return shutil.which(COMMANDS.get(engine, engine)) is not None


# ------------------------------------------------------------------ 命令组装

def codex_command(route: ModelRoute, gateway: Gateway, worktree: Path, output: Path) -> tuple[list[str], dict]:
    command = [COMMANDS["codex"], "exec"]
    if gateway.configured:
        provider = f"model_providers.{PROVIDER_ID}"
        command += [
            "-c", f"model_provider={PROVIDER_ID}",
            "-c", f"{provider}.name={PROVIDER_ID}",
            "-c", f"{provider}.base_url={gateway.base_url}",
            "-c", f"{provider}.env_key={KEY_ENV}",
            "-c", f"{provider}.wire_api=responses",
        ]
    if route.model:
        command += ["--model", route.model]
    command += [
        "-c", f"model_reasoning_effort={route.reasoning_effort}", "-c", "model_reasoning_summary=none",
        "--sandbox", "read-only", "--ephemeral", "--json", "--skip-git-repo-check",
        "--output-last-message", str(output), "-C", str(worktree), "-",
    ]
    return command, {}


def opencode_command(route: ModelRoute, gateway: Gateway, title: str) -> tuple[list[str], dict]:
    config: dict[str, object] = {
        "autoupdate": False,
        "share": "disabled",
        "permission": {"edit": "deny", "bash": "allow", "webfetch": "deny"},
    }
    model = route.model
    if gateway.configured:
        config["provider"] = {PROVIDER_ID: {
            "npm": "@ai-sdk/openai-compatible",
            "name": PROVIDER_ID,
            "options": {"baseURL": gateway.base_url, "apiKey": f"{{env:{KEY_ENV}}}"},
            "models": {route.model: {"name": route.model, "options": {"reasoningEffort": route.reasoning_effort}}},
        }}
        model = f"{PROVIDER_ID}/{route.model}"
    command = [COMMANDS["opencode"], "run", "--standalone", "--archived", "--format", "json", "--title", title[:100]]
    if model:
        command += ["-m", model]
    return command, {"OPENCODE_CONFIG_CONTENT": json.dumps(config, ensure_ascii=False)}


# ------------------------------------------------------------------ 事件解析

def codex_usage(event: dict) -> tuple[int, int]:
    totals = [0, 0]

    def walk(value: object) -> None:
        if isinstance(value, dict):
            usage = value.get("usage")
            if isinstance(usage, dict) and isinstance(usage.get("input_tokens"), int):
                totals[0] += max(0, usage["input_tokens"])
                totals[1] += max(0, int(usage.get("output_tokens") or 0))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(event)
    return totals[0], totals[1]


def codex_message(event: dict) -> str | None:
    item = event.get("item") if event.get("type") == "item.completed" else None
    if isinstance(item, dict) and item.get("type") == "agent_message" and item.get("text"):
        return str(item["text"]).strip() or None
    return None


def codex_error(event: dict) -> str | None:
    if event.get("type") == "turn.failed" and isinstance(event.get("error"), dict):
        return str(event["error"].get("message") or "") or None
    if event.get("type") == "error":
        message = str(event.get("message") or "")
        return None if message.startswith("Reconnecting") else message or None
    return None


def _opencode_part(event: dict, kind: str) -> dict | None:
    part = event.get("part") if event.get("type") == kind else None
    return part if isinstance(part, dict) else None


def opencode_usage(event: dict) -> tuple[int, int]:
    part = _opencode_part(event, "step_finish")
    tokens = part.get("tokens") if part else None
    if not isinstance(tokens, dict):
        return 0, 0
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    num = lambda v: v if isinstance(v, int) and v > 0 else 0  # noqa: E731
    return num(tokens.get("input")) + num(cache.get("read")), num(tokens.get("output")) + num(tokens.get("reasoning"))


def opencode_message(event: dict) -> str | None:
    part = _opencode_part(event, "text")
    return (str(part.get("text") or "").strip() or None) if part else None


def opencode_error(event: dict) -> str | None:
    if event.get("type") != "error":
        return None
    error = event.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("type") or "") or None
    return str(error or "") or None


PARSERS = {
    "codex": (codex_usage, codex_message, codex_error),
    "opencode": (opencode_usage, opencode_message, opencode_error),
}


# ------------------------------------------------------------------ 执行

def _kill(process: subprocess.Popen) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
            process.wait(timeout=3)
            return
        except ProcessLookupError:
            return
        except subprocess.TimeoutExpired:
            continue


def run(route: ModelRoute, gateway: Gateway, worktree: Path, prompt: str, log_prefix: Path,
        cancelled: Callable[[], bool] = lambda: False, timeout: float = 1800) -> AgentResult:
    """执行一次 Agent 会话，返回最后一条消息。诊断日志写到 log_prefix.*。"""
    engine = route.engine
    if not available(engine):
        raise ModelUnavailable(f"未安装 {engine}")
    if cancelled():
        raise ModelCancelled
    log_prefix.parent.mkdir(parents=True, exist_ok=True)
    output = Path(f"{log_prefix}.last-message.txt")
    output.unlink(missing_ok=True)
    if engine == "codex":
        command, extra = codex_command(route, gateway, worktree, output)
    else:
        command, extra = opencode_command(route, gateway, f"code-inspector {log_prefix.name}")
    parse_usage, parse_message, parse_error = PARSERS[engine]

    usage = [0, 0]
    messages: deque[str] = deque(maxlen=20)
    errors: deque[str] = deque(maxlen=5)
    events: deque[str] = deque(maxlen=3000)
    stderr: deque[str] = deque(maxlen=2000)
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command, cwd=worktree, text=True, encoding="utf-8", errors="replace", stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**safe_environment(gateway.api_key), **extra},
            bufsize=1, start_new_session=True,
        )
    except OSError as exc:
        raise ModelUnavailable(f"无法启动 {engine}：{exc}") from exc

    def read_stdout() -> None:
        for line in process.stdout:
            events.append(line[:20000])
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            for i, value in enumerate(parse_usage(event)):
                usage[i] += value
            if message := parse_message(event):
                messages.append(message[:MAX_OUTPUT_CHARS])
            if error := parse_error(event):
                errors.append(error[:1000])

    readers = [threading.Thread(target=read_stdout, daemon=True),
               threading.Thread(target=lambda: stderr.extend(l[-10000:] for l in process.stderr), daemon=True)]
    for reader in readers:
        reader.start()
    outcome = "done"
    try:
        process.stdin.write(prompt)
        process.stdin.close()
    except BrokenPipeError:
        pass
    while True:
        try:
            code = process.wait(timeout=POLL_SECONDS)
            break
        except subprocess.TimeoutExpired:
            if cancelled():
                outcome = "cancelled"
            elif time.monotonic() - started > timeout:
                outcome = "timeout"
            else:
                continue
            _kill(process)
            code = -9
            break
    for reader in readers:
        reader.join(timeout=3)
    duration = time.monotonic() - started
    try:
        Path(f"{log_prefix}.events.jsonl").write_text("".join(events), encoding="utf-8")
        Path(f"{log_prefix}.stderr.log").write_text("".join(stderr), encoding="utf-8")
    except OSError:
        LOGGER.warning("无法写入 Agent 诊断日志 %s", log_prefix)
    LOGGER.info("%s 结束 exit=%s 耗时=%.1fs 日志=%s", engine, code, duration, log_prefix.name)

    if outcome == "cancelled":
        raise ModelCancelled
    if outcome == "timeout":
        raise ModelUnavailable(f"{engine} 超时（{timeout:.0f}s）")
    if code != 0:
        detail = (errors[-1] if errors else "") or "".join(stderr).strip()[-2000:] or "无错误输出"
        raise ModelUnavailable(f"{engine} 退出码 {code}：{detail}")
    text = output.read_text(encoding="utf-8", errors="replace") if output.exists() else ""
    if not text.strip() and messages:
        text = messages[-1]
    return AgentResult(text[:MAX_OUTPUT_CHARS], usage[0], usage[1], duration)
