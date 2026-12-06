"""LOCKCALL: call notes carry the key fact first; the opening of a hand-over call is checked (audit only)."""

from __future__ import annotations

import json
import sys

from core.config import REPO_ROOT
from core.lock import (CALL_NOTE, CALL_NOTE_HANDOVER, NIGHT_NOTE_1, NIGHT_NOTE_2, SLEEP_SOON_NOTE,
                       opening_contradicts, opening_line)  # fmt: skip
from tests.test_lock1 import make

OLV_DIR = REPO_ROOT / "integrations" / "olv"
if str(OLV_DIR) not in sys.path:
    sys.path.insert(0, str(OLV_DIR))

import lock_context  # noqa: E402

# Japanese samples as escapes (the repository is ASCII only)
STUDY_OVER = "\u52c9\u5f37\u306f\u7d42\u308f\u308a"                       # study is over
SLEEP_STARTED = "\u7761\u7720\u30ed\u30c3\u30af\u304c\u59cb\u307e\u3063\u305f"  # the sleep lock has started
SLEEP_ENDED = "\u7761\u7720\u30ed\u30c3\u30af\u304c\u7d42\u308f\u3063\u305f"    # the sleep lock is over
UNTIL = "\u307e\u3067"                                                       # until
FULL_STOP = "\u3002"


def audit(tmp_path):
    return [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines() if x.strip()]


# --- notes ----------------------------------------------------------------------------------


def test_handover_note_fact_first_formatted_time_and_forbidden_meaning(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)  # 12:00 London (GMT)
    flow.call({"event": "answered", "reason": "lock_end", "handover_end": "2026-12-01T18:00:00Z"})
    t = flow.context({"proactive": True})["text"]
    body = t.split("## This turn is a phone call\n", 1)[1]
    first = body.splitlines()[0]
    assert first == "FACT: the study lock ended. The SLEEP lock has just STARTED and stays until 18:00. The sleep lock has NOT ended."
    assert "Your first sentence must say exactly this fact in your own words." in body
    assert "Never say that the sleep lock ended or that everything is unblocked" in body
    assert SLEEP_STARTED in body and f"18:00{UNTIL}" in body and STUDY_OVER in body
    assert SLEEP_ENDED in body and "Never this meaning" in body
    assert "{" not in body  # nothing left to fill in


def test_sleep_soon_note_counts_minutes_and_formats_times(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "sleep_soon",
               "starts_at": "2026-12-01T12:27:00Z", "ends_at": "2026-12-01T18:00:00Z"})  # fmt: skip
    t = flow.context({"proactive": True})["text"]
    first = t.split("## This turn is a phone call\n", 1)[1].splitlines()[0]
    assert first == "FACT: the nightly sleep lock STARTS in 27 minutes, at 12:27. It has NOT started yet."
    assert "27 minutes until the sleep lock" in t and "until 18:00" in t


def test_plain_study_end_note_fact_first(tmp_path, log, clock):
    first = CALL_NOTE.split("\n")[1]
    assert first == "FACT: the 2-hour study lock has just ended. Everything is unblocked again."


def test_night_notes_unchanged():
    assert NIGHT_NOTE_1.startswith("## This turn is a phone call\nIt is past midnight")
    assert NIGHT_NOTE_2.startswith("## This turn is a phone call\nThis is your second call tonight")
    assert "FACT:" not in NIGHT_NOTE_1 + NIGHT_NOTE_2


# --- checker --------------------------------------------------------------------------------


def test_checker_passes_a_correct_opening():
    good = (f"[joy] {STUDY_OVER}{FULL_STOP}{SLEEP_STARTED}{FULL_STOP}18:00{UNTIL}{FULL_STOP} ||EN|| "
            "Study time is over. The sleep lock has just started and stays until 18:00.\n[neutral] more")
    assert not opening_contradicts(good)


def test_checker_flags_a_contradicting_opening():
    assert opening_contradicts(f"[neutral] {SLEEP_ENDED}{FULL_STOP} ||EN|| Well done.")  # Japanese
    assert opening_contradicts(f"[joy] {STUDY_OVER}{FULL_STOP} ||EN|| The sleep lock has ended, you are free.")  # English
    assert opening_contradicts(f"[joy] {STUDY_OVER}{FULL_STOP} ||EN|| Good work, everything is unblocked again.")


def test_checker_looks_at_the_first_line_only():
    assert opening_line("\n\n[joy] a ||EN|| b\nc") == "[joy] a ||EN|| b"
    assert not opening_contradicts(f"[joy] {STUDY_OVER} ||EN|| Study is over.\nThe sleep lock has ended at 06:00 tomorrow.")


# --- the core's /lock/opening ------------------------------------------------------------------


def test_opening_is_checked_once_and_audited(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "lock_end", "handover_end": "2026-12-01T18:00:00Z"})
    ctx = flow.context({"proactive": True})
    assert ctx["check"] == "handover"
    r = flow.opening({"text": f"[sad] {SLEEP_ENDED}{FULL_STOP} ||EN|| The sleep lock has ended."})
    assert r == {"ok": True, "checked": True, "contradicts": True}
    last = audit(tmp_path)[-1]
    assert last["type"] == "lockcall" and last["status"] == "opening contradicts the fact"
    assert last["params"]["until"] == "18:00" and "sleep lock has ended" in last["params"]["opening"]
    assert flow.opening({"text": "again"}) == {"ok": True, "checked": False}  # once per call


def test_correct_opening_is_audited_ok_and_plain_calls_are_not_checked(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "lock_end", "handover_end": "2026-12-01T18:00:00Z"})
    flow.context({"proactive": True})
    assert flow.opening({"text": f"[joy] {SLEEP_STARTED} ||EN|| The sleep lock has started."})["contradicts"] is False
    assert audit(tmp_path)[-1]["status"] == "opening ok"
    flow.call({"event": "answered", "reason": "lock_end"})  # no hand-over: no check
    assert "check" not in flow.context({"proactive": True})
    flow.call({"event": "answered", "reason": "sleep_soon", "starts_at": "2026-12-01T12:30:00Z"})
    assert "check" not in flow.context({"proactive": True})


# --- bridge -----------------------------------------------------------------------------------


def test_bridge_reports_the_opening_only_when_asked():
    sent = []
    posts = {"text": "", "check": "handover"}
    cache = lock_context.LockContext(post=lambda url, body, t: dict(posts))
    cache.text(proactive=True)
    assert lock_context.report_opening("[joy] a ||EN|| b", cache=cache,
                                       post=lambda url, body, t: sent.append((url, body)) or {},
                                       runner=lambda fn: fn()) is True  # fmt: skip
    assert sent == [(lock_context.OPENING_URL, {"text": "[joy] a ||EN|| b", "check": "handover"})]
    assert lock_context.report_opening("x", cache=cache, post=lambda *a: sent.append(a), runner=lambda fn: fn()) is False
    plain = lock_context.LockContext(post=lambda url, body, t: {"text": "note"})
    plain.text(proactive=True)
    assert lock_context.report_opening("x", cache=plain, post=lambda *a: sent.append(a), runner=lambda fn: fn()) is False
    assert len(sent) == 1
