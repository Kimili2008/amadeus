"""Feature #11 lights out: policy timing, Gatekeeper count/state, persistence, debug route."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from core.actions import DELIVERED, Action, ActionAudit, ActionDispatcher
from core.app import Runtime, build_pipeline
from core.clock import FakeClock
from core.config import GatekeeperConfig, LightsOutConfig, QuietHours
from core.debounce import Debouncer
from core.events import Event, EventKind
from core.gatekeeper import Gatekeeper, LightsOutLedger, Reason
from core.hub import Hub, post_to_hub
from core.lights_out import LightsOutPolicy, next_end, night_key
from core.llm.fake import FakeLLM
from core.pipeline import ListSink, Outcome, PipelineResult
from core.speech_log import SpeechLog

from tests.conftest import LONDON, make_batch, make_config, make_event

LINE = '{"should_speak": true, "message": "[anger] It is late. Go to sleep, idiot."}'
SILENT = '{"should_speak": false, "message": ""}'


class Recorder:
    """An ActionTarget that remembers what it got."""

    def __init__(self, name: str = "browser") -> None:
        self.name = name
        self.got: list[Action] = []

    def send(self, action: Action) -> str:
        self.got.append(action)
        return DELIVERED

    @property
    def kinds(self) -> list[str]:
        return [a.type for a in self.got]


class Rig:
    def __init__(self, tmp_path, clock, *, lo: LightsOutConfig | None = None, active=None, quiet_hours=True):
        self.tmp_path, self.clock = tmp_path, clock
        self.config = make_config(tmp_path, lights_out=lo or LightsOutConfig())
        self.log = SpeechLog(tmp_path / "logs", LONDON)
        self.state_file = tmp_path / "state" / "lights_out.json"
        self.ledger = LightsOutLedger(self.state_file)
        qh = QuietHours() if quiet_hours else QuietHours(enabled=False)
        self.gk = Gatekeeper.from_config(GatekeeperConfig(quiet_hours=qh), self.log, clock, self.ledger)
        self.target = Recorder()
        self.dispatcher = ActionDispatcher([self.target], ActionAudit(tmp_path / "actions.jsonl"), clock)
        self.policy = LightsOutPolicy(self.config.lights_out, self.gk, self.dispatcher, clock, LONDON, is_active=active)


def at(day: int, hh: int, mm: int) -> datetime:
    return datetime(2026, 12, day, hh, mm, tzinfo=LONDON)


@pytest.fixture
def night_clock() -> FakeClock:
    return FakeClock(at(2, 0, 59))


# --- helpers ----------------------------------------------------------------------------


def test_night_key_is_the_evening_date_across_midnight():
    assert night_key(at(1, 23, 30)) == "2026-12-01"
    assert night_key(at(2, 1, 30)) == "2026-12-01"
    assert night_key(at(2, 6, 59)) == "2026-12-01"
    assert next_end(at(2, 1, 0), "07:00", LONDON) == at(2, 7, 0)
    assert next_end(at(1, 23, 0), "07:00", LONDON) == at(2, 7, 0)


def test_config_validates_levels_and_times():
    with pytest.raises(ValueError):
        LightsOutConfig(levels=[0.3])
    with pytest.raises(ValueError):
        LightsOutConfig(levels=[0.3, 0.9])
    with pytest.raises(ValueError):
        LightsOutConfig(start="1am")


# --- policy timing ----------------------------------------------------------------------


def test_nudges_at_interval_then_crt_off_and_cap(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock)
    assert r.policy.tick() == []  # 00:59: before start
    night_clock.set(at(2, 1, 0))
    [e1] = r.policy.tick()
    assert e1.kind is EventKind.SYSTEM and e1.source == "lights_out"
    assert e1.payload == {"nudge": 1, "of": 3, "night": "2026-12-01", "local_time": "01:00"}
    night_clock.set(at(2, 1, 19))
    assert r.policy.tick() == []  # interval not over
    night_clock.set(at(2, 1, 20))
    [e2] = r.policy.tick()
    assert e2.payload["nudge"] == 2
    night_clock.set(at(2, 1, 40))
    assert r.policy.tick() == []  # nudge 3: no speaking event ...
    assert r.target.kinds == ["crt_off"]  # ... only the CRT power-off
    assert r.gk.quiet_for_night()
    for minutes in (20, 60, 120):
        night_clock.set(at(2, 1, 40) + timedelta(minutes=minutes))
        assert r.policy.tick() == []
    assert r.ledger.count("2026-12-01") == 3 and r.target.kinds == ["crt_off"]


def test_window_crossing_midnight_counts_one_night(tmp_path):
    clock = FakeClock(at(1, 23, 50))
    r = Rig(tmp_path, clock, lo=LightsOutConfig(start="23:30", end="06:00", interval_min=20))
    assert r.policy.tick()[0].payload["nudge"] == 1
    clock.set(at(2, 0, 10))
    [e2] = r.policy.tick()
    assert e2.payload["nudge"] == 2 and e2.payload["night"] == "2026-12-01"
    clock.set(at(2, 0, 30))
    assert r.policy.tick() == [] and r.target.kinds == ["crt_off"]
    assert r.ledger.snapshot()["quiet_until"] == at(2, 6, 0).isoformat()


def test_new_night_starts_a_new_count(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock)
    night_clock.set(at(2, 1, 0))
    assert r.policy.tick()[0].payload["nudge"] == 1
    night_clock.set(at(3, 1, 0))  # next night
    [e] = r.policy.tick()
    assert e.payload == {"nudge": 1, "of": 3, "night": "2026-12-02", "local_time": "01:00"}


def test_require_active_uses_idle_signal(tmp_path, night_clock):
    active = {"v": False}
    r = Rig(tmp_path, night_clock, active=lambda: active["v"])
    night_clock.set(at(2, 1, 5))
    assert r.policy.tick() == [] and r.ledger.count("2026-12-01") == 0
    active["v"] = True
    assert r.policy.tick()[0].payload["nudge"] == 1


def test_require_active_false_ignores_idle(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock, lo=LightsOutConfig(require_active=False), active=lambda: False)
    night_clock.set(at(2, 1, 5))
    assert len(r.policy.tick()) == 1


def test_disabled_does_nothing(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock, lo=LightsOutConfig(enabled=False))
    night_clock.set(at(2, 1, 5))
    assert r.policy.tick() == [] and r.target.got == []


# --- Gatekeeper -------------------------------------------------------------------------


def test_manual_dnd_blocks_nudges_and_keeps_count(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock)
    r.gk.state.manual_dnd = True
    night_clock.set(at(2, 1, 0))
    assert r.policy.tick() == [] and r.target.got == []
    assert r.ledger.count("2026-12-01") == 0 and not r.state_file.exists()
    r.gk.state.manual_dnd = False
    assert r.policy.tick()[0].payload["nudge"] == 1


def test_dnd_turned_on_while_nudge_in_flight_blocks_it_and_skips_dim(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock)
    night_clock.set(at(2, 1, 0))
    [e] = r.policy.tick()
    r.gk.state.manual_dnd = True
    batch = make_batch(e)
    d = r.gk.decide(batch)
    assert not d.allowed and d.reasons == (Reason.MANUAL_DND,)
    r.policy.after_batch(batch, PipelineResult(Outcome.BLOCKED, d, error=d.reason_text))
    assert r.target.got == []
    [audit] = r.dispatcher.audit.read()
    assert audit["type"] == "dim" and audit["status"] == "dropped" and "manual_dnd" in audit["note"]


def test_nudge_bypasses_quiet_hours_interval_and_cap(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock)  # quiet hours 23:30-07:30 are on
    r.gk.config = r.gk.config.model_copy(update={"daily_proactive_cap": 0, "min_interval_min": 600})
    night_clock.set(at(2, 1, 0))
    [e] = r.policy.tick()
    d = r.gk.evaluate(make_batch(e))
    assert d.allowed and d.reasons == (Reason.LIGHTS_OUT,)
    timer = make_batch(make_event(EventKind.TIMER, night_clock.now(), label="x"))
    assert Reason.QUIET_HOURS in r.gk.evaluate(timer).reasons


def test_unclaimed_or_stale_nudge_event_is_blocked(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock)
    night_clock.set(at(2, 1, 0))
    fake = Event(EventKind.SYSTEM, "lights_out", night_clock.now(), {"nudge": 1, "night": "2026-12-01"})
    assert r.gk.evaluate(make_batch(fake)).reasons == (Reason.LIGHTS_OUT_CAP,)


def test_quiet_for_night_blocks_proactive_not_user_speech(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock, quiet_hours=False)
    for hhmm in ((1, 0), (1, 20), (1, 40)):
        night_clock.set(at(2, *hhmm))
        r.policy.tick()
    night_clock.set(at(2, 3, 0))
    timer = make_batch(make_event(EventKind.TIMER, night_clock.now(), label="stretch"))
    d = r.gk.decide(timer)
    assert not d.allowed and d.reasons == (Reason.QUIET_FOR_NIGHT,)
    assert r.log.today(night_clock.now())[-1].reason == "quiet_for_night"
    speech = make_batch(make_event(EventKind.USER_SPEECH, night_clock.now(), text="one more episode?"))
    assert r.gk.decide(speech).allowed
    # Even when user speech is configured to follow the rules, the night quiet does not block it.
    r.gk.config = r.gk.config.model_copy(update={"user_speech_bypasses_rules": False})
    assert r.gk.evaluate(speech).allowed


def test_end_clears_overlay_once_and_lifts_quiet(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock, quiet_hours=False)
    for hhmm in ((1, 0), (1, 20), (1, 40)):
        night_clock.set(at(2, *hhmm))
        r.policy.tick()
    night_clock.set(at(2, 6, 59))
    r.policy.tick()
    assert r.target.kinds == ["crt_off"] and r.gk.quiet_for_night()
    night_clock.set(at(2, 7, 0))
    r.policy.tick()
    r.policy.tick()
    night_clock.set(at(2, 9, 0))
    r.policy.tick()
    assert r.target.kinds == ["crt_off", "clear_overlay"]
    assert not r.gk.quiet_for_night()
    timer = make_batch(make_event(EventKind.TIMER, night_clock.now(), label="stretch"))
    assert r.gk.evaluate(timer).allowed


def test_end_clears_after_one_nudge_too(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock)
    night_clock.set(at(2, 1, 0))
    r.policy.tick()
    night_clock.set(at(2, 7, 1))
    r.policy.tick()
    assert r.target.kinds == ["clear_overlay"]


def test_state_persists_across_restart(tmp_path, night_clock):
    r = Rig(tmp_path, night_clock)
    for hhmm in ((1, 0), (1, 20)):
        night_clock.set(at(2, *hhmm))
        r.policy.tick()
    assert r.state_file.exists()
    # "Restart": everything rebuilt from disk.
    r2 = Rig(tmp_path, night_clock)
    assert r2.ledger.count("2026-12-01") == 2
    night_clock.set(at(2, 1, 30))
    assert r2.policy.tick() == [] and r2.target.got == []  # interval measured from the saved last nudge
    # After a restart the steps replay gently: dim 1, dim 2 (no claims), then screen off.
    night_clock.set(at(2, 1, 40))
    assert r2.policy.tick() == []
    assert r2.target.kinds == ["dim"]
    night_clock.set(at(2, 2, 0))
    r2.policy.tick()
    assert r2.target.kinds == ["dim", "dim"]
    night_clock.set(at(2, 2, 20))
    r2.policy.tick()
    assert r2.target.kinds[-1] == "crt_off"
    r3 = Rig(tmp_path, night_clock)
    assert r3.gk.quiet_for_night()
    night_clock.set(at(2, 3, 0))
    # Another restart after "quiet for the night": no speech, the dims replay from the lightest step.
    assert r3.policy.tick() == [] and r3.target.kinds == ["dim"]


def test_corrupt_state_file_is_ignored(tmp_path, night_clock):
    path = tmp_path / "state" / "lights_out.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    r = Rig(tmp_path, night_clock)
    night_clock.set(at(2, 1, 0))
    assert r.policy.tick()[0].payload["nudge"] == 1


# --- end to end through the Runtime -----------------------------------------------------


def runtime_rig(tmp_path, clock, persona, llm):
    config = make_config(tmp_path)
    target = Recorder()
    dispatcher = ActionDispatcher([target], ActionAudit(tmp_path / "actions.jsonl"), clock)
    sink = ListSink()
    pipeline = build_pipeline(config, llm, clock, sink, persona, dispatcher)
    policy = LightsOutPolicy(config.lights_out, pipeline.gatekeeper, dispatcher, clock, LONDON)
    debouncer = Debouncer(clock, window_s=config.debounce.window_s, max_wait_s=config.debounce.max_wait_s)
    return Runtime([policy], debouncer, pipeline, after_batch=[policy.after_batch]), sink, target


def test_runtime_speaks_then_dims_and_silence_still_dims(tmp_path, persona):
    clock = FakeClock(at(2, 0, 58))
    llm = FakeLLM(script=[LINE, SILENT])
    runtime, sink, target = runtime_rig(tmp_path, clock, persona, llm)
    seen: list[tuple[str, str]] = []
    while clock.now() < at(2, 2, 0):
        for res in runtime.tick():
            seen.append((res.outcome.value, res.decision.reason_text))
        clock.advance(15)
    assert seen == [("spoke", "lights_out"), ("silent", "lights_out")]
    assert sink.messages == ["[anger] It is late. Go to sleep, idiot."]
    assert [(a.type, a.params.get("level")) for a in target.got] == [("dim", 0.3), ("dim", 0.55), ("crt_off", None)]
    assert len(llm.calls) == 2  # nudge 3 never reaches the LLM
    hint = llm.calls[0].messages[-1].content
    assert "Lights-out nudge 1 of 3" in hint and "go to sleep" in hint


def test_runtime_blocks_other_proactive_events_after_nudge_three(tmp_path, persona):
    clock = FakeClock(at(2, 1, 41))
    runtime, sink, target = runtime_rig(tmp_path, clock, persona, FakeLLM(default=LINE))
    gk = runtime.pipeline.gatekeeper
    for hhmm in ((1, 0), (1, 20), (1, 40)):
        gk.lights_out.claim("2026-12-01", at(2, *hhmm), at(2, 7, 0))
    batch = make_batch(make_event(EventKind.CALENDAR, clock.now(), title="Lab"))
    res = runtime.pipeline.handle(batch)
    assert res.outcome is Outcome.BLOCKED and Reason.QUIET_FOR_NIGHT in res.decision.reasons


# --- debug route ------------------------------------------------------------------------


def test_debug_lights_route_dispatches_without_touching_count(tmp_path, night_clock):
    hub = Hub(0, heartbeat_s=0.2).start()
    try:
        r = Rig(tmp_path, night_clock)
        r.dispatcher.targets = [hub, r.target]
        r.policy.register(hub)
        assert post_to_hub(hub.url, "debug/lights", {"step": 1})[0] == 200
        assert hub.snapshot()["overlay"] == {"level": 0.3, "crt": False}
        assert post_to_hub(hub.url, "debug/lights", {"step": "2"})[0] == 200
        assert hub.snapshot()["overlay"] == {"level": 0.55, "crt": False}
        code, body = post_to_hub(hub.url, "debug/lights", {"step": 3})
        assert code == 200 and body["action"] == {"type": "crt_off"}
        assert hub.snapshot()["overlay"]["crt"] is True
        assert post_to_hub(hub.url, "debug/lights", {"step": "clear"})[0] == 200
        assert hub.snapshot()["overlay"] == {"level": 0.0, "crt": False}
        assert post_to_hub(hub.url, "debug/lights", {"step": 4})[0] == 400
        assert r.target.kinds == ["dim", "dim", "crt_off", "clear_overlay"]
        assert not r.state_file.exists() and r.ledger.count("2026-12-01") == 0
        assert not r.gk.quiet_for_night()
    finally:
        hub.stop()
