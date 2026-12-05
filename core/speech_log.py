"""Append-only JSONL speech log, one file per local day (data/logs/YYYY-MM-DD.jsonl).

The log is the single source of truth for "what she already said today", so
gatekeeper counts survive restarts. Lines are only ever appended.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.clock import require_aware


class RecordKind(StrEnum):
    SPOKE = "spoke"
    SILENT = "silent"  # the model chose should_speak=false
    BLOCKED = "blocked"
    VALIDATION_FAILED = "validation_failed"
    LLM_ERROR = "llm_error"
    USER_SAID = "user_said"
    SINK_ERROR = "sink_error"  # approved line that could not be delivered (not counted as spoken)
    RINGING = "ringing"  # line held for a phone call; SPOKE follows on answer (only that one counts)
    MISSED_CALL = "missed_call"  # phone call not answered in time (message kept, not counted)


class SpeechRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ts: datetime
    kind: RecordKind
    batch_id: str | None = None
    event_ids: list[str] = Field(default_factory=list)
    message: str = ""
    reason: str | None = None
    proactive: bool = False
    raw: str | None = None

    @field_validator("ts")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        return require_aware(value)


class SpeechLog:
    def __init__(self, log_dir: str | Path, tz: ZoneInfo) -> None:
        self.log_dir = Path(log_dir)
        self.tz = tz

    def local_day(self, ts: datetime) -> date:
        return require_aware(ts).astimezone(self.tz).date()

    def path_for(self, day: date) -> Path:
        return self.log_dir / f"{day.isoformat()}.jsonl"

    def append(self, record: SpeechRecord) -> SpeechRecord:
        path = self.path_for(self.local_day(record.ts))
        path.parent.mkdir(parents=True, exist_ok=True)
        line = record.model_dump_json() + "\n"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        return record

    def records_for_day(self, day: date) -> list[SpeechRecord]:
        path = self.path_for(day)
        if not path.exists():
            return []
        records: list[SpeechRecord] = []
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(SpeechRecord.model_validate(json.loads(line)))
                except (ValueError, TypeError):
                    continue  # a corrupt line must not break the assistant
        return records

    def today(self, now: datetime) -> list[SpeechRecord]:
        return self.records_for_day(self.local_day(now))

    def tail(self, now: datetime, n: int) -> list[SpeechRecord]:
        return self.today(now)[-n:] if n > 0 else []


def counted_utterances(records: list[SpeechRecord], *, include_replies: bool) -> list[SpeechRecord]:
    """Spoken records that count toward the daily cap / min interval."""
    return [r for r in records if r.kind is RecordKind.SPOKE and (r.proactive or include_replies)]
