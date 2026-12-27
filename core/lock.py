"""LOCK1: the study lock flow in the core (Amadeus Lock phase 1).

The root helper (a separate daemon) does the blocking; Amadeus.app talks to it over its Unix
socket and owns the confirm card, its timers and the window. The core keeps the parts that
belong to the conversation: it decides whether "I want to study" opens the card or starts
study mode as before, routes a spoken yes / no to the open card, says the fixed lines, runs
the study mode actions when a lock starts or ends, and writes every step to the audit log.

Hub routes (127.0.0.1 only):
    POST /lock/presence  the app, every 5 s and on each change:
                         {"helper": bool, "propose": bool, "phase": str, "lock": {...}|null}
    POST /lock/voice     dialogue: {"answer": "confirm"|"cancel"} -> {"handled": bool}
    POST /lock/started   the app: the helper accepted the lock {"kind", "start", "end"}
    POST /lock/failed    the app: the helper rejected it {"error": code}
    POST /lock/declined  the app: CANCEL, closed card, 60 s timeout, or voice cancel {"via"}
    POST /lock/ended     the app: a study lock went from locked to unlocked {"kind", "end"}
    POST /lock/call      the app: the lock_end call {"event": "ringing"|"answered"|"missed"|...}
    POST /lock/context   dialogue, per turn: {"proactive": bool} -> {"text": str}
    POST /lock/sleep_rule  LOCK3, the app: Settings SLEEP LOCK result {"enabled", "ok", "error"?, "window"?, "test"}
    POST /lock/sleep     LOCK3, the app: the nightly sleep lock {"event": "started"|"ended", "start", "end", ...}
    GET  /lock/status    {"available", "phase", "lock", ...}

SSE events (type field): lock_card, lock_voice_confirm, lock_voice_cancel, lock_started,
lock_failed, lock_declined, lock_ended. They are hints for the app; they are not replayed.

LOCK3: the root helper owns the nightly sleep rule (00:00-06:00) and starts the sleep lock by itself;
a study lock that runs into the window hands over to it without a gap. The core only audits what the
app reports, gives the LLM the night context, and writes the call notes (the 23:30 sleep_soon call and
the study-end call at a hand-over).

The core has no way to end a lock (the helper has no stop command). Study mode itself is
unchanged (core/study.py): the lock path only skips the 0.6 window shrink, because the app
switches to the small phone instead.

STUDY-ROOM: the study room's strict lock (`start_strict`) sends the helper the same `start` request as the app,
with the session's own end and the chosen categories of the same blocklist.yaml. The core then holds the end
itself (`hold`), so it refuses an early exit even when the app is closed or reports something else.
"""

from __future__ import annotations

import json
import re
import socket
import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core import lines
from core.actions import ActionAudit
from core.clock import Clock

PRESENCE_TTL_S = 15.0  # the app posts every 5 s; older than this = app gone, no lock offered
STUDY_LOCK = timedelta(hours=2)
COUNTDOWN_S = 5
CALL_NOTE_TTL_S = 180.0  # the answered lock_end call's first line must come within this window
PHASES = ("idle", "card", "list", "countdown", "starting", "error", "locked")
CARD_PHASES = ("card", "list", "countdown")  # voice answers are accepted only while the card is open
VOICE_ANSWERS = ("confirm", "cancel")
COMPANION_ORIGINS = ("companion", "kurisu")  # the lock was the companion's idea; "kurisu" is the old name on the wire

# Fixed lines, as the core says them by itself; the active plugin may say them its own way (core/lines.py).
CONFIRM_LINE = lines.NEUTRAL["lock_confirm"]
NO_LOCK_LINE = lines.NEUTRAL["lock_declined"]
FAILED_LINE = lines.NEUTRAL["lock_failed"]

