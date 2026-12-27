"""BRIEF-D: screen.optimization (changed-region pictures, step batches, prompt caching), the 50k default budget, a fresh
budget on resume, and cached-token reporting. The vendor half runs in Freefall's own Python (tests/vendor_checks)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import ScreenConfig, load_config
from core.llm.audit import UsageAudit
from core.llm.base import Usage
from core.llm.providers.openai_compat import _usage
from core.screen import ScreenController, ScreenSupervisor, _Task
from core.task_guard import TaskBudget
from tests.test_screen_saving import BLOCKLIST, make

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "data" / "vendor" / "freefall"
GO_ON = "\u7ee7\u7eed"  # "continue" (zh)


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


def test_patched_brain() -> None:
    """Crop detection, exact coordinate mapping, full-frame fallbacks, batches, early stops, caching (offline)."""
    py = VENDOR / ".venv" / "bin" / "python"
    if not py.is_file():
        pytest.skip("Freefall is not installed")
    env = {k: v for k, v in os.environ.items() if not k.startswith("FREEFALL_") and not k.endswith("_API_KEY")}
    res = subprocess.run([str(py), "-m", "pytest", "-q", "--noconftest", "-p", "no:cacheprovider", "-c", os.devnull,
                          "--rootdir", str(ROOT / "tests" / "vendor_checks"),
                          str(ROOT / "tests" / "vendor_checks" / "brief_d_vendor.py")],
                         capture_output=True, text=True, timeout=180, env={**env, "PYTHONPATH": str(VENDOR / "src")})
    assert res.returncode == 0, res.stdout[-6000:] + res.stderr[-1000:]
    assert int(re.search(r"(\d+) passed", res.stdout).group(1)) >= 38  # type: ignore[union-attr]


# --- switches ------------------------------------------------------------------------------------------------------
def test_defaults_are_on_in_code_and_in_the_shipped_config() -> None:
    for sc in (ScreenConfig(), load_config(ROOT / "config" / "amadeus.yaml", base_dir=ROOT).screen):
        o = sc.optimization
        assert o.delta_screenshot and o.multi_step_batch and o.prompt_caching
        assert (o.max_batch_steps, o.delta_max_area) == (4, 0.45)
        assert (sc.guards.budget_steps, sc.guards.budget_tokens) == (15, 50_000)
    assert (TaskBudget().max_steps, TaskBudget().max_tokens) == (15, 50_000)


@pytest.mark.parametrize("off,key", [("delta_screenshot", "delta"), ("multi_step_batch", "batch"),
                                     ("prompt_caching", "caching")])
def test_each_switch_reaches_only_the_brain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: str, key: str) -> None:
    cfg = ScreenConfig(optimization={off: False}, vendor_dir=str(tmp_path))
    sup = ScreenController(cfg, audit=None, clock=None, base_dir=tmp_path).supervisor
    assert isinstance(sup, ScreenSupervisor)
    seen: dict[str, dict[str, str]] = {}

    def spawn(argv: list[str], env: dict[str, str], name: str) -> Any:
        seen[name] = env
        if name == "client":
            raise OSError("stop here")

    monkeypatch.setattr(sup, "installed", lambda: True)
    monkeypatch.setattr(sup, "_spawn", spawn)
    monkeypatch.setattr(sup, "_wait", lambda ok, s: True)
    monkeypatch.setattr("core.screen._port_open", lambda port: False)
    assert sup.start(wait_s=0.1) is not None
    got = json.loads(seen["brain"]["FREEFALL_AMADEUS_OPT"])
    assert {k: got[k] for k in ("delta", "batch", "caching")} == {k: k != key for k in ("delta", "batch", "caching")}
    assert "FREEFALL_AMADEUS_OPT" not in seen["client"]


# --- budget ---------------------------------------------------------------------------------------------------------
def test_token_budget_pauses_at_50k_and_continue_gives_a_fresh_one(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, *_ = make(blockfile, tmp_path)
    task = _Task(1, "tidy up the canvas", time.monotonic())
    ctl._task = task
    ctl._arm_guards(task)
    ctl.hook({"kind": "result", "line": "click 5 5 left", "verb": "click", "ok": True})
    for _ in range(17):
        ctl.hook({"kind": "usage", "input": 2900, "output": 40, "cached": 1500})
    assert task.want is None and task.budget.tokens == 49_980
    ctl.hook({"kind": "usage", "input": 2900, "output": 40})
    assert task.want == "pause:token budget"
    ctl._pause(task, "token budget")
    row = next(r for r in audit.rows if r["type"] == "screen_paused")
    assert row["params"]["tokens"] == 52_920 and row["params"]["cached"] == 17 * 1500

    ctl.note_utterance(GO_ON)
    ctl.run_task(GO_ON, wait_s=0)
    new = ctl._task
    assert new is not task and "tidy up the canvas" in new.text and GO_ON in new.text
    assert (new.budget.tokens, new.budget.steps, new.budget.exceeded()) == (0, 0, None)
    assert new.lines == ["click 5 5 left"]  # a second pause still lists the first slice's steps
    for _ in range(17):
        ctl.hook({"kind": "usage", "input": 2900, "output": 40})
    assert new.want is None  # a whole new slice, not an immediate second pause

    ctl._pause(new, "token budget")
    again = ctl.paused_task().resume_text(GO_ON)
    assert again.count("[Resumed after a pause") == 1 and "click 5 5 left" in again
    ctl._task = None


# --- reporting ------------------------------------------------------------------------------------------------------
def test_cached_tokens_and_turns_are_audited_only_when_known(blockfile: Path, tmp_path: Path) -> None:
    ctl, audit, *_ = make(blockfile, tmp_path)
    ctl.hook({"kind": "usage", "model": "m", "input": 10, "output": 1, "cached": 0, "cache_write": 8})
    ctl.hook({"kind": "usage", "model": "m", "input": 10, "output": 1})
    ctl.hook({"kind": "turn", "view": "crop", "why": "changed region", "area": 0.2, "steps": 3, "stopped": ""})
    a, b = [r["params"] for r in audit.rows if r["type"] == "screen_usage"]
    assert (a["cached"], a["cache_write"]) == (0, 8) and "cached" not in b
    turn = next(r["params"] for r in audit.rows if r["type"] == "screen_turn")
    assert (turn["view"], turn["area"], turn["steps"]) == ("crop", 0.2, 3)


def test_llm_usage_log_keeps_its_fields_and_adds_the_cache_counts(tmp_path: Path) -> None:
    u = _usage(SimpleNamespace(prompt_tokens=9, completion_tokens=2, total_tokens=11,
                               prompt_tokens_details=SimpleNamespace(cached_tokens=6)))
    assert u == Usage(9, 2, 11, 6, None)
    assert _usage(None) == Usage() and _usage(SimpleNamespace(prompt_tokens=1)).cached_tokens is None
    log = UsageAudit(tmp_path / "u.jsonl")
    for usage in (u, Usage(1, 1, 2)):
        log.record(ts=datetime.now(timezone.utc), provider="p", model="m", usage=usage, ok=True)
    first, second = log.read()
    assert first["cached_tokens"] == 6 and "cache_write_tokens" not in first
    assert list(second) == ["ts", "provider", "model", "input_tokens", "output_tokens", "total_tokens", "ok", "batch_id",
                            "error"]  # fmt: skip


def test_confirm_reply_says_whether_the_user_was_really_asked(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    ctl._task = _Task(1, "send the mail", time.monotonic())
    ctl.confirm_fn = lambda a: "confirm"
    plain = ctl.hook_reply({"kind": "confirm", "line": "press tab", "verb": "press", "summary": "press tab"})
    risky = ctl.hook_reply({"kind": "confirm", "line": "click #2", "verb": "click", "summary": 'click #2 (button "Send")'})
    assert plain == {"approved": True, "card": False} and risky == {"approved": True, "card": True}


def test_patch_carries_every_vendor_file_of_this_brief() -> None:
    if not VENDOR.is_dir():
        pytest.skip("Freefall is not installed")
    patch = (ROOT / "scripts" / "freefall-amadeus.patch").read_text(encoding="utf-8")
    for name in ("amadeus_opt.py", "amadeus_hook.py", "brain/loop.py", "server/dispatch.py", "server/session.py",
                 "providers/openrouter.py", "providers/openai_compatible.py"):
        rel = "src/freefall/" + name
        src = (VENDOR / rel).read_text(encoding="utf-8").splitlines()
        section = patch.split(f"diff --git a/{rel} b/{rel}\n", 1)[1].split("\ndiff --git ", 1)[0]
        for hunk in section.split("\n@@ ")[1:]:
            start = int(re.search(r"\+(\d+)", hunk).group(1))  # type: ignore[union-attr]
            new = [ln[1:] for ln in hunk.split("\n")[1:] if ln[:1] in (" ", "+")]
            assert src[start - 1:start - 1 + len(new)] == new, (rel, start)
