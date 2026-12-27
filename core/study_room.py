"""STUDY-ROOM: a solo study session with a goal, a length and an optional strict lock.

It adds no blocking of its own: study mode is core/study.py, the strict lock is core/lock.py (LockFlow.start_strict, the
root helper and blocklist.yaml). The room keeps the running session (data/state/study_room.json, so a restarted core goes
on with it) and writes one record per finished session (data/state/study_sessions.json), shown on Footprints.

Hub routes (127.0.0.1 only):
    GET  /study/room          {"ok", "active": session | null}
    GET  /study/room/setup    {"ok", "strict": {"available", "reason", "max_minutes", "categories"}}
    POST /study/room/start    {"goal", "minutes", "topic"?: {"curriculum_id", "topic_id", "title"}, "strict", "blocklist"}
    POST /study/room/end      ends an open session; 409 while the strict lock runs
    POST /study/room/cards    {"count", "session"?}: review cards were added (Slice 2 calls this, or `add_cards`)
    GET  /study/sessions      {"ok", "sessions"} newest first
SSE: study.room {"what": "started" | "ended" | "cards"}.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from core.stuck_points import StuckPointStore
from core.topic_links import of_session, session_ref

MAX_GOAL = 120
MAX_MINUTES = 480       # without a lock; the strict lock has the helper's own cap (LockFlow.strict_info)
TICK_S = 30.0           # the timer is re-armed at least this often, so a Mac that slept still ends the session on wake
Reply = tuple[int, dict[str, Any]]


def _timer(seconds: float, fn: Callable[[], None]) -> threading.Timer:
    t = threading.Timer(seconds, fn)
    t.daemon = True
    t.start()
    return t


def _line(value: Any, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _topic(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    out = {k: _line(value.get(k), 160) for k in ("curriculum_id", "topic_id", "title")}
    return out if all(out.values()) else None


class SessionStore(StuckPointStore):
    """The finished sessions: the same atomic JSON list as the stuck points, with records of its own."""

    def append(self, rec: dict[str, Any]) -> None:
        with self._lock:
            self._save([*self._load(), rec])

    def add_cards(self, session_id: str, count: int) -> bool:
        with self._lock:
            items = self._load()
            rec = next((x for x in items if x.get("id") == session_id), None)
            if rec is None:
                return False
            rec["cards_added"] = int(rec.get("cards_added") or 0) + count
            self._save(items)
            return True


class StudyRoom:
    def __init__(
        self, study: Any, lock: Any, state_dir: str | Path, points: StuckPointStore, *,
        publish: Callable[[str, dict[str, Any]], Any] | None = None, timer: Callable[[float, Callable[[], None]], Any] = _timer,
    ) -> None:  # fmt: skip
        self.study, self.lock, self.points = study, lock, points
        self.clock, self.tz = lock.clock, lock.tz
        self.path = Path(state_dir) / "study_room.json"
        self.sessions = SessionStore(Path(state_dir) / "study_sessions.json")
        self._publish, self._timer = publish, timer
        self.links: Any = None       # core.topic_links.TopicLinks: the curriculum topic of a finished session
        self._mu = threading.RLock()
        self._active = self._load()
        if self._active and self._active["strict"]:   # a restarted core keeps the lock's refusal
            lock.hold(self._start(), self._end(), self._active["blocklist"])
        study.lock_flow, study.room = lock, self
        self.tick()

    # --- the running session --------------------------------------------------------------

    def _load(self) -> dict[str, Any] | None:
        try:
            s = json.loads(self.path.read_text(encoding="utf-8"))
            if datetime.fromisoformat(s["end"]) <= datetime.fromisoformat(s["start"]):
                return None
            return {"id": str(s["id"]), "goal": str(s["goal"]), "topic": _topic(s.get("topic")), "start": s["start"], "end": s["end"],
                    "planned_minutes": int(s["planned_minutes"]), "strict": s["strict"] is True,
                    "blocklist": [str(x) for x in s.get("blocklist") or []], "cards_added": int(s.get("cards_added") or 0)}  # fmt: skip
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def _save(self) -> None:
        if self._active is None:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self._active, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def _start(self) -> datetime:
        return datetime.fromisoformat(self._active["start"])  # type: ignore[index]

    def _end(self) -> datetime:
        return datetime.fromisoformat(self._active["end"])  # type: ignore[index]

    def open_session(self) -> bool:
        """A session without a strict lock runs: it may be ended at any time, by voice too."""
        with self._mu:
            return self._active is not None and not self._active["strict"]

    def active(self) -> dict[str, Any] | None:
        with self._mu:
            self.tick()
            if self._active is None:
                return None
            end = self._end()
            return {**self._active, "seconds_left": max(0, int((end - self.clock.now()).total_seconds())),
                    "until": end.astimezone(self.tz).strftime("%H:%M")}  # fmt: skip

    def tick(self) -> None:
        """Ends the session once its time is over, else arms the next look."""
        with self._mu:
            if self._active is None:
                return
            left = (self._end() - self.clock.now()).total_seconds()
            if left <= 0:
                self._finish("completed")

    def _arm(self) -> None:
        def look() -> None:
            with self._mu:
                self.tick()
                if self._active is not None:
                    self._arm()

        left = (self._end() - self.clock.now()).total_seconds()
        self._timer(min(TICK_S, max(0.05, left)), look)

    def resume(self) -> None:
        """Called once the hub is wired: goes on with the session of the last run."""
        with self._mu:
            if self._active is not None:
                self._arm()

    # --- start and end --------------------------------------------------------------------

    def start(self, body: dict[str, Any]) -> Reply:
        goal, minutes, strict = _line(body.get("goal"), MAX_GOAL), body.get("minutes"), body.get("strict") is True
        topic = _topic(body.get("topic"))
        if not goal:
            return 400, {"ok": False, "error": "Write a goal first."}
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= MAX_MINUTES:
            return 400, {"ok": False, "error": f"Choose between 1 and {MAX_MINUTES} minutes."}
        with self._mu:
            self.tick()
            if self._active is not None:
                return 409, {"ok": False, "error": "A study session is already running."}
            if not self.study.cfg.enabled:
                return 409, {"ok": False, "error": "Study mode is off in the settings file."}
            # whole seconds: the helper keeps no fractions, and both must end at the same moment
            start = self.clock.now().replace(microsecond=0)
            end, blocklist = start + timedelta(minutes=minutes), []
            if strict:
                asked = body.get("blocklist")
                blocklist = [x for x in asked if isinstance(x, str)] if isinstance(asked, list) else []
                error = self.lock.start_strict(start, end, blocklist)
                if error:
                    return 409, {"ok": False, "error": error, "strict_unavailable": True}
            self._active = {"id": uuid.uuid4().hex[:12], "goal": goal, "topic": topic, "start": start.isoformat(), "end": end.isoformat(),
                            "planned_minutes": minutes, "strict": strict, "blocklist": blocklist, "cards_added": 0}  # fmt: skip
            self._save()
            self.study.request("enter", source="room", window=False)   # the page shrinks itself to the orb
            self._arm()
            self._tell("started")
            return 200, {"ok": True, "active": self.active()}

    def end(self, _body: dict[str, Any] | None = None) -> Reply:
        with self._mu:
            self.tick()
            if self._active is None:
                return 409, {"ok": False, "error": "No study session is running."}
            refused = self.study.strict_refusal("exit", "room")
            if refused is not None:
                return refused
            return 200, {"ok": True, "session": self._finish("ended")}

    def on_study_left(self) -> None:
        """Study mode was ended on another path (voice, text, CLI, the end of the lock): the session ends with it."""
        with self._mu:
            if self._active is not None:
                self._finish("completed" if self.clock.now() >= self._end() else "ended")

    def _finish(self, outcome: str) -> dict[str, Any]:
        s, start, planned_end = self._active, self._start(), self._end()
        assert s is not None
        end = min(self.clock.now(), planned_end)
        try:
            stuck = [p["id"] for p in self.points.list() if self._within(p.get("ts"), start, end)]
        except OSError:
            stuck = []
        rec = {"id": s["id"], "goal": s["goal"], "topic": s["topic"], "start": s["start"], "end": end.isoformat(),
               "planned_minutes": s["planned_minutes"], "actual_minutes": round((end - start).total_seconds() / 60, 1),
               "strict": s["strict"], "blocklist": s["blocklist"], "outcome": outcome, "stuck_points": stuck, "cards_added": s["cards_added"]}  # fmt: skip
        self.sessions.append(rec)    # first the record, then the session goes: a crash in between loses nothing
        self._active = None
        self._save()
        if self.links is not None:
            self.links.saved(session_ref(rec["id"]), of_session(rec)["topic"])
        if self.study.mode == "study":
            self.study.request("exit", source="room")
        self._tell("ended")
        return rec

    @staticmethod
    def _within(ts: Any, start: datetime, end: datetime) -> bool:
        try:
            return start <= datetime.fromisoformat(ts) <= end
        except (TypeError, ValueError):   # no time, or one without a zone
            return False

    # --- review cards (Slice 2) -----------------------------------------------------------

    def add_cards(self, count: int = 1, session_id: str | None = None) -> bool:
        """Review cards were made: counted for the running session, or for the finished one named by `session_id`."""
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 1000:
            return False
        with self._mu:
            self.tick()
            if self._active is not None and session_id in (None, self._active["id"]):
                self._active["cards_added"] += count
                self._save()
            elif session_id is None or not self.sessions.add_cards(session_id, count):
                return False
        self._tell("cards")
        return True

    def finished(self) -> list[dict[str, Any]]:
        """Newest first, each with its topic as it is linked now."""
        items = self.sessions.list()
        if self.links is None:
            return items
        topic = self.links.resolver()
        return [{**s, "topic": topic(session_ref(s.get("id")))} for s in items]

    # --- routes ---------------------------------------------------------------------------

    def _tell(self, what: str) -> None:
        if self._publish is not None:
            self._publish("study.room", {"what": what})

    def _cards(self, body: dict[str, Any]) -> Reply:
        sid = body.get("session")
        ok = self.add_cards(body.get("count", 1), sid if isinstance(sid, str) else None)
        return (200, {"ok": True}) if ok else (409, {"ok": False, "error": "no such session, or a bad count"})

    def register(self, hub: Any) -> StudyRoom:
        hub.on_get("study/room", lambda: {"ok": True, "active": self.active()})
        hub.on_get("study/room/setup", lambda: {"ok": True, "strict": self.lock.strict_info()})
        hub.on_get("study/sessions", lambda: {"ok": True, "sessions": self.finished()})
        hub.on("study/room/start", self.start)
        hub.on("study/room/end", self.end)
        hub.on("study/room/cards", self._cards)
        self.resume()
        return self
