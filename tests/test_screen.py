"""SCREEN: screen control (core/screen.py): lock/blocklist gate, confirm policy routing, kill switch, state
events, hook server auth, MCP reply parsing, tool registration and the spoken stop. No sidecar is started."""

from __future__ import annotations

import json
from datetime import datetime
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.clock import FakeClock
from core.config import AmadeusConfig, ScreenConfig, ScreenPorts
from core.screen import (
    FIXED_LINES, LINE_CONFIRM, LINE_LOCK_REFUSED, LINE_LOCK_STOPPED, LockGate, MCPError, ScreenController,
    ScreenPrefs, _label, confirm_via_gate, hosts_in, is_stop_utterance, load_blocklist, parse_rpc,
    register_screen_tools,
)  # fmt: skip
from core.tools.permissions import PermissionGate
from core.tools.registry import Tier, ToolRegistry
from tests.conftest import LONDON

T0 = datetime(2026, 12, 17, 10, tzinfo=LONDON)

BLOCKLIST = """
modes:
  study:  [video, games, social]
  sleep:  [video, search_engines]
categories:
  social:
    sites: [x.com, reddit.com]
  video:
    sites: [youtube.com, bilibili.com, v.qq.com, bbc.co.uk]
    apps:  [com.netflix.Netflix, tv.danmaku.bilibili]
  games:
    sites: [store.steampowered.com, chess.com]
    apps:  [com.valvesoftware.steam]
  search_engines:
    sites: [google.com, news.google.com]
always_allow:
  sites: [university, apple.com]
  apps:  [com.apple.finder]
"""


class FakeLock:
    def __init__(self, phase: str = "idle", kind: str = "study") -> None:
        self._phase, self.kind = phase, kind

    def phase(self) -> str:
        return self._phase

    def status(self) -> dict[str, Any]:
        return {"lock": {"kind": self.kind} if self._phase == "locked" else None}


class Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def record(self, **kw: Any) -> None:
        self.rows.append(kw)

    def types(self, status: str | None = None) -> list[str]:
        return [r["type"] for r in self.rows if status is None or r["status"] == status]


class FakeMCP:
    def __init__(self, sup: FakeSupervisor) -> None:
        self.sup = sup

    def call(self, tool: str, args: dict[str, Any] | None = None, *, timeout_s: float | None = None) -> Any:
        self.sup.calls.append((tool, dict(args or {})))
        if tool == "freefall_run_task":
            if self.sup.busy_left > 0:
                self.sup.busy_left -= 1
                raise MCPError("Error executing tool freefall_run_task: busy, stop the active task first")
            if self.sup.task_state == "stopped":  # AMA-63: like Freefall, a new task after a stop starts active
                self.sup.task_state = "active"
            return {"task_id": 7, "state": "active", "notes": []}
        if tool == "freefall_task_status":
            return {"task_id": 7, "state": self.sup.task_state, "notes": self.sup.notes}
        if tool == "freefall_stop":
            self.sup.task_state = "stopped"
            return {"stopped": True}
        raise MCPError("unknown")


