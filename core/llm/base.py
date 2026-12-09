"""Provider-agnostic LLM types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True)
class ChatMessage:
    role: Role
    content: str


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None


class LLMError(RuntimeError):
    """Any provider failure (network, auth, missing SDK, empty response)."""


class LLMClient(Protocol):
    provider: str
    model: str

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        json_mode: bool = True,
        max_tokens: int = 400,
        temperature: float | None = None,
    ) -> LLMResponse: ...


def split_system(messages: list[ChatMessage]) -> tuple[str, list[ChatMessage]]:
    """Join all system messages into one string; return it with the rest."""
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    return system, [m for m in messages if m.role != "system"]
