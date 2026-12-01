"""Gatekeeper: hard rules in code decide whether a batch may reach the LLM at all.

Rules: manual DND, Focus/study mode, quiet hours, daily proactive cap and minimum
interval. User speech is a reply, not a reminder: by default it bypasses these
rules and does not count toward the cap (both configurable). Counts come from the
speech log, so a restart still knows "already reminded twice today".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from core.clock import Clock
from core.config import GatekeeperConfig
from core.debounce import EventBatch
from core.speech_log import RecordKind, SpeechLog, SpeechRecord, counted_utterances


class Reason(StrEnum):
    ALLOWED = "allowed"
    USER_SPEECH = "user_speech"
    MANUAL_DND = "manual_dnd"
    FOCUS_MODE = "focus_mode"
    QUIET_HOURS = "quiet_hours"
    DAILY_CAP = "daily_cap"
    MIN_INTERVAL = "min_interval"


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

    @classmethod
    def from_config(cls, config: GatekeeperConfig, log: SpeechLog, clock: Clock) -> Gatekeeper:
        return cls(config, log, clock, DndState(config.manual_dnd, config.focus_mode))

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

        reasons: list[Reason] = []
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


def _summarize(batch: EventBatch) -> str:
    parts = []
    for e in batch.events:
        label = e.payload.get("title") or e.payload.get("label") or e.payload.get("text") or ""
        parts.append(f"{e.kind.value}:{label}" if label else e.kind.value)
    return "; ".join(parts)
