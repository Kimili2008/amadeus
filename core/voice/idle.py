"""Start a proactive turn after a quiet interval, or publish idle_held when the companion is away."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

Reply = tuple[int, dict[str, Any]]

QUIET = ("idle", "listening")
MIN_SECONDS = 1.0
MAX_SECONDS = 24 * 3600.0


class IdleOpener:
    def __init__(self, *, start_turn: Callable[[dict[str, Any]], Reply], busy: Callable[[], bool] = lambda: False,
                 broadcast: Callable[[dict[str, Any]], Any] | None = None,
                 publish: Callable[[str, dict[str, Any]], Any] | None = None, log: Callable[[str], Any] = print,
                 clock: Callable[[], float] = time.monotonic, timer: Any = threading.Timer,
                 allowed: Callable[[], bool] | None = None) -> None:  # fmt: skip
        self.allowed = allowed or (lambda: True)   # may the active plugin speak first? (core/plugins)
        self.start_turn, self.busy, self.broadcast, self.publish = start_turn, busy, broadcast, publish
        self.log, self.clock, self.timer = log, clock, timer
        self.enabled = False
        self.seconds = 60.0
        self.away = False
        self.state = "idle"
        self._lock = threading.RLock()
        self._t: Any = None
        self._gen = 0
        self._since: float | None = None
        self._held = False
        self.fired = 0
        self.held = 0
        self.deferred = 0
        self.last: dict[str, Any] | None = None

    # --- inputs ---------------------------------------------------------------------------------------

    def configure(self, body: dict[str, Any]) -> Reply:
        """POST /voice/idle."""
        en, secs, away = body.get("enabled"), body.get("seconds"), body.get("away")
        if en is not None and not isinstance(en, bool):
            return 400, {"ok": False, "error": "enabled must be a boolean"}
        if away is not None and not isinstance(away, bool):
            return 400, {"ok": False, "error": "away must be a boolean"}
        if secs is not None and (isinstance(secs, bool) or not isinstance(secs, int | float)
                                 or not MIN_SECONDS <= float(secs) <= MAX_SECONDS):  # fmt: skip
            return 400, {"ok": False, "error": f"seconds must be a number from {MIN_SECONDS:g} to {MAX_SECONDS:g}"}
        with self._lock:
            changed = (en is not None and en != self.enabled) or (secs is not None and float(secs) != self.seconds)
            if en is not None:
                self.enabled = en
            if secs is not None:
                self.seconds = float(secs)
            if away is not None and away != self.away:
                self.away = away
                self.log(f"v85s5: idle opener: presence {'away' if away else 'present'}")
            if changed:
                self.log(f"v85s5: idle opener: {'on' if self.enabled else 'off'}, every {self.seconds:g} s")
                if self.enabled and self.state in QUIET:
                    self._arm()  # restart the timer when the setting changes while idle
                else:
                    self._disarm()
        return 200, {"ok": True, **self.status()}

    def on_state(self, state: str) -> None:
        """Every voice state report (core or /ui). Quiet = (re)start the timer; anything else stops it."""
        with self._lock:
            self.state = state
            if state in QUIET:
                if self.enabled:
                    self._arm()
            else:
                self._held = False
                self._disarm()

    def activity(self) -> None:
        """Audio or a reply is on its way: not idle any more (re-armed by the next quiet state)."""
        with self._lock:
            if self._t is not None:
                self._held = False
                self._disarm()

    # --- timer ----------------------------------------------------------------------------------------

    def _arm(self, keep_since: bool = False) -> None:
        self._disarm(keep_since)
        self._gen += 1
        if not keep_since or self._since is None:
            self._since = self.clock()
        t = self.timer(self.seconds, self._fire, args=(self._gen,))
        try:
            t.daemon = True
        except Exception:  # noqa: BLE001 - test timers
            pass
        self._t = t
        t.start()

    def _disarm(self, keep_since: bool = False) -> None:
        self._gen += 1
        if self._t is not None:
            try:
                self._t.cancel()
            except Exception:  # noqa: BLE001
                pass
        self._t = None
        if not keep_since:
            self._since = None

    def _busy(self) -> bool:
        try:
            return bool(self.busy())
        except Exception:  # noqa: BLE001 - unknown = busy
            return True

    def _fire(self, gen: int) -> None:
        with self._lock:
            if gen != self._gen or not self.enabled or self.state not in QUIET:
                return
            self._t = None
            idle = int(round(self.clock() - (self._since if self._since is not None else self.clock())))
            if not self.allowed():  # asked again one interval later: the user may enable a plugin meanwhile
                self._arm(keep_since=True)
                return
            if self._busy():  # a turn runs or a line is spoken: never cut it, try again one interval later
                self.deferred += 1
                self.log(f"v85s5: idle opener: busy after {idle} s, re-armed")
                self._arm(keep_since=True)
                return
            if self.away:
                rearmed = self._held
                self._held = True
                self.held += 1
                self.last = {"action": "held", "idle": idle, "rearmed": rearmed}
                self._arm(keep_since=True)  # the cadence goes on while she is away
            else:
                self._held = False
                self.fired += 1
                self.last = {"action": "turn", "idle": idle}
        if self.last["action"] == "held":
            self.log(f"v85s5: idle opener: away, line held after {idle} s (rearmed {rearmed}); asking the app to call")
            self._send_action({"type": "idle_held", "idle": idle, "rearmed": rearmed})
            self._event({"action": "held", "idle": idle, "rearmed": rearmed})
            return
        try:
            code, reply = self.start_turn({"proactive": True})
        except Exception as exc:  # noqa: BLE001
            code, reply = 500, {"error": type(exc).__name__}
        tid = reply.get("turn_id")
        self.log(f"v85s5: idle opener: proactive turn after {idle} s -> {code} {tid or reply.get('error') or ''}".rstrip())
        with self._lock:
            self.last = {"action": "turn", "idle": idle, "code": code, "turn_id": tid}
            if code != 200 and self.enabled and self.state in QUIET:
                self._arm()  # nothing will be spoken: keep the cadence
        self._event({"action": "turn", "idle": idle, "code": code, "turn_id": tid})

    def _send_action(self, action: dict[str, Any]) -> None:
        if self.broadcast is not None:
            try:
                self.broadcast(action)
            except Exception:  # noqa: BLE001 - the app may be closed
                pass

    def _event(self, payload: dict[str, Any]) -> None:
        if self.publish is not None:
            try:
                self.publish("voice.idle", payload)
            except Exception:  # noqa: BLE001
                pass

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"enabled": self.enabled, "allowed": bool(self.allowed()), "seconds": self.seconds, "away": self.away, "state": self.state,
                    "armed": self._t is not None, "fired": self.fired, "held": self.held,
                    "deferred": self.deferred, "last": self.last}  # fmt: skip
