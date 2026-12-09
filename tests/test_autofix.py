"""AUTOFIX: write-pass failures never block later turns, a reset chat keeps the recent conversation,
and an explicit remember keeps the relationship."""

from __future__ import annotations

import json
from datetime import timedelta

from core.actions import ActionAudit
from core.llm.base import LLMError
from core.llm.fake import FakeLLM
from core.memory import MemoryFlow, MemoryStore
from core.memory.engine import RECAP_CHARS, RECAP_TURNS, _json

CH = {"file": "profile.md", "line": "The user has a close friend Alex Chen, a first-year undergraduate in Germany"}


def _flow(tmp_path, clock, llm=None):
    s = MemoryStore(tmp_path / "memory")
    s.ensure()
    f = MemoryFlow(s, ActionAudit(tmp_path / "audit.jsonl"), clock, "Europe/London", llm=llm, quiet_s=600, summary_hour=4)
    f._state["summarized"] = [(clock.now().date() - timedelta(days=1)).isoformat()]
    return s, f


def _fail_log(f):
    logs = []
    f._log = logs.append  # type: ignore[method-assign]
    return logs


# --- 1. the JSONDecodeError and what gets logged -----------------------------------------------------------


def test_json_decode_error_from_provider_is_logged_with_detail_and_never_a_key(tmp_path, clock):
    llm = FakeLLM(default=json.JSONDecodeError("Expecting value sk-SECRET", "x", 0))
    s, f = _flow(tmp_path, clock, llm)
    logs = _fail_log(f)
    f.turn({"user": "I have a close friend called Alex Chen", "reply": "ok"})
    clock.advance(601)
    f.tick()
    line = next(x for x in logs if "write pass failed" in x)
    assert "JSONDecodeError" in line and "finish_reason=None" in line


def test_truncated_and_fenced_model_answers_still_parse():
    full = json.dumps({"changes": [CH, CH | {"line": "second"}]})
    assert _json("```json\n" + full[:-30]) == {"changes": [CH]}
    assert _json("Here you go:\n" + full) == {"changes": [CH, CH | {"line": "second"}]}


def test_failure_log_has_finish_reason_and_truncated_head(tmp_path, clock):
    llm = FakeLLM(default="x" * 5000)
    s, f = _flow(tmp_path, clock, llm)
    logs = _fail_log(f)
    f.turn({"user": "I study physics", "reply": "ok"})
    clock.advance(601)
    f.tick()
    line = next(x for x in logs if "write pass failed" in x)
    assert "ValueError" in line and "finish_reason" in line and "head='" in line and len(line) < 500


# --- 2. one bad batch cannot block the later turns -----------------------------------------------------------


def test_bad_batch_is_skipped_after_three_tries_and_later_turns_are_read(tmp_path, clock):
    llm = FakeLLM(script=["garbage", "garbage", "garbage"], default=json.dumps({"changes": [CH]}))
    s, f = _flow(tmp_path, clock, llm)
    logs = _fail_log(f)
    f.turn({"user": "I study physics", "reply": "ok"})
    for _ in range(3):
        clock.advance(3700)
        f.tick()
    assert any("skipped batch" in x for x in logs) and f.status()["failures"] == 0
    f.turn({"user": "I have a close friend called Alex Chen", "reply": "nice"})
    clock.advance(3700)
    f.tick()
    assert s.read("profile.md").lines == ["[auto] " + CH["line"]]
    assert f._state["tx_done"]  # MEMFIX4 per-transcript counts still tracked


def test_skip_survives_growing_batch_and_core_restart_and_undecodable_body_retries_without_json_mode(tmp_path, clock):
    llm = FakeLLM(default="garbage")
    s, f = _flow(tmp_path, clock, llm)
    logs = _fail_log(f)
    f.turn({"user": "I study physics", "reply": "ok"})
    clock.advance(3700)
    f.tick()                                            # failure 1
    f.turn({"user": "I live in university", "reply": "ok"})  # the batch end moves; it must still be the same batch
    clock.advance(3700)
    f.tick()                                            # failure 2
    f2 = MemoryFlow(s, ActionAudit(tmp_path / "audit.jsonl"), clock, "Europe/London", llm=llm, quiet_s=600, summary_hour=4)
    f2._state["summarized"] = f._state["summarized"]
    logs2 = _fail_log(f2)                               # restart: the count comes back from .state.json
    clock.advance(3700)
    f2.tick()                                           # failure 3 -> skipped
    assert any("skipped batch" in x for x in logs2) and f2._pending_count() == 0
    # a provider body that is not JSON: one retry without json_mode
    llm2 = FakeLLM(script=[json.JSONDecodeError("x", "y", 0)], default=json.dumps({"changes": [CH]}))
    s3, f3 = _flow(tmp_path / "b", clock, llm2)
    f3.turn({"user": "I have a close friend called Alex Chen", "reply": "nice"})
    clock.advance(601)
    f3.tick()
    assert [c.json_mode for c in llm2.calls] == [True, False] and s3.read("profile.md").lines == ["[auto] " + CH["line"]]


