"""Provider-agnostic LLM types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True)
class ChatMessage:
    role: Role
    content: str
    # BRIEF-A look-only: base64 JPEG images sent with this (user) message; providers without image support ignore it
    images: tuple[str, ...] = ()


def wire_content(m: ChatMessage) -> Any:
    """OpenAI-style content: the plain string, or text + image_url parts when the message carries images."""
    if not m.images:
        return m.content
    parts: list[dict[str, Any]] = [{"type": "text", "text": m.content}]
    parts += [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}} for img in m.images]
    return parts


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None       # BRIEF-D: input tokens read from the provider's prompt cache
    cache_write_tokens: int | None = None  # input tokens written to it


@dataclass(frozen=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None


class LLMError(RuntimeError):
    """Any provider failure (network, auth, missing SDK, empty response)."""


class ToolsUnsupportedError(LLMError):
    """The provider or model refused the native `tools` parameter (callers fall back to the JSON block)."""


@dataclass(frozen=True)
class ToolReply:
    """A native tool-calling response: text plus raw calls [{"id"?, "name", "args"}] ("args" may be a JSON string)."""

    text: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    usage: Usage = field(default_factory=Usage)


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


class ToolCallingClient(LLMClient, Protocol):
    """Capability: native tool calling. `supports_tools` is the flag; `complete_tools` the call.

    `tools` are provider-neutral schemas [{"name", "description", "parameters"}]."""

    supports_tools: bool

    def complete_tools(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]],
        *,
        max_tokens: int = 400,
        temperature: float | None = None,
    ) -> ToolReply: ...


def supports_native_tools(client: Any) -> bool:
    """True if `client` can be asked for native tool calls. A client with `complete_tools` and no
    flag counts as capable; `supports_tools = False` turns the capability off (fallback format)."""
    return callable(getattr(client, "complete_tools", None)) and bool(getattr(client, "supports_tools", True))


def split_system(messages: list[ChatMessage]) -> tuple[str, list[ChatMessage]]:
    """Join all system messages into one string; return it with the rest."""
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    return system, [m for m in messages if m.role != "system"]
