"""OLVSink against a local stub of the Amadeus bridge (offline, loopback only)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from core.olv_sink import OLVSink, SinkBusy, SinkError
from tests.conftest import make_batch, make_event
from core.events import EventKind


class _Stub(BaseHTTPRequestHandler):
    replies: dict[str, tuple[int, dict]] = {}
    received: list[dict] = []

    def _reply(self, path: str) -> None:
        code, body = self.replies.get(path, (404, {"detail": "Not Found"}))
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        self._reply(self.path)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        self.received.append(json.loads(self.rfile.read(length)))
        self._reply(self.path)

    def log_message(self, *args):  # silence
        pass


@pytest.fixture
def server():
    _Stub.replies, _Stub.received = {}, []
    httpd = HTTPServer(("127.0.0.1", 0), _Stub)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd, _Stub
    httpd.shutdown()


def _sink(httpd) -> OLVSink:
    return OLVSink(f"http://127.0.0.1:{httpd.server_address[1]}/", timeout_s=5, busy_wait_s=3)


@pytest.fixture
def batch(clock):
    return make_batch(make_event(EventKind.ACTIVITY, clock.now(), app="Safari"))


def test_emit_posts_message_with_tag(server, batch):
    httpd, stub = server
    stub.replies["/amadeus/speak"] = (200, {"ok": True, "client": "abc"})
    _sink(httpd).emit("[smirk] Back already?", batch=batch)
    assert stub.received == [{"text": "[smirk] Back already?", "wait_s": 3}]


@pytest.mark.parametrize(
    ("code", "exc", "match"),
    [
        (409, SinkBusy, "busy"),
        (503, SinkError, "no browser"),
        (404, SinkError, "bridge not loaded"),
        (500, SinkError, "HTTP 500"),
    ],
)
def test_emit_errors(server, batch, code, exc, match):
    httpd, stub = server
    if code != 404:
        stub.replies["/amadeus/speak"] = (code, {"ok": False, "error": "x"})
    with pytest.raises(exc, match=match):
        _sink(httpd).emit("[neutral] Hi.", batch=batch)


def test_status(server):
    httpd, stub = server
    assert not _sink(httpd).status().reachable  # 404: plain OLV without the bridge
    stub.replies["/amadeus/status"] = (200, {"ok": True, "clients": 1, "busy": True})
    st = _sink(httpd).status()
    assert st.reachable and st.clients == 1 and st.busy
    stub.replies["/amadeus/status"] = (500, {})
    assert _sink(httpd).status().error == "HTTP 500"


def test_unreachable(batch):
    sink = OLVSink("http://127.0.0.1:9", timeout_s=1)
    assert not sink.status().reachable
    with pytest.raises(SinkError, match="unreachable"):
        sink.emit("[neutral] Hi.", batch=batch)


def test_non_json_error_body(batch):
    import io
    import urllib.error

    def opener(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 502, "bad", {}, io.BytesIO(b"<html>"))

    with pytest.raises(SinkError, match="HTTP 502"):
        OLVSink(opener=opener).emit("[neutral] Hi.", batch=batch)
