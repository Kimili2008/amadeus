"""CALLFIX4: the first turn after a call is answered: an instant greeting, and its latency.

Standard library only (also imported by the Amadeus test suite). The app tags the ai-speak-signal it releases
on ANSWER with `amadeus_call` (the call reason: lock_end, sleep_soon, night_1, night_2, idle) and
`answered_at` (epoch ms). amadeus_bridge wraps OLV's conversation trigger and, for a tagged signal:

* gives the turn a `SendProxy` in place of the websocket: right after OLV's `conversation-chain-start`, the
  proxy sends one filler payload (OLV's own cached back-channel audio, utils/filler.py), so something is
  heard at once while the LLM works. It is audio only (no text, no facts). It also notes when the first real
  audio of the reply goes out.
* llm_actions feeds the streamed reply text into the turn (`mark_token`), so the time to the first token and
  the generated text (never the greeting) are known.
* when the turn task ends (finished or interrupted), `finish()` posts one report to the core
  (POST /lock/opening): reason, the generated text, the latencies and whether it was interrupted. The core
  writes it to the audit (`lockcall` / `night_call`) and runs the LOCKCALL opening check on the generated text.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

log: Any = logging.getLogger("amadeus.call_turn")

HUB_URL = "http://127.0.0.1:12394"
REPORT_URL = f"{HUB_URL}/lock/opening"
REASONS = ("lock_end", "sleep_soon", "night_1", "night_2", "idle")
MAX_TEXT = 1500
CHAIN_START = '"conversation-chain-start"'


class CallTurn:
    def __init__(self, reason: str, answered_at_ms: float | None, now: Callable[[], float] = time.time) -> None:
        self.reason = reason
        self._now = now
        self.signal_at = now()  # epoch s, when OLV got the released signal
        self.answered_at = answered_at_ms / 1000.0 if answered_at_ms else None
        self.greeting_at: float | None = None
        self.first_token_at: float | None = None
        self.first_audio_at: float | None = None
        self.parts: list[str] = []
        self.finished = False

    @property
    def base(self) -> float:
        return self.answered_at if self.answered_at else self.signal_at

    def _ms(self, t: float | None) -> int | None:
        return None if t is None else max(0, int(round((t - self.base) * 1000)))

    def mark_token(self, text: str) -> None:
        if not text:
            return
        if self.first_token_at is None:
            self.first_token_at = self._now()
        if sum(len(p) for p in self.parts) < MAX_TEXT:
            self.parts.append(text)

    def report(self, interrupted: bool) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "text": "".join(self.parts)[:MAX_TEXT],  # the generated reply only, never the greeting
            "greeting": self.greeting_at is not None and self.greeting_at > 0,
            "greeting_ms": self._ms(self.greeting_at) if self.greeting_at and self.greeting_at > 0 else None,
            "first_token_ms": self._ms(self.first_token_at),
            "first_audio_ms": self._ms(self.first_audio_at),
            "from": "answer" if self.answered_at else "signal",
            "interrupted": bool(interrupted),
        }


_lock = threading.Lock()
_current: CallTurn | None = None


def current() -> CallTurn | None:
    with _lock:
        return _current


def start(data: Any, now: Callable[[], float] = time.time) -> CallTurn | None:
    """A CallTurn for a tagged ai-speak-signal, else None (normal proactive turns are untouched)."""
    global _current
    if not isinstance(data, dict):
        return None
    reason = data.get("amadeus_call")
    if reason not in REASONS:
        return None
    at = data.get("answered_at")
    turn = CallTurn(str(reason), float(at) if isinstance(at, (int, float)) and at > 0 else None, now)
    with _lock:
        _current = turn
    return turn


def mark_token(text: str) -> None:
    turn = current()
    if turn is not None and not turn.finished:
        turn.mark_token(text)


def finish(turn: CallTurn, *, interrupted: bool, post: Callable[[str, dict[str, Any], float], Any] | None = None,
           runner: Callable[[Callable[[], None]], None] | None = None) -> dict[str, Any]:  # fmt: skip
    """End of the call turn: clear it and post the report to the core (daemon thread). Returns the report."""
    global _current
    with _lock:
        if _current is turn:
            _current = None
    if turn.finished:
        return {}
    turn.finished = True
    body = turn.report(interrupted)
    log.info(f"Amadeus call turn ({turn.reason}): greeting {body['greeting_ms']} ms, first token "
             f"{body['first_token_ms']} ms, first audio {body['first_audio_ms']} ms"
             f"{' (interrupted)' if interrupted else ''}")  # fmt: skip
    if post is None:
        import intent as _intent

        post = _intent.http_post_json

    def run() -> None:
        try:
            post(REPORT_URL, body, 2.0)
        except Exception as exc:  # noqa: BLE001 - core down: nothing to audit
            log.info(f"Amadeus call turn not reported ({type(exc).__name__})")

    (runner or (lambda fn: threading.Thread(target=fn, daemon=True).start()))(run)
    return body


def _is_audio(text: str) -> bool:
    head = text[:80]
    return '"type": "audio"' in head and '"audio": null' not in head


class SendProxy:
    """Stands in for the turn's websocket: greeting right after conversation-chain-start, first audio noted."""

    def __init__(self, websocket: Any, turn: CallTurn, greeting: Callable[[], dict[str, Any] | None]) -> None:
        self._ws = websocket
        self._turn = turn
        self._greeting = greeting

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ws, name)

    async def send_text(self, text: str) -> None:
        turn = self._turn
        if turn.greeting_at is None and isinstance(text, str) and CHAIN_START in text:
            await self._ws.send_text(text)
            payload = None
            try:
                payload = self._greeting()
            except Exception as exc:  # noqa: BLE001 - no greeting is not an error
                log.info(f"Amadeus call greeting unavailable ({type(exc).__name__})")
            turn.greeting_at = turn._now() if payload else -1.0  # -1: tried, nothing to play
            if payload:
                await self._ws.send_text(json.dumps(payload))
            else:
                log.info("Amadeus call greeting: no filler available")
            return
        if turn.first_audio_at is None and isinstance(text, str) and _is_audio(text):
            turn.first_audio_at = turn._now()
        await self._ws.send_text(text)
