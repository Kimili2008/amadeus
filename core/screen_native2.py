"""NATIVE2: Freefall parity, phase 2 (used by core/screen.py).

- Live streaming mode: Freefall's realtime voice + screen model (`freefall-client connect --live`), with a
  provider picked by a short name (gemini, openai, qwen, fake). Every line the live model writes still goes
  through the brain's dispatch -> the Amadeus hook (study-lock `check_line`, the confirm card for risky lines).
- Guide / draw / point: overlay drawings (`point`, `circle`, `arrow`, `highlight`, `clear`) as Freefall draw
  lines through `freefall_act`. They show, they never act; `point "words"` (the pointer lane, which clicks)
  is never built here.
- MCP gate: Amadeus-side calls to the Freefall MCP server go through the study lock and the risky-action
  confirmation before they reach Freefall (the brain's hook checks them again).
- Speculative feed: partial ASR transcripts -> `ScreenController.precheck(partial)`, debounced, never blocking.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from typing import Any

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")

# short provider names -> Freefall live provider specs (config screen.live.providers overrides these)
DEFAULT_LIVE_PROVIDERS: dict[str, str] = {
    "gemini": "gemini-live:gemini-4-live",
    "openai": "openai-realtime:gpt-realtime",
    "qwen": "qwen-omni:qwen-omni-turbo-realtime",
    "fake": "fake:fixture",
}

DRAW_KINDS = ("point", "circle", "arrow", "highlight", "clear")
MAX_COORD = 20000
MAX_LABEL = 80
_TARGET = re.compile(r"^#\d{1,4}$")

# MCP tools Amadeus may call through /screen/mcp (each one gated below)
MCP_TOOLS = ("freefall_tasks", "freefall_task_status", "freefall_run_task", "freefall_act", "freefall_point",
             "freefall_decide", "freefall_stop", "freefall_set_mode", "freefall_observe")  # fmt: skip
MCP_MODES = ("dry-run", "background", "guide")  # drive needs the app's consent; never through MCP


class GateError(ValueError):
    """A request refused by a hard code check (study lock, risky action not confirmed, bad input)."""

    def __init__(self, message: str, *, code: int = 403, refused: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.refused = refused


# --- live -------------------------------------------------------------------------------------------------


def live_spec(provider: str | None, providers: dict[str, str], default: str) -> tuple[str, str]:
    """(short name, Freefall spec) for a provider name; ValueError when unknown. A full spec whose vendor is a
    known name (e.g. `gemini-live:gemini-4-live`) is accepted only when it is listed."""
    name = (provider or default or "").strip().lower()
    if name in providers:
        return name, providers[name]
    for short, spec in providers.items():
        if name == spec.lower():
            return short, spec
    raise ValueError("provider must be one of " + ", ".join(sorted(providers)))


class LiveState:
    """What the core knows about the live session (the client reports `live on/off` in its log)."""

    def __init__(self) -> None:
        self.on = False
        self.provider: str | None = None
        self.spec: str | None = None
        self.started_at: float | None = None
        self.error: str | None = None
        self._lock = threading.Lock()

    def set(self, on: bool, provider: str | None = None, spec: str | None = None, error: str | None = None) -> None:
        with self._lock:
            self.on = on
            self.provider = provider if on else self.provider
            self.spec = spec if on else None
            self.started_at = time.time() if on else None
            self.error = error

    def get(self) -> dict[str, Any]:
        with self._lock:
            return {"on": self.on, "provider": self.provider if self.on else None, "spec": self.spec,
                    "started_at": self.started_at, "error": self.error}  # fmt: skip


# --- draw ---------------------------------------------------------------------------------------------------


def _num(body: dict[str, Any], key: str) -> int:
    v = body.get(key)
    if isinstance(v, bool) or not isinstance(v, int | float) or not 0 <= v <= MAX_COORD:
        raise GateError(f"{key} must be a number between 0 and {MAX_COORD}", code=400, refused=False)
    return int(round(v))


def _label(body: dict[str, Any]) -> str:
    raw = body.get("label")
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str):
        raise GateError("label must be text", code=400, refused=False)
    text = "".join(ch for ch in raw if ch.isprintable()).replace('"', "'").replace("\\", "/").strip()[:MAX_LABEL]
    return f' "{text}"' if text else ""


def _color(body: dict[str, Any]) -> str:
    c = body.get("color")
    if c is None or c == "":
        return ""
    if not isinstance(c, str) or not re.fullmatch(r"[a-z]{3,12}|#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", c):
        raise GateError("color must be a colour name or #RRGGBB", code=400, refused=False)
    return f" color={c}"


def draw_line(body: dict[str, Any]) -> str:
    """One Freefall draw / guide line from a request body. `target` "#N" = an accessibility element."""
    kind = str((body or {}).get("kind") or "").strip().lower()
    if kind not in DRAW_KINDS:
        raise GateError("kind must be one of " + ", ".join(DRAW_KINDS), code=400, refused=False)
    if kind == "clear":
        return "clear"
    label = _label(body)
    opts = _color(body) + (" keep" if body.get("keep") is True else "")
    target = body.get("target")
    if target is not None:
        if not isinstance(target, str) or not _TARGET.match(target.strip()):
            raise GateError('target must look like "#N"', code=400, refused=False)
        return f"{kind} {target.strip()}{label}{opts}"
    if kind == "point":
        # `point X Y` = the guide pointer (point_at); never `point "words"` (the pointer lane clicks)
        return f"point {_num(body, 'x')} {_num(body, 'y')}{label}{opts}"
    if kind == "circle":
        r = _num(body, "r") if "r" in body else 40
        return f"circle {_num(body, 'x')} {_num(body, 'y')} {max(r, 1)}{label}{opts}"
    if kind == "arrow":
        return f"arrow {_num(body, 'x1')} {_num(body, 'y1')} {_num(body, 'x2')} {_num(body, 'y2')}{label}{opts}"
    w, h = _num(body, "w"), _num(body, "h")
    if w < 1 or h < 1:
        raise GateError("w and h must be at least 1", code=400, refused=False)
    return f"highlight {_num(body, 'x')} {_num(body, 'y')} {w} {h}{label}{opts}"


# --- MCP gate -----------------------------------------------------------------------------------------------

_VERB = re.compile(r"^\s*([a-z_]+)\b(.*)$", re.S)


def line_verb(line: str) -> tuple[str, str]:
    m = _VERB.match(line or "")
    return (m.group(1), m.group(2).strip()) if m else ("", (line or "").strip())


def gate_mcp_call(tool: str, args: dict[str, Any], *, check_task: Callable[[str], str | None],
                  check_line: Callable[[str, Any], str | None], is_risky: Callable[[str], bool],
                  confirm: Callable[[str, str, str], bool]) -> dict[str, Any]:  # fmt: skip
    """Validate one MCP call before it reaches Freefall. Returns the (cleaned) arguments, or raises GateError.
    Study lock: task / point words and every act line. Risky: any send / delete / pay / password words need the
    confirm card, whatever the confirm policy."""
    if tool not in MCP_TOOLS:
        raise GateError("tool must be one of " + ", ".join(MCP_TOOLS), code=400, refused=False)
    args = dict(args or {})
    if tool in ("freefall_run_task", "freefall_point"):
        key = "text" if tool == "freefall_run_task" else "instruction"
        text = str(args.get(key) or "").strip()[:500]
        if not text:
            raise GateError(f"{key} required", code=400, refused=False)
        why = check_task(text)
        if why:
            raise GateError(f"lock: {why}")
        if tool == "freefall_run_task" and args.get("mode") is not None and args["mode"] not in MCP_MODES:
            raise GateError("mode must be one of " + ", ".join(MCP_MODES) + " (drive needs the app's consent)")
        if is_risky(text) and not confirm(text, text, "risky action through MCP"):
            raise GateError("not confirmed (risky action)")
        args[key] = text
    elif tool == "freefall_act":
        lines = args.get("lines")
        if not isinstance(lines, list) or not lines or not all(isinstance(x, str) for x in lines):
            raise GateError("lines must be a non-empty list of strings", code=400, refused=False)
        for line in lines:
            verb, rest = line_verb(line)
            if verb == "point" and rest.startswith('"'):
                raise GateError("point with words drives the pointer lane; use freefall_point")
            why = check_line(verb, rest) or check_task(rest)
            if why:
                raise GateError(f"lock: {why}")
            if is_risky(line) and not confirm(line, line, "risky line through MCP"):
                raise GateError("not confirmed (risky action)")
    elif tool == "freefall_set_mode":
        if args.get("mode") not in MCP_MODES:
            raise GateError("mode must be one of " + ", ".join(MCP_MODES) + " (drive needs the app's consent)")
    return args


# --- speculative partial transcripts -----------------------------------------------------------------------


class SpeculativeFeed:
    """Partial ASR transcripts -> `precheck(partial)`, debounced (the newest partial wins), on a timer thread
    so the caller (the ASR relay route) never waits. `enabled()` is read on every partial: screen control off,
    no Decider or speculative off = nothing happens. The final words flush a pending partial right away, so
    the Decider's `decide(final)` finds a warm (or in-flight) pre-check."""

    def __init__(self, precheck: Callable[[str], Any], *, enabled: Callable[[], bool] = lambda: True,
                 debounce_ms: int = 200, min_chars: int = 3, log: Callable[[str], Any] | None = None) -> None:  # fmt: skip
        self._precheck = precheck
        self._enabled = enabled
        self.debounce_s = max(0, debounce_ms) / 1000.0
        self.min_chars = min_chars
        self.log = log
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._pending: str | None = None
        self.sent: list[str] = []  # words handed to precheck (newest last, capped)
        self.partials = 0

    def _ok(self, text: str) -> bool:
        try:
            return len(text) >= self.min_chars and bool(self._enabled())
        except Exception:  # noqa: BLE001
            return False

    def feed(self, text: Any, final: bool = False) -> None:
        """Never raises, never blocks."""
        try:
            words = (text if isinstance(text, str) else "").strip()[:400]
            if final:
                self._flush(words)
                return
            if not self._ok(words):
                return
            with self._lock:
                self.partials += 1
                self._pending = words
                if self._timer is not None:
                    self._timer.cancel()
                self._timer = threading.Timer(self.debounce_s, self._fire)
                self._timer.daemon = True
                self._timer.start()
        except Exception as exc:  # noqa: BLE001 - speech must never fail because of a pre-check
            if self.log:
                self.log(f"screen: speculative feed error ({type(exc).__name__})")

    def _flush(self, final_words: str) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            pending, self._pending = self._pending, None
        # the final words differ from the last partial: pre-check them now (same thread budget, still async)
        target = final_words or pending or ""
        if target and self._ok(target) and (not self.sent or self.sent[-1] != target):
            threading.Thread(target=self._send, args=(target,), name="amadeus-spec-final", daemon=True).start()

    def _fire(self) -> None:
        with self._lock:
            words, self._pending, self._timer = self._pending, None, None
        if words:
            self._send(words)

    def _send(self, words: str) -> None:
        if not self._ok(words):
            return
        self.sent.append(words)
        del self.sent[:-16]
        try:
            self._precheck(words)
        except Exception as exc:  # noqa: BLE001
            if self.log:
                self.log(f"screen: precheck error ({type(exc).__name__})")

    def cancel(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer, self._pending = None, None
