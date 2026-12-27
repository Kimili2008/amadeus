"""Tool declarations for the core dialogue loop (spec v0.8.2 Part C.4).

Each tool is declared once: name, short description, JSON schema of its arguments, tier and handler.
The tier is fixed in code when the tool is declared. The model sees only `model_schemas()` (name,
description, parameters); nothing it outputs, and nothing a plugin passes, can change a tier.

Tiers:
- read_only      run directly, audit line
- needs_confirm  the app shows a confirm card; tap or verbal confirm; timeout = cancel (permissions.py)
- forbidden      no tool exists; calls to these names are rejected and audited

AMA-60: `write_file` and `run_shell` are registered by core/tools/local.py (per-call checks in code).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any

from core.actions import ActionDispatcher


class Tier(str, Enum):
    READ_ONLY = "read_only"
    NEEDS_CONFIRM = "needs_confirm"
    FORBIDDEN = "forbidden"


# Names that must never exist as tools (C.4 forbidden tier). A call to one is rejected, never run.
# AMA-60 LOCAL-TOOLS: run_shell left this set and write_file left DEFERRED_NAMES. Both live in core/tools/local.py,
# where every call is checked in code (confirm card for risky commands / overwrites, study-lock refusal).
FORBIDDEN_NAMES = frozenset({
    "shell", "exec", "run_command", "payment", "pay", "delete_file", "remove_file",
    "stop_lock", "unlock", "end_lock",
})  # fmt: skip
# Declared for a later version; registering them now is an error.
DEFERRED_NAMES: frozenset[str] = frozenset()

Handler = Callable[[dict[str, Any]], Any]
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


class ToolError(ValueError):
    """A bad declaration (never raised for model input; model input gets a validation message)."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: Mapping[str, Any]
    tier: Tier
    handler: Handler

    def model_schema(self) -> dict[str, Any]:
        """What the model sees: no tier, no handler."""
        return {"name": self.name, "description": self.description, "parameters": _thaw(self.schema)}


def _freeze(v: Any) -> Any:
    if isinstance(v, Mapping):
        return MappingProxyType({k: _freeze(x) for k, x in v.items()})
    if isinstance(v, list | tuple):
        return tuple(_freeze(x) for x in v)
    return v


def _thaw(v: Any) -> Any:
    if isinstance(v, Mapping):
        return {k: _thaw(x) for k, x in v.items()}
    if isinstance(v, tuple):
        return [_thaw(x) for x in v]
    return v


# --- a small JSON-schema subset validator (object / string / number / integer / boolean / enum) ---------

_TYPES: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
}
_SCHEMA_KEYS = {"type", "properties", "required", "additionalProperties", "enum", "minimum", "maximum",
                "maxLength", "minLength", "description"}  # fmt: skip


def check_schema(schema: Mapping[str, Any], path: str = "$") -> None:
    """Reject declarations that use keywords the validator does not enforce."""
    unknown = set(schema) - _SCHEMA_KEYS
    if unknown:
        raise ToolError(f"{path}: unsupported schema keys {sorted(unknown)}")
    t = schema.get("type")
    if t not in _TYPES:
        raise ToolError(f"{path}: unsupported type {t!r}")
    if t == "object":
        if schema.get("additionalProperties") is not False:
            raise ToolError(f"{path}: additionalProperties must be false")
        props = schema.get("properties", {})
        for k, sub in props.items():
            check_schema(sub, f"{path}.{k}")
        missing = set(schema.get("required", ())) - set(props)
        if missing:
            raise ToolError(f"{path}: required keys not in properties {sorted(missing)}")


def validate_args(schema: Mapping[str, Any], value: Any, path: str = "args") -> str | None:
    """None if `value` matches `schema`, else a short reason. Never raises."""
    t = schema.get("type")
    if not _TYPES[t](value):
        return f"{path}: expected {t}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: not one of {list(schema['enum'])}"
    if t in ("number", "integer"):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path}: below {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path}: above {schema['maximum']}"
    if t == "string":
        if len(value) > schema.get("maxLength", 10_000):
            return f"{path}: longer than {schema.get('maxLength')}"
        if len(value.strip()) < schema.get("minLength", 0):
            return f"{path}: shorter than {schema['minLength']}"
    if t == "object":
        props = schema.get("properties", {})
        extra = sorted(set(value) - set(props))
        if extra:
            return f"{path}: unknown keys {extra}"
        for k in schema.get("required", ()):
            if k not in value:
                return f"{path}: missing {k}"
        for k, v in value.items():
            err = validate_args(props[k], v, f"{path}.{k}")
            if err:
                return err
    return None


