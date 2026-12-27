"""Feature #11, lights out: late at night, nudge the user to bed (at most 3 times per night).

LightsOutPolicy is an event source ticked by the Runtime. It decides *when* a nudge is
due; the Gatekeeper owns *how many* (LightsOutLedger, persisted, max 3 per night,
blocked by manual DND).

* Window: `lights_out.start`..`end` local time (config timezone); may cross midnight.
* Night key: local date of the evening = (local time - 12 h).date(), so 01:30 on
  Dec 2 and 23:00 on Dec 1 both belong to night "Dec 1". Windows must not contain noon.
* Activity signal (`require_active`): the IdleSource's `away` flag (HIDIdleTime above
  `sources.idle.threshold_s`). It is the simplest reliable signal: the front-app source
  only reports changes after a dwell, so silence there does not mean "away". Without an
  IdleSource (not macOS, or disabled) the user is assumed active.
* Nudge 1 and 2: a SYSTEM event (source "lights_out", payload {nudge, of, night,
  local_time}) goes through the normal pipeline so the LLM writes a short line; after the
  batch, `after_batch` dispatches dim(levels[N-1]) whether she spoke or chose silence
  (not when the Gatekeeper blocked the batch).
* Nudge 3: no LLM call; crt_off right away; the Gatekeeper is now "quiet for the night".
* Once `end` has passed for a night that had nudges: clear_overlay, once.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from core.actions import ActionDispatcher
from core.clock import Clock
from core.config import LightsOutConfig
from core.debounce import EventBatch
from core.events import Event, EventKind
from core.gatekeeper import LIGHTS_OUT_SOURCE, MAX_NUDGES, Gatekeeper, lights_out_events
from core.pipeline import Outcome, PipelineResult


def night_key(local: datetime) -> str:
    """Local date of the evening this night belongs to."""
    return (local - timedelta(hours=12)).date().isoformat()


def next_end(local: datetime, end_hhmm: str, tz: ZoneInfo) -> datetime:
    """First occurrence of wall time `end` strictly after `local`."""
    end_t = time.fromisoformat(end_hhmm)
    day: date = local.date()
    cand = datetime.combine(day, end_t, tzinfo=tz)
    if cand <= local:
        cand = datetime.combine(day + timedelta(days=1), end_t, tzinfo=tz)
    return cand


class LightsOutPolicy:
    def __init__(
        self,
        config: LightsOutConfig,
        gatekeeper: Gatekeeper,
        dispatcher: ActionDispatcher,
        clock: Clock,
        tz: ZoneInfo,
        *,
        is_active: Callable[[], bool] | None = None,
        allowed: Callable[[], bool] | None = None,
    ) -> None:
        self.allowed = allowed or (lambda: True)   # may the active plugin nudge? (core/plugins)
        self.config = config
        self.gatekeeper = gatekeeper
        self.dispatcher = dispatcher
        self.clock = clock
        self.tz = tz
        self.is_active = is_active
        self.interval = timedelta(minutes=config.interval_min)
        # Steps shown since this process started: after a restart we begin again from the
        # lightest dim instead of jumping to the step the persisted ledger reached.
        self._session_steps = 0
        self._session_last: datetime | None = None

    # --- source -----------------------------------------------------------------------

    def tick(self) -> list[Event]:
        now = self.clock.now()
        ledger = self.gatekeeper.lights_out
        if ledger is None:
            return []
        if ledger.clear_due(now):
            ledger.mark_cleared()
            self.dispatcher.policy("clear_overlay")
        if not self.config.enabled or not self.allowed():
            return []
        local = now.astimezone(self.tz)
        if not self.config.contains(local.time()):
            return []
        if ledger.snoozed(now):
            return []
        if self.config.require_active and self.is_active is not None and not self.is_active():
            return []
        night = night_key(local)
        count = ledger.count(night)
        last = ledger.last_at(night)
        if last is not None and now - last < self.interval:
            return []
        if self._session_last is not None and now - self._session_last < self.interval:
            return []
        if self._session_steps < count:
            # Restarted mid-night: replay the steps gently (one per interval, no speech,
            # no new claim) instead of jumping straight to the step the ledger reached.
            self._session_steps += 1
            self._session_last = now
            if self._session_steps >= MAX_NUDGES:
                self._screen_off()
            else:
                self.dispatcher.policy("dim", level=self.config.levels[self._session_steps - 1])
            return []
        if count >= MAX_NUDGES:
            return []
        n = self.gatekeeper.claim_lights_out(night, next_end(local, self.config.end, self.tz))
        if n is None:
            return []
        self._session_steps = n
        self._session_last = now
        if n >= MAX_NUDGES:
            self._screen_off()  # no speech; quiet for the night starts now
            return []
        payload: dict[str, Any] = {"nudge": n, "of": MAX_NUDGES, "night": night, "local_time": local.strftime("%H:%M")}
        return [Event(kind=EventKind.SYSTEM, source=LIGHTS_OUT_SOURCE, created_at=now, priority=5, payload=payload)]

    def _screen_off(self) -> None:
        """Warn first, then CRT off."""
        self.dispatcher.policy("notify", text="Screen off. Say 'lights back on' or press Ctrl+Opt+Cmd+L to undo.")
        self.dispatcher.policy("crt_off")

    # --- Runtime hook -----------------------------------------------------------------

    def after_batch(self, batch: EventBatch, result: PipelineResult) -> None:
        """Dim after a nudge batch, spoken or silent; not when the Gatekeeper blocked it."""
        for event in lights_out_events(batch):
            n = event.payload.get("nudge")
            if not isinstance(n, int) or not 1 <= n <= len(self.config.levels):
                continue
            if result.outcome is Outcome.BLOCKED:
                self.dispatcher.drop_all([{"type": "dim", "level": self.config.levels[n - 1]}], "policy",
                                         f"lights_out nudge {n} blocked: {result.error}", batch_id=batch.id)  # fmt: skip
                continue
            self.dispatcher.policy("dim", batch_id=batch.id, level=self.config.levels[n - 1])

    # --- hub --------------------------------------------------------------------------

    def debug_lights(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /debug/lights {step: 1|2|3|"clear"}: the action only (no speech, no count)."""
        step = body.get("step")
        if isinstance(step, str) and step.strip().isdigit():
            step = int(step)
        if step in (1, 2):
            action = self.dispatcher.policy("dim", level=self.config.levels[step - 1])
        elif step == 3:
            action = self.dispatcher.policy("crt_off")
        elif step == "clear":
            action = self.dispatcher.policy("clear_overlay")
        else:
            return 400, {"error": "step must be 1, 2, 3 or \"clear\""}
        return 200, {"ok": True, "step": step, "action": action.to_dict() if action else None}

    def snooze(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /lights/snooze {minutes: 60}: clear the overlay and suppress nudges (persisted)."""
        try:
            minutes = float(body.get("minutes", 60))
        except (TypeError, ValueError):
            return 400, {"error": "minutes must be a number"}
        minutes = min(max(minutes, 1.0), 12 * 60.0)
        ledger = self.gatekeeper.lights_out
        if ledger is None:
            return 409, {"error": "lights-out state unavailable"}
        until = self.clock.now() + timedelta(minutes=minutes)
        ledger.snooze(until)
        self.dispatcher.policy("clear_overlay")
        return 200, {"ok": True, "snooze_until": until.isoformat()}

    def register(self, hub: Any) -> None:
        hub.on("debug/lights", self.debug_lights)
        hub.on("lights/snooze", self.snooze)


# --- speech intents ---------------------------------------

SPEECH_ALLOWED = frozenset({"window_self", "dismiss_window", "window_restore", "clear_overlay", "dim"})


def speech_action_route(dispatcher: ActionDispatcher) -> Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]:
    """POST /intent/action {type, ...}: one whitelisted action from the user's own words,
    validated and audited with source "speech"."""

    def handle(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        kind = body.get("type")
        if kind not in SPEECH_ALLOWED:
            dispatcher.drop_all([body], "speech", f"type {kind!r} not allowed from speech")
            return 403, {"error": f"type {kind!r} not allowed from speech"}
        accepted = dispatcher.submit([body], "speech")
        if not accepted:
            return 400, {"error": "invalid action"}
        return 200, {"ok": True, "action": accepted[0].to_dict()}

    return handle
