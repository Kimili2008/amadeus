"""HandsClient tests: a fake hands server on an ephemeral 127.0.0.1 port, or a closed port."""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.actions import Action, ActionAudit, ActionDispatcher
from core.hands import HANDS_UNAVAILABLE, HandsClient
from core.hub import Hub


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def fake_hands():
    received: list[dict] = []
    state = {"code": 200}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _reply(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._reply(200, {"ok": True, "version": 1} if self.path == "/ping" else {})

        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self._reply(state["code"], {"ok": state["code"] == 200})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", received, state
    server.shutdown()
    server.server_close()


def test_send_and_ping(fake_hands):
    url, received, state = fake_hands
    hands = HandsClient(url + "/")
    assert hands.ping() == {"ok": True, "version": 1}
    assert hands.send(Action("dim", {"level": 0.3, "fade_ms": 1500})) == "delivered"
    assert received == [{"type": "dim", "level": 0.3, "fade_ms": 1500}]
    state["code"] = 500
    assert hands.send(Action("clear_overlay")) == "failed: HTTP 500"


def test_unavailable_on_closed_port():
    hands = HandsClient(f"http://127.0.0.1:{closed_port()}", timeout_s=0.5)
    assert hands.send(Action("notify", {"text": "hi"})) == HANDS_UNAVAILABLE
    assert hands.ping() is None


def test_dispatcher_logs_hands_unavailable_and_carries_on(tmp_path, clock):
    hub = Hub(0).start()
    try:
        hands = HandsClient(f"http://127.0.0.1:{closed_port()}", timeout_s=0.5)
        audit = ActionAudit(tmp_path / "actions.jsonl")
        disp = ActionDispatcher([hub, hands], audit, clock)
        disp.policy("notify", text="Bed.")
        disp.policy("dim", level=0.3)
        notify, dim = audit.read()
        assert notify["status"] == HANDS_UNAVAILABLE and notify["targets"] == {"hands": HANDS_UNAVAILABLE}
        assert dim["targets"] == {"browser": "no_client", "hands": HANDS_UNAVAILABLE}
        assert hub.snapshot()["overlay"]["level"] == 0.3  # the browser gets it on connect
    finally:
        hub.stop()
