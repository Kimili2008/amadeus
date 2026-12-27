"""Feature #8, a calendar reminder as a phone call.

PhoneCallCoordinator wraps the real output sink. For a batch containing a CALENDAR event
the Gatekeeper + LLM run as usual, but the validated line is held instead of spoken:

* ring:    phone_ring {call_id, title, timeout_s} to the browser; emit() returns HELD so the
           pipeline logs RINGING (not counted toward the daily cap).
* answer:  POST /phone/answer {call_id} -> a worker thread speaks the held line through the
           real sink, broadcasts phone_end and logs SPOKE (the one counted record).
* timeout: checked on every Runtime tick (injected Clock): phone_missed {call_id, title, at}
           and a MISSED_CALL speech-log record with the message kept.
* no browser on /events (or no hub): speak directly as before and audit "no_phone_client".

POST /phone/seen clears the missed-call list; POST /debug/ring {title, text?} rings a test
call with a fixed line (no LLM, no Gatekeeper).
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from core.actions import ActionDispatcher
from core.clock import Clock
from core.debounce import EventBatch
from core.events import Event, EventKind
from core.pipeline import HELD, OutputSink
from core.speech_log import RecordKind, SpeechLog, SpeechRecord

NO_PHONE_CLIENT = "no_phone_client"
# "<title> no jikan yo." in Japanese (escaped: the repository is ASCII/English only).
DEBUG_RING_SUFFIX = "".join(map(chr, (0x306E, 0x6642, 0x9593, 0x3088, 0x3002)))


@dataclass
class Call:
    call_id: str
    title: str
    message: str
    batch: EventBatch
    rang_at: datetime
    deadline: datetime
    proactive: bool = True
    debug: bool = False


def _spawn(fn: Callable[[], None]) -> threading.Thread:
    t = threading.Thread(target=fn, name="amadeus-phone", daemon=True)
    t.start()
    return t


class PhoneCallCoordinator:
    """An OutputSink (wraps `sink`) and an event source (tick checks ring timeouts)."""

    def __init__(
        self,
        sink: OutputSink,
        hub: Any | None,
        dispatcher: ActionDispatcher,
        log: SpeechLog,
        clock: Clock,
        tz: ZoneInfo,
        *,
        timeout_s: int = 45,
        enabled: bool = True,
        spawn: Callable[[Callable[[], None]], Any] = _spawn,
        allowed: Callable[[], bool] | None = None,
    ) -> None:
        self.allowed = allowed or (lambda: True)   # may the active plugin call? (core/plugins)
        self.sink = sink
        self.hub = hub
        self.dispatcher = dispatcher
        self.log = log
        self.clock = clock
        self.tz = tz
        self.timeout_s = timeout_s
        self.enabled = enabled
        self.spawn = spawn
        self._lock = threading.Lock()
        self._calls: dict[str, Call] = {}
        self._workers: list[Any] = []

    # --- OutputSink -------------------------------------------------------------------

    def emit(self, message: str, *, batch: EventBatch) -> object:
        cal = next((e for e in batch.events if e.kind is EventKind.CALENDAR), None)
        if not self.enabled or cal is None or not self.allowed():
            return self.sink.emit(message, batch=batch)
        title = str(cal.payload.get("title") or "Reminder")
        if not self._has_client():
            self._audit_no_client(title, batch.id)
            return self.sink.emit(message, batch=batch)  # old behaviour: speak now
        self.ring(title, message, batch, proactive=not batch.has_user_speech)
        return HELD

    # --- calls ------------------------------------------------------------------------

    def ring(self, title: str, message: str, batch: EventBatch, *, proactive: bool = True, debug: bool = False) -> Call:
        now = self.clock.now()
        call = Call("call-" + uuid.uuid4().hex[:10], title, message, batch, now,
                    now + timedelta(seconds=self.timeout_s), proactive, debug)  # fmt: skip
        with self._lock:
            self._calls[call.call_id] = call
        self.dispatcher.policy("phone_ring", batch_id=batch.id, call_id=call.call_id, title=title, timeout_s=self.timeout_s)
        return call

    def ringing(self) -> list[Call]:
        with self._lock:
            return list(self._calls.values())

    def tick(self) -> list[Event]:
        """Runtime source: move unanswered calls past their deadline to "missed"."""
        now = self.clock.now()
        with self._lock:
            expired = [c for c in self._calls.values() if now >= c.deadline]
            for c in expired:
                del self._calls[c.call_id]
        for c in expired:
            at = now.astimezone(self.tz).isoformat(timespec="seconds")
            self.dispatcher.policy("phone_missed", batch_id=c.batch.id, call_id=c.call_id, title=c.title, at=at)
            self._record(c, RecordKind.MISSED_CALL, f"no answer after {self.timeout_s}s ({c.call_id})")
        return []

    def answer(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /phone/answer {call_id}: speak the held line in a worker thread."""
        call_id = body.get("call_id")
        with self._lock:
            if call_id is None and len(self._calls) == 1:
                call_id = next(iter(self._calls))
            call = self._calls.pop(call_id, None) if isinstance(call_id, str) else None
        if call is None:
            return 404, {"error": "no such ringing call", "call_id": call_id}
        self._workers.append(self.spawn(lambda: self._speak(call)))
        return 200, {"ok": True, "call_id": call.call_id}

    def seen(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /phone/seen: the lid was opened; forget the missed calls."""
        cleared = 0
        if self.hub is not None:
            with self.hub._lock:  # HubState has no public mutator for this
                cleared = len(self.hub.state.missed)
                self.hub.state.missed.clear()
        return {"ok": True, "cleared": cleared}

    def debug_ring(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /debug/ring {title, text?}: a test call with a fixed line (no LLM, no Gatekeeper)."""
        title = body.get("title")
        if not isinstance(title, str) or not title.strip():
            return 400, {"error": "title required"}
        title = title.strip()
        text = body.get("text")
        message = text.strip() if isinstance(text, str) and text.strip() else f"[neutral] {title}{DEBUG_RING_SUFFIX}"
        now = self.clock.now()
        event = Event(kind=EventKind.SYSTEM, source="debug_ring", created_at=now, payload={"title": title})
        batch = EventBatch((event,), now, now)
        if not self._has_client():
            self._audit_no_client(title, batch.id)
            call = Call("debug-" + uuid.uuid4().hex[:8], title, message, batch, now, now, False, True)
            self._workers.append(self.spawn(lambda: self._speak(call, end=False)))
            return 200, {"ok": True, "fallback": NO_PHONE_CLIENT}
        call = self.ring(title, message, batch, proactive=False, debug=True)
        return 200, {"ok": True, "call_id": call.call_id, "timeout_s": self.timeout_s}

    def register(self, hub: Any) -> None:
        hub.on("phone/answer", self.answer)
        hub.on("phone/seen", self.seen)
        hub.on("debug/ring", self.debug_ring)

    def join(self, timeout: float = 5.0) -> None:
        """Wait for answer workers (tests, shutdown)."""
        for w in list(self._workers):
            if hasattr(w, "join"):
                w.join(timeout)

    # --- internals --------------------------------------------------------------------

    def _speak(self, call: Call, *, end: bool = True) -> None:
        try:
            self.sink.emit(call.message, batch=call.batch)
        except Exception as exc:  # noqa: BLE001 - an undelivered line is not spoken
            self._record(call, RecordKind.SINK_ERROR, f"{type(exc).__name__}: {exc}"[:500])
        else:
            note = "debug ring" if call.debug else "answered"
            self._record(call, RecordKind.SPOKE, f"phone: {note} ({call.call_id})")
        if end:
            self.dispatcher.policy("phone_end", batch_id=call.batch.id, call_id=call.call_id)

    def _record(self, call: Call, kind: RecordKind, reason: str) -> None:
        self.log.append(
            SpeechRecord(
                ts=self.clock.now(), kind=kind, batch_id=call.batch.id, event_ids=call.batch.event_ids,
                message=call.message, reason=reason, proactive=call.proactive,
            )
        )  # fmt: skip

    def _has_client(self) -> bool:
        return self.hub is not None and self.hub.client_count() > 0

    def _audit_no_client(self, title: str, batch_id: str) -> None:
        self.dispatcher.audit.record(
            ts=self.clock.now(), source="policy", type="phone_ring", params={"title": title[:40]},
            status=NO_PHONE_CLIENT, batch_id=batch_id, note="no browser on /events; spoke directly",
        )  # fmt: skip
