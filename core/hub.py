"""Amadeus hub: SSE + a small JSON API on 127.0.0.1 (default port 12394).

- GET  /events  Server-Sent Events. Each action is `event: action` + JSON data; a
                `: heartbeat` comment every `heartbeat_s`. On connect the client first gets
                `event: state` (snapshot) and then the actions that rebuild the current state.
- GET  /state   the same snapshot as JSON.
- GET  /health  {"ok": true, "pid", "uptime_s"} at once: no lock, no pipeline, no feature code
                (COREHEALTH: the app's supervisor and the OLV bridge use it to tell a hung core).
- POST routes   feature callbacks registered with `hub.on("phone/answer", fn)`; unregistered
                known routes answer 404 {"error": "not wired"}. /overlay/clear is built in.

Only loopback clients are served, and browsers only from the OLV origin (CORS allowlist).
Standard library only; the server runs in a daemon thread.
"""

from __future__ import annotations

import ipaddress
import json
import os
import queue
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from core.actions import DELIVERED, Action

ALLOWED_ORIGINS = frozenset({"http://localhost:12393", "http://127.0.0.1:12393"})
ROUTES = ("phone/answer", "phone/seen", "overlay/clear", "debug/ring", "debug/lights", "hud/toggle", "debug/motion", "debug/window",
          "intent/action", "lights/snooze", "task/done", "study/enter", "study/exit", "study/sleep",
          # LOCK1 study lock (core/lock.py)
          "lock/presence", "lock/voice", "lock/started", "lock/failed", "lock/declined", "lock/ended", "lock/call",
          "lock/context",
          # LOCK3 sleep lock
          "lock/sleep_rule", "lock/sleep",
          # LOCKCALL: the bridge reports a hand-over call's opening (audit only)
          "lock/opening",
          # MEM: long-term memory (core/memory)
          "memory/context", "memory/turn")
MAX_BODY = 64 * 1024
NO_CLIENT = "no_client"

# A route callback gets the parsed JSON body and returns a JSON-able dict (HTTP 200)
# or a (status, dict) tuple. Exceptions become HTTP 500.
RouteHandler = Callable[[dict[str, Any]], "dict[str, Any] | tuple[int, dict[str, Any]] | None"]

_Item = tuple[str, dict[str, Any]] | None  # (event name, data); None = close the stream


@dataclass
class HubState:
    """What a browser needs to rebuild after (re)connecting."""

    level: float = 0.0  # overlay dim level, 0 = clear
    crt: bool = False  # CRT power-off shown
    ringing: dict[str, Any] | None = None  # {call_id, title, timeout_s}
    missed: list[dict[str, Any]] = field(default_factory=list)  # [{call_id, title, at}]
    hud: str = "on"  # #4 summon HUD: "on" = page visible (default), "off" = powered-off black

    def apply(self, action: dict[str, Any]) -> None:
        kind = action.get("type")
        if kind == "dim":
            self.level, self.crt = float(action.get("level", 0.0)), False
        elif kind == "crt_off":
            self.level, self.crt = 0.92, True
        elif kind == "clear_overlay":
            self.level, self.crt = 0.0, False
        elif kind == "phone_ring":
            self.ringing = {k: action.get(k) for k in ("call_id", "title", "timeout_s")}
        elif kind == "phone_missed":
            self._end(action.get("call_id"))
            self.missed.append({k: action.get(k) for k in ("call_id", "title", "at")})
        elif kind == "phone_end":
            self._end(action.get("call_id"))
        elif kind == "summon" and action.get("state") in ("on", "off"):
            self.hud = action["state"]

    def _end(self, call_id: Any) -> None:
        if self.ringing and self.ringing.get("call_id") == call_id:
            self.ringing = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "overlay": {"level": self.level, "crt": self.crt},
            "ringing": dict(self.ringing) if self.ringing else None,
            "missed": [dict(m) for m in self.missed],
            "hud": self.hud,
        }

    def replay(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if self.crt:
            out.append({"type": "crt_off"})
        elif self.level > 0:
            out.append({"type": "dim", "level": self.level, "fade_ms": 0})
        if self.ringing:
            out.append({"type": "phone_ring", **self.ringing})
        out.extend({"type": "phone_missed", **m} for m in self.missed)
        if self.hud == "off":  # "on" is the page's normal look: nothing to rebuild
            out.append({"type": "summon", "state": "off", "replay": True})
        return out


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # COREHEALTH2: the default listen backlog is 5. A stopped (SIGSTOP) or stuck process never accepts, so
    # a few probe connections fill it and further connects fail: the supervisor then saw "not listening"
    # instead of "hung". 128 (the macOS somaxconn default) keeps connects succeeding long enough for the
    # /health timeouts to tell "hung".
    request_queue_size = 128
    # On Windows SO_REUSEADDR lets a second process bind a port that is in use, so two cores would share it.
    allow_reuse_address = os.name != "nt"
    hub: Hub

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)  # Windows only
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


