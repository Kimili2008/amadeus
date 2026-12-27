"""NATIVE2: Freefall parity, phase 2: live mode, guide / dry-run / draw, the MCP server, the speculative
pre-check on partial ASR transcripts. Study lock and risky-action invariants across all of them."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from core.clock import FakeClock
from core.config import ScreenConfig, ScreenMcpConfig
from core.screen import ACTING_MODES, MODES, MCPError, ScreenController, ScreenPrefs, ScreenSupervisor
from core.screen_decider import FastDecider
from core.screen_fast import ReplayCache, StepRunner
from core.screen_native2 import GateError, SpeculativeFeed, draw_line, gate_mcp_call, live_spec
from core.voice_bridge import VoiceBridge
from tests.test_native1 import SpyLLM
from tests.test_screen import BLOCKLIST, T0, Audit, FakeLock
from tests.test_screen_saving import Shell, Sup
from tests.test_speedfix import index



class Sup2(Sup):
    """Sup + the NATIVE2 supervisor surface: live, MCP on its own, retarget (mode), draw lines via act."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.live: str | None = None
        self.live_calls: list[str | None] = []
        self.mode = "drive"
        self.target: str | None = None
        self.mcp_up = True
        self.mcp_enabled = True
        self.mcp_host = "127.0.0.1"
        self.mcp_port = 12592
        self.live_error: str | None = None
        self.retargets: list[tuple[str | None, str | None]] = []

    def set_live(self, spec: str | None, wait_s: float = 15.0) -> str | None:
        self.live_calls.append(spec)
        if spec and self.live_error:
            return self.live_error
        self.live = spec
        if spec:
            self.up = True
        return None

    def live_report(self) -> dict[str, Any]:
        return {"reported": "on" if self.live else None, "error": None}

    def retarget(self, target: str | None, wait_s: float = 15.0, *, mode: str | None = None) -> str | None:
        self.retargets.append((target, mode))
        if mode in MODES:
            self.mode = mode
        self.target = target
        return None

    def mcp_running(self) -> bool:
        return self.up and self.mcp_up

    def mcp_endpoint(self) -> str:
        return f"http://{self.mcp_host}:{self.mcp_port}/mcp"

    def start_mcp(self, wait_s: float = 25.0) -> str | None:
        self.up = self.mcp_up = self.mcp_enabled = True
        return None

    def stop_mcp(self) -> None:
        self.mcp_up = self.mcp_enabled = False

    def mcp(self) -> Any:
        if not self.up or not self.mcp_up:
            raise MCPError("not running")
        inner = super().mcp()
        sup = self

        class M:
            def call(self, tool: str, args: dict[str, Any] | None = None, **kw: Any) -> Any:
                if tool in ("freefall_act", "freefall_tasks", "freefall_set_mode", "freefall_point"):
                    sup.calls.append((tool, dict(args or {})))
                    return ["ok"] if tool != "freefall_tasks" else []
                return inner.call(tool, args, **kw)

        return M()


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


class _Hook:
    def shutdown(self) -> None:
        pass

    def server_close(self) -> None:
        pass


def make(blockfile: Path, tmp_path: Path, *, phase: str = "idle", policy: str = "risky", enabled: bool = True,
         front: tuple[str | None, str | None] = (None, None), hook: bool = True,
         **cfg_kw: Any) -> tuple[ScreenController, Audit, list, Sup2]:  # fmt: skip
    cfg = ScreenConfig(confirm_policy=policy, reply_wait_s=0.3, watchdog_s=0.2, blocklist_file=str(blockfile),
                       enabled=enabled, **cfg_kw)  # fmt: skip
    said: list[str] = []
    audit = Audit()
    idx = index()
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ffc").write_text("")
    sup = Sup2()
    ctl = ScreenController(cfg, audit=audit, clock=FakeClock(T0), lock=FakeLock(phase), publish=lambda n, p: None,
                           speak=said.append, prefs=ScreenPrefs(None, policy), supervisor=sup, base_dir=tmp_path,
                           front=lambda: front, front_bundle=lambda: front[0], index=idx,
                           runner=StepRunner(tmp_path / "ffc", idx, sh=Shell()))  # fmt: skip  AMA-63: no replay (A15)
    ctl._say = said.append  # type: ignore[method-assign]
    if hook:
        ctl._hook = _Hook()  # type: ignore[assignment] - the hook server is "up" (no real port in tests)
    return ctl, audit, said, sup


