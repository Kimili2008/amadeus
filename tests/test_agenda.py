"""AMA-20: FileCalendar (Amadeus.app snapshot), agenda block, today.json tick, hub routes, OLV injection."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from core.agenda import agenda_payload, agenda_text, calendar_from_config, complete_task, register_agenda
from core.config import CalendarConfig, REPO_ROOT
from core.context import ContextBuilder, load_today
from core.events import CalendarPoller, FileCalendar, StubCalendar, parse_snapshot
from core.hub import Hub
from tests.conftest import LONDON, make_batch, make_config

OLV_DIR = REPO_ROOT / "integrations" / "olv"
if str(OLV_DIR) not in sys.path:
    sys.path.insert(0, str(OLV_DIR))

import agenda_context  # noqa: E402
import intent  # noqa: E402
import llm_actions  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=LONDON)


def snapshot(generated: datetime = NOW, status: str = "granted", events: list | None = None) -> dict:
    return {
        "version": 1, "generated_at": generated.isoformat(), "status": status, "timezone": "Europe/London",
        "calendars": [{"id": "c1", "title": "Uni", "on": True}],
        "events": events if events is not None else [
            {"id": "e1@1", "title": "Analog Circuits lecture", "start": "2026-12-01T12:05:00+00:00",
             "end": "2026-12-01T13:00:00+00:00", "all_day": False, "calendar": "Uni", "location": "Room 2.14"},
            {"id": "e2@1", "title": "Pay day", "start": "2026-12-01T00:00:00+00:00",
             "end": "2026-12-01T23:59:59+00:00", "all_day": True, "date": "2026-12-01", "calendar": "Uni"},
            {"id": "e3@1", "title": "Philosophy seminar", "start": "2026-12-02T14:00:00+00:00",
             "end": "2026-12-02T15:00:00+00:00", "all_day": False, "calendar": "Uni"},
            {"id": "e4@1", "title": "Next week", "start": "2026-12-05T09:00:00+00:00", "all_day": False},
            {"title": "broken, no start"},
        ],
    }  # fmt: skip


def write_snapshot(path: Path, data: dict | str) -> Path:
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


class Warn(list):
    def __call__(self, msg: str) -> None:
        self.append(msg)


# --- snapshot / FileCalendar ----------------------------------------------------------


def test_parse_snapshot_skips_bad_events() -> None:
    entries, generated, status = parse_snapshot(json.dumps(snapshot()))
    assert status == "granted" and generated == NOW
    assert [e.id for e in entries] == ["e1@1", "e2@1", "e3@1", "e4@1"]
    assert entries[1].all_day and entries[0].location == "Room 2.14" and entries[0].calendar == "Uni"


def test_file_calendar_upcoming_and_between(tmp_path: Path) -> None:
    cal = FileCalendar(write_snapshot(tmp_path / "c.json", snapshot()), warn=Warn())
    assert [e.title for e in cal.upcoming(NOW, timedelta(minutes=10))] == ["Analog Circuits lecture"]
    day = cal.between(NOW.replace(hour=0), NOW.replace(hour=0) + timedelta(days=1), now=NOW)
    assert [e.title for e in day] == ["Pay day", "Analog Circuits lecture"]  # all-day first
    assert cal.problem is None


def test_all_day_entries_never_get_a_reminder(tmp_path: Path) -> None:
    ev = [{"id": "a", "title": "Holiday", "start": "2026-12-02T00:00:00+00:00", "all_day": True}]
    cal = FileCalendar(write_snapshot(tmp_path / "c.json", snapshot(events=ev)), warn=Warn())
    late = datetime(2026, 12, 1, 23, 55, tzinfo=LONDON)
    assert cal.upcoming(late, timedelta(minutes=10)) == []


@pytest.mark.parametrize(
    ("content", "problem"),
    [(None, "missing"), ("{not json", "unreadable"), (snapshot(status="denied"), "calendar access")],
)
def test_file_calendar_unusable_is_empty_and_logs_once(tmp_path: Path, content, problem) -> None:
    path = tmp_path / "c.json"
    if content is not None:
        write_snapshot(path, content)
    warn = Warn()
    cal = FileCalendar(path, warn=warn)
    for _ in range(3):
        assert cal.upcoming(NOW, timedelta(hours=1)) == []
        assert cal.between(NOW, NOW + timedelta(days=1)) == []
    assert len(warn) == 1 and problem in warn[0]


def test_file_calendar_stale_then_fresh(tmp_path: Path) -> None:
    path = write_snapshot(tmp_path / "c.json", snapshot(generated=NOW - timedelta(hours=2)))
    warn = Warn()
    cal = FileCalendar(path, max_age_s=900, warn=warn)
    assert cal.upcoming(NOW, timedelta(minutes=10)) == [] and "stale" in (cal.problem or "")
    write_snapshot(path, snapshot(generated=NOW))
    os.utime(path, (NOW.timestamp() + 5, NOW.timestamp() + 5))  # force a new mtime
    assert len(cal.upcoming(NOW, timedelta(minutes=10))) == 1
    assert cal.problem is None and len(warn) == 1


def test_poller_reminds_from_real_snapshot(tmp_path: Path, clock) -> None:
    cal = FileCalendar(write_snapshot(tmp_path / "c.json", snapshot()), warn=Warn())
    poller = CalendarPoller(cal, clock, lead_times_min=[10])
    events = poller.poll()
    assert [e.payload["title"] for e in events] == ["Analog Circuits lecture"]
    assert events[0].payload["minutes_until_start"] == 5
    clock.advance(60)
    assert poller.poll() == []  # fires once


# --- config ---------------------------------------------------------------------------


def test_calendar_from_config(tmp_path: Path) -> None:
    assert calendar_from_config(make_config(tmp_path)) is None  # nothing configured (tests, old configs)
    stub = tmp_path / "stub.json"
    stub.write_text("[]", encoding="utf-8")
    both = CalendarConfig(stub_file=str(stub), snapshot_file=str(tmp_path / "c.json"))
    assert isinstance(calendar_from_config(make_config(tmp_path, calendar=both)), StubCalendar)  # backward compatible
    snap = CalendarConfig(snapshot_file=str(tmp_path / "c.json"), snapshot_max_age_s=60)
    cal = calendar_from_config(make_config(tmp_path, calendar=snap))
    assert isinstance(cal, FileCalendar) and cal.max_age == timedelta(seconds=60)
    forced = calendar_from_config(make_config(tmp_path, calendar=CalendarConfig(source="file")))
    assert isinstance(forced, FileCalendar) and forced.path.name == "calendar.json"


def test_repo_config_uses_app_snapshot() -> None:
    from core.config import load_config

    cal = calendar_from_config(load_config())
    folder = "AppData/Local/Amadeus" if sys.platform == "win32" else "Application Support/Amadeus"
    assert isinstance(cal, FileCalendar) and folder in cal.path.as_posix()


# --- context / agenda -----------------------------------------------------------------


def _today(cfg, date: str = "2026-12-01") -> Path:
    p = cfg.resolve(cfg.paths.today_file)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "date": date, "schedule": [], "notes": ["n1"],
        "open_tasks": [{"id": "t1", "title": "Problem sheet 5", "due": "2026-12-03"},
                       {"id": "t2", "title": "Read Descartes"}, {"title": "Read Hume"}],
        "completed_tasks": [{"title": "Lecture notes"}],
    }), encoding="utf-8")  # fmt: skip
    return p


def test_context_builder_includes_today_and_tomorrow(tmp_path: Path, persona, log) -> None:
    cfg = make_config(tmp_path)
    cal = FileCalendar(write_snapshot(tmp_path / "c.json", snapshot()), warn=Warn())
    from core.events import Event, EventKind

    batch = make_batch(Event(kind=EventKind.SYSTEM, source="t", created_at=NOW))
    text = ContextBuilder(cfg, persona, log, cal).state_message(batch, NOW)
    assert "## Calendar (real, today and tomorrow)" in text
    assert "12:05-13:00 Analog Circuits lecture @ Room 2.14" in text
    assert "all day Pay day" in text and "14:00-15:00 Philosophy seminar" in text
    assert "Next week" not in text
    assert "## Calendar" not in ContextBuilder(cfg, persona, log).state_message(batch, NOW)  # none configured


def test_agenda_text_and_payload(tmp_path: Path) -> None:
    cfg = make_config(tmp_path)
    _today(cfg, "2026-11-30")
    cal = FileCalendar(write_snapshot(tmp_path / "c.json", snapshot()), warn=Warn())
    text = agenda_text(cfg, cal, NOW)
    assert "Today (Tue 2026-12-01):" in text and "Tomorrow (Wed 2026-12-02):" in text
    assert "- open [t1] Problem sheet 5 (due 2026-12-03)" in text and "- open [-] Read Hume" in text
    assert "dated 2026-11-30; tasks carried over" in text and "- done Lecture notes" in text
    payload = agenda_payload(cfg, cal, NOW)
    assert [e["title"] for e in payload["tomorrow"]] == ["Philosophy seminar"]
    assert payload["text"] == text and payload["calendar_problem"] is None
    empty = agenda_text(cfg, None, NOW)
    assert "(nothing in the calendar)" in empty


# --- today.json tick -------------------------------------------------------------------


def test_load_today_accepts_task_ids(tmp_path: Path) -> None:
    cfg = make_config(tmp_path)
    plan, problem = load_today(_today(cfg))
    assert problem is None and plan is not None and plan.open_tasks[0].id == "t1"


def test_repo_today_example_still_valid() -> None:
    plan, problem = load_today(REPO_ROOT / "config" / "today.example.json")
    assert problem is None and plan is not None


def test_complete_task_by_id_title_prefix(tmp_path: Path) -> None:
    p = _today(make_config(tmp_path))
    assert complete_task(p, "T1")["title"] == "Problem sheet 5"
    assert complete_task(p, "read hume")["title"] == "Read Hume"
    assert complete_task(p, "Read")["title"] == "Read Descartes"  # unique prefix now
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["open_tasks"] == [] and len(data["completed_tasks"]) == 4 and data["notes"] == ["n1"]
    assert not [f for f in p.parent.iterdir() if f.name.startswith(".today")]  # no temp left


def test_complete_task_ambiguous_missing_or_broken(tmp_path: Path) -> None:
    p = _today(make_config(tmp_path))
    before = p.read_text(encoding="utf-8")
    assert complete_task(p, "Read") is None  # two "Read ..." tasks
    assert complete_task(p, "nope") is None and complete_task(p, "  ") is None
    assert p.read_text(encoding="utf-8") == before
    assert complete_task(tmp_path / "missing.json", "t1") is None
    p.write_text("{bad", encoding="utf-8")
    assert complete_task(p, "t1") is None


# --- hub routes -------------------------------------------------------------------------


def test_hub_context_today_and_task_done(tmp_path: Path, clock) -> None:
    cfg = make_config(tmp_path)
    p = _today(cfg)
    hub = Hub(0)
    register_agenda(hub, cfg, StubCalendar(), clock)
    code, body = hub._get("context/today")
    assert code == 200 and "Problem sheet 5" in body["text"] and body["today"] == []
    assert hub._get("nope")[0] == 404
    assert hub._post("task/done", {"task": "t2"})[0] == 200
    assert hub._post("task/done", {"task": "t2"})[0] == 404
    assert hub._post("task/done", {})[0] == 400
    assert [t["title"] for t in json.loads(p.read_text(encoding="utf-8"))["open_tasks"]] == ["Problem sheet 5", "Read Hume"]


def test_hub_get_route_over_http(tmp_path: Path, clock) -> None:
    import urllib.request

    cfg = make_config(tmp_path)
    hub = Hub(0).start()
    try:
        register_agenda(hub, cfg, None, clock)
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"{hub.url}/context/today", timeout=5) as r:
            data = json.loads(r.read())
        assert "Tasks (today.json):" in data["text"]
    finally:
        hub.stop()


# --- OLV bridge side ----------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_agenda_cache_ttl_and_failure() -> None:
    calls: list[str] = []
    state = {"fail": False}
    t = Clock()

    def fetch(url: str, timeout: float) -> dict:
        calls.append(url)
        if state["fail"]:
            raise OSError("refused")
        return {"text": f"block {len(calls)}"}

    cache = agenda_context.AgendaCache("http://x/context/today", fetch=fetch, now=t, ttl_s=60, fail_ttl_s=15)
    assert cache.text() == "block 1" and cache.text() == "block 1" and len(calls) == 1
    t.t = 61
    state["fail"] = True
    assert cache.text() == "" and len(calls) == 2
    t.t = 70
    assert cache.text() == "" and len(calls) == 2  # failure cached
    t.t = 80
    state["fail"] = False
    assert cache.text() == "block 3"


def test_augment_system_and_with_agenda(monkeypatch) -> None:
    cache = agenda_context.AgendaCache(fetch=lambda u, t: {"text": "Today: lab 14:00"}, now=Clock())
    out = agenda_context.augment_system("PERSONA", cache)
    assert out.startswith("PERSONA\n\n## The user's schedule") and "Today: lab 14:00" in out and "task_done" in out
    down = agenda_context.AgendaCache(fetch=lambda u, t: (_ for _ in ()).throw(OSError()), now=Clock())
    assert agenda_context.augment_system("PERSONA", down) == "PERSONA"

    monkeypatch.setattr(agenda_context, "_CACHE", cache)
    args, kw = llm_actions.with_agenda((["m"], "SYS"), {"tools": None})
    assert args[0] == ["m"] and "lab 14:00" in args[1] and kw == {"tools": None}
    args, kw = llm_actions.with_agenda((["m"],), {"system": "SYS"})
    assert "lab 14:00" in kw["system"]
    args, kw = llm_actions.with_agenda((), {"messages": ["m"]})
    assert "lab 14:00" in kw["system"]


def test_wrapped_completion_sees_agenda(monkeypatch) -> None:
    import asyncio

    monkeypatch.setattr(agenda_context, "_CACHE", agenda_context.AgendaCache(fetch=lambda u, t: {"text": "AGENDA"}, now=Clock()))
    seen: dict = {}

    async def completion(messages, system=None, tools=None):
        seen["system"] = system
        yield "hello"

    async def run() -> list:
        return [x async for x in llm_actions.wrap_chat_completion(completion)(["m"], "SYS")]

    assert asyncio.run(run()) == ["hello"]
    assert seen["system"].startswith("SYS") and "AGENDA" in seen["system"]


def test_task_done_action_validation_and_routing() -> None:
    actions, drops = llm_actions.parse_payload('[{"name":"task_done","args":{"task":"t1"}}]')
    assert actions == [{"type": "task_done", "task": "t1", "intent": "task_done"}] and drops == []
    assert llm_actions.parse_payload('{"name":"task_done","args":{"task":""}}')[0] == []
    assert llm_actions.parse_payload('{"name":"task_done","args":{"id":"t1"}}')[0] == []
    posted: list = []

    def poster(url, body, timeout):
        posted.append((url, body))
        return 200

    assert intent.send_intent(actions[0], poster=poster) == "hub"
    assert posted == [("http://127.0.0.1:12394/task/done", {"task": "t1"})]  # never to hands
    assert intent.send_intent(actions[0], poster=lambda u, b, t: 404) == "failed"
