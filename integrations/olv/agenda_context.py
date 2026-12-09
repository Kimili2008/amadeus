"""AMA-20: give the OLV conversation LLM today's/tomorrow's schedule + tasks, per turn.

No second LLM call and no tool calling: llm_actions.wrap_chat_completion appends the
compact block from the core hub (GET /context/today, field "text") to the system prompt
of every completion. The core is the single source (real calendar snapshot + today.json).

The fetch is a loopback GET with a short timeout, cached for TTL_S; a failure is cached
for FAIL_TTL_S so a stopped core costs nothing per turn. Never raises: on any problem the
system prompt is passed through unchanged.

Standard library only (also imported by the Amadeus test suite).
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Any

log: Any = logging.getLogger("amadeus.agenda")

HUB_URL = "http://127.0.0.1:12394"
TTL_S = 60.0
FAIL_TTL_S = 15.0
TIMEOUT_S = 0.6
MAX_CHARS = 2500

HEADER = (
    "## The user's schedule and tasks (live from Amadeus; use it when the user asks what is on today or "
    "tomorrow, or what is left to do; do not recite it unprompted)"
)
TASK_HINT = (
    'When the user says an open task is finished, add <act>[{"name":"task_done","args":{"task":"<id or title>"}}]</act> '
    "using the [id] shown (or the exact title)."
)


def http_get_json(url: str, timeout_s: float) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never via a proxy
    with opener.open(url, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


class AgendaCache:
    def __init__(
        self, url: str = f"{HUB_URL}/context/today", *, fetch: Callable[[str, float], dict[str, Any]] = http_get_json,
        now: Callable[[], float] = time.monotonic, ttl_s: float = TTL_S, fail_ttl_s: float = FAIL_TTL_S,
        timeout_s: float = TIMEOUT_S,
    ) -> None:  # fmt: skip
        self.url, self._fetch, self._now = url, fetch, now
        self.ttl_s, self.fail_ttl_s, self.timeout_s = ttl_s, fail_ttl_s, timeout_s
        self._text = ""
        self._until = 0.0
        self._lock = threading.Lock()
        self._failing = False

    def text(self) -> str:
        """The compact agenda block ("" if the core is unavailable)."""
        with self._lock:
            if self._now() < self._until:
                return self._text
            try:
                raw = self._fetch(self.url, self.timeout_s).get("text")
                self._text = str(raw)[:MAX_CHARS] if isinstance(raw, str) and raw.strip() else ""
                self._until = self._now() + self.ttl_s
                self._failing = False
            except Exception as exc:  # noqa: BLE001 - never disturb the conversation
                if not self._failing:
                    log.info(f"Amadeus agenda unavailable ({type(exc).__name__}); conversation continues without it")
                self._failing = True
                self._text = ""
                self._until = self._now() + self.fail_ttl_s
            return self._text


_CACHE = AgendaCache()


def augment_system(system: Any, cache: AgendaCache | None = None) -> Any:
    """System prompt + agenda block. Returns `system` unchanged if there is nothing to add."""
    try:
        block = (cache or _CACHE).text()
    except Exception:  # noqa: BLE001
        return system
    if not block or (system is not None and not isinstance(system, str)):
        return system
    return f"{system or ''}\n\n{HEADER}\n{block}\n{TASK_HINT}".lstrip()
