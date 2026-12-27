"""BRIEF13: the daily briefing call (core/briefing.py, LockFlow reason `briefing`) and the subtitle separator."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.briefing import Briefing, collect, note
from core.config import REPO_ROOT
from core.dialogue.service import CALL_REASONS, DialogueService
from core.events import CalendarEntry, StubCalendar
from core.voice.text import clean_subtitle, speech_units, split_reply
from tests.test_lock1 import make



LONDON = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=LONDON)  # the conftest clock: Tuesday 12:00
HELLO_JA = "\u304a\u306f\u3088\u3046\u3002"   # "good morning."
BAR = "\uff5c"                                  # fullwidth vertical bar
FW_EN = "\uff25\uff2e"                          # fullwidth "EN"


def at(h, m=0, day=0):
    return NOW.replace(hour=h, minute=m) + timedelta(days=day)


def entry(i, title, start, end=None, **kw):
    return CalendarEntry(id=str(i), title=title, start=start, end=end, **kw)


def cal():
    return StubCalendar([
        entry(1, "Old meeting", at(9), at(10)),                     # over: dropped
        entry(2, "Lecture", at(11, 30), at(13)),                    # running: kept
        entry(3, "Supervision", at(15), at(16), location="College"),
        entry(4, "Bank holiday", at(0), at(0, 0, 1), all_day=True),
        entry(5, "Breakfast club", at(9, 0, 1), at(10, 0, 1)),      # tomorrow morning: kept
        entry(6, "Evening talk", at(18, 0, 1), at(19, 0, 1)),       # tomorrow evening: dropped
    ])  # fmt: skip


def write_today(path, day, tasks=("Read chapter 3",), schedule=()):
    path.write_text(json.dumps({"date": day.isoformat(), "schedule": list(schedule),
                                "open_tasks": [{"title": t} for t in tasks]}), encoding="utf-8")  # fmt: skip


def write_memory(root, plans=(), yesterday=()):
    (root / "days").mkdir(parents=True, exist_ok=True)
    head = "---\ndescription: x\naliases: []\n---\n"
    (root / "plans.md").write_text(head + "".join(f"- {p}\n" for p in plans), encoding="utf-8")
    (root / "days" / "2026-11-30.md").write_text(head + "".join(f"- {p}\n" for p in yesterday), encoding="utf-8")


# --- facts ----------------------------------------------------------------------------------


def test_facts_drop_past_events_and_keep_tomorrow_morning_only(tmp_path):
    f = collect(now=NOW, tz=LONDON, calendar=cal())
    text = "\n".join(f.lines())
    assert "Old meeting" not in text and "Evening talk" not in text
    assert "- all day Bank holiday" in f.events_today
    assert "- 11:30-13:00 Lecture" in f.events_today
    assert "- 15:00-16:00 Supervision @ College" in f.events_today
    assert f.events_tomorrow == ["- 09:00-10:00 Breakfast club"]
    assert not f.empty


def test_today_json_used_only_when_dated_today(tmp_path):
    p = tmp_path / "today.json"
    write_today(p, NOW.date(), schedule=[{"start": "09:00", "end": "10:00", "title": "Gym"},
                                         {"start": "14:00", "title": "Problem sheet"}])  # fmt: skip
    f = collect(now=NOW, tz=LONDON, today_file=p)
    assert f.tasks == ["- Read chapter 3"]
    assert f.schedule == ["- 14:00 Problem sheet"]  # the 09:00 gym is over
    write_today(p, NOW.date() - timedelta(days=13))  # stale (like the live file dated 2026-12-03)
    stale = collect(now=NOW, tz=LONDON, today_file=p)
    assert stale.tasks == [] and stale.schedule == [] and stale.empty


def test_memory_plans_and_only_a_tomorrow_line_from_yesterday(tmp_path):
    write_memory(tmp_path, plans=["2026-12-01: hand in the essay"],
                 yesterday=["The user asked about Maxwell's equations.", "The user needs breakfast tomorrow at nine."])  # fmt: skip
    f = collect(now=NOW, tz=LONDON, memory_root=tmp_path)
    assert f.plans == ["- 2026-12-01: hand in the essay"]
    assert f.yesterday == "The user needs breakfast tomorrow at nine."
    write_memory(tmp_path, yesterday=["The user asked about Maxwell's equations."])
    assert collect(now=NOW, tz=LONDON, memory_root=tmp_path).empty


def test_missing_sources_and_a_broken_calendar_give_an_empty_day(tmp_path):
    class Broken:
        def between(self, *a, **k):
            raise RuntimeError("boom")

    f = collect(now=NOW, tz=LONDON, calendar=Broken(), today_file=tmp_path / "nope.json", memory_root=tmp_path / "none")
    assert f.empty and f.lines() == []


# --- notes ----------------------------------------------------------------------------------


def test_normal_note_lists_only_the_facts_and_the_shape(tmp_path):
    p = tmp_path / "today.json"
    write_today(p, NOW.date())
    t = note(collect(now=NOW, tz=LONDON, calendar=cal(), today_file=p, sleep_lock_at="00:00"))
    assert t.startswith("## This turn is a phone call: the daily briefing\n")
    assert "It is Tuesday 12:00 (afternoon)." in t
    assert "Use ONLY the facts listed below" in t and "3 to 5 short sentences" in t
    assert "FACTS:\n" in t and "Supervision" in t and "Read chapter 3" in t and "00:00" in t
    assert "Never use the user's name" in t and "Old meeting" not in t
    assert "{" not in t


def test_empty_note_says_so_and_asks_one_question():
    t = note(collect(now=NOW.replace(hour=8), tz=LONDON, sleep_lock_at="00:00"))
    assert "(morning)" in t
    assert "nothing on the calendar, no task and no plan for today" in t
    assert "what does the user plan to do today" in t and "Two sentences in total" in t
    assert "FACTS" not in t and "Do not mention the sleep lock." in t


def test_evening_first_presence_keeps_the_rest_of_the_day():
    f = collect(now=NOW.replace(hour=20), tz=LONDON, calendar=cal())
    assert f.events_today == ["- all day Bank holiday"]  # every timed event of today is over
    assert "(evening)" in note(f)


# --- LockFlow reason briefing ------------------------------------------------------------------


def test_answered_briefing_sets_the_note_once_and_audits(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.briefing = Briefing(clock=clock, tz=LONDON, calendar=cal())
    assert flow.call({"event": "rang", "reason": "briefing"}) == {"ok": True}
    assert flow.call({"event": "answered", "reason": "briefing", "sleep_lock_at": "00:00"}) == {"ok": True}
    t = flow.context({"proactive": True})["text"]
    assert "the daily briefing" in t and "Supervision" in t and "00:00" in t
    assert "the daily briefing" not in flow.context({"proactive": True})["text"]  # consumed by the first turn
    rows = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines() if x.strip()]
    brief = [r for r in rows if r.get("type") == "briefing_call" or r.get("action") == "briefing_call"
             or "briefing_call" in json.dumps(r)]  # fmt: skip
    assert len(brief) == 2 and '"empty": false' in json.dumps(brief[1])


def test_briefing_without_sources_uses_the_fallback_and_never_fails(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "briefing"})
    assert "nothing to report for today" in flow.context({"proactive": True})["text"]

    class Boom:
        def facts(self, *_):
            raise ValueError("x")

    flow.briefing = Boom()
    assert flow.call({"event": "answered", "reason": "briefing"}) == {"ok": True}
    assert "nothing to report for today" in flow.context({"proactive": True})["text"]


def test_declined_briefing_clears_the_note_and_unknown_events_are_refused(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.briefing = Briefing(clock=clock, tz=LONDON, calendar=cal())
    flow.call({"event": "answered", "reason": "briefing"})
    flow.call({"event": "declined", "reason": "briefing"})
    assert "the daily briefing" not in flow.context({"proactive": True})["text"]
    assert flow.call({"event": "exploded", "reason": "briefing"})["ok"] is False


def test_briefing_is_a_call_reason_for_the_core_turn_and_the_bridge():
    assert "briefing" in CALL_REASONS
    meta = DialogueService._meta({"proactive": True, "call": {"reason": "briefing", "answered_at": 1}})
    assert meta["call"]["reason"] == "briefing"


def test_opening_report_of_a_briefing_is_audited_as_briefing_call(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    r = flow.opening({"reason": "briefing", "text": "x", "greeting": False, "first_token_ms": 10})
    assert r["logged"] == "briefing_call"


# --- subtitle separator (regression: separator shown on the call page, 2026-12-13) ---------------------


LEAKS = [
    f"{HELLO_JA} ||EN|| Good morning.",
    f"{HELLO_JA} {BAR}{BAR}EN{BAR}{BAR} Good morning.",
    f"{HELLO_JA} {BAR}{BAR}{FW_EN}{BAR}{BAR} Good morning.",
    f"{HELLO_JA} ||{FW_EN}|| Good morning.",
    f"{HELLO_JA} EN|| Good morning.",
    f"{HELLO_JA} ||EN| Good morning.",
    f"{HELLO_JA} |EN| Good morning.",
    f"{HELLO_JA} || EN || Good morning.",
    f"{HELLO_JA} ||EN|| Good morning. ||EN|",
    f"{HELLO_JA} ||EN|| Good morning. ||E",
    f"{HELLO_JA} ||EN|| Good morning. |EN",
    f"{HELLO_JA} ||EN|| ||EN|| Good morning.",
    f"[joy] {HELLO_JA} ||EN|| [joy] Good morning.",
]


def test_subtitle_never_shows_the_separator():
    for reply in LEAKS:
        parts = split_reply(reply)
        assert parts == [{"speech": HELLO_JA, "subtitle": "Good morning."}], reply
        units = speech_units(reply)
        assert units[0]["subtitle"] == "Good morning." and "EN" not in units[0]["speech"], reply


def test_subtitle_cleaner_keeps_ordinary_english():
    assert clean_subtitle("ENGLISH and EN are fine; so is a | pipe.") == "ENGLISH and EN are fine; so is a | pipe."
    assert clean_subtitle("Done. ||EN||") == "Done."
    assert clean_subtitle("Monolingual", None) == "Monolingual"
