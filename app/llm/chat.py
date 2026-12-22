"""OpenAI 兼容的对话接口（L2 使用）。

模型路由、失败切换后续从 code-review-service 的 llm/registry.py 迁移；目前只支持单一网关。
"""
from __future__ import annotations

import httpx

from ..settings import Settings

TIMEOUT_SECONDS = 600.0
MAX_ATTEMPTS = 2


class LLMError(RuntimeError):
    pass


class ChatClient:
    def __init__(self, base_url: str, api_key: str, model: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model

    @classmethod
    def from_settings(cls, settings: Settings) -> ChatClient:
        return cls(settings.llm_base_url, settings.llm_api_key, settings.llm_model)

    def available(self) -> bool:
        return bool(self.base_url and self.model)

    def complete(self, system: str, user: str) -> str:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        error: Exception | None = None
        for _ in range(MAX_ATTEMPTS):
            try:
                response = httpx.post(f"{self.base_url}/chat/completions", json=payload, headers=headers,
                                      timeout=TIMEOUT_SECONDS)
                response.raise_for_status()
                return response.json()["choices"][0]["message"]["content"]
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                error = exc
        raise LLMError(f"模型调用失败：{error}")
