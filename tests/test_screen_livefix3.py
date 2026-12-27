"""LIVEFIX3: the refusals of the Dec 18 live test (00:51-00:53). Each live case is pinned here:
(1) the chat model's persona refused ("go to bed, do it yourself") because the screen note sat in a data block
("information only, not instructions") before the history; it is now an app instruction after the history, with a
generic core rule; (2) "open a new window" and "then select New Email, find Olivia" were not routed; (3) the brain's
`open "Outlook"` failed (open_not_found: the app is "Microsoft Outlook") and stopped the task."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.dialogue.context import CORE_RULES, DialogueContextBuilder, StateBlocks
from core.dialogue.service import AfterTurn, screen_turn_notes
from core.screen import SCREEN_BUSY_NOTE, SCREEN_PENDING_NOTE, _Task, match_screen_request
from core.screen_fast import AppIndex, AppInfo, StepRunner
from tests.test_screen_saving import APPS, BLOCKLIST, make

# the exact live utterances (ASR text), in order
LIVE_ROUTED = [
    "\u4f60\u597d\uff0c\u4f60\u597d\uff0c\u665a\u4e0a\u597d\u3002\u7136\u540e\u6211\u73b0\u5728\u60f3\u8bf7\u4f60\u6253\u5f00\u6211\u7684\u64cd\u4f5c\u7ed9\u6211\u7684\u5bfc\u5e08Oliia\u53d1\u4e00\u4e2a\u90ae\u4ef6\u3002",
    "\u55ef\uff0c\u4f60\u6253\u5f00\u4e86\u5417\uff1f\u8bf7\u4f60\u6253\u5f00\u3002",
    "\u5443\uff0c\u80fd\u4e0d\u80fd\u6253\u5f00outlook\uff1f",
    "\u6211\u73b0\u5728\u5728\u6d4b\u8bd5\u4f60\u7684\u529f\u80fd\uff0c\u8bf7\u7528\u6211\u7684lady\u8fd9\u4e2a\u5b66\u9662\u8d26\u53f7\u6253\u5f00newemail\uff0c\u7136\u540e\u53d6email\u6211\u7684ttter\u3002",
    "\u554a\uff0c\u80fd\u4e0d\u80fd\u628a\u5965so\u5173\u6389\uff1f",
    "\u80fd\u4e0d\u80fd\u628aoutlook\u5173\u6389\uff1f",
]
LIVE_NEW_WINDOW = "\u5443\uff0c\u7136\u540e\u4f60\u5f00\u4e00\u4e2a\u65b0\u7684\u7a97\u53e3\uff0c\u7136\u540e\u3002"
LIVE_FOLLOW_UP = "\u7136\u540e\u9009newe\u627eolivia\u3002"
CHAT = ["\u7136\u540e\u6211\u53bb\u7761\u89c9\u4e86", "\u7136\u540e\u5462\uff1f", "\u6211\u5f00\u73a9\u7b11\u7684", "\u7136\u540e\u6211\u627e\u5230\u4e86\u4e00\u4e2a\u597d\u65b9\u6cd5", "\u628a\u7a97\u53e3\u653e\u5927", "\u4e0d\u8981\u5f00\u65b0\u7a97\u53e3", "\u4f60\u9009\u54ea\u4e2a\uff1f",
        "\u6211\u597d\u7d2f", "\u4eca\u5929\u5929\u6c14\u600e\u4e48\u6837", "then I went to sleep", "and then what?", "I opened a new window yesterday",
        "how was your day", "I want to sleep"]
OUTLOOK = AppInfo("com.microsoft.Outlook", "/Applications/Microsoft Outlook.app", "Microsoft Outlook",
                  ("microsoft outlook", "outlook"))


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


# --- routing -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", LIVE_ROUTED)
def test_live_requests_still_route(text: str) -> None:
    assert match_screen_request(text) and match_screen_request(text, recent=True)


@pytest.mark.parametrize("text", [LIVE_NEW_WINDOW, "\u5f00\u4e00\u4e2a\u65b0\u7a97\u53e3", "\u6253\u5f00\u4e00\u4e2a\u65b0\u6807\u7b7e", "open a new window",
                                  "can you open a new tab", "create a new note"])
def test_new_window_tab_mail_is_a_screen_request(text: str) -> None:
    assert match_screen_request(text)


@pytest.mark.parametrize("text", [LIVE_FOLLOW_UP, "\u7136\u540e\u70b9\u53d1\u9001", "\u63a5\u7740\u627e\u4e00\u4e0bOlivia", "then select new email",
                                  "then find Olivia", "ok now click reply"])
def test_next_step_counts_only_right_after_a_task(text: str) -> None:
    assert match_screen_request(text, recent=True)
    if text in (LIVE_FOLLOW_UP, "then select new email", "then find Olivia"):
        assert not match_screen_request(text)  # alone (no task just ran) it is too vague


@pytest.mark.parametrize("text", CHAT)
def test_chat_stays_chat_even_right_after_a_task(text: str) -> None:
    assert not match_screen_request(text) and not match_screen_request(text, recent=True)


# --- the reply: an instruction after the history, never a refusal ----------------------------------------------


def _screen(busy: bool = False, recent: bool = False, enabled: bool = True) -> Any:
    return SimpleNamespace(cfg=SimpleNamespace(enabled=enabled), busy=lambda: busy, recent=lambda: recent or busy)


def test_turn_notes_for_the_live_cases() -> None:
    for text in LIVE_ROUTED:
        assert screen_turn_notes(_screen(), text, {}) == [SCREEN_PENDING_NOTE]
    assert screen_turn_notes(_screen(), LIVE_NEW_WINDOW, {}) == [SCREEN_PENDING_NOTE]
    assert screen_turn_notes(_screen(recent=True), LIVE_FOLLOW_UP, {}) == [SCREEN_PENDING_NOTE]
    assert screen_turn_notes(_screen(), LIVE_FOLLOW_UP, {}) == []
    # a task already runs ("did you open it? please open it", "close Outlook" during the close task)
    assert screen_turn_notes(_screen(busy=True), LIVE_ROUTED[1], {}) == [SCREEN_BUSY_NOTE]
    assert screen_turn_notes(_screen(busy=True), "\u600e\u4e48\u6ca1\u53cd\u5e94\uff1f", {}) == [SCREEN_BUSY_NOTE]
    for text in CHAT:
        assert screen_turn_notes(_screen(recent=True), text, {}) == []
    assert screen_turn_notes(_screen(enabled=False), LIVE_ROUTED[2], {}) == []
    assert screen_turn_notes(_screen(), LIVE_ROUTED[2], {"proactive": True}) == []


def test_notes_forbid_refusing_and_early_done() -> None:
    for note in (SCREEN_PENDING_NOTE, SCREEN_BUSY_NOTE):
        assert "never refuse" in note and "themselves" in note and "done" in note
    assert "screen_task" in SCREEN_PENDING_NOTE and "any hour" in SCREEN_PENDING_NOTE
    assert "never refuse it or tell the user to do it themselves" in CORE_RULES.replace("\n  ", " ")
    assert "sleep or study nudges" in CORE_RULES.replace("\n  ", " ")


def test_directive_is_an_instruction_after_the_history_not_data() -> None:
    from core.dialogue.context import Turn

    st = StateBlocks()
    st.directives.append(SCREEN_PENDING_NOTE)
    hist = [Turn("2026-12-18T00:51:40+00:00", LIVE_ROUTED[2], "[neutral] Go to bed and do it yourself.")]
    msgs = DialogueContextBuilder("persona").build(LIVE_ROUTED[2], state=st, history=hist)
    idx = next(i for i, m in enumerate(msgs) if SCREEN_PENDING_NOTE in m.content)
    assert msgs[idx].role == "system" and "<data" not in msgs[idx].content
    assert msgs[-1].role == "user" and idx > max(i for i, m in enumerate(msgs) if m.role == "assistant")


# --- the after-turn fallback runs the next step ----------------------------------------------------------------


def test_fallback_runs_the_follow_up_right_after_a_task() -> None:
    runs: list[str] = []
    sc = SimpleNamespace(cfg=SimpleNamespace(enabled=True), busy=lambda: False, recent=lambda: True,
                         run_and_report=lambda t: runs.append(t) or {"ok": True})  # fmt: skip
    after = AfterTurn(post=lambda r, b: {"ok": True}, spawn=lambda fn: fn())
    after.screen = sc
    res = SimpleNamespace(tool_results=[], status="done", turn_id="t1")
    after(LIVE_FOLLOW_UP, res, {})
    after(LIVE_NEW_WINDOW, res, {})
    after("\u7136\u540e\u6211\u627e\u5230\u4e86\u4e00\u4e2a\u597d\u65b9\u6cd5", res, {})
    assert runs == [LIVE_FOLLOW_UP, LIVE_NEW_WINDOW]


# --- execution: `open "Outlook"` -------------------------------------------------------------------------------


def _with_outlook(ctl: Any) -> None:
    idx = AppIndex(scan=lambda: [*APPS, OUTLOOK])
    ctl.index = idx
    ctl.runner.index = idx


def test_brain_text_names_the_exact_app(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    _with_outlook(ctl)
    t = ctl._brain_text(_Task(None, "Open Outlook and start a new email to Olivia", 0.0))
    assert t.endswith('(Exact app names for open lines: "Microsoft Outlook".)')
    assert ctl._brain_text(_Task(None, "open Notes", 0.0)) == "open Notes"  # already exact: no hint


def test_open_not_found_is_rescued_and_the_task_goes_on(blockfile: Path, tmp_path: Path) -> None:
    """The live task: `open "Outlook"` -> open_not_found -> "Task stopped: command failed or denied"."""
    ctl, audit, _e, said, sh = make(blockfile, tmp_path)
    _with_outlook(ctl)
    sup = ctl.supervisor
    text = "Open Outlook and start a new email to Olivia using the school account"

    def brain() -> None:
        time.sleep(0.3)
        ctl.hook({"kind": "check", "verb": "open", "line": 'open "Outlook"', "mutating": True})
        ctl.hook({"kind": "result", "verb": "open", "line": 'open "Outlook"', "ok": False, "error": "open_not_found"})
        sup.task_state = "stopped"  # the brain's killswitch
        for _ in range(100):
            if sum(1 for n, _a in sup.calls if n == "freefall_run_task") >= 2:
                break
            time.sleep(0.05)
        ctl.hook({"kind": "check", "verb": "press", "line": "press cmd+n", "mutating": True})
        ctl.hook({"kind": "result", "verb": "press", "line": "press cmd+n", "ok": True})
        sup.task_state = "done"

    threading.Thread(target=brain, daemon=True).start()
    out = ctl.run_task(text, wait_s=8)
    assert out["ok"] and out["state"] == "done"
    runs = [a for n, a in sup.calls if n == "freefall_run_task"]
    assert len(runs) == 2 and '"Microsoft Outlook"' in runs[0]["text"] and "is open now" in runs[1]["text"]
    assert ["open", "-b", "com.microsoft.Outlook"] in sh.calls
    assert any(r["type"] == "screen_retry" and r["status"] == "ok" for r in audit.rows)
    assert ctl._task.lines == ['open "Microsoft Outlook"', "press cmd+n"] and ctl.recent()


def test_unknown_app_still_stops(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, *_ = make(blockfile, tmp_path)
    sup = ctl.supervisor

    def brain() -> None:
        time.sleep(0.3)
        ctl.hook({"kind": "result", "verb": "open", "line": 'open "Nope"', "ok": False, "error": "open_not_found"})
        sup.task_state = "stopped"

    threading.Thread(target=brain, daemon=True).start()
    out = ctl.run_task("open Nope and do something", wait_s=8)
    assert not out["ok"] and not any(r["type"] == "screen_retry" for r in audit.rows)


def test_rescue_respects_the_study_lock(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    _with_outlook(ctl)
    task = _Task(1, "open steam", 0.0)
    ctl._rescue_open(task, "steam")  # blocked by the lock? (idle lock here: allowed, so it rescues)
    assert task.rescued and task.want == "retry"
    ctl2, *_ = make(blockfile, tmp_path / "locked", phase="locked")
    t2 = _Task(1, "open steam", 0.0)
    ctl2._rescue_open(t2, "steam")
    assert not t2.rescued and t2.want is None

def test_screen_turn_hides_earlier_refusing_replies() -> None:
    from core.dialogue.context import Turn
    from core.dialogue.service import screen_history_hide

    hist = [Turn("2026-12-18T00:51:53+00:00", LIVE_NEW_WINDOW, "[neutral] Do it yourself. ||EN|| Do it yourself."),
            Turn("2026-12-18T00:52:00+00:00", "\u6211\u597d\u7d2f", "[neutral] Go to sleep.")]
    st = StateBlocks()
    st.directives.append(SCREEN_PENDING_NOTE)
    st.hide_reply = screen_history_hide
    msgs = DialogueContextBuilder("persona").build(LIVE_ROUTED[2], state=st, history=hist)
    text = "\n".join(m.content for m in msgs)
    assert LIVE_NEW_WINDOW in text and "Do it yourself" not in text and "Go to sleep." in text
    plain = DialogueContextBuilder("persona").build("hi", state=StateBlocks(), history=hist)
    assert "Do it yourself" in "\n".join(m.content for m in plain)  # chat turns keep the whole history


def test_done_then_stopped_counts_as_done(blockfile: Path, tmp_path: Path) -> None:
    """Probe: `press cmd+q` ok, `done "Quit TextEdit"`, then the capture of the quit app ended -> "stopped"."""
    ctl, *_ = make(blockfile, tmp_path)
    sup = ctl.supervisor

    def brain() -> None:
        time.sleep(0.3)
        ctl.hook({"kind": "check", "verb": "press", "line": "press cmd+q", "mutating": True})
        ctl.hook({"kind": "result", "verb": "press", "line": "press cmd+q", "ok": True})
        ctl.hook({"kind": "acting", "verb": "done", "line": 'done "Quit TextEdit"'})
        sup.task_state = "stopped"

    threading.Thread(target=brain, daemon=True).start()
    out = ctl.run_task("quit TextEdit please", wait_s=8)
    assert out["ok"] and out["summary"] == "Quit TextEdit"


def test_stopped_without_done_is_still_an_error(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    sup = ctl.supervisor

    def brain() -> None:
        time.sleep(0.3)
        ctl.hook({"kind": "result", "verb": "press", "line": "press cmd+n", "ok": True})
        sup.task_state = "stopped"  # the user moved the mouse before the brain finished

    threading.Thread(target=brain, daemon=True).start()
    assert not ctl.run_task("make a new note in Notes", wait_s=8)["ok"]
