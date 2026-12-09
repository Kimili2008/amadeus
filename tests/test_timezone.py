"""Time zone setting: follow the system zone by default, explicit IANA override, live change."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from core import tz as tzmod
from core.config import AmadeusConfig, load_config
from core.tz import ConfigTimezoneSource, LiveZone, detect_system_timezone, resolve_timezone

UTC_NOON = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)


def _link_localtime(tmp_path, name: str):
    zi = tmp_path / "var" / "db" / "timezone" / "zoneinfo" / name
    zi.parent.mkdir(parents=True, exist_ok=True)
    zi.write_text("x")
    link = tmp_path / "localtime"
    if link.is_symlink():
        link.unlink()
    os.symlink(zi, link)
    return str(link)


def _cfg_file(tmp_path, tz_line: str):
    d = tmp_path / "config"
    d.mkdir(exist_ok=True)
    p = d / "amadeus.yaml"
    p.write_text(tz_line + "\n")
    return p


def test_detect_from_tz_env_then_symlink_then_fallback(tmp_path):
    link = _link_localtime(tmp_path, "Asia/Tokyo")
    assert detect_system_timezone({"TZ": ":America/New_York"}, link) == "America/New_York"
    assert detect_system_timezone({}, link) == "Asia/Tokyo"
    assert detect_system_timezone({"TZ": "Not/AZone"}, link) == "Asia/Tokyo"
    assert detect_system_timezone({}, str(tmp_path / "missing")) == "Europe/London"


def test_default_config_follows_system(monkeypatch):
    monkeypatch.setattr(tzmod, "detect_system_timezone", lambda *a, **k: "Asia/Shanghai")
    cfg = AmadeusConfig()
    assert cfg.tz_setting == "system" and cfg.timezone == "Asia/Shanghai"
    assert UTC_NOON.astimezone(cfg.tz).hour == 20
    assert AmadeusConfig(timezone="auto").tz_setting == "system"


def test_explicit_zone_is_kept_and_system_is_ignored(monkeypatch):
    monkeypatch.setattr(tzmod, "detect_system_timezone", lambda *a, **k: "Asia/Tokyo")
    cfg = AmadeusConfig(timezone="Europe/Paris")
    assert cfg.timezone == "Europe/Paris" and isinstance(cfg.tz, ZoneInfo)
    assert UTC_NOON.astimezone(cfg.tz).hour == 14


def test_system_zone_change_is_picked_up_live(monkeypatch):
    now = {"zone": "Europe/London"}
    monkeypatch.setattr(tzmod, "detect_system_timezone", lambda *a, **k: now["zone"])
    zone = LiveZone(lambda: "system", ttl_s=0)
    assert UTC_NOON.astimezone(zone).hour == 13
    now["zone"] = "America/Los_Angeles"
    assert UTC_NOON.astimezone(zone).hour == 5 and zone.key == "America/Los_Angeles"


def test_settings_change_in_config_file_applies_without_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(tzmod, "detect_system_timezone", lambda *a, **k: "Europe/London")
    path = _cfg_file(tmp_path, "timezone: system")
    cfg = load_config(path)
    cfg.tz._ttl = 0  # no caching delay in the test
    assert cfg.timezone == "Europe/London"

    path.write_text("timezone: Asia/Tokyo\n")
    os.utime(path, (1, 1_900_000_000))  # force a new mtime
    assert cfg.timezone == "Asia/Tokyo" and UTC_NOON.astimezone(cfg.tz).hour == 21

    path.write_text("timezone: system\n")
    os.utime(path, (1, 1_900_000_100))
    assert cfg.timezone == "Europe/London"


def test_explicit_zone_in_file_still_works_and_bad_value_keeps_last_good(tmp_path, monkeypatch):
    monkeypatch.setattr(tzmod, "detect_system_timezone", lambda *a, **k: "Europe/London")
    path = _cfg_file(tmp_path, "timezone: America/New_York")
    cfg = load_config(path)
    assert cfg.timezone == "America/New_York"
    src = ConfigTimezoneSource(path, "UTC")
    assert src() == "America/New_York"
    path.write_text("timezone: Nowhere/Here\n")
    os.utime(path, (1, 1_900_000_200))
    assert src() == "America/New_York"


def test_resolve_never_raises(monkeypatch):
    monkeypatch.setattr(tzmod, "detect_system_timezone", lambda *a, **k: "Europe/London")
    assert resolve_timezone("garbage/zone") == "Europe/London"
    assert resolve_timezone(None) == "Europe/London" and resolve_timezone("UTC") == "UTC"
