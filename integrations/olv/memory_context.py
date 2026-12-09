"""MEM phase A: long-term memory in the OLV conversation (no extra LLM call).

1. Before each LLM call, `augment_system(system, user_text, turn_id, proactive)` asks the core (POST /memory/context,
   loopback, short timeout) for the memory block of this turn: profile, preferences, the index and up to 3 files
   matched by keyword / alias. If the user's words were an explicit "remember / forget / what do you remember",
   the core carries it out (once per turn_id) and the block ends with a note, so this turn's normal reply
   confirms it in the persona's own voice.
2. After each turn, `report_turn(user, reply, proactive)` posts the exchange (POST /memory/turn) in a daemon thread,
   for the core's quiet-time write pass and the daily summary.

Standard library only (also imported by the Amadeus test suite). The module-wide CONTEXT is inert until
amadeus_bridge enables it inside OLV, so tests never talk to a real core. Never raises.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any

import intent as _intent

log: Any = logging.getLogger("amadeus.memory")

HUB_URL = "http://127.0.0.1:12394"
TIMEOUT_S = 0.8
COMMAND_TIMEOUT_S = 8.0   # MEMFIX: a memory command turn waits for one small LLM call in the core
FAIL_TTL_S = 15.0
PROACTIVE_TTL_S = 30.0
MAX_CHARS = 8200   # AUTOFIX: room for the 5000-char block plus the recent-conversation recap

Poster = Callable[[str, dict[str, Any], float], dict[str, Any]]

# MEMFIX: a message that may be a memory command (EN / ZH / JA keywords anywhere) gets a longer timeout, because the
# core then asks the LLM what it means. Same keywords as core/memory/rules.py (this file cannot import the core).
_MAYBE_COMMAND = re.compile(
    r"(?i)\b(remember|forget|note\s+(?:(?:it|this|that)\s+)?down|write\s+(?:it|that|this)\s+down|delete|erase|memor(?:y|ies))\b|"
    "\u8bb0|\u5fd8|\u5220|\u899a\u3048|\u5fd8\u308c|\u30e1\u30e2"
)


class MemoryContext:
    def __init__(self, url: str = HUB_URL, *, post: Poster | None = None, now: Callable[[], float] = time.monotonic,
                 enabled: bool = True) -> None:  # fmt: skip
        self.url = url
        self.enabled = enabled
        self._post = post or _intent.http_post_json
        self._now = now
        self._lock = threading.Lock()
        self._down_until = 0.0
        self._proactive: tuple[float, str] = (0.0, "")

    def text(self, user_text: str, turn_id: str, proactive: bool) -> str:
        if not self.enabled:
            return ""
        with self._lock:
            if self._now() < self._down_until:
                return ""
            if proactive and self._now() < self._proactive[0]:
                return self._proactive[1]
        try:
            slow = not proactive and bool(_MAYBE_COMMAND.search(user_text or ""))
            reply = self._post(f"{self.url}/memory/context",
                               {"text": "" if proactive else user_text, "turn_id": turn_id, "proactive": proactive},
                               COMMAND_TIMEOUT_S if slow else TIMEOUT_S)  # fmt: skip
            raw = reply.get("text")
            out = str(raw)[:MAX_CHARS] if isinstance(raw, str) else ""
            if reply.get("command"):
                log.info(f"Amadeus memory: {reply['command']} handled by the core")
        except Exception as exc:  # noqa: BLE001 - core down: no memory this turn
            log.info(f"Amadeus memory unavailable ({type(exc).__name__})")
            with self._lock:
                self._down_until = self._now() + FAIL_TTL_S
            return ""
        if proactive:
            with self._lock:
                self._proactive = (self._now() + PROACTIVE_TTL_S, out)
        return out

    def report(self, user: str, reply: str, proactive: bool, runner: Callable[[Callable[[], None]], None] | None = None) -> bool:
        if not self.enabled or not (user.strip() or reply.strip()):
            return False
        body = {"user": user[:2000], "reply": reply[:2000], "proactive": proactive}

        def run() -> None:
            try:
                self._post(f"{self.url}/memory/turn", body, 2.0)
            except Exception as exc:  # noqa: BLE001
                log.info(f"Amadeus memory: turn not stored ({type(exc).__name__})")

        (runner or (lambda fn: threading.Thread(target=fn, daemon=True).start()))(run)
        return True


CONTEXT = MemoryContext(enabled=False)  # enabled by amadeus_bridge.install_memory (inside OLV only)


def augment_system(system: Any, user_text: str, turn_id: str, proactive: bool, ctx: MemoryContext | None = None) -> Any:
    if system is not None and not isinstance(system, str):
        return system
    try:
        block = (ctx or CONTEXT).text(user_text or "", turn_id, proactive)
    except Exception:  # noqa: BLE001
        return system
    if not block:
        log.info("Amadeus memory: block not injected")
        return system
    log.info(f"Amadeus memory: block injected ({len(block)} chars)")
    return f"{system or ''}\n\n{block}".lstrip()


def report_turn(user: str, reply: str, proactive: bool, ctx: MemoryContext | None = None) -> None:
    try:
        (ctx or CONTEXT).report(user or "", reply or "", proactive)
    except Exception:  # noqa: BLE001
        pass
