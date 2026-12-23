"""模型调用：路由池（并发槽位、失败切换与冷却）、OpenAI 兼容对话接口（L2）、输出解析与提示词渲染。

路由配置本身在配置中心（类型 model），随配置版本走；这里只保存进程内的运行时状态，
按路由名称记账，配置修改后并发度立即生效。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

import httpx
from jinja2 import Environment, StrictUndefined

from ..model.config import ModelRoute

LOGGER = logging.getLogger(__name__)
FAILURE_THRESHOLD = 2          # 连续失败多少次后判定路由异常
COOLDOWN_SECONDS = 300.0       # 判定异常后的冷却时间，到期后重新优先尝试
CHAT_ATTEMPTS = 2
_clock = time.monotonic

T = TypeVar("T")


class ModelUnavailable(RuntimeError):
    """调用本身失败（网关报错、进程异常、超时），可切换到其它路由。"""


class ModelCancelled(RuntimeError):
    """任务已取消。"""


@dataclass(frozen=True)
class Gateway:
    base_url: str = ""
    api_key: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.base_url)


@dataclass
class _Health:
    failures: int = 0
    down_until: float = 0.0
    last_error: str = ""


@dataclass
class _Slot:
    size: int
    semaphore: threading.BoundedSemaphore = field(init=False)

    def __post_init__(self) -> None:
        self.semaphore = threading.BoundedSemaphore(self.size)


class ModelPool:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: dict[str, _Slot] = {}
        self._health: dict[str, _Health] = {}

    @staticmethod
    def gateway(route: ModelRoute) -> Gateway:
        """路由的网关；codex / opencode 未填地址时为空网关，表示用 CLI 本机的登录与配置。"""
        return Gateway(route.base_url.rstrip("/"), route.api_key)

    def order(self, routes: list[ModelRoute]) -> list[ModelRoute]:
        """健康的模型排在冷却中的前面，其余保持原有优先级。"""
        return sorted(routes, key=self._cooling)

    def _cooling(self, route: ModelRoute) -> bool:
        with self._lock:
            return self._health.get(route.name, _Health()).down_until > _clock()

    def _slot(self, route: ModelRoute) -> _Slot:
        with self._lock:
            slot = self._slots.get(route.name)
            if slot is None or slot.size != route.concurrency:
                slot = self._slots[route.name] = _Slot(route.concurrency)
            return slot

    def _acquire(self, routes: list[ModelRoute]) -> ModelRoute:
        """按优先级取第一个有空闲并发槽位的模型；都满时等待优先级最高的。冷却中的只在没有健康模型时使用。"""
        healthy = [r for r in routes if not self._cooling(r)] or routes
        for route in healthy:
            if self._slot(route).semaphore.acquire(blocking=False):
                return route
        self._slot(healthy[0]).semaphore.acquire()
        return healthy[0]

    def report(self, route: ModelRoute, error: str | None) -> None:
        with self._lock:
            if error is None:
                self._health.pop(route.name, None)
                return
            health = self._health.setdefault(route.name, _Health())
            health.failures += 1
            health.last_error = error[:500]
            if health.failures >= FAILURE_THRESHOLD:
                if health.down_until <= _clock():
                    LOGGER.warning("模型路由 %s 冷却 %.0fs：%s", route.name, COOLDOWN_SECONDS, error)
                health.down_until = _clock() + COOLDOWN_SECONDS

    def health(self) -> dict[str, dict]:
        now = _clock()
        with self._lock:
            return {name: {"available": h.down_until <= now, "failures": h.failures, "last_error": h.last_error,
                           "retry_in_seconds": max(0, round(h.down_until - now))}
                    for name, h in self._health.items()}

    def call(self, routes: list[ModelRoute], fn: Callable[[ModelRoute, Gateway], T]) -> tuple[ModelRoute, T]:
        """调用一次模型。分配规则：
        1. 按优先级（数字小的优先，同级按名称）选第一个并发没满的模型；都满时排队等优先级最高的；
        2. 调用失败（ModelUnavailable）换下一个还没试过的模型；全部失败抛出最后的错误；
        3. 连续失败 2 次的模型冷却 5 分钟，期间排到最后。
        """
        if not routes:
            raise ModelUnavailable("没有可用的模型")
        remaining = self.order(routes)
        error: ModelUnavailable | None = None
        while remaining:
            route = self._acquire(remaining)
            remaining.remove(route)
            try:
                result = fn(route, self.gateway(route))
            except ModelUnavailable as exc:
                self.report(route, str(exc))
                error = exc
                continue
            finally:
                self._slot(route).semaphore.release()
            self.report(route, None)
            return route, result
        raise error  # type: ignore[misc]


# ---------------------------------------------------------------- OpenAI 兼容对话接口

@dataclass
class ChatResult:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


def complete(gateway: Gateway, model: str, system: str, user: str, timeout: float) -> ChatResult:
    if not gateway.configured or not model:
        raise ModelUnavailable("chat 类型的模型需要填写网关地址和模型名")
    headers = {"Authorization": f"Bearer {gateway.api_key}"} if gateway.api_key else {}
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    error: Exception | None = None
    for _ in range(CHAT_ATTEMPTS):
        try:
            response = httpx.post(f"{gateway.base_url}/chat/completions", json=payload, headers=headers,
                                  timeout=timeout)
            response.raise_for_status()
            data = response.json()
            usage = data.get("usage") or {}
            return ChatResult(data["choices"][0]["message"]["content"] or "",
                              int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            error = exc
    raise ModelUnavailable(f"模型调用失败：{type(error).__name__}: {error}")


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
