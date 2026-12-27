"""Action protocol: whitelist, clamps, audit and dispatch (see docs/jarvis-actions.md).

An action is JSON `{"type": str, ...params}` from the LLM (optional `actions` list in its
output) or from policy code. Unknown types and bad params are dropped and audited, never
raised. Accepted actions go to every consumer listed for their type ("browser" = the hub's
SSE clients, "desktop" = native macOS actions).
"""

from __future__ import annotations

import json
import math
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from core.clock import Clock

Source = str  # "llm" | "policy"

LLM_ALLOWED = frozenset({"dim", "clear_overlay", "notify", "window_self", "dismiss_window"})
MAX_LLM_ACTIONS = 3

CONSUMERS: dict[str, tuple[str, ...]] = {
    "dim": ("browser",),
    "clear_overlay": ("browser",),
    "crt_off": ("browser",),
    "phone_ring": ("browser",),
    "phone_missed": ("browser",),
    "phone_end": ("browser",),
    "notify": ("desktop",),
    "summon": ("browser",),  # #4 summon HUD (demo/trigger only)
    "motion": ("browser",),  # Live2D test motions (demo/trigger only)
    "window_self": ("browser",),  # resize the Amadeus browser window (+ a small gesture)
    "dismiss_window": ("desktop", "browser"),  # slide the frontmost other window off to the left
    "window_restore": ("desktop",),  # bring the last dismissed window back (policy/trigger only)
}

HUD_STATES = ("on", "off")
MOTIONS = ("dismiss", "lean", "perch", "stop")
WINDOW_OPS = ("grow", "shrink", "set", "reset")
WINDOW_ANCHORS = ("center", "left", "right")
WINDOW_SCALE_DEFAULT = {"grow": 1.25, "shrink": 0.8}


class _Drop(ValueError):
    """A parameter is unusable; the whole action is dropped."""


@dataclass(frozen=True)
class Action:
    type: str
    params: dict[str, Any] = field(default_factory=dict)
    source: Source = "policy"
    note: str | None = None  # clamp / ignored-key notes from validation

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, **self.params}

    @property
    def consumers(self) -> tuple[str, ...]:
        return CONSUMERS.get(self.type, ())


@dataclass(frozen=True)
class Dropped:
    raw: Any
    note: str

    @property
    def type(self) -> str | None:
        t = self.raw.get("type") if isinstance(self.raw, dict) else None
        return t if isinstance(t, str) else None


# --- param checkers -------------------------------------------------------------------