# --- registry ---------------------------------------------------------------------------------------


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, name: str, *, description: str, schema: Mapping[str, Any], tier: Tier,
                 handler: Handler) -> ToolSpec:  # fmt: skip
        if not _NAME.match(name):
            raise ToolError(f"bad tool name {name!r}")
        if name in DEFERRED_NAMES:
            raise ToolError(f"{name} is deferred to v1.0 and cannot be registered")
        if name in FORBIDDEN_NAMES or tier is Tier.FORBIDDEN:
            raise ToolError(f"{name}: forbidden tools do not exist (no handler may be registered)")
        if not isinstance(tier, Tier):
            raise ToolError(f"{name}: tier must be a Tier")
        if name in self._tools:
            raise ToolError(f"{name} is already declared; a tool is declared once")
        if not description.strip() or len(description) > 200:
            raise ToolError(f"{name}: description must be short and non-empty")
        if schema.get("type") != "object":
            raise ToolError(f"{name}: top-level schema must be an object")
        check_schema(schema)
        spec = ToolSpec(name, description.strip(), _freeze(dict(schema)), tier, handler)
        self._tools[name] = spec
        return spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def tier_of(self, name: str) -> Tier | None:
        """The fixed tier; FORBIDDEN for the forbidden names; None for unknown names."""
        if name in FORBIDDEN_NAMES:
            return Tier.FORBIDDEN
        spec = self._tools.get(name)
        return spec.tier if spec else None

    def names(self) -> list[str]:
        return sorted(self._tools)

    def model_schemas(self) -> list[dict[str, Any]]:
        return [self._tools[n].model_schema() for n in self.names()]

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)


# --- default tools: wrap the existing core/actions.py LLM actions + injected readers/starters -----------

_OBJ_NONE: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}


def _action_handler(dispatcher: ActionDispatcher, kind: str) -> Handler:
    def run(args: dict[str, Any]) -> dict[str, Any]:
        accepted = dispatcher.submit([{"type": kind, **args}], "llm")
        if not accepted:
            return {"ok": False, "error": "action dropped by core/actions validation"}
        return {"ok": True, "action": accepted[0].to_dict(), "note": accepted[0].note}

    return run


def build_default_registry(
    dispatcher: ActionDispatcher | None = None, *,
    read_state: Callable[[], dict[str, Any]] | None = None,
    start_study_lock: Callable[[dict[str, Any]], Any] | None = None,
    hub_post: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]] | None = None,
    hub_get: Callable[..., tuple[int, dict[str, Any]]] | None = None,
    memory: Any = None,
) -> ToolRegistry:  # fmt: skip
    """The 8.3 tool set. Action tools wrap `core/actions.py` (same whitelist and clamps, so the
    dispatcher still validates and audits each one); state and lock handlers are injected by the
    caller so this module stays free of hub/lock imports.

    CORE83S3: with `hub_post` (the hub's in-process POST), the desktop and study actions are registered from
    `core/tools/migrated.py` under their bridge names (study, grow, dim, lights, task_done, ...) and
    replace the slice-1 UI wrappers with the same effect (dim, clear_overlay, window_self,
    dismiss_window); `notify` stays. `memory` adds memory_recall / memory_remember / memory_forget,
    `hub_get` adds web_search."""
    reg = ToolRegistry()
    if hub_post is not None:
        from core.tools.migrated import register_migrated_tools

        register_migrated_tools(reg, post=hub_post, get=hub_get, memory=memory)
    if dispatcher is not None and hub_post is not None:
        reg.register("notify", description="Show a short macOS notification.", tier=Tier.READ_ONLY,
                     schema={"type": "object", "additionalProperties": False, "required": ["text"],
                             "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 80}}},
                     handler=_action_handler(dispatcher, "notify"))  # fmt: skip
    elif dispatcher is not None:
        reg.register("dim", description="Dim the screen overlay (0 = clear, 0.85 = darkest).", tier=Tier.READ_ONLY,
                     schema={"type": "object", "additionalProperties": False, "required": ["level"],
                             "properties": {"level": {"type": "number", "minimum": 0, "maximum": 0.85}}},
                     handler=_action_handler(dispatcher, "dim"))  # fmt: skip
        reg.register("clear_overlay", description="Remove the dim overlay.", tier=Tier.READ_ONLY,
                     schema=_OBJ_NONE, handler=_action_handler(dispatcher, "clear_overlay"))  # fmt: skip
        reg.register("notify", description="Show a short macOS notification.", tier=Tier.READ_ONLY,
                     schema={"type": "object", "additionalProperties": False, "required": ["text"],
                             "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 80}}},
                     handler=_action_handler(dispatcher, "notify"))  # fmt: skip
        reg.register("window_self", description="Make the companion window bigger or smaller.", tier=Tier.READ_ONLY,
                     schema={"type": "object", "additionalProperties": False, "required": ["op"],
                             "properties": {"op": {"type": "string", "enum": ["grow", "shrink"]}}},
                     handler=_action_handler(dispatcher, "window_self"))  # fmt: skip
        reg.register("dismiss_window", description="Push the frontmost other window aside.", tier=Tier.READ_ONLY,
                     schema=_OBJ_NONE, handler=_action_handler(dispatcher, "dismiss_window"))  # fmt: skip
    if read_state is not None:
        reg.register("read_status", description="Read study, lock and agenda status.", tier=Tier.READ_ONLY,
                     schema=_OBJ_NONE, handler=lambda _args: read_state())  # fmt: skip
    if start_study_lock is not None:
        reg.register("start_study_lock", description="Start a study lock for some minutes.",
                     tier=Tier.NEEDS_CONFIRM,
                     schema={"type": "object", "additionalProperties": False, "required": ["minutes"],
                             "properties": {"minutes": {"type": "integer", "minimum": 5, "maximum": 240}}},
                     handler=start_study_lock)  # fmt: skip
    return reg
