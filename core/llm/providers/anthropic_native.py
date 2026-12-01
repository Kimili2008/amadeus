"""Anthropic Messages API via the official `anthropic` SDK (lazy import)."""

from __future__ import annotations

from typing import Any

from core.llm.base import ChatMessage, LLMError, LLMResponse, Usage, split_system
from core.llm.providers.common import ProviderBase


class AnthropicClient(ProviderBase):
    sdk_hint = "uv sync --extra anthropic"

    def _make_client(self) -> Any:
        import anthropic

        kwargs: dict[str, Any] = {"api_key": self._key(), "timeout": self.timeout_s, "max_retries": self.max_retries}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        return anthropic.Anthropic(**kwargs)

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = True,
        max_tokens: int = 400,
        temperature: float | None = None,
    ) -> LLMResponse:
        # json_mode is enforced by the prompt and the validator; no assistant prefill
        # (current Claude models reject it). Temperature is only sent when configured,
        # since newer models/API versions reject sampling parameters.
        system, rest = split_system(messages)
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": m.role, "content": m.content} for m in rest],
        }
        if system:
            params["system"] = system
        if temperature is not None:
            params["temperature"] = temperature
        resp = self.client().messages.create(**params)
        text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
        if not text:
            raise LLMError(f"empty response (stop_reason={getattr(resp, 'stop_reason', None)})")
        u = getattr(resp, "usage", None)
        inp, out = getattr(u, "input_tokens", None), getattr(u, "output_tokens", None)
        total = inp + out if inp is not None and out is not None else None
        return LLMResponse(text, self.provider, self.model, Usage(inp, out, total))
