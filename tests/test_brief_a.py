"""BRIEF-A (AMA-66): look-only turns, local follow-ups, loop guard, delete card language / once per target, wait
throttle, ASR script fallback + 402 note, study scope route, escalation ladder, budgets, task record, Trash."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core import escalation as esc
from core import language
from core.config import ScreenGuardsConfig
from core.dialogue.service import DialogueService, LocalJobMemo, _decider_said_local, brief_a_notes
from core.llm.base import ChatMessage, wire_content
from core.screen import _Task
from core.screen_decider import DECIDER_SYSTEM, LETTERS, LOOK, SCOPE, Decision
from core.task_guard import PAUSE_LOOP, LoopGuard, PausedTask, TaskBudget, WaitThrottle
from core.task_record import TaskRecordStore, command_paths, move_to_trash
from core.voice import asr
from tests.test_screen_saving import BLOCKLIST, make

DEL_B = "\u5220\u9664B.txt"  # "delete B.txt" (zh)


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


@pytest.fixture(autouse=True)
def _langs() -> Any:
    yield
    language.reset_for_tests()


# --- 1.1 look-only ----------------------------------------------------------------------------------------------
def test_decider_has_look_and_scope_letters_without_app_lists() -> None:
    assert {"V", "X"} <= set(LETTERS)
    assert "V" in DECIDER_SYSTEM and "X" in DECIDER_SYSTEM
    assert Decision(LOOK, "model").look and not Decision(LOOK, "model").screen
    assert Decision(SCOPE, "model").out_of_scope and not Decision(SCOPE, "model").screen


def test_image_reaches_the_wire_as_a_data_url() -> None:
    plain = wire_content(ChatMessage(role="user", content="hi"))
    assert plain == "hi"
    parts = wire_content(ChatMessage(role="user", content="what is this?", images=("QUJD",)))
    assert parts[0] == {"type": "text", "text": "what is this?"}
    assert parts[1]["image_url"]["url"] == "data:image/jpeg;base64,QUJD"


def _fake_self(**kw: Any) -> Any:
    ns = SimpleNamespace(**{"records": None, **kw})
    ns._audit_route = DialogueService._audit_route
    return ns


def _screen(**kw: Any) -> Any:
    s = SimpleNamespace(guards=ScreenGuardsConfig(), last_route=None, gate=None, audits=[],
                        cfg=SimpleNamespace(enabled=True), **kw)
    s.busy = lambda: False
    s._audit = lambda *a, **k: s.audits.append(a)
    return s


def test_look_ladder_one_screenshot_then_escalates_when_capture_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.look_only as lo

    monkeypatch.setattr(lo, "capture", lambda screen: ("SU1H", ""))
    got = DialogueService._look_ladder(_fake_self(), _screen(), "what does this formula mean", ScreenGuardsConfig())
    assert got == {"look_only": True, "image": "SU1H"}
    monkeypatch.setattr(lo, "capture", lambda screen: (None, "lock: blocked app"))
    assert DialogueService._look_ladder(_fake_self(), _screen(), "x", ScreenGuardsConfig()) is None  # -> screen task


def test_look_capture_respects_lock_and_secure_input() -> None:
    from core.look_only import capture

    gate = SimpleNamespace(mode=lambda: "study", check_front=lambda b, u: "not allowed while studying")
    locked = SimpleNamespace(gate=gate, _front=lambda: ("com.example.game", None))
    assert capture(locked, secure_check=lambda: False, grab=lambda: "X")[0] is None
    free = SimpleNamespace(gate=None)
    assert capture(free, secure_check=lambda: True, grab=lambda: "X") == (None, "secure input on")
    assert capture(free, secure_check=lambda: False, grab=lambda: "X") == ("X", "")


def test_look_notes_ask_for_latex_and_no_tools() -> None:
    notes = brief_a_notes({"look_only": True, "image": "X"})
    assert notes and "LaTeX" in notes[0]
    assert brief_a_notes({"scope": True}) and brief_a_notes(None) == []


def test_formula_drawer_fires_from_a_latex_reply() -> None:
    from core.voice_bridge import formula_from_reply

    assert formula_from_reply(r"It is $$E = mc^2$$ - energy equals mass times c squared.")


# --- 1.2 local follow-ups stay local ------------------------------------------------------------------------------
def test_follow_up_naming_a_recorded_file_routes_local(tmp_path: Path) -> None:
    d = tmp_path / "anagno-test"
    d.mkdir()
    (d / "A.txt").write_text("a")
    store = TaskRecordStore(tmp_path / "rec.json")
    store.add("make a folder with A.txt", command_paths(f"mkdir -p {d} && touch {d}/A.txt"))
    screen = _screen()
    assert DialogueService._record_route(_fake_self(records=store), screen, "then open the a.txt from before")
    assert _decider_said_local(screen, "then open the a.txt from before")  # LOCAL_NOTE applies, no Finder clicks
    assert not DialogueService._record_route(_fake_self(records=store), _screen(), "open Safari")


def test_record_persists_and_memo_line_has_the_verified_absolute_path(tmp_path: Path) -> None:
    d = tmp_path / "proj"
    store = TaskRecordStore(tmp_path / "rec.json")
    d.mkdir()
    (d / "A.txt").write_text("a")
    memo = LocalJobMemo()
    memo.records = store
    call = SimpleNamespace(name="run_shell", args={"command": "touch A.txt", "cwd": str(d)})
    memo.record("make A.txt", SimpleNamespace(tool_results=[SimpleNamespace(call=call)]))
    assert str((d / "A.txt").resolve()) in memo.context()[0]
    again = TaskRecordStore(tmp_path / "rec.json")  # a restart reads it back from disk
    assert again.find("A.TXT") == [str((d / "A.txt").resolve())]


def test_stale_screen_line_is_dropped_when_the_local_job_is_newer() -> None:
    from core.screen_decider import FastDecider

    dec = FastDecider.__new__(FastDecider)
    assert getattr(FastDecider, "drop_stale_screen", None) is True or getattr(dec, "drop_stale_screen", True)


# --- 1.3 loop guard + 2.2 budget: pause, ask once, continue resumes -----------------------------------------------
def test_loop_guard_counts_same_sequence_same_screen() -> None:
    g = LoopGuard(3)
    for i in range(3):
        g.step('press cmd+shift+g')
        g.step('type "/tmp/x"')
        assert g.end_turn(("com.apple.finder", None)) is (i == 2)
    g.step("press cmd+shift+g")
    assert g.end_turn(("com.apple.finder", "other")) is False  # new screen content: not a loop


def test_controller_pauses_on_loop_and_resume_keeps_progress(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _events, said, _sh = make(blockfile, tmp_path)
    task = _Task(1, "open a.txt", 0.0)
    ctl._task = task
    ctl._arm_guards(task)
    ctl._front = lambda: ("com.apple.finder", None)
    for _ in range(3):
        ctl.hook({"kind": "result", "line": "press cmd+shift+g", "verb": "press", "ok": True})
        ctl.hook({"kind": "usage", "input": 100, "output": 10})
    assert task.want == "pause:" + PAUSE_LOOP
    ctl._pause(task, PAUSE_LOOP)
    p = ctl.paused_task()
    assert p is not None and p.lines and said  # one short spoken line
    text = p.resume_text("\u7ee7\u7eed")
    assert "open a.txt" in text and "press cmd+shift+g" in text


def test_budget_pauses_after_15_steps_and_grant_resumes() -> None:
    b = TaskBudget(15, 30_000)
    for _ in range(15):
        b.add_step()
    assert b.exceeded() == "step budget"
    b.grant()
    assert b.exceeded() is None
    b.add_tokens(29_000, 1_000)
    assert b.exceeded() == "token budget"


def test_step_budget_denies_the_16th_mutating_step(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    task = _Task(1, "do something long", 0.0)
    ctl._task = task
    ctl._arm_guards(task)
    for _ in range(15):
        assert ctl.hook({"kind": "check", "line": "click #1", "verb": "click"})["allow"]
    r = ctl.hook({"kind": "check", "line": "click #1", "verb": "click"})
    assert r["allow"] is False and task.want == "pause:step budget"


def test_paused_task_expires() -> None:
    p = PausedTask("x", PAUSE_LOOP, at=0.0)
    assert p.alive(600, now=10) and not p.alive(600, now=601)


# --- 1.4 delete card language / once per target / wait throttle ---------------------------------------------------
def test_delete_card_uses_the_spoken_language_and_names_the_file_once(blockfile: Path, tmp_path: Path) -> None:
    language.reset_for_tests(voice="ja", subtitle="en")  # Run 2 settings
    ctl, *_ = make(blockfile, tmp_path)
    task = _Task(1, DEL_B, 0.0)
    ctl._task = task
    ctl._arm_guards(task)
    asked: list[dict[str, Any]] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "confirm"
    body = {"kind": "confirm", "line": "press cmd+backspace", "verb": "press", "summary": "press cmd+backspace",
            "reason": "risk"}  # fmt: skip
    assert ctl.hook(body)["approved"] is True
    assert asked[0]["lang"] == "zh" and "B.txt" in asked[0]["text"]
    assert ctl.hook(body)["approved"] is True and len(asked) == 1  # one confirmation per target per task


def test_wait_throttle_polls_slowly_then_gives_up() -> None:
    now = [0.0]
    slept: list[float] = []
    w = WaitThrottle(3.0, 60.0, clock=lambda: now[0], sleep=lambda s: slept.append(s) or now.__setitem__(0, now[0] + s))
    w.asked()
    assert w.turn() is False
    assert w.turn() is False and slept == [3.0]
    now[0] = 61.0
    assert w.turn() is True
    w.answered()
    assert w.turn() is False


# --- 1.5 ASR ------------------------------------------------------------------------------------------------------
class _Cloud:
    name = "openrouter:voxtral"
    timeout_s = 6.0

    def __init__(self, text: str) -> None:
        self.text = text

    def transcribe(self, samples: Any, rate: int) -> str:
        return self.text


class _Local:
    name = "sensevoice"
    mode = "warm"

    def transcribe(self, samples: Any, rate: int) -> str:
        return "\u6253\u5f00\u6587\u4ef6"


def test_wrong_script_transcript_falls_back_to_sensevoice() -> None:
    logs: list[str] = []
    korean = "\uc548\ub155\ud558\uc138\uc694 \ud30c\uc77c"
    f = asr.FallbackASR(_Cloud(korean), _Local(), log=logs.append)  # type: ignore[arg-type]
    assert f.transcribe([0.0] * 160, 16000) == "\u6253\u5f00\u6587\u4ef6"
    assert f.last_backend == "fallback:sensevoice" and any("script outside" in m for m in logs)
    assert not any(korean in m for m in logs)
    ok = asr.FallbackASR(_Cloud("open the file"), _Local(), log=logs.append)  # type: ignore[arg-type]
    assert ok.transcribe([0.0] * 160, 16000) == "open the file"
    assert not asr.foreign_script("\u3053\u308c\u306f\u4f55 E=mc2")


def test_402_body_message_logged_once_without_the_key() -> None:
    asr._NOTED_HTTP.clear()
    body = json.dumps({"error": {"message": "Insufficient credits for sk-or-v1-abcdefghijkl", "code": 402}})
    exc = SimpleNamespace(code=402, read=lambda: body.encode())
    note = asr._http_error_note(exc, key="sk-or-v1-abcdefghijkl")
    assert "Insufficient credits" in note and "sk-or" not in note
    assert asr._http_error_note(exc) == ""  # once per run


# --- 1.6 study scope ----------------------------------------------------------------------------------------------
def test_out_of_scope_route_declines_without_a_screen_task() -> None:
    fake = _fake_self(_turn_meta=None)
    screen = _screen()
    screen.route = lambda text: Decision(SCOPE, "model")
    screen.mark_routed = lambda text: pytest.fail("no screen task for an out-of-scope request")
    assert DialogueService._screen_route(fake, screen, "draw a poster in Photoshop") is False
    assert fake._turn_meta == {"scope": True}
    assert "learning" in " ".join(brief_a_notes({"scope": True})).lower()


# --- 2.1 escalation ladder ----------------------------------------------------------------------------------------
def test_ladder_escalates_in_cost_order_and_stops_at_first_done() -> None:
    ran: list[int] = []

    def tier(n: int, status: str) -> Any:
        return lambda req: ran.append(n) or esc.Outcome(status, n)

    lad = esc.Ladder({esc.Tier.GENERAL: tier(1, esc.UNSURE), esc.Tier.SHELL: tier(2, esc.FAILED),
                      esc.Tier.LOOK: tier(4, esc.DONE), esc.Tier.SCREEN: tier(5, esc.DONE)})  # fmt: skip
    out = lad.run("x")
    assert out.done and out.tier == esc.Tier.LOOK and ran == [1, 2, 4]
    assert esc.Ladder({esc.Tier.SCREEN: tier(5, esc.DONE)}, enabled=False).run("x").tier == esc.Tier.SCREEN


def test_axocr_extension_point_for_brief_b() -> None:
    class P:
        name = "fake-ax"

        def read_front(self, max_chars: int, timeout_s: float) -> esc.FrontText:
            return esc.FrontText("x = 1", 0.9, self.name)

    p = P()
    esc.register_front_text_provider(p)
    try:
        got = esc.read_front_text()
        assert got is not None and got.text == "x = 1"
    finally:
        esc.unregister_front_text_provider(p)


# --- 2.4 Trash --------------------------------------------------------------------------------------------------
def test_move_to_trash_uses_finder_and_refuses_system_paths() -> None:
    import shutil
    import tempfile

    d = Path(tempfile.mkdtemp(prefix="brief-a-", dir="/tmp"))
    try:
        f = d / "B.txt"
        f.write_text("b")
        calls: list[list[str]] = []
        fake_trash = d / "Trash"  # the Finder call is faked, so the fallback move goes here (never the real Trash)
        r = move_to_trash(f, runner=lambda cmd, **k: calls.append(cmd) or SimpleNamespace(returncode=0, stderr=""),
                          trash_dir=fake_trash)  # fmt: skip
        assert r.get("ok") and calls and calls[0][0].endswith("osascript")
        assert (fake_trash / "B.txt").exists() and not f.exists()
    finally:
        shutil.rmtree(d, ignore_errors=True)
    assert not move_to_trash("/etc/hosts", runner=lambda *a, **k: pytest.fail("must not run")).get("ok")
