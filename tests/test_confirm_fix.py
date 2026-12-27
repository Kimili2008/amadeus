"""CONFIRM-FIX: a step the brain's gate flagged (risk >= threshold) is never auto-approved under "risky"."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core import language
from core.screen import ScreenController, _Task
from tests.test_screen_saving import BLOCKLIST, make

TASK = "In Finder move the file /tmp/amadeus-confirm-probe.txt to the Trash"


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


@pytest.fixture(autouse=True)
def _langs() -> Any:
    language.reset_for_tests(voice="en", subtitle="en")
    yield
    language.reset_for_tests()


# AMA-63: LIVE-ROUTE (AMA-53) deleted the `flagged=True` branch on purpose: a vendor-flagged step asks only when
# Amadeus's own risky_step says so. In this Trash task a pixel click / drag may be the Trash button: it still asks.
@pytest.mark.parametrize("line,verb", [("click 808 508", "click"), ("drag 10 10 900 700", "drag")])
def test_flagged_step_waits_for_the_card_and_a_no_stops_the_task(blockfile: Path, tmp_path: Path, line: str,
                                                                 verb: str) -> None:  # fmt: skip
    ctl, audit, events, said, _sh = make(blockfile, tmp_path)
    ctl.prefs.policy = "risky"
    task = ctl._task = _Task(1, TASK, 0.0)
    asked: list[dict[str, Any]] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "cancel"
    r = ctl.hook({"kind": "confirm", "line": line, "verb": verb, "summary": line, "reason": "risk 1.00 >= 0.6"})
    assert r == {"approved": False} and len(asked) == 1 and said
    assert any(n == "screen.state" and p.get("state") == "awaiting_confirm" for n, p in events)
    assert task.want == "not confirmed" and task.stop_reason == "not confirmed"
    assert ctl.hook({"kind": "check", "line": "click 1 1", "verb": "click"})["allow"] is False  # no other route


def test_flagged_step_runs_only_on_yes(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    ctl.prefs.policy = "risky"
    ctl._task = _Task(1, TASK, 0.0)
    ctl.confirm_fn = lambda a: "confirm"
    assert ctl.hook({"kind": "confirm", "line": "click 808 508", "verb": "click", "summary": "click 808 508",
                     "reason": "risk 1.00 >= 0.6"}) == {"approved": True}  # fmt: skip
    for outcome in ("timeout", "barge_in", "superseded"):
        ctl._task = _Task(2, TASK, 0.0)
        ctl.confirm_fn = lambda a, o=outcome: o
        assert ctl.hook({"kind": "confirm", "line": "press cmd+delete", "verb": "press", "summary": "",
                         "reason": "risk 1.00 >= 0.6"}) == {"approved": False}  # fmt: skip


def test_no_card_wired_denies(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    ctl.prefs.policy = "risky"
    ctl._task = _Task(1, TASK, 0.0)
    ctl.confirm_fn = None
    assert ctl.hook({"kind": "confirm", "line": "click 1 2", "verb": "click", "reason": "risk 1.00 >= 0.6"}) == {
        "approved": False}


# AMA-63: harmless_step was replaced by risky_step in LIVE-ROUTE (AMA-53); the same steps, read the new way.
@pytest.mark.parametrize("line,verb,task_text,risky", [
    ('open "Mail"', "open", "", False), ('type "hello"', "type", "", False), ("scroll 0 -3", "scroll", "", False),
    ("press cmd+delete", "press", "", True), ('type "hunter2" password', "type", "", True),
    ("press return", "press", "", False), ("press return", "press", "send the reply to Olivia", True),
    ("click 808 508", "click", "", False), ("click 808 508", "click", TASK, True),
])
def test_risky_step(blockfile: Path, tmp_path: Path, line: str, verb: str, task_text: str, risky: bool) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    assert ctl.risky_step(line, line, verb, task_text, "risk 1.00 >= 0.6") is risky


def test_vendor_flag_alone_is_auto_approved_and_logged_honestly(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, *_ = make(blockfile, tmp_path)
    ctl.prefs.policy = "risky"
    ctl._task = _Task(1, "write a new note", 0.0)
    ctl.confirm_fn = lambda a: "cancel"
    assert ctl.hook({"kind": "confirm", "line": "press cmd+n", "verb": "press", "summary": "press cmd+n",
                     "reason": "risk 1.00 >= 0.6"}) == {"approved": True}  # fmt: skip
    row = [r for r in audit.rows if r["type"] == "screen_confirm"][-1]
    assert row["status"] == "approved" and row["note"] != "not risky"  # never "not risky" beside a flagged score
