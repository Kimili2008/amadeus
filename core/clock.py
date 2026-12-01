"""Injectable clocks so every time-dependent component is deterministic in tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol


class Clock(Protocol):
    """Source of the current time. Always returns a timezone-aware datetime."""

    def now(self) -> datetime: ...


class SystemClock:
    """Real wall clock (UTC)."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FakeClock:
    """Manually advanced clock for tests and simulations."""

    def __init__(self, start: datetime) -> None:
        require_aware(start)
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float = 0.0, **kwargs: float) -> datetime:
        """Move time forward by `seconds` (plus any timedelta keyword args)."""
        delta = timedelta(seconds=seconds, **kwargs)
        if delta < timedelta(0):
            raise ValueError("FakeClock cannot go backwards")
        self._now += delta
        return self._now

    def set(self, when: datetime) -> None:
        require_aware(when)
        if when < self._now:
            raise ValueError("FakeClock cannot go backwards")
        self._now = when


def require_aware(dt: datetime) -> datetime:
    """Raise if `dt` is naive; returns it unchanged otherwise."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"datetime must be timezone-aware: {dt!r}")
    return dt
