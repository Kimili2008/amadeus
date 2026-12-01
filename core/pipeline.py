"""Pipeline: one event batch end to end.

Gatekeeper -> Context Builder -> LLM -> Validate -> Output sink. Any LLM error,
validation failure or delivery failure leaves Amadeus silent, is logged, and is never retried.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from core.clock import Clock
from core.context import ContextBuilder
from core.debounce import EventBatch
from core.events import EventKind
from core.gatekeeper import Decision, Gatekeeper
from core.llm.audit import UsageAudit
from core.llm.base import LLMClient
from core.speech_log import RecordKind, SpeechLog, SpeechRecord
from core.validation import OutputValidator, ValidationResult


class OutputSink(Protocol):
    """Where an approved utterance goes (Live2D + TTS later; console/list now)."""

    def emit(self, message: str, *, batch: EventBatch) -> None: ...


class ConsoleSink:
    def __init__(self, prefix: str = "Amadeus> ") -> None:
        self.prefix = prefix

    def emit(self, message: str, *, batch: EventBatch) -> None:
        print(f"{self.prefix}{message}")


@dataclass
class ListSink:
    messages: list[str] = field(default_factory=list)

    def emit(self, message: str, *, batch: EventBatch) -> None:
        self.messages.append(message)


class Outcome(StrEnum):
    BLOCKED = "blocked"
    SPOKE = "spoke"
    SILENT = "silent"
    VALIDATION_FAILED = "validation_failed"
    LLM_ERROR = "llm_error"
    SINK_ERROR = "sink_error"


@dataclass(frozen=True)
class PipelineResult:
    outcome: Outcome
    decision: Decision
    message: str = ""
    error: str | None = None
    validation: ValidationResult | None = None


@dataclass
class Pipeline:
    gatekeeper: Gatekeeper
    context: ContextBuilder
    llm: LLMClient
    validator: OutputValidator
    sink: OutputSink
    log: SpeechLog
    audit: UsageAudit
    clock: Clock
    max_tokens: int = 400
    temperature: float | None = None
    json_mode: bool = True
    raw_log_chars: int = 500

    def handle(self, batch: EventBatch) -> PipelineResult:
        self._log_user_speech(batch)
        decision = self.gatekeeper.decide(batch)
        if not decision.allowed:
            return PipelineResult(Outcome.BLOCKED, decision, error=decision.reason_text)

        messages = self.context.build(batch, self.clock.now())
        try:
            response = self.llm.complete(
                messages, json_mode=self.json_mode, max_tokens=self.max_tokens, temperature=self.temperature
            )
        except Exception as exc:  # noqa: BLE001 - any provider failure means silence
            error = self._scrub(f"{type(exc).__name__}: {exc}")[: self.raw_log_chars]
            self.audit.record(
                ts=self.clock.now(), provider=self.llm.provider, model=self.llm.model,
                usage=None, ok=False, batch_id=batch.id, error=error,
            )  # fmt: skip
            self._record(batch, RecordKind.LLM_ERROR, decision, reason=error)
            return PipelineResult(Outcome.LLM_ERROR, decision, error=error)

        self.audit.record(
            ts=self.clock.now(), provider=response.provider, model=response.model,
            usage=response.usage, ok=True, batch_id=batch.id,
        )  # fmt: skip
        result = self.validator.validate(response.text)
        if not result.ok or result.output is None:
            self._record(
                batch, RecordKind.VALIDATION_FAILED, decision,
                reason=result.error, raw=response.text[: self.raw_log_chars],
            )  # fmt: skip
            return PipelineResult(Outcome.VALIDATION_FAILED, decision, error=result.error, validation=result)

        output = result.output
        if not output.should_speak:
            self._record(batch, RecordKind.SILENT, decision, message=output.message)
            return PipelineResult(Outcome.SILENT, decision, validation=result)

        try:
            self.sink.emit(output.message, batch=batch)
        except Exception as exc:  # noqa: BLE001 - an undelivered line is not spoken
            error = f"{type(exc).__name__}: {exc}"[: self.raw_log_chars]
            self._record(batch, RecordKind.SINK_ERROR, decision, message=output.message, reason=error)
            return PipelineResult(Outcome.SINK_ERROR, decision, message=output.message, error=error, validation=result)
        self._record(batch, RecordKind.SPOKE, decision, message=output.message)
        return PipelineResult(Outcome.SPOKE, decision, message=output.message, validation=result)

    def _record(
        self,
        batch: EventBatch,
        kind: RecordKind,
        decision: Decision,
        *,
        message: str = "",
        reason: str | None = None,
        raw: str | None = None,
    ) -> None:
        self.log.append(
            SpeechRecord(
                ts=self.clock.now(), kind=kind, batch_id=batch.id, event_ids=batch.event_ids,
                message=message, reason=reason, proactive=decision.proactive, raw=raw,
            )
        )  # fmt: skip

    def _log_user_speech(self, batch: EventBatch) -> None:
        for event in batch.events:
            if event.kind is EventKind.USER_SPEECH:
                self.log.append(
                    SpeechRecord(
                        ts=event.created_at, kind=RecordKind.USER_SAID, batch_id=batch.id,
                        event_ids=[event.id], message=str(event.payload.get("text", "")),
                    )
                )  # fmt: skip

    def _scrub(self, text: str) -> str:
        redact = getattr(self.llm, "redact", None)
        return redact(text) if callable(redact) else text
