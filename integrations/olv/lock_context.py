"""LOCK1: the study lock in the OLV conversation.

Two small jobs, both standard library only (also imported by the Amadeus test suite):

1. `context_text(proactive)`: the core's per-turn lock block (POST /lock/context) for the system
   prompt. It tells the LLM whether "I want to study" opens the lock card, that the card is open,
   or that a lock is running until HH:MM. For the first proactive turn after the user answers the
   lock_end call, the core adds a note so the opening line says the study session is over.
   Normal turns are cached for TTL_S; a failure is cached for FAIL_TTL_S. Never raises.
2. `offer_reply(text)`: if the user's words are a clear yes / no (intent.match_lock_reply), offer it
   to the core (POST /lock/voice). True = the open card used it; the bridge then skips the LLM
   for that turn, because the core says the fixed line itself.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import intent as _intent

log: Any = logging.getLogger("amadeus.lock")

HUB_URL = "http://127.0.0.1:12394"
TTL_S = 3.0
FAIL_TTL_S = 15.0
TIMEOUT_S = 0.5
MAX_CHARS = 1500

Poster = Callable[[str, dict[str, Any], float], dict[str, Any]]


class LockContext:
    def __init__(self, url: str = f"{HUB_URL}/lock/context", *, post: Poster | None = None,
                 now: Callable[[], float] = time.monotonic) -> None:  # fmt: skip
        self.url = url
        self._post = post or _intent.http_post_json
        self._now = now
        self._lock = threading.Lock()
        self._text = ""
        self._until = 0.0
        self._failing = False
        self._check: str | None = None  # LOCKCALL: "handover" when this proactive turn got a checked call note

    def text(self, proactive: bool = False) -> str:
        with self._lock:
            if not proactive and self._now() < self._until:
                return self._text
            try:
                reply = self._post(self.url, {"proactive": bool(proactive)}, TIMEOUT_S)
                raw = reply.get("text")
                text = str(raw)[:MAX_CHARS] if isinstance(raw, str) and raw.strip() else ""
                self._failing = False
                if proactive:  # may hold the one-time call note: never cached, and the normal cache stays
                    if isinstance(reply.get("check"), str):
                        self._check = reply["check"][:20]
                    return text
                self._text, self._until = text, self._now() + TTL_S
            except Exception as exc:  # noqa: BLE001 - never disturb the conversation
                if not self._failing:
                    log.info(f"Amadeus lock context unavailable ({type(exc).__name__})")
                self._failing = True
                self._text, self._until = "", self._now() + FAIL_TTL_S
            return self._text

    def invalidate(self) -> None:
        with self._lock:
            self._until = 0.0

    def take_check(self) -> str | None:
        with self._lock:
            check, self._check = self._check, None
            return check


_CACHE = LockContext()


def context_text(proactive: bool = False, cache: LockContext | None = None) -> str:
    try:
        return (cache or _CACHE).text(proactive)
    except Exception:  # noqa: BLE001
        return ""


def augment_system(system: Any, *, proactive: bool = False, cache: LockContext | None = None) -> Any:
    """System prompt + lock block. Returns `system` unchanged if there is nothing to add."""
    if system is not None and not isinstance(system, str):
        return system
    block = context_text(proactive, cache)
    if not block:
        return system
    return f"{system or ''}\n\n{block}".lstrip()


OPENING_URL = f"{HUB_URL}/lock/opening"


def drop_check(cache: LockContext | None = None) -> None:
    """CALLFIX4: the call turn reports the opening itself (call_turn.py); forget the pending flag."""
    try:
        (cache or _CACHE).take_check()
    except Exception:  # noqa: BLE001
        pass


def report_opening(reply: Any, *, cache: LockContext | None = None, post: Poster | None = None,
                   runner: Callable[[Callable[[], None]], None] | None = None) -> bool:  # fmt: skip
    """LOCKCALL: after a call turn whose note asked for a check, send its opening to the core (audit only,
    in a daemon thread). True when a report was started. Never raises."""
    try:
        check = (cache or _CACHE).take_check()
        if check is None:
            return False
        text = str(reply or "").strip()
        poster = post or _intent.http_post_json

        def run() -> None:
            try:
                poster(OPENING_URL, {"text": text[:MAX_CHARS], "check": check}, 2.0)
            except Exception as exc:  # noqa: BLE001 - core down: nothing to audit
                log.info(f"Amadeus lock: opening not reported ({type(exc).__name__})")

        (runner or (lambda fn: threading.Thread(target=fn, daemon=True).start()))(run)
        return True
    except Exception:  # noqa: BLE001
        return False


def offer_reply(text: Any, *, send: Callable[[str], bool] | None = None) -> bool:
    """True when `text` was a clear yes / no and the open study lock card used it."""
    try:
        answer = _intent.match_lock_reply(text)
    except Exception:  # noqa: BLE001
        return False
    if answer is None:
        return False
    used = (send or _intent.send_lock_reply)(answer)
    if used:
        _CACHE.invalidate()  # the card state just changed
        log.info(f"Amadeus lock: spoken {answer} sent to the study lock card")
    return used
