"""Shared fixtures: a config with all runtime paths under tmp_path, a fake clock, the real persona."""

from __future__ import annotations

import json
import socket
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from core.clock import FakeClock
from core.config import AmadeusConfig, HubConfig, PathsConfig
from core.debounce import EventBatch
from core.events import Event, EventKind
from core.persona import FewShot, FewShotReply, Persona
from core.plugins.loader import default_persona
from core.speech_log import SpeechLog

LONDON = ZoneInfo("Europe/London")
UTC = ZoneInfo("UTC")

# CORE83MEMFIX: the live services (core hub and local services). A test must never reach them: with the user's app
# running, a forgotten real URL talks to her core (engine core: an endless /events stream = a hung suite).
LIVE_PORTS = frozenset({7769, 8880, 12393, 12394, 12396})
_LOOPBACK = {"127.0.0.1", "localhost", "::1", "0.0.0.0", ""}
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _live(address: object) -> bool:
    return (isinstance(address, tuple) and len(address) >= 2 and str(address[0]) in _LOOPBACK
            and address[1] in LIVE_PORTS)  # fmt: skip


def _guarded_connect(self, address):  # type: ignore[no-untyped-def]
    if _live(address):
        raise ConnectionRefusedError(61, f"test guard: live port {address[1]} is off limits in tests")
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):  # type: ignore[no-untyped-def]
    if _live(address):
        return 61  # ECONNREFUSED
    return _real_connect_ex(self, address)


