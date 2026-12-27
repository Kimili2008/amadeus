"""TERRA-GROUNDER: grounder wiring and /screen/engine exposure, the inter-click pause in the Freefall patch, and the
Decider routing ASR-clipped screen commands ("You open chess." with "Can" dropped)."""

from __future__ import annotations

import asyncio
import importlib
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from core.config import ScreenConfig, load_config
from core.llm.base import LLMResponse, Usage
from core.screen import ScreenSupervisor, grounder_env, grounder_status
from core.screen_decider import DECIDER_SYSTEM, FastDecider, build_messages
from tests.test_speedfix import blockfile, make  # noqa: F401 - fixture

ROOT = Path(__file__).resolve().parents[1]
VENDOR_SRC = ROOT / "data" / "vendor" / "freefall" / "src"


# --- (a) grounder config wiring and /screen/engine -----------------------------------------------------------


def test_grounder_config_validates() -> None:
    assert ScreenConfig().grounder == ""
    assert ScreenConfig(grounder="openrouter:google/gemini-3.5-flash-lite").grounder.endswith("flash-lite")
    assert ScreenConfig(grounder="off").grounder == "off"
    with pytest.raises(ValidationError):
        ScreenConfig(grounder="rm -rf /")


def test_repo_config_wires_openrouter_provider_and_grounder() -> None:
    sc = load_config(ROOT / "config" / "amadeus.yaml").screen
    assert sc.provider == "openrouter:openai/gpt-6.1-terra"
    assert sc.grounder.startswith("openrouter:")  # runs on OPENROUTER_API_KEY, no separate Gemini key


def test_grounder_env() -> None:
    assert grounder_env("") == {}  # Freefall's own default
    assert grounder_env("off") == {"FREEFALL_GROUNDER": ""}  # accessibility table only
    assert grounder_env("openrouter:google/gemini-3.5-flash-lite") == {
        "FREEFALL_GROUNDER": "openrouter:google/gemini-3.5-flash-lite"}


def test_grounder_status() -> None:
    s = grounder_status("openrouter:google/gemini-3.5-flash-lite")
    assert s == {"spec": "openrouter:google/gemini-3.5-flash-lite", "active": True, "key_env": "OPENROUTER_API_KEY"}
    assert grounder_status("gemini-computer-use:gemini-3.5-flash-lite")["key_env"] == "GEMINI_API_KEY"
    assert grounder_status("off")["active"] is False
    assert grounder_status("")["active"] is None and grounder_status("")["spec"] == "default"


def test_supervisor_passes_grounder_to_the_brain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sup = ScreenSupervisor(tmp_path, brain_port=12711, mcp_port=12712, hook_url="http://x", hook_token="t",
                           provider="openrouter:openai/gpt-6.1-terra", decider="d", task_timeout_s=60,
                           log_dir=tmp_path, grounder="openrouter:google/gemini-3.5-flash-lite")  # fmt: skip
    seen: dict[str, dict[str, str]] = {}

    def spawn(argv: list[str], env: dict[str, str], name: str):  # noqa: ANN202
        seen[name] = env
        raise OSError("stop here")

    monkeypatch.setattr(sup, "installed", lambda: True)
    monkeypatch.setattr(sup, "_spawn", spawn)
    monkeypatch.setattr("core.screen._port_open", lambda port: False)
    monkeypatch.setenv("FREEFALL_GROUNDER", "gemini-computer-use:x")  # the parent's FREEFALL_* never leaks in
    assert sup.start(wait_s=0.1) is not None
    assert seen["brain"]["FREEFALL_GROUNDER"] == "openrouter:google/gemini-3.5-flash-lite"


def test_engine_get_exposes_grounder(blockfile: Path, tmp_path: Path) -> None:  # noqa: F811
    ctl, *_ = make(blockfile, tmp_path, grounder="openrouter:google/gemini-3.5-flash-lite")
    g = ctl.get_engine()
    assert g["grounder"]["spec"] == "openrouter:google/gemini-3.5-flash-lite" and g["grounder"]["active"] is True
    ctl.supervisor.grounder = "off"  # the running sidecar's value wins over the config
    assert ctl.get_engine()["grounder"]["active"] is False
    code, out = ctl.set_engine({"fps": 2})
    assert code == 200 and "grounder" in out


# --- (b) inter-click pause (Freefall patch) -------------------------------------------------------------------


