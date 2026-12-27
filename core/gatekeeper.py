"""Gatekeeper: hard rules in code decide whether a batch may reach the LLM at all.

Rules: manual DND, Focus/study mode, quiet hours, daily proactive cap and minimum
interval. User speech is a reply, not a reminder: by default it bypasses these
rules and does not count toward the cap (both configurable). Counts come from the
speech log, so a restart still knows "already reminded twice today".

Lights out (feature #11): the Gatekeeper also owns the per-night nudge count and the
"quiet for the night" state (LightsOutLedger, persisted in data/state/lights_out.json).
Lights-out batches bypass quiet hours, the minimum interval and the daily cap (and Focus
mode), are blocked by manual DND, and are capped at 3 per night. After nudge 3 every
proactive batch is blocked (Reason.QUIET_FOR_NIGHT) until the configured `end`; user
speech is still answered.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from core.clock import Clock
from core.config import GatekeeperConfig
from core.debounce import EventBatch
from core.events import EventKind
from core.speech_log import RecordKind, SpeechLog, SpeechRecord, counted_utterances

LIGHTS_OUT_SOURCE = "lights_out"
MAX_NUDGES = 3


class Reason(StrEnum):
    ALLOWED = "allowed"
    USER_SPEECH = "user_speech"
    MANUAL_DND = "manual_dnd"
    FOCUS_MODE = "focus_mode"
    QUIET_HOURS = "quiet_hours"
    DAILY_CAP = "daily_cap"
    MIN_INTERVAL = "min_interval"
    LIGHTS_OUT = "lights_out"  # an allowed lights-out nudge (bypasses quiet hours / interval / cap)
    LIGHTS_OUT_CAP = "lights_out_cap"  # nudge not claimed for this night (cap of 3, stale event)
    NO_CAPABILITY = "no_capability"  # no active plugin may speak first (core/plugins)
    QUIET_FOR_NIGHT = "quiet_for_night"  # nudge 3 happened: proactive speech blocked until lights_out.end


class LightsOutLedger:
    """Per-night lights-out state, persisted as one small JSON file.

    {"night": "YYYY-MM-DD", "count": 0..3, "last_at": iso, "end_at": iso,
     "quiet_until": iso | null, "cleared": bool}. Only the current night is kept.
    A missing or corrupt file means "nothing happened yet".
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key in ("last_at", "end_at", "quiet_until", "snooze_until"):
                    if data.get(key):
                        datetime.fromisoformat(data[key])
                return data
        except (OSError, ValueError, TypeError):
            pass
        return {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _dt(value: Any) -> datetime | None:
        return datetime.fromisoformat(value) if isinstance(value, str) and value else None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._data)

    def count(self, night: str) -> int:
        with self._lock:
            return int(self._data.get("count", 0)) if self._data.get("night") == night else 0

    def last_at(self, night: str) -> datetime | None:
        with self._lock:
            return self._dt(self._data.get("last_at")) if self._data.get("night") == night else None

    def claimed(self, night: Any, nudge: Any) -> bool:
        with self._lock:
            return (
                isinstance(nudge, int) and self._data.get("night") == night
                and 1 <= nudge <= int(self._data.get("count", 0))
            )  # fmt: skip

    def claim(self, night: str, now: datetime, end_at: datetime) -> int | None:
        """Reserve the next nudge number for `night` (1..3), or None if the cap is reached."""
        with self._lock:
            if self._data.get("night") != night:
                self._data = {"night": night, "count": 0, "last_at": None, "end_at": end_at.isoformat(),
                              "quiet_until": None, "cleared": False,
                              "snooze_until": self._data.get("snooze_until")}  # fmt: skip
            n = int(self._data.get("count", 0))
            if n >= MAX_NUDGES:
                return None
            n += 1
            self._data.update(count=n, last_at=now.isoformat(), cleared=False)
            if n >= MAX_NUDGES:
                self._data["quiet_until"] = self._data.get("end_at") or end_at.isoformat()
            self._save()
            return n

    def quiet(self, now: datetime) -> bool:
        with self._lock:
            until = self._dt(self._data.get("quiet_until"))
        return until is not None and now < until

    def clear_due(self, now: datetime) -> bool:
        """True once the night that had nudges has reached `end` and clear_overlay was not sent yet."""
        with self._lock:
            end_at = self._dt(self._data.get("end_at"))
            return bool(self._data.get("count")) and not self._data.get("cleared") and end_at is not None and now >= end_at

    def mark_cleared(self) -> None:
        with self._lock:
            self._data["cleared"] = True
            self._save()

    def snooze(self, until: datetime) -> None:
        """Suppress lights-out nudges until `until` (The user said "lights back on"). Persisted."""
        with self._lock:
            self._data["snooze_until"] = until.isoformat()
            self._save()

    def snoozed(self, now: datetime) -> bool:
        with self._lock:
            until = self._dt(self._data.get("snooze_until"))
        return until is not None and now < until


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reasons: tuple[Reason, ...]
    proactive: bool
    spoken_today: int = 0
    cap: int = 0

    @property
    def reason_text(self) -> str:
        return ",".join(r.value for r in self.reasons)


