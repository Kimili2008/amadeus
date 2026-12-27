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
voice sink. That line is the answer to the user's own request, so it does not go
through the Gatekeeper (Focus mode must not silence it). Success is never claimed: exit
code 0 does not prove that Focus changed, so nothing is said then.

State {"mode": "off"|"study"|"sleep", "since", "shrunk"} is persisted in
data/state/study.json and re-applied to the Gatekeeper at startup. Every shortcut run is
written to the actions audit (type "shortcut").
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import lines
from core.actions import ActionAudit
from core.clock import Clock
from core.config import StudyConfig
from core.gatekeeper import Gatekeeper
from core.shortcuts import ShortcutResult, ShortcutRunner

MODES = ("off", "study", "sleep")
OPS = {"enter": "study", "exit": "off", "sleep": "sleep"}
# Payload written to --input-path for the bundled "Amadeus Focus" shortcut.
BUNDLED_INPUT = {"enter": "study", "exit": "off", "sleep": "sleep"}


def failure_line(result: ShortcutResult, timeout_s: float) -> str | None:
    """The line to say for a failed run; None after a normal finish (no success claim)."""
    if result.ok:
        return None
    if result.timed_out:
        return lines.get("study_timeout", name=result.name, seconds=int(round(timeout_s)))
    return lines.get("study_failed", name=result.name)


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
        self.room: Any = None  # STUDY-ROOM: core/study_room.py puts itself here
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
        if op != "enter":
            refused = self.strict_refusal(op, source)  # STUDY-ROOM: the one gate every path goes through
            if refused is not None:
                return refused
        window_op = self._apply(mode, allow_window=window)
        name, payload = self._target(op)
        self._notify(op, mode, name)
        self._audit("study", {"op": op, "mode": mode, "window": window_op, "shortcut": name}, "accepted", source=source)
        self._spawn(lambda n=name, p=payload: self._run_shortcut(n, op, p))
        if op != "enter" and self.room is not None:
            self.room.on_study_left()
        return 200, {"ok": True, "started": True, "mode": mode, "shortcut": name, "input": payload}

    def strict_refusal(self, op: str, source: str) -> tuple[int, dict[str, Any]] | None:
        """STUDY-ROOM: while a study lock runs, nothing ends study mode before its time: not voice, text, the
        page, the CLI nor a report from the app. None when no study lock runs."""
        flow = getattr(self, "lock_flow", None)
        until = flow.strict_until() if flow is not None else None
        if until is None:
            return None
        hhmm = until.astimezone(flow.tz).strftime("%H:%M")
        self._audit("study", {"op": op, "mode": self.mode, "locked_until": until.isoformat()}, "refused", source=source,
                    note="strict lock")  # fmt: skip
        return 409, {"ok": False, "refused": True, "mode": self.mode, "locked": True, "until": hhmm,
                     "error": f"Locked until {hhmm}. It can't be ended early."}  # fmt: skip

    def voice_exit_refusal(self) -> tuple[int, dict[str, Any]] | None:
        """LANG2: a spoken request (keyword fallback, LLM tool call) never ends study mode or an
        active lock. The user rejected any voice exit from study mode; only the lock end (LockFlow.ended), the
        CLI and debug calls can. Sleep mode without a lock can still be ended by voice."""
        if self.room is not None and self.room.open_session():
            return None  # STUDY-ROOM: a session without a strict lock may be ended by voice (request() still checks)
        flow = getattr(self, "lock_flow", None)
        try:
            locked = flow is not None and flow.phase() == "locked"
        except Exception:  # noqa: BLE001 - no lock info: fall back to the study mode alone
            locked = False
        mode = self.mode
        if mode != "study" and not locked:
            return None
        reason = "lock active" if locked else "study mode"
        self._audit("study", {"op": "exit", "mode": mode, "locked": locked}, "refused", source="speech",
                    note=f"voice cannot end study ({reason})")
        return 409, {"ok": False, "refused": True, "mode": mode, "locked": locked,
                     "error": "study mode cannot be ended by voice; it ends when the lock ends"}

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
                except Exception as exc:  # noqa: BLE001 - voice unavailable: at least it is audited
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
                if op == "exit" and source == "speech":
                    refused = self.voice_exit_refusal()  # LANG2: hard rule, outside the LLM
                    if refused is not None:
                        return refused
                if op == "enter" and self.enter_gate is not None and self.cfg.enabled:
                    gated = self.enter_gate(body, str(source))  # LOCK1: study lock card instead
                    if gated is not None:
                        return gated
                return self.request(op, source=str(source))

            return handle

        for op in OPS:
            hub.on(f"study/{op}", route(op))
        hub.on_get("study/status", self.status)
