"""LOCK1: study lock flow in the core (card trigger, voice yes / no, start / end reports, LLM context)."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import urllib.request

import pytest

from core.actions import ActionAudit
from core.config import REPO_ROOT, GatekeeperConfig, QuietHours, StudyConfig
from core.gatekeeper import Gatekeeper
from core.hub import Hub
from core.lock import CALL_NOTE, CONFIRM_LINE, FAILED_LINE, NO_LOCK_LINE, LockFlow
from core.shortcuts import ShortcutResult
from core.study import StudyMode

OLV_DIR = REPO_ROOT / "integrations" / "olv"
if str(OLV_DIR) not in sys.path:
    sys.path.insert(0, str(OLV_DIR))

import intent  # noqa: E402
import llm_actions  # noqa: E402
import lock_context  # noqa: E402

K = intent._k


class FakeRunner:
    timeout_s = 20.0

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    def run(self, name: str, input_text: str | None = None) -> ShortcutResult:
        self.calls.append((name, input_text))
        return ShortcutResult(name, True, exit_code=0)


def make(tmp_path, log, clock):
    gk = Gatekeeper.from_config(GatekeeperConfig(quiet_hours=QuietHours(enabled=False)), log, clock)
    sent, said = [], []
    audit = ActionAudit(tmp_path / "audit.jsonl")
    runner = FakeRunner()
    study = StudyMode(StudyConfig(), gk, tmp_path / "study.json", runner=runner, audit=audit, clock=clock,
                      broadcast=sent.append, speak=said.append, spawn=lambda fn: fn())  # fmt: skip
    flow = LockFlow(study, audit, clock, "Europe/London", broadcast=sent.append, speak=said.append, spawn=lambda fn: fn())
    return flow, study, gk, runner, sent, said, audit


def present(flow, **kw):
    body = {"helper": True, "propose": True, "phase": "idle", "lock": None}
    body.update(kw)
    return flow.presence(body)


def types(sent):
    return [a.get("type") for a in sent]


class FakeHub:
    def __init__(self):
        self.routes, self.gets = {}, {}

    def on(self, route, fn):
        self.routes[route] = fn

    def on_get(self, route, fn):
        self.gets[route] = fn


# --- trigger ---------------------------------------------------------------------------------


def test_no_app_presence_means_study_as_before(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    hub = FakeHub()
    study.register(hub)
    flow.register(hub)
    code, body = hub.routes["study/enter"]({"source": "speech"})
    assert code == 200 and body["mode"] == "study" and gk.state.focus_mode
    assert "lock_card" not in types(sent) and runner.calls == [("Amadeus Focus", "study")]


def test_helper_unreachable_means_study_as_before(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow, helper=False)
    assert flow.enter_gate({}, "speech") is None


def test_user_request_opens_card_instead_of_study(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    hub = FakeHub()
    study.register(hub)
    flow.register(hub)
    present(flow)
    code, body = hub.routes["study/enter"]({"source": "speech"})
    assert code == 200 and body["lock_card"] is True
    assert study.mode == "off" and not gk.state.focus_mode and runner.calls == []
    assert sent == [{"type": "lock_card", "reason": "user"}]
    assert flow.phase() == "card"
    rec = audit.read()[-1]
    assert rec["type"] == "lock_card" and rec["status"] == "proposed" and rec["source"] == "speech"


def test_stale_presence_falls_back_to_study(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    present(flow)
    clock.advance(16)
    assert flow.enter_gate({}, "speech") is None and not flow.available()


def test_propose_off_blocks_only_kurisu_proposals(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    present(flow, propose=False)
    assert flow.enter_gate({"origin": "kurisu"}, "speech") is None
    assert flow.enter_gate({}, "speech") is not None  # a user request always shows the card


def test_explicit_no_lock_enters_study(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    present(flow)
    assert flow.enter_gate({"lock": False}, "speech") is None


def test_request_while_locked_shows_countdown_not_new_card(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow, phase="locked", lock={"kind": "study", "end": "2026-12-01T14:00:00Z"})
    code, body = flow.enter_gate({}, "speech")
    assert body["lock"] == "running" and sent[-1]["show"] == "locked"


# --- voice ---------------------------------------------------------------------------------


def test_voice_ignored_when_card_not_open(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow)
    assert flow.voice({"answer": "confirm"})["handled"] is False
    assert sent == [] and said == []


def test_voice_confirm_starts_countdown_and_says_end_time(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow)
    flow.enter_gate({}, "speech")
    out = flow.voice({"answer": "confirm"})
    assert out["handled"] and out["ends_at"] == "14:00"  # 12:00 + 5 s + 2 h, London
    assert sent[-1] == {"type": "lock_voice_confirm", "seconds": 5, "ends_at": "14:00"}
    assert said == [CONFIRM_LINE.format(hhmm="14:00")] and "||EN||" in said[0] and "14:00" in said[0]
    assert flow.phase() == "countdown"
    assert flow.voice({"answer": "confirm"})["handled"] is True and len(said) == 1  # no second line
    assert study.mode == "off"  # nothing starts in the core: the app starts the lock after 5 s


def test_voice_cancel_during_countdown(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow)
    flow.enter_gate({}, "speech")
    flow.voice({"answer": "confirm"})
    out = flow.voice({"answer": "cancel"})
    assert out["handled"] and sent[-1] == {"type": "lock_voice_cancel", "during": "countdown"}
    assert said[-1] == NO_LOCK_LINE and flow.phase() == "idle"


def test_voice_unknown_answer(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    present(flow, phase="card")
    assert flow.voice({"answer": "maybe"})["handled"] is False


# --- app reports -----------------------------------------------------------------------------


def test_started_enters_study_without_window_shrink(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow, phase="starting")
    out = flow.started({"kind": "study", "start": "2026-12-01T12:00:05Z", "end": "2026-12-01T14:00:05Z", "via": "ok"})
    assert out["ok"] and out["study"] and study.mode == "study" and gk.state.focus_mode
    assert not any(a.get("type") == "window_self" for a in sent)  # the app shows the small phone instead
    assert sent[-1]["type"] == "lock_started" and flow.phase() == "locked"
    assert runner.calls == [("Amadeus Focus", "study")]
    kinds = [r["type"] for r in audit.read()]
    assert "lock_started" in kinds and "study" in kinds


def test_failed_says_error_and_does_not_enter_study(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow, phase="starting")
    out = flow.failed({"error": "cap_exceeded; rm -rf"})
    assert out["error"] == "cap_exceededrm-rf"
    assert said == [FAILED_LINE.format(code="cap_exceededrm-rf")] and study.mode == "off"
    assert sent[-1] == {"type": "lock_failed", "error": "cap_exceededrm-rf"}


@pytest.mark.parametrize("via", ["timeout", "cancel", "cancel_countdown", "voice", "closed"])
def test_declined_does_nothing(tmp_path, log, clock, via):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow, phase="card")
    out = flow.declined({"via": via, "study": True})
    assert out["study"] is False and study.mode == "off"
    assert audit.read()[0]["type"] == "lock_declined"


def test_unavailable_helper_falls_back_to_study(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow, phase="card")
    out = flow.declined({"via": "unavailable"})
    assert out["study"] and study.mode == "study"
    assert {"type": "window_self", "op": "shrink", "scale": 0.6} in sent  # exactly today's study mode


def test_declined_after_error_without_study(tmp_path, log, clock):
    flow, study, *_ = make(tmp_path, log, clock)
    present(flow, phase="error")
    assert flow.declined({"via": "cancel", "study": False})["study"] is False and study.mode == "off"


def test_ended_exits_study(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    present(flow, phase="starting")
    flow.started({"kind": "study", "end": "2026-12-01T14:00:00Z"})
    out = flow.ended({"kind": "study", "end": "2026-12-01T14:00:00Z"})
    assert out["study_exit"] and study.mode == "off" and not gk.state.focus_mode
    assert sent[-1]["type"] == "lock_ended" and flow.phase() == "idle"
    assert audit.read()[-2]["type"] == "lock_ended" or any(r["type"] == "lock_ended" for r in audit.read())


# --- LLM context -----------------------------------------------------------------------------


def test_context_texts(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    assert flow.context({})["text"] == ""  # no app: nothing about locks
    present(flow)
    assert "opens the study lock card" in flow.context({})["text"] and "14:00" in flow.context({})["text"]
    present(flow, phase="card")
    assert "card is open" in flow.context({})["text"]
    present(flow, phase="locked", lock={"kind": "study", "end": "2026-12-01T13:30:00+00:00"})
    t = flow.context({})["text"]
    assert "until 13:30" in t and "90 min" in t and "never offer to end" in t


def test_call_note_is_used_once_by_a_proactive_turn(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered"})
    assert CALL_NOTE not in flow.context({"proactive": False})["text"]
    assert CALL_NOTE in flow.context({"proactive": True})["text"]
    assert CALL_NOTE not in flow.context({"proactive": True})["text"]
    flow.call({"event": "answered"})
    clock.advance(200)
    assert CALL_NOTE not in flow.context({"proactive": True})["text"]  # too late


def test_hub_routes_end_to_end(tmp_path, log, clock):
    flow, study, *_ = make(tmp_path, log, clock)
    hub = Hub(0).start()
    try:
        study.register(hub)
        flow.register(hub)

        def post(route, body):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(f"{hub.url}/{route}", data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})  # fmt: skip
            with opener.open(req, timeout=3) as r:
                return json.loads(r.read())

        assert post("lock/presence", {"helper": True, "phase": "idle"})["ok"]
        assert post("study/enter", {"source": "speech"})["lock_card"] is True
        assert post("lock/voice", {"answer": "confirm"})["handled"] is True
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{hub.url}/lock/status", timeout=3) as r:
            st = json.loads(r.read())
        assert st["phase"] == "countdown" and st["available"]
    finally:
        hub.stop()


# --- fixed lines: persona rules ----------------------------------------------------------------


@pytest.mark.parametrize("line", [CONFIRM_LINE.format(hhmm="14:00"), NO_LOCK_LINE, FAILED_LINE.format(code="x")])
def test_fixed_lines_follow_persona(line):
    jp, en = line.split(" ||EN|| ")
    assert re.match(r"^\[(neutral|sad)\] ", jp)
    assert re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", jp) and en.isascii()
    for name in ("okabe", "rintaro", "christina", "the user", "the user"):
        assert name not in line.lower()


# --- spoken yes / no ---------------------------------------------------------------------------


@pytest.mark.parametrize("text,want", [
    ("confirm", "confirm"), ("Yes.", "confirm"), ("yes, lock it", "confirm"), ("lock it", "confirm"),
    ("start", "confirm"), ("OK please", "confirm"), ("yeah go ahead", "confirm"),
    ("cancel", "cancel"), ("no", "cancel"), ("not now", "cancel"), ("stop", "cancel"), ("don't lock it", "cancel"),
    ("no thanks I want to keep going", None), ("start studying", None), ("yes no", None), ("what is a lock?", None),
    ("lock it for three hours please now", None), ("", None), ("um", None),
    (K("306f 3044")[0], "confirm"), (K("30ed 30c3 30af 3057 3066")[0], "confirm"),
    (K("786e 8ba4")[0], "confirm"), (K("597d 7684")[0], "confirm"), (K("5f00 59cb 5427")[0], "confirm"),
    (K("53d6 6d88")[0], "cancel"), (K("4e0d 8981")[0], "cancel"), (K("30ad 30e3 30f3 30bb 30eb")[0], "cancel"),
    (K("73b0 5728 4e0d 8981")[0], "cancel"), (K("4eca 306f 3044 3044")[0], "cancel"),
    (K("30ed 30c3 30af 3057 306a 3044 3067")[0], None),  # "don't lock" (JA): unclear here, never a yes
    (K("6211 60f3 5b66 4e60")[0], None),  # "I want to study" (ZH)
])  # fmt: skip
def test_match_lock_reply(text, want):
    assert intent.match_lock_reply(text) == want


def test_send_lock_reply_never_raises():
    def boom(url, body, timeout):
        raise OSError("down")

    assert intent.send_lock_reply("confirm", poster=boom) is False
    assert intent.send_lock_reply("confirm", poster=lambda u, b, t: {"handled": True}) is True


# --- OLV bridge glue -------------------------------------------------------------------------


class _Text:
    def __init__(self, content):
        self.content, self.source = content, "input"


class _Input:
    def __init__(self, text, proactive=False):
        self.texts = [_Text(text)]
        self.metadata = {"proactive_speak": True} if proactive else {}


def _run(agen):
    async def collect():
        return [x async for x in agen]

    return asyncio.run(collect())


def test_bridge_skips_llm_when_card_used_the_answer(monkeypatch):
    calls = []

    async def chat(inp):
        calls.append(inp)
        yield "reply"

    monkeypatch.setattr(lock_context, "offer_reply", lambda text, **kw: True)
    sent = []
    wrapped = llm_actions.wrap_chat(chat, send=sent.append, runner=lambda fn: fn())
    assert _run(wrapped(_Input("yes"))) == [] and calls == [] and sent == []


def test_bridge_runs_llm_when_no_card(monkeypatch):
    async def chat(inp):
        yield "reply"

    monkeypatch.setattr(lock_context, "offer_reply", lambda text, **kw: False)
    wrapped = llm_actions.wrap_chat(chat, send=lambda a: None, runner=lambda fn: fn())
    assert _run(wrapped(_Input("yes"))) == ["reply"]


def test_bridge_never_offers_proactive_or_unclear_turns(monkeypatch):
    offered = []
    monkeypatch.setattr(lock_context, "offer_reply", lambda text, **kw: offered.append(text) or True)

    async def chat(inp):
        yield "reply"

    wrapped = llm_actions.wrap_chat(chat, send=lambda a: None, runner=lambda fn: fn())
    assert _run(wrapped(_Input("yes", proactive=True))) == ["reply"]
    assert _run(wrapped(_Input("tell me about locks"))) == ["reply"]
    assert offered == []


def test_lock_context_cache_and_proactive():
    calls = []
    t = [0.0]

    def post(url, body, timeout):
        calls.append(body)
        return {"text": "BLOCK" + ("+NOTE" if body["proactive"] else "")}

    c = lock_context.LockContext(post=post, now=lambda: t[0])
    assert c.text() == "BLOCK" and c.text() == "BLOCK" and len(calls) == 1  # cached
    assert c.text(proactive=True) == "BLOCK+NOTE" and len(calls) == 2  # never cached
    assert c.text() == "BLOCK" and len(calls) == 2
    t[0] = 10
    c.text()
    assert len(calls) == 3
    assert lock_context.augment_system("SYS", cache=c) == "SYS\n\nBLOCK"


def test_lock_context_failure_is_quiet():
    def post(url, body, timeout):
        raise OSError("down")

    c = lock_context.LockContext(post=post, now=lambda: 0.0)
    assert c.text() == "" and lock_context.augment_system("SYS", cache=c) == "SYS"
