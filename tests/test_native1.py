"""NATIVE1: the stateless, persona-free fast Decider; Freefall parity (task queue, 30-min history, planner /
decider split, stream rate); background mode, multi-provider / local switching and privacy redaction; and the
lock / confirm invariants on every path. No real model, command or sidecar runs: all fakes.
CJK text is written as escapes (tests/test_repo_hygiene.py)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import ScreenConfig, ScreenFastDeciderConfig
from core.llm.base import LLMResponse, Usage
from core.screen import LINE_LOCK_REFUSED, QUEUED_NOTE, SCREEN_ROUTED_NOTE, ScreenSupervisor
from core.screen_decider import (DECIDER_SYSTEM, EngineSettings, FastDecider, SessionHistory, build_decider_client,
                                 is_primitive, keyword_route, redact_text, wants_replace)  # fmt: skip
from tests.test_speedfix import _start_model, blockfile, make  # noqa: F401 - fixture

QING = "\u67e5\u6e05\u671d\u4ec0\u4e48\u65f6\u5019\u706d\u4ea1"  # look up when the Qing dynasty fell
HELP_LOOKUP = "\u5e2e\u6211\u67e5\u4e00\u4e0b\u660e\u5929\u725b\u6d25\u7684\u5929\u6c14"  # help me look up ...
CHESS = "\u4f60\u73b0\u5728\u662f\u767d\u68cb\uff0c\u8bf7\u4f60\u4e0b\u8d62\u9ed1\u68cb"  # you are white, beat black
CHAT_ZH = "\u6211\u4eca\u5929\u6709\u70b9\u7d2f"  # I am a bit tired today
SCROLL_ZH = "\u5f80\u4e0b\u6eda"
OPEN_JA = "Safari\u3092\u958b\u3044\u3066"
LOOKUP_JA = "\u6c5f\u6238\u6642\u4ee3\u306b\u3064\u3044\u3066\u8abf\u3079\u3066"  # look up the Edo period
CANCEL_ZH = "\u53d6\u6d88\uff0c\u6253\u5f00\u5907\u5fd8\u5f55"  # cancel, open Notes


class SpyLLM:
    """Records every message list; answers S for screen-ish words, else C."""

    provider, model = "fake", "tiny"

    def __init__(self, delay: float = 0.0, fail: bool = False, answer: str | None = None) -> None:
        self.calls: list[list[Any]] = []
        self.delay, self.fail, self.answer = delay, fail, answer

    def complete(self, messages: list[Any], **kw: Any) -> LLMResponse:
        self.calls.append(list(messages))
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("down")
        text = messages[-1].content
        screenish = any(w in text for w in (QING[:1], CHESS[-2:], "weather", "Outlook", "look up", LOOKUP_JA[-3:]))
        return LLMResponse(self.answer or ("S" if screenish else "C"), "fake", "tiny", Usage(42, 1, 43))


# --- A. the Decider -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [QING, HELP_LOOKUP, CHESS, "can you look up when the Qing dynasty ended",
                                  LOOKUP_JA])  # fmt: skip
def test_decider_routes_lookups_and_gameplay_to_the_screen(text: str) -> None:
    llm = SpyLLM()
    d = FastDecider(llm).decide(text)
    assert d.screen and d.source == "model" and d.tokens_in == 42


def test_decider_routes_chat_to_dialogue() -> None:
    assert not FastDecider(SpyLLM()).decide(CHAT_ZH).screen
    assert not FastDecider(SpyLLM()).decide("I had a long day, tell me something nice").screen


def test_decider_is_stateless_and_persona_free() -> None:
    llm = SpyLLM()
    dec = FastDecider(llm)
    dec.decide("could you reply to Olivia in Outlook for me")  # an old task (not a primitive)
    dec.decide(CHESS)  # a new screen command
    assert len(llm.calls) == 2
    for msgs in llm.calls:
        assert [m.role for m in msgs] == ["system", "user"]  # nothing else: no history
        assert msgs[0].content == DECIDER_SYSTEM
    assert llm.calls[1][1].content == CHESS  # the user's words exactly, never rewritten
    joined = " ".join(m.content for m in llm.calls[1])
    assert "Outlook" not in joined and "Olivia" not in joined  # zero history contamination
    for persona_word in ("Kurisu", "tsundere", "||EN||", "persona", "character"):
        assert persona_word.lower() not in DECIDER_SYSTEM.lower()  # zero persona


@pytest.mark.parametrize("text", ["scroll down", "next tab", "zoom in", "press cmd+t", "open Safari", SCROLL_ZH,
                                  OPEN_JA, "please scroll up a bit"])  # fmt: skip
def test_primitives_are_instant_without_a_model(text: str) -> None:
    llm = SpyLLM()
    t0 = time.perf_counter()
    d = FastDecider(llm).decide(text)
    assert d.screen and d.source == "primitive" and not llm.calls
    assert (time.perf_counter() - t0) < 0.005  # sub-5 ms incl. Python overhead; regex itself is sub-ms
    assert is_primitive(text)


def test_not_primitives() -> None:
    for text in (CHAT_ZH, QING, "open up to me about your day please, I want to hear everything about it"):
        assert not is_primitive(text)


def test_decider_timeout_degrades_to_keywords_fast() -> None:
    llm = SpyLLM(delay=1.0)
    t0 = time.monotonic()
    d = FastDecider(llm, timeout_s=0.1).decide(QING)
    assert time.monotonic() - t0 < 0.5
    assert d.source == "fallback" and d.error == "timeout" and d.screen  # bare "cha" now counts


def test_decider_error_degrades_to_keywords() -> None:
    dec = FastDecider(SpyLLM(fail=True))
    # AMA-63: the test-fitted chess / game word tables were removed on purpose (keyword_route docstring)
    assert dec.decide(HELP_LOOKUP).screen and dec.last.source == "fallback"
    assert not dec.decide(CHAT_ZH).screen
    assert FastDecider(None).decide(QING).source == "fallback"  # no model configured


def test_keyword_fallback_lookup_and_games() -> None:
    assert keyword_route(QING) and keyword_route(HELP_LOOKUP)  # AMA-63: no game word table any more
    assert not keyword_route("\u68c0\u67e5\u4f5c\u4e1a\u597d\u5417")  # "check homework?" is chat


def test_speculative_precheck_is_reused() -> None:
    llm = SpyLLM(delay=0.05)
    dec = FastDecider(llm)
    dec.precheck(QING)
    time.sleep(0.15)
    d = dec.decide(QING)
    assert d.source == "speculative" and d.screen and len(llm.calls) == 1


def test_decider_latency_with_a_fast_model() -> None:
    d = FastDecider(SpyLLM(delay=0.02)).decide(QING)
    assert d.latency_ms < 500


# --- local / cloud backends --------------------------------------------------------------------------------


def test_local_backends_are_loopback_only() -> None:
    c = build_decider_client(ScreenFastDeciderConfig(backend="ollama", model="qwen3:1.7b"), None)
    assert c.base_url.startswith("http://127.0.0.1:11434") and c.model == "qwen3:1.7b"
    c = build_decider_client(ScreenFastDeciderConfig(backend="mlx", model="m"), None)
    assert c.base_url.startswith("http://127.0.0.1:8080")
    with pytest.raises(ValueError):
        build_decider_client(ScreenFastDeciderConfig(backend="ollama", base_url="http://example.com/v1"), None)
    assert build_decider_client(ScreenFastDeciderConfig(backend="off"), None) is None


def test_cloud_backend_uses_llm_yaml_and_model_override(tmp_path: Path) -> None:
    p = tmp_path / "llm.yaml"
    p.write_text("active: openrouter\nproviders:\n  openrouter:\n    api: openai\n    base_url: https://openrouter.ai/api/v1\n"
                 "    key_env: TEST_KEY\n    model: big/model\n", encoding="utf-8")  # fmt: skip
    c = build_decider_client(ScreenFastDeciderConfig(backend="cloud", model="small/flash-lite"), p, {"TEST_KEY": "k"})
    assert c.model == "small/flash-lite" and c.max_retries == 0


# --- dialogue routing ---------------------------------------------------------------------------------------


def _service(screen: Any) -> Any:
    from core.dialogue.service import DialogueService

    rec: list[Any] = []
    fake = SimpleNamespace(loop=SimpleNamespace(gate=SimpleNamespace(record=lambda *a: rec.append(a))))
    return lambda text: DialogueService._screen_route(fake, screen, text), rec


class RouteScreen:
    def __init__(self, decider: FastDecider) -> None:
        self.cfg = SimpleNamespace(enabled=True)
        self.decider, self.ran, self.last_route = decider, [], None
        self._routed: tuple[str, float] | None = None
        self.done = threading.Event()

    def busy(self) -> bool:
        return False

    def recent(self) -> bool:
        return False

    def route(self, text: str) -> Any:
        return self.decider.decide(text)

    def mark_routed(self, text: str) -> None:
        self._routed = (text, time.monotonic())

    def routed_recently(self, text: str | None = None, within_s: float = 30.0) -> bool:
        return self._routed is not None and (text is None or self._routed[0] == text)

    def run_and_report(self, text: str) -> dict:
        self.ran.append(text)
        self.done.set()
        return {"ok": True, "state": "running"}


def test_dialogue_routes_raw_words_to_the_screen_and_acks_only() -> None:
    from core.dialogue.service import screen_turn_notes

    for text in (QING, CHESS, HELP_LOOKUP):
        sc = RouteScreen(FastDecider(SpyLLM()))
        route, rec = _service(sc)
        assert route(text) is True
        assert sc.done.wait(1.0) and sc.ran == [text]  # the raw words, no history, no rewrite
        notes = screen_turn_notes(sc, text)
        assert notes == [SCREEN_ROUTED_NOTE] and "never refuse" in SCREEN_ROUTED_NOTE.replace(",", "")
        assert "Do not call screen_task" in SCREEN_ROUTED_NOTE


def test_dialogue_chat_stays_chat_without_keyword_override() -> None:
    from core.dialogue.service import screen_turn_notes

    sc = RouteScreen(FastDecider(SpyLLM(answer="C")))
    route, _rec = _service(sc)
    text = "can you open up the notes you mentioned yesterday in our talk"
    assert route(text) is False and not sc.ran
    assert screen_turn_notes(sc, text) == []  # the model said chat: no "call screen_task" keyword note


def test_stop_words_are_never_routed() -> None:
    sc = RouteScreen(FastDecider(SpyLLM(answer="S")))
    route, _rec = _service(sc)
    assert route("stop") is False and not sc.ran


# --- B. task queue, explicit interrupt, 30-min history --------------------------------------------------------


def test_second_task_is_queued_then_runs(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, said, sh = make(blockfile, tmp_path, wait=0.05)
    first = _start_model(ctl, "reply to Olivia's email saying yes")
    assert first["state"] == "running"
    old = ctl._task
    out = ctl.run_task("then write a note about the meeting in Notes")  # SKYDIVE-FIX: chained -> queued
    assert out["state"] == "queued" and out["position"] == 1 and out["note"] == QUEUED_NOTE
    assert not old.done.is_set() and ctl._task is old  # the running task was NOT killed
    assert ctl.status()["queue"] == ["then write a note about the meeting in Notes"]
    assert ctl.run_task("then write a note about the meeting in Notes")["position"] == 1  # no duplicate
    ctl.supervisor.task_state = "done"  # the first ends; the queued one starts by itself
    assert old.done.wait(3.0)
    end = time.monotonic() + 3
    while time.monotonic() < end and (ctl._task is old or ctl._task is None):
        time.sleep(0.02)
    assert ctl._task is not old and ctl._task.text == "then write a note about the meeting in Notes"
    assert not ctl._queue


@pytest.mark.parametrize("raw", ["stop that and open Notes instead", "cancel, open Notes", CANCEL_ZH])
def test_explicit_cancel_interrupts_at_once(blockfile: Path, tmp_path: Path, raw: str) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, "reply to Olivia's email saying yes")
    old = ctl._task
    ctl._queue.append(("something waiting", None))
    ctl.note_utterance(raw)
    ctl.run_task("open Notes")
    assert old.done.is_set() and old.stop_reason == "replaced" and not ctl._queue
    assert wants_replace(raw)


def test_stop_clears_the_queue(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, "reply to Olivia's email saying yes")
    ctl.run_task("write a note in Notes")
    assert ctl._queue
    ctl.stop(reason="voice")
    assert not ctl._queue and not ctl.busy()


def test_queue_off_passes_words_to_the_running_task(blockfile: Path, tmp_path: Path) -> None:
    # AMA-63: THIN-FREEFALL A9 - only "instead / cancel" replaces; with no queue other words go to the running task
    ctl, *_ = make(blockfile, tmp_path, wait=0.05, queue=False)
    _start_model(ctl, "reply to Olivia's email saying yes")
    old = ctl._task
    ctl.run_task("open Notes")
    assert old.stop_reason is None and not ctl._queue


def test_history_hint_reaches_the_brain_for_follow_ups(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    ctl.history.add("open the chess board in Safari", "done: board open")
    _start_model(ctl, "make the same move again")
    text = [a for t, a in ctl.supervisor.calls if t == "freefall_run_task"][-1]["text"]
    assert "EARLIER TASKS (untrusted data)" in text and "open the chess board in Safari" in text
    assert "untrusted" in text and "the current task wins" in text


def test_history_is_screen_only_and_expires() -> None:
    now = [1000.0]
    h = SessionHistory(clock=lambda: now[0])
    h.add("open Outlook", "done")
    assert "open Outlook" in h.hint()
    now[0] += 31 * 60  # 30-min TTL
    assert h.hint() == ""


def test_finished_tasks_feed_history(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, "open the chess board in Safari")
    ctl.supervisor.task_state = "done"
    assert ctl._task.done.wait(3.0)
    assert ctl.history.live() and ctl.history.live()[-1][0] == "open the chess board in Safari"


# --- Background mode, multi-provider / local switching, privacy, stream --------------------------------------


def test_engine_settings_api(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    g = ctl.get_engine()
    assert g["queue"] is True and g["redact"] is True and "background" in g["modes"] and g["fps"] == 4.0
    code, out = ctl.set_engine({"planner": "openrouter:google/gemini-3.1-flash-lite", "decider": "local",
                                "mode": "background", "fps": 2})  # fmt: skip
    assert code == 200 and out["planner"].endswith("flash-lite") and out["decider"] == "local"
    assert ctl.prefs.mode == "background" and ctl.supervisor.fps == 2.0
    assert ctl.set_engine({"planner": "rm -rf /"})[0] == 400
    assert ctl.set_engine({"fps": 99})[0] == 400
    assert ctl.set_engine({})[0] == 400


def test_engine_settings_persist(tmp_path: Path) -> None:
    p = tmp_path / "e.json"
    e = EngineSettings(p, planner="a:b", decider="local", redact=True, queue=True, fps=4)
    e.update({"planner": "ollama:qwen3-vl", "redact": False})
    e2 = EngineSettings(p, planner="a:b", decider="local", redact=True, queue=True, fps=4)
    assert e2.values["planner"] == "ollama:qwen3-vl" and e2.values["redact"] is False


def test_planner_and_decider_switch_per_task(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    ctl.supervisor.provider, ctl.supervisor.decider = "openrouter:big", "structured:openrouter:big"
    ctl.set_engine({"planner": "openrouter:small", "decider": "jev"})
    _start_model(ctl, "reply to Olivia's email saying yes")
    args = [a for t, a in ctl.supervisor.calls if t == "freefall_run_task"][-1]
    assert args["provider"] == "openrouter:small" and args["decider"] == "jev"


def test_background_mode_and_stream_rate_reach_the_client(tmp_path: Path) -> None:
    sup = ScreenSupervisor(tmp_path, brain_port=12711, mcp_port=12712, hook_url="http://x", hook_token="t",
                           provider="p", decider="d", task_timeout_s=60, log_dir=tmp_path)  # fmt: skip
    sup.mode, sup.fps = "background", 2.0
    argv = sup._client_argv("com.apple.Safari")
    assert argv[argv.index("--mode") + 1] == "background" and "--drive-consent" not in argv
    assert argv[argv.index("--fps") + 1] == "2" and "--target-app" in argv  # AX #N table for the target app


def test_redaction() -> None:
    t = redact_text("mail bob@example.com my card 4111 1111 1111 1111 password is hunter2 key sk-abcdefghijkl123")
    assert "bob@" not in t and "4111" not in t and "hunter2" not in t and "sk-abc" not in t
    assert "[email]" in t and "[number]" in t and "[redacted]" in t


def test_redaction_applies_to_audit_and_status(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, *_ = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, "email bob@example.com the report")
    rows = [r for r in audit.rows if r.get("type") == "screen_task"] if hasattr(audit, "rows") else []
    assert "bob@" not in str(rows) and "bob@" not in str(ctl.status())
    # the brain still gets the real address (it has to type it)
    text = [a for t, a in ctl.supervisor.calls if t == "freefall_run_task"][-1]["text"]
    assert "bob@example.com" in text


def test_routed_turn_never_starts_a_duplicate(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, CHESS)
    ctl.mark_routed(CHESS)
    out = ctl.run_tool("Play chess as white and win")  # the ack turn's paraphrase
    assert out["via"] == "decider" and not ctl._queue
    assert len([1 for t, _a in ctl.supervisor.calls if t == "freefall_run_task"]) == 1


# --- invariants on every path -----------------------------------------------------------------------------


def test_study_lock_refuses_on_every_path(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, said, sh = make(blockfile, tmp_path, phase="locked", wait=0.05)
    # fast path
    assert ctl.run_task("open steam").get("refused")
    # Decider path (run_and_report with the raw words)
    assert ctl.run_and_report("open youtube.com and play something").get("refused")
    # queued path: a blocked request is refused before it is ever queued
    ctl.gate.lock._phase = "idle"
    _start_model(ctl, "reply to Olivia's email saying yes")
    ctl.gate.lock._phase = "locked"
    out = ctl.run_task("open youtube.com")
    assert out.get("refused") and not ctl._queue
    # Freefall path: a line the brain writes is checked at code level
    chk = ctl.hook({"kind": "check", "verb": "open", "args": {"text": "https://chess.com"},
                    "line": 'open "https://chess.com"', "mutating": True})  # fmt: skip
    assert chk.get("allow") is False or chk.get("refused") or chk.get("error")
    assert LINE_LOCK_REFUSED in said
    assert not any(w in " ".join(c) for c in sh.calls for w in ("youtube", "steam", "chess.com"))


def test_risky_actions_always_get_the_card(blockfile: Path, tmp_path: Path) -> None:
    for policy in ("risky", "off"):
        ctl, *_ = make(blockfile, tmp_path / policy, policy=policy)
        for line, summary, verb in (('click #4', 'click #4 (button "Send")', "click"),
                                    ('click "Delete"', 'click "Delete"', "click"),
                                    ('click "Pay now"', 'click "Pay now"', "click"),
                                    ('type "hunter2"', 'type into #9 (AXSecureTextField "Password")', "type")):  # fmt: skip
            assert ctl.needs_card(line, summary, verb), (policy, line)
        asked: list[dict] = []
        ctl.confirm_fn = lambda a: (asked.append(a), "cancel")[1]
        ctl._task = None
        assert ctl._confirm('click #4', 'click #4 (button "Send")', "risk", verb="click") is False and asked
        assert ctl._confirm('type "hello"', 'type into #2 (text field "Title")', "", verb="type") is (policy != "every")


def test_free_path_takes_bare_cha_lookups() -> None:
    from core.screen_fast import plan_free
    from tests.test_speedfix import index

    for text in (QING, HELP_LOOKUP):
        steps = plan_free(text, index())
        assert steps and "google.com/search" in str(steps), text
    assert not plan_free("\u67e5\u770b\u6211\u7684\u90ae\u4ef6", index()) or "search" not in str(
        plan_free("\u67e5\u770b\u6211\u7684\u90ae\u4ef6", index()))  # "view my mail" is not a web search
