"""COREHEALTH: is the Amadeus core answering? Kurisu must not promise actions while it is down.

Standard library only (also imported by the Amadeus test suite). Three jobs:

1. `CoreStatus`: a cached view of `GET /health` on the core hub (1 s timeout), refreshed at most
   every REFRESH_S in a background thread. Reading it never blocks the reply path. Unknown (before
   the first answer) counts as online, so a slow start never adds a false "offline" note.
2. `augment_system(system)`: while the core is offline, appends OFFLINE_BLOCK to the system prompt.
3. `core_unreachable()`: called by intent.py when a POST to the hub fails to connect or times out
   (not for HTTP errors). It marks the core offline at once and speaks CORE_DOWN_LINE through OLV's
   own /amadeus/speak (the normal TTS path; it waits while the current turn is still speaking).
   At most once per LINE_GAP_S, so one user turn never hears it twice (two send paths can fail for
   the same utterance: the keyword hook and the LLM action).
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

log: Any = logging.getLogger("amadeus.core_status")

HUB_URL = "http://127.0.0.1:12394"
OLV_URL = "http://127.0.0.1:12393"
TIMEOUT_S = 1.0
REFRESH_S = 5.0
LINE_GAP_S = 20.0
SPEAK_WAIT_S = 20

OFFLINE_BLOCK = (
    "## Amadeus core offline\n"
    "The Amadeus core is not running right now. Study mode, the study lock, phone calls, timers and calendar "
    "actions are unavailable at the moment. If asked for any of them, say plainly that you cannot do it right "
    "now. Never say that you started or did it, and do not emit actions for them."
)

# Fixed line, current Kurisu persona (Japanese with an ||EN|| subtitle, never the user's name; escaped:
# the repository is ASCII only). The core's other fixed lines are in core/lock.py; this one lives in the
# bridge because it is spoken exactly when the core is not there. v0.8 (persona plugins) moves both.
# "Sorry, I can't do that right now. The core isn't running."
CORE_DOWN_LINE = (
    "[sad] \u3054\u3081\u3093\u3001\u4eca\u306f\u305d\u308c\u304c\u3067\u304d\u306a\u3044\u306e\u3002"
    "\u30b3\u30a2\u304c\u52d5\u3044\u3066\u3044\u306a\u3044\u308f\u3002 ||EN|| Sorry, I can't do that right now. "
    "The core isn't running."
)

Getter = Callable[[str, float], bool]
Speaker = Callable[[str], Any]
Runner = Callable[[Callable[[], None]], None]


def http_health(url: str, timeout_s: float) -> bool:
    """True when GET <url> answers 2xx with {"ok": true} in time."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never via a proxy
    try:
        with opener.open(urllib.request.Request(url, method="GET"), timeout=timeout_s) as resp:
            if not 200 <= resp.status < 300:
                return False
            data = json.loads(resp.read().decode("utf-8") or "{}")
            return isinstance(data, dict) and data.get("ok") is True
    except Exception:  # noqa: BLE001 - refused, timed out, bad JSON: all mean "not answering"
        return False


def olv_speak(text: str) -> None:
    """POST /amadeus/speak on OLV (the bridge's own endpoint). Raises on network errors."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        f"{OLV_URL}/amadeus/speak", data=json.dumps({"text": text, "wait_s": SPEAK_WAIT_S}).encode("utf-8"),
        method="POST", headers={"Content-Type": "application/json"},
    )  # fmt: skip
    try:
        with opener.open(req, timeout=SPEAK_WAIT_S + 10) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:  # 409 busy / 503 no client: nothing more to do
        log.info(f"Amadeus core-down line not spoken (OLV {exc.code})")


def thread_runner(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="amadeus-core-status", daemon=True).start()


class CoreStatus:
    def __init__(self, url: str = f"{HUB_URL}/health", *, get: Getter | None = None, speak: Speaker | None = None,
                 runner: Runner = thread_runner, now: Callable[[], float] = time.monotonic,
                 enabled: bool = True) -> None:  # fmt: skip
        self.url = url
        self.enabled = enabled  # the module-wide STATUS is enabled only inside OLV (amadeus_bridge)
        self._get = get or http_health
        self._speak = speak or olv_speak
        self._run = runner
        self._now = now
        self._lock = threading.Lock()
        self._online: bool | None = None  # None = not known yet (treated as online)
        self._checked = float("-inf")
        self._in_flight = False
        self._said = float("-inf")

    # --- status ---------------------------------------------------------------------------

    def online(self) -> bool:
        """Cached answer; starts a background refresh when it is older than REFRESH_S. Never blocks."""
        if not self.enabled:
            return True
        self.poll()
        with self._lock:
            return self._online is not False

    def poll(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            if self._in_flight or self._now() - self._checked < REFRESH_S:
                return
            self._in_flight = True
        self._run(self._refresh)

    def _refresh(self) -> None:
        ok = False
        try:
            ok = bool(self._get(self.url, TIMEOUT_S))
        finally:
            self._set(ok)

    def _set(self, ok: bool) -> None:
        with self._lock:
            changed = self._online is not None and self._online != ok
            first_down = self._online is None and not ok
            self._online, self._checked, self._in_flight = ok, self._now(), False
        if changed or first_down:
            log.info(f"Amadeus core is {'online' if ok else 'OFFLINE (no answer on /health)'}")

    # --- a send to the hub failed ------------------------------------------------------------

    def core_unreachable(self) -> bool:
        """Mark offline and speak the fixed line (at most once per LINE_GAP_S). True if it was spoken."""
        if not self.enabled:
            return False
        with self._lock:
            was = self._online
            self._online, self._checked = False, self._now()
            if self._now() - self._said < LINE_GAP_S:
                return False
            self._said = self._now()
        if was is not False:
            log.info("Amadeus core is OFFLINE (a request to the hub failed)")
        speak = self._speak

        def run() -> None:
            try:
                speak(CORE_DOWN_LINE)
            except Exception as exc:  # noqa: BLE001 - OLV itself unreachable: nothing more to do
                log.info(f"Amadeus core-down line not spoken ({type(exc).__name__})")

        self._run(run)
        return True

    def augment_system(self, system: Any) -> Any:
        """System prompt + OFFLINE_BLOCK while the core is offline; unchanged otherwise."""
        if system is not None and not isinstance(system, str):
            return system
        if self.online():
            return system
        return f"{system or ''}\n\n{OFFLINE_BLOCK}".lstrip()


STATUS = CoreStatus(enabled=False)  # inert until amadeus_bridge.install_core_status (tests never touch the network)


def augment_system(system: Any) -> Any:
    try:
        return STATUS.augment_system(system)
    except Exception:  # noqa: BLE001 - never disturb the conversation
        return system


def core_unreachable() -> None:
    try:
        STATUS.core_unreachable()
    except Exception:  # noqa: BLE001
        pass