# Per-turn context for the conversation LLM.
CTX_AVAILABLE = (
    "## Study lock\n"
    "The app can lock distracting sites and apps while the user studies. When the user asks to study (the study "
    "action), the app opens the study lock card instead of starting study mode at once: 2 hours, until {hhmm}, "
    "and it cannot be ended early. In that reply ask in one short line whether to lock; the user presses OK or "
    "says \"confirm\". Do not say that study mode or the lock has started."
)
CTX_CARD = (
    "## Study lock\n"
    "The study lock card is open now (2 hours, until {hhmm}; it cannot be ended early). The app handles a clear "
    "yes or no by itself. If the user's answer is unclear, ask again in one short line whether to lock. Never say "
    "the lock has started."
)
CTX_COUNTDOWN = "## Study lock\nThe study lock starts in a few seconds (until {hhmm}). The user can still say \"cancel\"."
CTX_LOCKED = (
    "## Study lock\n"
    "A study lock is running until {hhmm} (about {minutes} min left). Distracting sites and apps are blocked. "
    "Nobody can end it early, you included: never offer to end or shorten it."
)
# LOCKCALL: each call note starts with the one FACT the first sentence must carry, in one short sentence, with
# times already formatted (local HH:MM) and minutes already counted, so the model does no arithmetic. The key
# words of the reply language follow (escaped; the repository is ASCII only). The opening stays LLM-generated
# (The user, 2026-12-06); `opening_contradicts()` only logs a first line that states the opposite.
CALL_NOTE = (
    "## This turn is a phone call\n"
    "FACT: the 2-hour study lock has just ended. Everything is unblocked again.\n"
    "Your first sentence must say exactly this fact in your own words: the study session is over. "
    "Do not mention idle time.\n"
    "Key words (in Japanese, for the meaning only; say them in your speaking language): \u52c9\u5f37\u306f\u7d42\u308f\u308a (the study session is over)."
)
# LOCK3: the study lock ran into the night window and the sleep lock took over without a gap.
CALL_NOTE_HANDOVER = (
    "## This turn is a phone call\n"
    "FACT: the study lock ended. The SLEEP lock has just STARTED and stays until {hhmm}. "
    "The sleep lock has NOT ended.\n"
    "Your first sentence must say exactly this fact in your own words. Never say that the sleep lock ended or that "
    "everything is unblocked: distracting sites and apps stay blocked until {hhmm}, and nobody can end it early. "
    "Do not mention idle time.\n"
    "Key words (in Japanese, for the meaning only; say them in your speaking language): \u52c9\u5f37\u306f\u7d42\u308f\u308a (the study session is over), "
    "\u7761\u7720\u30ed\u30c3\u30af\u304c\u59cb\u307e\u3063\u305f (the sleep lock has started), "
    "{hhmm}\u307e\u3067 (until {hhmm}). Never this meaning: "
    "\u7761\u7720\u30ed\u30c3\u30af\u304c\u7d42\u308f\u3063\u305f (the sleep lock is over)."
)
# LOCK3: the reminder call before the sleep lock (reason sleep_soon; NIGHT jitters it to 24-36 min).
SLEEP_SOON_NOTE = (
    "## This turn is a phone call\n"
    "FACT: the nightly sleep lock STARTS in {minutes} minutes, at {start}. It has NOT started yet.\n"
    "Your first sentence must say exactly this fact in your own words: {minutes} minutes until the sleep lock. "
    "Then, if you like, that it blocks distracting sites and apps until {end} and nobody can end it early. "
    "Keep it short. Do not mention idle time.\n"
    "Key words (in Japanese, for the meaning only; say them in your speaking language): \u3042\u3068{minutes}\u5206 (in {minutes} minutes), "
    "\u7761\u7720\u30ed\u30c3\u30af (the sleep lock), {start}\u304b\u3089 (from {start})."
)
# NIGHT: late-night calls (reasons night_1, night_2). Her lines follow the persona and the LANG language setting.
NIGHT_NOTE_1 = (
    "## This turn is a phone call\n"
    "It is past midnight and the user is still at the computer, so you are calling. Gently suggest wrapping up "
    "and going to sleep. One or two short lines, no lecture. Speak as always, in your usual voice and subtitle "
    "languages. Never use the user's name. Do not mention timers, schedules or \"the system\"."
)
NIGHT_NOTE_2 = (
    "## This turn is a phone call\n"
    "This is your second call tonight: it is late and the user is still at the computer. Be firmer than "
    "before, but kind. Tell the user to save their work and go to bed now. "
    "One or two short lines. Speak as always, in your usual voice and subtitle languages. Never use the user's name. "
    "Do not mention timers, schedules or \"the system\"."
)
NIGHT_REASONS = ("night_1", "night_2")
# BRIEF13: the daily briefing call (core/briefing.py builds its note from today's facts at answer time).
BRIEFING_REASON = "briefing"
BRIEFING_EVENTS = ("rang", "answered", "missed", "declined", "dismissed", "postponed", "skipped")
BRIEFING_FALLBACK_NOTE = (
    "## This turn is a phone call: the daily briefing\n"
    "Today's facts could not be read. Say in one short sentence that you have nothing to report for today, then "
    "ask one short question: what does the user plan to do today. Never invent anything. {language} "
    "Never use the user's name."
)  # LANG2: {language} = core.briefing.language_line() (the current voice / subtitle language)
# CALLFIX4: latency fields of an answered call's first turn (ms from the answer)
LATENCY_KEYS = ("greeting", "greeting_ms", "first_token_ms", "first_audio_ms", "from", "interrupted")
NIGHT_EVENTS = ("rang", "answered", "missed", "declined", "dismissed", "skipped_inactive")

