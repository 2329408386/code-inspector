"""模型调用：路由池（并发槽位、失败切换与冷却）、OpenAI 兼容对话接口（L2）、输出解析与提示词渲染。

路由配置本身在配置中心（类型 model），随配置版本走；这里只保存进程内的运行时状态，
按路由名称记账，配置修改后并发度立即生效。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TypeVar

import httpx
from jinja2 import Environment, StrictUndefined

from ..model.config import ModelRoute
from .settings import Settings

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
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._slots: dict[str, _Slot] = {}
        self._health: dict[str, _Health] = {}

    def gateway(self, route: ModelRoute) -> Gateway:
        """路由自己的网关；未配置时 chat 用 config.json 的 llm 网关，codex / opencode 用 CLI 本机配置。"""
        llm = self.settings.llm
        if route.base_url:
            if route.key and route.key not in self.settings.keys:
                raise ModelUnavailable(f"config.json 的 keys 中没有密钥 {route.key}")
            key = self.settings.keys[route.key] if route.key else llm.api_key
            return Gateway(route.base_url.rstrip("/"), key)
        if route.engine == "chat":
            return Gateway(llm.base_url.rstrip("/"), llm.api_key)
        return Gateway()

    def order(self, routes: list[ModelRoute]) -> list[ModelRoute]:
        """健康的路由排在冷却中的前面，其余保持原有优先级。"""
        now = _clock()
        with self._lock:
            return sorted(routes, key=lambda r: self._health.get(r.name, _Health()).down_until > now)

    @contextmanager
    def slot(self, route: ModelRoute) -> Iterator[None]:
        with self._lock:
            slot = self._slots.get(route.name)
            if slot is None or slot.size != route.concurrency:
                slot = self._slots[route.name] = _Slot(route.concurrency)
        with slot.semaphore:
            yield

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
        """按优先级依次尝试路由：成功即返回；ModelUnavailable 时切换下一条；全部失败抛出最后的错误。"""
        if not routes:
            raise ModelUnavailable("没有可用的模型路由")
        error: ModelUnavailable | None = None
        for route in self.order(routes):
            try:
                with self.slot(route):
                    result = fn(route, self.gateway(route))
            except ModelUnavailable as exc:
                self.report(route, str(exc))
                error = exc
                continue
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
        raise ModelUnavailable("未配置模型网关或模型名")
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
