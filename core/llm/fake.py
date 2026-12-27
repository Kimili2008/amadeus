"""Scripted LLM for tests and dry-run simulations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from core.llm.base import ChatMessage, LLMResponse, ToolReply, Usage

# A script item: text, a native tool reply, an exception to raise, or a callable of the messages.
Script = str | ToolReply | BaseException | Callable[[list[ChatMessage]], "str | ToolReply"]


@dataclass
class FakeCall:
    messages: list[ChatMessage]
    json_mode: bool
    max_tokens: int
    temperature: float | None
    tools: list[dict[str, Any]] | None = None  # set for complete_tools calls


@dataclass
class FakeLLM:
    """Returns scripted responses in order; an exception item is raised instead.

    When the script runs out, `default` is used (a string or a callable of the
    messages). With no default, running out raises an error.

    `native_tools=True` turns on the native tool-calling capability (`supports_tools`): the loop then
    calls `complete_tools`, and a `ToolReply` item returns its tool calls. With it off (the default),
    the loop uses the `<act>` JSON block fallback and a `ToolReply` item yields only its text.
    """

    script: list[Script] = field(default_factory=list)
    default: Script | None = None
    provider: str = "fake"
    model: str = "fake-model"
    native_tools: bool = False
    calls: list[FakeCall] = field(default_factory=list)

    @property
    def supports_tools(self) -> bool:
        return self.native_tools

    def _next(self, messages: list[ChatMessage]) -> str | ToolReply:
        item = self.script.pop(0) if self.script else self.default
        if item is None:
            raise RuntimeError("FakeLLM script exhausted")
        if isinstance(item, BaseException):
            raise item
        return item(messages) if callable(item) else item

    def _usage(self, messages: list[ChatMessage], text: str) -> Usage:
        chars = sum(len(m.content) for m in messages)
        return Usage(chars // 4, len(text) // 4, (chars + len(text)) // 4)

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = True,
        max_tokens: int = 400,
        temperature: float | None = None,
    ) -> LLMResponse:
        self.calls.append(FakeCall(list(messages), json_mode, max_tokens, temperature))
        item = self._next(messages)
        text = item.text if isinstance(item, ToolReply) else item
        return LLMResponse(text, self.provider, self.model, self._usage(messages, text))

    def complete_tools(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int = 400,
        temperature: float | None = None,
    ) -> ToolReply:
        self.calls.append(FakeCall(list(messages), False, max_tokens, temperature, list(tools)))
        item = self._next(messages)
        reply = item if isinstance(item, ToolReply) else ToolReply(item)
        return ToolReply(reply.text, list(reply.tool_calls), self.provider, self.model,
                         self._usage(messages, reply.text))  # fmt: skip
