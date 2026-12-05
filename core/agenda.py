"""AMA-20: today's/tomorrow's real calendar + today.json tasks, for both LLM paths.

- `calendar_from_config` picks the CalendarSource (stub file, Amadeus.app snapshot, or none).
- `agenda_lines` / `agenda_text` render a compact block (core Context Builder and OLV bridge).
- `complete_task` ticks an open task in data/today.json (atomic write).
- `register_agenda` wires the hub: GET /context/today, POST /task/done.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from core.config import DEFAULT_SNAPSHOT_FILE, AmadeusConfig
from core.events import CalendarEntry, CalendarSource, FileCalendar, StubCalendar

_TODAY_LOCK = threading.Lock()


def calendar_from_config(cfg: AmadeusConfig) -> CalendarSource | None:
    c = cfg.calendar
    use_stub = c.source == "stub" or (c.source == "auto" and c.stub_file)
    if use_stub:
        return StubCalendar.from_json(cfg.resolve(c.stub_file)) if c.stub_file else StubCalendar()
    if c.source == "file" or c.snapshot_file:
        return FileCalendar(cfg.resolve(c.snapshot_file or DEFAULT_SNAPSHOT_FILE), max_age_s=c.snapshot_max_age_s)
    return None


def _day_bounds(day: date, tz: Any) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), tzinfo=tz)
    return start, datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz)


def _entry_line(e: CalendarEntry, tz: Any) -> str:
    if e.all_day:
        when = "all day"
    else:
        when = e.start.astimezone(tz).strftime("%H:%M")
        if e.end is not None and e.end > e.start:
            when += "-" + e.end.astimezone(tz).strftime("%H:%M")
    loc = f" @ {e.location}" if e.location else ""
    return f"- {when} {e.title}{loc}"


def day_entries(calendar: CalendarSource | None, day: date, tz: Any, now: datetime) -> list[CalendarEntry]:
    if calendar is None:
        return []
    start, end = _day_bounds(day, tz)
    return list(calendar.between(start, end, now=now))


def calendar_lines(calendar: CalendarSource | None, now: datetime, tz: Any) -> list[str]:
    """Today + tomorrow from the real calendar, one line per entry."""
    local = now.astimezone(tz)
    out: list[str] = []
    for label, day in (("Today", local.date()), ("Tomorrow", local.date() + timedelta(days=1))):
        entries = day_entries(calendar, day, tz, now)
        out.append(f"{label} ({day.strftime('%a %Y-%m-%d')}):")
        out.extend(_entry_line(e, tz) for e in entries)
        if not entries:
            out.append("- (nothing in the calendar)")
    problem = getattr(calendar, "problem", None)
    if problem:
        out.append(f"(calendar note: {problem})")
    return out


def task_lines(cfg: AmadeusConfig, today: date) -> list[str]:
    from core.context import load_today

    plan, problem = load_today(cfg.resolve(cfg.paths.today_file))
    if plan is None:
        return [f"(no today.json: {problem})"]
    out = [] if plan.date == today else [f"(today.json is dated {plan.date}; tasks carried over)"]
    for t in plan.schedule:
        out.append(f"- plan {t.start}{'-' + t.end if t.end else ''} {t.title}{' @ ' + t.location if t.location else ''}")
    for t in plan.open_tasks:
        due = f" (due {t.due})" if t.due else ""
        out.append(f"- open [{t.id or '-'}] {t.title}{due}")
    for t in plan.completed_tasks:
        out.append(f"- done {t.title}")
    out.extend(f"- note: {n}" for n in plan.notes)
    return out or ["- (empty)"]


def agenda_text(cfg: AmadeusConfig, calendar: CalendarSource | None, now: datetime) -> str:
    tz = cfg.tz
    local = now.astimezone(tz)
    parts = [
        f"Now: {local.strftime('%A %Y-%m-%d %H:%M')} ({cfg.timezone})",
        "Calendar:", *calendar_lines(calendar, now, tz),
        "Tasks (today.json):", *task_lines(cfg, local.date()),
    ]  # fmt: skip
    return "\n".join(parts)


def agenda_payload(cfg: AmadeusConfig, calendar: CalendarSource | None, now: datetime) -> dict[str, Any]:
    tz = cfg.tz
    local = now.astimezone(tz)

    def entries(day: date) -> list[dict[str, Any]]:
        return [
            {"title": e.title, "start": e.start.isoformat(), "end": e.end.isoformat() if e.end else None,
             "all_day": e.all_day, "location": e.location, "calendar": e.calendar}
            for e in day_entries(calendar, day, tz, now)
        ]  # fmt: skip

    return {
        "now": local.isoformat(),
        "today": entries(local.date()),
        "tomorrow": entries(local.date() + timedelta(days=1)),
        "calendar_problem": getattr(calendar, "problem", None),
        "text": agenda_text(cfg, calendar, now),
    }


# --- today.json tick ------------------------------------------------------------------


def _norm(s: Any) -> str:
    return " ".join(str(s or "").lower().split())


def complete_task(path: str | Path, ref: str) -> dict[str, Any] | None:
    """Move the open task whose id (or exact title, case-insensitive; else a unique title
    prefix) matches `ref` to completed_tasks. Atomic write; other fields untouched.
    Returns the moved task, or None if nothing matched / the file is unusable."""
    p = Path(path)
    want = _norm(ref)
    if not want:
        return None
    with _TODAY_LOCK:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        tasks = data.get("open_tasks") if isinstance(data, dict) else None
        if not isinstance(tasks, list):
            return None
        dicts = [t for t in tasks if isinstance(t, dict)]
        hit = next((t for t in dicts if _norm(t.get("id")) == want), None)
        hit = hit or next((t for t in dicts if _norm(t.get("title")) == want), None)
        if hit is None:
            prefixed = [t for t in dicts if _norm(t.get("title")).startswith(want)]
            hit = prefixed[0] if len(prefixed) == 1 else None
        if hit is None:
            return None
        tasks.remove(hit)
        done = data.setdefault("completed_tasks", [])
        done.append(hit)
        _atomic_write(p, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return hit


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- hub ------------------------------------------------------------------------------


def register_agenda(hub: Any, cfg: AmadeusConfig, calendar: CalendarSource | None, clock: Any) -> None:
    """GET /context/today -> agenda payload; POST /task/done {"task": id-or-title}."""

    def get_today() -> dict[str, Any]:
        return agenda_payload(cfg, calendar, clock.now())

    def task_done(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        ref = body.get("task") or body.get("id")
        if not isinstance(ref, str) or not ref.strip():
            return 400, {"error": "task (id or title) required"}
        moved = complete_task(cfg.resolve(cfg.paths.today_file), ref)
        if moved is None:
            return 404, {"error": "no matching open task"}
        return 200, {"ok": True, "task": moved}

    hub.on_get("context/today", get_today)
    hub.on("task/done", task_done)
