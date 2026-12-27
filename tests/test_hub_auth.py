"""Hub client authorization (core/hub_auth.py): no local process without the session secret answers a confirm card."""

from __future__ import annotations

import http.client
import json
import stat

import pytest

from core.hub import Hub, post_to_hub
from core.hub_auth import COOKIE, HEADER, HubAuth, read_token
from tests.test_hub import SSE, wait_clients

SECRET = "test-secret"


def start(tmp_path, mode="compat") -> Hub:
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>x</title>")
    hub = Hub(0, auth=HubAuth(SECRET, mode=mode)).start()
    hub.serve_ui(ui)
    hub.called = []
    for route in ("dialogue/confirm", "plugins/enable", "settings/screen", "lock/voice", "screen/start", "turn", "lock/started"):
        hub.on(route, lambda body, r=route: (hub.called.append(r), {"ok": True})[1])
    hub.on_get("settings/screen", lambda: {"confirm": "risky"})
    hub.on_get("plugins", lambda: {"ok": True})
    return hub


@pytest.fixture
def compat(tmp_path):
    hub = start(tmp_path)
    yield hub
    hub.stop()


@pytest.fixture
def strict(tmp_path):
    hub = start(tmp_path, "strict")
    yield hub
    hub.stop()


def ask(hub, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=5)
    try:
        conn.request(method, path, json.dumps(body) if body is not None else None, headers or {})
        res = conn.getresponse()
        return res.status, res.read(), res.headers
    finally:
        conn.close()


SENSITIVE = [("dialogue/confirm", {"confirm_id": "c1", "yes": True}), ("plugins/enable", {"id": "a.b.c"}),
             ("lock/voice", {"answer": "confirm"}), ("screen/start", {"text": "x"}), ("turn", {"text": "yes"}),
             ("turn", {"proactive": True, "text": "yes"}), ("settings/screen", {"confirm": "off"})]  # fmt: skip


@pytest.mark.parametrize("mode", ["compat", "strict"])
def test_a_local_request_without_origin_and_secret_is_refused(tmp_path, mode):
    """The hole: a missing Origin was enough."""
    hub = start(tmp_path, mode)
    try:
        for route, body in SENSITIVE:
            code, reply = post_to_hub(hub.url, route, body)
            assert (code, reply["code"]) == (403, "auth_required"), route
        assert ask(hub, "GET", "/plugins")[0] == 403 and ask(hub, "DELETE", "/dialogue/window")[0] == 403
        assert hub.called == []
        assert post_to_hub(hub.url, "dialogue/confirm", {}, token="wrong")[0] == 403
        for route, body in SENSITIVE:
            assert post_to_hub(hub.url, route, body, token=SECRET)[0] == 200, route
        assert ask(hub, "GET", "/plugins", headers={HEADER: SECRET})[0] == 200
    finally:
        hub.stop()


def test_events_without_the_secret_never_carry_a_confirm_id(compat):
    blind, own = SSE(compat), SSE(compat, {HEADER: SECRET})
    try:
        wait_clients(compat, 2)
        assert blind.next_event()[1]["auth"] is False and own.next_event()[1]["auth"] is True
        compat.publish("tool.pending", {"confirm_id": "c1"})
        compat.publish("reply.delta", {"text": "private"})
        compat.publish("voice.audio", {"seq": 1})
        assert own.next_event() == ("tool.pending", {"confirm_id": "c1"})
        assert blind.next_event()[0] == "voice.audio"
    finally:
        blind.close()
        own.close()


def test_strict_closes_events_and_the_shell_routes(strict):
    assert ask(strict, "GET", "/events")[0] == 403 and ask(strict, "GET", "/state")[0] == 403
    assert post_to_hub(strict.url, "lock/started", {})[0] == 403
    assert ask(strict, "GET", "/health")[0] == 200 and ask(strict, "GET", "/ui/")[0] == 200


def test_the_page_gets_the_cookie_and_the_cookie_is_enough(compat):
    _, _, headers = ask(compat, "GET", "/ui/")
    cookie = headers["Set-Cookie"]
    assert cookie.startswith(f"{COOKIE}{compat.port}={SECRET};") and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    pair = cookie.split(";")[0]
    assert ask(compat, "POST", "/dialogue/confirm", {}, {"Cookie": pair, "Origin": compat.url})[0] == 200
    assert ask(compat, "POST", "/dialogue/confirm", {}, {"Cookie": pair, "Origin": "http://evil.example"})[0] == 403


def test_strict_gives_the_cookie_only_for_the_header(strict):
    assert ask(strict, "GET", "/ui/")[2]["Set-Cookie"] is None
    assert SECRET in ask(strict, "GET", "/ui/", headers={HEADER: SECRET})[2]["Set-Cookie"]


def test_a_rebound_host_name_is_refused(compat):
    assert ask(compat, "GET", "/ui/", headers={"Host": f"evil.example:{compat.port}"})[0] == 403
    assert ask(compat, "GET", "/health", headers={"Host": f"localhost:{compat.port}"})[0] == 200


def test_compat_keeps_the_calls_of_todays_shell(compat):
    assert post_to_hub(compat.url, "lock/started", {})[0] == 200
    assert post_to_hub(compat.url, "turn", {"proactive": True})[0] == 200
    assert post_to_hub(compat.url, "settings/screen", {"confirm": "every"})[0] == 200  # stricter is fine
    assert post_to_hub(compat.url, "settings/screen", {"confirm": "nonsense"})[0] == 403


def test_the_secret_file_is_private_and_replaced(tmp_path):
    p = tmp_path / "state" / "hub-token"
    HubAuth("one").write(p)
    p.chmod(0o644)
    HubAuth("two").write(p)
    assert read_token(p) == "two" and stat.S_IMODE(p.stat().st_mode) == 0o600
    assert read_token(tmp_path / "none") is None and HubAuth().token != HubAuth().token
