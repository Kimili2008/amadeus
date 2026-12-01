"""Shared plumbing for real providers: key handling and lazy client creation."""

from __future__ import annotations

from typing import Any

from core.llm.base import LLMError


class ProviderBase:
    """Holds the API key privately; never shows it in repr, str or errors."""

    sdk_hint = ""

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        api_key: str,
        base_url: str | None = None,
        timeout_s: float = 30.0,
        max_retries: int = 0,
    ) -> None:
        self.provider = provider
        self.model = model
        self.base_url = base_url
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.__api_key = api_key
        self._client: Any = None

    def __repr__(self) -> str:
        return f"{type(self).__name__}(provider={self.provider!r}, model={self.model!r}, base_url={self.base_url!r})"

    __str__ = __repr__

    def _key(self) -> str:
        return self.__api_key

    def redact(self, text: str) -> str:
        """Remove the key from any text (e.g. an exception message) before logging."""
        key = self.__api_key
        return text.replace(key, "***") if key else text

    def client(self) -> Any:
        if self._client is None:
            try:
                self._client = self._make_client()
            except ImportError as exc:
                raise LLMError(f"SDK for provider '{self.provider}' is not installed ({self.sdk_hint})") from exc
        return self._client

    def _make_client(self) -> Any:  # pragma: no cover - overridden
        raise NotImplementedError
