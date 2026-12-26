"""模型调用：模型池（按 key 的并发槽位、失败切换与冷却）、OpenAI 兼容对话接口、输出解析与提示词渲染。

模型配置本身在配置中心（类型 model），随配置版本走；这里只保存进程内的运行时状态，
按“模型/key”记账（同一个 key 被多个任务同时使用时共享并发），配置修改后并发数立即生效。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

import httpx
from jinja2 import Environment, StrictUndefined

from ..model.config import ModelKey, ModelRoute
from .proc import never

LOGGER = logging.getLogger(__name__)
FAILURE_THRESHOLD = 2          # 连续失败多少次后判定这个 key 异常
MAX_FAILOVER = 4               # 一次调用最多换几个 key / 模型
COOLDOWN_SECONDS = 300.0       # 判定异常后的冷却时间，到期后重新优先尝试
CHAT_ATTEMPTS = 2
CHUNK_TIMEOUT = 300.0          # 流式响应中两段数据之间最长等待
CANCEL_POLL_SECONDS = 1.0      # 等网关回复时多久检查一次任务是否已取消
_clock = time.monotonic

T = TypeVar("T")


class ModelUnavailable(RuntimeError):
    """调用本身失败（网关报错、进程异常、超时），可切换到其它路由。"""


class ModelTimeout(ModelUnavailable):
    """Agent 一直在工作（执行过命令）但到时间没有给出结论。

    是任务太大，不是 key 的问题，所以不换 key 重跑、不计入冷却。"""


class ModelCancelled(RuntimeError):
    """任务已取消。"""


@dataclass(frozen=True)
class Gateway:
    base_url: str = ""
    api_key: str = ""
    slot: str = ""                 # “模型/key”，记账和日志用

    @property
    def configured(self) -> bool:
        return bool(self.base_url)


@dataclass
class _Health:
    failures: int = 0
    down_until: float = 0.0
    last_error: str = ""


@dataclass
class _Usage:
    size: int
    used: int = 0


Slot = tuple[ModelRoute, ModelKey]


def slot_name(route: ModelRoute, key: ModelKey) -> str:
    return f"{route.name}/{key.name}"


class ModelPool:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._usage: dict[str, _Usage] = {}
        self._health: dict[str, _Health] = {}
        self._tasks: dict[str, set[str]] = {}          # 模型名 → 正在使用它的任务（L2 / L3 阶段执行期间）

    @staticmethod
    def gateway(route: ModelRoute, key: ModelKey | None = None) -> Gateway:
        """某个 key 的网关；codex / opencode 未填地址时为空网关，表示用 CLI 本机的登录与配置。"""
        key = key or route.active_keys[0]
        return Gateway(route.base_url.rstrip("/"), key.api_key, slot_name(route, key))

    def _cooling(self, name: str) -> bool:
        return self._health.get(name, _Health()).down_until > _clock()

    def _free(self, slot: Slot) -> int:
        route, key = slot
        usage = self._usage.setdefault(slot_name(route, key), _Usage(key.limit()))
        usage.size = key.limit()                           # 配置改了并发数、忙闲时段切换都立即生效
        return usage.size - usage.used

    def _acquire(self, slots: list[Slot], cancelled: Callable[[], bool] = never) -> Slot:
        """按优先级分组，在第一个有空闲的组里挑空闲并发最多的 key（同样多时挑正在用得少的，再取排前面的），
        让调用均匀分摊到各个 key；冷却中的只在没有健康的 key 时使用。
        全部占满时等待，任何一个 key 空出来就重新挑；任务取消时（wake 唤醒）抛 ModelCancelled。"""
        with self._cond:
            while (slot := self._pick_free(slots)) is None:
                if cancelled():
                    raise ModelCancelled("任务已取消")
                self._cond.wait(timeout=5)
            self._usage[slot_name(*slot)].used += 1
            return slot

    def wake(self) -> None:
        """唤醒所有排队等并发的调用（任务取消后让它们立即退出）。"""
        with self._cond:
            self._cond.notify_all()

    def _pick_free(self, slots: list[Slot]) -> Slot | None:
        healthy = [s for s in slots if not self._cooling(slot_name(*s))] or slots
        for priority in sorted({route.priority for route, _ in healthy}):
            group = [s for s in healthy if s[0].priority == priority]
            free, _, index = max((self._free(s), -self._usage[slot_name(*s)].used, -i)
                                 for i, s in enumerate(group))
            if free > 0:
                return group[-index]
        return None

    def _release(self, slot: Slot) -> None:
        with self._cond:
            self._usage[slot_name(*slot)].used -= 1
            self._cond.notify_all()

    def report(self, name: str, error: str | None) -> None:
        """记录某个“模型/key”的一次结果：成功清除失败记录，连续失败达到阈值后冷却。"""
        with self._cond:
            if error is None:
                self._health.pop(name, None)
                return
            health = self._health.setdefault(name, _Health())
            health.failures += 1
            health.last_error = error[:500]
            if health.failures >= FAILURE_THRESHOLD:
                if health.down_until <= _clock():
                    LOGGER.warning("模型 key %s 冷却 %.0fs：%s", name, COOLDOWN_SECONDS, error)
                health.down_until = _clock() + COOLDOWN_SECONDS

    def attach(self, task_id: str, routes: list[ModelRoute]) -> None:
        """任务进入 L2 / L3 阶段：记录它在用哪些模型（配置中心显示每个模型在支撑几个任务）。"""
        with self._cond:
            for route in routes:
                self._tasks.setdefault(route.name, set()).add(task_id)

    def detach(self, task_id: str) -> None:
        with self._cond:
            for tasks in self._tasks.values():
                tasks.discard(task_id)

    def activity(self) -> dict[str, dict]:
        """每个模型：正在支撑的任务、进行中的调用数（各 key 之和）。"""
        with self._cond:
            calls: dict[str, int] = {}
            for name, usage in self._usage.items():
                route = name.rsplit("/", 1)[0]
                calls[route] = calls.get(route, 0) + usage.used
            names = set(calls) | {name for name, tasks in self._tasks.items() if tasks}
            return {name: {"tasks": sorted(self._tasks.get(name, ())), "calls": calls.get(name, 0)} for name in names}

    def health(self) -> dict[str, dict]:
        now = _clock()
        with self._cond:
            return {name: {"available": h.down_until <= now, "failures": h.failures, "last_error": h.last_error,
                           "retry_in_seconds": max(0, round(h.down_until - now))}
                    for name, h in self._health.items()}

    def call(self, routes: list[ModelRoute], fn: Callable[[ModelRoute, Gateway], T],
             cancelled: Callable[[], bool] = never) -> tuple[ModelRoute, T]:
        """调用一次模型。分配规则：
        1. 每个模型的每个启用的 key 是一个分配单位，并发数按 key 计；
        2. 按优先级（数字小的优先）分组，组内选空闲并发最多的 key，均匀分摊；这一组都满了溢出到下一组；
           全部占满时排队，任何一个 key 空出来就分给它；
        3. 调用失败（ModelUnavailable）换一个还没试过的 key / 模型，最多换 MAX_FAILOVER 次，仍失败抛出最后的错误；
        4. 连续失败 2 次的 key 冷却 5 分钟，期间只在没有健康的 key 时使用；
        5. ModelTimeout（任务太大没做完）直接抛出，由调用方缩小任务后重试；
        6. 任务取消时，排队中的调用立即抛 ModelCancelled。
        """
        remaining: list[Slot] = [(route, key) for route in routes for key in route.active_keys]
        if not remaining:
            raise ModelUnavailable("没有可用的模型")
        error: ModelUnavailable | None = None
        for _ in range(MAX_FAILOVER):
            if not remaining:
                break
            slot = self._acquire(remaining, cancelled)
            remaining.remove(slot)
            route, key = slot
            try:
                result = fn(route, self.gateway(route, key))
            except ModelTimeout:
                raise
            except ModelUnavailable as exc:
                self.report(slot_name(route, key), str(exc))
                error = exc
                continue
            finally:
                self._release(slot)
            self.report(slot_name(route, key), None)
            return route, result
        raise error  # type: ignore[misc]


# ---------------------------------------------------------------- OpenAI 兼容对话接口

@dataclass
class Reply:
    """一次模型调用的结果，对话接口和 Agent 共用。"""

    text: str
    input_tokens: int = 0
    output_tokens: int = 0


def complete(gateway: Gateway, model: str, system: str, user: str, timeout: float,
             cancelled: Callable[[], bool] = never) -> Reply:
    """调用 OpenAI 兼容对话接口。用流式响应：数据持续到达，长请求不会因为连接长时间空闲被网关中途断开；
    总时长超过 timeout 视为超时。网关不支持流式、直接返回整个 JSON 时同样能解析。
    任务取消时立即抛 ModelCancelled（不等网关回复）。"""
    if not gateway.configured or not model:
        raise ModelUnavailable("chat 类型的模型需要填写网关地址和模型名")
    headers = {"Authorization": f"Bearer {gateway.api_key}"} if gateway.api_key else {}
    messages = [{"role": "system", "content": system}] if system else []
    payload = {"model": model, "temperature": 0, "messages": [*messages, {"role": "user", "content": user}],
               "stream": True, "stream_options": {"include_usage": True}}
    error: Exception | None = None
    for _ in range(CHAT_ATTEMPTS):
        try:
            return _cancellable(lambda: _post(f"{gateway.base_url}/chat/completions", payload, headers, timeout,
                                              cancelled), cancelled)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            error = exc
    raise ModelUnavailable(f"模型调用失败：{type(error).__name__}: {error}")


def _cancellable(fn: Callable[[], T], cancelled: Callable[[], bool]) -> T:
    """在后台线程中执行 fn，每秒检查一次取消：取消时立即抛 ModelCancelled。
    丢下的线程还在等网关，收到下一段数据时发现已取消而退出，最迟随读超时结束。"""
    result: dict[str, object] = {}
    done = threading.Event()

    def target() -> None:
        try:
            result["value"] = fn()
        except BaseException as exc:             # 原样交给调用方
            result["error"] = exc
        finally:
            done.set()

    threading.Thread(target=target, name="chat", daemon=True).start()
    while not done.wait(CANCEL_POLL_SECONDS):
        if cancelled():
            raise ModelCancelled("任务已取消")
    if "error" in result:
        raise result["error"]  # type: ignore[misc]
    return result["value"]  # type: ignore[return-value]


def _post(url: str, payload: dict, headers: dict, timeout: float, cancelled: Callable[[], bool] = never) -> Reply:
    deadline = _clock() + timeout
    with httpx.stream("POST", url, json=payload, headers=headers,
                      timeout=httpx.Timeout(min(timeout, CHUNK_TIMEOUT), connect=30)) as response:
        if response.is_error:
            raise ValueError(f"HTTP {response.status_code}：{response.read().decode(errors='replace')[:500]}")
        if response.headers.get("content-type", "").startswith("application/json"):
            data = json.loads(response.read())
            return _reply(data["choices"][0]["message"]["content"], data.get("usage"))
        parts: list[str] = []
        usage = None
        event = ""
        for line in response.iter_lines():
            if cancelled():
                raise ModelCancelled("任务已取消")
            if _clock() > deadline:
                raise httpx.ReadTimeout(f"超过 {timeout:.0f}s 仍未输出完")
            if line.startswith("event:"):
                event = line[6:].strip()
                continue
            data = line[5:].strip() if line.startswith("data:") else ""
            if not data or data == "[DONE]":
                continue
            if event == "error":                       # 如 LiteLLM 转发的上游错误，内容不一定是 JSON
                raise ValueError(f"网关返回错误：{data[:500]}")
            chunk = json.loads(data)
            if chunk.get("error"):
                raise ValueError(f"网关返回错误：{json.dumps(chunk['error'], ensure_ascii=False)[:500]}")
            usage = chunk.get("usage") or usage
            for choice in chunk.get("choices") or []:
                parts.append((choice.get("delta") or {}).get("content") or "")
    return _reply("".join(parts), usage)


def _reply(text: str | None, usage: dict | None) -> Reply:
    usage = usage or {}
    return Reply(text or "", int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))


# ---------------------------------------------------------------- 输出解析与提示词

def extract_json(text: str) -> dict:
    """从模型输出中取出第一个 JSON 对象：容忍代码围栏和前后多余文字。"""
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("输出中没有 JSON 对象")


_jinja = Environment(undefined=StrictUndefined, autoescape=False, trim_blocks=True, lstrip_blocks=True,
                     keep_trailing_newline=True)


def render(template: str, **variables) -> str:
    """主题提示词是 Jinja2 模板，变量由平台固定提供。"""
    return _jinja.from_string(template).render(**variables)
