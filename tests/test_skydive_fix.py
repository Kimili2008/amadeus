"""SKYDIVE-FIX: screen-control parity fixes from the 2026-12-18 09:58-10:00 Chess logs.

(a) replace vs queue on a running / stuck task, (b) the no-progress bail and click fallback, (c) the macOS drag
event sequence (Freefall patch), (d) the honest in-progress ack. Every shell and model here is a fake."""

from __future__ import annotations

import importlib
import sys
import time
from pathlib import Path

import pytest

from core.dialogue.loop import DialogueLoop
from core.llm.fake import FakeLLM
from core.screen import LINE_SCREEN_FAILED, LINE_SCREEN_WORKING, QUEUED_NOTE, SCREEN_ROUTED_NOTE, claims_done
from core.screen_decider import wants_queue
from tests.test_dialogue_core import Env
from tests.test_speedfix import _start_model, blockfile, make, wait_for  # noqa: F401 - fixture

ROOT = Path(__file__).resolve().parents[1]
VENDOR_SRC = ROOT / "data" / "vendor" / "freefall" / "src"
# the live turns (audit 09:58:41-09:59:58)
TASK3 = "Okay, so move the white saying and win black."
NUDGE1 = "Can you move white pieces."
NUDGE2 = "Come on. Just play the classic opening."
NUDGE3 = "Okay, when black move the right."
BAD_ACK = ("\u305d\u306e\u624b\u306f\u3082\u3046\u6253\u305f\u308c\u3066\u3044\u308b\u308f\u3002 ||EN|| "
           "That move has already been played, so pay a bit more attention to the screen movements.")
THEN_ZH = "\u7136\u540e\u6253\u5f00\u90ae\u4ef6"  # "then open mail"


def _ask(ctl, words: str) -> dict:
    ctl.note_utterance(words)
    return ctl.run_task(words)


def _drag(ctl, x: float, y: float, line: str = "drag 614 532 614 470") -> None:
    ctl.hook({"kind": "acting", "verb": "drag", "line": line, "x": x, "y": y})


# --- (a) replace vs queue -----------------------------------------------------------------------------------


@pytest.mark.parametrize("words", [NUDGE1, NUDGE2, NUDGE3])
def test_nudges_and_corrections_go_to_the_running_task(blockfile: Path, tmp_path: Path, words: str) -> None:
    # AMA-63: THIN-FREEFALL A9 - a nudge is passed to the running task (never replaces or restarts it)
    ctl, audit, said, _sh = make(blockfile, tmp_path, wait=0.05)
    assert _start_model(ctl, TASK3)["state"] == "running"
    old = ctl._task
    out = _ask(ctl, words)
    assert out["state"] != "queued" and not ctl._queue  # never parked behind the running task
    assert not old.done.is_set() and ctl._task is old
    assert not any(r["type"] == "screen_stop" and r["params"].get("reason") == "replaced" for r in audit.rows)


@pytest.mark.parametrize("words", ["then write a note about it in Notes", "After that, open Mail",
                                   "Can you also open Safari", "When you're done, open Mail", THEN_ZH])
def test_chained_requests_still_queue(blockfile: Path, tmp_path: Path, words: str) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, TASK3)
    old = ctl._task
    out = _ask(ctl, words)
    assert out["state"] == "queued" and out["note"] == QUEUED_NOTE and out["position"] == 1
    assert not old.done.is_set() and ctl._task is old


def test_a_separate_app_job_queues_and_an_explicit_cancel_replaces(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, "write a shopping list in Notes")
    old = ctl._task
    assert _ask(ctl, "search for cats in Safari")["state"] == "queued"  # names another app: a separate job
    assert _ask(ctl, "cancel that and search for dogs in Safari")["state"] != "queued"
    assert old.done.is_set() and old.stop_reason == "replaced" and not ctl._queue


def test_a_queued_request_is_never_announced_as_failed(blockfile: Path, tmp_path: Path) -> None:
    ctl, _audit, said, _sh = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, TASK3)
    ctl.note_utterance("then open Mail")
    out = ctl.run_and_report("then open Mail")
    assert out["state"] == "queued" and LINE_SCREEN_FAILED not in said


