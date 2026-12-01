from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from core.clock import FakeClock, SystemClock
from core.events import CalendarEntry, CalendarPoller, Event, EventKind, StubCalendar, TimerSource, UserSpeechSource

from tests.conftest import LONDON


def entry(clock: FakeClock, minutes: float, eid: str = "e1") -> CalendarEntry:
    return CalendarEntry(id=eid, title="Analog Circuits", start=clock.now() + timedelta(minutes=minutes), location="2.14")


def test_event_requires_aware_time():
    with pytest.raises(ValueError):
        Event(kind=EventKind.TIMER, source="t", created_at=datetime(2026, 1, 1))
    e = Event(kind="calendar", source="t", created_at=datetime(2026, 1, 1, tzinfo=LONDON))
    assert e.kind is EventKind.CALENDAR and e.to_dict()["kind"] == "calendar"


def test_clocks():
    assert SystemClock().now().tzinfo is not None
    c = FakeClock(datetime(2026, 1, 1, tzinfo=LONDON))
    with pytest.raises(ValueError):
        c.advance(-1)
    with pytest.raises(ValueError):
        c.set(datetime(2025, 1, 1, tzinfo=LONDON))
    with pytest.raises(ValueError):
        FakeClock(datetime(2026, 1, 1))


def test_poller_fires_once_when_lead_window_opens(clock):
    cal = StubCalendar([entry(clock, 15)])
    poller = CalendarPoller(cal, clock, lead_times_min=[10], interval_s=60)
    fired = []
    for _ in range(20):  # poll every minute for 20 minutes
        fired += poller.tick()
        clock.advance(60)
    assert len(fired) == 1
    payload = fired[0].payload
    assert payload["entry_id"] == "e1" and payload["lead_min"] == 10 and payload["minutes_until_start"] == 10
    assert fired[0].kind is EventKind.CALENDAR


def test_poller_respects_interval(clock):
    poller = CalendarPoller(StubCalendar([entry(clock, 5)]), clock, interval_s=60)
    assert poller.tick()  # first poll is always due
    clock.advance(30)
    assert not poller.due() and poller.tick() == []
    clock.advance(30)
    assert poller.due()


def test_poller_multiple_lead_times_each_fire_once(clock):
    poller = CalendarPoller(StubCalendar([entry(clock, 35)]), clock, lead_times_min=[30, 10])
    fired = []
    for _ in range(40):
        fired += poller.tick()
        clock.advance(60)
    assert [e.payload["lead_min"] for e in fired] == [30, 10]


def test_poller_late_start_skips_missed_wider_lead(clock):
    # Laptop woke up 8 minutes before the entry: only the 10-minute reminder fires.
    poller = CalendarPoller(StubCalendar([entry(clock, 8)]), clock, lead_times_min=[30, 10])
    fired = poller.poll()
    clock.advance(60)
    fired += poller.poll()
    assert [e.payload["lead_min"] for e in fired] == [10]


def test_poller_ignores_started_and_distant_entries(clock):
    cal = StubCalendar([entry(clock, -1, "past"), entry(clock, 120, "far")])
    assert CalendarPoller(cal, clock).poll() == []


def test_poller_distinct_entries_fire_separately(clock):
    cal = StubCalendar([entry(clock, 5, "a"), entry(clock, 7, "b")])
    fired = CalendarPoller(cal, clock).poll()
    assert sorted(e.payload["entry_id"] for e in fired) == ["a", "b"]


def test_poller_requires_lead_time(clock):
    with pytest.raises(ValueError):
        CalendarPoller(StubCalendar(), clock, lead_times_min=[])


def test_stub_calendar_from_json(tmp_path, clock):
    path = tmp_path / "cal.json"
    path.write_text(json.dumps([
        {"id": 1, "title": "Seminar", "start": "2026-12-01T12:05:00+00:00", "end": "2026-12-01T13:00:00+00:00"},
        {"id": 2, "title": "Later", "start": "2026-12-01T18:00:00+00:00"},
    ]))  # fmt: skip
    cal = StubCalendar.from_json(path)
    cal.add(entry(clock, 1, "x"))
    assert [e.id for e in cal.upcoming(clock.now(), timedelta(minutes=10))] == ["x", "1"]
    with pytest.raises(ValueError):
        CalendarEntry(id="n", title="naive", start=datetime(2026, 1, 1))


def test_one_shot_timer(clock):
    timers = TimerSource(clock)
    timers.once(clock.now() + timedelta(minutes=5), "tea", {"note": "green"})
    assert timers.tick() == []
    clock.advance(minutes=5)
    [e] = timers.tick()
    assert e.kind is EventKind.TIMER and e.payload["label"] == "tea" and e.payload["note"] == "green"
    clock.advance(minutes=5)
    assert timers.tick() == []


def test_repeating_timer_skips_missed_occurrences(clock):
    timers = TimerSource(clock)
    timers.every(timedelta(minutes=10), "hydrate")
    clock.advance(minutes=10)
    assert len(timers.tick()) == 1
    clock.advance(minutes=35)  # asleep through three occurrences
    assert len(timers.tick()) == 1
    clock.advance(minutes=5)
    assert len(timers.tick()) == 1


def test_timer_cancel_and_validation(clock):
    timers = TimerSource(clock)
    tid = timers.every(timedelta(minutes=1), "x", start=clock.now())
    assert timers.cancel(tid) and not timers.cancel(tid)
    clock.advance(minutes=1)
    assert timers.tick() == []
    with pytest.raises(ValueError):
        timers.every(timedelta(0), "bad")


def test_user_speech_source(clock):
    src = UserSpeechSource(clock)
    e = src.push("  hello there ")
    assert e.payload["text"] == "hello there" and e.kind is EventKind.USER_SPEECH
    assert src.tick() == [e] and src.tick() == []
    with pytest.raises(ValueError):
        src.push("   ")