class Hub:
    """Also an ActionTarget named "browser" (send -> broadcast)."""

    name = "browser"

    def __init__(self, port: int = 12394, *, host: str = "127.0.0.1", heartbeat_s: float = 15.0) -> None:
        self.host = host
        self.port = port
        self.heartbeat_s = heartbeat_s
        self.state = HubState()
        self._lock = threading.Lock()
        self._clients: set[queue.Queue[_Item]] = set()
        self._routes: dict[str, RouteHandler] = {}
        self._get_routes: dict[str, Callable[[], dict[str, Any]]] = {}
        self._get_q_routes: dict[str, Callable[[dict[str, str]], dict[str, Any]]] = {}
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._started = time.monotonic()

    def health(self) -> dict[str, Any]:
        """GET /health. Touches nothing shared (no lock, no route, no pipeline)."""
        return {"ok": True, "pid": os.getpid(), "uptime_s": round(time.monotonic() - self._started, 1)}

    # --- lifecycle --------------------------------------------------------------------

    def start(self) -> Hub:
        """Bind and serve in a daemon thread. Raises OSError if the port is taken."""
        server = _Server((self.host, self.port), _Handler)
        server.hub = self
        self._server = server
        self.port = server.server_address[1]
        self._thread = threading.Thread(target=server.serve_forever, name="amadeus-hub", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        with self._lock:
            for q in self._clients:
                q.put(None)
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    # --- actions ----------------------------------------------------------------------

    def broadcast(self, action: Action | dict[str, Any]) -> int:
        """Update the state and push the action to every SSE client. Returns the client count."""
        data = action.to_dict() if isinstance(action, Action) else dict(action)
        with self._lock:
            self.state.apply(data)
            for q in self._clients:
                q.put(("action", data))
            return len(self._clients)

    def publish(self, event: str, data: dict[str, Any]) -> int:
        """Push a named SSE event (e.g. "memory") to every client. No state change. Returns the client count."""
        payload = dict(data)
        with self._lock:
            for q in self._clients:
                q.put((event, payload))
            return len(self._clients)

    def send(self, action: Action) -> str:
        return DELIVERED if self.broadcast(action) > 0 else NO_CLIENT

    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.state.snapshot()

    def on(self, route: str, fn: RouteHandler) -> None:
        """Register the handler for a POST route, e.g. hub.on("phone/answer", fn)."""
        self._routes[route.strip("/")] = fn

    def on_get(self, route: str, fn: Callable[[], dict[str, Any]]) -> None:
        """Register a read-only GET route, e.g. hub.on_get("context/today", fn) (AMA-20)."""
        self._get_routes[route.strip("/")] = fn

    def on_get_query(self, route: str, fn: Callable[[dict[str, str]], dict[str, Any]]) -> None:
        """Register a read-only GET route that gets the query string, e.g. "search" (AMA-22)."""
        self._get_q_routes[route.strip("/")] = fn

    def _get(self, route: str, query: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        qfn = self._get_q_routes.get(route)
        fn = self._get_routes.get(route)
        if fn is None and qfn is None:
            return 404, {"error": "not found"}
        try:
            return 200, dict(qfn(dict(query or {})) if qfn is not None else fn())  # type: ignore[misc]
        except Exception as exc:  # noqa: BLE001 - a feature bug must not kill the hub
            return 500, {"error": type(exc).__name__}

    # --- used by the request handler --------------------------------------------------

    def _subscribe(self) -> queue.Queue[_Item]:
        q: queue.Queue[_Item] = queue.Queue()
        with self._lock:
            q.put(("state", self.state.snapshot()))
            for item in self.state.replay():
                q.put(("action", item))
            self._clients.add(q)
        return q

    def _unsubscribe(self, q: queue.Queue[_Item]) -> None:
        with self._lock:
            self._clients.discard(q)

    def _post(self, route: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        handler = self._routes.get(route)
        if route == "overlay/clear":
            clients = self.broadcast({"type": "clear_overlay"})
            reply: dict[str, Any] = {"ok": True, "clients": clients}
            if handler is not None:  # e.g. count the acknowledgement, clear hands too
                code, extra = _call(handler, body)
                if code != 200:
                    return code, extra
                reply.update(extra)
            return 200, reply
        if handler is None:
            if route in ROUTES:
                return 404, {"error": "not wired"}
            return 404, {"error": "not found"}
        return _call(handler, body)


def post_to_hub(base_url: str, route: str, body: dict[str, Any], *, timeout_s: float = 5.0) -> tuple[int, dict[str, Any]]:
    """Client helper (CLI): POST JSON to a running hub. Raises OSError if it is not reachable."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never via a proxy
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/{route.strip('/')}", data=json.dumps(body).encode("utf-8"),
        method="POST", headers={"Content-Type": "application/json"},
    )  # fmt: skip
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            code, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        code, raw = exc.code, exc.read()
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        payload = {"raw": raw.decode("utf-8", "replace")[:200]}
    return code, payload if isinstance(payload, dict) else {"result": payload}


def _call(handler: RouteHandler, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    try:
        result = handler(body)
    except Exception as exc:  # noqa: BLE001 - a feature bug must not kill the hub
        return 500, {"error": type(exc).__name__}
    if isinstance(result, tuple):
        return int(result[0]), dict(result[1])
    return 200, dict(result or {"ok": True})


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    server_version = "AmadeusHub/1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - quiet by default
        pass

    # --- guards -----------------------------------------------------------------------

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or origin in ALLOWED_ORIGINS

    def _guard(self) -> bool:
        try:
            loopback = ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            self._json(403, {"error": "loopback only"})
            return False
        if not self._origin_ok():
            self._json(403, {"error": "origin not allowed"})
            return False
        return True

    def _cors(self) -> None:
        origin = self.headers.get("Origin")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def _json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    # --- verbs ------------------------------------------------------------------------

    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._guard():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if not self._guard():
            return
        path, _, qs = self.path.partition("?")
        path = path.rstrip("/")
        if path == "/health":
            self._json(200, self.server.hub.health())
        elif path == "/events":
            self._events()
        elif path == "/state":
            self._json(200, self.server.hub.snapshot())
        else:
            query = {k: v[0] for k, v in urllib.parse.parse_qs(qs, max_num_fields=20).items() if v}
            self._json(*self.server.hub._get(path.strip("/"), query))

    def do_POST(self) -> None:  # noqa: N802
        if not self._guard():
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._json(413 if length > MAX_BODY else 400, {"error": "bad body length"})
            return
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, {"error": "body must be JSON"})
            return
        if not isinstance(body, dict):
            self._json(400, {"error": "body must be a JSON object"})
            return
        code, payload = self.server.hub._post(self.path.split("?", 1)[0].strip("/"), body)
        self._json(code, payload)

    def _events(self) -> None:
        hub = self.server.hub
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self._cors()
        self.end_headers()
        q = hub._subscribe()
        try:
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while True:
                try:
                    item = q.get(timeout=hub.heartbeat_s)
                except queue.Empty:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    break
                event, data = item
                self.wfile.write(f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
        except OSError:  # client went away (BrokenPipe, ConnectionReset, ...)
            pass
        finally:
            hub._unsubscribe(q)
            self.close_connection = True
