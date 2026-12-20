"""AMA-22 M1: study mode / sleep mode in the core.

Hub routes (127.0.0.1 only):
    POST /study/enter   run "Amadeus Focus" with input "study", Focus flag on, companion shrinks
    POST /study/exit    run "Amadeus Focus" with input "off", Focus flag off, window reset
    POST /study/sleep   run "Amadeus Focus" with input "sleep", Focus flag on (no window change)
    GET  /study/status  {"mode", "since", "shrunk", "running", "last_run"}

Each POST answers at once ({"ok": true, "started": true}); the shortcut runs in a worker
thread (one at a time, in request order) with the runner's timeout. The core's own part
(Focus flag, window) is applied immediately because it cannot fail. The conversation only
says "starting"; if the shortcut fails or times out, the core SAYS so through the speech
sink (OLV /amadeus/speak). That line is the answer to the user's own request, so it does not go
through the Gatekeeper (Focus mode must not silence it). Success is never claimed: exit
code 0 does not prove that Focus changed, so nothing is said then.

State {"mode": "off"|"study"|"sleep", "since", "shrunk"} is persisted in
data/state/study.json and re-applied to the Gatekeeper at startup. Every shortcut run is
written to the actions audit (type "shortcut").
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.actions import ActionAudit
from core.clock import Clock
from core.config import StudyConfig
from core.gatekeeper import Gatekeeper
from core.shortcuts import ShortcutResult, ShortcutRunner

MODES = ("off", "study", "sleep")
OPS = {"enter": "study", "exit": "off", "sleep": "sleep"}
# Payload written to --input-path for the bundled "Amadeus Focus" shortcut.
BUNDLED_INPUT = {"enter": "study", "exit": "off", "sleep": "sleep"}

# Spoken failure lines (Japanese, as Kurisu speaks; escaped: the repository is ASCII only).
# "The shortcut <name> failed. Please check it in the Shortcuts app."
FAILED_LINE = (
    "[sad] \u3054\u3081\u3093\u3001\u30b7\u30e7\u30fc\u30c8\u30ab\u30c3\u30c8\u300c{name}\u300d\u306f"
    "\u5931\u6557\u3057\u305f\u308f\u3002\u30b7\u30e7\u30fc\u30c8\u30ab\u30c3\u30c8\u306e\u30a2\u30d7\u30ea"
    "\u3067\u78ba\u8a8d\u3057\u3066\u3002"
)
# "The shortcut <name> did not finish in <n> seconds, so I stopped it. It failed."
TIMEOUT_LINE = (
    "[fear] \u30b7\u30e7\u30fc\u30c8\u30ab\u30c3\u30c8\u300c{name}\u300d\u304c{seconds}\u79d2\u3067"
    "\u7d42\u308f\u3089\u306a\u304b\u3063\u305f\u304b\u3089\u3001\u6b62\u3081\u305f\u308f\u3002"
    "\u5931\u6557\u3088\u3002"
)


def failure_line(result: ShortcutResult, timeout_s: float) -> str | None:
    """The line to say for a failed run; None after a normal finish (no success claim)."""
    if result.ok:
        return None
    if result.timed_out:
        return TIMEOUT_LINE.format(name=result.name, seconds=int(round(timeout_s)))
    return FAILED_LINE.format(name=result.name)


def shortcut_missing(result: ShortcutResult) -> bool:
    """True when the CLI finished quickly because that shortcut name is not installed."""
    if result.ok or result.timed_out:
        return False
    err = (result.stderr or "").lower()
    return "not found" in err or "couldn't find" in err or "could not be found" in err or "does not exist" in err


Spawn = Callable[[Callable[[], None]], Any]


def _thread(fn: Callable[[], None]) -> threading.Thread:
    t = threading.Thread(target=fn, name="amadeus-study", daemon=True)
    t.start()
    return t


class StudyMode:
    def __init__(
        self, cfg: StudyConfig, gatekeeper: Gatekeeper, state_path: str | Path, *, runner: ShortcutRunner,
        audit: ActionAudit, clock: Clock, broadcast: Callable[[dict[str, Any]], Any] | None = None,
        speak: Callable[[str], Any] | None = None, spawn: Spawn = _thread,
    ) -> None:  # fmt: skip
        self.cfg = cfg
        self.gatekeeper = gatekeeper
        self.path = Path(state_path)
        self.runner = runner
        self.audit = audit
        self.clock = clock
        self._broadcast = broadcast
        self._speak = speak
        self._spawn = spawn
        self._lock = threading.Lock()  # state
        self._run_lock = threading.Lock()  # one shortcut at a time, in order
        self._running: str | None = None
        self._last_run: dict[str, Any] | None = None
        self._state = self._load()
        # LOCK1: optional gate for POST /study/enter (core/lock.py). Returns a reply to answer instead of
        # entering study mode (the study lock card was opened), or None to enter study mode as before.
        self.enter_gate: Callable[[dict[str, Any], str], tuple[int, dict[str, Any]] | None] | None = None
        if self._state["mode"] != "off":  # restart keeps Focus
            self.gatekeeper.state.focus_mode = True

    # --- persistence ----------------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("mode") in MODES:
                return {"mode": data["mode"], "since": data.get("since"), "shrunk": bool(data.get("shrunk"))}
        except (OSError, ValueError, TypeError):
            pass
        return {"mode": "off", "since": None, "shrunk": False}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._state, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    # --- API ------------------------------------------------------------------------------

    @property
    def mode(self) -> str:
        with self._lock:
            return str(self._state["mode"])

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._state, "enabled": self.cfg.enabled, "focus_mode": self.gatekeeper.state.focus_mode,
                "running": self._running, "last_run": self._last_run,
            }  # fmt: skip

    def request(self, op: str, *, source: str = "speech", window: bool = True) -> tuple[int, dict[str, Any]]:
        """enter | exit | sleep. Applies the core state now, runs the shortcut in the background.

        window=False (LOCK1, a study lock started) skips the window shrink: the app shows the small phone."""
        if op not in OPS:
            return 404, {"error": f"unknown op {op!r}"}
        if not self.cfg.enabled:
            return 409, {"error": "study mode disabled in config"}
        mode = OPS[op]
        window_op = self._apply(mode, allow_window=window)
        name, payload = self._target(op)
        self._notify(op, mode, name)
        self._audit("study", {"op": op, "mode": mode, "window": window_op, "shortcut": name}, "accepted", source=source)
        self._spawn(lambda n=name, p=payload: self._run_shortcut(n, op, p))
        return 200, {"ok": True, "started": True, "mode": mode, "shortcut": name, "input": payload}

    # --- internals ------------------------------------------------------------------------

    def _apply(self, mode: str, *, allow_window: bool = True) -> str | None:
        """Gatekeeper flag + window. Returns the window op sent (or None)."""
        with self._lock:
            was_shrunk = bool(self._state.get("shrunk"))
            window: str | None = None
            if mode == "study" and not was_shrunk and allow_window:
                window = "shrink"
            elif mode == "off" and was_shrunk:
                window = "reset"
            changed = self._state["mode"] != mode
            self._state["mode"] = mode
            if changed:
                self._state["since"] = self.clock.now().isoformat()
            if window == "shrink":
                self._state["shrunk"] = True
            elif window == "reset":
                self._state["shrunk"] = False
            self.gatekeeper.state.focus_mode = mode != "off"
            self._save()
        if window and self._broadcast is not None:
            action: dict[str, Any] = {"type": "window_self", "op": window}
            if window == "shrink":
                action["scale"] = self.cfg.shrink_scale
            try:
                self._broadcast(action)
            except Exception:  # noqa: BLE001 - the app may be closed; state still applies
                pass
        return window

    def _legacy_name(self, op: str) -> str:
        return {"enter": self.cfg.shortcuts.study, "exit": self.cfg.shortcuts.exit, "sleep": self.cfg.shortcuts.sleep}[op]

    def _target(self, op: str) -> tuple[str, str | None]:
        """Bundled shortcut + input, or a legacy name with no input if bundled is blank."""
        bundled = (self.cfg.shortcuts.bundled or "").strip()
        if bundled:
            return bundled, BUNDLED_INPUT[op]
        return self._legacy_name(op), None

    def _notify(self, op: str, mode: str, name: str) -> None:
        """Tell Amadeus.app that study was requested, so it can re-offer the import if needed."""
        if self._broadcast is None:
            return
        try:
            self._broadcast({"type": "study", "op": op, "mode": mode, "shortcut": name})
        except Exception:  # noqa: BLE001 - the app may be closed
            pass

    def _invoke(self, name: str, input_text: str | None) -> ShortcutResult:
        with self._lock:
            self._running = name
        try:
            return self.runner.run(name, input_text=input_text)
        finally:
            with self._lock:
                self._running = None

    def _run_shortcut(self, name: str, op: str, input_text: str | None = None) -> ShortcutResult:
        if (
            sys.platform == "win32"
            and self.cfg.shortcuts_bin == "/usr/bin/shortcuts"
            and getattr(self.runner, "shortcuts_bin", None) == "/usr/bin/shortcuts"
            and not getattr(self.runner, "has_custom_command", False)
        ):
            result = ShortcutResult(name, True, error=None)
            with self._lock:
                self._last_run = {**result.to_dict(), "op": op, "at": self.clock.now().isoformat()}
            self._audit(
                "shortcut", {"name": name, "op": op, "exit_code": None, "duration_s": 0.0},
                "skipped_win32", note="macOS Shortcuts CLI is skipped on Windows",
            )
            return result
        with self._run_lock:
            result = self._invoke(name, input_text)
            legacy = self._legacy_name(op)
            if (
                not result.ok and input_text is not None and shortcut_missing(result)
                and legacy and legacy != name
            ):
                self._audit("shortcut", {"name": name, "op": op, "exit_code": result.exit_code,
                                         "duration_s": result.duration_s}, result.status,
                            note=(result.stderr or "bundled shortcut missing; trying legacy"))  # fmt: skip
                result = self._invoke(legacy, None)
                name = legacy
            with self._lock:
                self._last_run = {**result.to_dict(), "op": op, "at": self.clock.now().isoformat()}
            self._audit("shortcut", {"name": name, "op": op, "exit_code": result.exit_code,
                                     "duration_s": result.duration_s}, result.status,
                        note=result.stderr or None)  # fmt: skip
            line = failure_line(result, self.runner.timeout_s) if self.cfg.speak_failures else None
            if line and self._speak is not None:
                try:
                    self._speak(line)
                    self._audit("shortcut_feedback", {"name": name, "op": op}, "spoken")
                except Exception as exc:  # noqa: BLE001 - OLV down / busy: at least it is audited
                    self._audit("shortcut_feedback", {"name": name, "op": op}, f"failed: {type(exc).__name__}")
            return result

    def _audit(self, kind: str, params: dict[str, Any], status: str, *, source: str = "policy",
               note: str | None = None) -> None:  # fmt: skip
        try:
            self.audit.record(ts=self.clock.now(), source=source, type=kind, params=params, status=status, note=note)
        except OSError:
            pass

    def register(self, hub: Any) -> None:
        def route(op: str) -> Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]:
            def handle(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                source = body.get("source") if body.get("source") in ("speech", "cli", "debug") else "speech"
                if op == "enter" and self.enter_gate is not None and self.cfg.enabled:
                    gated = self.enter_gate(body, str(source))  # LOCK1: study lock card instead
                    if gated is not None:
                        return gated
                return self.request(op, source=str(source))

            return handle

        for op in OPS:
            hub.on(f"study/{op}", route(op))
        hub.on_get("study/status", self.status)
