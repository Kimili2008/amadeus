"""Feature #8 reminder as a phone call: ring, answer, timeout, fallback, debug route, wiring."""

from __future__ import annotations

import re

import pytest

from core.actions import ActionAudit, ActionDispatcher
from core.app import Runtime, build_pipeline
from core.config import HubConfig
from core.debounce import Debouncer
from core.events import Event, EventKind
from core.hub import Hub, post_to_hub
from core.llm.fake import FakeLLM
from core.phone import DEBUG_RING_SUFFIX, NO_PHONE_CLIENT, PhoneCallCoordinator
from core.pipeline import ListSink, Outcome
from core.speech_log import RecordKind, counted_utterances
from core.cli import cmd_run

from tests.conftest import LONDON, make_batch, make_config, make_event
from tests.test_hub import SSE, wait_clients
from tests.test_run_cli import AdvancingSleep, _args

LINE = "[neutral] Physics lecture in ten minutes. Get moving."
REPLY = '{"should_speak": true, "message": "%s", "actions": [{"type": "notify", "text": "x"}]}' % LINE


class FailingSink:
    def emit(self, message, *, batch):
        raise ConnectionError("tts down")


class Rig:
    def __init__(self, tmp_path, clock, persona, *, hub=None, sink=None, timeout_s=45, enabled=True):
        self.clock = clock
        self.config = make_config(tmp_path)
        self.hub = hub
        self.sink = sink if sink is not None else ListSink()
        self.audit = ActionAudit(tmp_path / "actions.jsonl")
        self.dispatcher = ActionDispatcher([hub] if hub else [], self.audit, clock)
        self.llm = FakeLLM(default=REPLY)
        self.pipeline = build_pipeline(self.config, self.llm, clock, self.sink, persona, self.dispatcher)
        self.phone = PhoneCallCoordinator(self.sink, hub, self.dispatcher, self.pipeline.log, clock, LONDON,
                                          timeout_s=timeout_s, enabled=enabled)  # fmt: skip
        self.pipeline.sink = self.phone
        if hub is not None:
            self.phone.register(hub)

    def calendar_batch(self, title="Physics lecture"):
        return make_batch(make_event(EventKind.CALENDAR, self.clock.now(), title=title, minutes_until_start=10))

    def kinds(self):
        return [r.kind for r in self.pipeline.log.today(self.clock.now())]

    def counted(self):
        return counted_utterances(self.pipeline.log.today(self.clock.now()), include_replies=False)


@pytest.fixture
def hub():
    h = Hub(0, heartbeat_s=0.2).start()
    yield h
    h.stop()


@pytest.fixture
def browser(hub):
    sse = SSE(hub)
    wait_clients(hub, 1)
    assert sse.next_event()[0] == "state"
    yield sse
    sse.close()


def test_ring_then_answer_speaks_once(tmp_path, clock, persona, hub, browser):
    r = Rig(tmp_path, clock, persona, hub=hub)
    res = r.pipeline.handle(r.calendar_batch())
    assert res.outcome is Outcome.RINGING and res.message == LINE
    assert r.sink.messages == [] and r.kinds() == [RecordKind.RINGING] and r.counted() == []
    event, ring = browser.next_event()
    assert event == "action" and ring["type"] == "phone_ring"
    assert ring["title"] == "Physics lecture" and ring["timeout_s"] == 45 and len(ring["call_id"]) <= 32
    assert hub.snapshot()["ringing"]["call_id"] == ring["call_id"]

    code, body = post_to_hub(hub.url, "phone/answer", {"call_id": ring["call_id"]})
    assert code == 200 and body["call_id"] == ring["call_id"]
    r.phone.join()
    assert r.sink.messages == [LINE]
    assert browser.next_event() == ("action", {"type": "phone_end", "call_id": ring["call_id"]})
    assert r.kinds() == [RecordKind.RINGING, RecordKind.SPOKE] and len(r.counted()) == 1
    assert hub.snapshot()["ringing"] is None
    # A second answer (double click) does nothing; a timeout tick later does not log a miss.
    assert post_to_hub(hub.url, "phone/answer", {"call_id": ring["call_id"]})[0] == 404
    clock.advance(120)
    r.phone.tick()
    assert r.sink.messages == [LINE] and len(r.counted()) == 1
    # LLM actions are not run for a held line.
    notify = [a for a in r.audit.read() if a["type"] == "notify"]
    assert notify and notify[0]["status"] == "dropped" and "held for phone call" in notify[0]["note"]


