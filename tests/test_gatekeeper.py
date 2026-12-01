from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest

from core.clock import FakeClock
from core.config import GatekeeperConfig, QuietHours
from core.events import EventKind
from core.gatekeeper import Gatekeeper, Reason
from core.speech_log import RecordKind, SpeechLog, SpeechRecord

from tests.conftest import LONDON, UTC, make_batch, make_event


def gk(log: SpeechLog, clock: FakeClock, **cfg) -> Gatekeeper:
    cfg.setdefault("quiet_hours", QuietHours(enabled=False))
    return Gatekeeper.from_config(GatekeeperConfig(**cfg), log, clock)


def timer_batch(clock: FakeClock):
    return make_batch(make_event(EventKind.TIMER, clock.now(), label="stretch"))


def speech_batch(clock: FakeClock):
    return make_batch(make_event(EventKind.USER_SPEECH, clock.now(), text="hi"))


def spoke(log: SpeechLog, at: datetime, proactive: bool = True) -> None:
    log.append(SpeechRecord(ts=at, kind=RecordKind.SPOKE, message="[neutral] Hi.", proactive=proactive))


def test_allows_when_nothing_blocks(log, clock):
    d = gk(log, clock).decide(timer_batch(clock))
    assert d.allowed and d.reasons == (Reason.ALLOWED,) and d.proactive
    assert log.today(clock.now()) == []


def test_manual_dnd_blocks_and_logs(log, clock):
    g = gk(log, clock, manual_dnd=True)
    batch = timer_batch(clock)
    d = g.decide(batch)
    assert not d.allowed and Reason.MANUAL_DND in d.reasons
    [rec] = log.today(clock.now())
    assert rec.kind is RecordKind.BLOCKED
    assert rec.reason == "manual_dnd"
    assert rec.event_ids == batch.event_ids
    assert "timer:stretch" in rec.message


def test_focus_mode_toggle_at_runtime(log, clock):
    g = gk(log, clock)
    g.state.focus_mode = True
    assert g.decide(timer_batch(clock)).reasons == (Reason.FOCUS_MODE,)
    g.state.focus_mode = False
    assert g.decide(timer_batch(clock)).allowed


def test_multiple_reasons_reported(log, clock):
    d = gk(log, clock, manual_dnd=True, focus_mode=True).evaluate(timer_batch(clock))
    assert set(d.reasons) == {Reason.MANUAL_DND, Reason.FOCUS_MODE}
    assert d.reason_text == "manual_dnd,focus_mode"


@pytest.mark.parametrize(
    ("hh", "mm", "blocked"),
    [(23, 29, False), (23, 30, True), (0, 0, True), (3, 15, True), (7, 29, True), (7, 30, False), (12, 0, False)],
)
def test_quiet_hours_cross_midnight(log, hh, mm, blocked):
    clock = FakeClock(datetime(2026, 12, 1, hh, mm, tzinfo=LONDON))
    g = gk(log, clock, quiet_hours=QuietHours(start="23:30", end="07:30"))
    d = g.evaluate(timer_batch(clock))
    assert (Reason.QUIET_HOURS in d.reasons) is blocked


def test_quiet_hours_use_local_time_not_utc(log):
    # 23:45 London in summer is 22:45 UTC: must be blocked.
    clock = FakeClock(datetime(2026, 7, 1, 22, 45, tzinfo=UTC))
    g = gk(log, clock, quiet_hours=QuietHours(start="23:30", end="07:30"))
    assert Reason.QUIET_HOURS in g.evaluate(timer_batch(clock)).reasons


def test_quiet_hours_same_day_window_and_disabled():
    q = QuietHours(start="13:00", end="14:00")
    assert q.contains(time(13, 30)) and not q.contains(time(14, 0))
    assert not QuietHours(enabled=False).contains(time(0, 0))
    assert not QuietHours(start="10:00", end="10:00").contains(time(10, 0))


def test_quiet_hours_reject_bad_format():
    with pytest.raises(ValueError):
        QuietHours(start="7:30")


def test_daily_cap(log, clock):
    g = gk(log, clock, daily_proactive_cap=2, min_interval_min=0)
    spoke(log, clock.now() - timedelta(hours=3))
    assert g.evaluate(timer_batch(clock)).allowed
    spoke(log, clock.now() - timedelta(hours=2))
    d = g.decide(timer_batch(clock))
    assert not d.allowed and d.reasons == (Reason.DAILY_CAP,)
    assert d.spoken_today == 2 and d.cap == 2


def test_min_interval(log, clock):
    g = gk(log, clock, min_interval_min=30)
    spoke(log, clock.now() - timedelta(minutes=29))
    assert g.evaluate(timer_batch(clock)).reasons == (Reason.MIN_INTERVAL,)
    clock.advance(minutes=1)
    assert g.evaluate(timer_batch(clock)).allowed


