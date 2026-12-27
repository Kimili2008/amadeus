"""BRIEF13: the daily briefing call (call reason `briefing`).

The app rings once per day at the first presence (launch, wake, unlock). When the call is answered it posts
/lock/call {"event": "answered", "reason": "briefing"}; LockFlow then sets the call note built here, and the
call's first (proactive) turn reads it through /lock/context, like the lock_end and night calls.

The note is built from facts only, at answer time:
- the calendar: today's entries that are not over yet, and tomorrow's entries before 12:00;
- data/today.json: schedule and open tasks, only when its `date` is today (a stale file is ignored);
- memory plans.md: up to 3 dated plan lines;
- yesterday's day summary (memory days/<yesterday>.md): one line, only if it mentions "tomorrow";
- the sleep lock start the app reports (optional).
With none of these it is an empty day: one short line saying so plus one question about today's plan.
Generic: no persona or character rules here; the persona decides the voice and the subtitle format.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from core.events import CalendarEntry, CalendarSource

MAX_EVENTS = 6
MAX_TASKS = 4
MAX_PLANS = 3
MAX_LINE = 120
TOMORROW_UNTIL = time(12, 0)

BRIEFING_HEAD = (
    "## This turn is a phone call: the daily briefing\n"
    "You are calling with the user's briefing for today. It is {now}.\n"
    "Use ONLY the facts listed below. Never add events, tasks, times, places, deadlines or weather that are not "
    "listed, and never guess what the user did. Leave out anything that is already over.\n"
)
BRIEFING_FULL = (
    "Say 3 to 5 short sentences, in this order: a greeting that fits the time of day; the fixed events with "
    "their times; one task or plan; one short question or nudge.\n"
)
BRIEFING_EMPTY = (
    "There is nothing on the calendar, no task and no plan for today. Say exactly that in one short sentence, "
    "then ask one short question: what does the user plan to do today. Two sentences in total, nothing else.\n"
)
BRIEFING_TAIL = (
    "{language} Never use the user's name. Do not mention calendars, "
    "files, memory, apps or \"the system\". Do not mention idle time. The earlier conversation does not change "
    "this: give the briefing above, not a reply to an older topic."
)
# LANG2: the voice / subtitle language named in the note (it was "your usual language", and a model whose history
# was in another language spoke that one). Generic: language names only.
LANGUAGE_ONE = "Speak only {voice}, one language, no subtitle part."
LANGUAGE_TWO = "Speak {voice}; write the subtitle part in {subtitle}, in the usual subtitle format."
LANGUAGE_UNKNOWN = "Speak in your usual language and subtitle format."


def language_line() -> str:
    """The language sentence of the note, from the current voice / subtitle setting (core.language)."""
    try:
        from core.language import NAMES, current

        prefs = current()
        voice, sub = NAMES[prefs.voice], NAMES[prefs.subtitle]
    except Exception:  # noqa: BLE001 - no setting: the persona's own format
        return LANGUAGE_UNKNOWN
    return LANGUAGE_ONE.format(voice=voice) if voice == sub else LANGUAGE_TWO.format(voice=voice, subtitle=sub)

_BULLET = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
_TOMORROW = re.compile(r"\btomorrow\b", re.IGNORECASE)


def _part_of_day(local: datetime) -> str:
    h = local.hour
    if 5 <= h < 12:
        return "morning"
    if 12 <= h < 18:
        return "afternoon"
    return "evening"


def _clip(text: str, n: int = MAX_LINE) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "\u2026"


def _entry(e: CalendarEntry, tz: Any) -> str:
    if e.all_day:
        when = "all day"
    else:
        when = e.start.astimezone(tz).strftime("%H:%M")
        if e.end is not None and e.end > e.start:
            when += "-" + e.end.astimezone(tz).strftime("%H:%M")
    loc = f" @ {_clip(e.location, 60)}" if e.location else ""
    return f"- {when} {_clip(e.title, 80)}{loc}"


def _not_over(e: CalendarEntry, now: datetime) -> bool:
    if e.all_day:
        return True
    end = e.end if e.end is not None and e.end > e.start else e.start
    return end > now


def _hhmm_minutes(s: str | None) -> int | None:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", s or "")
    if not m or int(m.group(1)) > 24 or int(m.group(2)) > 59:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _body_bullets(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    if text.startswith("---"):  # front matter
        end = text.find("\n---", 3)
        text = text[end + 4:] if end >= 0 else ""
    out = []
    for line in text.splitlines():
        m = _BULLET.match(line)
        if m:
            out.append(m.group(1))
    return out


@dataclass
class BriefingFacts:
    now: datetime
    events_today: list[str] = field(default_factory=list)
    events_tomorrow: list[str] = field(default_factory=list)
    schedule: list[str] = field(default_factory=list)
    tasks: list[str] = field(default_factory=list)
    plans: list[str] = field(default_factory=list)
    yesterday: str | None = None
    sleep_lock_at: str | None = None
    calendar_problem: str | None = None

    @property
    def empty(self) -> bool:
        """No events, tasks or plans (the sleep lock time alone does not make a briefing)."""
        return not (self.events_today or self.events_tomorrow or self.schedule or self.tasks or self.plans
                    or self.yesterday)  # fmt: skip

    def lines(self) -> list[str]:
        out: list[str] = []
        if self.events_today:
            out += ["Calendar, today (not over yet):", *self.events_today]
        if self.events_tomorrow:
            out += ["Calendar, tomorrow morning:", *self.events_tomorrow]
        if self.schedule:
            out += ["Today's plan:", *self.schedule]
        if self.tasks:
            out += ["Open tasks:", *self.tasks]
        if self.plans:
            out += ["Plans the user mentioned earlier (dated; mention only those for today):", *self.plans]
        if self.yesterday:
            out += ["Said yesterday:", f"- {self.yesterday}"]
        if self.sleep_lock_at:
            out += [f"Tonight's sleep lock starts at {self.sleep_lock_at} (mention only if it fits)."]
        return out


def collect(*, now: datetime, tz: Any, calendar: CalendarSource | None = None, today_file: str | Path | None = None,
            memory_root: str | Path | None = None, sleep_lock_at: str | None = None) -> BriefingFacts:  # fmt: skip
    """Gather today's facts. Every source fails to nothing on its own."""
    local = now.astimezone(tz)
    today = local.date()
    facts = BriefingFacts(now=local)
    if calendar is not None:
        facts.calendar_problem = getattr(calendar, "problem", None)
        try:
            facts.events_today = [_entry(e, tz) for e in _day(calendar, today, tz, now) if _not_over(e, now)][:MAX_EVENTS]
            limit = datetime.combine(today + timedelta(days=1), TOMORROW_UNTIL, tzinfo=tz)
            facts.events_tomorrow = [_entry(e, tz) for e in _day(calendar, today + timedelta(days=1), tz, now)
                                     if not e.all_day and e.start < limit][:MAX_EVENTS]  # fmt: skip
        except Exception:  # noqa: BLE001 - a broken calendar gives no events, never a failed call
            facts.events_today, facts.events_tomorrow = [], []
    if today_file is not None:
        _today_json(facts, Path(today_file), today, local)
    if memory_root is not None:
        _memory(facts, Path(memory_root), today)
    if isinstance(sleep_lock_at, str) and _hhmm_minutes(sleep_lock_at) is not None:
        facts.sleep_lock_at = sleep_lock_at.strip()
    return facts


