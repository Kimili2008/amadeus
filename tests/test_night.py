"""NIGHT: late-night "go to sleep" calls in the core (call notes, audit night_call)."""

from __future__ import annotations

import json

from core.lock import CALL_NOTE, NIGHT_NOTE_1, NIGHT_NOTE_2
from tests.test_lock1 import make


def audit_lines(tmp_path):
    return [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines() if x.strip()]


def test_night_1_answered_sets_light_note_once(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "rang", "reason": "night_1"})
    assert NIGHT_NOTE_1 not in flow.context({"proactive": True})["text"]  # ringing alone sets nothing
    flow.call({"event": "answered", "reason": "night_1"})
    t = flow.context({"proactive": True})["text"]
    assert NIGHT_NOTE_1 in t and CALL_NOTE not in t
    assert NIGHT_NOTE_1 not in flow.context({"proactive": True})["text"]


def test_night_2_note_is_firmer(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "night_2"})
    t = flow.context({"proactive": True})["text"]
    assert NIGHT_NOTE_2 in t and "second call" in t and "save their work" in t


def test_missed_clears_note(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "night_1"})
    flow.call({"event": "missed", "reason": "night_1"})
    assert "past midnight" not in flow.context({"proactive": True})["text"]


def test_audit_night_call_events(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    for ev in ("rang", "answered", "missed", "declined"):
        flow.call({"event": ev, "reason": "night_1"})
    flow.call({"event": "skipped_inactive", "reason": "night_2", "why": "no input for 412 s"})
    lines = audit_lines(tmp_path)
    assert [x["type"] for x in lines] == ["night_call"] * 5
    assert [x["status"] for x in lines] == ["rang", "answered", "missed", "declined", "skipped_inactive"]
    assert lines[-1]["params"]["reason"] == "night_2" and "412" in lines[-1]["params"]["why"]
    assert flow.call({"event": "stop", "reason": "night_1"})["ok"] is False


def test_notes_follow_persona_rules():
    for note in (NIGHT_NOTE_1, NIGHT_NOTE_2):
        assert note.isascii()
        # LANG: no fixed language in the note; the voice / subtitle setting decides (system rules of the turn)
        assert "||EN||" not in note and "Japanese" not in note and "voice and subtitle languages" in note
        assert "The user" not in note
        assert "Never use the user's name" in note
        assert "timers" in note and "the system" in note