def test_ring_timeout_logs_missed_call(tmp_path, clock, persona, hub, browser):
    r = Rig(tmp_path, clock, persona, hub=hub, timeout_s=30)
    r.pipeline.handle(r.calendar_batch())
    _, ring = browser.next_event()
    clock.advance(29)
    r.phone.tick()
    assert r.phone.ringing()
    clock.advance(1)
    r.phone.tick()
    event, missed = browser.next_event()
    assert missed["type"] == "phone_missed" and missed["call_id"] == ring["call_id"]
    assert missed["at"] == "2026-12-01T12:00:30+00:00" and missed["title"] == "Physics lecture"
    assert hub.snapshot()["ringing"] is None and len(hub.snapshot()["missed"]) == 1
    rec = r.pipeline.log.today(clock.now())[-1]
    assert rec.kind is RecordKind.MISSED_CALL and rec.message == LINE and "no answer" in rec.reason
    assert r.sink.messages == [] and r.counted() == []
    audit = [a for a in r.audit.read() if a["type"] == "phone_missed"]
    assert audit[0]["status"] == "delivered"
    assert post_to_hub(hub.url, "phone/answer", {"call_id": ring["call_id"]})[0] == 404
    # Lid opened: the missed list is cleared.
    code, body = post_to_hub(hub.url, "phone/seen", {})
    assert code == 200 and body["cleared"] == 1 and hub.snapshot()["missed"] == []


def test_timeout_is_checked_on_runtime_ticks(tmp_path, clock, persona, hub, browser):
    r = Rig(tmp_path, clock, persona, hub=hub, timeout_s=10)
    cal = Event(EventKind.CALENDAR, "calendar", clock.now(), {"title": "Lab"})
    pending = [[cal]]
    source = type("S", (), {"tick": lambda self: pending.pop() if pending else []})()
    runtime = Runtime([source, r.phone], Debouncer(clock, window_s=0, max_wait_s=0), r.pipeline)
    assert [x.outcome for x in runtime.tick()] == [Outcome.RINGING]
    clock.advance(10)
    runtime.tick()
    assert r.kinds() == [RecordKind.RINGING, RecordKind.MISSED_CALL]


def test_no_browser_speaks_directly_and_audits(tmp_path, clock, persona, hub):
    r = Rig(tmp_path, clock, persona, hub=hub)
    res = r.pipeline.handle(r.calendar_batch())
    assert res.outcome is Outcome.SPOKE and r.sink.messages == [LINE]
    assert r.kinds() == [RecordKind.SPOKE]
    [entry] = [a for a in r.audit.read() if a["type"] == "phone_ring"]
    assert entry["status"] == NO_PHONE_CLIENT and entry["params"] == {"title": "Physics lecture"}


def test_no_hub_at_all_speaks_directly(tmp_path, clock, persona):
    r = Rig(tmp_path, clock, persona, hub=None)
    assert r.pipeline.handle(r.calendar_batch()).outcome is Outcome.SPOKE
    assert r.audit.read()[0]["status"] == NO_PHONE_CLIENT


def test_disabled_or_non_calendar_batches_pass_through(tmp_path, clock, persona, hub, browser):
    r = Rig(tmp_path, clock, persona, hub=hub)
    timer = make_batch(make_event(EventKind.TIMER, clock.now(), label="stretch"))
    assert r.pipeline.handle(timer).outcome is Outcome.SPOKE
    r2 = Rig(tmp_path / "b", clock, persona, hub=hub, enabled=False)
    assert r2.pipeline.handle(r2.calendar_batch()).outcome is Outcome.SPOKE
    assert hub.snapshot()["ringing"] is None


def test_answer_with_broken_sink_logs_sink_error_and_ends_call(tmp_path, clock, persona, hub, browser):
    r = Rig(tmp_path, clock, persona, hub=hub, sink=FailingSink())
    r.pipeline.handle(r.calendar_batch())
    _, ring = browser.next_event()
    assert post_to_hub(hub.url, "phone/answer", {"call_id": ring["call_id"]})[0] == 200
    r.phone.join()
    assert r.kinds() == [RecordKind.RINGING, RecordKind.SINK_ERROR] and r.counted() == []
    assert browser.next_event()[1]["type"] == "phone_end"


