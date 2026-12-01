"""Gemini via the native `google-genai` SDK (lazy import)."""

from __future__ import annotations

from typing import Any

from core.llm.base import ChatMessage, LLMError, LLMResponse, Usage, split_system
from core.llm.providers.common import ProviderBase


class GeminiClient(ProviderBase):
    sdk_hint = "uv sync --extra gemini"

    def _make_client(self) -> Any:
        from google import genai
        from google.genai import types

        http = types.HttpOptions(base_url=self.base_url, timeout=int(self.timeout_s * 1000))
        return genai.Client(api_key=self._key(), http_options=http)

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = True,
        max_tokens: int = 400,
        temperature: float | None = None,
    ) -> LLMResponse:
        from google.genai import types

        client = self.client()
        system, rest = split_system(messages)
        contents = [
            types.Content(role="model" if m.role == "assistant" else "user", parts=[types.Part(text=m.content)])
            for m in rest
        ]
        config = types.GenerateContentConfig(
            system_instruction=system or None,
            max_output_tokens=max_tokens,
            temperature=temperature,
            response_mime_type="application/json" if json_mode else None,
        )
        resp = client.models.generate_content(model=self.model, contents=contents, config=config)
        text = resp.text or ""
        if not text:
            raise LLMError("empty response from Gemini")
        u = getattr(resp, "usage_metadata", None)
        usage = Usage(
            getattr(u, "prompt_token_count", None),
            getattr(u, "candidates_token_count", None),
            getattr(u, "total_token_count", None),
        )
        return LLMResponse(text, self.provider, self.model, usage)
