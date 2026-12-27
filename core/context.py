"""Context Builder: today.json + speech log + persona + event batch -> chat messages."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core.config import AmadeusConfig
from core.debounce import EventBatch
from core.events import CalendarSource
from core.llm.base import ChatMessage
from core.persona import Persona
from core.speech_log import RecordKind, SpeechLog, counted_utterances

OUTPUT_CONTRACT = """\
## Output format (mandatory)
Respond with ONLY one JSON object and nothing else, exactly:
{"should_speak": true or false, "message": "..."}
- should_speak: a JSON boolean. Use false when nothing is worth saying, when you
  already said it today, or when speaking would interrupt the user for no good reason.
- message: when should_speak is true, 1 to MAX_SENTENCES sentences, starting with exactly
  one emotion tag from: TAGS. When should_speak is false, use "".
- Optional "actions": a list (max 3) of {"type":"dim","level":0-0.85}, {"type":"clear_overlay"}
  or {"type":"notify","text":"..."}; they run only if you speak. Usually omit it.
- {"type":"window_self","op":"grow"|"shrink"} only when the user asks for a bigger/smaller window
  ("bigger", "smaller", "ZH_BIGGER", "ZH_SMALLER"); {"type":"dismiss_window"} only when the user explicitly
  asks you to get rid of / push away the current window.
