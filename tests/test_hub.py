"""Hub tests: every server binds 127.0.0.1 on an ephemeral port."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time

import pytest

from core.actions import Action
from core.cli import build_parser, cmd_run, main
from core.config import HubConfig
from core.hub import Hub
from core.pipeline import ListSink
from core.llm.fake import FakeLLM

from tests.test_run_cli import REPLY, _args


@pytest.fixture
def hub():
    h = Hub(0, heartbeat_s=0.2).start()
    yield h
    h.stop()


def request(hub, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    conn.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, (json.loads(raw) if raw else {}), resp


class SSE:
    def __init__(self, hub, headers=None):
        self.conn = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
        self.conn.request("GET", "/events", headers=headers or {})
        self.resp = self.conn.getresponse()

    def next_block(self) -> list[str]:
        lines: list[str] = []
        while True:
            line = self.resp.fp.readline().decode()
            if not line:
                return lines
            if line == "\n":
                if lines:
                    return lines
                continue
            lines.append(line.rstrip("\n"))

    def next_event(self) -> tuple[str, dict]:
        while True:
            block = self.next_block()
            if not block:
                raise EOFError
            fields = dict(line.split(": ", 1) for line in block if not line.startswith(":") and ": " in line)
            if "event" in fields:
                return fields["event"], json.loads(fields["data"])

    def close(self):
        self.resp.close()
        self.conn.close()


def wait_clients(hub, n):
    deadline = time.monotonic() + 5
    while hub.client_count() != n:
        assert time.monotonic() < deadline, f"expected {n} SSE clients, have {hub.client_count()}"
        time.sleep(0.01)


def test_sse_replays_state_then_receives_broadcasts(hub):
    hub.broadcast(Action("dim", {"level": 0.3, "fade_ms": 1500}))
    hub.broadcast({"type": "phone_ring", "call_id": "c1", "title": "Lecture", "timeout_s": 45})
    a, b = SSE(hub), SSE(hub)
    try:
        assert a.resp.status == 200 and a.resp.getheader("Content-Type").startswith("text/event-stream")
        event, state = a.next_event()
        assert event == "state" and state["overlay"] == {"level": 0.3, "crt": False}
        assert a.next_event() == ("action", {"type": "dim", "level": 0.3, "fade_ms": 0})
        assert a.next_event() == ("action", {"type": "phone_ring", "call_id": "c1", "title": "Lecture", "timeout_s": 45})
        wait_clients(hub, 2)
        assert hub.broadcast(Action("notify", {"text": "hi"})) == 2
        assert a.next_event() == ("action", {"type": "notify", "text": "hi"})
        while (ev := b.next_event())[1].get("type") != "notify":
            pass
        assert ev == ("action", {"type": "notify", "text": "hi"})
    finally:
        a.close()
        b.close()


def test_publish_sends_named_event_without_state_change(hub):
    before = hub.snapshot()
    a = SSE(hub)
    try:
        assert a.next_event()[0] == "state"
        wait_clients(hub, 1)
        assert hub.publish("memory", {"id": "abc", "op": "write"}) == 1
        while (ev := a.next_event())[0] != "memory":
            pass
        assert ev == ("memory", {"id": "abc", "op": "write"})
        assert hub.snapshot() == before
    finally:
        a.close()


def test_sse_heartbeat_and_disconnect_cleanup(hub):
    s = SSE(hub)
    s.next_event()  # state
    assert any(line.startswith(": heartbeat") for line in s.next_block() + s.next_block())
    s.close()
    deadline = time.monotonic() + 3
    while hub.client_count() and time.monotonic() < deadline:
        time.sleep(0.05)  # the next heartbeat write notices the closed socket
    assert hub.client_count() == 0


def test_stop_ends_streams():
    h = Hub(0, heartbeat_s=10).start()
    s = SSE(h)
    s.next_event()
    h.stop()
    with pytest.raises(EOFError):
        while True:
            s.next_event()


def test_state_snapshot_tracks_actions(hub):
    hub.broadcast({"type": "phone_ring", "call_id": "c1", "title": "Lab", "timeout_s": 45})
    hub.broadcast({"type": "phone_missed", "call_id": "c1", "title": "Lab", "at": "2026-12-01T10:00:00+00:00"})
    hub.broadcast({"type": "crt_off"})
    code, state, _ = request(hub, "GET", "/state")
    assert code == 200
    assert state == {"overlay": {"level": 0.92, "crt": True}, "ringing": None,
                     "missed": [{"call_id": "c1", "title": "Lab", "at": "2026-12-01T10:00:00+00:00"}],
                     "hud": "on"}  # fmt: skip
    assert hub.state.replay()[0] == {"type": "crt_off"}


def test_send_reports_no_client(hub):
    assert hub.send(Action("dim", {"level": 0.2, "fade_ms": 0})) == "no_client"
    assert hub.snapshot()["overlay"]["level"] == 0.2


def test_cors_allowlist(hub):
    code, body, _ = request(hub, "GET", "/state", headers={"Origin": "http://evil.example"})
    assert code == 403 and body == {"error": "origin not allowed"}
    code, _, _ = request(hub, "POST", "/overlay/clear", {}, headers={"Origin": "http://localhost:1"})
    assert code == 403
    s = SSE(hub, headers={"Origin": "http://evil.example"})
    assert s.resp.status == 403
    s.close()
    code, _, resp = request(hub, "GET", "/state", headers={"Origin": "http://localhost:12393"})
    assert code == 200 and resp.getheader("Access-Control-Allow-Origin") == "http://localhost:12393"
    code, _, resp = request(hub, "OPTIONS", "/phone/answer", headers={"Origin": "http://127.0.0.1:12393"})
    assert code == 204 and "POST" in resp.getheader("Access-Control-Allow-Methods")
    assert request(hub, "OPTIONS", "/phone/answer", headers={"Origin": "null"})[0] == 403


def test_routes_not_wired_until_registered(hub):
    assert request(hub, "POST", "/phone/answer", {"call_id": "c1"})[:2] == (404, {"error": "not wired"})
    assert request(hub, "POST", "/debug/ring", {"title": "T"})[:2] == (404, {"error": "not wired"})
    assert request(hub, "POST", "/nope", {})[:2] == (404, {"error": "not found"})
    assert request(hub, "GET", "/nope")[0] == 404
    seen = []
    hub.on("phone/answer", lambda body: seen.append(body) or {"ok": True, "spoken": True})
    hub.on("/phone/seen", lambda body: (202, {"ok": True}))
    hub.on("debug/ring", lambda body: 1 / 0)
    assert request(hub, "POST", "/phone/answer", {"call_id": "c1"})[:2] == (200, {"ok": True, "spoken": True})
    assert seen == [{"call_id": "c1"}]
    assert request(hub, "POST", "/phone/seen")[0] == 202
    assert request(hub, "POST", "/debug/ring", {"title": "T"})[:2] == (500, {"error": "ZeroDivisionError"})
    assert request(hub, "POST", "/phone/answer", b"not json")[0] == 400
    assert request(hub, "POST", "/phone/answer", b"[1]")[0] == 400


def test_overlay_clear_builtin_broadcasts_and_calls_hook(hub):
    hub.broadcast({"type": "dim", "level": 0.55, "fade_ms": 0})
    s = SSE(hub)
    try:
        s.next_event(), s.next_event()  # state + dim replay
        wait_clients(hub, 1)
        code, body, _ = request(hub, "POST", "/overlay/clear", {})
        assert code == 200 and body == {"ok": True, "clients": 1}
        assert s.next_event() == ("action", {"type": "clear_overlay"})
        assert hub.snapshot()["overlay"] == {"level": 0.0, "crt": False}
        acks = []
        hub.on("overlay/clear", lambda b: acks.append(b) or {"acknowledged": True})
        assert request(hub, "POST", "/overlay/clear", {"source": "browser"})[1]["acknowledged"] is True
        assert acks == [{"source": "browser"}]
    finally:
        s.close()


def test_port_in_use_raises(hub):
    with pytest.raises(OSError):
        Hub(hub.port).start()


# --- CLI ------------------------------------------------------------------------------


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_trigger_cli_against_hub(hub, capsys):
    assert main(["trigger", "--hub-url", hub.url, "ring", "--title", "Lab"]) == 1
    assert 'HTTP 404 {"error": "not wired"}' in capsys.readouterr().out
    got = []
    hub.on("debug/lights", lambda body: got.append(body) or {"ok": True, "step": body["step"]})
    hub.on("debug/ring", lambda body: got.append(body) or {"ok": True})
    assert main(["trigger", "--hub-url", hub.url, "lights", "--step", "2"]) == 0
    assert main(["trigger", "--hub-url", hub.url, "lights", "--step", "clear"]) == 0
    assert main(["trigger", "--hub-url", hub.url, "ring", "--title", "Lab", "--text", "Go."]) == 0
    assert got == [{"step": 2}, {"step": "clear"}, {"title": "Lab", "text": "Go."}]
    assert "HTTP 200" in capsys.readouterr().out


def test_trigger_cli_hub_unreachable(capsys):
    assert main(["trigger", "--hub-url", f"http://127.0.0.1:{closed_port()}", "lights", "--step", "1"]) == 1
    assert "hub not reachable" in capsys.readouterr().err


def test_trigger_parser_validates_step():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["trigger", "lights", "--step", "4"])


def test_run_starts_and_stops_hub(tmp_path, config, clock, capsys):
    cfg = config.model_copy(update={"hub": HubConfig(enabled=True, port=0)})
    before = {t.ident for t in threading.enumerate() if t.name == "amadeus-hub"}
    rc = cmd_run(_args(tmp_path, cfg, max_ticks=2), sleep=lambda s: None, clock=clock, sources=[],
                 sink=ListSink(), llm=FakeLLM(default=REPLY))  # fmt: skip
    assert rc == 0 and "Hub listening on http://127.0.0.1:" in capsys.readouterr().out
    assert not [t for t in threading.enumerate() if t.name == "amadeus-hub" and t.ident not in before]


def test_run_port_taken_warns_and_continues(tmp_path, config, clock, capsys, hub):
    cfg = config.model_copy(update={"hub": HubConfig(enabled=True, port=hub.port)})
    rc = cmd_run(_args(tmp_path, cfg, max_ticks=1), sleep=lambda s: None, clock=clock, sources=[],
                 sink=ListSink(), llm=FakeLLM(default=REPLY))  # fmt: skip
    assert rc == 0 and "hub disabled" in capsys.readouterr().out
