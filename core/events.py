"""Events and event sources: calendar poller, timers, and user speech."""

from __future__ import annotations

import itertools
import json
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from core.clock import Clock, require_aware


class EventKind(StrEnum):
    CALENDAR = "calendar"
    TIMER = "timer"
    USER_SPEECH = "user_speech"
    SYSTEM = "system"
    ACTIVITY = "activity"  # what the user is doing on the computer (front app, idle)


@dataclass(frozen=True)
class Event:
    """Something that might make Amadeus speak."""

    kind: EventKind
    source: str
    created_at: datetime
    payload: dict[str, Any] = field(default_factory=dict)
    priority: int = 0
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def __post_init__(self) -> None:
        require_aware(self.created_at)
        object.__setattr__(self, "kind", EventKind(self.kind))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "source": self.source,
            "created_at": self.created_at.isoformat(),
            "priority": self.priority,
            "payload": self.payload,
        }


# --- Calendar -----------------------------------------------------------------


@dataclass(frozen=True)
class CalendarEntry:
    id: str
    title: str
    start: datetime
    end: datetime | None = None
    location: str | None = None
    all_day: bool = False
    calendar: str | None = None

    def __post_init__(self) -> None:
        require_aware(self.start)
        if self.end is not None:
            require_aware(self.end)

    def overlaps(self, start: datetime, end: datetime) -> bool:
        stop = self.end if self.end is not None and self.end > self.start else self.start
        return self.start < end and (stop > start or self.start >= start)


class CalendarSource(Protocol):
    """Anything that can list calendar entries starting within a horizon."""

    def upcoming(self, now: datetime, horizon: timedelta) -> list[CalendarEntry]: ...

    def between(self, start: datetime, end: datetime, *, now: datetime | None = None) -> list[CalendarEntry]: ...


class StubCalendar:
    """In-memory calendar, optionally loaded from a JSON file (list of entries)."""

    def __init__(self, entries: list[CalendarEntry] | None = None) -> None:
        self._entries = list(entries or [])

    def add(self, entry: CalendarEntry) -> None:
        self._entries.append(entry)

    @classmethod
    def from_dicts(cls, items: list[dict[str, Any]]) -> StubCalendar:
        entries = [
            CalendarEntry(
                id=str(item["id"]),
                title=str(item["title"]),
                start=datetime.fromisoformat(item["start"]),
                end=datetime.fromisoformat(item["end"]) if item.get("end") else None,
                location=item.get("location"),
            )
            for item in items
        ]
        return cls(entries)

    @classmethod
    def from_json(cls, path: str | Path) -> StubCalendar:
        return cls.from_dicts(json.loads(Path(path).read_text(encoding="utf-8")))

    def upcoming(self, now: datetime, horizon: timedelta) -> list[CalendarEntry]:
        found = [e for e in self._entries if now <= e.start <= now + horizon]
        return sorted(found, key=lambda e: e.start)

    def between(self, start: datetime, end: datetime, *, now: datetime | None = None) -> list[CalendarEntry]:
        return sorted((e for e in self._entries if e.overlaps(start, end)), key=lambda e: e.start)