class FakeSupervisor:
    def __init__(self, start_error: str | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.started = 0
        self.killed = 0
        self.up = False
        self.start_error = start_error
        self.task_state = "active"
        self.notes: list[str] = []
        self.busy_left = 0

    def installed(self) -> bool:
        return True

    def running(self) -> bool:
        return self.up

    def start(self) -> str | None:
        self.started += 1
        if self.start_error:
            return self.start_error
        self.up = True
        return None

    def kill(self) -> None:
        self.killed += 1
        self.up = False

    def mcp(self) -> FakeMCP:
        if not self.up:
            raise MCPError("not running")
        return FakeMCP(self)


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


def names(bid: str) -> list[str]:
    return {"com.valvesoftware.steam": ["Steam"], "com.netflix.Netflix": ["Netflix"],
            "tv.danmaku.bilibili": ["bilibili"]}.get(bid, [])  # fmt: skip


def make(blockfile: Path, *, phase: str = "idle", kind: str = "study", policy: str = "risky", enabled: bool = True,
         sup: FakeSupervisor | None = None, front: tuple[str | None, str | None] = (None, None),
         reply_wait_s: float = 2.0, tmp: Path | None = None) -> tuple[ScreenController, Audit, list, list]:  # fmt: skip
    cfg = ScreenConfig(enabled=enabled, confirm_policy=policy, reply_wait_s=reply_wait_s, watchdog_s=0.2,
                       blocklist_file=str(blockfile))  # fmt: skip
    events: list[tuple[str, dict[str, Any]]] = []
    said: list[str] = []
    audit = Audit()
    lock = FakeLock(phase, kind)
    gate = LockGate(lock, [blockfile], app_names=names)
    ctl = ScreenController(cfg, audit=audit, clock=FakeClock(T0),
                           lock=lock, publish=lambda n, p: events.append((n, p)), speak=said.append,
                           prefs=ScreenPrefs(None, policy), supervisor=sup or FakeSupervisor(), gate=gate,
                           base_dir=tmp, front=lambda: front)  # fmt: skip
    ctl._say = said.append  # type: ignore[method-assign] - synchronous in tests
    return ctl, audit, events, said


def states(events: list) -> list[str]:
    return [p["state"] for n, p in events if n == "screen.state"]


# --- config ---------------------------------------------------------------------------------------------


def test_config_defaults_and_port_clash() -> None:
    cfg = AmadeusConfig()
    # AMA-63: CONTINUOUS-TASK raised the task timeout to 1800 s on purpose (games outlast 90 s)
    assert cfg.screen.confirm_policy == "risky" and cfg.screen.task_timeout_s == 1800
    assert cfg.screen.provider == "openrouter:google/gemini-3.8-flash"
    with pytest.raises(ValueError):
        ScreenPorts(brain=12394, mcp=12482, hook=12483)
    with pytest.raises(ValueError):
        ScreenPorts(brain=12481, mcp=12481, hook=12483)
    with pytest.raises(ValueError):
        ScreenConfig(confirm_policy="sometimes")


def test_prefs_persist(tmp_path: Path) -> None:
    p = tmp_path / "screen.json"
    prefs = ScreenPrefs(p, "risky")
    assert prefs.set("every") is True and prefs.set("every") is False
    assert ScreenPrefs(p, "risky").policy == "every"
    with pytest.raises(ValueError):
        prefs.set("bogus")


# --- blocklist and lock gate ---------------------------------------------------------------------------


def test_blocklist_loader_and_plan(blockfile: Path) -> None:
    b = load_blocklist([Path("/nonexistent.yaml"), blockfile])
    assert b is not None
    sites, apps = b.plan("study")
    assert "youtube.com" in sites and "reddit.com" in sites and "google.com" not in sites
    assert apps == ["com.netflix.Netflix", "tv.danmaku.bilibili", "com.valvesoftware.steam"]
    assert "google.com" in b.plan("sleep")[0]


def test_real_blocklist_parses() -> None:
    real = Path.home() / "Developer" / "amadeus-app" / "blocklist.yaml"
    if not real.is_file():
        pytest.skip("no app blocklist on this machine")
    b = load_blocklist([real])
    assert b is not None and "youtube.com" in b.plan("study")[0]


def test_label_and_hosts() -> None:
    assert _label("youtube.com") == "youtube" and _label("bbc.co.uk") == "bbc"
    assert _label("news.google.com") is None and _label("v.qq.com") is None
    assert hosts_in("go to https://www.YouTube.com/watch?v=1 now") == ["www.youtube.com"]


def test_no_lock_no_restriction(blockfile: Path) -> None:
    gate = LockGate(FakeLock("idle"), [blockfile], app_names=names)
    assert gate.mode() is None
    assert gate.check_task("open youtube.com") is None
    assert gate.check_line("open", {"text": "Steam"}) is None
    assert gate.check_front("com.valvesoftware.steam", "https://youtube.com") is None
    for phase in ("card", "countdown", "starting"):  # only "locked" counts
        assert LockGate(FakeLock(phase), [blockfile], app_names=names).mode() is None


def test_study_lock_refuses_blocked_sites_and_apps(blockfile: Path) -> None:
    gate = LockGate(FakeLock("locked", "study"), [blockfile], app_names=names)
    assert gate.mode() == "study"
    assert gate.check_task("open YouTube in Safari")            # brand word
    assert gate.check_task("go to youtube.com")                 # domain
    assert gate.check_task("open steam")                        # app name
    assert gate.check_task("open Notes") is None
    assert gate.check_task("search the London weather in Safari") is None
    assert gate.check_line("open", {"text": "Steam"})
    assert gate.check_line("open", {"text": "Netflix.app"})
    assert gate.check_line("open", {"text": "Notes"}) is None
    assert gate.check_line("type", {"text": "m.youtube.com\n"})
    assert gate.check_line("type", {"text": "youtube"})          # single-word address bar entry
    assert gate.check_line("type", {"text": "chess"}) is None    # everyday words are never brand-matched
    assert gate.check_line("type", {"text": "notes about my youtube lecture"}) is None  # prose, no domain
    assert gate.check_line("click", {"x": 1, "y": 2}) is None
    assert gate.check_front("com.valvesoftware.steam", None)
    assert gate.check_front("com.apple.Safari", "https://www.youtube.com/watch?v=x")
    assert gate.check_front("com.apple.Safari", "https://www.university/") is None
    assert gate.check_front("com.apple.Notes", None) is None
    assert gate.check_task("open google.com") is None           # study mode: search engines allowed


def test_sleep_lock_uses_sleep_categories(blockfile: Path) -> None:
    gate = LockGate(FakeLock("locked", "sleep"), [blockfile], app_names=names)
    assert gate.mode() == "sleep"
    assert gate.check_task("open google.com")
    assert gate.check_task("open reddit.com") is None           # social is study-only in this file


def test_always_allow_wins(tmp_path: Path) -> None:
    p = tmp_path / "b.yaml"
    p.write_text(BLOCKLIST.replace("sites: [x.com, reddit.com]", "sites: [x.com, reddit.com, university]"))
    gate = LockGate(FakeLock("locked"), [p], app_names=names)
    assert gate.check_front("com.apple.Safari", "https://canvas.university/x") is None


def test_broken_lock_reader_fails_closed(blockfile: Path) -> None:
    class Broken:
        def phase(self) -> str:
            raise RuntimeError

    assert LockGate(Broken(), [blockfile]).mode() == "study"


# --- tasks ---------------------------------------------------------------------------------------------


def test_disabled_refuses(blockfile: Path) -> None:
    ctl, audit, _e, _s = make(blockfile, enabled=False)
    out = ctl.run_task("open Notes")
    assert out["ok"] is False and ctl.supervisor.started == 0
    assert audit.types("refused") == ["screen_task"]


def test_task_runs_and_reports_done(blockfile: Path) -> None:
    sup = FakeSupervisor()
    sup.task_state, sup.notes = "done", ["Opened Notes"]
    ctl, audit, events, _s = make(blockfile, sup=sup)
    out = ctl.run_task("open Notes")
    # AMA-63: THIN-FREEFALL A16 - a done with no screen check behind it is marked unverified
    assert out == {"ok": True, "state": "done", "summary": "Opened Notes", "task_id": 7, "via": "model",
                   "verified": False}  # fmt: skip
    # AMA-63: CONTINUOUS-TASK appends the ongoing-task note to the words on purpose
    runs = [a for t, a in sup.calls if t == "freefall_run_task"]
    assert runs and runs[0]["text"].startswith("open Notes\n\n") and runs[0]["mode"] == "background"
    assert states(events)[0] == "looking" and states(events)[-1] == "done"
    # BRIEF-C: screen.ui events follow the screen.state ones
    assert [p for n, p in events if n == "screen.state"][-1]["summary"] == "Opened Notes"
    assert "started" in [r["status"] for r in audit.rows if r["type"] == "screen_task"]


def test_long_task_returns_running_then_finishes(blockfile: Path) -> None:
    sup = FakeSupervisor()
    ctl, _a, events, _s = make(blockfile, sup=sup, reply_wait_s=0.1)
    out = ctl.run_task("write a long note")
    assert out["state"] == "running" and ctl.busy()
    sup.task_state, sup.notes = "done", ["ok"]
    for _ in range(50):
        if not ctl.busy():
            break
        time.sleep(0.05)
    assert not ctl.busy() and states(events)[-1] == "done"
    # SPEEDFIX: a new request replaces the running task instead of being refused ("one task at a time")
    sup.task_state, sup.notes = "active", []
    assert ctl.run_task("write a long note")["state"] == "running" and ctl.busy()
    old = ctl._task
    ctl.note_utterance("open Notes instead")  # NATIVE1: an explicit "instead" replaces; else it is queued
    nxt = ctl.run_task("open Notes")
    assert nxt["ok"] is True and "error" not in nxt
    assert old.done.is_set() and old.stop_reason == "replaced" and ctl._task is not old and ctl.busy()


def test_sidecar_start_failure_is_an_error(blockfile: Path) -> None:
    ctl, _a, events, _s = make(blockfile, sup=FakeSupervisor(start_error="not installed"))
    out = ctl.run_task("open Notes")
    assert out["ok"] is False and "not installed" in out["error"]
    assert states(events)[-1] == "error"


def test_lock_refuses_task_text_before_anything_starts(blockfile: Path) -> None:
    sup = FakeSupervisor()
    ctl, audit, events, said = make(blockfile, phase="locked", sup=sup)
    out = ctl.run_task("open youtube.com in Safari")
    assert out["ok"] is False and "youtube.com" in out["refused"]
    assert sup.started == 0 and said == [LINE_LOCK_REFUSED]
    assert audit.rows[-1]["status"] == "refused" and states(events) == ["error"]
    assert ctl.run_task("open steam")["ok"] is False
    sup.task_state, sup.notes = "done", ["Opened Notes"]
    assert ctl.run_task("open Notes")["ok"] is True      # not blocked: still works during the lock


def test_watchdog_stops_on_blocked_front_app(blockfile: Path) -> None:
    sup = FakeSupervisor()
    ctl, audit, events, said = make(blockfile, phase="locked", sup=sup, reply_wait_s=3)
    fronts = iter([("com.apple.Notes", None)])  # task start: Notes; then the task brings up youtube
    ctl._front = lambda: next(fronts, ("com.apple.Safari", "https://www.youtube.com/"))
    out = ctl.run_task("search the weather")
    assert out["ok"] is False and out["state"] == "error" and "youtube.com" in out["summary"]
    assert ("freefall_stop", {}) in sup.calls
    assert "screen_watchdog" in audit.types("stopped") and LINE_LOCK_STOPPED in said


def test_watchdog_idle_outside_lock(blockfile: Path) -> None:
    sup = FakeSupervisor()
    sup.task_state, sup.notes = "done", ["ok"]
    ctl, _a, _e, said = make(blockfile, sup=sup, front=("com.valvesoftware.steam", None))
    assert ctl.run_task("open steam")["ok"] is True and said == []


def test_timeout_stops_task(blockfile: Path) -> None:
    sup = FakeSupervisor()
    ctl, _a, events, _s = make(blockfile, sup=sup, reply_wait_s=3)
    ctl.cfg = ctl.cfg.model_copy(update={"task_timeout_s": 0.01})
    ctl.cfg.__dict__["task_timeout_s"] = -5.0  # monitor deadline = timeout + 5 s -> already passed
    out = ctl.run_task("anything")
    assert out["state"] == "error" and "time limit" in out["summary"]
    assert sup.killed >= 1


def test_kill_switch(blockfile: Path) -> None:
    sup = FakeSupervisor()
    ctl, audit, events, _s = make(blockfile, sup=sup, reply_wait_s=0.05)
    ctl.run_task("long thing")
    assert ctl.busy()
    out = ctl.stop(reason="voice")
    assert out["ok"] and ("freefall_stop", {}) in sup.calls and sup.killed == 1 and not sup.up
    assert not ctl.busy() and "screen_stop" in audit.types()
    assert states(events)[-1] == "error"


# --- hook: line checks, confirm policy, acting events --------------------------------------------------


def test_hook_check_during_lock(blockfile: Path) -> None:
    ctl, audit, events, said = make(blockfile, phase="locked")
    r = ctl.hook({"kind": "check", "verb": "open", "line": 'open "Steam"', "args": {"text": "Steam"}})
    assert r["allow"] is False and "Steam" in r["reason"]
    r = ctl.hook({"kind": "check", "verb": "type", "line": "type youtube.com", "args": {"text": "youtube.com\n"}})
    assert r["allow"] is False
    r = ctl.hook({"kind": "check", "verb": "open", "line": 'open "Notes"', "args": {"text": "Notes"}})
    assert r == {"allow": True, "confirm": False}
    assert audit.types("refused") == ["screen_line", "screen_line"] and said.count(LINE_LOCK_REFUSED) == 2


def test_hook_check_every_policy_asks_for_mutating_steps(blockfile: Path) -> None:
    ctl, *_ = make(blockfile, policy="every")
    assert ctl.hook({"kind": "check", "verb": "click", "mutating": True, "args": {}})["confirm"] is True
    assert ctl.hook({"kind": "check", "verb": "say", "mutating": False, "args": {}})["confirm"] is False
    ctl.prefs.set("risky")
    assert ctl.hook({"kind": "check", "verb": "click", "mutating": True, "args": {}})["confirm"] is False


def test_confirm_policy_off_approves_without_card(blockfile: Path) -> None:
    ctl, audit, events, said = make(blockfile, policy="off")
    ctl.confirm_fn = lambda _a: pytest.fail("no card with policy off")  # type: ignore[assignment,return-value]
    assert ctl.hook({"kind": "confirm", "line": "press return", "summary": "next field"})["approved"] is True
    assert said == [] and audit.rows[-1]["status"] == "approved"
    # NATIVE1 hard invariant: a send / delete / pay / password step gets the card even with the policy off
    ctl.confirm_fn = lambda _a: "cancel"
    assert ctl.hook({"kind": "confirm", "line": "click #4", "summary": 'click #4 (button "Send")'})["approved"] is False


@pytest.mark.parametrize("outcome,approved", [("confirm", True), ("cancel", False), ("timeout", False)])
def test_confirm_risky_routes_to_card(blockfile: Path, outcome: str, approved: bool) -> None:
    ctl, audit, events, said = make(blockfile)
    asked: list[dict[str, Any]] = []
    ctl.confirm_fn = lambda a: (asked.append(a), outcome)[1]  # type: ignore[assignment]
    r = ctl.hook({"kind": "confirm", "line": "press return", "summary": 'press return (button "Send")',
                  "reason": "target is button Send"})  # fmt: skip
    assert r["approved"] is approved
    # CONFIRM: the card and the spoken question are plain sentences (tests/test_screen_confirm.py), not the raw step
    assert asked[0]["action"].startswith("press return") and asked[0]["kind"] == "send"
    assert len(said) == 1 and said[0].startswith("[neutral] ") and "press" not in said[0]
    assert "awaiting_confirm" in states(events)
    assert audit.rows[-1]["status"] == ("approved" if approved else "denied")


def test_confirm_without_card_wiring_denies(blockfile: Path) -> None:
    ctl, *_ = make(blockfile)
    assert ctl.hook({"kind": "confirm", "line": "click #3", "summary": 'click #3 (button "Delete")'})["approved"] is False


def test_acting_event_has_screen_point(blockfile: Path) -> None:
    ctl, audit, events, _s = make(blockfile)
    ctl.hook({"kind": "acting", "verb": "click", "line": "click 10 20", "x": 704.0, "y": 440.5})
    n, p = [e for e in events if e[0] == "screen.state"][-1]  # BRIEF-C: a screen.ui event follows
    assert n == "screen.state" and p["state"] == "acting" and (p["x"], p["y"]) == (704.0, 440.5)
    assert p["action"] == "click 10 20" and set(p) <= {"state", "task_id", "x", "y", "action", "summary"}


def test_every_state_name_is_known(blockfile: Path) -> None:
    from core.screen import STATES

    ctl, _a, events, _s = make(blockfile, phase="locked")
    ctl.run_task("open youtube.com")
    ctl.hook({"kind": "acting", "verb": "click", "line": "c"})
    assert set(states(events)) <= set(STATES)


# --- confirm card through the real PermissionGate --------------------------------------------------------


def test_confirm_via_permission_gate_spoken_and_timeout(tmp_path: Path) -> None:
    from core.actions import ActionAudit

    audit = ActionAudit(tmp_path / "a.jsonl")
    gate = PermissionGate(ToolRegistry(), audit, FakeClock(T0), confirm_timeout_s=2)
    pending: list[tuple[str, dict[str, Any]]] = []
    ask = confirm_via_gate(gate, lambda n, p: pending.append((n, p)))
    result: list[str] = []
    t = threading.Thread(target=lambda: result.append(ask({"action": "send", "reason": "r"})))
    t.start()
    for _ in range(100):
        if pending:
            break
        time.sleep(0.01)
    assert pending[0][0] == "tool.pending" and pending[0][1]["name"] == "screen_confirm"
    assert gate.offer_utterance("\u597d\u7684")  # spoken yes (Chinese)
    t.join(2)
    assert result == ["confirm"]
    gate.confirm_timeout_s = 0.05
    assert ask({"action": "send"}) == "timeout"
    rows = [json.loads(x) for x in (tmp_path / "a.jsonl").read_text().splitlines()]
    assert [r["status"] for r in rows if r["type"] == "screen_confirm"] == [
        "confirm_requested", "confirmed", "confirm_requested", "timeout"]


# --- tools, stop words, hub routes ------------------------------------------------------------------------


def test_tools_registered_read_only(blockfile: Path) -> None:
    ctl, *_ = make(blockfile)
    reg = ToolRegistry()
    register_screen_tools(reg, ctl)
    assert reg.tier_of("screen_task") is Tier.READ_ONLY and reg.tier_of("screen_stop") is Tier.READ_ONLY
    desc = {s["name"]: s["description"] for s in reg.model_schemas()}
    assert "lock" in desc["screen_task"] and "do not just talk" in desc["screen_task"]


def test_stop_utterances() -> None:
    for t in ("stop", "Stop!", "\u505c", "\u505c\u4e0b", "\u6b62\u3081\u3066", "stop it"):
        assert is_stop_utterance(t), t
    for t in ("", "don't stop believing in the maths homework", "open notes"):
        assert not is_stop_utterance(t), t


def test_settings_routes(blockfile: Path) -> None:
    ctl, audit, *_ = make(blockfile)
    assert ctl.get_settings() == {"ok": True, "confirm": "risky", "strong_model": "", "daily_cap": 0, "mode": "drive",
                                  "used_today": 0}  # fmt: skip
    assert ctl.set_settings({"confirm": "every"})[1]["confirm"] == "every"
    assert ctl.set_settings({"confirm": "x"})[0] == 400
    assert ctl.status()["confirm"] == "every"


def test_fixed_lines_follow_persona_format() -> None:
    for line in FIXED_LINES:
        assert line.startswith("[neutral] ") and line.isascii() and "||" not in line  # a plugin brings its own


# --- hook HTTP server: token required ---------------------------------------------------------------------


def test_hook_server_requires_token(blockfile: Path) -> None:
    ctl, *_ = make(blockfile)
    ctl.cfg = ctl.cfg.model_copy(update={"ports": SimpleNamespace(hook=0, brain=1, mcp=2)})
    ctl.start_hook_server()
    try:
        port = ctl._hook.server_address[1]  # type: ignore[union-attr]
        url = f"http://127.0.0.1:{port}/hook"
        body = json.dumps({"kind": "check", "verb": "click", "args": {}}).encode()

        def post(token: str) -> tuple[int, dict[str, Any]]:
            req = urllib.request.Request(url, data=body, method="POST", headers={"Authorization": "Bearer " + token})
            try:
                with urllib.request.urlopen(req, timeout=3) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as exc:
                return exc.code, {}

        assert post("wrong")[0] == 401
        code, data = post(ctl._hook_token)
        assert code == 200 and data["allow"] is True
    finally:
        ctl.shutdown()


# --- MCP reply parsing -------------------------------------------------------------------------------------


def test_parse_rpc_json_and_sse() -> None:
    assert parse_rpc('{"jsonrpc":"2.0","id":1,"result":{"x":1}}')["result"] == {"x": 1}
    sse = 'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"content":[]}}\n\n'
    assert parse_rpc(sse)["result"] == {"content": []}
    with pytest.raises(MCPError):
        parse_rpc("event: ping\n\n")


# --- real process group (no Freefall): the guard, kill() and core death ------------------------------------------


def _alive(pid: int) -> bool:
    import os

    try:
        os.kill(pid, 0)  # signal 0: existence check only
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _fake_vendor(tmp_path: Path) -> Path:
    import sys

    v = tmp_path / "vendor"
    (v / ".venv" / "bin").mkdir(parents=True)
    (v / ".venv" / "bin" / "python").symlink_to(sys.executable)
    return v


def test_supervisor_group_spawns_and_kill_stops_all(tmp_path: Path) -> None:
    import os
    import sys

    from core.screen import ScreenSupervisor

    sup = ScreenSupervisor(_fake_vendor(tmp_path), brain_port=1, mcp_port=2, hook_url="", hook_token="t",
                           provider="p", decider="d", task_timeout_s=5, log_dir=tmp_path / "logs")  # fmt: skip
    a = sup._spawn([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), "a")
    b = sup._spawn([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), "b")
    assert os.getpgid(a.pid) == os.getpgid(b.pid) == a.pid != os.getpgid(0)  # own group, same session
    assert os.getsid(a.pid) == os.getsid(0)
    assert sup.running()
    sup.kill()
    assert a.poll() is not None and b.poll() is not None and not sup.running()


def test_sidecar_ends_when_the_core_dies(tmp_path: Path) -> None:
    """A fake core spawns one guarded sidecar, prints its pid and exits without cleanup (like SIGTERM)."""
    import subprocess
    import sys

    vendor = _fake_vendor(tmp_path)
    script = (
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "from core.screen import ScreenSupervisor\n"
        f"sup = ScreenSupervisor(Path({str(vendor)!r}), brain_port=1, mcp_port=2, hook_url='', hook_token='t',"
        f" provider='p', decider='d', task_timeout_s=5, log_dir=Path({str(tmp_path / 'logs')!r}))\n"
        "p = sup._spawn([sys.executable, '-c', 'import os, time; print(os.getpid(), flush=True); time.sleep(60)'],"
        " dict(os.environ), 'side')\n"
        "time.sleep(1.5)\n"
        "os._exit(0)\n"
    )  # fmt: skip
    subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1], check=True, timeout=20)
    log = tmp_path / "logs" / "screen-side.log"
    pid = int(log.read_text().split()[0])
    end = time.time() + 6
    while time.time() < end and _alive(pid):
        time.sleep(0.1)
    assert not _alive(pid)


