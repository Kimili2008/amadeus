"""macOS activity event sources: front app / window title, and idle time.

Both poll cheap system tools (no extra Python dependencies) and feed the normal
debouncer + gatekeeper, so they never make Amadeus speak by themselves:

* FrontAppSource: `lsappinfo` for the frontmost app (no permission needed) and,
  optionally, `osascript` + System Events for the front window title (needs the
  terminal app to have Accessibility permission; without it titles are skipped).
  An event fires only after the same app/title has stayed in front for `dwell_s`,
  so quick switching produces nothing.
* IdleSource: `ioreg` HIDIdleTime. Fires once when the user comes back after being
  away for at least `threshold_s` (nothing fires while she is away).

Probes are injectable so tests run offline on any OS.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta

from core.clock import Clock
from core.events import Event, EventKind

TITLE_MAX = 120
_LSAPP_NAME = re.compile(r'"(?:LSDisplayName|name)"\s*=\s*"([^"]*)"')
_IDLE_NS = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')
_TITLE_SCRIPT = (
    'tell application "System Events" to tell (first application process whose frontmost is true) '
    "to get name of front window"
)


def _run(cmd: list[str], timeout: float = 3.0) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def front_app_name(run: Callable[[list[str]], str | None] = _run) -> str | None:
    asn = (run(["lsappinfo", "front"]) or "").strip()
    if not asn:
        return None
    m = _LSAPP_NAME.search(run(["lsappinfo", "info", "-only", "name", asn]) or "")
    return m.group(1) if m else None


def front_window_title(run: Callable[[list[str]], str | None] = _run) -> str | None:
    out = run(["osascript", "-e", _TITLE_SCRIPT])
    title = (out or "").strip()
    return title or None


def idle_seconds(run: Callable[[list[str]], str | None] = _run) -> float | None:
    m = _IDLE_NS.search(run(["ioreg", "-c", "IOHIDSystem", "-d", "4", "-r", "-k", "HIDIdleTime"]) or "")
    return int(m.group(1)) / 1e9 if m else None


class _Polled:
    def __init__(self, clock: Clock, interval_s: float) -> None:
        self.clock = clock
        self.interval = timedelta(seconds=interval_s)
        self._last_poll: datetime | None = None

    def tick(self) -> list[Event]:
        now = self.clock.now()
        if self._last_poll is not None and now - self._last_poll < self.interval:
            return []
        self._last_poll = now
        return self.poll(now)

    def poll(self, now: datetime) -> list[Event]:  # pragma: no cover - abstract
        raise NotImplementedError


class FrontAppSource(_Polled):
    def __init__(
        self,
        clock: Clock,
        *,
        interval_s: float = 10.0,
        dwell_s: float = 180.0,
        include_window_titles: bool = True,
        emit_on_title_change: bool = True,
        ignore_apps: Iterable[str] = (),
        app_probe: Callable[[], str | None] = front_app_name,
        title_probe: Callable[[], str | None] = front_window_title,
        max_title_failures: int = 3,
    ) -> None:
        super().__init__(clock, interval_s)
        self.dwell = timedelta(seconds=dwell_s)
        self.include_titles = include_window_titles
        self.emit_on_title_change = emit_on_title_change and include_window_titles
        self.ignore = {a.lower() for a in ignore_apps}
        self.app_probe = app_probe
        self.title_probe = title_probe
        self.max_title_failures = max_title_failures
        self._title_failures = 0
        self._current: tuple[str, str | None] | None = None
        self._since: datetime | None = None
        self._emitted_key: tuple[str, str | None] | None = None
        self._emitted_app: str | None = None

    def _title(self) -> str | None:
        if not self.include_titles or self._title_failures >= self.max_title_failures:
            return None
        title = self.title_probe()
        if title is None:
            self._title_failures += 1  # no Accessibility permission, or no window
        else:
            self._title_failures = 0
        return title[:TITLE_MAX] if title else None

    def _key(self, cur: tuple[str, str | None]) -> tuple[str, str | None]:
        return cur if self.emit_on_title_change else (cur[0], None)

    def poll(self, now: datetime) -> list[Event]:
        app = self.app_probe()
        if not app:
            return []
        cur = (app, self._title())
        if self._current is None or self._key(cur) != self._key(self._current):
            self._current, self._since = cur, now
            return []
        self._current = cur  # keep the freshest title for the payload
        assert self._since is not None
        if now - self._since < self.dwell or self._key(cur) == self._emitted_key:
            return []
        self._emitted_key = self._key(cur)
        previous, self._emitted_app = self._emitted_app, app
        if app.lower() in self.ignore:
            return []
        payload: dict[str, object] = {
            "type": "front_app",
            "app": app,
            "in_front_for_min": round((now - self._since).total_seconds() / 60, 1),
        }
        if cur[1]:
            payload["window_title"] = cur[1]
        if previous and previous != app:
            payload["previous_app"] = previous
        return [Event(kind=EventKind.ACTIVITY, source="front_app", created_at=now, payload=payload)]


class IdleSource(_Polled):
    def __init__(
        self,
        clock: Clock,
        *,
        interval_s: float = 15.0,
        threshold_s: float = 600.0,
        resume_below_s: float = 30.0,
        probe: Callable[[], float | None] = idle_seconds,
    ) -> None:
        super().__init__(clock, interval_s)
        self.threshold = threshold_s
        self.resume_below = resume_below_s
        self.probe = probe
        self._away_since: datetime | None = None

    @property
    def away(self) -> bool:
        return self._away_since is not None

    def poll(self, now: datetime) -> list[Event]:
        idle = self.probe()
        if idle is None:
            return []
        if self._away_since is None:
            if idle >= self.threshold:
                self._away_since = now - timedelta(seconds=idle)
            return []
        if idle >= self.resume_below:
            return []
        away_min = round((now - timedelta(seconds=idle) - self._away_since).total_seconds() / 60)
        self._away_since = None
        payload = {"type": "returned_after_away", "away_min": away_min}
        return [Event(kind=EventKind.ACTIVITY, source="idle", created_at=now, payload=payload)]
