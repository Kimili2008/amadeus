"""Unit tests for the Amadeus Win11 desktop shell."""

from __future__ import annotations

import json
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from amadeus_desktop.app import DesktopController
from amadeus_desktop.calendar_sync import parse_ics, sync_calendar_snapshot
from amadeus_desktop.config import SettingsStore, resolve_calendar_snapshot_path, resolve_core_dir, resolve_root
from amadeus_desktop.diagnostics import export_diagnostics, sanitize_text
from amadeus_desktop.hub_client import parse_sse_lines


def test_parse_sse_lines() -> None:
    lines = [
        ": heartbeat",
        "event: state",
        'data: {"overlay": {"level": 0.0, "crt": false}}',
        "",
        "event: action",
        'data: {"type": "dim", "level": 0.3}',
        "",
    ]
    parsed = list(parse_sse_lines(lines))
    assert parsed == [
        ("state", {"overlay": {"level": 0.0, "crt": False}}),
        ("action", {"type": "dim", "level": 0.3}),
    ]


def test_calendar_ics_matches_core_file_calendar_schema(tmp_path: Path) -> None:
    core_dir = resolve_core_dir(resolve_root())
    sys.path.insert(0, str(core_dir))
    from core.events import parse_snapshot

    ics_file = tmp_path / "test.ics"
    ics_file.write_text(
        "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "BEGIN:VEVENT",
                "UID:ev-1",
                "DTSTART:20261210T100000Z",
                "DTEND:20261210T110000Z",
                "SUMMARY:Thermo Lecture",
                "LOCATION:Room 101",
                "END:VEVENT",
                "BEGIN:VEVENT",
                "UID:ev-2",
                "DTSTART;VALUE=DATE:20261210",
                "SUMMARY:Problem Sheet Due",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        ),
        encoding="utf-8",
    )

    out_json = tmp_path / "calendar.json"
    now = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)
    res = sync_calendar_snapshot(
        [{"id": "c1", "title": "Study", "url": str(ics_file), "on": True}],
        out_json,
        tz_name="UTC",
        now=now,
    )
    assert res["count"] == 2
    entries, generated_at, status = parse_snapshot(out_json.read_text(encoding="utf-8"))
    assert status == "granted"
    assert generated_at == now
    assert len(entries) == 2
    titles = {e.title for e in entries}
    assert titles == {"Thermo Lecture", "Problem Sheet Due"}


def test_diagnostics_scrubs_secrets_and_excludes_keys_env(tmp_path: Path) -> None:
    root = tmp_path / "Amadeus-win11"
    (root / "logs").mkdir(parents=True)
    (root / "VERSION").write_text("0.5-win11\n", encoding="utf-8")
    (root / "keys.env").write_text("OPENROUTER_API_KEY=sk-or-v1-secret1234567890\n", encoding="utf-8")
    (root / "logs" / "core.log").write_text(
        "OPENROUTER_API_KEY=sk-or-v1-secret1234567890\nAuthorization: Bearer my-secret-token-value-1234\n",
        encoding="utf-8",
    )

    assert "[REDACTED]" in sanitize_text("Bearer abcdefghijklmnop")
    out_zip = export_diagnostics(root, dest_dir=tmp_path)
    with zipfile.ZipFile(out_zip, "r") as zf:
        names = zf.namelist()
        assert "keys.env" not in names
        log_text = zf.read("logs/core.log").decode("utf-8")
        assert "secret1234567890" not in log_text
        assert "my-secret-token-value-1234" not in log_text


def test_calendar_path_honours_core_config(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "amadeus.yaml").write_text(
        "calendar:\n  snapshot_file: data/state/calendar.json\n", encoding="utf-8"
    )
    assert resolve_calendar_snapshot_path(tmp_path) == tmp_path / "data" / "state" / "calendar.json"