# --- keyword fallback ----------------------------------------------------------------------------------------------


def test_match_screen_request() -> None:
    from core.screen import match_screen_request

    yes = ["\u5e2e\u6211\u6253\u5f00\u5907\u5fd8\u5f55", "\u5728 Safari \u91cc\u641c\u7d22\u725b\u6d25\u5929\u6c14",
           "\u7ed9\u5988\u5988\u53d1\u4e00\u5c01\u90ae\u4ef6", "\u30e1\u30e2\u3092\u958b\u3044\u3066",
           "open Notes", "Please search for London weather", "send an email to Alex"]  # fmt: skip
    no = ["\u6211\u60f3\u5b66\u4e60", "\u4e0d\u8981\u6253\u5f00", "\u522b\u6253\u5f00\u5907\u5fd8\u5f55",
          "\u6253\u5f00\u7a97\u53e3", "\u6253\u5f00\u706f", "hello there", "open the window", "I opened it",
          "don't open Notes", "x" * 200]  # fmt: skip
    assert [t for t in yes if not match_screen_request(t)] == []
    assert [t for t in no if match_screen_request(t)] == []


def test_match_screen_request_livefix_polite_and_complaints() -> None:
    """LIVEFIX: live requests said with 'can you' (contains 'not') were dropped; 'it did not open' ran as a task."""
    from core.screen import match_screen_request

    yes = ["\u5443\uff0c\u7136\u540e\u4f60\u73b0\u5728\u80fd\u4e0d\u80fd\u628a\u5907\u5fd8\u5f55\u7ed9\u6253\u5f00\uff0c\u7136\u540e\u3002",
           "\u5443\uff0c\u80fd\u4e0d\u80fd\u8bf7\u6c42\u4f60\u628a\u6d4f\u89c8\u5668\u6253\u5f00\u4e00\u4e0b\uff0c\u7136\u540e\u641c\u4e00\u4e0b\u660e\u5929\u7684\u5929\u6c14\u3002",
           "\u4e0d\u662f\uff0c\u6211\u6307\u7684\u662f\u4f60\u6253\u5f00\u6d4f\u89c8\u5668\u67e5\u6211\u7684\u5929\u6c14\u3002",
           "\u5443\uff0c\u4f60\u597d\u50cf\u6ca1\u6709\u6253\u5f00\u554a\uff0c\u80fd\u4e0d\u80fd\u8bf7\u6c42\u4f60\u628a\u6d4f\u89c8\u5668\u6253\u5f00\u4e00\u4e0b\u3002",
           "\u53ef\u4e0d\u53ef\u4ee5\u6253\u5f00\u5907\u5fd8\u5f55"]  # fmt: skip
    no = ["\u8bf6\uff0c\u4e3a\u4ec0\u4e48\u6ca1\u6709\u6253\u5f00\uff1f", "\u6ca1\u6253\u5f00\u5417\uff1f",
          "\u80fd\u4e0d\u80fd\u4e0d\u8981\u6253\u5f00", "\u4e0d\u8981\u6253\u5f00\u5907\u5fd8\u5f55"]  # fmt: skip
    assert [t for t in yes if not match_screen_request(t)] == []
    assert [t for t in no if match_screen_request(t)] == []


