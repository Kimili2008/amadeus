"""OpenAI Chat Completions, also used for OpenRouter and Gemini's compat endpoint."""

from __future__ import annotations

from typing import Any

from core.llm.base import ChatMessage, LLMError, LLMResponse, Usage
from core.llm.providers.common import ProviderBase


class OpenAICompatClient(ProviderBase):
    sdk_hint = "uv sync --extra openai"

    def _make_client(self) -> Any:
        import openai

        return openai.OpenAI(
            api_key=self._key(), base_url=self.base_url, timeout=self.timeout_s, max_retries=self.max_retries
        )

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = True,
        max_tokens: int = 400,
        temperature: float | None = None,
    ) -> LLMResponse:
        params: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        # OpenAI's own API prefers max_completion_tokens; compat endpoints accept max_tokens.
        params["max_completion_tokens" if self.provider == "openai" else "max_tokens"] = max_tokens
        if temperature is not None:
            params["temperature"] = temperature
        if json_mode:
            params["response_format"] = {"type": "json_object"}
        resp = self.client().chat.completions.create(**params)
        if not resp.choices:
            raise LLMError("no choices in response")
        text = resp.choices[0].message.content or ""
        if not text:
            raise LLMError("empty response")
        u = getattr(resp, "usage", None)
        usage = Usage(
            getattr(u, "prompt_tokens", None), getattr(u, "completion_tokens", None), getattr(u, "total_tokens", None)
        )
        finish = getattr(resp.choices[0], "finish_reason", None)
        return LLMResponse(text, self.provider, self.model, usage, finish if isinstance(finish, str) else None)
