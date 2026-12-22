"""模型路由运行时状态：并发槽位、健康状态（连续失败后冷却）与网关解析。

路由配置本身在配置中心（类型 model），随配置版本走；这里只保存进程内的运行时状态，
按路由名称记账，配置修改后并发度立即生效。
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TypeVar

from ..domain.config import ModelRoute
from ..settings import Settings

LOGGER = logging.getLogger(__name__)
FAILURE_THRESHOLD = 2          # 连续失败多少次后判定路由异常
COOLDOWN_SECONDS = 300.0       # 判定异常后的冷却时间，到期后重新优先尝试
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
        """路由自己的网关；未配置时 chat 用 .env 中的默认网关，codex / opencode 用 CLI 本机配置。"""
        if route.base_url:
            key = os.environ.get(route.api_key_env, "") if route.api_key_env else self.settings.llm_api_key
            return Gateway(route.base_url.rstrip("/"), key)
        if route.engine == "chat":
            return Gateway(self.settings.llm_base_url.rstrip("/"), self.settings.llm_api_key)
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