def test_plan_free_ba_open_form() -> None:
    """LIVEFIX: 'can you ba Notes gei open' runs on the free path; with more asked after it, the model does it."""
    from core.screen_fast import plan_free

    idx = _FakeIndexLF()
    one = plan_free("\u4f60\u73b0\u5728\u80fd\u4e0d\u80fd\u628a\u5907\u5fd8\u5f55\u7ed9\u6253\u5f00\uff0c\u7136\u540e\u3002", idx)
    assert one and one[0].line == 'open "Notes"'
    more = "\u628a\u5907\u5fd8\u5f55\u7ed9\u6253\u5f00\uff0c\u6211\u8981\u5728\u91cc\u9762\u8bb0\u4e0b\u98df\u8c31"
    assert plan_free(more, idx) is None
    assert plan_free("\u628a\u4e0d\u5b58\u5728\u7684\u4e1c\u897f\u6253\u5f00", idx) is None


class _FakeIndexLF:
    def resolve(self, name: str):  # noqa: ANN201
        from core.screen_fast import AppInfo

        if name in ("\u5907\u5fd8\u5f55", "notes"):
            return AppInfo(name="Notes", path="/System/Applications/Notes.app", bundle="com.apple.Notes")
        return None


def test_after_turn_screen_fallback_only_without_a_tool() -> None:
    from core.dialogue.service import AfterTurn

    runs: list[str] = []
    recorded: list[tuple] = []
    screen = SimpleNamespace(cfg=SimpleNamespace(enabled=True), busy=lambda: False,
                             run_and_report=lambda t: runs.append(t) or {"ok": True})  # fmt: skip
    gate = SimpleNamespace(record=lambda *a: recorded.append(a))
    after = AfterTurn(post=lambda r, b: {"ok": True}, gate=gate, spawn=lambda fn: fn())
    after.screen = screen
    res = SimpleNamespace(tool_results=[], status="done", turn_id="t1", reply="ok")
    after("open Notes", res, {})
    assert runs == ["open Notes"] and recorded[0][0] == "screen_task" and recorded[0][2] == "keyword_fallback"
    ran = SimpleNamespace(status="ok", call=SimpleNamespace(name="screen_task"))
    after("open Notes", SimpleNamespace(tool_results=[ran], status="done", turn_id="t2", reply="ok"), {})
    after("open Notes", res, {"proactive": True})
    screen.cfg.enabled = False
    after("open Notes", res, {})
    assert runs == ["open Notes"]  # a tool ran / proactive / screen off: no fallback


