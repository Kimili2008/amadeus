"""Time zone resolution: follow the system zone by default, or use an explicit IANA name.

`timezone: system` (also `auto` / `local`) in config/amadeus.yaml means "whatever this Mac is set to
right now". The system zone is detected at runtime (TZ, then the /etc/localtime symlink) and
re-detected every few seconds, so travelling or changing the zone in System Settings needs no edit.
An explicit IANA name (`Europe/Paris`) is used as written.

`LiveZone` is a tzinfo that re-resolves itself, so objects that captured it at start-up (agenda,
memory, lights-out, speech log, phone) follow a change of the setting or of the system zone live.
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

FALLBACK_TIMEZONE = "Europe/London"
SYSTEM_VALUES = frozenset({"system", "auto", "local"})
LOCALTIME_PATH = "/etc/localtime"
_ZONEINFO_TAIL = re.compile(r"zoneinfo[^/]*/(.+)$")


def is_system(value: str | None) -> bool:
    return value is None or value.strip().lower() in SYSTEM_VALUES or not value.strip()


def is_valid_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def _detect_tzlocal() -> str | None:
    try:
        from tzlocal import get_localzone_name

        name = get_localzone_name()
        if name and is_valid_zone(name):
            return name
    except Exception:  # noqa: BLE001
        pass
    return None


def detect_system_timezone(env: dict[str, str] | None = None, localtime: str = LOCALTIME_PATH) -> str:
    """IANA name of this machine's zone: $TZ, /etc/localtime symlink, tzlocal (Windows), else Europe/London."""
    env = os.environ if env is None else env
    tz = (env.get("TZ") or "").strip().lstrip(":")
    if tz and is_valid_zone(tz):
        return tz
    try:
        target = os.path.realpath(localtime)
    except OSError:
        target = ""
    m = _ZONEINFO_TAIL.search(target)
    if m and is_valid_zone(m.group(1)):
        return m.group(1)
    local_name = _detect_tzlocal()
    if local_name:
        return local_name
    return FALLBACK_TIMEZONE


def resolve_timezone(setting: str | None) -> str:
    """Setting (`system`/`auto` or an IANA name) -> a valid IANA name. Never raises."""
    if is_system(setting):
        return detect_system_timezone()
    name = str(setting).strip()
    return name if is_valid_zone(name) else detect_system_timezone()


class ConfigTimezoneSource:
    """Reads the top-level `timezone:` of a config file, re-reading only when its mtime changes.
    An unreadable or broken file keeps the last good value."""

    def __init__(self, path: str | Path, initial: str = "system") -> None:
        self.path = Path(path)
        self._value = initial
        self._mtime: float | None = None

    def __call__(self) -> str:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return self._value
        if mtime != self._mtime:
            try:
                data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
                raw = data.get("timezone") if isinstance(data, dict) else None
                value = "system" if raw is None else str(raw).strip()
                if is_system(value) or is_valid_zone(value):
                    self._value = value
                self._mtime = mtime
            except (OSError, yaml.YAMLError):
                pass
        return self._value


class LiveZone(ZoneInfo):
    """A tzinfo that follows `source()` (the raw setting) and the system zone, re-checked every `ttl_s`."""

    def __new__(cls, source: Callable[[], str], ttl_s: float = 3.0) -> LiveZone:  # type: ignore[override]
        return super().__new__(cls, "UTC")

    def __init__(self, source: Callable[[], str], ttl_s: float = 3.0) -> None:
        self._source = source
        self._ttl = ttl_s
        self._checked = -1e18
        self._name = FALLBACK_TIMEZONE
        self._zone = ZoneInfo(FALLBACK_TIMEZONE)

    def _current(self) -> ZoneInfo:
        now = time.monotonic()
        if now - self._checked >= self._ttl:
            self._checked = now
            name = resolve_timezone(self._source())
            if name != self._name:
                self._name, self._zone = name, ZoneInfo(name)
        return self._zone

    @property
    def key(self) -> str:  # type: ignore[override]
        self._current()
        return self._name

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return self._current().utcoffset(dt)

    def dst(self, dt: datetime | None) -> timedelta | None:
        return self._current().dst(dt)

    def tzname(self, dt: datetime | None) -> str | None:
        return self._current().tzname(dt)

    def fromutc(self, dt: datetime) -> datetime:
        z = self._current()
        return z.fromutc(dt.replace(tzinfo=z)).replace(tzinfo=self)

    def __repr__(self) -> str:
        return f"LiveZone({self.key!r})"

    __str__ = __repr__