@dataclass
class DndState:
    """Runtime toggles; initial values come from config."""

    manual_dnd: bool = False
    focus_mode: bool = False


@dataclass
class Gatekeeper:
    config: GatekeeperConfig
    log: SpeechLog
    clock: Clock
    state: DndState = field(default_factory=DndState)
    lights_out: LightsOutLedger | None = None  # None = lights-out feature not wired

    @classmethod
    def from_config(
        cls, config: GatekeeperConfig, log: SpeechLog, clock: Clock, lights_out: LightsOutLedger | None = None
    ) -> Gatekeeper:
        return cls(config, log, clock, DndState(config.manual_dnd, config.focus_mode), lights_out)

    # --- lights out -------------------------------------------------------------------

    def claim_lights_out(self, night: str, end_at: datetime) -> int | None:
        """Reserve the next nudge (1..3) for `night`. None if DND is on, the cap is reached,
        or the ledger is not wired. Nudge 3 starts "quiet for the night" until `end_at`."""
        if self.state.manual_dnd or self.lights_out is None:
            return None
        return self.lights_out.claim(night, self.clock.now(), end_at)

    def quiet_for_night(self, now: datetime | None = None) -> bool:
        return self.lights_out is not None and self.lights_out.quiet(now or self.clock.now())

    def counted_today(self, now: datetime | None = None) -> list[SpeechRecord]:
        now = now or self.clock.now()
        return counted_utterances(
            self.log.today(now), include_replies=self.config.user_speech_counts_toward_cap
        )

    def _last_counted(self, now: datetime, counted: list[SpeechRecord]) -> datetime | None:
        """Latest counted utterance; looks at yesterday too so the interval spans midnight."""
        if counted:
            return counted[-1].ts
        yesterday = self.log.records_for_day(self.log.local_day(now) - timedelta(days=1))
        prev = counted_utterances(yesterday, include_replies=self.config.user_speech_counts_toward_cap)
        return prev[-1].ts if prev else None

    def evaluate(self, batch: EventBatch) -> Decision:
        """Pure decision (no logging)."""
        now = self.clock.now()
        cfg = self.config
        proactive = not batch.has_user_speech
        counted = self.counted_today(now)
        spoken = len(counted)

        if not proactive and cfg.user_speech_bypasses_rules:
            return Decision(True, (Reason.USER_SPEECH,), False, spoken, cfg.daily_proactive_cap)

        nudges = lights_out_events(batch)
        if nudges and proactive:
            blocked: list[Reason] = []
            if self.state.manual_dnd:
                blocked.append(Reason.MANUAL_DND)
            if not all(
                self.lights_out is not None and self.lights_out.claimed(e.payload.get("night"), e.payload.get("nudge"))
                for e in nudges
            ):
                blocked.append(Reason.LIGHTS_OUT_CAP)
            if blocked:
                return Decision(False, tuple(blocked), True, spoken, cfg.daily_proactive_cap)
            return Decision(True, (Reason.LIGHTS_OUT,), True, spoken, cfg.daily_proactive_cap)

        reasons: list[Reason] = []
        if proactive and self.quiet_for_night(now):
            reasons.append(Reason.QUIET_FOR_NIGHT)
        if self.state.manual_dnd:
            reasons.append(Reason.MANUAL_DND)
        if self.state.focus_mode:
            reasons.append(Reason.FOCUS_MODE)
        if cfg.quiet_hours.contains(now.astimezone(self.log.tz).time()):
            reasons.append(Reason.QUIET_HOURS)
        if spoken >= cfg.daily_proactive_cap:
            reasons.append(Reason.DAILY_CAP)
        last = self._last_counted(now, counted)
        if last is not None:
            since = now - last
            if since < timedelta(minutes=cfg.min_interval_min):
                reasons.append(Reason.MIN_INTERVAL)

        if reasons:
            return Decision(False, tuple(reasons), proactive, spoken, cfg.daily_proactive_cap)
        return Decision(True, (Reason.ALLOWED,), proactive, spoken, cfg.daily_proactive_cap)

    def decide(self, batch: EventBatch) -> Decision:
        """Evaluate and write a `blocked` record for every blocked batch."""
        decision = self.evaluate(batch)
        if not decision.allowed:
            self.log.append(
                SpeechRecord(
                    ts=self.clock.now(),
                    kind=RecordKind.BLOCKED,
                    batch_id=batch.id,
                    event_ids=batch.event_ids,
                    reason=decision.reason_text,
                    proactive=decision.proactive,
                    message=_summarize(batch),
                )
            )
        return decision


def lights_out_events(batch: EventBatch) -> list[Any]:
    return [e for e in batch.events if e.kind is EventKind.SYSTEM and e.source == LIGHTS_OUT_SOURCE]


def _summarize(batch: EventBatch) -> str:
    parts = []
    for e in batch.events:
        label = e.payload.get("title") or e.payload.get("label") or e.payload.get("text") or ""
        parts.append(f"{e.kind.value}:{label}" if label else e.kind.value)
    return "; ".join(parts)