def test_watchdog_leaves_a_blocked_tab_that_was_already_in_front(blockfile: Path) -> None:
    sup = FakeSupervisor()
    sup.task_state, sup.notes = "done", ["ok"]
    ctl, _a, _e, said = make(blockfile, phase="locked", sup=sup, reply_wait_s=3,
                             front=("com.apple.Safari", "https://www.youtube.com/"))  # fmt: skip
    assert ctl.run_task("open Notes")["ok"] is True and said == []


def test_run_task_waits_while_the_brain_finishes_the_last_task(blockfile: Path) -> None:
    sup = FakeSupervisor()
    sup.task_state, sup.notes, sup.busy_left = "done", ["ok"], 2
    ctl, _a, _e, _s = make(blockfile, sup=sup, reply_wait_s=3)
    assert ctl.run_task("open Notes")["ok"] is True
    assert [c for c, _ in sup.calls].count("freefall_run_task") == 3


# GEMINI-LIVE: GEMINI_API_KEY is read from ~/.zshrc when the app did not pass it (subprocess mocked, fake key)
def _gemini_setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stdout: str = "", exc: Exception | None = None):
    import subprocess as sp

    import core.screen as screen_mod

    rc = tmp_path / ".zshrc"
    rc.write_text("")
    monkeypatch.setattr(screen_mod, "ZSHRC", rc)
    calls: list[Any] = []

    def fake_run(cmd: Any, **kw: Any) -> Any:
        calls.append((cmd, kw))
        if exc is not None:
            raise exc
        return sp.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(screen_mod.subprocess, "run", fake_run)
    return screen_mod, calls