def wait_for(cond: Any, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


# --- A. live mode -------------------------------------------------------------------------------------------


def test_live_lifecycle_with_the_fake_provider(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _, sup = make(blockfile, tmp_path)
    assert ctl.live_status()["on"] is False and "fake" in ctl.live_status()["providers"]
    code, out = ctl.live_post({"action": "start", "provider": "fake"})
    assert code == 200 and out["on"] is True and out["provider"] == "fake" and out["spec"] == "fake:fixture"
    assert sup.live == "fake:fixture" and ctl.live_status()["client"] == "on"
    code, again = ctl.live_start({"provider": "fake"})
    assert code == 200 and again["changed"] is False and sup.live_calls == ["fake:fixture"]
    code, out = ctl.live_post({"action": "stop"})
    assert code == 200 and out["on"] is False and out["changed"] is True and sup.live is None
    assert ("screen_live" in audit.types("ok"))


def test_live_provider_selection(blockfile: Path, tmp_path: Path) -> None:
    providers = ScreenConfig().live.providers
    assert live_spec("gemini", providers, "gemini") == ("gemini", "gemini-live:gemini-4-live")
    assert live_spec(None, providers, "qwen")[0] == "qwen"
    assert live_spec("OpenAI", providers, "gemini")[0] == "openai"
    assert live_spec("fake:fixture", providers, "gemini") == ("fake", "fake:fixture")
    with pytest.raises(ValueError):
        live_spec("evil:model", providers, "gemini")
    ctl, *_ = make(blockfile, tmp_path)
    code, out = ctl.live_start({"provider": "nope"})
    assert code == 400 and "provider must be one of" in out["error"]
    with pytest.raises(ValidationError):
        ScreenConfig(live={"provider": "missing"})


def test_live_refused_by_study_lock_off_switch_busy_and_no_hook(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, said, sup = make(blockfile, tmp_path, phase="locked", front=("com.valvesoftware.steam", None))
    code, out = ctl.live_start({"provider": "fake"})
    assert code == 403 and out["refused"] and sup.live_calls == [] and said
    ctl2, *_ = make(blockfile, tmp_path / "b", phase="locked")
    code, out = ctl2.live_start({"provider": "fake", "text": "watch youtube.com with me"})
    assert code == 403 and "refused" in out
    ctl3, _, _, sup3 = make(blockfile, tmp_path / "c", enabled=False)
    assert ctl3.live_start({"provider": "fake"})[0] == 403 and sup3.live_calls == []
    ctl4, _, _, sup4 = make(blockfile, tmp_path / "d", hook=False)
    assert ctl4.live_start({"provider": "fake"})[0] == 503 and sup4.live_calls == []
    ctl5, _, _, sup5 = make(blockfile, tmp_path / "e", live={"enabled": False})
    assert ctl5.live_start({"provider": "fake"})[0] == 403


def test_live_start_failure_and_kill_switch_end_live(blockfile: Path, tmp_path: Path) -> None:
    ctl, _, _, sup = make(blockfile, tmp_path)
    sup.live_error = "client did not reconnect"
    code, out = ctl.live_start({"provider": "fake"})
    assert code == 503 and ctl.live.on is False
    sup.live_error = None
    assert ctl.live_start({"provider": "fake"})[0] == 200
    ctl.stop(reason="user")
    assert ctl.live.on is False and sup.live is None  # a later sidecar start must not bring live back
    ctl.live_start({"provider": "fake"})
    ctl.shutdown()
    assert ctl.live.on is False


def test_supervisor_client_argv_for_live_guide_and_dry_run(tmp_path: Path) -> None:
    sup = ScreenSupervisor(tmp_path, brain_port=12591, mcp_port=12592, hook_url="http://127.0.0.1:12593/hook",
                           hook_token="t", provider="p", decider="d", task_timeout_s=30, log_dir=tmp_path)  # fmt: skip
    sup.mode, sup.overlay = "background", True
    argv = sup._client_argv(None)
    assert "--live" not in argv and "--overlay" not in argv and "--drive-consent" not in argv
    sup.live = "fake:fixture"
    argv = sup._client_argv(None)
    assert argv[argv.index("--live-provider") + 1] == "fake:fixture" and "--overlay" in argv and "--speak" not in argv
    sup.live, sup.mode = None, "guide"
    argv = sup._client_argv(None)
    assert argv[argv.index("--mode") + 1] == "guide" and "--overlay" in argv and "--drive-consent" not in argv
    sup.mode = "dry-run"
    argv = sup._client_argv(None)
    assert argv[argv.index("--mode") + 1] == "dry-run" and "--overlay" not in argv
    assert sup.set_live(None) is None  # not running: nothing to stop


# --- B. guide / dry-run / draw ---------------------------------------------------------------------------------


def test_engine_switches_across_all_four_modes(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _, sup = make(blockfile, tmp_path)
    assert set(ctl.get_engine()["modes"]) == {"drive", "background", "dry-run", "guide"}
    for mode in ("guide", "dry-run", "background", "drive"):
        code, out = ctl.set_engine({"mode": mode})
        assert code == 200 and out["mode"] == mode and out["acting"] is (mode in ACTING_MODES)
        assert sup.mode == mode  # not running: the next start uses it
    sup.up = True
    ctl.set_engine({"mode": "guide"})
    assert wait_for(lambda: sup.retargets and sup.retargets[-1] == (None, "guide"))
    assert ctl.set_engine({"mode": "fly"})[0] == 400


def test_dry_run_and_guide_never_take_the_free_path(blockfile: Path, tmp_path: Path) -> None:
    for mode in ("dry-run", "guide"):
        ctl, audit, _, sup = make(blockfile, tmp_path / mode)
        ctl.set_engine({"mode": mode})
        out = ctl.run_task("open Safari")
        assert out.get("via") != "free"
        assert any(t == "freefall_run_task" and a["mode"] == mode for t, a in sup.calls)
        assert ctl.runner.sh.calls == []  # no `open` / system command ran
        ctl.stop(reason="test", quiet=True)


def test_draw_lines_for_every_kind() -> None:
    assert draw_line({"kind": "point", "x": 10, "y": 20, "label": 'Click "here"'}) == "point 10 20 \"Click 'here'\""
    assert draw_line({"kind": "circle", "x": 5, "y": 6, "r": 30}) == "circle 5 6 30"
    assert draw_line({"kind": "arrow", "x1": 1, "y1": 2, "x2": 3, "y2": 4, "color": "red"}) == "arrow 1 2 3 4 color=red"
    assert draw_line({"kind": "highlight", "x": 1, "y": 2, "w": 30, "h": 40, "keep": True}) == "highlight 1 2 30 40 keep"
    assert draw_line({"kind": "highlight", "target": "#12", "label": "Apply"}) == 'highlight #12 "Apply"'
    assert draw_line({"kind": "clear"}) == "clear"
    for bad in ({"kind": "click", "x": 1, "y": 1}, {"kind": "point", "x": -1, "y": 2}, {"kind": "point", "x": 1},
                {"kind": "highlight", "x": 1, "y": 1, "w": 0, "h": 3}, {"kind": "circle", "target": "Apply"},
                {"kind": "arrow", "x1": 1, "y1": 1, "x2": 1, "y2": True}, {"kind": "point", "x": 1, "y": 1, "color": "red;rm"}):  # fmt: skip
        with pytest.raises(GateError):
            draw_line(bad)


def test_draw_route_forwards_to_freefall_act(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _, sup = make(blockfile, tmp_path)
    for body in ({"kind": "point", "x": 100, "y": 200}, {"kind": "circle", "x": 1, "y": 1, "r": 9},
                 {"kind": "arrow", "x1": 0, "y1": 0, "x2": 9, "y2": 9}, {"kind": "highlight", "target": "#3"},
                 {"kind": "clear"}):  # fmt: skip
        code, out = ctl.draw(body)
        assert code == 200 and out["sent"] is True, out
    acts = [a["lines"][0] for t, a in sup.calls if t == "freefall_act"]
    assert acts == ["point 100 200", "circle 1 1 9", "arrow 0 0 9 9", "highlight #3", "clear"]
    code, out = ctl.draw({"kind": "point", "x": 1, "y": 2, "dry": True})
    assert code == 200 and out["sent"] is False and len(acts) == 5
    assert ctl.draw({"kind": "nope"})[0] == 400


def test_draw_is_refused_by_the_study_lock(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _, sup = make(blockfile, tmp_path, phase="locked", front=(None, "https://www.youtube.com/watch"))
    code, out = ctl.draw({"kind": "circle", "x": 1, "y": 1})
    assert code == 403 and out["refused"] and not any(t == "freefall_act" for t, _ in sup.calls)
    ctl2, _, _, sup2 = make(blockfile, tmp_path / "b", phase="locked")
    code, out = ctl2.draw({"kind": "point", "x": 1, "y": 1, "label": "open chess.com here"})
    assert code == 403
    assert ctl2.draw({"kind": "clear"})[0] == 200  # clearing a drawing is always allowed
    ctl3, *_ = make(blockfile, tmp_path / "c", enabled=False)
    assert ctl3.draw({"kind": "clear"})[0] == 403


# --- C. MCP -------------------------------------------------------------------------------------------------


def test_mcp_config_is_loopback_only() -> None:
    assert ScreenConfig().mcp.host == "127.0.0.1" and ScreenConfig().mcp.enabled is True
    for host in ("0.0.0.0", "192.168.1.2", "::"):
        with pytest.raises(ValidationError):
            ScreenMcpConfig(host=host)


def test_mcp_status_start_stop(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _, sup = make(blockfile, tmp_path)
    st = ctl.mcp_status()
    assert st["host"] == "127.0.0.1" and st["endpoint"].startswith("http://127.0.0.1:") and st["loopback_only"]
    assert "token" not in str({k: v for k, v in st.items() if k != "auth"}).lower()
    code, out = ctl.mcp_post({"action": "start"})
    assert code == 200 and out["running"] is True
    code, out = ctl.mcp_post({"action": "stop"})
    assert code == 200 and out["running"] is False and out["enabled"] is False
    code, out = ctl.mcp_call("freefall_tasks", {})
    assert code == 503
    ctl.mcp_post({"action": "start"})
    code, out = ctl.mcp_call("freefall_tasks", {})
    assert code == 200 and out["result"] == []
    assert ctl.mcp_post({"action": "explode"})[0] == 400


def test_real_supervisor_refuses_a_non_loopback_mcp(tmp_path: Path) -> None:
    sup = ScreenSupervisor(tmp_path, brain_port=12591, mcp_port=12592, hook_url="http://127.0.0.1:12593/hook",
                           hook_token="t", provider="p", decider="d", task_timeout_s=30, log_dir=tmp_path)  # fmt: skip
    assert sup.mcp_host == "127.0.0.1" and sup.mcp_endpoint() == "http://127.0.0.1:12592/mcp"
    sup.mcp_host = "0.0.0.0"
    assert sup._spawn_mcp_locked(0.1) == "mcp must bind 127.0.0.1" and not sup.mcp_running()


def test_mcp_calls_hit_the_study_lock(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, said, sup = make(blockfile, tmp_path, phase="locked")
    code, out = ctl.mcp_call("freefall_run_task", {"text": "open youtube.com and play music"})
    assert code == 403 and out["refused"].startswith("lock:")
    code, out = ctl.mcp_call("freefall_act", {"lines": ['open "https://chess.com"']})
    assert code == 403
    code, out = ctl.mcp_call("freefall_point", {"instruction": "Click the Steam store link on store.steampowered.com"})
    assert code == 403
    assert not any(t in ("freefall_run_task", "freefall_act", "freefall_point") for t, _ in sup.calls)
    code, out = ctl.mcp_call("freefall_run_task", {"text": "open Notes"})
    assert code == 200


def test_mcp_risky_calls_always_need_the_card(blockfile: Path, tmp_path: Path) -> None:
    for policy in ("off", "risky", "every"):
        ctl, audit, _, sup = make(blockfile, tmp_path / policy, policy=policy)
        asked: list[dict] = []
        ctl.confirm_fn = lambda card: (asked.append(card), "deny")[1]
        code, out = ctl.mcp_call("freefall_run_task", {"text": "send the email to Bob"})
        assert code == 403 and "not confirmed" in out["refused"] and asked, policy
        code, out = ctl.mcp_call("freefall_act", {"lines": ["click 10 10", 'type "delete my account"']})
        assert code == 403
        ctl.confirm_fn = lambda card: "confirm"
        assert ctl.mcp_call("freefall_run_task", {"text": "send the email to Bob"})[0] == 200
    ctl, *_ = make(blockfile, tmp_path / "none")
    ctl.confirm_fn = None  # no card wired: a risky call is denied, never run
    assert ctl.mcp_call("freefall_run_task", {"text": "pay the invoice"})[0] == 403


def test_mcp_gate_rejects_drive_and_pointer_lane_lines() -> None:
    def ok(*_a: Any) -> None:
        return None

    kw = dict(check_task=ok, check_line=ok, is_risky=lambda _t: False, confirm=lambda *_: True)
    with pytest.raises(GateError):
        gate_mcp_call("freefall_set_mode", {"mode": "drive"}, **kw)
    with pytest.raises(GateError):
        gate_mcp_call("freefall_run_task", {"text": "x", "mode": "drive"}, **kw)
    with pytest.raises(GateError):
        gate_mcp_call("freefall_act", {"lines": ['point "the Apply button"']}, **kw)
    with pytest.raises(GateError):
        gate_mcp_call("freefall_shell", {}, **kw)
    assert gate_mcp_call("freefall_set_mode", {"mode": "guide"}, **kw) == {"mode": "guide"}


# --- D. speculative pre-check on partial transcripts ---------------------------------------------------------


def _ctl_with_decider(blockfile: Path, tmp_path: Path, llm: SpyLLM, **kw: Any) -> ScreenController:
    fd = {"debounce_ms": 60, **kw.pop("fast_decider", {})}
    ctl, *_ = make(blockfile, tmp_path, fast_decider=fd, **kw)
    ctl.decider = FastDecider(llm, timeout_s=1.5)
    return ctl


def test_partials_are_debounced_and_the_final_reuses_the_warm_hit(blockfile: Path, tmp_path: Path) -> None:
    llm = SpyLLM(delay=0.15)
    ctl = _ctl_with_decider(blockfile, tmp_path, llm)
    feed = ctl.speculative_feed()
    for part in ("look", "look up the", "look up the weather", "look up the weather in London"):
        feed.feed(part, False)
        time.sleep(0.01)
    assert wait_for(lambda: len(llm.calls) == 1)
    assert llm.calls[0][-1].content == "look up the weather in London"  # only the newest partial
    time.sleep(0.25)  # the warm result is in
    feed.feed("look up the weather in London", True)
    d = ctl.route("look up the weather in London")
    assert d.source == "speculative" and d.route == "screen" and d.latency_ms < 20 and len(llm.calls) == 1


def test_final_words_flush_a_pending_partial(blockfile: Path, tmp_path: Path) -> None:
    llm = SpyLLM(delay=0.05)
    ctl = _ctl_with_decider(blockfile, tmp_path, llm)
    ctl.speculative_feed().debounce_s = 5.0  # the timer would not fire in time
    ctl.speculative_feed().feed("look up the Outlook rules", False)
    ctl.speculative_feed().feed("look up the Outlook rules", True)
    assert wait_for(lambda: len(llm.calls) == 1)
    d = ctl.route("look up the Outlook rules")
    assert d.source == "speculative" and len(llm.calls) == 1


def test_feed_is_non_blocking_and_safe_when_idle_or_disabled(blockfile: Path, tmp_path: Path) -> None:
    llm = SpyLLM(delay=1.0)
    ctl = _ctl_with_decider(blockfile, tmp_path, llm)
    t0 = time.monotonic()
    for i in range(20):
        ctl.speculative_feed().feed(f"look up thing number {i}", False)
    assert time.monotonic() - t0 < 0.1  # the relay route never waits on the model
    ctl.speculative_feed().cancel()
    off = _ctl_with_decider(blockfile, tmp_path / "off", SpyLLM(), enabled=False)
    off.speculative_feed().feed("look up the weather", False)
    off.speculative_feed().feed("look up the weather", True)
    off.precheck("look up the weather")
    time.sleep(0.15)
    assert off.decider.client.calls == [] and off.speculative_enabled() is False
    spec_off = _ctl_with_decider(blockfile, tmp_path / "so", SpyLLM(), fast_decider={"speculative": False})
    spec_off.speculative_feed().feed("look up the weather", True)
    time.sleep(0.1)
    assert spec_off.decider.client.calls == []
    none, *_ = make(blockfile, tmp_path / "none")  # no Decider at all
    none.speculative_feed().feed("look up the weather", False)
    none.speculative_feed().feed(None, True)  # type: ignore[arg-type]
    idle = _ctl_with_decider(blockfile, tmp_path / "idle", SpyLLM())
    idle.speculative_feed()  # voice idle: no partials, no model calls
    time.sleep(0.1)
    assert idle.decider.client.calls == []


def test_feed_swallows_precheck_errors() -> None:
    def boom(_t: str) -> None:
        raise RuntimeError("x")

    logs: list[str] = []
    feed = SpeculativeFeed(boom, debounce_ms=0, log=logs.append)
    feed.feed("hello there", False)
    assert wait_for(lambda: logs)


def test_voice_relay_partials_reach_the_feed(blockfile: Path, tmp_path: Path) -> None:
    from core.cli import wire_speculative
    from core.voice.service import VoiceService

    llm = SpyLLM()
    ctl = _ctl_with_decider(blockfile, tmp_path, llm)
    bridge = VoiceBridge(publish=lambda n, p: None)
    svc = VoiceService(asr=None, tts=None, publish=lambda n, p: None, relay_asr=bridge.asr, streamer=object())
    feed = wire_speculative(ctl, bridge, svc)
    assert feed is ctl.speculative_feed() and svc.on_transcript == feed.feed
    assert bridge.asr({"text": "look up the weather", "final": False}) == (200, {"ok": True})
    assert wait_for(lambda: len(llm.calls) == 1)
    code, out = svc.recognize({"text": "search for London news", "final": False})  # core voice: relay ignored
    assert code == 200 and out["ignored"] and wait_for(lambda: len(llm.calls) == 2)
    assert wire_speculative(None, bridge, svc) is None