def _day(calendar: CalendarSource, day: date, tz: Any, now: datetime) -> list[CalendarEntry]:
    start = datetime.combine(day, time(0), tzinfo=tz)
    entries = list(calendar.between(start, start + timedelta(days=1), now=now))
    return sorted(entries, key=lambda e: (not e.all_day, e.start))


def _today_json(facts: BriefingFacts, path: Path, today: date, local: datetime) -> None:
    from core.context import load_today

    try:
        plan, _ = load_today(path)
    except Exception:  # noqa: BLE001
        plan = None
    if plan is None or plan.date != today:  # a stale file is not today's plan
        return
    now_min = local.hour * 60 + local.minute
    for s in plan.schedule:
        end = _hhmm_minutes(s.end) if s.end else _hhmm_minutes(s.start)
        if end is not None and end <= now_min:
            continue
        when = s.start + (f"-{s.end}" if s.end else "")
        loc = f" @ {_clip(s.location, 60)}" if s.location else ""
        facts.schedule.append(f"- {when} {_clip(s.title, 80)}{loc}")
    facts.schedule = facts.schedule[:MAX_EVENTS]
    for t in plan.open_tasks[:MAX_TASKS]:
        due = f" (due {t.due})" if t.due else ""
        facts.tasks.append(f"- {_clip(t.title, 80)}{due}")


def _memory(facts: BriefingFacts, root: Path, today: date) -> None:
    facts.plans = [f"- {_clip(p)}" for p in _body_bullets(root / "plans.md")][:MAX_PLANS]
    yesterday = today - timedelta(days=1)
    for line in _body_bullets(root / "days" / f"{yesterday.isoformat()}.md"):
        if _TOMORROW.search(line):
            facts.yesterday = _clip(line)
            break


def note(facts: BriefingFacts) -> str:
    """The call note for the briefing's first turn."""
    now = f"{facts.now.strftime('%A %H:%M')} ({_part_of_day(facts.now)})"
    head = BRIEFING_HEAD.format(now=now)
    if facts.empty:
        body = BRIEFING_EMPTY
        if facts.sleep_lock_at:
            body += "Do not mention the sleep lock.\n"
        return head + body + BRIEFING_TAIL.format(language=language_line())
    return (head + BRIEFING_FULL + "FACTS:\n" + "\n".join(facts.lines()) + "\n"
            + BRIEFING_TAIL.format(language=language_line()))


class Briefing:
    """Bound to the live sources; `note(sleep_lock_at)` is called when the briefing call is answered."""

    def __init__(self, *, clock: Any, tz: Any, calendar: CalendarSource | None = None,
                 today_file: str | Path | None = None, memory_root: str | Path | None = None) -> None:  # fmt: skip
        self.clock = clock
        self.tz = tz
        self.calendar = calendar
        self.today_file = today_file
        self.memory_root = memory_root

    def facts(self, sleep_lock_at: str | None = None) -> BriefingFacts:
        return collect(now=self.clock.now(), tz=self.tz, calendar=self.calendar, today_file=self.today_file,
                       memory_root=self.memory_root, sleep_lock_at=sleep_lock_at)  # fmt: skip

    def note(self, sleep_lock_at: str | None = None) -> str:
        return note(self.facts(sleep_lock_at))