def test_gemini_key_loaded_from_zshrc_when_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    screen_mod, calls = _gemini_setup(monkeypatch, tmp_path, stdout="fake-test-key\n")
    env: dict[str, str] = {"GEMINI_API_KEY": "  "}
    logs: list[str] = []
    assert screen_mod.load_gemini_key(env, logs.append) is True
    assert env["GEMINI_API_KEY"] == "fake-test-key"
    assert calls and calls[0][1]["timeout"] == 5
    assert logs and all("fake-test-key" not in line for line in logs)


def test_gemini_key_lookup_skipped_or_silent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    screen_mod, calls = _gemini_setup(monkeypatch, tmp_path, stdout="other")
    env = {"GEMINI_API_KEY": "already"}
    assert screen_mod.load_gemini_key(env, lambda *_a: None) is False and env["GEMINI_API_KEY"] == "already"
    assert calls == []  # already set: no lookup
    monkeypatch.setattr(screen_mod, "ZSHRC", tmp_path / "missing")
    env2: dict[str, str] = {}
    assert screen_mod.load_gemini_key(env2, lambda *_a: None) is False and calls == [] and env2 == {}
    screen_mod, _ = _gemini_setup(monkeypatch, tmp_path, exc=TimeoutError())
    env3: dict[str, str] = {}
    assert screen_mod.load_gemini_key(env3, lambda *_a: None) is False and env3 == {}
    screen_mod, _ = _gemini_setup(monkeypatch, tmp_path, stdout="")
    assert screen_mod.load_gemini_key(env3, lambda *_a: None) is False and env3 == {}