def test_empty_model_answer_also_counts_as_a_bad_batch_but_network_errors_do_not(tmp_path, clock):
    s, f = _flow(tmp_path, clock, FakeLLM(default=LLMError("empty response")))
    f.turn({"user": "I study physics", "reply": "ok"})
    for _ in range(3):
        clock.advance(3700)
        f.tick()
    assert f._pending_count() == 0
    s2, f2 = _flow(tmp_path / "b", clock, FakeLLM(default=ConnectionError("down")))
    f2.turn({"user": "I study physics", "reply": "ok"})
    for _ in range(5):
        clock.advance(3700)
        f2.tick()
    assert f2._pending_count() == 1


# --- 3. the recent conversation survives a reset chat history ------------------------------------------------


def test_context_carries_recent_turns_bounded_and_recent_only(tmp_path, clock):
    s, f = _flow(tmp_path, clock)
    f.turn({"user": "old news about my cat", "reply": "ok"})
    clock.advance(5 * 3600)
    f.turn({"user": "I have a close friend called Alex Chen. He's first year undergrad in Germany", "reply": "Nice!"})
    clock.advance(23 * 60)
    text = f.context({"text": "do you remember my friend?", "turn_id": "a"})["text"]
    assert "Recent conversation" in text and "Alex Chen" in text and "old news" not in text
    for i in range(60):
        f.turn({"user": f"message number {i} " + "x" * 400, "reply": "y" * 400})
    big = f.context({"text": "hi", "turn_id": "b"})["text"]
    recap = big.split("### Recent conversation", 1)[1]
    assert len(recap) <= RECAP_CHARS + 200 and "message number 59" in recap and recap.count("\n- ") <= RECAP_TURNS
    assert len(big) <= 8200


def test_client_cap_leaves_room_for_the_recap():
    import sys

    from core.config import REPO_ROOT

    olv = str(REPO_ROOT / "integrations" / "olv")
    if olv not in sys.path:
        sys.path.insert(0, olv)
    import memory_context

    assert memory_context.MAX_CHARS >= 5000 + RECAP_CHARS


# --- 4. explicit remember keeps the relationship -----------------------------------------------------------------


def test_remember_this_sees_recent_turns_and_prompts_keep_the_relationship(tmp_path, clock):
    answers = [   # 1st call: interpret "Please remember this" from the recent turns; 2nd: normalize the fact
        json.dumps({"kind": "remember", "fact": "a friend is the user's close friend, a first-year undergraduate in Germany"}),
        json.dumps({"file": "people/alex-chen.md", "line": "a friend is the user's close friend, a first-year undergraduate in Germany"}),
    ]
    llm = FakeLLM(script=answers)
    s, f = _flow(tmp_path, clock, llm)
    f.turn({"user": "I have a close friend called Alex Chen. He's first year undergrad in Germany", "reply": "Nice!"})
    clock.advance(60)
    res = f.context({"text": "Please remember this", "turn_id": "r1"})
    system, user = llm.calls[0].messages[0].content, llm.calls[0].messages[1].content
    assert "close friend" in system and "Alex Chen" in user
    saved = s.read("people/alex-chen.md")
    assert saved is not None and any("close friend" in x for x in saved.lines)


def test_normalize_call_gets_recent_conversation(tmp_path, clock):
    note = json.dumps({"file": "profile.md", "line": "a friend is the user's close friend"})
    llm = FakeLLM(default=note)
    s, f = _flow(tmp_path, clock, llm)
    f.turn({"user": "Alex Chen is my close friend", "reply": "ok"})
    f.command("remember", "this")
    msgs = llm.calls[0].messages
    assert "close friend" in msgs[0].content and "Alex Chen is my close friend" in msgs[1].content
    assert s.read("profile.md").lines == ["[stated] a friend is the user's close friend"]
