"""Windows 11 compatibility tests for Core."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from core.actions import ActionAudit
from core.clock import FakeClock
from core.config import StudyConfig, load_config
from core.gatekeeper import Gatekeeper
from core.shortcuts import ShortcutRunner
from core.speech_log import SpeechLog
from core.study import StudyMode
from core.tz import detect_system_timezone
from core.win_sources import WIN_DEFAULT_IGNORE, front_app_name, front_window_title, idle_seconds
from core.cli import build_live_sources


def test_tz_detection_resolves_valid_iana() -> None:
    zone = detect_system_timezone(env={}, localtime="/nonexistent/localtime")
    assert zone
    z = ZoneInfo(zone)
    assert z is not None


def test_win_sources_probes_do_not_crash() -> None:
    app = front_app_name()
    title = front_window_title()
    idle = idle_seconds()
    if sys.platform == "win32":
        assert app is None or isinstance(app, str)
        assert title is None or isinstance(title, str)
        assert idle is None or (isinstance(idle, float) and idle >= 0.0)
    else:
        assert app is None and title is None and idle is None


def test_build_live_sources_win32() -> None:
    cfg = load_config()
    clock = FakeClock(datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc))
    sources = build_live_sources(cfg, clock, platform="win32", calendar=None)
    names = [type(s).__name__ for s in sources]
    assert "FrontAppSource" in names
    assert "IdleSource" in names
    fa = next(s for s in sources if type(s).__name__ == "FrontAppSource")
    for ignored in WIN_DEFAULT_IGNORE:
        assert ignored.lower() in fa.ignore


def test_shortcut_runner_missing_binary() -> None:
    runner = ShortcutRunner(["Amadeus Focus"], shortcuts_bin="C:/nonexistent/shortcuts.exe")
    res = runner.run("Amadeus Focus", input_text="study")
    assert not res.ok
    assert res.error == "not_found"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process tree kill test")
def test_shortcut_runner_windows_timeout_kills_process() -> None:
    runner = ShortcutRunner(
        ["sleep"],
        timeout_s=0.3,
        kill_grace_s=0.1,
        command=lambda _name: [sys.executable, "-c", "import time; time.sleep(10)"],
    )
    res = runner.run("sleep")
    assert not res.ok
    assert res.timed_out is True
    assert res.error == "timeout"


def test_study_mode_skips_macos_shortcuts_on_win32(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    clock = FakeClock(datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc))
    log = SpeechLog(tmp_path / "logs", ZoneInfo("UTC"))
    gk = Gatekeeper.from_config(load_config().gatekeeper, log, clock)
    audit = ActionAudit(tmp_path / "audit.jsonl")
    spoken: list[str] = []
    broadcasts: list[dict] = []
    runner = ShortcutRunner(["Amadeus Focus"], shortcuts_bin="/usr/bin/shortcuts")
    study = StudyMode(
        StudyConfig(),
        gk,
        tmp_path / "study.json",
        runner=runner,
        audit=audit,
        clock=clock,
        broadcast=broadcasts.append,
        speak=spoken.append,
        spawn=lambda fn: fn(),
    )
    code, payload = study.request("enter")
    assert code == 200
    assert payload["mode"] == "study"
    assert gk.state.focus_mode is True
    assert spoken == []
    assert any(b.get("type") == "window_self" and b.get("op") == "shrink" for b in broadcasts)


def test_shared_config_calendar_path_follows_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    from core import config

    monkeypatch.setattr(config, "DEFAULT_SNAPSHOT_FILE", config.WIN_SNAPSHOT_FILE)
    assert config.platform_snapshot_file(config.MAC_SNAPSHOT_FILE) == config.WIN_SNAPSHOT_FILE
    assert config.platform_snapshot_file(None) == config.WIN_SNAPSHOT_FILE
    assert config.platform_snapshot_file("data/state/calendar.json") == "data/state/calendar.json"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows calendar location")
def test_desktop_writes_calendar_where_core_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.agenda import calendar_from_config

    repo = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(repo / "winapp" / "desktop"))
    from amadeus_desktop.config import resolve_calendar_snapshot_path

    assert resolve_calendar_snapshot_path(repo) == calendar_from_config(load_config()).path
