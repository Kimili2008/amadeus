"""SCREEN token saving (core/screen_fast.py + core/screen.py): free path, app index, replay cache, usage cap,
step cap, model escalation, AX-first env; the lock and the confirm policy still hold on the no-model paths.
Nothing here runs a real command: the step runner's shell is a fake."""

from __future__ import annotations

import plistlib
import time
from pathlib import Path
from typing import Any

import pytest

from core.clock import FakeClock
from core.config import ScreenConfig
from core.screen import (LINE_LOCK_REFUSED, LINE_TOKEN_CAP, MCPError, ScreenController,
                         ScreenPrefs, ScreenSupervisor)  # fmt: skip
from core.screen_fast import (AppIndex, AppInfo, ReplayCache, StepRunner, UsageMeter, intent_key, normalize,
                              parse_keys, plan_free, read_app, replay_safe)  # fmt: skip
from tests.test_screen import BLOCKLIST, T0, Audit, FakeLock, FakeMCP, FakeSupervisor, states

NOTES_ZH = "\u5907\u5fd8\u5f55"  # Notes (zh_CN)
NOTES_JA = "\u30e1\u30e2"
NETFLIX_ZH = "\u7f51\u98de"
OPEN_ZH = "\u6253\u5f00"
HELP_ME = "\u5e2e\u6211"
ONE_MOMENT = "\u4e00\u4e0b"
SEARCH_IN_ZH = "\u5728 {app} \u91cc\u641c\u7d22 {q}"
PRESS_ZH = "\u6309"
ENTER_ZH = "\u56de\u8f66"
OPEN_JA = "\u3092\u958b\u3044\u3066"

APPS = [
    AppInfo("com.apple.Notes", "/System/Applications/Notes.app", "Notes", ("notes", NOTES_ZH, NOTES_JA)),
    AppInfo("com.apple.Safari", "/Applications/Safari.app", "Safari", ("safari",)),
    AppInfo("com.valvesoftware.steam", "/Applications/Steam.app", "Steam", ("steam",)),
    AppInfo("com.netflix.Netflix", "/Applications/Netflix.app", "Netflix", ("netflix", NETFLIX_ZH)),
]


def index() -> AppIndex:
    return AppIndex(scan=lambda: list(APPS))


class Shell:
    def __init__(self, act_out: str = "  ok   line  via=ax") -> None:
        self.calls: list[list[str]] = []
        self.act_out = act_out
        self.fail_on: str | None = None

    def __call__(self, argv: list[str]) -> tuple[int, str]:
        self.calls.append(argv)
        if self.fail_on and self.fail_on in " ".join(argv):
            return 0, f"  FAIL {argv[-1]}  via=none error=not found"
        if argv[0] == "open":
            return 0, ""
        return 0, f"  ok   {argv[-1]}  via=ax"


class Sup(FakeSupervisor):
    """run_task makes a new active task (an escalation reruns after a stop)."""

    def mcp(self) -> FakeMCP:
        if not self.up:
            raise MCPError("not running")
        sup = self

        class M(FakeMCP):
            def call(self, tool: str, args: dict[str, Any] | None = None, **kw: Any) -> Any:
                out = super().call(tool, args, **kw)
                if tool == "freefall_run_task":
                    sup.task_state = "active"
                return out

        return M(self)


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


def make(blockfile: Path, tmp_path: Path, *, phase: str = "idle", policy: str = "risky", sup: Any = None,
         cap: int = 0, strong: str = "", **cfg_kw: Any) -> tuple[ScreenController, Audit, list, list, Shell]:  # fmt: skip
    cfg = ScreenConfig(confirm_policy=policy, reply_wait_s=3.0, watchdog_s=0.2, blocklist_file=str(blockfile),
                       **{"enabled": True, **cfg_kw})  # fmt: skip
    events: list[tuple[str, dict[str, Any]]] = []
    said: list[str] = []
    audit = Audit()
    sh = Shell()
    idx = index()
    clock = FakeClock(T0)
    ctl = ScreenController(cfg, audit=audit, clock=clock, lock=FakeLock(phase), publish=lambda n, p: events.append((n, p)),
                           speak=said.append, prefs=ScreenPrefs(None, policy, strong_model=strong, daily_cap=cap),
                           supervisor=sup or Sup(), base_dir=tmp_path, front=lambda: (None, None),
                           front_bundle=lambda: "com.apple.Notes", index=idx,
                           runner=StepRunner(tmp_path / "ffc", idx, sh=sh))  # fmt: skip
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ffc").write_text("")  # the client binary only has to exist
    ctl._say = said.append  # type: ignore[method-assign]
    return ctl, audit, events, said, sh


