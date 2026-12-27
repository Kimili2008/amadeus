"""CORE83MEMFIX: small memory JSON calls survive a cut-off answer; memory events log their SSE client count;
tests never reach the live service ports."""

from __future__ import annotations

import json
import socket

import pytest

from core.actions import ActionAudit
from core.hub import Hub
from core.llm.base import LLMResponse, Usage
from core.memory import MemoryFlow, MemoryStore
from core.memory.engine import RETRY_TOKENS

CUT = '{"file": "plans.md", "'   # what the real model sent with finish_reason "length" (probe, 2026-12-12)
PLAN = json.dumps({"file": "plans.md", "line": "The user has an ICPC contest on 2026-12-02.", "until": "2026-12-02"})
ZH_DESK = "\u8bb0\u4f4f\u6211\u7684\u684c\u5b50\u5728\u7a97\u8fb9"


class StubLLM:
    """Scripted (text, finish_reason) answers; records max_tokens of every call."""

    provider, model = "stub", "stub"

    def __init__(self, *answers: tuple[str, str | None]) -> None:
        self.answers = list(answers)
        self.max_tokens: list[int] = []

    def complete(self, messages, *, json_mode=True, max_tokens=400, temperature=None):  # noqa: ANN001
        self.max_tokens.append(max_tokens)
        text, finish = self.answers.pop(0)
        return LLMResponse(text, self.provider, self.model, Usage(0, 0, 0), finish_reason=finish)


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(tmp_path / "memory")
    s.ensure()
    return s


def make_flow(tmp_path, store, clock, llm, logs):
    return MemoryFlow(store, ActionAudit(tmp_path / "audit.jsonl"), clock, "Europe/London", llm=llm, log=logs.append)


def _text(store, name):
    return (store.root / name).read_text(encoding="utf-8")


def test_cut_off_normalization_is_retried_and_the_plan_gets_its_date(tmp_path, store, clock):
    logs: list[str] = []
    llm = StubLLM((CUT, "length"), (PLAN, "stop"))
    f = make_flow(tmp_path, store, clock, llm, logs)
    r = f.command("remember", "The user has an ICPC contest tomorrow.")
    assert r["ok"] and r["file"] == "plans.md"
    assert "[until 2026-12-02] The user has an ICPC contest on 2026-12-02." in _text(store, "plans.md")
    assert "ICPC" not in _text(store, "profile.md")        # not a permanent "tomorrow" any more
    assert llm.max_tokens[1] == RETRY_TOKENS and llm.max_tokens[0] < RETRY_TOKENS
    assert any("answer cut off (finish_reason=length" in x for x in logs)
    assert not any("normalization unavailable" in x for x in logs)


def test_unreadable_answer_without_finish_reason_is_retried(tmp_path, store, clock):
    llm = StubLLM(("sure! " + CUT, None), (PLAN, None))
    f = make_flow(tmp_path, store, clock, llm, [])
    assert f.command("remember", "I have an ICPC contest tomorrow")["file"] == "plans.md"
    assert len(llm.max_tokens) == 2


def test_a_good_first_answer_makes_one_call(tmp_path, store, clock):
    llm = StubLLM((PLAN, "stop"))
    f = make_flow(tmp_path, store, clock, llm, [])
    assert f.command("remember", "I have an ICPC contest tomorrow")["file"] == "plans.md"
    assert len(llm.max_tokens) == 1


def test_two_cut_off_answers_still_save_the_raw_text_once(tmp_path, store, clock):
    logs: list[str] = []
    llm = StubLLM((CUT, "length"), (CUT, "length"))
    f = make_flow(tmp_path, store, clock, llm, logs)
    r = f.command("remember", ZH_DESK)
    assert r["ok"] and ZH_DESK in _text(store, "profile.md")   # nothing lost, as before
    assert len(llm.max_tokens) == 2
    assert any("normalization unavailable" in x for x in logs)


def test_cut_off_interpretation_is_retried(tmp_path, store, clock):
    answer = json.dumps({"kind": "remember", "fact": "The user's desk is by the window."})
    llm = StubLLM(('{"kind": "reme', "length"), (answer, "stop"))
    f = make_flow(tmp_path, store, clock, llm, [])
    it = f._interpret("remember my desk is by the window")
    assert it is not None and it.kind == "remember" and "window" in it.fact
    assert llm.max_tokens[1] == RETRY_TOKENS


def test_memory_event_reaches_sse_clients_and_logs_the_count(tmp_path, store, clock):
    logs: list[str] = []
    hub = Hub(0)   # never started: no port
    f = make_flow(tmp_path, store, clock, None, logs).register(hub)
    f.command("remember", "my desk is by the window")
    assert "memory: event write sent to 0 SSE client(s)" in logs
    q = hub._subscribe()   # a page (the memory toast) listening
    f.command("remember", "my tutorial is on Thursdays")
    event, data = q.get(timeout=1)
    while event != "memory":   # a new client first gets the state snapshot
        event, data = q.get(timeout=1)
    assert event == "memory" and data["op"] == "write" and "Thursdays" in data["text"] and data["undoable"]
    assert "memory: event write sent to 1 SSE client(s)" in logs


@pytest.mark.parametrize("port", [7769, 8880, 12393, 12394, 12396])
def test_live_ports_are_refused_in_tests(port):
    with socket.socket() as s, pytest.raises(ConnectionRefusedError, match="test guard"):
        s.connect(("127.0.0.1", port))


def test_other_loopback_ports_still_work():
    import urllib.request

    hub = Hub(0).start()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{hub.url}/health", timeout=2) as resp:
            assert json.loads(resp.read())["ok"] is True
    finally:
        hub.stop()
