"""LOCK3: nightly sleep lock in the core (audit, call notes, LLM context, hub routes)."""

from __future__ import annotations

import json

from core.lock import CALL_NOTE, CALL_NOTE_HANDOVER, CTX_SLEEP, SLEEP_SOON_NOTE, LockFlow  # noqa: F401
from tests.test_lock1 import FakeHub, make, present


def audit_types(audit_path):
    return [json.loads(line)["type"] for line in audit_path.read_text().splitlines() if line.strip()]


def test_routes_registered(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    hub = FakeHub()
    flow.register(hub)
    assert "lock/sleep_rule" in hub.routes and "lock/sleep" in hub.routes


def test_hub_route_names_are_allowed():
    from core.hub import ROUTES

    assert "lock/sleep_rule" in ROUTES and "lock/sleep" in ROUTES


def test_sleep_rule_on_off_audited(tmp_path, log, clock):
    flow, *_ , audit = make(tmp_path, log, clock)
    flow.sleep_rule({"enabled": True, "ok": True, "via": "settings", "test": False, "next_start": "2026-12-02T00:00:00Z"})
    flow.sleep_rule({"enabled": False, "ok": False, "error": "locked"})
    lines = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert [x["type"] for x in lines] == ["sleep_rule_on", "sleep_rule_off"]
    assert lines[0]["status"] == "ok" and lines[1]["status"] == "rejected: locked"


def test_sleep_lock_started_and_ended(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow)
    flow.sleep({"event": "started", "start": "2026-12-02T00:00:00Z", "end": "2026-12-02T06:00:00Z"})
    assert flow.phase() == "locked"
    assert study.mode == "off"  # the sleep lock never starts study mode
    flow.sleep({"event": "ended", "end": "2026-12-02T06:00:00Z"})
    assert flow.phase() == "idle"
    assert audit_types(tmp_path / "audit.jsonl") == ["sleep_lock_started", "sleep_lock_ended"]
    assert said == []  # silent: no line at start or end
    assert flow.sleep({"event": "stop"})["ok"] is False


def test_llm_context_during_sleep_lock(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    present(flow, phase="locked", lock={"kind": "sleep", "end": "2026-12-01T15:00:00+00:00"})
    t = flow.context({})["text"]
    assert "Sleep lock" in t and "It is night" in t and "until 15:00" in t and "never offer to end" in t
    assert "Study lock" not in t


def test_sleep_soon_call_note(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)  # 12:00 London
    flow.call({"event": "answered", "reason": "sleep_soon",
               "starts_at": "2026-12-01T12:30:00Z", "ends_at": "2026-12-01T18:00:00Z"})  # fmt: skip
    t = flow.context({"proactive": True})["text"]
    assert "30 minutes until the sleep lock" in t and "at 12:30" in t and "until 18:00" in t
    assert CALL_NOTE not in t
    assert "sleep lock starts" not in flow.context({"proactive": True})["text"]  # used once


def test_sleep_soon_missed_clears_note(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "sleep_soon", "starts_at": "2026-12-01T12:30:00Z"})
    flow.call({"event": "missed", "reason": "sleep_soon"})
    assert "sleep lock" not in flow.context({"proactive": True})["text"]
    assert audit_types(tmp_path / "audit.jsonl")[-1] == "lock_call"


def test_handover_call_note(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "lock_end", "handover_end": "2026-12-02T06:00:00Z"})
    t = flow.context({"proactive": True})["text"]
    # LOCKCALL: the fact comes first, with the formatted time
    assert "FACT: the study lock ended. The SLEEP lock has just STARTED and stays until 06:00." in t


def test_plain_lock_end_note_unchanged(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "lock_end"})
    assert CALL_NOTE in flow.context({"proactive": True})["text"]


def test_study_end_at_handover_keeps_locked(tmp_path, log, clock):
    flow, study, *_ = make(tmp_path, log, clock)
    present(flow, phase="locked", lock={"kind": "study", "end": "2026-12-01T12:00:00Z"})
    r = flow.ended({"kind": "study", "end": "2026-12-01T12:00:00Z", "handover_end": "2026-12-01T18:00:00Z"})
    assert r["ok"]
    assert flow.phase() == "locked"
    assert "Sleep lock" in flow.context({})["text"]
    line = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[-1])
    assert line["type"] == "lock_ended" and line["status"] == "handed_over"


def test_notes_english_part_and_placeholders():
    # LOCKCALL: the notes now carry Japanese key words (escaped in the source; the hygiene test checks
    # the source). Here: the English instructions and the placeholders are intact.
    assert CTX_SLEEP.isascii()
    for text in (CALL_NOTE_HANDOVER, SLEEP_SOON_NOTE):
        assert text.startswith("## This turn is a phone call\nFACT: ")
    assert "{hhmm}" in CALL_NOTE_HANDOVER and "{minutes}" in SLEEP_SOON_NOTE and "{start}" in SLEEP_SOON_NOTE