CTX_SLEEP = (
    "## Sleep lock\n"
    "It is night. The nightly sleep lock is running until {hhmm} (about {minutes} min left): distracting sites "
    "and apps are blocked until then. Nobody can end it early, you included: never offer to end or shorten it."
)


# LOCKCALL: light check of a hand-over call's opening. True = the first line says the sleep lock ended or that
# everything is unblocked (the opposite of the FACT). Keywords only, on the Japanese and on the ||EN|| English;
# it can miss rephrasings and can flag "the sleep lock ends at 06:00" (it is a log, nothing is regenerated).
_OPENING_BAD_JA = re.compile(
    "(\u7761\u7720|\u30b9\u30ea\u30fc\u30d7|\u591c)\u306e?\u30ed\u30c3\u30af[^\u3002\uff01\uff1f!?]{0,8}"
    "(\u7d42\u308f|\u89e3\u9664|\u660e\u3051|\u304a\u3057\u307e\u3044|\u5207\u308c)"
    "|(\u5168\u90e8|\u3059\u3079\u3066|\u305c\u3093\u3076)\u89e3\u9664|\u3082\u3046\u81ea\u7531"
)
_OPENING_BAD_EN = re.compile(
    r"\bsleep[- ]lock\b[^.!?]{0,24}\b(ended|is over|has ended|is done|finished|lifted|is off)\b"
    r"|\beverything(?:'s| is)? (?:now |again )?unblocked\b|\ball unblocked\b|\bunblocked (?:again|now)\b",
    re.IGNORECASE,
)
_EN_MARKER = re.compile(r"\|\|\s*EN\s*\|\|", re.IGNORECASE)


def opening_line(reply: str) -> str:
    """The first non-empty line of a reply (Japanese ||EN|| English), emotion tags kept."""
    for line in (reply or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def opening_contradicts(reply: str) -> bool:
    line = opening_line(reply)
    if not line:
        return False
    parts = _EN_MARKER.split(line, maxsplit=1)
    ja, en = parts[0], (parts[1] if len(parts) > 1 else "")
    return bool(_OPENING_BAD_JA.search(ja) or _OPENING_BAD_EN.search(en) or _OPENING_BAD_EN.search(ja))


def _thread(fn: Callable[[], None]) -> threading.Thread:
    t = threading.Thread(target=fn, name="amadeus-lock", daemon=True)
    t.start()
    return t


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class LockHelperClient:
    """The root helper's socket, the twin of Amadeus.app's LockHelper.swift: one JSON line each way, `status` and
    `start` only."""

    def __init__(self, path: str = "/var/run/amadeus-lock.sock") -> None:
        self.path = path

    def _send(self, request: dict[str, Any], timeout_s: float) -> dict[str, Any] | None:
        """The reply, or None when the helper cannot be reached."""
        data = b""
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout_s)
                s.connect(self.path)
                s.sendall(json.dumps(request).encode() + b"\n")
                while b"\n" not in data and len(data) < 1 << 20:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            reply = json.loads(data)
        except (OSError, ValueError):
            return None
        return reply if isinstance(reply, dict) else None

    def status(self) -> dict[str, Any] | None:
        return self._send({"cmd": "status"}, 3.0)

    def start(self, end: datetime, sites: list[str], apps: list[str]) -> dict[str, Any] | None:
        iso = end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self._send({"cmd": "start", "kind": "study", "end": iso, "sites": sites, "apps": apps}, 10.0)


