from __future__ import annotations

import json
import math

import pytest

from core.actions import (
    MAX_LLM_ACTIONS,
    Action,
    ActionAudit,
    ActionDispatcher,
    Dropped,
    parse_action,
    parse_actions,
)
from core.app import build_dispatcher, build_pipeline
from core.config import GatekeeperConfig
from core.context import OUTPUT_CONTRACT
from core.events import EventKind
from core.llm.fake import FakeLLM
from core.pipeline import ListSink, Outcome
from core.validation import OutputValidator

from tests.conftest import make_batch, make_config, make_event


class FakeTarget:
    def __init__(self, name: str, status: str = "delivered") -> None:
        self.name = name
        self.status = status
        self.sent: list[dict] = []

    def send(self, action: Action) -> str:
        self.sent.append(action.to_dict())
        return self.status


class BrokenTarget(FakeTarget):
    def send(self, action: Action) -> str:
        raise RuntimeError("boom")


# --- whitelist and clamps -------------------------------------------------------------


def test_dim_clamped_and_defaulted():
    a = parse_action({"type": "dim", "level": 1.5}, "llm")
    assert isinstance(a, Action)
    assert a.to_dict() == {"type": "dim", "level": 0.85, "fade_ms": 1500}
    assert "level clamped" in a.note
    b = parse_action({"type": "dim", "level": -1, "fade_ms": 99999}, "policy")
    assert b.params == {"level": 0.0, "fade_ms": 5000}


@pytest.mark.parametrize("level", [True, "0.5", None, math.nan, math.inf, [0.5]])
def test_dim_bad_level_dropped(level):
    d = parse_action({"type": "dim", "level": level}, "policy")
    assert isinstance(d, Dropped) and "level" in d.note


@pytest.mark.parametrize("raw", ["dim", 3, None, {"type": "explode"}, {"level": 0.3}, {"type": 7}])
def test_unknown_or_malformed_dropped(raw):
    assert isinstance(parse_action(raw, "policy"), Dropped)


def test_extra_keys_ignored_with_note():
    a = parse_action({"type": "clear_overlay", "level": 0.4, "cmd": "rm -rf"}, "llm")
    assert a.params == {} and "ignored keys: cmd, level" in a.note


def test_notify_truncated_and_empty_dropped():
    a = parse_action({"type": "notify", "text": "x" * 200}, "llm")
    assert len(a.params["text"]) == 80 and "truncated" in a.note
    assert isinstance(parse_action({"type": "notify", "text": "   "}, "llm"), Dropped)


def test_phone_actions_policy_only():
    ring = {"type": "phone_ring", "call_id": "c" * 50, "title": "Lecture", "timeout_s": 3}
    a = parse_action(ring, "policy")
    assert a.params == {"call_id": "c" * 32, "title": "Lecture", "timeout_s": 10}
    assert parse_action({"type": "phone_ring", "call_id": "c1", "title": "T"}, "policy").params["timeout_s"] == 45
    for kind in ("crt_off", "phone_ring", "phone_missed", "phone_end"):
        d = parse_action({**ring, "type": kind}, "llm")
        assert isinstance(d, Dropped) and "not allowed from llm" in d.note


def test_phone_missed_needs_iso_time():
    good = {"type": "phone_missed", "call_id": "c1", "title": "T", "at": "2026-12-01T09:50:00+00:00"}
    assert isinstance(parse_action(good, "policy"), Action)
    assert isinstance(parse_action({**good, "at": "yesterday"}, "policy"), Dropped)


def test_parse_actions_lists_and_llm_cap():
    raw = [{"type": "notify", "text": str(i)} for i in range(MAX_LLM_ACTIONS + 2)] + ["junk"]
    ok, dropped = parse_actions(raw, "llm")
    assert len(ok) == MAX_LLM_ACTIONS and len(dropped) == 3
    ok, dropped = parse_actions(raw, "policy")
    assert len(ok) == MAX_LLM_ACTIONS + 2 and len(dropped) == 1
    assert parse_actions(None, "llm") == ([], [])
    assert parse_actions({"type": "dim"}, "llm")[1][0].note == "actions must be a list"


# --- dispatcher and audit -------------------------------------------------------------


def make_dispatcher(tmp_path, clock, *targets):
    audit = ActionAudit(tmp_path / "audit" / "actions.jsonl")
    return ActionDispatcher(list(targets), audit, clock), audit


def test_dispatch_routes_by_consumer_and_audits(tmp_path, clock):
    browser, hands = FakeTarget("browser"), FakeTarget("hands", "hands_unavailable")
    disp, audit = make_dispatcher(tmp_path, clock, browser, hands)
    disp.submit([{"type": "dim", "level": 0.9}, {"type": "notify", "text": "hi"}, {"type": "nope"}], "llm", batch_id="b1")
    disp.policy("phone_ring", call_id="c1", title="Lecture")
    assert [a["type"] for a in browser.sent] == ["dim", "phone_ring"]
    assert [a["type"] for a in hands.sent] == ["dim", "notify"]
    lines = audit.read()
    assert [(e["type"], e["status"]) for e in lines] == [
        ("nope", "dropped"), ("dim", "hands_unavailable"), ("notify", "hands_unavailable"), ("phone_ring", "delivered"),
    ]  # fmt: skip
    dim = lines[1]
    assert dim["source"] == "llm" and dim["batch_id"] == "b1" and dim["params"]["level"] == 0.85
    assert dim["targets"] == {"browser": "delivered", "hands": "hands_unavailable"} and "clamped" in dim["note"]
    assert set(lines[0]) == {"ts", "source", "type", "params", "status", "targets", "batch_id", "note"}
    assert lines[3]["source"] == "policy" and lines[3]["targets"] == {"browser": "delivered"}