def _number(raw: dict[str, Any], key: str, lo: float, hi: float, notes: list[str], *,
            default: float | None = None, integer: bool = False) -> float | int:  # fmt: skip
    if key not in raw or raw[key] is None:
        if default is None:
            raise _Drop(f"missing {key}")
        return default
    v = raw[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise _Drop(f"bad {key}: {v!r}")
    clamped = min(max(v, lo), hi)
    if integer:
        clamped = int(round(clamped))
    if clamped != v:
        notes.append(f"{key} clamped {v}->{clamped}")
    return clamped


def _text(raw: dict[str, Any], key: str, max_len: int, notes: list[str]) -> str:
    v = raw.get(key)
    if not isinstance(v, str) or not v.strip():
        raise _Drop(f"missing {key}")
    v = v.strip()
    if len(v) > max_len:
        notes.append(f"{key} truncated to {max_len}")
        v = v[:max_len]
    return v


def _iso(raw: dict[str, Any], key: str) -> str:
    v = raw.get(key)
    if not isinstance(v, str):
        raise _Drop(f"missing {key}")
    try:
        datetime.fromisoformat(v)
    except ValueError as exc:
        raise _Drop(f"bad {key}: not ISO time") from exc
    return v


def _check_dim(r: dict[str, Any], n: list[str]) -> dict[str, Any]:
    return {"level": float(_number(r, "level", 0.0, 0.85, n)),
            "fade_ms": _number(r, "fade_ms", 0, 5000, n, default=1500, integer=True)}  # fmt: skip


def _no_params(_: dict[str, Any], __: list[str]) -> dict[str, Any]:
    return {}


def _check_ring(r: dict[str, Any], n: list[str]) -> dict[str, Any]:
    return {"call_id": _text(r, "call_id", 32, n), "title": _text(r, "title", 40, n),
            "timeout_s": _number(r, "timeout_s", 10, 120, n, default=45, integer=True)}  # fmt: skip


def _check_missed(r: dict[str, Any], n: list[str]) -> dict[str, Any]:
    return {"call_id": _text(r, "call_id", 32, n), "title": _text(r, "title", 40, n), "at": _iso(r, "at")}


def _check_end(r: dict[str, Any], n: list[str]) -> dict[str, Any]:
    return {"call_id": _text(r, "call_id", 32, n)}


def _check_notify(r: dict[str, Any], n: list[str]) -> dict[str, Any]:
    return {"text": _text(r, "text", 80, n)}


def _choice(raw: dict[str, Any], key: str, allowed: tuple[str, ...]) -> str:
    v = raw.get(key)
    v = v.strip().lower() if isinstance(v, str) else v
    if v not in allowed:
        raise _Drop(f"bad {key}: {raw.get(key)!r} (one of {', '.join(allowed)})")
    return v


def _check_summon(r: dict[str, Any], _: list[str]) -> dict[str, Any]:
    return {"state": _choice(r, "state", HUD_STATES)}


def _check_motion(r: dict[str, Any], _: list[str]) -> dict[str, Any]:
    return {"name": _choice(r, "name", MOTIONS)}


def _check_window_self(r: dict[str, Any], n: list[str]) -> dict[str, Any]:
    op = _choice(r, "op", WINDOW_OPS)
    out: dict[str, Any] = {"op": op}
    if op in WINDOW_SCALE_DEFAULT:
        out["scale"] = float(_number(r, "scale", 0.5, 2.0, n, default=WINDOW_SCALE_DEFAULT[op]))
    elif op == "set":
        if r.get("w") is None and r.get("h") is None:
            raise _Drop("set needs w and/or h")
        for key in ("w", "h"):
            if r.get(key) is not None:
                out[key] = float(_number(r, key, 0.3, 1.0, n))
    if op != "reset":
        out["anchor"] = _choice(r, "anchor", WINDOW_ANCHORS) if r.get("anchor") is not None else "center"
    return out


_CHECKERS: dict[str, Callable[[dict[str, Any], list[str]], dict[str, Any]]] = {
    "dim": _check_dim,
    "clear_overlay": _no_params,
    "crt_off": _no_params,
    "phone_ring": _check_ring,
    "phone_missed": _check_missed,
    "phone_end": _check_end,
    "notify": _check_notify,
    "summon": _check_summon,
    "motion": _check_motion,
    "window_self": _check_window_self,
    "dismiss_window": _no_params,
    "window_restore": _no_params,
}
_KNOWN_KEYS = {
    "dim": {"level", "fade_ms"},
    "phone_ring": {"call_id", "title", "timeout_s"},
    "phone_missed": {"call_id", "title", "at"},
    "phone_end": {"call_id"},
    "notify": {"text"},
    "summon": {"state"},
    "motion": {"name"},
    "window_self": {"op", "scale", "w", "h", "anchor"},
}


def parse_action(raw: Any, source: Source) -> Action | Dropped:
    """Validate one raw action. Never raises."""
    if not isinstance(raw, dict):
        return Dropped(raw, "not an object")
    kind = raw.get("type")
    if not isinstance(kind, str) or kind not in _CHECKERS:
        return Dropped(raw, f"unknown type {kind!r}")
    if source == "llm" and kind not in LLM_ALLOWED:
        return Dropped(raw, f"type {kind} not allowed from llm")
    notes: list[str] = []
    try:
        params = _CHECKERS[kind](raw, notes)
    except _Drop as exc:
        return Dropped(raw, str(exc))
    extra = sorted(k for k in raw if k != "type" and k not in _KNOWN_KEYS.get(kind, set()))
    if extra:
        notes.append(f"ignored keys: {', '.join(map(str, extra))}")
    return Action(kind, params, source, "; ".join(notes) or None)


def parse_actions(raw: Any, source: Source) -> tuple[list[Action], list[Dropped]]:
    """Validate a list of raw actions -> (accepted, dropped). Never raises."""
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], [Dropped(raw, "actions must be a list")]
    accepted: list[Action] = []
    dropped: list[Dropped] = []
    for item in raw:
        result = parse_action(item, source)
        if isinstance(result, Dropped):
            dropped.append(result)
        elif source == "llm" and len(accepted) >= MAX_LLM_ACTIONS:
            dropped.append(Dropped(item, f"more than {MAX_LLM_ACTIONS} llm actions"))
        else:
            accepted.append(result)
    return accepted, dropped


