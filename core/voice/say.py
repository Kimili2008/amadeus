"""Deliver proactive lines and spoken acknowledgements through the core voice streamer."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from core.debounce import EventBatch


def split_line(message: str, marker: str | None) -> tuple[str | None, str]:
    """`[joy] text ||EN|| sub` -> ("joy", "text ||EN|| sub"), with the subtitle marker normalised."""
    from core.dialogue.loop import normalize_marker, split_emotion

    emotion, line = split_emotion(message)
    if marker:
        line = normalize_marker(line, marker)
    return emotion, line.strip()


class VoiceSink:
    """OutputSink: the core voice once bound, else the wrapped sink."""

    def __init__(self, inner: Any, *, log: Callable[[str], Any] = print) -> None:
        self.inner = inner
        self.log = log
        self.streamer: Any = None
        self.marker: Callable[[], str | None] = lambda: None
        self.said = 0

    def bind(self, streamer: Any, marker: Callable[[], str | None] | None = None) -> VoiceSink:
        self.streamer = streamer
        if marker is not None:
            self.marker = marker
        return self

    def emit(self, message: str, *, batch: EventBatch) -> object:
        if self.streamer is None:
            return self.inner.emit(message, batch=batch)
        try:
            mk = self.marker()
        except Exception:  # noqa: BLE001
            mk = None
        emotion, line = split_line(message, mk)
        if not line:
            return None
        tid = self.streamer.say(line, emotion=emotion)
        self.said += 1
        self.log(f"v85s4: core voice says a line ({tid}, batch {getattr(batch, 'id', '?')})")
        return None

    def status(self) -> Any:  # the wrapped sink may expose a status
        return self.inner.status() if hasattr(self.inner, "status") else None
