"""Unit and integration tests for WinLock (never touches real system hosts)."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from winlock.blocklist import load_blocklist, resolve_targets
from winlock.daemon import LockService, build_http_server
from winlock.hosts_blocker import BEGIN_MARKER, END_MARKER, HostsBlocker


def _blocklist_path() -> Path:
    winlock_dir = Path(__file__).resolve().parents[1]
    parent = winlock_dir.parent
    repo_root = parent.parent if parent.name == "winapp" else parent
    for candidate in (repo_root / "macapp" / "blocklist.yaml", repo_root / "config" / "blocklist.yaml"):
        if candidate.is_file():
            return candidate
    return repo_root / "macapp" / "blocklist.yaml"


def test_blocklist_study_vs_sleep_and_always_allow() -> None:
    data = load_blocklist(_blocklist_path())
    study_sites, _ = resolve_targets(data, "study")
    sleep_sites, _ = resolve_targets(data, "sleep")
    assert "youtube.com" in study_sites
    assert "chatgpt.com" not in study_sites  # ai blocked in sleep only
    assert "chatgpt.com" in sleep_sites
    assert "openrouter.ai" not in sleep_sites
    assert "fish.audio" not in sleep_sites
    assert "discord.com" not in study_sites

    study_msg_sites, msg_exes = resolve_targets(data, "study", extra_categories=["messaging"])
    assert "discord.com" in study_msg_sites
    assert "Discord.exe" in msg_exes
    assert "WeChat.exe" in msg_exes


def test_hosts_blocker_backup_idempotent_and_unblock(tmp_path: Path) -> None:
    hosts = tmp_path / "hosts"
    backup = tmp_path / "backups" / "hosts.orig.bak"
    original = "# custom entry\n127.0.0.1 myapp.local\n"
    hosts.write_text(original, encoding="utf-8")

    blocker = HostsBlocker(hosts_path=hosts, backup_path=backup, do_flush_dns=False)
    blocker.block(["youtube.com", "reddit.com"])
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == original

    content = hosts.read_text(encoding="utf-8")
    assert "127.0.0.1 myapp.local" in content
    assert BEGIN_MARKER in content
    assert END_MARKER in content
    assert "0.0.0.0 youtube.com" in content
    assert "0.0.0.0 www.youtube.com" in content

    # Idempotent second call should not duplicate fences
    blocker.block(["youtube.com"])
    content2 = hosts.read_text(encoding="utf-8")
    assert content2.count(BEGIN_MARKER) == 1

    assert blocker.unblock() is True
    assert blocker.unblock() is False
    restored = hosts.read_text(encoding="utf-8")
    assert BEGIN_MARKER not in restored
    assert "127.0.0.1 myapp.local" in restored


def test_lock_daemon_http_expiry_and_sleep_handover(tmp_path: Path) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")
    service = LockService(
        blocklist_path=_blocklist_path(),
        state_dir=tmp_path / "state",
        hosts_path=hosts,
        backup_path=tmp_path / "hosts.bak",
        flush_dns=False,
        admin_override=True,
    )
    server = build_http_server(service, port=0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        st = httpx.get(f"{base}/status").json()
        assert st["ok"] is True
        assert st["locked"] is False

        # Unauthorized POST rejected
        r_unauth = httpx.post(f"{base}/lock/start", json={"kind": "study", "duration_min": 5})
        assert r_unauth.status_code == 401

        headers = {"X-Amadeus-Token": service.token}
        r_sleep = httpx.post(f"{base}/sleep_rule", json={"enabled": True}, headers=headers)
        assert r_sleep.status_code == 200
        assert r_sleep.json()["sleep_rule"]["enabled"] is True

        r_start = httpx.post(f"{base}/lock/start", json={"kind": "study", "duration_min": 5}, headers=headers)
        assert r_start.status_code == 200
        assert "0.0.0.0 youtube.com" in hosts.read_text(encoding="utf-8")

        # Cannot edit sleep_rule while locked
        r_locked = httpx.post(f"{base}/sleep_rule", json={"enabled": False}, headers=headers)
        assert r_locked.status_code == 409

        # Simulate expiry at 00:05 -> hands over to sleep lock until 06:00
        midnight_plus_5 = datetime.now().astimezone().replace(hour=0, minute=5, second=0, microsecond=0)
        with service._lock:
            service.state["lock"]["end"] = (midnight_plus_5 - timedelta(minutes=1)).isoformat()
            service._save_state()
        service.tick_once(now=midnight_plus_5)
        st2 = service.status(now=midnight_plus_5)
        assert st2["locked"] is True
        assert st2["lock"]["kind"] == "sleep"
        assert "0.0.0.0 chatgpt.com" in hosts.read_text(encoding="utf-8")

        # Simulate expiry at 06:05 -> unlocks and cleans hosts
        morning = midnight_plus_5.replace(hour=6, minute=5)
        service.tick_once(now=morning)
        st3 = service.status(now=morning)
        assert st3["locked"] is False
        assert BEGIN_MARKER not in hosts.read_text(encoding="utf-8")
    finally:
        service.stop_background()
        server.shutdown()
        server.server_close()


def test_hosts_blocker_keeps_other_bytes_unchanged(tmp_path: Path) -> None:
    hosts = tmp_path / "hosts"
    original = "# \u516c\u53f8\u5185\u7f51\r\n10.0.0.1 intranet\r\n\r\n".encode("gbk")
    hosts.write_bytes(original)
    blocker = HostsBlocker(hosts_path=hosts, do_flush_dns=False)
    blocker.block(["youtube.com"])
    assert hosts.read_bytes().startswith(original)
    blocker.block(["reddit.com"])
    assert blocker.unblock() is True
    assert hosts.read_bytes() == original


def test_failed_unlock_is_retried(tmp_path: Path, monkeypatch) -> None:
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")
    service = LockService(
        blocklist_path=_blocklist_path(), state_dir=tmp_path / "state", hosts_path=hosts, flush_dns=False, admin_override=True
    )
    now = datetime.now().astimezone()
    service.start_lock(duration_min=5, now=now)
    later = now + timedelta(minutes=6)

    def denied() -> bool:
        raise PermissionError("hosts is in use")

    with monkeypatch.context() as m:
        m.setattr(service.blocker, "unblock", denied)
        service.tick_once(now=later)
    assert BEGIN_MARKER in hosts.read_text(encoding="utf-8")
    assert service.state["lock"]["unlock_error"] == "hosts is in use"

    # A new lock is not mistaken for the expired one
    _, res = service.start_lock(duration_min=5, now=later)
    assert "already_locked" not in res

    with monkeypatch.context() as m:
        m.setattr(service.blocker, "unblock", denied)
        service.tick_once(now=later + timedelta(minutes=6))
    service.tick_once(now=later + timedelta(minutes=6))
    assert service.state["lock"] is None
    assert BEGIN_MARKER not in hosts.read_text(encoding="utf-8")