def test_queue_off_never_queues(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    ctl.engine.values["queue"] = False
    _start_model(ctl, TASK3)
    old = ctl._task
    # AMA-63: THIN-FREEFALL A9 - with no queue the words go to the running task; only "instead / cancel" replaces
    assert _ask(ctl, "then open Mail")["state"] != "queued" and not ctl._queue and ctl._task is old


def test_status_question_leaves_the_running_task_alone(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, TASK3)
    old = ctl._task
    out = _ask(ctl, "did you move it?")
    assert out["state"] == "running" and out["task_id"] == old.id and not old.done.is_set()  # it goes on
    # AMA-63: the stuck-goal retry left with the stall detector (THIN-FREEFALL A5)


def test_wants_queue_words() -> None:
    for t in ("then open Mail", "open Notes and then type hi", "afterwards search the news", "queue it: open Mail"):
        assert wants_queue(t), t
    for t in (TASK3, NUDGE1, NUDGE2, NUDGE3, "try again", "what happens next", "instead, open Notes then Mail", ""):
        assert not wants_queue(t), t


# --- (b) no-progress bail and the click fallback ------------------------------------------------------------


# AMA-63: the stall detector, NO_PROGRESS_NOTE / SUMMARY, the click fallback and DRAG_DENY were removed on purpose
# (THIN-FREEFALL A5 / A6), so their 4 tests are gone. Drags are never refused now:


def test_drags_are_never_refused(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path, wait=0.05)
    _start_model(ctl, TASK3)
    for x, y in ((675.4, 585.1), (673.2, 590.6), (673.2, 590.6)):
        _drag(ctl, x, y)
    out = ctl.hook({"kind": "check", "verb": "drag", "line": "drag 616 530 616 470",
                    "args": {"x1": 616, "y1": 530, "x2": 616, "y2": 470}})  # fmt: skip
    assert out["allow"] is True and not ctl._task.done.is_set()


# --- (c) macOS drag: dwell, interpolation, settle --------------------------------------------------------------
# AMA-63: the per-drag `_ensure_focus` was removed on purpose (THIN-FREEFALL A7); its test is gone.


def _vendor_events():
    if not (VENDOR_SRC / "freefall" / "act" / "events.py").is_file():
        pytest.skip("Freefall not installed here")
    sys.path.insert(0, str(VENDOR_SRC))
    try:
        return importlib.import_module("freefall.act.events")
    except ImportError as exc:  # its own dependencies are missing in this venv
        pytest.skip(f"Freefall not importable here ({exc})")
    finally:
        sys.path.remove(str(VENDOR_SRC))


def test_drag_event_sequence_holds_moves_smoothly_and_settles() -> None:
    ev = _vendor_events()
    evs = ev.drag_events(100.0, 100.0, 400.0, 100.0)
    kinds = [e.kind for e in evs]
    assert kinds[:4] == ["mouse_move", "sleep", "mouse_down", "sleep"]  # hover, press, then hold still
    assert 80 <= evs[3].ms <= 120  # the press-and-hold dwell
    drags = [e for e in evs if e.kind == "mouse_drag"]
    assert len(drags) >= 12 and all(kinds[i + 1] == "sleep" for i, k in enumerate(kinds[:-3]) if k == "mouse_drag")
    xs = [e.x for e in drags]
    assert xs == sorted(xs) and xs[-1] == 400.0 and drags[0].x > 100.0  # monotone, ends on the drop point
    assert max(b - a for a, b in zip(xs, xs[1:])) < 40  # small steps, no jump
    assert kinds[-3:] == ["mouse_drag", "sleep", "mouse_up"] and evs[-2].ms >= 50  # settle, then let go
    assert evs[-1].x == 400.0 and evs[-1].y == 100.0
    short = [e for e in ev.drag_events(0, 0, 10, 0) if e.kind == "mouse_drag"]
    long = [e for e in ev.drag_events(0, 0, 3000, 0) if e.kind == "mouse_drag"]
    assert ev.DRAG_STEPS_MIN + 1 == len(short) and len(long) == ev.DRAG_STEPS_MAX + 1


def test_freefall_patch_carries_the_drag_fix() -> None:
    patch = (ROOT / "scripts" / "freefall-amadeus.patch").read_text(encoding="utf-8")
    assert "def drag_events(" in patch and "DRAG_DWELL_MS = 100" in patch and "DRAG_SETTLE_MS" in patch
    # AMA-63: the progress hook and the click-fallback hint left with the stall detector (THIN-FREEFALL A5)


# --- (d) honest in-progress ack -------------------------------------------------------------------------------


def test_claims_done_reads_the_english_subtitle() -> None:
    assert claims_done(BAD_ACK)
    for t in ("x ||EN|| Done.", "x ||EN|| I moved the pawn.", "x ||EN|| It's done.", "I have opened Chess."):
        assert claims_done(t), t
    for t in ("x ||EN|| On it.", "x ||EN|| Working on it.", "x ||EN|| I'll move it now.", "x ||EN|| I've started it.",
              LINE_SCREEN_WORKING, ""):  # fmt: skip
        assert not claims_done(t), t


def test_guard_replaces_an_early_done_claim_only_while_the_action_is_pending(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, _said, _sh = make(blockfile, tmp_path, wait=0.05)
    assert ctl.reply_guard("hi", BAD_ACK) is None  # nothing handed off: chat is left alone
    assert ctl.reply_guard(NUDGE3, BAD_ACK, True) == LINE_SCREEN_WORKING  # the same round calls screen_task
    _start_model(ctl, TASK3)
    assert ctl.reply_guard(NUDGE3, BAD_ACK) == LINE_SCREEN_WORKING
    assert ctl.reply_guard(NUDGE3, "x ||EN|| On it.") is None
    assert any(r["type"] == "screen_ack" and r["status"] == "replaced" for r in audit.rows)
    ctl.supervisor.task_state = "done"
    assert wait_for(lambda: ctl._task.done.is_set())
    ctl.mark_routed(NUDGE3)
    assert ctl.reply_guard(NUDGE3, BAD_ACK) is None  # it really finished: true
    ctl._task.state = "error"
    assert ctl.reply_guard(NUDGE3, BAD_ACK) == ""  # it failed: never claim it (the failed line is said)


def test_dialogue_loop_never_speaks_already_done_before_the_result(tmp_path: Path) -> None:
    env = Env(tmp_path)
    loop: DialogueLoop = env.loop(FakeLLM(["[smug] " + BAD_ACK]))
    loop.reply_guard = lambda text, reply, calling=False: LINE_SCREEN_WORKING if claims_done(reply) else None
    res = loop.run_turn(NUDGE3)
    assert "already" not in res.reply and "Working on it." in res.reply and not res.reply.startswith("[")
    assert res.emotion == "neutral"
    assert any(x["type"] == "reply_guard" for x in env.tool_lines())
    plain = env.loop(FakeLLM(["[happy] Sure. ||EN|| On it."]))
    plain.reply_guard = loop.reply_guard
    assert "On it." in plain.run_turn("move the pawn").reply


def test_routed_note_never_primes_already() -> None:
    assert "already doing" not in SCREEN_ROUTED_NOTE and "NOT finished" in SCREEN_ROUTED_NOTE
