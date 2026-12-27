"""COREHEALTH: /health on the hub, core.log + SIGUSR1 stacks, and the bridge's core-offline handling."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from core.config import REPO_ROOT
from core.corelog import RotatingTextFile, core_log
from core.hub import Hub




def get_json(url: str, timeout: float = 2.0) -> tuple[int, dict]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


# --- /health ------------------------------------------------------------------------------


def test_health_answers_with_pid_and_uptime():
    hub = Hub(0).start()
    try:
        code, body = get_json(f"{hub.url}/health")
        assert code == 200 and body["ok"] is True and body["pid"] == os.getpid()
        assert isinstance(body["uptime_s"], float) and body["uptime_s"] >= 0
    finally:
        hub.stop()


def test_health_does_not_depend_on_the_pipeline_or_the_hub_lock():
    """A route handler that hangs, and the hub lock held by another thread, do not block /health."""
    hub = Hub(0).start()
    release = threading.Event()
    hub.on("study/enter", lambda body: release.wait(10) and {"ok": True})
    try:
        t = threading.Thread(target=lambda: intent.http_post(f"{hub.url}/study/enter", {}, 10), daemon=True)
        t.start()
        time.sleep(0.2)
        with hub._lock:  # e.g. a broadcast stuck while holding it
            t0 = time.monotonic()
            code, body = get_json(f"{hub.url}/health", timeout=2)
            assert code == 200 and body["ok"] is True
            assert time.monotonic() - t0 < 1.5
    finally:
        release.set()
        hub.stop()


# --- core.log -----------------------------------------------------------------------------


def test_core_log_is_created_under_data_and_keeps_stdout(tmp_path, capsys):
    log_dir = tmp_path / "data" / "logs"
    with core_log(log_dir):
        print("hello core")
        print("to stderr", file=sys.stderr)
    out = capsys.readouterr()
    assert "hello core" in out.out and "to stderr" in out.err  # stdout / stderr kept
    text = (log_dir / "core.log").read_text(encoding="utf-8")
    assert "hello core" in text and "to stderr" in text and "kill -USR1" in text


def test_core_log_restores_streams(tmp_path):
    before = sys.stdout, sys.stderr
    with core_log(tmp_path):
        assert sys.stdout is not before[0]
    assert (sys.stdout, sys.stderr) == before


def test_rotation(tmp_path):
    f = RotatingTextFile(tmp_path / "core.log", max_bytes=100, backups=2)
    for i in range(30):
        f.write(f"line {i:02d} " + "x" * 20 + "\n")
    f.close()
    assert (tmp_path / "core.log.1").exists() and (tmp_path / "core.log.2").exists()
    assert not (tmp_path / "core.log.3").exists()
    assert (tmp_path / "core.log").stat().st_size < 200


@pytest.mark.skipif(not hasattr(signal, "SIGUSR1"), reason="no SIGUSR1 on this platform")
def test_sigusr1_writes_thread_stacks(tmp_path):
    with core_log(tmp_path):
        os.kill(os.getpid(), signal.SIGUSR1)
        time.sleep(0.2)
    text = (tmp_path / "core.log").read_text(encoding="utf-8", errors="replace")
    assert "Thread 0x" in text or "Current thread" in text
    assert "test_sigusr1_writes_thread_stacks" in text


# --- COREHEALTH2: listen backlog ----------------------------------------------------------------


def test_server_backlog_is_128():
    from core.hub import _Server

    assert _Server.request_queue_size == 128


def test_connects_still_succeed_when_nothing_accepts():
    """A frozen core never calls accept(): 20 connects in a row must still succeed (backlog 128)."""
    import socket

    from core.hub import _Handler, _Server

    srv = _Server(("127.0.0.1", 0), _Handler)  # bound and listening, serve_forever never runs
    port = srv.server_address[1]
    socks = []
    try:
        for _ in range(20):
            s = socket.create_connection(("127.0.0.1", port), timeout=1.0)
            socks.append(s)
        assert len(socks) == 20
    finally:
        for s in socks:
            s.close()
        srv.server_close()