def test_diagnostics_scrubs_calendar_feeds_and_bare_keys(tmp_path: Path) -> None:
    root = tmp_path / "app"
    (root / "desktop" / "data").mkdir(parents=True)
    (root / "logs").mkdir()
    gemini = "AIza" + "x" * 35
    fish = "0123456789abcdef0123456789abcdef"
    feed = "https://calendar.example.com/private-feedtoken/basic.ics"
    odd_feed = "https://example.org/share?id=oddfeedtoken"
    (root / "keys.env").write_text(f"FISH_API_KEY={fish}\n", encoding="utf-8")
    settings = {"calendar": {"icsSources": [{"title": "Uni", "url": feed}, {"title": "Odd", "url": odd_feed}]}}
    (root / "desktop" / "data" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    (root / "logs" / "core.log").write_text(
        f"bad key {gemini}\nvoice {fish}\nGET {feed} 404\nGET {odd_feed} 404\n"
        '{"GEMINI_API_KEY": "plainvalue123"}\nmax_tokens: 500\n',
        encoding="utf-8",
    )
    with zipfile.ZipFile(export_diagnostics(root, dest_dir=tmp_path)) as zf:
        everything = "\n".join(zf.read(n).decode("utf-8") for n in zf.namelist())
        assert json.loads(zf.read("desktop/settings.json"))["calendar"]["icsSources"][0]["title"] == "Uni"
    for secret in (gemini, fish, "feedtoken", "oddfeedtoken", "plainvalue123"):
        assert secret not in everything
    assert "max_tokens: 500" in everything


class _FakeHub:
    def __init__(self) -> None:
        self.posted: list[tuple[str, dict]] = []

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def post(self, route: str, body: dict | None = None) -> tuple[int, dict]:
        self.posted.append((route, body or {}))
        return 200, {"ok": True}


class _FakeOverlay:
    def __init__(self) -> None:
        self.calls: list[tuple[str, float]] = []

    def dim(self, level: float) -> None:
        self.calls.append(("dim", level))

    def crt_off(self) -> None:
        self.calls.append(("crt_off", 0.92))

    def clear(self) -> None:
        self.calls.append(("clear", 0.0))

    def stop(self) -> None:
        pass


class _FakeSupervisor:
    def statuses(self) -> list[dict]:
        return [
            {"id": "olv", "name": "OLV", "port": 12393, "state": "running", "owned": True, "pid": 100, "uptime": 10, "restarts": 0, "supervise": True, "detail": "", "errText": ""},
            {"id": "core", "name": "CORE", "port": 12394, "state": "running", "owned": True, "pid": 101, "uptime": 10, "restarts": 0, "supervise": True, "detail": "", "errText": ""},
        ]

    def set_supervise(self, uid: str, enabled: bool) -> None:
        pass

    def restart_unit(self, uid: str) -> None:
        pass


class _FakeLockClient:
    def status(self) -> dict | None:
        return {"ok": True, "admin": True, "locked": False, "lock": None, "sleep_rule": {"enabled": False, "start": "00:00", "end": "06:00"}}

    def start_lock(self, **_kw):
        return True, {"ok": True}

    def set_sleep_rule(self, enabled: bool):
        return True, {"ok": True, "sleep_rule": {"enabled": enabled}}


def test_desktop_controller_commands_and_hub_actions(tmp_path: Path) -> None:
    events: list[tuple[str, dict]] = []
    hub = _FakeHub()
    overlay = _FakeOverlay()
    ctrl = DesktopController(
        tmp_path,
        settings=SettingsStore.load(tmp_path / "settings.json"),
        supervisor=_FakeSupervisor(),  # type: ignore[arg-type]
        hub=hub,  # type: ignore[arg-type]
        overlay=overlay,  # type: ignore[arg-type]
        lock_client=_FakeLockClient(),  # type: ignore[arg-type]
        on_ui_event=lambda e, p: events.append((e, p)),
    )
    (tmp_path / "config").mkdir(parents=True)
    (tmp_path / "config" / "amadeus.yaml").write_text("timezone: system\n", encoding="utf-8")

    ctrl.handle_command({"cmd": "dim", "level": 45})
    assert overlay.calls[-1] == ("dim", 0.45)

    ctrl.handle_command({"cmd": "toggleMini"})
    assert ctrl.settings.data["miniMode"] is True
    assert ("set_mini", {"mini": True}) in events

    rect = {"x": 300, "y": 0, "w": 620, "h": 720}
    ctrl.handle_command({"cmd": "setStageSolo", "solo": True, "rect": rect})
    assert ctrl.settings.data["stageSolo"] is True
    assert ctrl.settings.data["miniMode"] is False
    assert ("set_stage_solo", {"cmd": "setStageSolo", "solo": True, "rect": rect}) in events

    ctrl.handle_command({"cmd": "setStageSolo", "solo": False})
    assert ctrl.settings.data["stageSolo"] is False
    assert ctrl.settings.data["miniMode"] is False
    assert ("set_stage_solo", {"cmd": "setStageSolo", "solo": False}) in events

    ctrl.handle_command({"cmd": "setStageSolo", "solo": True, "rect": rect})
    ctrl.handle_command({"cmd": "toggleMini"})
    assert ctrl.settings.data["miniMode"] is True
    assert ctrl.settings.data["stageSolo"] is False

    ctrl.handle_command({"cmd": "tzSet", "id": "Asia/Tokyo"})
    ui_state = ctrl.build_ui_state()
    assert ui_state["timezone"]["setting"] == "Asia/Tokyo"

    ctrl.handle_command({"cmd": "callTest"})
    assert ("debug/ring", {"title": "Test Call"}) in hub.posted

    ctrl.handle_hub_action({"type": "phone_ring", "call_id": "c-1", "reason": "hidden", "timeout_s": 30})
    assert ctrl.call_state["phase"] == "ringing"
    assert any(e == "show_call" for e, _ in events)

    ctrl.handle_command({"cmd": "answer"})
    assert ("phone/answer", {"call_id": "c-1"}) in hub.posted

    ctrl.handle_hub_action({"type": "window_self", "op": "reset"})
    assert ctrl.settings.data["miniMode"] is False

    ctrl.handle_hub_action({"type": "lock_card"})
    assert ctrl.lock_card_state["phase"] == "card"
    assert any(e == "show_lock_card" for e, _ in events)

    ctrl.handle_command({"cmd": "lockCancel"})
    assert ("lock/declined", {"via": "cancel"}) in hub.posted
