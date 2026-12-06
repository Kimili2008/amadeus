"""CALLFIX4: an answered call's first turn: greeting at once, the generated text only for the check, latency."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types

from core.config import REPO_ROOT
from core.lock import LATENCY_KEYS
from tests.test_lock1 import make

OLV_DIR = REPO_ROOT / "integrations" / "olv"
if str(OLV_DIR) not in sys.path:
    sys.path.insert(0, str(OLV_DIR))

import call_turn  # noqa: E402

GREETING = {"type": "audio", "audio": "UklGRgreeting", "display_text": None}
CHAIN = json.dumps({"type": "control", "text": "conversation-chain-start"})
REPLY_AUDIO = json.dumps({"type": "audio", "audio": "UklGRreply", "display_text": {"text": "Study is over."}})
SILENT = json.dumps({"type": "audio", "audio": None, "display_text": {"text": "x"}})


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_text(self, text):
        self.sent.append(text)


def clock_from(values):
    it = iter(values)
    return lambda: next(it)


def test_start_only_for_a_tagged_signal():
    assert call_turn.start({"type": "ai-speak-signal"}) is None
    assert call_turn.start({"type": "ai-speak-signal", "amadeus_call": "bogus"}) is None
    t = call_turn.start({"type": "ai-speak-signal", "amadeus_call": "night_1", "answered_at": 1000})
    assert t is not None and t.reason == "night_1" and t.answered_at == 1.0
    call_turn.finish(t, interrupted=False, post=lambda *a: None, runner=lambda fn: fn())


def test_greeting_is_queued_right_after_chain_start_before_the_reply():
    t = call_turn.CallTurn("lock_end", None, now=lambda: 10.0)
    ws = FakeWS()
    proxy = call_turn.SendProxy(ws, t, greeting=lambda: GREETING)

    async def turn():
        await proxy.send_text(CHAIN)                       # OLV's conversation start
        await proxy.send_text('{"type": "full-text", "text": "Thinking..."}')
        await proxy.send_text(SILENT)                      # silent display payloads do not count as audio
        await proxy.send_text(REPLY_AUDIO)                 # the LLM reply's first audio

    asyncio.run(turn())
    assert ws.sent[0] == CHAIN and json.loads(ws.sent[1]) == GREETING  # greeting before anything of the LLM turn
    assert ws.sent[-1] == REPLY_AUDIO
    assert t.greeting_at == 10.0 and t.first_audio_at == 10.0


def test_no_filler_available_is_not_an_error():
    t = call_turn.CallTurn("idle", None, now=lambda: 1.0)
    ws = FakeWS()
    asyncio.run(call_turn.SendProxy(ws, t, greeting=lambda: None).send_text(CHAIN))
    assert ws.sent == [CHAIN] and t.report(False)["greeting"] is False


def test_report_has_latency_and_only_the_generated_text():
    # answered at 100.0 s; signal 100.4; greeting 100.5; first token 103.2; first audio 104.0
    t = call_turn.CallTurn("lock_end", 100_000, now=clock_from([100.4, 100.5, 103.2, 104.0]))
    ws = FakeWS()
    proxy = call_turn.SendProxy(ws, t, greeting=lambda: GREETING)
    asyncio.run(proxy.send_text(CHAIN))
    t.mark_token("[joy] A ||EN|| Study is over.")
    asyncio.run(proxy.send_text(REPLY_AUDIO))
    sent = []
    body = call_turn.finish(t, interrupted=False, post=lambda url, b, timeout: sent.append((url, b)), runner=lambda fn: fn())
    assert body["greeting_ms"] == 500 and body["first_token_ms"] == 3200 and body["first_audio_ms"] == 4000
    assert body["from"] == "answer" and body["interrupted"] is False and body["greeting"] is True
    assert body["text"] == "[joy] A ||EN|| Study is over."  # the greeting (audio) is never part of the text
    assert sent and sent[0][0] == call_turn.REPORT_URL
    assert set(LATENCY_KEYS) <= set(body)


def test_interrupted_turn_reports_no_text():
    t = call_turn.CallTurn("lock_end", None, now=lambda: 5.0)
    body = call_turn.finish(t, interrupted=True, post=lambda *a: None, runner=lambda fn: fn())
    assert body["interrupted"] is True and body["text"] == "" and body["first_token_ms"] is None
    assert call_turn.finish(t, interrupted=True, post=lambda *a: None, runner=lambda fn: fn()) == {}  # once


# --- core: audit -------------------------------------------------------------------------------


def audit(tmp_path):
    return [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines() if x.strip()]


LAT = {"greeting": True, "greeting_ms": 480, "first_token_ms": 3100, "first_audio_ms": 4200, "from": "answer",
       "interrupted": False}


def test_handover_opening_check_uses_the_generated_text_and_logs_latency(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "lock_end", "handover_end": "2026-12-01T18:00:00Z"})
    flow.context({"proactive": True})
    r = flow.opening({"reason": "lock_end", "text": "[joy] a ||EN|| Study is over. The sleep lock has started.", **LAT})
    assert r["checked"] is True and r["contradicts"] is False
    last = audit(tmp_path)[-1]
    assert last["type"] == "lockcall" and last["status"] == "opening ok"
    assert last["params"]["first_token_ms"] == 3100 and last["params"]["greeting_ms"] == 480


def test_interrupted_handover_turn_is_no_opening_not_ok(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "lock_end", "handover_end": "2026-12-01T18:00:00Z"})
    flow.context({"proactive": True})
    flow.opening({"reason": "lock_end", "text": "", **{**LAT, "first_token_ms": None, "interrupted": True}})
    assert audit(tmp_path)[-1]["status"] == "no opening"


def test_every_call_turn_logs_latency(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.opening({"reason": "night_1", "text": "[joy] a ||EN|| Go to bed.", **LAT})
    flow.opening({"reason": "sleep_soon", "text": "x", **LAT})
    flow.opening({"reason": "idle", "text": "y", **LAT})
    rows = audit(tmp_path)
    assert [(r["type"], r["status"], r["params"]["reason"]) for r in rows] == [
        ("night_call", "turn", "night_1"), ("lockcall", "turn", "sleep_soon"), ("lockcall", "turn", "idle")]
    assert all(r["params"]["first_audio_ms"] == 4200 for r in rows)
    assert flow.opening({"text": "old bridge, no latency"}) == {"ok": True, "checked": False}


# --- bridge: the wrapper around OLV's conversation trigger ----------------------------------------


def test_bridge_wrapper_greets_tagged_calls_only(monkeypatch):
    spec = importlib.util.spec_from_file_location("amadeus_bridge_cf4", OLV_DIR / "amadeus_bridge.py")
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    order = []

    async def original(**kw):  # stands in for OLV's handle_conversation_trigger
        ws = kw["websocket"]

        async def turn():
            await ws.send_text(CHAIN)
            order.append("llm starts")
            await ws.send_text(REPLY_AUDIO)

        kw["current_conversation_tasks"][kw["client_uid"]] = asyncio.ensure_future(turn())

    wh = types.ModuleType("src.open_llm_vtuber.websocket_handler")
    wh.handle_conversation_trigger = original
    fl = types.ModuleType("src.open_llm_vtuber.utils.filler")
    fl.pick = lambda: GREETING
    utils = types.ModuleType("src.open_llm_vtuber.utils")
    utils.filler = fl
    pkg = types.ModuleType("src.open_llm_vtuber")
    pkg.websocket_handler = wh
    loguru = types.ModuleType("loguru")
    loguru.logger = types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)
    for name, mod in {"src": types.ModuleType("src"), "src.open_llm_vtuber": pkg, "src.open_llm_vtuber.websocket_handler": wh,
                      "src.open_llm_vtuber.utils": utils, "src.open_llm_vtuber.utils.filler": fl, "loguru": loguru}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    reports = []
    monkeypatch.setattr(call_turn, "finish", lambda turn, interrupted: reports.append((turn.reason, interrupted)))
    assert bridge.install_call_greeting() is True
    wrapped = wh.handle_conversation_trigger

    async def run(data):
        ws, tasks = FakeWS(), {}
        await wrapped(msg_type="ai-speak-signal", data=data, client_uid="c1", websocket=ws, current_conversation_tasks=tasks)
        await tasks["c1"]
        await asyncio.sleep(0)
        return ws.sent

    sent = asyncio.run(run({"type": "ai-speak-signal", "amadeus_call": "lock_end", "answered_at": 1}))
    assert sent[0] == CHAIN and json.loads(sent[1]) == GREETING and sent[2] == REPLY_AUDIO
    assert reports == [("lock_end", False)]
    plain = asyncio.run(run({"type": "ai-speak-signal"}))  # a normal proactive line: untouched
    assert plain == [CHAIN, REPLY_AUDIO] and len(reports) == 1
    assert bridge.install_call_greeting() is False  # idempotent
