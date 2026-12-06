"""LOCK1: the study lock flow in the core (Amadeus Lock phase 1).

The root helper (a separate daemon) does the blocking; Amadeus.app talks to it over its Unix
socket and owns the confirm card, its timers and the window. The core keeps the parts that
belong to the conversation: it decides whether "I want to study" opens the card or starts
study mode as before, routes a spoken yes / no to the open card, says the fixed lines, runs
the study mode actions when a lock starts or ends, and writes every step to the audit log.

Hub routes (127.0.0.1 only):
    POST /lock/presence  the app, every 5 s and on each change:
                         {"helper": bool, "propose": bool, "phase": str, "lock": {...}|null}
    POST /lock/voice     the OLV bridge: {"answer": "confirm"|"cancel"} -> {"handled": bool}
    POST /lock/started   the app: the helper accepted the lock {"kind", "start", "end"}
    POST /lock/failed    the app: the helper rejected it {"error": code}
    POST /lock/declined  the app: CANCEL, closed card, 60 s timeout, or voice cancel {"via"}
    POST /lock/ended     the app: a study lock went from locked to unlocked {"kind", "end"}
    POST /lock/call      the app: the lock_end call {"event": "ringing"|"answered"|"missed"|...}
    POST /lock/context   the OLV bridge, per turn: {"proactive": bool} -> {"text": str}
    POST /lock/sleep_rule  LOCK3, the app: Settings SLEEP LOCK result {"enabled", "ok", "error"?, "window"?, "test"}
    POST /lock/sleep     LOCK3, the app: the nightly sleep lock {"event": "started"|"ended", "start", "end", ...}
    GET  /lock/status    {"available", "phase", "lock", ...}

SSE events (type field): lock_card, lock_voice_confirm, lock_voice_cancel, lock_started,
lock_failed, lock_declined, lock_ended. They are hints for the app; they are not replayed.

LOCK3: the root helper owns the nightly sleep rule (00:00-06:00) and starts the sleep lock by itself;
a study lock that runs into the window hands over to it without a gap. The core only audits what the
app reports, gives the LLM the night context, and writes the call notes (the 23:30 sleep_soon call and
the study-end call at a hand-over).

The core never talks to the helper and has no way to end a lock. Study mode itself is
unchanged (core/study.py): the lock path only skips the 0.6 window shrink, because the app
switches to the small phone instead.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from core.actions import ActionAudit
from core.clock import Clock

PRESENCE_TTL_S = 15.0  # the app posts every 5 s; older than this = app gone, no lock offered
STUDY_LOCK = timedelta(hours=2)
COUNTDOWN_S = 5
CALL_NOTE_TTL_S = 180.0  # the answered lock_end call's first line must come within this window
PHASES = ("idle", "card", "list", "countdown", "starting", "error", "locked")
CARD_PHASES = ("card", "list", "countdown")  # voice answers are accepted only while the card is open
VOICE_ANSWERS = ("confirm", "cancel")

# Fixed lines (Japanese with ||EN|| subtitles, as Kurisu speaks; escaped: the repository is ASCII only).
# COREHEALTH: the "core isn't running" line is integrations/olv/core_status.py CORE_DOWN_LINE (the bridge
# says it exactly when this core is down, so it cannot live here at runtime). v0.8 moves both.
# "Two hours, until HH:MM. Locking in five seconds."
CONFIRM_LINE = (
    "[neutral] \u4e8c\u6642\u9593\u3001{hhmm}\u307e\u3067\u306d\u30025\u79d2\u5f8c\u306b\u30ed\u30c3\u30af"
    "\u3059\u308b\u308f\u3002 ||EN|| Two hours, until {hhmm}. Locking in five seconds."
)
# "All right, not this time."
NO_LOCK_LINE = (
    "[neutral] \u308f\u304b\u3063\u305f\u3001\u4eca\u56de\u306f\u3084\u3081\u3066\u304a\u304f"
    "\u308f\u3002 ||EN|| All right, not this time."
)
# "Sorry, the lock could not start. Error: <code>."
FAILED_LINE = (
    "[sad] \u3054\u3081\u3093\u3001\u30ed\u30c3\u30af\u3092\u59cb\u3081\u3089\u308c\u306a\u304b\u3063\u305f"
    "\u308f\u3002\u30a8\u30e9\u30fc\u306f {code} \u3088\u3002 ||EN|| Sorry, the lock could not start. Error: {code}."
)

# Per-turn context for the conversation LLM (appended to the system prompt by the OLV bridge).
CTX_AVAILABLE = (
    "## Study lock\n"
    "Amadeus can lock distracting sites and apps while Kimi studies. When Kimi asks to study (the study "
    "action), Amadeus opens the study lock card instead of starting study mode at once: 2 hours, until {hhmm}, "
    "and it cannot be ended early. In that reply ask in one short line whether to lock; Kimi presses OK or "
    "says \"confirm\". Do not say that study mode or the lock has started."
)
CTX_CARD = (
    "## Study lock\n"
    "The study lock card is open now (2 hours, until {hhmm}; it cannot be ended early). Amadeus handles a clear "
    "yes or no by itself. If Kimi's answer is unclear, ask again in one short line whether to lock. Never say "
    "the lock has started."
)
CTX_COUNTDOWN = "## Study lock\nThe study lock starts in a few seconds (until {hhmm}). Kimi can still say \"cancel\"."
CTX_LOCKED = (
    "## Study lock\n"
    "A study lock is running until {hhmm} (about {minutes} min left). Distracting sites and apps are blocked. "
    "Nobody can end it early, you included: never offer to end or shorten it."
)
CALL_NOTE = (
    "## This turn is a phone call\n"
    "You are calling Kimi because the 2-hour study lock has just ended and everything is unblocked again. "
    "Your first line says that the study session is over. Do not mention idle time."
)
# LOCK3: the study lock ran into the night window and the sleep lock took over without a gap.
CALL_NOTE_HANDOVER = (
    "## This turn is a phone call\n"
    "You are calling because the study lock has just ended. It is night, so the sleep lock started at once and "
    "keeps distracting sites and apps blocked until {hhmm}; nobody can end it early. Your first line says that "
    "the study session is over and the sleep lock now runs until {hhmm}. Do not mention idle time."
)
# LOCK3: the 23:30 reminder call (reason sleep_soon).
SLEEP_SOON_NOTE = (
    "## This turn is a phone call\n"
    "You are calling because the nightly sleep lock starts in {minutes} minutes, at {start}, and blocks "
    "distracting sites and apps until {end}; nobody can end it early. Your first line says there are {minutes} "
    "minutes until the sleep lock. Keep it short. Do not mention idle time."
)
# NIGHT: late-night calls (reasons night_1, night_2). Her lines follow the persona (Japanese with ||EN||).
NIGHT_NOTE_1 = (
    "## This turn is a phone call\n"
    "It is past midnight and the user is still at the computer, so you are calling. Gently suggest wrapping up "
    "and going to sleep. One or two short lines, no lecture. Speak as always: Japanese with an ||EN|| English "
    "subtitle. Never use the user's name. Do not mention timers, schedules or \"the system\"."
)
NIGHT_NOTE_2 = (
    "## This turn is a phone call\n"
    "This is your second call tonight: it is late and the user is still at the computer. Be firmer, a little "
    "annoyed in your tsundere way, but clearly caring. Tell the user to save their work and go to bed now. "
    "One or two short lines. Speak as always: Japanese with an ||EN|| English subtitle. Never use the user's name. "
    "Do not mention timers, schedules or \"the system\"."
)
NIGHT_REASONS = ("night_1", "night_2")
NIGHT_EVENTS = ("rang", "answered", "missed", "declined", "dismissed", "skipped_inactive")

CTX_SLEEP = (
    "## Sleep lock\n"
    "It is night. The nightly sleep lock is running until {hhmm} (about {minutes} min left): distracting sites "
    "and apps are blocked until then. Nobody can end it early, you included: never offer to end or shorten it."
)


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


class LockFlow:
    def __init__(
        self, study: Any, audit: ActionAudit, clock: Clock, tz: str | ZoneInfo, *,
        broadcast: Callable[[dict[str, Any]], Any] | None = None, speak: Callable[[str], Any] | None = None,
        spawn: Callable[[Callable[[], None]], Any] = _thread,
    ) -> None:  # fmt: skip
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
            if origin == "kurisu" and not self._presence["propose"]:
                return False
            return True

    def phase(self) -> str:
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
        origin = "kurisu" if body.get("origin") == "kurisu" else "user"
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
        """A clear spoken yes / no from the OLV bridge. Accepted only while the card is open."""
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
            self._say(CONFIRM_LINE.format(hhmm=hhmm))
            return {"handled": True, "answer": "confirm", "ends_at": hhmm}
        self._set_phase("idle")
        self._emit({"type": "lock_voice_cancel", "during": phase})
        self._audit("lock_cancel", {"kind": "study", "via": "voice", "during": phase}, "cancelled", source="speech")
        self._say(NO_LOCK_LINE)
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
        self._say(FAILED_LINE.format(code=code))
        return {"ok": True, "error": code}

    def declined(self, body: dict[str, Any]) -> dict[str, Any]:
        via = str(body.get("via") or "cancel")[:20]
        self._set_phase("idle")
        self._audit("lock_declined", {"kind": "study", "via": via}, "declined", source="app")
        self._emit({"type": "lock_declined", "via": via})
        # Kimi (2026-12-05): declining the card (CANCEL, "no", closed card, timeout) does nothing at all:
        # no lock and no study mode. Only when the helper became unreachable does plain study mode start.
        if via != "unavailable" or body.get("study") is False:
            return {"ok": True, "study": False}
        code, reply = self.study.request("enter", source="lock_declined")
        return {"ok": True, "study": code == 200, "mode": reply.get("mode")}

    def ended(self, body: dict[str, Any]) -> dict[str, Any]:
        kind = str(body.get("kind") or "study")[:10]
        handover = body.get("handover_end") if isinstance(body.get("handover_end"), str) else None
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
        reason = "sleep_soon" if body.get("reason") == "sleep_soon" else "lock_end"
        if event == "answered":
            note = self._note_for(reason, body)
            with self._lock:
                self._call_note_until = self.clock.now() + timedelta(seconds=CALL_NOTE_TTL_S)
                self._call_note = note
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
        return CALL_NOTE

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
        with self._lock:
            note_until = self._call_note_until
            note = self._call_note
            if proactive and note_until is not None:
                self._call_note_until = None
        if proactive and note_until is not None and self.clock.now() <= note_until:
            parts.append(note)
        block = self._state_text()
        if block:
            parts.append(block)
        return {"text": "\n\n".join(parts)}

    def _state_text(self) -> str:
        phase = self.phase()
        if phase == "locked":
            with self._lock:
                lock = dict(self._presence["lock"] or {})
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
        return {"available": self.available("user"), "phase": presence["phase"] if fresh else "idle",
                "app_seen": fresh, "presence_at": at, "helper": presence["helper"] and fresh,
                "propose": presence["propose"], "lock": presence["lock"] if fresh else None}  # fmt: skip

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
            except Exception as exc:  # noqa: BLE001 - OLV down / busy: at least it is audited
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
        hub.on_get("lock/status", self.status)
        self.study.enter_gate = self.enter_gate