# --- app index, normalize, plans ---------------------------------------------------------------------------


def test_app_index_reads_localized_names(tmp_path: Path) -> None:
    app = tmp_path / "Notes.app" / "Contents"
    (app / "Resources").mkdir(parents=True)
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.apple.Notes", "CFBundleName": "Notes"}))
    (app / "Resources" / "InfoPlist.loctable").write_bytes(plistlib.dumps(
        {"zh_CN": {"CFBundleDisplayName": NOTES_ZH}, "ja": {"CFBundleName": NOTES_JA}}, fmt=plistlib.FMT_BINARY))
    (tmp_path / "Broken.app").mkdir()
    (tmp_path / "Bad.app" / "Contents").mkdir(parents=True)
    (tmp_path / "Bad.app" / "Contents" / "Info.plist").write_text("<plist><dict>\x01</dict>")  # malformed XML
    info = read_app(tmp_path / "Notes.app")
    assert info is not None and info.bundle == "com.apple.Notes" and NOTES_ZH in info.names
    idx = AppIndex([tmp_path])
    assert idx.resolve(NOTES_JA).name == "Notes" and idx.resolve("notes.app").bundle == "com.apple.Notes"
    assert len(idx.apps()) == 1 and idx.resolve("Broken") is None and NOTES_ZH in idx.names_for("com.apple.notes")


def test_normalize_drops_polite_words_and_punctuation() -> None:
    assert normalize(f"{HELP_ME}{OPEN_ZH}{NOTES_ZH}{ONE_MOMENT}\u3002") == f"{OPEN_ZH}{NOTES_ZH}"
    assert normalize("Please open   Notes!") == normalize("open notes.") == "open notes"
    assert normalize("open Example.org/a") == "open example.org/a"


def test_parse_keys() -> None:
    assert parse_keys("command t") == "cmd+t" and parse_keys("Shift+Cmd+T") == "cmd+shift+t"
    assert parse_keys(ENTER_ZH) == "return" and parse_keys("esc") == "escape"
    assert parse_keys("cmd") is None and parse_keys("a b") is None and parse_keys("hello") is None


def test_plan_free_cases() -> None:
    idx = index()
    p = plan_free(f"{HELP_ME}{OPEN_ZH}{NOTES_ZH}", idx)
    assert p and p[0].kind == "app" and p[0].target.endswith("Notes.app") and p[0].line == 'open "Notes"'
    assert plan_free(f"{NOTES_JA}{OPEN_JA}", idx)[0].line == 'open "Notes"'
    assert plan_free("switch to Safari", idx)[0].kind == "app"
    u = plan_free("open example.org/docs", idx)[0]
    assert (u.kind, u.target) == ("url", "https://example.org/docs")
    s = plan_free(SEARCH_IN_ZH.format(app="Safari", q="cats"), idx)[0]
    assert s.kind == "url" and s.app.endswith("Safari.app") and "q=cats" in s.target
    assert plan_free(f"{OPEN_ZH}Safari\u5e76\u641c\u7d22cats", idx)[0].app.endswith("Safari.app")
    assert plan_free("open Safari and search for cats", idx)[0].target.endswith("q=cats")
    assert plan_free(f"{OPEN_ZH}{NOTES_ZH}\u5e76\u641c\u7d22cats", idx) is None  # Notes is no browser
    assert plan_free("search for red cats", idx)[0].target == "https://www.google.com/search?q=red+cats"
    assert plan_free("search cats on youtube", idx) is None  # a site search: the model's job
    k = plan_free("press command t", idx)[0]
    assert (k.kind, k.target, k.risky) == ("keys", "cmd+t", False)
    assert plan_free(f"{PRESS_ZH}{ENTER_ZH}", idx)[0].risky
    for text in ("open Unknownapp", "write an email to Bob", "click the blue button", "", "press the red one"):
        assert plan_free(text, idx) is None, text


