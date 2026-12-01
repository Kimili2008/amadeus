from __future__ import annotations

import json
from datetime import timedelta

import pytest

from core.app import Runtime, build_pipeline
from core.config import GatekeeperConfig, QuietHours, ValidationConfig
from core.debounce import Debouncer
from core.events import CalendarEntry, CalendarPoller, EventKind, StubCalendar, UserSpeechSource
from core.llm.audit import UsageAudit
from core.llm.fake import FakeLLM
from core.pipeline import ConsoleSink, ListSink, Outcome
from core.speech_log import RecordKind

from tests.conftest import make_batch, make_config, make_event

SPEAK = json.dumps({"should_speak": True, "message": "[neutral] Your lecture starts in ten minutes."})
SILENT = json.dumps({"should_speak": False, "message": ""})


def setup(config, clock, persona, *script):
    llm = FakeLLM(script=list(script))
    sink = ListSink()
    return build_pipeline(config, llm, clock, sink, persona), llm, sink


def timer_batch(clock):
    return make_batch(make_event(EventKind.TIMER, clock.now(), label="lecture"))


def kinds(pipeline, clock):
    return [r.kind for r in pipeline.log.today(clock.now())]


def test_speak_end_to_end(config, clock, persona):
    p, llm, sink = setup(config, clock, persona, SPEAK)
    result = p.handle(timer_batch(clock))
    assert result.outcome is Outcome.SPOKE and result.message.startswith("[neutral]")
    assert sink.messages == [result.message]
    assert len(llm.calls) == 1 and llm.calls[0].json_mode is True and llm.calls[0].max_tokens == 400
    [rec] = p.log.today(clock.now())
    assert rec.kind is RecordKind.SPOKE and rec.proactive and rec.message == result.message
    [audit] = UsageAudit(config.resolve(config.paths.audit_file)).read()
    assert audit["provider"] == "fake" and audit["ok"] and audit["total_tokens"] > 0


def test_silent_decision_logged_not_emitted(config, clock, persona):
    p, llm, sink = setup(config, clock, persona, SILENT)
    assert p.handle(timer_batch(clock)).outcome is Outcome.SILENT
    assert sink.messages == [] and kinds(p, clock) == [RecordKind.SILENT]


def test_validation_failure_is_silent_logged_and_not_retried(config, clock, persona):
    raw = "Sure! " + SPEAK + " " + "x" * 2000
    p, llm, sink = setup(config, clock, persona, raw, SPEAK)
    result = p.handle(timer_batch(clock))
    assert result.outcome is Outcome.VALIDATION_FAILED and result.error.startswith("not_json")
    assert len(llm.calls) == 1  # no retry
    assert sink.messages == []
    [rec] = p.log.today(clock.now())
    assert rec.kind is RecordKind.VALIDATION_FAILED
    assert rec.raw == raw[:500] and rec.reason.startswith("not_json")


def test_too_many_sentences_is_validation_failure(config, clock, persona):
    bad = json.dumps({"should_speak": True, "message": "[joy] A. B. C. D."})
    p, llm, _ = setup(config, clock, persona, bad)
    assert p.handle(timer_batch(clock)).outcome is Outcome.VALIDATION_FAILED
    assert len(llm.calls) == 1


def test_llm_exception_is_silent_and_logged(config, clock, persona):
    p, llm, sink = setup(config, clock, persona, ConnectionError("network down"))
    result = p.handle(timer_batch(clock))
    assert result.outcome is Outcome.LLM_ERROR and "network down" in result.error
    assert len(llm.calls) == 1 and sink.messages == []
    [rec] = p.log.today(clock.now())
    assert rec.kind is RecordKind.LLM_ERROR and "ConnectionError" in rec.reason
    [audit] = UsageAudit(config.resolve(config.paths.audit_file)).read()
    assert audit["ok"] is False and audit["input_tokens"] is None


def test_llm_error_message_is_redacted(config, clock, persona):
    class Leaky(FakeLLM):
        def redact(self, text: str) -> str:
            return text.replace("sk-secret", "***")

    llm = Leaky(script=[RuntimeError("bad key sk-secret")])
    p = build_pipeline(config, llm, clock, ListSink(), persona)
    result = p.handle(timer_batch(clock))
    assert "sk-secret" not in result.error
    log_text = "".join(f.read_text() for f in p.log.log_dir.glob("*.jsonl"))
    assert "sk-secret" not in log_text