def _vendor(name: str):  # noqa: ANN202
    if not (VENDOR_SRC / "freefall" / "amadeus_hook.py").is_file():
        pytest.skip("Freefall not installed here")
    sys.path.insert(0, str(VENDOR_SRC))
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.skip(f"Freefall not importable here ({exc})")
    finally:
        sys.path.remove(str(VENDOR_SRC))


def test_click_gap_rule() -> None:
    hook = _vendor("freefall.amadeus_hook")
    assert hook.CLICK_GAP_S == pytest.approx(0.15)
    assert hook.click_gap("click", 10.0, 10.011) == pytest.approx(0.139)  # the 11 ms gap of 12:09:14
    assert hook.click_gap("click", 10.0, 10.5) == 0.0  # already far enough apart
    assert hook.click_gap("click", None, 10.0) == 0.0  # the previous command was not a click
    assert hook.click_gap("type", 10.0, 10.001) == 0.0


def test_patch_carries_the_click_pause() -> None:
    patch = (ROOT / "scripts" / "freefall-amadeus.patch").read_text(encoding="utf-8")
    assert "CLICK_GAP_S = 0.15" in patch and "amadeus_hook.click_gap(cmd.verb" in patch


def test_loop_pauses_between_consecutive_clicks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drive the patched dispatch lines with a stub executor: two clicks of one turn land >= ~150 ms apart."""
    hook = _vendor("freefall.amadeus_hook")
    monkeypatch.setenv(hook.ENV_URL, "http://127.0.0.1:1/hook")
    loop_mod = _vendor("freefall.brain.loop")
    src = Path(loop_mod.__file__).read_text(encoding="utf-8")
    assert "amadeus_hook.click_gap(cmd.verb, self._amadeus_click_t, time.monotonic())" in src

    posted: list[float] = []

    class Cmd:
        def __init__(self, verb: str) -> None:
            self.verb = verb

    class Res:
        error = None

    class Fake:
        _amadeus_click_t = None

        async def run(self, cmd: Cmd) -> None:  # the patched lines around executor.execute, verbatim in spirit
            if hook.enabled():
                gap = hook.click_gap(cmd.verb, self._amadeus_click_t, loop_mod.time.monotonic())
                if gap > 0:
                    await asyncio.sleep(gap)
            posted.append(loop_mod.time.monotonic())
            res = Res()
            clicked = cmd.verb in hook.CLICK_VERBS and res.error is None
            self._amadeus_click_t = loop_mod.time.monotonic() if clicked else None

    f = Fake()

    async def turn() -> None:
        for v in ("click", "click", "type", "click"):
            await f.run(Cmd(v))

    asyncio.run(turn())
    assert posted[1] - posted[0] >= 0.14  # consecutive clicks: paused
    assert posted[2] - posted[1] < 0.1 and posted[3] - posted[2] < 0.1  # not after / before other commands


# --- (c) Decider: ASR-clipped commands --------------------------------------------------------------------------


class _Client:
    """A model that follows the prompt's own rule: answers S only when the prompt names the clipped form."""

    def __init__(self) -> None:
        self.seen: list[list] = []

    def complete(self, messages, **kw):  # noqa: ANN001, ANN003, ANN201
        self.seen.append(messages)
        system, user = messages[0].content, messages[1].content
        clipped_ok = '"You open chess."' in system and "speech recognition" in system
        letter = "S" if (user == "You open chess." and clipped_ok) else "C"
        return LLMResponse(letter, "fake", "stub", Usage(150, 1))


def test_decider_prompt_covers_asr_clipped_commands() -> None:
    assert "speech recognition" in DECIDER_SYSTEM and '"You open chess."' in DECIDER_SYSTEM
    assert "You open up so easily." in DECIDER_SYSTEM  # the conversational counter-example stays C
    assert DECIDER_SYSTEM.isascii()
    msgs = build_messages("You open chess.")
    assert len(msgs) == 2 and msgs[1].content == "You open chess."  # still stateless, no history, no persona


def test_decider_routes_you_open_chess_to_screen() -> None:
    client = _Client()
    d = FastDecider(client, timeout_s=1.0).decide("You open chess.")
    assert d.screen and d.source == "model" and d.error is None
    assert not FastDecider(client, timeout_s=1.0).decide("You open up to people too easily.").screen
