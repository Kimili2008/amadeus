from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from core.clock import FakeClock
from core.debounce import DebounceRunner, Debouncer
from core.events import EventKind

from tests.conftest import make_event


def deb(clock: FakeClock, window: float = 45, max_wait: float = 120) -> Debouncer:
    return Debouncer(clock, window_s=window, max_wait_s=max_wait)


def ev(clock: FakeClock, kind: EventKind = EventKind.TIMER, **payload):
    return make_event(kind, clock.now(), **payload)


def test_events_within_window_merge_into_one_batch(clock):
    d = deb(clock)
    d.add(ev(clock, label="a"))
    clock.advance(20)
    d.add(ev(clock, label="b"))
    clock.advance(44)
    assert d.poll() == []  # deadline is last event + 45 s
    clock.advance(1)
    [batch] = d.poll()
    assert [e.payload["label"] for e in batch.events] == ["a", "b"]
    assert batch.closed_at == clock.now() and not batch.flushed_immediately
    assert d.poll() == [] and d.pending == ()


def test_events_far_apart_form_separate_batches(clock):
    d = deb(clock)
    d.add(ev(clock, label="a"))
    clock.advance(45)
    [first] = d.poll()
    clock.advance(100)
    d.add(ev(clock, label="b"))
    clock.advance(45)
    [second] = d.poll()
    assert first.events[0].payload["label"] == "a"
    assert second.events[0].payload["label"] == "b"
    assert first.id != second.id


def test_max_wait_prevents_starvation(clock):
    d = deb(clock, window=45, max_wait=120)
    start = clock.now()
    batches = []
    for _ in range(20):  # an event every 30 s would extend a pure trailing window forever
        d.add(ev(clock))
        clock.advance(30)
        batches += d.poll()
    assert batches, "a constant stream must still be judged"
    assert (batches[0].closed_at - start).total_seconds() <= 120 + 30
    assert len(batches[0].events) == 4  # 0, 30, 60, 90 s


def test_deadline_and_empty_poll(clock):
    d = deb(clock)
    assert d.deadline() is None and d.poll() == [] and d.flush() == []
    d.add(ev(clock))
    assert (d.deadline() - clock.now()).total_seconds() == 45


def test_user_speech_flushes_immediately_with_pending_events(clock):
    d = deb(clock)
    d.add(ev(clock, label="timer"))
    clock.advance(5)
    d.add(ev(clock, EventKind.USER_SPEECH, text="hello"))
    [batch] = d.poll()
    assert batch.flushed_immediately and batch.has_user_speech
    assert [e.kind for e in batch.events] == [EventKind.TIMER, EventKind.USER_SPEECH]
    assert d.pending == ()


def test_batch_orders_events_by_creation_time(clock):
    d = deb(clock)
    late = ev(clock, label="late")
    clock.advance(1)
    early = make_event(EventKind.TIMER, clock.now() - timedelta(minutes=5), label="early")
    d.add(late)
    d.add(early)
    [batch] = d.flush()
    assert [e.payload["label"] for e in batch.events] == ["early", "late"]


def test_ready_batches_returned_oldest_first(clock):
    d = deb(clock)
    d.add(ev(clock, EventKind.USER_SPEECH, text="one"))
    clock.advance(1)
    d.add(ev(clock, EventKind.USER_SPEECH, text="two"))
    batches = d.poll()
    assert [b.events[0].payload["text"] for b in batches] == ["one", "two"]


def test_invalid_window_config(clock):
    with pytest.raises(ValueError):
        Debouncer(clock, window_s=60, max_wait_s=30)


def test_async_runner_hands_batches_to_handler(clock):
    d = deb(clock, window=10, max_wait=10)
    seen = []
    sleeps = []

    async def handler(batch):
        seen.append(batch)

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(seconds)
        if len(sleeps) >= 3:
            runner.stop()

    runner = DebounceRunner(d, handler, tick_s=5, sleep=fake_sleep)
    d.add(ev(clock))
    asyncio.run(runner.run())
    assert len(seen) == 1 and sleeps == [5, 5, 5]


def test_async_runner_accepts_sync_handler(clock):
    d = deb(clock, window=0, max_wait=0)
    seen = []
    runner = DebounceRunner(d, seen.append)
    d.add(ev(clock))
    assert asyncio.run(runner.run_once()) == 1 and len(seen) == 1