def test_user_speech_bypasses_everything_and_is_not_counted(log, clock):
    g = gk(log, clock, manual_dnd=True, focus_mode=True, daily_proactive_cap=0,
           quiet_hours=QuietHours(start="00:00", end="23:59"))  # fmt: skip
    d = g.decide(speech_batch(clock))
    assert d.allowed and d.reasons == (Reason.USER_SPEECH,) and not d.proactive
    # replies logged as non-proactive do not use up the proactive cap
    g2 = gk(log, clock, daily_proactive_cap=1, min_interval_min=0)
    spoke(log, clock.now(), proactive=False)
    assert g2.evaluate(timer_batch(clock)).allowed


def test_user_speech_can_be_configured_to_count_and_obey_rules(log, clock):
    g = gk(log, clock, daily_proactive_cap=1, min_interval_min=0,
           user_speech_counts_toward_cap=True, user_speech_bypasses_rules=False)  # fmt: skip
    spoke(log, clock.now() - timedelta(hours=1), proactive=False)
    assert g.evaluate(timer_batch(clock)).reasons == (Reason.DAILY_CAP,)
    g.state.manual_dnd = True
    d = g.evaluate(speech_batch(clock))
    assert not d.allowed and Reason.MANUAL_DND in d.reasons and not d.proactive


def test_counts_survive_restart(config, clock):
    log1 = SpeechLog(config.resolve(config.paths.log_dir), config.tz)
    spoke(log1, clock.now() - timedelta(hours=4))
    spoke(log1, clock.now() - timedelta(hours=2))
    # "restart": brand-new objects reading the same directory
    log2 = SpeechLog(config.resolve(config.paths.log_dir), config.tz)
    g = gk(log2, clock, daily_proactive_cap=2)
    assert g.evaluate(timer_batch(clock)).reasons == (Reason.DAILY_CAP,)


def test_blocked_and_failed_records_do_not_count(log, clock):
    for kind in (RecordKind.BLOCKED, RecordKind.SILENT, RecordKind.VALIDATION_FAILED, RecordKind.LLM_ERROR):
        log.append(SpeechRecord(ts=clock.now(), kind=kind, proactive=True))
    assert gk(log, clock, daily_proactive_cap=1).evaluate(timer_batch(clock)).allowed


def test_day_rollover_in_london_not_utc(log):
    # 2026-06-01 23:30 UTC is already 00:30 on 2 June in London (BST).
    clock = FakeClock(datetime(2026, 6, 1, 22, 0, tzinfo=UTC))  # 23:00 BST, 1 June
    g = gk(log, clock, daily_proactive_cap=1, min_interval_min=0)
    spoke(log, clock.now())
    assert g.evaluate(timer_batch(clock)).reasons == (Reason.DAILY_CAP,)
    clock.set(datetime(2026, 6, 1, 23, 30, tzinfo=UTC))  # 00:30 BST, 2 June
    assert g.evaluate(timer_batch(clock)).allowed


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # spring forward: clocks jump 01:00 GMT -> 02:00 BST on 29 March 2026
        (datetime(2026, 3, 28, 23, 50, tzinfo=UTC), datetime(2026, 3, 29, 0, 10, tzinfo=UTC)),
        # fall back: 02:00 BST -> 01:00 GMT on 25 October 2026; 23:10 UTC on the 24th is 00:10 BST
        (datetime(2026, 10, 24, 22, 50, tzinfo=UTC), datetime(2026, 10, 24, 23, 10, tzinfo=UTC)),
    ],
)
def test_day_rollover_across_dst_boundaries(log, before, after):
    clock = FakeClock(before)
    g = gk(log, clock, daily_proactive_cap=1, min_interval_min=0)
    spoke(log, before)
    assert not g.evaluate(timer_batch(clock)).allowed
    clock.set(after)
    assert log.local_day(after) == log.local_day(before) + timedelta(days=1)
    assert g.evaluate(timer_batch(clock)).allowed


def test_dst_fallback_day_has_25_hours_and_one_log_file(log):
    # Both 01:30 occurrences on 25 Oct 2026 belong to the same London day.
    first = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 01:30 BST
    second = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 01:30 GMT
    spoke(log, first)
    spoke(log, second)
    assert len(log.today(second)) == 2
    assert log.path_for(log.local_day(first)).name == "2026-10-25.jsonl"


def test_min_interval_spans_midnight(log):
    clock = FakeClock(datetime(2026, 12, 1, 23, 50, tzinfo=LONDON))
    spoke(log, clock.now())
    clock.set(datetime(2026, 12, 2, 0, 5, tzinfo=LONDON))
    g = gk(log, clock, min_interval_min=30)
    # The cap resets at midnight but the minimum interval still applies across it.
    assert g.evaluate(timer_batch(clock)).reasons == (Reason.MIN_INTERVAL,)
    clock.advance(minutes=16)
    assert g.evaluate(timer_batch(clock)).allowed
