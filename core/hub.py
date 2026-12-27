"""Amadeus hub: SSE + a small JSON API on 127.0.0.1 (default port 12394).

- GET  /events  Server-Sent Events. Each action is `event: action` + JSON data; a
                `: heartbeat` comment every `heartbeat_s`. On connect the client first gets
                `event: state` (snapshot) and then the actions that rebuild the current state.
- GET  /state   the same snapshot as JSON.
- GET  /health  {"ok": true, "pid", "uptime_s"} at once: no lock, no pipeline, no feature code
                (COREHEALTH: the app supervisor use it to tell a hung core).
- POST routes   feature callbacks registered with `hub.on("phone/answer", fn)`; unregistered
                known routes answer 404 {"error": "not wired"}. /overlay/clear is built in.
- POST /turn, /chat, /dialogue/confirm (CORE83S2) come from core/dialogue/service.py; their SSE events
                (reply.delta, reply.done, emotion, tool.pending, tool.done) go out through `publish`.

Only loopback clients are served, and browsers only from the hub's own origin.
With `Hub(auth=HubAuth(...))`, as `amadeus run` starts it, a client also needs the session secret (core/hub_auth.py).
Standard library only; the server runs in a daemon thread.
"""

from __future__ import annotations

import ipaddress
import json
import os
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from core.actions import DELIVERED, Action
from core.hub_auth import COMPAT_EVENTS, HEADER, REFUSED, HubAuth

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
          "memory/context", "memory/command", "memory/turn",
          # CORE83S2: core dialogue loop (core/dialogue/service.py); answer 409 "disabled" unless dialogue.engine is core
          "turn", "chat", "dialogue/confirm", "dialogue/plugin",
          # LANG: voice / subtitle language (Settings > Voice in the app)
          "settings/language",
          # UI84S2: live voice state / ASR / mic from core voice and the app, formula steps (core/voice_bridge.py)
          "voice/state", "voice/asr", "voice/mic", "formula",
          # INTERACTIVE-WIDGETS: a widget-button was clicked (core/dialogue/widget.py)
          "api/widget",
          # MODEL-SWITCHER: the teaching model and its effort, chosen beside the microphone (core/dialogue/service.py)
          "api/teaching-model",
          # PYTRACE: run a lesson's short Python program step by step (core/teaching/py_tracer.py)
          "api/teaching/trace",
          # SYMPY-MATH: work out a lesson's mathematics with SymPy (core/teaching/math_solver.py)
          "api/teaching/math")
MAX_BODY = 64 * 1024
NO_CLIENT = "no_client"
# UI84S1: the /ui static bundle (file types it may serve, size cap, page policy)
UI_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml",
            ".png": "image/png", ".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8"}  # fmt: skip
UI_MAX_FILE = 5 * 1024 * 1024  # the largest is ui/vendor/plotly.min.js, 4.7 MB
UI_CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; "
          "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")  # fmt: skip
# INTERACTIVE-WIDGETS: the page an answer's ```widget code runs in (ui/widget.html, framed by the /ui page). It has no origin
# (sandbox) and no way out: no 'self' for scripts either, or a <script src> could call the hub's GET routes. The page hands
# it the libraries as text. The /ui page may frame this one file only, so a widget cannot take its frame anywhere else.
WIDGET_PAGE = "widget.html"
WIDGET_CSP = ("default-src 'none'; script-src 'unsafe-inline' blob:; style-src 'unsafe-inline'; img-src data: blob:; "
              "base-uri 'none'; form-action 'none'; sandbox allow-scripts")  # fmt: skip

# A route callback gets the parsed JSON body and returns a JSON-able dict (HTTP 200)
# or a (status, dict) tuple. Exceptions become HTTP 500.
RouteHandler = Callable[[dict[str, Any]], "dict[str, Any] | tuple[int, dict[str, Any]] | None"]
TreeHandler = Callable[[str, list[str], dict[str, Any]], tuple[int, dict[str, Any]]]
# The path parts after the prefix -> (file, content type, name to download it as or None to show it); None = no file route.
FileHandler = Callable[[list[str]], "tuple[Path, str, str | None] | None"]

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
    hub: Hub


