"""Scripted LLM for tests and dry-run simulations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from core.llm.base import ChatMessage, LLMResponse, Usage

Script = str | BaseException | Callable[[list[ChatMessage]], str]


@dataclass
class FakeCall:
    messages: list[ChatMessage]
    json_mode: bool
    max_tokens: int
    temperature: float | None


@dataclass
class FakeLLM:
    """Returns scripted responses in order; an exception item is raised instead.

    When the script runs out, `default` is used (a string or a callable of the
    messages). With no default, running out raises an error.
    """

    script: list[Script] = field(default_factory=list)
    default: Script | None = None
    provider: str = "fake"
    model: str = "fake-model"
    calls: list[FakeCall] = field(default_factory=list)

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = True,
        max_tokens: int = 400,
        temperature: float | None = None,
    ) -> LLMResponse:
        self.calls.append(FakeCall(list(messages), json_mode, max_tokens, temperature))
        item = self.script.pop(0) if self.script else self.default
        if item is None:
            raise RuntimeError("FakeLLM script exhausted")
        if isinstance(item, BaseException):
            raise item
        text = item(messages) if callable(item) else item
        chars = sum(len(m.content) for m in messages)
        return LLMResponse(text, self.provider, self.model, Usage(chars // 4, len(text) // 4, (chars + len(text)) // 4))