# --- audit ----------------------------------------------------------------------------


class ActionAudit:
    """Append-only JSONL: {ts, source, type, params, status, targets, batch_id, note}."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(self, *, ts: datetime, source: Source, type: str | None, params: Any, status: str,
               targets: dict[str, str] | None = None, batch_id: str | None = None,
               note: str | None = None, **extra: Any) -> None:  # fmt: skip
        entry = {
            "ts": ts.isoformat(), "source": source, "type": type, "params": params, "status": status,
            "targets": targets or {}, "batch_id": batch_id, "note": note,
        }  # fmt: skip
        # v0.8.3 tools: extra structured keys (tier, call_id, ...); the fixed keys above always win
        entry.update({k: v for k, v in extra.items() if k not in entry})
        line = json.dumps(entry, ensure_ascii=False, default=repr) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)

    def read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines() if x.strip()]


# --- dispatch -------------------------------------------------------------------------


class ActionTarget(Protocol):
    """A consumer of actions. `send` returns "delivered" or a failure status; never raises."""

    name: str  # "browser" | "desktop"

    def send(self, action: Action) -> str: ...


DELIVERED = "delivered"


@dataclass
class ActionDispatcher:
    targets: Sequence[ActionTarget]
    audit: ActionAudit
    clock: Clock

    def submit(self, raw: Any, source: Source, *, batch_id: str | None = None) -> list[Action]:
        """Parse raw actions, audit the dropped ones, dispatch the rest. Returns accepted actions."""
        accepted, dropped = parse_actions(raw, source)
        for d in dropped:
            self._audit_drop(d.raw, source, d.note, batch_id)
        for action in accepted:
            self.dispatch(action, batch_id=batch_id)
        return accepted

    def drop_all(self, raw: Any, source: Source, note: str, *, batch_id: str | None = None) -> None:
        """Audit raw actions that will not run (e.g. the line was not spoken)."""
        items: Iterable[Any] = raw if isinstance(raw, list) else [raw]
        for item in items:
            self._audit_drop(item, source, note, batch_id)

    def dispatch(self, action: Action, *, batch_id: str | None = None) -> dict[str, str]:
        """Send an already-validated action to every matching target; audit per-target status."""
        results: dict[str, str] = {}
        for target in self.targets:
            if target.name not in action.consumers:
                continue
            try:
                results[target.name] = target.send(action)
            except Exception as exc:  # noqa: BLE001 - a broken consumer never stops the core
                results[target.name] = f"failed: {type(exc).__name__}"
        failures = [s for s in results.values() if s != DELIVERED]
        status = "accepted" if not results else (failures[0] if failures else DELIVERED)
        self.audit.record(
            ts=self.clock.now(), source=action.source, type=action.type, params=action.params,
            status=status, targets=results, batch_id=batch_id, note=action.note,
        )  # fmt: skip
        return results

    def policy(self, type: str, *, batch_id: str | None = None, **params: Any) -> Action | None:
        """Convenience for policy code: validate + dispatch one action; None if dropped."""
        accepted = self.submit([{"type": type, **params}], "policy", batch_id=batch_id)
        return accepted[0] if accepted else None

    def _audit_drop(self, raw: Any, source: Source, note: str, batch_id: str | None) -> None:
        kind = raw.get("type") if isinstance(raw, dict) else None
        params = {k: v for k, v in raw.items() if k != "type"} if isinstance(raw, dict) else raw
        self.audit.record(
            ts=self.clock.now(), source=source, type=kind if isinstance(kind, str) else None,
            params=params, status="dropped", batch_id=batch_id, note=note,
        )  # fmt: skip
