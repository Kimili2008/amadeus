"""SCREEN fixes: drive mode default, an app that already runs comes to the front, the "risky only" confirm
policy, and a screen request's spoken result only after the task has finished. Nothing runs a real command."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import ScreenConfig
from core.screen import (LINE_LOCK_REFUSED, LINE_SCREEN_DONE, LINE_SCREEN_FAILED, SCREEN_PENDING_NOTE, ScreenPrefs,
                         ScreenSupervisor)  # fmt: skip
from tests.test_screen_saving import BLOCKLIST, Sup, _model_run, make

SEND_ZH = "\u53d1\u9001"     # send
DELETE_ZH = "\u5220\u9664"   # delete
NOTE_ZH = "\u5907\u5fd8\u5f55"
OPEN_ZH = "\u6253\u5f00"


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


# --- 1. drive mode --------------------------------------------------------------------------------------------


def test_drive_is_the_default_and_background_a_setting(blockfile: Path, tmp_path: Path) -> None:
    assert ScreenConfig().mode == "drive"
    ctl, *_ = make(blockfile, tmp_path)
    assert ctl.get_settings()["mode"] == "drive"
    code, out = ctl.set_settings({"mode": "background"})
    assert code == 200 and out["changed"] and out["mode"] == "background"
    assert ctl.set_settings({"mode": "fly"})[0] == 400
    p = ScreenPrefs(tmp_path / "s.json")
    p.update({"mode": "background"})
    assert ScreenPrefs(tmp_path / "s.json").mode == "background"
    assert ScreenPrefs(None, mode="nonsense").mode == "drive"


def test_client_argv_uses_the_mode(tmp_path: Path) -> None:
    sup = ScreenSupervisor(tmp_path, brain_port=12711, mcp_port=12712, hook_url="http://x", hook_token="t",
                           provider="p", decider="d", task_timeout_s=60, log_dir=tmp_path)  # fmt: skip
    argv = sup._client_argv(None)
    assert argv[argv.index("--mode") + 1] == "drive" and "--drive-consent" in argv
    assert sup.retarget(None, mode="background") is None  # not running: used by the next start
    argv = sup._client_argv("com.apple.Notes")
    assert argv[argv.index("--mode") + 1] == "background" and "--target-app" in argv and "--drive-consent" not in argv


class ModeSup(Sup):
    def __init__(self) -> None:
        super().__init__()
        self.mode = "drive"
        self.retargets: list[tuple[Any, Any]] = []

    def retarget(self, target: Any, wait_s: float = 15.0, *, mode: Any = None) -> None:
        self.retargets.append((target, mode))
        self.mode = mode or self.mode
        return None


def test_model_task_runs_in_the_chosen_mode(blockfile: Path, tmp_path: Path) -> None:
    sup = ModeSup()
    ctl, *_ = make(blockfile, tmp_path, sup=sup)
    _model_run(ctl, "write a new note saying hi", [("press cmd+n", True)])
    run = [a for n, a in sup.calls if n == "freefall_run_task"]
    assert run[0]["mode"] == "drive" and sup.retargets[0][1] == "drive"
    ctl.set_settings({"mode": "background"})
    _model_run(ctl, "write another note saying hi", [("press cmd+n", True)])
    run = [a for n, a in sup.calls if n == "freefall_run_task"]
    assert run[-1]["mode"] == "background"


# --- 2. an app that already runs comes to the front --------------------------------------------------------


def test_targeted_task_brings_the_app_forward(blockfile: Path, tmp_path: Path) -> None:
    sup = ModeSup()
    ctl, _a, _e, _s, sh = make(blockfile, tmp_path, sup=sup)
    ctl._app_running = lambda b: True  # type: ignore[method-assign]
    _model_run(ctl, "write hi in Notes", [("press cmd+n", True)])
    assert sup.retargets[0] == ("com.apple.Notes", "drive")
    assert ["open", "-b", "com.apple.Notes"] in sh.calls


def test_model_open_line_activates_the_app(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, _e, _s, sh = make(blockfile, tmp_path)
    ctl._app_running = lambda b: False  # type: ignore[method-assign]  # no target: only the line activates
    _model_run(ctl, "check my notes for hi", [('open "Notes"', True), ('open "https://example.org"', True)])
    time.sleep(0.1)
    assert sh.calls.count(["open", "-b", "com.apple.Notes"]) == 1  # a URL is not re-opened


def test_free_open_of_a_running_app_uses_open_a(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, _e, _s, sh = make(blockfile, tmp_path)
    assert ctl.run_task("open Notes")["ok"]
    assert sh.calls == [["open", "-a", "/System/Applications/Notes.app"]]  # `open -a` activates a running app


# --- 4. confirm policy "risky only" ------------------------------------------------------------------------


@pytest.mark.parametrize(("line", "summary", "task", "card"), [
    ('open "Mail"', 'open "Mail"', "send an email to Alex", False),
    ('type "Dear Alex,\\nSee you"', "", "write an email to Alex", False),
    ('type "hello"', "", "send hello to Alex", False),
    ('type "please delete it"', "", "write a note", False),
    ('type "hi\\n"', "", "send hi to Alex", True),
    ("press return", "press return", "write a note", False),
    ("press return", "press return", f"{SEND_ZH}hi", True),
    ("press cmd+enter", "press cmd+enter", "reply and send", True),
    ("click #4", 'click #4 (button "Send")', "write an email", True),
    ("click #4", 'click #4 (button "Buy now")', "look at the shop", True),
    ("click #2", f'click #2 (button "{DELETE_ZH}")', "tidy notes", True),
    ("click #2", 'click #2 (button "New Note")', "write a note", False),
    ("press delete", "press delete", "tidy notes", True),
])  # fmt: skip
def test_risky_only_cards(blockfile: Path, tmp_path: Path, line: str, summary: str, task: str, card: bool) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    line = line.replace("\\n", "\n")
    assert ctl.needs_card(line, summary or line, line.split()[0], task) is card


def test_open_mail_is_not_asked_and_is_audited(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, events, said, _sh = make(blockfile, tmp_path)
    asked: list[dict] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "deny"
    r = ctl.hook({"kind": "confirm", "line": 'open "Mail"', "verb": "open", "summary": 'open "Mail"',
                  "reason": "risk 1.00 >= 0.6"})  # fmt: skip
    assert r["approved"] is True and asked == [] and said == []
    # AMA-63: an honest note - never "not risky" beside a vendor score above the threshold
    assert audit.rows[-1]["status"] == "approved" and audit.rows[-1]["note"].startswith("vendor flag only")
    r = ctl.hook({"kind": "confirm", "line": "click #4", "verb": "click", "summary": 'click #4 (button "Send")'})
    assert r["approved"] is False and len(asked) == 1


def test_every_policy_still_asks_for_everything(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, policy="every")
    asked: list[dict] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "confirm"
    assert ctl.hook({"kind": "confirm", "line": 'open "Mail"', "verb": "open"})["approved"] is True
    assert len(asked) == 1


# --- 6. the result is said only after the task finished ----------------------------------------------------


def test_direct_route_and_result_lines(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, _e, said, sh = make(blockfile, tmp_path)
    assert ctl.direct_ok(f"{OPEN_ZH}{NOTE_ZH}") and ctl.direct_ok("open Notes")
    assert not ctl.direct_ok("write a new note saying hi")  # needs the model: goes through the chat turn
    assert not ctl.direct_ok("hello there")
    assert ctl.run_and_report("open Notes")["ok"] and said == [LINE_SCREEN_DONE]
    said.clear()
    sh.fail_on = "press"
    assert not ctl.run_and_report("press cmd+t")["ok"] and said == [LINE_SCREEN_FAILED]


def test_refused_task_says_only_the_lock_line(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, _e, said, _sh = make(blockfile, tmp_path, phase="locked")
    assert not ctl.run_and_report("open Steam")["ok"]
    assert said == [LINE_LOCK_REFUSED]


def test_denied_card_says_no_failure_line(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, _e, said, _sh = make(blockfile, tmp_path)
    ctl.confirm_fn = lambda a: "deny"
    assert not ctl.run_and_report("press delete")["ok"]
    assert LINE_SCREEN_FAILED not in said and LINE_SCREEN_DONE not in said


def _service(screen: Any) -> Any:
    from core.dialogue.service import DialogueService

    submitted: list[str] = []
    recorded: list[tuple] = []
    svc = DialogueService("core")
    svc.loop = SimpleNamespace(gate=SimpleNamespace(pending=None, record=lambda *a: recorded.append(a)),
                               submit=lambda t, *a: submitted.append(t) or SimpleNamespace(id="t1"))  # fmt: skip
    svc.screen = screen  # type: ignore[attr-defined]
    return svc, submitted, recorded


def test_service_runs_a_direct_request_without_the_model() -> None:
    runs: list[str] = []
    screen = SimpleNamespace(busy=lambda: False, direct_ok=lambda t: t.startswith("open"),
                             run_and_report=lambda t: runs.append(t) or {"ok": True})  # fmt: skip
    svc, submitted, recorded = _service(screen)
    assert svc.turn({"text": "open Notes"}) == (200, {"ok": True, "screen_answered": True})
    for _ in range(50):
        if recorded:
            break
        time.sleep(0.01)
    assert runs == ["open Notes"] and submitted == [] and recorded[0][2] == "direct"
    assert svc.turn({"text": "hello"})[1]["turn_id"] == "t1" and submitted == ["hello"]
    assert svc.chat({"text": "open Mail"})[1]["screen_answered"] is True


def test_state_note_for_screen_requests() -> None:
    assert "screen_task" in SCREEN_PENDING_NOTE and "done" in SCREEN_PENDING_NOTE
