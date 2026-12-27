from __future__ import annotations

import json
from datetime import timedelta

from core.config import ContextConfig
from core.context import ContextBuilder, load_today
from core.events import EventKind
from core.gatekeeper import Gatekeeper
from core.speech_log import RecordKind, SpeechRecord

from tests.conftest import make_batch, make_config, make_event

TODAY = {
    "date": "2026-12-01",
    "schedule": [{"start": "14:00", "title": "English Literature seminar", "location": "Arts 1.03"}],
    "open_tasks": [{"title": "Problem sheet 5", "due": "2026-12-03", "course": "Linear Algebra"}],
    "completed_tasks": [{"title": "Review lecture 8"}],
    "notes": ["Bed before midnight"],
}


def write_today(config, data=TODAY):
    path = config.resolve(config.paths.today_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def builder(config, persona, log):
    return ContextBuilder(config, persona, log)


def timer_batch(clock):
    return make_batch(make_event(EventKind.TIMER, clock.now(), label="stretch"))


def test_structure_system_fewshots_then_state(config, persona, log, clock):
    write_today(config)
    msgs = builder(config, persona, log).build(timer_batch(clock), clock.now())
    assert msgs[0].role == "system"
    assert msgs[0].content.startswith("You are ") and "Amadeus" not in msgs[0].content
    assert '{"should_speak"' in msgs[0].content and "ONLY one JSON object" in msgs[0].content
    assert "[smirk]" in msgs[0].content  # allowed tags listed
    shots = msgs[1:-1]
    assert len(shots) == 2 * len(persona.few_shots)
    assert [m.role for m in shots[:2]] == ["user", "assistant"]
    json.loads(shots[1].content)  # assistant few-shot turns are valid JSON
    assert msgs[-1].role == "user"


def test_few_shot_limit(tmp_path, persona, log, clock):
    cfg = make_config(tmp_path, context=ContextConfig(few_shot_limit=3))
    assert len(builder(cfg, persona, log).build(timer_batch(clock), clock.now())) == 1 + 6 + 1


def test_includes_today_json(config, persona, log, clock):
    write_today(config)
    state = builder(config, persona, log).build(timer_batch(clock), clock.now())[-1].content
    for needle in ("English Literature seminar", "Problem sheet 5", "Review lecture 8", "Bed before midnight"):
        assert needle in state
    assert "warning" not in state


def test_stale_today_json_flagged(config, persona, log, clock):
    write_today(config, {**TODAY, "date": "2026-11-30"})
    state = builder(config, persona, log).state_message(timer_batch(clock), clock.now())
    assert "dated 2026-11-30" in state


def test_missing_today_json_handled(config, persona, log, clock):
    state = builder(config, persona, log).state_message(timer_batch(clock), clock.now())
    assert "no plan available: today.json not found" in state


def test_broken_today_json_handled(config, tmp_path):
    p = tmp_path / "today.json"
    p.write_text("{not json")
    plan, problem = load_today(p)
    assert plan is None and "unreadable" in problem
    p.write_text(json.dumps({"schedule": []}))  # missing date
    assert load_today(p)[0] is None


def test_speech_log_with_blocked_entries_and_counts(config, persona, log, clock):
    log.append(SpeechRecord(ts=clock.now() - timedelta(hours=2), kind=RecordKind.SPOKE,
                            message="[neutral] Lecture in ten minutes.", proactive=True))  # fmt: skip
    log.append(SpeechRecord(ts=clock.now() - timedelta(hours=1), kind=RecordKind.BLOCKED,
                            reason="focus_mode", message="timer:stretch", proactive=True))  # fmt: skip
    state = builder(config, persona, log).state_message(timer_batch(clock), clock.now())
    assert "Proactive utterances today: 1 of daily cap 6; blocked today: 1." in state
    assert "spoke: [neutral] Lecture in ten minutes." in state
    assert "blocked reason=focus_mode: timer:stretch" in state


def test_counts_match_gatekeeper(config, persona, log, clock):
    for i in range(3):
        log.append(SpeechRecord(ts=clock.now() - timedelta(hours=i + 1), kind=RecordKind.SPOKE, proactive=True))
    g = Gatekeeper.from_config(config.gatekeeper, log, clock)
    state = builder(config, persona, log).state_message(timer_batch(clock), clock.now())
    assert f"Proactive utterances today: {len(g.counted_today())} of" in state


def test_log_truncated_to_tail(tmp_path, persona, clock):
    cfg = make_config(tmp_path, context=ContextConfig(log_tail=3))
    from core.speech_log import SpeechLog

    log = SpeechLog(cfg.resolve(cfg.paths.log_dir), cfg.tz)
    for i in range(10):
        log.append(SpeechRecord(ts=clock.now() - timedelta(minutes=60 - i), kind=RecordKind.USER_SAID, message=f"msg-{i}"))
    state = builder(cfg, persona, log).state_message(timer_batch(clock), clock.now())
    assert "msg-9" in state and "msg-7" in state and "msg-6" not in state
    assert "(showing last 3 of 10 entries)" in state


def test_log_tail_zero_and_empty_log(tmp_path, persona, log, clock):
    cfg = make_config(tmp_path, context=ContextConfig(log_tail=0))
    state = builder(cfg, persona, log).state_message(timer_batch(clock), clock.now())
    assert "(nothing yet today)" in state


def test_reply_language_instruction(tmp_path, persona, log, clock):
    # LANG: the proactive line is written in the voice language of the setting (conftest: Japanese), not config
    cfg = make_config(tmp_path, context=ContextConfig(reply_language="en"))
    msgs = builder(cfg, persona, log).build(timer_batch(clock), clock.now())
    assert "Reply in Japanese" in msgs[0].content
    assert "{reply_language}" not in msgs[0].content
    assert "write the message in Japanese only" in msgs[-1].content
    from core import language

    language.reset_for_tests("zh", "en")
    msgs = builder(cfg, persona, log).build(timer_batch(clock), clock.now())
    assert "write the message in Simplified Chinese (Mandarin) only" in msgs[-1].content


def test_event_batch_and_user_speech_note(config, persona, log, clock):
    batch = make_batch(make_event(EventKind.USER_SPEECH, clock.now(), text="What is a phasor?"))
    state = builder(config, persona, log).state_message(batch, clock.now())
    assert "What is a phasor?" in state and "answer them" in state
    assert "Current local time: Tuesday 2026-12-01 12:00 (Europe/London)" in state