# --- free path ---------------------------------------------------------------------------------------------


def test_free_open_runs_without_the_model(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, events, _s, sh = make(blockfile, tmp_path)
    out = ctl.run_task(f"{OPEN_ZH}{NOTES_ZH}")
    assert out["ok"] and out["via"] == "free"
    assert sh.calls == [["open", "-a", "/System/Applications/Notes.app"]]
    assert ctl.supervisor.started == 0 and ctl.supervisor.calls == []
    assert states(events)[-1] == "done"
    assert any(r["params"].get("via") == "free" and r["status"] == "ok" for r in audit.rows if r["type"] == "screen_step")


def test_free_search_and_keys(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, _e, _s, sh = make(blockfile, tmp_path)
    assert ctl.run_task(SEARCH_IN_ZH.format(app="Safari", q="cats"))["via"] == "free"
    assert sh.calls[-1][:3] == ["open", "-a", "/Applications/Safari.app"]
    assert ctl.run_task("press cmd+t")["ok"]
    assert sh.calls[-1][-3:] == ["--app", "com.apple.Notes", "press cmd+t"] and sh.calls[-1][1] == "act"


def test_free_key_failure_is_reported(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, _e, _s, sh = make(blockfile, tmp_path)
    sh.fail_on = "press"
    out = ctl.run_task("press cmd+t")
    assert not out["ok"] and "FAIL" in out["summary"]


def test_free_path_obeys_the_lock(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _e, said, sh = make(blockfile, tmp_path, phase="locked")
    for text in ("open Steam", f"{OPEN_ZH}{NETFLIX_ZH}", "open youtube.com", "open bbc.co.uk/news"):
        out = ctl.run_task(text)
        assert not out["ok"] and out.get("refused"), text
    assert sh.calls == [] and said and set(said) == {LINE_LOCK_REFUSED}
    assert ctl.run_task(f"{OPEN_ZH}{NOTES_ZH}")["ok"]  # not on the blocklist: allowed during the lock


@pytest.mark.parametrize(("policy", "text", "cards"), [
    ("risky", "press cmd+t", 0), ("risky", "press return", 0), ("risky", "press delete", 1), ("every", "open Notes", 1),
    ("off", "press delete", 0)])
def test_free_path_confirm_policy(blockfile: Path, tmp_path: Path, policy: str, text: str, cards: int) -> None:
    ctl, _a, _e, _s, sh = make(blockfile, tmp_path, policy=policy)
    asked: list[dict] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "deny"
    out = ctl.run_task(text)
    assert len(asked) == cards
    assert out["ok"] is (cards == 0) and (sh.calls == []) is (cards == 1)


# --- replay cache ------------------------------------------------------------------------------------------


def test_replay_safe_lines() -> None:
    assert replay_safe('open "Mail"') and replay_safe("press cmd+n") and replay_safe('type "hi there"')
    assert not replay_safe("click #3") and not replay_safe("click 100 200") and not replay_safe('type #2 "x"')


def test_cache_persists_and_evicts(tmp_path: Path) -> None:
    c = ReplayCache(tmp_path / "r.json", max_entries=2)
    assert c.put("a", ['open "Mail"', "press cmd+n"], [False, True])
    assert not c.put("bad", ["click #4"])
    c.put("b", ["press cmd+t"])
    c.get("a")
    c.put("c", ["press cmd+w"])  # evicts b (a was used more recently)
    c2 = ReplayCache(tmp_path / "r.json")
    assert c2.get("b") is None and c2.get("a").confirm == [False, True] and c2.get("c") is not None


def _model_run(ctl: ScreenController, text: str, results: list[tuple[str, bool]]) -> dict:
    sup = ctl.supervisor
    sup.task_state = "active"
    import threading

    def brain() -> None:
        time.sleep(0.3)
        for line, ok in results:
            verb = line.split()[0]
            ctl.hook({"kind": "check", "verb": verb, "line": line, "mutating": True})
            ctl.hook({"kind": "result", "verb": verb, "line": line, "ok": ok})
        sup.task_state = "done"

    threading.Thread(target=brain, daemon=True).start()
    return ctl.run_task(text)


# AMA-63: the controller's replay pipeline (cache, replay, fallback, replay lock/confirm flags) left the pipeline on
# purpose (THIN-FREEFALL A15, `replay: false`, no `ctl.cache`); its 4 tests are gone. ReplayCache itself is still
# tested above. The lock and confirm still hold on the remaining paths (test_speedfix invariants, test_screen).


# --- caps and escalation -----------------------------------------------------------------------------------


# AMA-63: the Amadeus 15-step cap and its "keep going?" line were removed on purpose (THIN-FREEFALL A8).


def test_daily_token_cap(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _e, said, sh = make(blockfile, tmp_path, cap=1000)
    ctl.hook({"kind": "usage", "model": "m", "input": 900, "output": 50, "images": 1})
    assert ctl.get_settings()["used_today"] == 950 and not ctl.cap_reached()
    ctl.hook({"kind": "usage", "model": "m", "input": 60, "output": 0})
    out = ctl.run_task("tidy my desktop")
    assert out.get("refused") == "daily token cap reached" and said == [LINE_TOKEN_CAP]
    assert ctl.supervisor.started == 0
    assert ctl.run_task("open Notes")["ok"]  # the free path costs no tokens
    assert ctl.hook({"kind": "check", "verb": "click", "line": "click 1 2", "mutating": True})["allow"] is False


def test_usage_meter_per_day(tmp_path: Path) -> None:
    day = ["2026-12-17"]
    m = UsageMeter(tmp_path / "u.json", lambda: day[0])
    m.add(100, 20, 1)
    day[0] = "2026-12-18"
    assert m.used_today() == 0
    m.add("5", None)
    assert UsageMeter(tmp_path / "u.json", lambda: "2026-12-17").used_today() == 120


# AMA-63: Sonnet escalation by restart was removed on purpose (THIN-FREEFALL A4); its test is gone.


def test_no_escalation_without_a_strong_model(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    _model_run(ctl, "rename the file", [("press cmd+r", False), ("press return", False)])
    assert len([1 for t, _ in ctl.supervisor.calls if t == "freefall_run_task"]) == 1


# --- settings, env -----------------------------------------------------------------------------------------


def test_settings_strong_model_and_cap(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, *_ = make(blockfile, tmp_path)
    code, out = ctl.set_settings({"strong_model": "google/gemini-3.1-pro-preview", "daily_cap": 500000})
    assert code == 200 and out["changed"] and out["strong_model"] == "google/gemini-3.1-pro-preview"
    assert out["daily_cap"] == 500000 and out["used_today"] == 0
    for bad in ({"daily_cap": -1}, {"daily_cap": "1"}, {"daily_cap": True}, {"strong_model": "rm -rf /"}, {}):
        assert ctl.set_settings(bad)[0] == 400, bad
    assert ctl.set_settings({"strong_model": ""})[1]["strong_model"] == ""
    p = ScreenPrefs(tmp_path / "s.json", "risky", strong_model="a/b", daily_cap=5)
    p.update({"confirm": "every", "daily_cap": 7})
    q = ScreenPrefs(tmp_path / "s.json", "off", strong_model="x/y", daily_cap=1)
    assert q.get() == {"confirm": "every", "strong_model": "a/b", "daily_cap": 7, "mode": "drive"}


def test_config_defaults() -> None:
    c = ScreenConfig()
    assert c.free_path and c.replay and c.ax_first and c.max_steps == 15 and c.escalate_after == 2
    assert c.strong_model == "anthropic/claude-sonnet-5.5" and c.daily_token_cap == 300_000


def test_supervisor_sets_ax_first_env(tmp_path: Path) -> None:
    seen: list[dict] = []
    sup = ScreenSupervisor(tmp_path, brain_port=12701, mcp_port=12702, hook_url="http://x", hook_token="t",
                           provider="p", decider="d", task_timeout_s=60, log_dir=tmp_path, ax_first=True)  # fmt: skip
    sup.installed = lambda: True  # type: ignore[method-assign]

    def spawn(argv: list[str], env: dict[str, str], name: str) -> Any:
        seen.append(env)
        raise OSError("stop here")

    sup._spawn = spawn  # type: ignore[method-assign]
    assert sup.start() == "could not start (OSError)"
    assert seen[0]["FREEFALL_AMADEUS_AX_FIRST"] == "1"


def test_step_runner_parses_act_output(tmp_path: Path) -> None:
    (tmp_path / "ffc").write_text("")
    runner = StepRunner(tmp_path / "ffc", index(), sh=lambda a: (0, "mode=background\n  REJECT press zz: unknown key\n"))
    assert "REJECT" in runner.act("press zz", None)
    runner = StepRunner(tmp_path / "missing", index(), sh=lambda a: (0, ""))
    assert runner.act("press cmd+t", None) == "freefall-client not installed"


def test_target_app_for_ax_first_and_crop(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    ctl._app_running = lambda b: b != "com.valvesoftware.steam"
    assert ctl._target_for("open a new tab in Safari") == "com.apple.Safari"
    assert ctl._target_for(f"{NOTES_ZH}\u91cc\u65b0\u5efa\u4e00\u6761") == "com.apple.Notes"
    assert ctl._target_for("copy the Safari link into Notes") is None  # two apps: the whole display
    assert ctl._target_for("tidy my desktop") is None and ctl._target_for("open steam store") is None
    # AMA-63: THIN-FREEFALL A10 - the target is only brought to the front now, so ax_first no longer turns it off


def test_supervisor_retarget_restarts_only_the_client(tmp_path: Path) -> None:
    import subprocess
    import sys

    log = tmp_path / "screen-client.log"
    sup = ScreenSupervisor(tmp_path, brain_port=12703, mcp_port=12704, hook_url="http://x", hook_token="t",
                           provider="p", decider="d", task_timeout_s=60, log_dir=tmp_path)  # fmt: skip
    spawned: list[list[str]] = []

    def spawn(argv: list[str], env: dict[str, str], name: str) -> Any:
        spawned.append(argv)
        with log.open("a") as f:
            f.write("session.created\n")
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        sup._procs.append(p)
        return p

    sup._spawn = spawn  # type: ignore[method-assign]
    assert sup.retarget("com.apple.Safari") is None and spawned == []  # not running: kept for the next start
    sup.target = None
    brain = spawn(["brain"], {}, "brain")
    sup._client_log, sup._client = log, spawn(sup._client_argv(None), {}, "client")
    old = sup._client
    try:
        assert sup.retarget("com.apple.Safari") is None
        assert old.poll() is not None and brain.poll() is None  # only the client restarted
        assert spawned[-1][-6:] == ["--capture", "app", "--target-app", "com.apple.Safari", "--confirm", "no"]
        assert sup.target == "com.apple.Safari"
        assert sup.retarget("com.apple.Safari") is None and len(spawned) == 3  # same target: nothing
        assert sup.retarget(None) is None and "--full-display" in spawned[-1]
    finally:
        for p in sup._procs + [old]:
            p.terminate()
            p.wait(5)


def test_a_lingering_brain_is_stopped_before_the_next_task(blockfile: Path, tmp_path: Path) -> None:
    sup = Sup()
    sup.busy_left = 6
    ctl, *_ = make(blockfile, tmp_path, sup=sup)
    sup.task_state = "done"
    out = ctl.run_task("tidy my desktop")
    names = [t for t, _ in sup.calls]
    assert "freefall_stop" in names and names.index("freefall_stop") < len(names) - names[::-1].index("freefall_run_task")
    assert out["ok"] and names.count("freefall_stop") == 1