class Hub:
    """Also an ActionTarget named "browser" (send -> broadcast)."""

    name = "browser"

    def __init__(self, port: int = 12394, *, host: str = "127.0.0.1", heartbeat_s: float = 15.0,
                 auth: HubAuth | None = None) -> None:  # fmt: skip
        self.host = host
        self.port = port
        self.auth = auth   # None = loopback and Origin checks only (unit tests)
        self.heartbeat_s = heartbeat_s
        self.state = HubState()
        self._lock = threading.Lock()
        self._clients: set[queue.Queue[_Item]] = set()
        self._limited: set[queue.Queue[_Item]] = set()  # clients without the secret: COMPAT_EVENTS only
        self._routes: dict[str, RouteHandler] = {}
        self._get_routes: dict[str, Callable[[], dict[str, Any]]] = {}
        self._get_q_routes: dict[str, Callable[[dict[str, str]], dict[str, Any]]] = {}
        self._trees: dict[str, TreeHandler] = {}
        self._files: dict[str, FileHandler] = {}
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._started = time.monotonic()
        self.ui_dir: Path | None = None  # UI84S1: static app-native bundle at /ui (None = not served)
        self.shell_on: Callable[[], bool] = lambda: False  # core/plugins/shell.py: a plugin draws the interface
        self._body_limits: dict[str, int] = {}  # V85S1: larger bodies for audio routes (voice.engine core)

    # --- UI84S1: /ui static bundle -------------------------------------------------------

    def serve_ui(self, directory: str | Path | None) -> Hub:
        """Serve `directory` at GET /ui and /ui/* (read-only, traversal-safe). None = stop serving."""
        self.ui_dir = Path(directory).resolve() if directory is not None else None
        return self

    def self_origins(self) -> frozenset[str]:
        """The hub's own origin: pages served from /ui call the API same-origin."""
        return frozenset({f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"})

    def ui_policy(self, file: Path) -> str:
        """The Content-Security-Policy of an HTML file of the bundle."""
        own = sorted(self.self_origins())
        if self.ui_dir is not None and file == self.ui_dir / WIDGET_PAGE:
            return f"{WIDGET_CSP}; frame-ancestors {' '.join(own)}"
        csp = UI_CSP
        if self.shell_on():   # a Live2D runtime is WebAssembly in a data: address; still no eval and no other host
            csp = csp.replace("script-src 'self'", "script-src 'self' 'wasm-unsafe-eval'").replace("connect-src 'self'", "connect-src 'self' data:")
        return f"{csp}; frame-src {' '.join(f'{o}/ui/{WIDGET_PAGE}' for o in own)}"

    def ui_file(self, rel: str) -> tuple[int, Path | None]:
        """Map a /ui sub-path to a file inside ui_dir: (200, path) or (404 / 403, None). Never leaves the folder."""
        root = self.ui_dir
        if root is None:
            return 404, None
        try:
            rel = urllib.parse.unquote(rel, errors="strict")
        except UnicodeDecodeError:
            return 400, None
        rel = rel.strip("/") or "index.html"
        parts = rel.split("/")
        if ("\\" in rel or "\0" in rel or len(rel) > 200
                or any(p in ("", ".", "..") or p.startswith(".") for p in parts)):  # fmt: skip
            return 403, None
        path = root.joinpath(*parts)
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return 404, None
        if not resolved.is_relative_to(root) or path.is_symlink() or not resolved.is_file():
            return 403 if not resolved.is_relative_to(root) else 404, None
        if resolved.suffix.lower() not in UI_TYPES or resolved.stat().st_size > UI_MAX_FILE:
            return 403, None
        return 200, resolved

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
            told = [q for q in self._clients if q not in self._limited or event in COMPAT_EVENTS]
            for q in told:
                q.put((event, payload))
            return len(told)

    def send(self, action: Action) -> str:
        return DELIVERED if self.broadcast(action) > 0 else NO_CLIENT

    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.state.snapshot()

    def allow_body(self, route: str, limit: int) -> None:
        """V85S1: raise the POST body cap for one route (base64 audio). Other routes keep MAX_BODY."""
        self._body_limits[route.strip("/")] = max(MAX_BODY, int(limit))

    def body_limit(self, route: str) -> int:
        return self._body_limits.get(route, MAX_BODY)

    def on(self, route: str, fn: RouteHandler) -> None:
        """Register the handler for a POST route, e.g. hub.on("phone/answer", fn)."""
        self._routes[route.strip("/")] = fn

    def on_get(self, route: str, fn: Callable[[], dict[str, Any]]) -> None:
        """Register a read-only GET route, e.g. hub.on_get("context/today", fn) (AMA-20)."""
        self._get_routes[route.strip("/")] = fn

    def on_get_query(self, route: str, fn: Callable[[dict[str, str]], dict[str, Any]]) -> None:
        """Register a read-only GET route that gets the query string, e.g. "search" (AMA-22)."""
        self._get_q_routes[route.strip("/")] = fn

    def on_tree(self, prefix: str, fn: TreeHandler) -> None:
        """Register GET, POST and DELETE for every path below `prefix`: fn(method, the path parts after it, body)."""
        self._trees[prefix.strip("/")] = fn

    def on_files(self, prefix: str, fn: FileHandler) -> None:
        """Register GET of the user's own files below `prefix`. `fn` alone decides which path is a file, and which file."""
        self._files[prefix.strip("/")] = fn

    def _file(self, route: str) -> tuple[Path, str, str | None] | None:
        for prefix, fn in self._files.items():
            if route.startswith(prefix + "/"):
                try:
                    return fn(route[len(prefix) + 1 :].split("/"))
                except Exception:  # noqa: BLE001 - a feature bug must not kill the hub
                    return None
        return None

    def _tree(self, method: str, route: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        for prefix, fn in self._trees.items():
            if route.startswith(prefix + "/"):
                return _call(lambda b, fn=fn, rest=route[len(prefix) + 1 :].split("/"): fn(method, rest, b), body)
        return None

    def _get(self, route: str, query: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        qfn = self._get_q_routes.get(route)
        fn = self._get_routes.get(route)
        if fn is None and qfn is None:
            return self._tree("GET", route, {}) or (404, {"error": "not found"})
        try:
            return 200, dict(qfn(dict(query or {})) if qfn is not None else fn())  # type: ignore[misc]
        except Exception as exc:  # noqa: BLE001 - a feature bug must not kill the hub
            return 500, {"error": type(exc).__name__}

    # --- used by the request handler --------------------------------------------------

    def _confirm_policy(self) -> Any:
        """The screen confirm policy in force (None = no screen control here)."""
        return self._get("settings/screen")[1].get("confirm")

    def _subscribe(self, limited: bool = False) -> queue.Queue[_Item]:
        q: queue.Queue[_Item] = queue.Queue()
        with self._lock:
            if limited:
                self._limited.add(q)
            # auth false: this stream leaves events out. The page then asks for a new cookie (ui/app.js).
            q.put(("state", {**self.state.snapshot(), **({"auth": not limited} if self.auth is not None else {})}))
            for item in self.state.replay():
                q.put(("action", item))
            self._clients.add(q)
        return q

    def _unsubscribe(self, q: queue.Queue[_Item]) -> None:
        with self._lock:
            self._clients.discard(q)
            self._limited.discard(q)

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
            return self._tree("POST", route, body) or (404, {"error": "not found"})
        return _call(handler, body)


def post_to_hub(base_url: str, route: str, body: dict[str, Any], *, timeout_s: float = 5.0,
                token: str | None = None) -> tuple[int, dict[str, Any]]:  # fmt: skip
    """Client helper (CLI): POST JSON to a running hub. Raises OSError if it is not reachable."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never via a proxy
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/{route.strip('/')}", data=json.dumps(body).encode("utf-8"),
        method="POST", headers={"Content-Type": "application/json", **({HEADER: token} if token else {})},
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
        if origin is None:
            return True
        # UI84S1: the /ui page calls the API from the hub's own origin (only while /ui is served)
        return self.server.hub.ui_dir is not None and origin in self.server.hub.self_origins()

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
        hub = self.server.hub
        if hub.auth is not None and not hub.auth.host_ok(self.headers.get("Host"), hub.port):
            self._json(403, {"error": "host not allowed"})
            return False
        return True

    def _authorized(self) -> bool:
        hub = self.server.hub
        return hub.auth is None or hub.auth.authorized(self.headers, hub.port)

    def _allowed(self, method: str, route: str, body: dict[str, Any] | None = None) -> bool:
        """The session secret, or a call that is open without it. Answers 403 itself."""
        hub = self.server.hub
        if hub.auth is None or self._authorized() or hub.auth.open_to_all(method, route, body or {}, hub._confirm_policy):
            return True
        self._json(403, dict(REFUSED))
        return False

    def _json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # --- verbs ------------------------------------------------------------------------

    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._guard():
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", f"Content-Type, {HEADER}")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if not self._guard():
            return
        path, _, qs = self.path.partition("?")
        if path == "/ui" or path.startswith("/ui/"):
            self._static(path[3:])
            return
        path = path.rstrip("/")
        if path == "/health":
            self._json(200, self.server.hub.health())
        elif not self._allowed("GET", path.strip("/")):
            return
        elif path == "/events":
            self._events()
        elif path == "/state":
            self._json(200, self.server.hub.snapshot())
        elif (file := self.server.hub._file(path.strip("/"))) is not None:
            self._send_file(*file)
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
        route = self.path.split("?", 1)[0].strip("/")
        limit = self.server.hub.body_limit(route)
        if length < 0 or length > limit:
            if route == "api/curriculum/import" and length > limit:
                self._json(400, {"error": "The curriculum exceeds the 5 MB limit."})
                return
            self._json(413 if length > limit else 400, {"error": "bad body length"})
            return
        raw = self.rfile.read(length) if length else b""
        try:
            if route == "api/curriculum/import":
                from core.curriculum.importer import CurriculumError, decode_upload

                try:
                    body = decode_upload(raw, self.headers)
                except CurriculumError as exc:
                    self._json(400, {"error": str(exc)})
                    return
            else:
                body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, {"error": "body must be JSON"})
            return
        if not isinstance(body, dict):
            self._json(400, {"error": "body must be a JSON object"})
            return
        if not self._allowed("POST", route, body):
            return
        code, payload = self.server.hub._post(route, body)
        self._json(code, payload)

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._guard():
            return
        route = self.path.split("?", 1)[0].strip("/")
        if not self._allowed("DELETE", route):
            return
        self._json(*(self.server.hub._tree("DELETE", route, {}) or (404, {"error": "not found"})))

    def _send_file(self, file: Path, content_type: str, download: str | None) -> None:
        """A file of the user. It is never a page of this origin: no sniffing, no scripts, and not for another site."""
        try:
            data = file.read_bytes()
        except OSError:
            self._json(404, {"error": "not found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{urllib.parse.quote(download, safe='')}" if download else "inline")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if content_type != "application/pdf":      # Chrome's PDF viewer does not work under one
            self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        self.end_headers()
        self.wfile.write(data)

    def _static(self, rel: str) -> None:
        """UI84S1: GET /ui/* from the bundle folder (no listing, no symlinks, no dot files, known types only)."""
        if rel == "" and self.server.hub.ui_dir is not None:  # /ui -> /ui/ so relative asset paths resolve
            self.send_response(308)
            self.send_header("Location", "/ui/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        code, file = self.server.hub.ui_file(rel)
        if file is None:
            self._json(code, {"error": "not found" if code == 404 else "forbidden"})
            return
        try:
            data = file.read_bytes()
        except OSError:
            self._json(404, {"error": "not found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", UI_TYPES[file.suffix.lower()])
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if file.suffix.lower() == ".html":
            self.send_header("Content-Security-Policy", self.server.hub.ui_policy(file))
            hub = self.server.hub
            if hub.auth is not None and file.name != WIDGET_PAGE and hub.auth.gives_cookie(self._authorized()):
                self.send_header("Set-Cookie", hub.auth.set_cookie(hub.port))
        self.end_headers()
        self.wfile.write(data)

    def _events(self) -> None:
        hub = self.server.hub
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        q = hub._subscribe(limited=not self._authorized())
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
