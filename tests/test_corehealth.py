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

OLV_DIR = REPO_ROOT / "integrations" / "olv"
if str(OLV_DIR) not in sys.path:
    sys.path.insert(0, str(OLV_DIR))

import core_status  # noqa: E402
import intent  # noqa: E402
import llm_actions  # noqa: E402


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


# --- bridge: cached status, offline block, fixed line ------------------------------------------


def make_status(online: bool, spoken: list[str] | None = None) -> core_status.CoreStatus:
    clock = [100.0]
    st = core_status.CoreStatus(get=lambda url, t: online, speak=(spoken if spoken is not None else []).append,
                                runner=lambda fn: fn(), now=lambda: clock[0])  # fmt: skip
    st._clock = clock  # type: ignore[attr-defined]
    return st


def test_offline_status_adds_the_block():
    st = make_status(False)
    out = st.augment_system("persona")
    assert out.startswith("persona") and core_status.OFFLINE_BLOCK in out
    assert "cannot do it right now" in out and "Never say that you started" in out


def test_online_status_adds_nothing():
    st = make_status(True)
    assert st.augment_system("persona") == "persona"


def test_unknown_status_counts_as_online():
    st = core_status.CoreStatus(get=lambda u, t: False, runner=lambda fn: None)  # refresh never finishes
    assert st.augment_system("persona") == "persona"


def test_status_is_refreshed_at_most_every_5_s_and_in_the_background():
    calls = []
    clock = [0.0]
    queued = []
    st = core_status.CoreStatus(get=lambda u, t: calls.append(t) or True, runner=queued.append, now=lambda: clock[0])
    st.online(); st.online()
    assert len(queued) == 1 and calls == []  # reply path only queues the check
    queued.pop()()
    assert calls == [core_status.TIMEOUT_S] == [1.0]
    clock[0] = 3.0; st.online()
    assert not queued
    clock[0] = 6.0; st.online()
    assert len(queued) == 1


def test_failed_send_speaks_the_fixed_line_once_per_turn():
    spoken: list[str] = []
    st = make_status(True, spoken)
    assert st.core_unreachable() is True
    assert st.core_unreachable() is False  # same turn (second send path)
    assert spoken == [core_status.CORE_DOWN_LINE]
    assert core_status.OFFLINE_BLOCK in st.augment_system("p")  # marked offline at once
    st._clock[0] += core_status.LINE_GAP_S + 1  # type: ignore[attr-defined]
    assert st.core_unreachable() is True and len(spoken) == 2


def test_fixed_line_follows_the_persona_rules():
    line = core_status.CORE_DOWN_LINE
    assert any(ord(c) > 0x3000 for c in line.split("||EN||")[0])  # the Japanese half is real text at runtime
    assert "||EN||" in line and "Sorry, I can't do that right now. The core isn't running." in line
    assert "The user" not in line


def test_global_status_is_inert_in_tests():
    assert core_status.STATUS.enabled is False
    assert core_status.augment_system("p") == "p"


def test_send_intent_calls_the_hook_only_when_the_hub_is_unreachable(monkeypatch):
    hits = []
    monkeypatch.setattr(intent, "on_core_unreachable", lambda: hits.append(1))

    def refused(url, body, t):
        raise urllib.error.URLError(ConnectionRefusedError())

    assert intent.send_intent({"intent": "study", "type": "study", "op": "enter"}, poster=refused) == "failed"
    assert hits == [1]
    assert intent.send_intent({"intent": "study", "type": "study", "op": "enter"}, poster=lambda u, b, t: 500) == "failed"
    assert hits == [1]  # the core answered (HTTP error): not "down"

    def timed_out(url, body, t):
        raise TimeoutError()

    intent.send_lock_reply("confirm", poster=timed_out)
    assert hits == [1, 1]

    def hub_down_hands_ok(url, body, t):
        if ":12394" in url:
            raise urllib.error.URLError(ConnectionRefusedError())
        return 200

    assert intent.send_intent({"intent": "dim", "type": "dim", "level": 0.5}, poster=hub_down_hands_ok) == "hands"
    assert hits == [1, 1]  # done through hands: nothing to apologise for


def test_llm_actions_appends_the_offline_block(monkeypatch):
    st = make_status(False)
    monkeypatch.setattr(core_status, "STATUS", st)
    monkeypatch.setattr(llm_actions._lock, "augment_system", lambda s, proactive=False: s)
    monkeypatch.setattr(llm_actions._agenda, "augment_system", lambda s: s)
    out = llm_actions._system_extras("persona")
    assert core_status.OFFLINE_BLOCK in out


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