def test_broken_target_never_raises(tmp_path, clock):
    disp, audit = make_dispatcher(tmp_path, clock, BrokenTarget("hands"))
    assert disp.dispatch(Action("clear_overlay")) == {"hands": "failed: RuntimeError"}
    assert audit.read()[0]["status"] == "failed: RuntimeError"


def test_no_targets_audits_accepted(tmp_path, clock):
    disp, audit = make_dispatcher(tmp_path, clock)
    disp.policy("crt_off")
    assert audit.read()[0]["status"] == "accepted"


def test_policy_drop_returns_none(tmp_path, clock):
    disp, audit = make_dispatcher(tmp_path, clock, FakeTarget("browser"))
    assert disp.policy("phone_end") is None
    assert audit.read()[0]["status"] == "dropped"


# --- validation + pipeline ------------------------------------------------------------


def reply(should_speak=True, message="[neutral] Time to rest.", **extra):
    return json.dumps({"should_speak": should_speak, "message": message if should_speak else "", **extra})


def test_validator_accepts_optional_actions():
    v = OutputValidator(["neutral"])
    assert v.validate(reply()).output.actions == []
    r = v.validate(reply(actions=[{"type": "dim", "level": 0.3}, "junk"]))
    assert r.ok and len(r.output.actions) == 2  # items are checked later by core.actions
    assert not v.validate(reply(actions={"type": "dim"})).ok
    assert not v.validate(reply(emotion="joy")).ok  # other extra keys still rejected


def test_output_contract_mentions_actions():
    assert '"actions"' in OUTPUT_CONTRACT and "clear_overlay" in OUTPUT_CONTRACT


def pipeline_with(tmp_path, clock, persona, *script, **cfg):
    config = make_config(tmp_path, **cfg)
    browser, hands = FakeTarget("browser"), FakeTarget("hands")
    disp = build_dispatcher(config, clock, [browser, hands])
    sink = ListSink()
    p = build_pipeline(config, FakeLLM(script=list(script)), clock, sink, persona, dispatcher=disp)
    return p, sink, browser, hands, disp.audit


def timer_batch(clock):
    return make_batch(make_event(EventKind.TIMER, clock.now(), label="late"))


def test_pipeline_dispatches_llm_actions_after_speaking(tmp_path, clock, persona):
    acts = [{"type": "dim", "level": 0.3}, {"type": "crt_off"}, {"type": "notify", "text": "Bed."}]
    p, sink, browser, hands, audit = pipeline_with(tmp_path, clock, persona, reply(actions=acts))
    result = p.handle(timer_batch(clock))
    assert result.outcome is Outcome.SPOKE and sink.messages
    assert [a.type for a in result.actions] == ["dim", "notify"]
    assert browser.sent == [{"type": "dim", "level": 0.3, "fade_ms": 1500}]
    assert [a["type"] for a in hands.sent] == ["dim", "notify"]
    statuses = [(e["type"], e["status"], e["batch_id"]) for e in audit.read()]
    bid = p.log.today(clock.now())[0].batch_id
    assert statuses == [("crt_off", "dropped", bid), ("dim", "delivered", bid), ("notify", "delivered", bid)]
    assert audit.path == tmp_path / "data" / "audit" / "actions.jsonl"


def test_pipeline_drops_actions_when_silent(tmp_path, clock, persona):
    p, sink, browser, hands, audit = pipeline_with(
        tmp_path, clock, persona, reply(False, actions=[{"type": "dim", "level": 0.3}])
    )
    assert p.handle(timer_batch(clock)).outcome is Outcome.SILENT
    assert browser.sent == [] and hands.sent == []
    [entry] = audit.read()
    assert entry["status"] == "dropped" and entry["note"].startswith("not spoken")


def test_pipeline_drops_actions_on_sink_error(tmp_path, clock, persona):
    class FailingSink:
        def emit(self, message, *, batch):
            raise ConnectionError("down")

    config = make_config(tmp_path)
    browser = FakeTarget("browser")
    disp = build_dispatcher(config, clock, [browser])
    llm = FakeLLM(script=[reply(actions=[{"type": "clear_overlay"}])])
    p = build_pipeline(config, llm, clock, FailingSink(), persona, dispatcher=disp)
    assert p.handle(timer_batch(clock)).outcome is Outcome.SINK_ERROR
    assert browser.sent == [] and disp.audit.read()[0]["note"] == "not spoken: sink_error"


def test_pipeline_blocked_runs_nothing(tmp_path, clock, persona):
    p, sink, browser, hands, audit = pipeline_with(
        tmp_path, clock, persona, reply(actions=[{"type": "dim", "level": 0.3}]),
        gatekeeper=GatekeeperConfig(focus_mode=True),
    )  # fmt: skip
    assert p.handle(timer_batch(clock)).outcome is Outcome.BLOCKED
    assert browser.sent == [] and audit.read() == []


def test_pipeline_without_dispatcher_ignores_actions(config, clock, persona):
    sink = ListSink()
    p = build_pipeline(config, FakeLLM(script=[reply(actions=[{"type": "dim", "level": 0.3}])]), clock, sink, persona)
    result = p.handle(timer_batch(clock))
    assert result.outcome is Outcome.SPOKE and result.actions == []
    assert not config.resolve(config.paths.actions_audit_file).exists()
