"""OpenAI Chat Completions, also used for OpenRouter and Gemini's compat endpoint."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from core.llm.base import ChatMessage, LLMError, LLMResponse, ToolReply, ToolsUnsupportedError, Usage, wire_content
from core.llm.providers.common import ProviderBase


def _usage(u: Any) -> Usage:
    """Token counts, with the prompt-cache counts when the endpoint gives them (BRIEF-D)."""

    def count(name: str) -> int | None:
        d = getattr(u, "prompt_tokens_details", None)
        v = d.get(name) if isinstance(d, dict) else getattr(d, name, None)
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    return Usage(getattr(u, "prompt_tokens", None), getattr(u, "completion_tokens", None),
                 getattr(u, "total_tokens", None), count("cached_tokens"), count("cache_write_tokens"))  # fmt: skip


class OpenAICompatClient(ProviderBase):
    sdk_hint = "uv sync --extra openai"
    extra_body: dict[str, Any] | None = None   # provider-specific request fields, e.g. OpenRouter's "reasoning"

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
            "messages": [{"role": m.role, "content": wire_content(m)} for m in messages],
        }
        # OpenAI's own API prefers max_completion_tokens; compat endpoints accept max_tokens.
        params["max_completion_tokens" if self.provider == "openai" else "max_tokens"] = max_tokens
        if temperature is not None:
            params["temperature"] = temperature
        if json_mode:
            params["response_format"] = {"type": "json_object"}
        if self.extra_body:
            params["extra_body"] = self.extra_body
        resp = self.client().chat.completions.create(**params)
        if not resp.choices:
            raise LLMError("no choices in response")
        text = resp.choices[0].message.content or ""
        if not text:
            raise LLMError("empty response")
        usage = _usage(getattr(resp, "usage", None))
        finish = getattr(resp.choices[0], "finish_reason", None)
        return LLMResponse(text, self.provider, self.model, usage, finish if isinstance(finish, str) else None)

    def stream(self, messages: list[ChatMessage], push: Callable[[str], Any], *, max_tokens: int = 400,
               temperature: float | None = None, cancelled: Callable[[], bool] = lambda: False,
               session: Any = None) -> LLMResponse:  # fmt: skip
        """`complete` (plain text), with `push(text)` for each piece as it arrives. An answer that breaks off (connection,
        token limit) is an error, so nobody takes it for a whole one. `session` is for backends that keep a conversation."""
        params: dict[str, Any] = {
            "model": self.model, "messages": [{"role": m.role, "content": wire_content(m)} for m in messages],
            "stream": True, "stream_options": {"include_usage": True},
            "max_completion_tokens" if self.provider == "openai" else "max_tokens": max_tokens,
        }  # fmt: skip
        if temperature is not None:
            params["temperature"] = temperature
        if self.extra_body:
            params["extra_body"] = self.extra_body
        got: list[str] = []
        usage, finish = Usage(), None
        chunks = self.client().chat.completions.create(**params)
        try:
            for chunk in chunks:
                if cancelled():
                    raise LLMError("cancelled")
                if getattr(chunk, "usage", None) is not None:
                    usage = _usage(chunk.usage)
                if not chunk.choices:
                    continue
                finish = getattr(chunk.choices[0], "finish_reason", None) or finish
                piece = getattr(chunk.choices[0].delta, "content", None)
                if piece:
                    got.append(piece)
                    push(piece)
        finally:
            close = getattr(chunks, "close", None)
            if callable(close):
                close()
        if not got:
            raise LLMError("empty response")
        if finish not in ("stop", "end_turn"):
            raise LLMError("the answer broke off")
        return LLMResponse("".join(got), self.provider, self.model, usage, finish)

    # --- native tool calling (OpenAI `tools` / `tool_calls`; OpenRouter passes it through) -------------

    supports_tools = True

    def complete_tools(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int = 400,
        temperature: float | None = None,
    ) -> ToolReply:
        params: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": wire_content(m)} for m in messages],
        }
        params["max_completion_tokens" if self.provider == "openai" else "max_tokens"] = max_tokens
        if temperature is not None:
            params["temperature"] = temperature
        if tools:
            params["tools"] = to_openai_tools(tools)
            params["tool_choice"] = "auto"
        try:
            resp = self.client().chat.completions.create(**params)
        except Exception as exc:  # noqa: BLE001 - classify, never leak the key
            msg = self.redact(str(exc))
            if tools and _TOOLS_REFUSED.search(msg) and getattr(exc, "status_code", None) in (400, 404, 422):
                raise ToolsUnsupportedError(f"{self.provider}/{self.model}: native tools refused") from None
            raise
        if not resp.choices:
            raise LLMError("no choices in response")
        msg_obj = resp.choices[0].message
        text = getattr(msg_obj, "content", None) or ""
        calls = parse_openai_tool_calls(getattr(msg_obj, "tool_calls", None))
        if not text and not calls:
            raise LLMError("empty response")
        usage = _usage(getattr(resp, "usage", None))
        return ToolReply(text, calls, self.provider, self.model, usage)


_TOOLS_REFUSED = re.compile(r"tool", re.IGNORECASE)


def to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Provider-neutral schemas -> OpenAI `tools` entries."""
    return [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                              "parameters": t.get("parameters") or {"type": "object", "properties": {}}}}
            for t in tools]  # fmt: skip


def parse_openai_tool_calls(raw: Any) -> list[dict[str, Any]]:
    """`message.tool_calls` (SDK objects or dicts) -> [{"id", "name", "args"}]; non-function items skipped."""
    out: list[dict[str, Any]] = []
    for tc in raw or []:
        get = tc.get if isinstance(tc, dict) else (lambda k, d=None, _o=tc: getattr(_o, k, d))
        fn = get("function")
        if fn is None:
            continue
        fget = fn.get if isinstance(fn, dict) else (lambda k, d=None, _o=fn: getattr(_o, k, d))
        name = fget("name")
        if not isinstance(name, str):
            continue
        item: dict[str, Any] = {"name": name, "args": fget("arguments") or "{}"}
        cid = get("id")
        if isinstance(cid, str) and cid:
            item["id"] = cid
        out.append(item)
    return out