class FileCalendar:
    """Read-only view of the snapshot Amadeus.app exports from EventKit (AMA-20).

    The app writes only the calendars the user ticked, so the core needs no calendar
    permission. Format (see CAL-REPORT.md): {"version": 1, "generated_at": iso,
    "status": "granted"|"denied"|"notDetermined"|..., "calendars": [{id,title,on}],
    "events": [{id,title,start,end,all_day,date?,location?,calendar,calendar_id}]}.

    A missing, corrupt, not-granted or stale (older than ``max_age_s``) snapshot means
    no events; each distinct problem is logged once. The file is re-parsed only when
    its mtime/size changes.
    """

    def __init__(self, path: str | Path, *, max_age_s: float = 900.0, warn: Any = None) -> None:
        self.path = Path(path).expanduser()
        self.max_age = timedelta(seconds=max_age_s)
        self._warn = warn if warn is not None else (lambda msg: print(f"warning: {msg}", file=sys.stderr))
        self._sig: tuple[float, int] | None = None
        self._entries: list[CalendarEntry] = []
        self._generated: datetime | None = None
        self.problem: str | None = "not loaded"
        self._logged: set[str] = set()

    def _note(self, problem: str | None) -> None:
        self.problem = problem
        if problem and problem not in self._logged:
            self._logged.add(problem)
            self._warn(f"calendar snapshot {self.path}: {problem}")

    def _load(self) -> None:
        try:
            st = self.path.stat()
        except OSError:
            self._sig, self._entries, self._generated = None, [], None
            self._note("missing (is Amadeus.app running with calendar access?)")
            return
        sig = (st.st_mtime, st.st_size)
        if sig == self._sig:
            return
        self._sig = sig
        try:
            self._entries, self._generated, status = parse_snapshot(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._entries, self._generated = [], None
            self._note(f"unreadable ({type(exc).__name__})")
            return
        if status != "granted":
            self._entries = []
        self._note(None if status == "granted" else f"calendar access is {status!r} in Amadeus.app")

    def entries(self, now: datetime) -> list[CalendarEntry]:
        """All entries in the snapshot, or [] if it is unusable at `now`."""
        self._load()
        if not self._entries or self._generated is None:
            return []
        if now - self._generated > self.max_age:
            self._note(f"stale (generated {self._generated.isoformat()})")
            return []
        if self.problem and self.problem.startswith("stale"):
            self.problem = None
        return self._entries

    def upcoming(self, now: datetime, horizon: timedelta) -> list[CalendarEntry]:
        # All-day entries never get a "starts in 10 minutes" reminder.
        found = [e for e in self.entries(now) if not e.all_day and now <= e.start <= now + horizon]
        return sorted(found, key=lambda e: e.start)

    def between(self, start: datetime, end: datetime, *, now: datetime | None = None) -> list[CalendarEntry]:
        found = [e for e in self.entries(now or start) if e.overlaps(start, end)]
        return sorted(found, key=lambda e: (not e.all_day, e.start))


def parse_snapshot(text: str) -> tuple[list[CalendarEntry], datetime | None, str]:
    """Snapshot JSON -> (entries, generated_at, status). Bad single events are skipped."""
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("snapshot must be an object")
    generated = datetime.fromisoformat(data["generated_at"]) if data.get("generated_at") else None
    if generated is not None:
        require_aware(generated)
    status = str(data.get("status", "unknown"))
    entries: list[CalendarEntry] = []
    for item in data.get("events") or []:
        try:
            start = datetime.fromisoformat(item["start"])
            end = datetime.fromisoformat(item["end"]) if item.get("end") else None
            entries.append(
                CalendarEntry(
                    id=str(item.get("id") or f"{item['title']}@{item['start']}"),
                    title=str(item.get("title") or "(no title)"),
                    start=start, end=end, location=item.get("location") or None,
                    all_day=bool(item.get("all_day", False)), calendar=item.get("calendar") or None,
                )
            )  # fmt: skip
        except (KeyError, TypeError, ValueError):
            continue
    return entries, generated, status


class CalendarPoller:
    """Polls a calendar and emits one event per (entry, lead time) when its window opens.

    An entry fires for lead time L when ``start - L <= now < start``. Each pair fires
    at most once, so polling every minute never repeats a reminder.
    """

    def __init__(
        self,
        calendar: CalendarSource,
        clock: Clock,
        *,
        lead_times_min: list[int] | tuple[int, ...] = (10,),
        interval_s: float = 60.0,
    ) -> None:
        if not lead_times_min:
            raise ValueError("at least one lead time is required")
        self.calendar = calendar
        self.clock = clock
        self.lead_times = sorted({timedelta(minutes=m) for m in lead_times_min}, reverse=True)
        self.interval = timedelta(seconds=interval_s)
        self._fired: set[tuple[str, timedelta]] = set()
        self._last_poll: datetime | None = None

    def due(self) -> bool:
        return self._last_poll is None or self.clock.now() - self._last_poll >= self.interval

    def tick(self) -> list[Event]:
        """Poll only if the interval has elapsed."""
        return self.poll() if self.due() else []

    def poll(self) -> list[Event]:
        now = self.clock.now()
        self._last_poll = now
        events: list[Event] = []
        for entry in self.calendar.upcoming(now, self.lead_times[0]):
            # Only the tightest lead time whose window is open fires on this poll;
            # wider ones that were missed are marked as fired to avoid a burst.
            open_leads = [lead for lead in self.lead_times if entry.start - lead <= now < entry.start]
            if not open_leads:
                continue
            tightest = open_leads[-1]
            key = (entry.id, tightest)
            if key in self._fired:
                continue
            self._fired.update((entry.id, lead) for lead in open_leads)
            events.append(
                Event(
                    kind=EventKind.CALENDAR,
                    source="calendar",
                    created_at=now,
                    priority=1,
                    payload={
                        "entry_id": entry.id,
                        "title": entry.title,
                        "start": entry.start.isoformat(),
                        "location": entry.location,
                        "lead_min": int(tightest.total_seconds() // 60),
                        "minutes_until_start": round((entry.start - now).total_seconds() / 60),
                    },
                )
            )
        return events


# --- Timers -------------------------------------------------------------------


@dataclass
class _Timer:
    id: str
    label: str
    next_at: datetime
    every: timedelta | None
    payload: dict[str, Any]


class TimerSource:
    """One-shot and repeating timers, checked on each tick."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._timers: dict[str, _Timer] = {}
        self._ids = itertools.count(1)

    def once(self, at: datetime, label: str, payload: dict[str, Any] | None = None) -> str:
        return self._add(require_aware(at), None, label, payload)

    def every(
        self,
        interval: timedelta,
        label: str,
        *,
        start: datetime | None = None,
        payload: dict[str, Any] | None = None,
    ) -> str:
        if interval <= timedelta(0):
            raise ValueError("repeating timer interval must be positive")
        first = require_aware(start) if start else self.clock.now() + interval
        return self._add(first, interval, label, payload)

    def cancel(self, timer_id: str) -> bool:
        return self._timers.pop(timer_id, None) is not None

    def _add(self, at: datetime, every: timedelta | None, label: str, payload: dict[str, Any] | None) -> str:
        timer_id = f"timer-{next(self._ids)}"
        self._timers[timer_id] = _Timer(timer_id, label, at, every, dict(payload or {}))
        return timer_id

    def tick(self) -> list[Event]:
        now = self.clock.now()
        events: list[Event] = []
        for timer in sorted(self._timers.values(), key=lambda t: t.next_at):
            if timer.next_at > now:
                continue
            events.append(
                Event(
                    kind=EventKind.TIMER,
                    source="timer",
                    created_at=now,
                    payload={"timer_id": timer.id, "label": timer.label, **timer.payload},
                )
            )
            if timer.every is None:
                del self._timers[timer.id]
            else:
                # Skip missed occurrences (e.g. after sleep) instead of firing a burst.
                while timer.next_at <= now:
                    timer.next_at += timer.every
        return events


# --- User speech --------------------------------------------------------------


class UserSpeechSource:
    """Push-in queue of transcribed user utterances (from ASR or a text box).

    User speech is a direct request, so the debouncer flushes it immediately
    instead of waiting out the merge window (see core.debounce).
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._pending: list[Event] = []

    def push(self, text: str) -> Event:
        text = text.strip()
        if not text:
            raise ValueError("empty utterance")
        event = Event(
            kind=EventKind.USER_SPEECH,
            source="asr",
            created_at=self.clock.now(),
            priority=10,
            payload={"text": text},
        )
        self._pending.append(event)
        return event

    def tick(self) -> list[Event]:
        events, self._pending = self._pending, []
        return events