- No other keys, no markdown, no commentary outside the JSON."""
# Chinese "bigger"/"smaller" built from code points (the repo bans literal CJK in source files).
OUTPUT_CONTRACT = OUTPUT_CONTRACT.replace("ZH_BIGGER", "".join(map(chr, (0x5927, 0x4E00, 0x70B9)))).replace(
    "ZH_SMALLER", "".join(map(chr, (0x5C0F, 0x4E00, 0x70B9))))


class ScheduleItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    start: str
    end: str | None = None
    title: str
    location: str | None = None


class TaskItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None  # optional; lets voice "task_done" tick it (see core.agenda.complete_task)
    title: str
    due: str | None = None
    course: str | None = None


class TodayPlan(BaseModel):
    """Schema of data/today.json (see config/today.example.json)."""

    model_config = ConfigDict(extra="ignore")

    date: date
    schedule: list[ScheduleItem] = Field(default_factory=list)
    open_tasks: list[TaskItem] = Field(default_factory=list)
    completed_tasks: list[TaskItem] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def load_today(path: str | Path) -> tuple[TodayPlan | None, str | None]:
    """Return (plan, problem). A missing or broken file is not fatal."""
    p = Path(path)
    if not p.exists():
        return None, "today.json not found"
    try:
        return TodayPlan.model_validate_json(p.read_text(encoding="utf-8")), None
    except (ValidationError, ValueError) as exc:
        return None, f"today.json unreadable: {type(exc).__name__}"


class ContextBuilder:
    def __init__(
        self, config: AmadeusConfig, persona: Persona | Callable[[], Persona], log: SpeechLog,
        calendar: CalendarSource | None = None,
    ) -> None:  # fmt: skip
        self.config = config
        self._persona = persona   # a callable (the active plugin) is asked for each batch
        self.log = log
        self.calendar = calendar

    @property
    def persona(self) -> Persona:
        return self._persona if isinstance(self._persona, Persona) else self._persona()

    def system_message(self) -> str:
        contract = OUTPUT_CONTRACT.replace("MAX_SENTENCES", str(self.config.validation.max_sentences)).replace(
            "TAGS", ", ".join(f"[{t}]" for t in self.persona.meta.emotion_tags)
        )
        return f"{self.persona.system_prompt(self._language())}\n\n{contract}"

    def _language(self) -> str:
        """LANG: proactive lines are written in the voice language (the core adds the subtitle when it differs)."""
        try:
            from core.language import current

            return current().get()["voice_name"]
        except Exception:  # noqa: BLE001
            return self.config.context.reply_language

    def few_shot_messages(self) -> list[ChatMessage]:
        shots = self.persona.few_shots
        limit = self.config.context.few_shot_limit
        if limit is not None:
            shots = shots[:limit]
        msgs: list[ChatMessage] = []
        for shot in shots:
            msgs.append(ChatMessage("user", shot.user_turn()))
            msgs.append(ChatMessage("assistant", shot.assistant_turn()))
        return msgs

    def build(self, batch: EventBatch, now: datetime) -> list[ChatMessage]:
        return [
            ChatMessage("system", self.system_message()),
            *self.few_shot_messages(),
            ChatMessage("user", self.state_message(batch, now)),
        ]

    def state_message(self, batch: EventBatch, now: datetime) -> str:
        cfg = self.config
        local = now.astimezone(cfg.tz)
        sections = [
            f"Current local time: {local.strftime('%A %Y-%m-%d %H:%M')} ({cfg.timezone})",
            "## Today's plan (today.json)\n" + self._today_section(local.date()),
            *self._calendar_section(now),
            "## What you said and what was blocked today\n" + self._log_section(now),
            "## Events to judge now\n" + self._events_section(batch),
            "## Instructions\n"
            f"Reply language: write the message in {self._language()} only "
            "(the examples above are in English for tone only). "
            "Decide whether to speak, then output only the JSON object.",
        ]
        return "\n\n".join(sections)

    def _today_section(self, today: date) -> str:
        plan, problem = load_today(self.config.resolve(self.config.paths.today_file))
        if plan is None:
            return f"(no plan available: {problem})"
        note = "" if plan.date == today else f"(warning: today.json is dated {plan.date}, not today)\n"
        return note + json.dumps(plan.model_dump(mode="json"), ensure_ascii=False, indent=1)

    def _calendar_section(self, now: datetime) -> list[str]:
        """Real calendar (selected calendars in Amadeus.app), today and tomorrow. Omitted if none configured."""
        if self.calendar is None:
            return []
        from core.agenda import calendar_lines

        return ["## Calendar (real, today and tomorrow)\n" + "\n".join(calendar_lines(self.calendar, now, self.config.tz))]

    def _log_section(self, now: datetime) -> str:
        gk = self.config.gatekeeper
        records = self.log.today(now)
        spoken = len(counted_utterances(records, include_replies=gk.user_speech_counts_toward_cap))
        blocked = sum(1 for r in records if r.kind is RecordKind.BLOCKED)
        lines = [f"Proactive utterances today: {spoken} of daily cap {gk.daily_proactive_cap}; blocked today: {blocked}."]
        tail = records[-self.config.context.log_tail :] if self.config.context.log_tail else []
        if len(records) > len(tail):
            lines.append(f"(showing last {len(tail)} of {len(records)} entries)")
        for r in tail:
            t = r.ts.astimezone(self.config.tz).strftime("%H:%M")
            extra = f" reason={r.reason}" if r.reason else ""
            lines.append(f"- {t} {r.kind.value}{extra}: {r.message}".rstrip(": "))
        if not records:
            lines.append("- (nothing yet today)")
        return "\n".join(lines)

    def _events_section(self, batch: EventBatch) -> str:
        lines = [json.dumps(e.to_dict(), ensure_ascii=False) for e in batch.events]
        for e in batch.events:
            if e.source == "lights_out":
                n, of = e.payload.get("nudge"), e.payload.get("of", 3)
                lines.append(
                    f"Lights-out nudge {n} of {of}: it is {e.payload.get('local_time', 'late')} and the user is still "
                    "at the computer; the screen dims after your line. Be brief (one short sentence) and kind, "
                    "and tell the user to go to sleep now."
                )
        if batch.has_user_speech:
            lines.append("The user is talking to you directly: answer them (this is a reply, not a reminder).")
        else:
            lines.append("These are proactive events; only speak if it genuinely helps the user right now.")
        return "\n".join(lines)
