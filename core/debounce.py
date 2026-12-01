"""Event debouncing: merge bursts of events into one batch judged once.

Rules (pure, tick-driven logic; the clock is injected):

* A batch opens on its first event. Each new event pushes the deadline to
  ``last_event + window`` (trailing debounce), but never past
  ``first_event + max_wait`` so a constant stream cannot starve judgment.
* Kinds listed in ``immediate_kinds`` (default: user speech) flush at once.
  Pending proactive events are folded into that same batch, so Amadeus can
  mention them in her reply instead of speaking twice in a row.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core.clock import Clock
from core.events import Event, EventKind


@dataclass(frozen=True)
class EventBatch:
    events: tuple[Event, ...]
    opened_at: datetime
    closed_at: datetime
    flushed_immediately: bool = False
    id: str = field(default_factory=lambda: "batch-" + uuid.uuid4().hex[:10])

    @property
    def event_ids(self) -> list[str]:
        return [e.id for e in self.events]

    @property
    def kinds(self) -> set[EventKind]:
        return {e.kind for e in self.events}

    @property
    def has_user_speech(self) -> bool:
        return EventKind.USER_SPEECH in self.kinds


class Debouncer:
    def __init__(
        self,
        clock: Clock,
        *,
        window_s: float = 45.0,
        max_wait_s: float = 120.0,
        immediate_kinds: Iterable[EventKind] = (EventKind.USER_SPEECH,),
    ) -> None:
        if window_s < 0 or max_wait_s < window_s:
            raise ValueError("need 0 <= window_s <= max_wait_s")
        self.clock = clock
        self.window = timedelta(seconds=window_s)
        self.max_wait = timedelta(seconds=max_wait_s)
        self.immediate_kinds = frozenset(immediate_kinds)
        self._pending: list[Event] = []
        self._opened_at: datetime | None = None
        self._last_at: datetime | None = None
        self._ready: list[EventBatch] = []

    @property
    def pending(self) -> tuple[Event, ...]:
        return tuple(self._pending)

    def deadline(self) -> datetime | None:
        if self._opened_at is None or self._last_at is None:
            return None
        return min(self._last_at + self.window, self._opened_at + self.max_wait)

    def add(self, event: Event) -> None:
        now = self.clock.now()
        if self._opened_at is None:
            self._opened_at = now
        self._last_at = now
        self._pending.append(event)
        if event.kind in self.immediate_kinds:
            self._close(now, immediate=True)

    def add_many(self, events: Iterable[Event]) -> None:
        for event in events:
            self.add(event)

    def poll(self) -> list[EventBatch]:
        """Return batches that are ready (closed), oldest first."""
        now = self.clock.now()
        deadline = self.deadline()
        if deadline is not None and now >= deadline:
            self._close(now, immediate=False)
        ready, self._ready = self._ready, []
        return ready

    def flush(self) -> list[EventBatch]:
        """Force-close any pending batch (e.g. on shutdown)."""
        if self._pending:
            self._close(self.clock.now(), immediate=False)
        return self.poll()

    def _close(self, now: datetime, *, immediate: bool) -> None:
        assert self._opened_at is not None
        events = tuple(sorted(self._pending, key=lambda e: e.created_at))  # stable sort
        self._ready.append(EventBatch(events, self._opened_at, now, immediate))
        self._pending = []
        self._opened_at = None
        self._last_at = None


class DebounceRunner:
    """Optional asyncio loop: feed events in, hand ready batches to a handler."""

    def __init__(
        self,
        debouncer: Debouncer,
        handler: Callable[[EventBatch], Awaitable[None] | None],
        *,
        tick_s: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.debouncer = debouncer
        self.handler = handler
        self.tick_s = tick_s
        self._sleep = sleep
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run_once(self) -> int:
        batches = self.debouncer.poll()
        for batch in batches:
            result = self.handler(batch)
            if asyncio.iscoroutine(result):
                await result
        return len(batches)

    async def run(self) -> None:
        while not self._stop.is_set():
            await self.run_once()
            await self._sleep(self.tick_s)
