"""Wiring: build the pipeline from config and drive sources -> debouncer -> pipeline."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from core.clock import Clock
from core.config import AmadeusConfig
from core.context import ContextBuilder
from core.debounce import Debouncer
from core.events import Event
from core.gatekeeper import Gatekeeper
from core.llm.audit import UsageAudit
from core.llm.base import LLMClient
from core.persona import Persona, load_persona
from core.pipeline import OutputSink, Pipeline, PipelineResult
from core.speech_log import SpeechLog
from core.validation import OutputValidator


class EventSource(Protocol):
    def tick(self) -> list[Event]: ...


def build_pipeline(
    config: AmadeusConfig,
    llm: LLMClient,
    clock: Clock,
    sink: OutputSink,
    persona: Persona | None = None,
) -> Pipeline:
    persona = persona or load_persona(config.resolve(config.paths.persona_dir))
    log = SpeechLog(config.resolve(config.paths.log_dir), config.tz)
    gatekeeper = Gatekeeper.from_config(config.gatekeeper, log, clock)
    validator = OutputValidator(
        persona.meta.emotion_tags,
        max_sentences=config.validation.max_sentences,
        require_emotion_tag=config.validation.require_emotion_tag,
    )
    return Pipeline(
        gatekeeper=gatekeeper,
        context=ContextBuilder(config, persona, log),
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
    )


@dataclass
class Runtime:
    """One `tick()` polls every source, feeds the debouncer and runs ready batches."""

    sources: Sequence[EventSource]
    debouncer: Debouncer
    pipeline: Pipeline
    results: list[PipelineResult] = field(default_factory=list)

    def tick(self) -> list[PipelineResult]:
        for source in self.sources:
            self.debouncer.add_many(source.tick())
        out = [self.pipeline.handle(batch) for batch in self.debouncer.poll()]
        self.results.extend(out)
        return out
