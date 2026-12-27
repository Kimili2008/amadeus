"""Wiring: build the pipeline from config and drive sources -> debouncer -> pipeline."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from core.actions import ActionAudit, ActionDispatcher, ActionTarget
from core.clock import Clock
from core.config import AmadeusConfig
from core.context import ContextBuilder
from core.debounce import Debouncer
from core.events import CalendarSource, Event
from core.debounce import EventBatch
from core.gatekeeper import Gatekeeper, LightsOutLedger
from core.llm.audit import UsageAudit
from core.llm.base import LLMClient
from core.persona import Persona
from core.pipeline import OutputSink, Pipeline, PipelineResult
from core.speech_log import SpeechLog
from core.validation import OutputValidator


class EventSource(Protocol):
    def tick(self) -> list[Event]: ...


FROM_CONFIG = object()  # build_pipeline default: derive the calendar from config.calendar

AfterBatch = Callable[[EventBatch, PipelineResult], None]


def build_pipeline(
    config: AmadeusConfig,
    llm: LLMClient,
    clock: Clock,
    sink: OutputSink,
    persona: Persona | None = None,
    dispatcher: ActionDispatcher | None = None,
    calendar: CalendarSource | None | object = FROM_CONFIG,
    plugins: Any = None,
) -> Pipeline:
    """`plugins` (the PluginManager of the running core) gives the persona of each batch and says which proactive events
    may speak at all. Without it (simulate, tests): `persona`, else the default of the config, and no such limit."""
    if calendar is FROM_CONFIG:
        from core.agenda import calendar_from_config

        calendar = calendar_from_config(config)
    from core.plugins.loader import EMOTION_TAGS, default_pipeline_persona

    source: Persona | Callable[[], Persona] = persona or (
        plugins.pipeline_persona if plugins is not None else default_pipeline_persona(config))
    log= SpeechLog(config.resolve(config.paths.log_dir), config.tz)
    ledger = LightsOutLedger(config.resolve(config.paths.state_dir) / "lights_out.json")
    gatekeeper = Gatekeeper.from_config(config.gatekeeper, log, clock, ledger)
    validator = OutputValidator(
        source.meta.emotion_tags if isinstance(source, Persona) else list(EMOTION_TAGS),
        max_sentences=config.validation.max_sentences,
        require_emotion_tag=config.validation.require_emotion_tag,
    )
    return Pipeline(
        gatekeeper=gatekeeper,
        context=ContextBuilder(config, source, log, calendar),  # type: ignore[arg-type]
        llm=llm,
        validator=validator,
        sink=sink,
        log=log,
        audit=UsageAudit(config.resolve(config.paths.audit_file)),
        clock=clock,
        max_tokens=config.llm.max_tokens,
        temperature=config.llm.temperature,
        json_mode=config.llm.json_mode,
        raw_log_chars=config.validation.raw_log_chars,
        dispatcher=dispatcher,
        may_speak=plugins.may_speak if plugins is not None else None,
    )


def build_dispatcher(config: AmadeusConfig, clock: Clock, targets: Sequence[ActionTarget]) -> ActionDispatcher:
    return ActionDispatcher(list(targets), ActionAudit(config.resolve(config.paths.actions_audit_file)), clock)


@dataclass
class Runtime:
    """One `tick()` polls every source, feeds the debouncer and runs ready batches.

    `after_batch` hooks see every (batch, result), e.g. the lights-out dim that follows
    a nudge line (or the model's silence)."""

    sources: Sequence[EventSource]
    debouncer: Debouncer
    pipeline: Pipeline
    results: list[PipelineResult] = field(default_factory=list)
    after_batch: Sequence[AfterBatch] = ()

    def tick(self) -> list[PipelineResult]:
        for source in self.sources:
            self.debouncer.add_many(source.tick())
        out: list[PipelineResult] = []
        for batch in self.debouncer.poll():
            result = self.pipeline.handle(batch)
            for hook in self.after_batch:
                hook(batch, result)
            out.append(result)
        self.results.extend(out)
        return out