class LockFlow:
    def __init__(
        self, study: Any, audit: ActionAudit, clock: Clock, tz: str | ZoneInfo, *,
        broadcast: Callable[[dict[str, Any]], Any] | None = None, speak: Callable[[str], Any] | None = None,
        spawn: Callable[[Callable[[], None]], Any] = _thread, helper: Any = None, blocklist_paths: Sequence[Path] = (),
    ) -> None:  # fmt: skip
        self.helper = helper                          # LockHelperClient; None = no strict lock in the study room
        self.blocklist_paths = list(blocklist_paths)  # the same files as core/screen.py's LockGate and the app
        self._hold: dict[str, Any] | None = None      # the strict lock this core started: {"start", "end", "categories"}
        self.study = study
        self.audit = audit
        self.clock = clock
        self.tz = tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)
        self._broadcast = broadcast
        self._speak = speak
        self._spawn = spawn
        self._lock = threading.Lock()
        self._presence: dict[str, Any] = {"helper": False, "propose": True, "phase": "idle", "lock": None}
        self._presence_at: datetime | None = None
        self._call_note_until: datetime | None = None
        self._call_note: str = CALL_NOTE
        # BRIEF13: set by the wiring (cli.py) to a core.briefing.Briefing; None = the fallback note
        self.briefing: Any = None
        self._call_check: dict[str, Any] | None = None  # LOCKCALL: set with the hand-over note
        self._opening_check: dict[str, Any] | None = None  # handed to the bridge with the note; checked once

    # --- presence -------------------------------------------------------------------------

    def _fresh(self) -> bool:
        at = self._presence_at
        return at is not None and (self.clock.now() - at).total_seconds() <= PRESENCE_TTL_S

    def presence(self, body: dict[str, Any]) -> dict[str, Any]:
        phase = body.get("phase") if body.get("phase") in PHASES else "idle"
        lock = body.get("lock") if isinstance(body.get("lock"), dict) else None
        with self._lock:
            self._presence = {
                "helper": body.get("helper") is True, "propose": body.get("propose") is not False,
                "phase": phase, "lock": {k: lock.get(k) for k in ("kind", "start", "end")} if lock else None,
            }  # fmt: skip
            self._presence_at = self.clock.now()
        return {"ok": True}

    def available(self, origin: str = "user") -> bool:
        """True when a study request should open the lock card instead of starting study mode."""
        with self._lock:
            if not self._fresh() or not self._presence["helper"]:
                return False
            if origin in COMPANION_ORIGINS and not self._presence["propose"]:
                return False
            return True

    # --- STUDY-ROOM: the strict lock of a study session -----------------------------------------

    def _held(self) -> dict[str, Any] | None:
        h = self._hold
        return h if h is not None and self.clock.now() < h["end"] else None

    def hold(self, start: datetime, end: datetime, categories: Sequence[str]) -> None:
        self._hold = {"start": start, "end": end, "categories": list(categories)}

    def strict_until(self) -> datetime | None:
        """The end of the study lock that runs now (started here, or reported by the app), else None."""
        held = self._held()
        if held is not None:
            return held["end"]
        with self._lock:
            lock = self._presence["lock"] if self._fresh() and self._presence["phase"] == "locked" else None
        end = _parse_iso(lock.get("end")) if lock and lock.get("kind") == "study" else None
        return end if end is not None and end.tzinfo is not None and self.clock.now() < end else None

    def _categories(self) -> tuple[Any, list[str]]:
        """The blocklist and its study categories that really hold something to block."""
        from core.screen import load_blocklist

        b = load_blocklist(self.blocklist_paths)
        return b, [c for c in b.modes["study"] if b.sites.get(c) or b.apps.get(c)] if b else []

    def strict_info(self) -> dict[str, Any]:
        """Can a strict lock start now? Asks the helper itself, so a missing helper is never shown as a lock."""
        b, cats = self._categories()
        status = self.helper.status() if self.helper is not None else None
        reason = None
        if status is None or status.get("ok") is False:
            reason = "Strict lock needs the lock helper, and it isn't running on this Mac."
        elif not cats:
            reason = "Strict lock needs a blocklist, and none was found."
        elif status.get("state") == "locked":
            end = _parse_iso(status.get("end"))
            reason = "Another lock is already running" + (f" until {end.astimezone(self.tz).strftime('%H:%M')}." if end else ".")
        return {"available": reason is None, "reason": reason, "max_minutes": int(STUDY_LOCK.total_seconds() // 60),
                "categories": [{"id": c, "label": c.replace("_", " ").capitalize(), "sites": len(b.sites.get(c, [])),
                                "apps": len(b.apps.get(c, []))} for c in cats]}  # fmt: skip

    def start_strict(self, start: datetime, end: datetime, categories: Sequence[str]) -> str | None:
        """Lock the chosen categories until `end`. None = the helper accepted it, else why there is no lock."""
        info = self.strict_info()
        if not info["available"]:
            return str(info["reason"])
        if end - start > STUDY_LOCK:
            return f"A strict lock can last {info['max_minutes']} minutes at most."
        b, cats = self._categories()
        chosen = [c for c in cats if c in categories]
        if not chosen or len(chosen) != len(set(categories)):
            return "Choose at least one category to block." if not categories else "The blocklist has changed. Open this again."
        b.modes["study"] = chosen
        sites, apps = b.plan("study")
        reply = self.helper.start(end, sites, apps)
        if not reply or reply.get("ok") is not True:
            code = str((reply or {}).get("error") or "no answer")[:40]
            self._audit("lock_failed", {"kind": "study", "error": code, "via": "study_room"}, "failed")
            return f"The lock could not start ({code})."
        self.hold(start, end, chosen)
        self._audit("lock_started", {"kind": "study", "start": start.isoformat(), "end": end.isoformat(), "via": "study_room",
                                     "categories": chosen, "sites": len(sites), "apps": len(apps)}, "locked")  # fmt: skip
        return None

    def _lock_now(self) -> dict[str, Any] | None:
        held = self._held()
        if held is not None:
            return {"kind": "study", "start": held["start"].isoformat(), "end": held["end"].isoformat(), "categories": held["categories"]}
        with self._lock:
            return dict(self._presence["lock"]) if self._fresh() and self._presence["lock"] else None

    def phase(self) -> str:
        if self._held() is not None:
            return "locked"
        with self._lock:
            return str(self._presence["phase"]) if self._fresh() else "idle"

    def _set_phase(self, phase: str) -> None:
        with self._lock:
            self._presence["phase"] = phase

    # --- trigger (wired into StudyMode as its enter gate) --------------------------------------

    def enter_gate(self, body: dict[str, Any], source: str) -> tuple[int, dict[str, Any]] | None:
        """POST /study/enter: open the lock card when locking is available, else None (study as before)."""
        if body.get("lock") is False:  # explicit "study without a lock" (declined card)
            return None
        origin = body["origin"] if body.get("origin") in COMPANION_ORIGINS else "user"
        phase = self.phase()
        if phase == "locked":
            # already locked: study mode is (or will be) on; just show the countdown again
            self._emit({"type": "lock_card", "reason": origin, "show": "locked"})
            return 200, {"ok": True, "lock": "running"}
        if not self.available(origin):
            return None
        if phase in ("card", "list", "countdown", "starting", "error"):
            self._emit({"type": "lock_card", "reason": origin})  # bring it to the front again
            return 200, {"ok": True, "lock_card": True, "already_open": True}
        self._set_phase("card")
        self._emit({"type": "lock_card", "reason": origin})
        self._audit("lock_card", {"kind": "study", "origin": origin}, "proposed", source=source)
        return 200, {"ok": True, "lock_card": True, "started": False}

    # --- voice ----------------------------------------------------------------------------

    def voice(self, body: dict[str, Any]) -> dict[str, Any]:
        """A clear spoken yes / no from dialogue. Accepted only while the card is open."""
        answer = body.get("answer")
        if answer not in VOICE_ANSWERS:
            return {"handled": False, "reason": "unknown answer"}
        phase = self.phase()
        if phase not in CARD_PHASES:
            return {"handled": False, "reason": f"card not open ({phase})"}
        if answer == "confirm":
            if phase == "countdown":
                return {"handled": True, "note": "already counting down"}
            self._set_phase("countdown")
            hhmm = self.ends_at(extra_s=COUNTDOWN_S)
            self._emit({"type": "lock_voice_confirm", "seconds": COUNTDOWN_S, "ends_at": hhmm})
            self._audit("lock_confirm", {"kind": "study", "via": "voice", "ends_at": hhmm}, "countdown", source="speech")
            self._say(lines.get("lock_confirm", hhmm=hhmm))
            return {"handled": True, "answer": "confirm", "ends_at": hhmm}
        self._set_phase("idle")
        self._emit({"type": "lock_voice_cancel", "during": phase})
        self._audit("lock_cancel", {"kind": "study", "via": "voice", "during": phase}, "cancelled", source="speech")
        self._say(lines.get("lock_declined"))
        return {"handled": True, "answer": "cancel"}

    def ends_at(self, *, extra_s: float = 0.0) -> str:
        """Local HH:MM of now + 2 h (+ the countdown when it has not started yet)."""
        end = self.clock.now() + STUDY_LOCK + timedelta(seconds=extra_s)
        return end.astimezone(self.tz).strftime("%H:%M")

    # --- reports from the app ---------------------------------------------------------------

    def started(self, body: dict[str, Any]) -> dict[str, Any]:
        kind = str(body.get("kind") or "study")[:10]
        end = body.get("end") if isinstance(body.get("end"), str) else None
        self._set_phase("locked")
        with self._lock:
            self._presence["lock"] = {"kind": kind, "start": body.get("start"), "end": end}
        self._audit("lock_started", {"kind": kind, "start": body.get("start"), "end": end,
                                     "via": body.get("via"), "sites": body.get("sites"), "apps": body.get("apps")},
                    "locked", source="app")  # fmt: skip
        code, reply = self.study.request("enter", source="lock", window=False)
        self._emit({"type": "lock_started", "kind": kind, "end": end})
        return {"ok": True, "study": code == 200, "mode": reply.get("mode")}

    def failed(self, body: dict[str, Any]) -> dict[str, Any]:
        code = "".join(c for c in str(body.get("error") or "unknown")[:40] if c.isalnum() or c in "_-") or "unknown"
        self._set_phase("error")
        self._audit("lock_failed", {"kind": "study", "error": code, "detail": str(body.get("detail") or "")[:200]},
                    "failed", source="app")  # fmt: skip
        self._emit({"type": "lock_failed", "error": code})
        self._say(lines.get("lock_failed", code=code))
        return {"ok": True, "error": code}

    def declined(self, body: dict[str, Any]) -> dict[str, Any]:
        via = str(body.get("via") or "cancel")[:20]
        self._set_phase("idle")
        self._audit("lock_declined", {"kind": "study", "via": via}, "declined", source="app")
        self._emit({"type": "lock_declined", "via": via})
        # The user (2026-12-05): declining the card (CANCEL, "no", closed card, timeout) does nothing at all:
        # no lock and no study mode. Only when the helper became unreachable does plain study mode start.
        if via != "unavailable" or body.get("study") is False:
            return {"ok": True, "study": False}
        code, reply = self.study.request("enter", source="lock_declined")
        return {"ok": True, "study": code == 200, "mode": reply.get("mode")}

    def ended(self, body: dict[str, Any]) -> dict[str, Any]:
        kind = str(body.get("kind") or "study")[:10]
        handover = body.get("handover_end") if isinstance(body.get("handover_end"), str) else None
        held = self._held()
        if held is not None:  # STUDY-ROOM: a report cannot end a strict lock before its time
            self._audit("lock_ended", {"kind": kind, "end": body.get("end"), "locked_until": held["end"].isoformat()}, "refused",
                        source="app")  # fmt: skip
            return {"ok": False, "refused": True, "study_exit": False}
        if handover is None:
            self._set_phase("idle")
            with self._lock:
                self._presence["lock"] = None
        else:  # LOCK3: the sleep lock took over without a gap; it stays locked until handover_end
            with self._lock:
                self._presence["phase"] = "locked"
                self._presence["lock"] = {"kind": "sleep", "start": body.get("end"), "end": handover[:40]}
        params: dict[str, Any] = {"kind": kind, "end": body.get("end"), "late": bool(body.get("late"))}
        if handover:
            params["handover_end"] = handover[:40]
        self._audit("lock_ended", params, "handed_over" if handover else "unlocked", source="app")
        code = 0
        if self.study.mode != "off":
            code, _ = self.study.request("exit", source="lock")
        self._emit({"type": "lock_ended", "kind": kind, "end": body.get("end")})
        return {"ok": True, "study_exit": code == 200}

    def call(self, body: dict[str, Any]) -> dict[str, Any]:
        event = str(body.get("event") or "")[:20]
        if body.get("reason") in NIGHT_REASONS:
            return self._night_call(str(body.get("reason")), event, body)
        if body.get("reason") == BRIEFING_REASON:
            return self._briefing_call(event, body)
        reason = "sleep_soon" if body.get("reason") == "sleep_soon" else "lock_end"
        if event == "answered":
            note = self._note_for(reason, body)
            with self._lock:
                self._call_note_until = self.clock.now() + timedelta(seconds=CALL_NOTE_TTL_S)
                self._call_note = note
                self._call_check = self._check_for(reason, body)
        elif event in ("declined", "missed", "dismissed"):
            with self._lock:
                self._call_note_until = None
        params: dict[str, Any] = {"reason": reason, "event": event}
        if body.get("handover_end"):
            params["handover_end"] = str(body.get("handover_end"))[:40]
        self._audit("lock_call", params, event or "unknown", source="app")
        return {"ok": True}

    def _night_call(self, reason: str, event: str, body: dict[str, Any]) -> dict[str, Any]:
        """NIGHT: late-night call events from the app. Audit night_call; an answered call sets the note."""
        if event not in NIGHT_EVENTS:
            return {"ok": False, "error": "unknown event"}
        if event == "answered":
            with self._lock:
                self._call_note_until = self.clock.now() + timedelta(seconds=CALL_NOTE_TTL_S)
                self._call_note = NIGHT_NOTE_1 if reason == "night_1" else NIGHT_NOTE_2
        elif event in ("declined", "missed", "dismissed"):
            with self._lock:
                self._call_note_until = None
        params: dict[str, Any] = {"reason": reason, "event": event}
        if isinstance(body.get("why"), str):
            params["why"] = body["why"][:80]
        self._audit("night_call", params, event, source="app")
        return {"ok": True}

    def _briefing_call(self, event: str, body: dict[str, Any]) -> dict[str, Any]:
        """BRIEF13: daily briefing call events from the app. Audit briefing_call; an answered call sets the note
        built from today's facts (never fails the call: a broken source gives the fallback note)."""
        if event not in BRIEFING_EVENTS:
            return {"ok": False, "error": "unknown event"}
        params: dict[str, Any] = {"reason": BRIEFING_REASON, "event": event}
        if event == "answered":
            sleep_at = body.get("sleep_lock_at") if isinstance(body.get("sleep_lock_at"), str) else None
            note, empty = BRIEFING_FALLBACK_NOTE.replace("{language}", "Speak in your usual language and subtitle "
                                                         "format."), None
            try:
                from core.briefing import language_line

                note = BRIEFING_FALLBACK_NOTE.replace("{language}", language_line())
                if self.briefing is not None:
                    facts = self.briefing.facts(sleep_at)
                    from core.briefing import note as briefing_note

                    note, empty = briefing_note(facts), facts.empty
            except Exception as exc:  # noqa: BLE001
                params["error"] = type(exc).__name__
            params["empty"] = empty
            with self._lock:
                self._call_note_until = self.clock.now() + timedelta(seconds=CALL_NOTE_TTL_S)
                self._call_note = note
                self._call_check = None
        elif event in ("declined", "missed", "dismissed"):
            with self._lock:
                self._call_note_until = None
        if isinstance(body.get("why"), str):
            params["why"] = body["why"][:80]
        self._audit("briefing_call", params, event, source="app")
        return {"ok": True}

    def _hhmm(self, value: Any, default: str = "06:00") -> str:
        dt = _parse_iso(value)
        return dt.astimezone(self.tz).strftime("%H:%M") if dt else default

    def _note_for(self, reason: str, body: dict[str, Any]) -> str:
        if reason == "sleep_soon":
            start = _parse_iso(body.get("starts_at"))
            left = (start - self.clock.now()).total_seconds() if start else 30 * 60
            minutes = max(1, int(round(left / 60)))
            return SLEEP_SOON_NOTE.format(minutes=minutes, start=self._hhmm(body.get("starts_at"), "00:00"),
                                          end=self._hhmm(body.get("ends_at")))  # fmt: skip
        if body.get("handover_end"):
            return CALL_NOTE_HANDOVER.format(hhmm=self._hhmm(body.get("handover_end")))
        h = self._hold  # STUDY-ROOM: a strict lock has the session's own length
        if h is not None and self.clock.now() - h["end"] < timedelta(minutes=30):
            minutes = int((h["end"] - h["start"]).total_seconds() // 60)
            return CALL_NOTE.replace("2-hour study lock", f"{minutes}-minute study lock")
        return CALL_NOTE

    def _check_for(self, reason: str, body: dict[str, Any]) -> dict[str, Any] | None:
        if reason == "lock_end" and body.get("handover_end"):
            return {"kind": "handover", "until": self._hhmm(body.get("handover_end")),
                    "handover_end": str(body.get("handover_end"))[:40]}  # fmt: skip
        return None

    # --- LOCK3 sleep lock ---------------------------------------------------------------------

    def sleep_rule(self, body: dict[str, Any]) -> dict[str, Any]:
        """The app sent `sleep_rule` to the helper (Settings SLEEP LOCK): audit the result."""
        enabled = body.get("enabled") is True
        ok = body.get("ok") is True
        params: dict[str, Any] = {"via": str(body.get("via") or "settings")[:20], "test": body.get("test") is True}
        for key in ("window", "next_start", "error"):
            if isinstance(body.get(key), str):
                params[key] = body[key][:40]
        status = "ok" if ok else f"rejected: {params.get('error', 'error')}"
        self._audit("sleep_rule_on" if enabled else "sleep_rule_off", params, status, source="app")
        return {"ok": True}

    def sleep(self, body: dict[str, Any]) -> dict[str, Any]:
        """The app saw the helper's sleep lock start or end (the helper starts it by itself)."""
        event = body.get("event")
        if event not in ("started", "ended"):
            return {"ok": False, "error": "unknown event"}
        end = body.get("end") if isinstance(body.get("end"), str) else None
        if event == "started":
            self._set_phase("locked")
            with self._lock:
                self._presence["lock"] = {"kind": "sleep", "start": body.get("start"), "end": end}
            self._audit("sleep_lock_started", {"start": body.get("start"), "end": end,
                                               "handover": body.get("handover") is True}, "locked", source="app")  # fmt: skip
        else:
            with self._lock:
                lock = self._presence.get("lock") or {}
                if lock.get("kind") == "sleep":
                    self._presence["lock"] = None
                    self._presence["phase"] = "idle"
            self._audit("sleep_lock_ended", {"end": end, "late": body.get("late") is True}, "unlocked", source="app")
        self._emit({"type": f"sleep_lock_{event}", "end": end})
        return {"ok": True}

    # --- LLM context ----------------------------------------------------------------------

    def context(self, body: dict[str, Any]) -> dict[str, Any]:
        """Per-turn system prompt block. A proactive turn consumes the lock_end call note once."""
        parts: list[str] = []
        proactive = body.get("proactive") is True
        check = None
        with self._lock:
            note_until = self._call_note_until
            note = self._call_note
            if proactive and note_until is not None:
                self._call_note_until = None
                if self.clock.now() <= note_until:
                    check, self._call_check = self._call_check, None
                    self._opening_check = check
        if proactive and note_until is not None and self.clock.now() <= note_until:
            parts.append(note)
        block = self._state_text()
        if block:
            parts.append(block)
        reply: dict[str, Any] = {"text": "\n\n".join(parts)}
        if check:
            reply["check"] = check["kind"]  # the bridge posts this turn's opening to /lock/opening
        return reply

    def opening(self, body: dict[str, Any]) -> dict[str, Any]:
        """LOCKCALL / CALLFIX4: the bridge reports the first turn of an answered call: the generated text (never
        the greeting) and, from CALLFIX4 on, its latency. A hand-over call gets the opening check; every call
        turn with latency fields is audited (`night_call` for night_1 / night_2, `lockcall` otherwise)."""
        reason = str(body.get("reason") or "lock_end")[:20]
        latency = {k: body.get(k) for k in LATENCY_KEYS if k in body}
        with self._lock:
            check, self._opening_check = self._opening_check, None
        if check is None:
            if not latency:
                return {"ok": True, "checked": False}
            params = {"reason": reason, **latency, "opening": opening_line(str(body.get("text") or ""))[:240]}
            kind = ("night_call" if reason in NIGHT_REASONS
                    else "briefing_call" if reason == BRIEFING_REASON else "lockcall")  # fmt: skip
            self._audit(kind, params, "turn", source="dialogue")
            return {"ok": True, "checked": False, "logged": kind}
        line = opening_line(str(body.get("text") or ""))[:240]
        bad = opening_contradicts(line)
        params = {"reason": "lock_end", "check": check["kind"], "until": check.get("until"),
                  "handover_end": check.get("handover_end"), "opening": line, **latency}  # fmt: skip
        if not line:  # interrupted before any text: nothing to check
            status = "no opening"
        else:
            status = "opening contradicts the fact" if bad else "opening ok"
        self._audit("lockcall", params, status, source="dialogue")
        return {"ok": True, "checked": bool(line), "contradicts": bad}

    def _state_text(self) -> str:
        phase = self.phase()
        if phase == "locked":
            lock = self._lock_now() or {}
            end = _parse_iso(lock.get("end"))
            text = CTX_SLEEP if lock.get("kind") == "sleep" else CTX_LOCKED
            if end is None:
                return text.format(hhmm="06:00" if text is CTX_SLEEP else "--:--", minutes="?")
            minutes = max(0, int((end - self.clock.now()).total_seconds() // 60))
            return text.format(hhmm=end.astimezone(self.tz).strftime("%H:%M"), minutes=minutes)
        if phase in ("card", "list"):
            return CTX_CARD.format(hhmm=self.ends_at())
        if phase in ("countdown", "starting"):
            return CTX_COUNTDOWN.format(hhmm=self.ends_at())
        if self.available("user"):
            return CTX_AVAILABLE.format(hhmm=self.ends_at())
        return ""

    def status(self) -> dict[str, Any]:
        with self._lock:
            presence = dict(self._presence)
            fresh = self._fresh()
            at = self._presence_at.isoformat() if self._presence_at else None
        return {"available": self.available("user"), "phase": self.phase(),
                "app_seen": fresh, "presence_at": at, "helper": presence["helper"] and fresh,
                "propose": presence["propose"], "lock": self._lock_now()}  # fmt: skip

    # --- internals --------------------------------------------------------------------------

    def _emit(self, action: dict[str, Any]) -> None:
        if self._broadcast is None:
            return
        try:
            self._broadcast(action)
        except Exception:  # noqa: BLE001 - the app may be closed
            pass

    def _say(self, text: str) -> None:
        if self._speak is None:
            return
        speak = self._speak

        def run() -> None:
            try:
                speak(text)
            except Exception as exc:  # noqa: BLE001 - voice unavailable: at least it is audited
                self._audit("lock_feedback", {"line": text[:40]}, f"failed: {type(exc).__name__}")

        self._spawn(run)

    def _audit(self, kind: str, params: dict[str, Any], status: str, *, source: str = "policy") -> None:
        try:
            self.audit.record(ts=self.clock.now(), source=source, type=kind, params=params, status=status)
        except OSError:
            pass

    def register(self, hub: Any) -> None:
        hub.on("lock/presence", self.presence)
        hub.on("lock/voice", self.voice)
        hub.on("lock/started", self.started)
        hub.on("lock/failed", self.failed)
        hub.on("lock/declined", self.declined)
        hub.on("lock/ended", self.ended)
        hub.on("lock/call", self.call)
        hub.on("lock/context", self.context)
        hub.on("lock/sleep_rule", self.sleep_rule)
        hub.on("lock/sleep", self.sleep)
        hub.on("lock/opening", self.opening)
        hub.on_get("lock/status", self.status)
        self.study.enter_gate = self.enter_gate