def test_blocked_batch_never_calls_llm(tmp_path, clock, persona):
    cfg = make_config(tmp_path, gatekeeper=GatekeeperConfig(focus_mode=True))
    p, llm, sink = setup(cfg, clock, persona, SPEAK)
    result = p.handle(timer_batch(clock))
    assert result.outcome is Outcome.BLOCKED and result.error == "focus_mode"
    assert llm.calls == [] and kinds(p, clock) == [RecordKind.BLOCKED]


def test_user_speech_logged_and_answered_during_focus(tmp_path, clock, persona):
    cfg = make_config(tmp_path, gatekeeper=GatekeeperConfig(focus_mode=True))
    reply = json.dumps({"should_speak": True, "message": "[smirk] A phasor is a rotating complex number."})
    p, llm, sink = setup(cfg, clock, persona, reply)
    batch = make_batch(make_event(EventKind.USER_SPEECH, clock.now(), text="What is a phasor?"))
    result = p.handle(batch)
    assert result.outcome is Outcome.SPOKE and not result.decision.proactive
    recs = p.log.today(clock.now())
    assert [r.kind for r in recs] == [RecordKind.USER_SAID, RecordKind.SPOKE]
    assert recs[0].message == "What is a phasor?" and recs[1].proactive is False


def test_cap_reached_after_two_reminders(tmp_path, clock, persona):
    cfg = make_config(tmp_path, gatekeeper=GatekeeperConfig(daily_proactive_cap=2, min_interval_min=0,
                                                             quiet_hours=QuietHours(enabled=False)))  # fmt: skip
    p, llm, sink = setup(cfg, clock, persona, SPEAK, SPEAK, SPEAK)
    outcomes = []
    for _ in range(3):
        outcomes.append(p.handle(timer_batch(clock)).outcome)
        clock.advance(minutes=5)
    assert outcomes == [Outcome.SPOKE, Outcome.SPOKE, Outcome.BLOCKED]
    assert len(llm.calls) == 2
    # the next prompt tells the model what already happened today
    p2, llm2, _ = setup(cfg, clock, persona, SPEAK)
    p2.handle(make_batch(make_event(EventKind.USER_SPEECH, clock.now(), text="hi")))
    state = llm2.calls[0].messages[-1].content
    assert "2 of daily cap 2; blocked today: 1" in state


def test_runtime_calendar_to_speech(config, clock, persona):
    p, llm, sink = setup(config, clock, persona, SPEAK)
    cal = StubCalendar([CalendarEntry("c1", "Analog Circuits", clock.now() + timedelta(minutes=12))])
    speech = UserSpeechSource(clock)
    rt = Runtime([CalendarPoller(cal, clock), speech], Debouncer(clock, window_s=45, max_wait_s=120), p)
    for _ in range(10):  # 5 minutes in 30 s ticks
        rt.tick()
        clock.advance(30)
    assert [r.outcome for r in rt.results] == [Outcome.SPOKE]
    assert len(llm.calls) == 1


def test_console_sink_prints(capsys, clock):
    ConsoleSink(prefix="A> ").emit("[joy] hi", batch=timer_batch(clock))
    assert capsys.readouterr().out == "A> [joy] hi\n"


def test_temperature_and_tokens_forwarded(tmp_path, clock, persona):
    from core.config import LLMCallConfig

    cfg = make_config(tmp_path, llm=LLMCallConfig(max_tokens=123, temperature=0.4),
                      validation=ValidationConfig(raw_log_chars=10))  # fmt: skip
    p, llm, _ = setup(cfg, clock, persona, "garbage" * 10)
    p.handle(timer_batch(clock))
    assert llm.calls[0].max_tokens == 123 and llm.calls[0].temperature == 0.4
    assert len(p.log.today(clock.now())[0].raw) == 10


@pytest.mark.parametrize("bad", ['{"should_speak": "true", "message": "[joy] Hi."}', "```json\n{}\n```"])
def test_schema_failures_stay_silent(config, clock, persona, bad):
    p, llm, sink = setup(config, clock, persona, bad)
    assert p.handle(timer_batch(clock)).outcome is Outcome.VALIDATION_FAILED and sink.messages == []
