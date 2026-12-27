"""Pipeline: one event batch end to end.

Gatekeeper -> Context Builder -> LLM -> Validate -> Output sink (-> LLM actions, if a
dispatcher is set and the line was spoken). Any LLM error,
validation failure or delivery failure leaves Amadeus silent, is logged, and is never retried.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from core.actions import Action, ActionDispatcher
from core.clock import Clock
from core.context import ContextBuilder
from core.debounce import EventBatch
from core.events import EventKind
from core.gatekeeper import Decision, Gatekeeper, Reason
from core.llm.audit import UsageAudit
from core.llm.base import LLMClient
from core.speech_log import RecordKind, SpeechLog, SpeechRecord
from core.validation import OutputValidator, ValidationResult


HELD = "held"  # returned by a sink that keeps the line for later (phone call); not spoken yet


class OutputSink(Protocol):
    """Where an approved utterance goes (Live2D + TTS later; console/list now).

    `emit` returns None once the line is delivered, or HELD when a wrapper (the phone-call
    coordinator) keeps it to speak later; it raises if delivery failed."""

    def emit(self, message: str, *, batch: EventBatch) -> object: ...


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
    RINGING = "ringing"  # line held for a phone call; SPOKE or MISSED_CALL is logged later


@dataclass(frozen=True)
class PipelineResult:
    outcome: Outcome
    decision: Decision
    message: str = ""
    error: str | None = None
    validation: ValidationResult | None = None
    actions: list[Action] = field(default_factory=list)  # LLM actions dispatched after speaking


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
    dispatcher: ActionDispatcher | None = None  # None = actions in the model output are ignored

    may_speak: Callable[[EventBatch], bool] | None = None   # core/plugins: is a line about these events allowed at all?

    def handle(self, batch: EventBatch) -> PipelineResult:
        self._log_user_speech(batch)
        if self.may_speak is not None and not batch.has_user_speech and not self.may_speak(batch):
            # asked first, so the events use up neither a model call nor the daily cap
            decision = Decision(False, (Reason.NO_CAPABILITY,), proactive=True)
            return PipelineResult(Outcome.BLOCKED, decision, error=decision.reason_text)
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
            self._drop_actions(output.actions, batch, "not spoken: should_speak false")
            return PipelineResult(Outcome.SILENT, decision, validation=result)

        try:
            delivery = self.sink.emit(output.message, batch=batch)
        except Exception as exc:  # noqa: BLE001 - an undelivered line is not spoken
            error = f"{type(exc).__name__}: {exc}"[: self.raw_log_chars]
            self._record(batch, RecordKind.SINK_ERROR, decision, message=output.message, reason=error)
            self._drop_actions(output.actions, batch, "not spoken: sink_error")
            return PipelineResult(Outcome.SINK_ERROR, decision, message=output.message, error=error, validation=result)
        if delivery == HELD:
            # The phone-call coordinator logs SPOKE on answer or MISSED_CALL on timeout; RINGING
            # is not counted, so the daily cap sees this line at most once.
            self._record(batch, RecordKind.RINGING, decision, message=output.message)
            self._drop_actions(output.actions, batch, "not spoken: held for phone call")
            return PipelineResult(Outcome.RINGING, decision, message=output.message, validation=result)
        self._record(batch, RecordKind.SPOKE, decision, message=output.message)
        actions: list[Action] = []
        if self.dispatcher is not None and output.actions:
            actions = self.dispatcher.submit(output.actions, "llm", batch_id=batch.id)
        return PipelineResult(Outcome.SPOKE, decision, message=output.message, validation=result, actions=actions)

    def _drop_actions(self, raw: list[Any], batch: EventBatch, note: str) -> None:
        # LLM actions run only when the Gatekeeper allowed the batch AND the line was spoken.
        if self.dispatcher is not None and raw:
            self.dispatcher.drop_all(raw, "llm", note, batch_id=batch.id)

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