def test_gatekeeper_still_judges_calendar_batches(tmp_path, clock, persona, hub, browser):
    r = Rig(tmp_path, clock, persona, hub=hub)
    r.pipeline.gatekeeper.state.manual_dnd = True
    assert r.pipeline.handle(r.calendar_batch()).outcome is Outcome.BLOCKED
    assert r.phone.ringing() == [] and r.llm.calls == []


# --- debug route ------------------------------------------------------------------------


def test_debug_ring_answer_speaks_given_text(tmp_path, clock, persona, hub, browser):
    r = Rig(tmp_path, clock, persona, hub=hub)
    code, body = post_to_hub(hub.url, "debug/ring", {"title": "Physics lecture", "text": "[neutral] Go."})
    assert code == 200
    _, ring = browser.next_event()
    assert ring["type"] == "phone_ring" and ring["call_id"] == body["call_id"]
    assert post_to_hub(hub.url, "phone/answer", {"call_id": ring["call_id"]})[0] == 200
    r.phone.join()
    assert r.sink.messages == ["[neutral] Go."] and r.llm.calls == []
    assert r.counted() == []  # a test call never uses up the daily cap


def test_debug_ring_default_text_and_timeout(tmp_path, clock, persona, hub, browser):
    r = Rig(tmp_path, clock, persona, hub=hub)
    assert post_to_hub(hub.url, "debug/ring", {"title": "Lab"})[0] == 200
    [call] = r.phone.ringing()
    assert call.message == f"[neutral] Lab{DEBUG_RING_SUFFIX}"
    assert [hex(ord(c)) for c in DEBUG_RING_SUFFIX] == ["0x306e", "0x6642", "0x9593", "0x3088", "0x3002"]
    clock.advance(45)
    r.phone.tick()
    assert r.kinds() == [RecordKind.MISSED_CALL]


def test_debug_ring_without_browser_speaks_directly(tmp_path, clock, persona, hub):
    r = Rig(tmp_path, clock, persona, hub=hub)
    code, body = post_to_hub(hub.url, "debug/ring", {"title": "Lab", "text": "[neutral] Go."})
    assert code == 200 and body["fallback"] == NO_PHONE_CLIENT
    r.phone.join()
    assert r.sink.messages == ["[neutral] Go."]


def test_debug_ring_needs_title(tmp_path, clock, persona, hub):
    Rig(tmp_path, clock, persona, hub=hub)
    assert post_to_hub(hub.url, "debug/ring", {"text": "x"})[0] == 400


# --- cmd_run wiring ---------------------------------------------------------------------


def test_cmd_run_wires_phone_and_lights_routes(tmp_path, config, clock, capsys):
    cfg = config.model_copy(update={"hub": HubConfig(enabled=True, port=0)})
    cfg = cfg.model_copy(update={"paths": cfg.paths.model_copy(update={
        "actions_audit_file": str(tmp_path / "data" / "audit" / "actions.jsonl"),
        "state_dir": str(tmp_path / "data" / "state"),
    })})  # fmt: skip
    sink = ListSink()
    replies: dict[str, tuple[int, dict]] = {}
    inner = AdvancingSleep(clock)

    def sleep(s):
        if not replies:
            url = re.search(r"Hub listening on (http://127\.0\.0\.1:\d+)", capsys.readouterr().out).group(1)
            replies["refused"] = post_to_hub(url, "debug/ring", {"title": "Lab", "text": "[neutral] Go."})
            token = (tmp_path / "data" / "state" / "hub-token").read_text().strip()
            replies["ring"] = post_to_hub(url, "debug/ring", {"title": "Lab", "text": "[neutral] Go."}, token=token)
            replies["lights"] = post_to_hub(url, "debug/lights", {"step": 1}, token=token)
            replies["seen"] = post_to_hub(url, "phone/seen", {}, token=token)
        inner(s)

    rc = cmd_run(_args(tmp_path, cfg, max_ticks=3), sleep=sleep, clock=clock, sources=[], sink=sink,
                 llm=FakeLLM(default=REPLY))  # fmt: skip
    assert rc == 0
    assert replies["refused"][0] == 403 and replies["refused"][1]["code"] == "auth_required"
    assert replies["ring"] == (200, {"ok": True, "fallback": NO_PHONE_CLIENT})
    assert replies["lights"][0] == 200 and replies["lights"][1]["action"]["level"] == 0.3
    assert replies["seen"] == (200, {"ok": True, "cleared": 0})
    assert not (tmp_path / "data" / "state" / "lights_out.json").exists()