@pytest.fixture(autouse=True)
def _no_live_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test: a connection to a live port is refused, as if the service were down (hermetic)."""
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded_connect_ex)


@pytest.fixture
def beats_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """dialogue.teaching_beats: true, for the tests of Teaching Beats (the default is a Markdown answer)."""
    from core.dialogue.context import DialogueContextBuilder
    from core.select_ask import SelectAsk

    monkeypatch.setattr(DialogueContextBuilder, "beats", True)
    monkeypatch.setattr(SelectAsk, "beats", True)


@pytest.fixture(autouse=True)
def _no_real_zshrc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """GEMINI-LIVE: build_screen never sources the real ~/.zshrc in tests."""
    import core.keys
    import core.screen

    monkeypatch.setattr(core.screen, "ZSHRC", tmp_path / "no-zshrc")
    monkeypatch.setattr(core.keys, "ZSHRC", tmp_path / "no-zshrc")


# AMA-63: tests outdated by an intended change (skip) or failing for a reason not yet confirmed as intended
# (xfail, listed in AMA63-REPORT.md as possible accidental regressions; not fixed here).
_AMA63_SKIP = {
    "test_screen_fix.py::test_drive_is_the_default_and_background_a_setting": "GEMINI-LIVE: screen.mode default is auto",
    "test_screen_fix.py::test_model_task_runs_in_the_chosen_mode": "THIN-FREEFALL A10: no client retarget per task",
    "test_screen_fix.py::test_targeted_task_brings_the_app_forward": "THIN-FREEFALL A10: no client retarget per task",
    "test_screen_livefix2.py::test_build_screen_drops_a_complaint_cached_before_the_fix": "THIN-FREEFALL A15: no replay cache",
    "test_screen_livefix3.py::test_open_not_found_is_rescued_and_the_task_goes_on": "THIN-FREEFALL: _rescue_open removed",
    "test_screen_livefix3.py::test_rescue_respects_the_study_lock": "THIN-FREEFALL: _rescue_open removed",
    "test_screen_livefix3.py::test_brain_text_names_the_exact_app": "CONTINUOUS-TASK: ongoing note follows the app hint",
    "test_terra_grounder.py::test_decider_prompt_covers_asr_clipped_commands": "AMA-62: Decider prompt rewritten",
    "test_terra_grounder.py::test_decider_routes_you_open_chess_to_screen": "game word tables removed (keyword_route)",
    "test_terra_grounder.py::test_click_gap_rule": "THIN-FREEFALL: CLICK_GAP / click_gap patch removed on purpose",
    "test_terra_grounder.py::test_patch_carries_the_click_pause": "THIN-FREEFALL: CLICK_GAP / click_gap patch removed on purpose",
    "test_terra_grounder.py::test_loop_pauses_between_consecutive_clicks": "THIN-FREEFALL: CLICK_GAP / click_gap patch removed on purpose",
}
_AMA63_XFAIL: dict[str, str] = {}  # AMA-65: the 4 v85 voice tests were outdated (HANG_MS 1500, ASR-V2) and are fixed


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        key = item.nodeid.split("tests/", 1)[-1]
        if key in _AMA63_SKIP:
            item.add_marker(pytest.mark.skip(reason=f"AMA-63 outdated: {_AMA63_SKIP[key]}"))
        elif key in _AMA63_XFAIL:
            item.add_marker(pytest.mark.xfail(reason=f"AMA-63 possible regression: {_AMA63_XFAIL[key]}", strict=False))


@pytest.fixture(autouse=True)
def _no_real_menu_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    """AMA-63: tests never read the real front app's menu bar (System Events via osascript). build_screen wires
    screen_confirm.front_menu_item; here it answers "unknown" (None = still Send), and its cache starts empty."""
    import core.screen_confirm as sc

    monkeypatch.setattr(sc, "front_menu_item", lambda keys, timeout_s=2.5: None)
    monkeypatch.setattr(sc, "_menu_cache", {})


@pytest.fixture(autouse=True)
def _no_native_screen_reader(monkeypatch: pytest.MonkeyPatch):
    """BRIEF-B: tests never build or run the native screen reader (it would read the real front window). A smoke test
    that wants it sets core.screen_read.NATIVE itself. Tier-3 providers are process-wide: each test starts with none."""
    import core.screen_read as sr
    from core import escalation

    monkeypatch.setattr(sr, "NATIVE", False)
    monkeypatch.setattr(escalation, "_PROVIDERS", [])


def make_config(tmp_path: Path, **overrides) -> AmadeusConfig:
    paths = PathsConfig(
        data_dir=str(tmp_path / "data"),
        today_file=str(tmp_path / "data" / "today.json"),
        log_dir=str(tmp_path / "data" / "logs"),
        audit_file=str(tmp_path / "data" / "audit.jsonl"),
    )
    # Never bind the real hub port from tests unless a test opts in.
    overrides.setdefault("hub", HubConfig(enabled=False, port=0))
    return AmadeusConfig(paths=paths, base_dir=tmp_path, **overrides)


def make_event(kind: EventKind, at: datetime, **payload) -> Event:
    return Event(kind=kind, source="test", created_at=at, payload=payload)


def make_batch(*events: Event) -> EventBatch:
    return EventBatch(tuple(events), events[0].created_at, events[-1].created_at)


@pytest.fixture
def config(tmp_path: Path) -> AmadeusConfig:
    return make_config(tmp_path)


@pytest.fixture
def clock() -> FakeClock:
    # 12:00 London time on a winter weekday (GMT == UTC).
    return FakeClock(datetime(2026, 12, 1, 12, 0, tzinfo=LONDON))


@pytest.fixture
def log(config: AmadeusConfig) -> SpeechLog:
    return SpeechLog(config.resolve(config.paths.log_dir), config.tz)


@pytest.fixture(scope="session")
def persona() -> Persona:
    """A neutral companion with a spoken and a silent example (the default tutor has no examples)."""
    shots = [
        FewShot(id="lecture", topic="reminder", situation="08:50, a lecture at 09:00.", input="[event] lecture in 10 minutes",
                reply=FewShotReply(should_speak=True, message="[neutral] Your lecture starts in ten minutes.")),
        FewShot(id="reminded", topic="should_speak false", situation="08:55, reminded already.", input="[event] timer",
                reply=FewShotReply(should_speak=False, message="")),
        FewShot(id="why-sky", topic="question", situation="Evening.", input="Why is the sky blue?",
                reply=FewShotReply(should_speak=True, message="[joy] Short wavelengths scatter more.")),
    ]  # fmt: skip
    return default_persona().for_pipeline().model_copy(update={"few_shots": shots})


def enable_companion(cfg: AmadeusConfig, *capabilities: str) -> str:
    """Installs, enables and grants a small format 2 plugin for `cmd_run`: what a user does to get calls and openers."""
    pid = "com.example.companion"
    root = cfg.resolve(cfg.dialogue.local_plugins_dir) / pid
    (root / "persona").mkdir(parents=True, exist_ok=True)
    (root / "persona" / "system.md").write_text("You are a test companion. Reply in {reply_language}.", encoding="utf-8")
    (root / "plugin.yaml").write_text(
        f"format: 2\nid: {pid}\nname: Companion\nversion: 1.0.0\nmin_core: 0.9.0\ndistribution: private\n"
        "languages: {reply: en}\npersona: {system: persona/system.md}\nrequests: [calls, idle_opener]\n", encoding="utf-8")  # fmt: skip
    caps = list(capabilities or ("calls", "idle_opener"))
    state = cfg.resolve(cfg.paths.state_dir)
    state.mkdir(parents=True, exist_ok=True)
    (state / "plugin.json").write_text(json.dumps({"active": pid, "grants": {pid: caps}, "modules": dict.fromkeys(caps, True)}))
    return pid


@pytest.fixture(autouse=True)
def _neutral_lines():
    """core/lines.py is process-wide: no test hears the plugin of an earlier one."""
    from core import lines

    lines.set_source(None)
    yield
    lines.set_source(None)


# LANG: the voice / subtitle language is process-wide (core/language.py). Tests written before LANG describe the
# Japanese voice + English subtitle pair, so every test starts there; LANG tests set their own pair.
@pytest.fixture(autouse=True)
def _language_pair():
    from core import language

    language.reset_for_tests("ja", "en")
    yield
    language.reset_for_tests("ja", "en")
