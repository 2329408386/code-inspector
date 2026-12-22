"""OpenAI 兼容的对话接口（L2 使用）。"""
from __future__ import annotations

from dataclasses import dataclass

import httpx

from .registry import Gateway, ModelUnavailable

MAX_ATTEMPTS = 2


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
    for _ in range(MAX_ATTEMPTS):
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
