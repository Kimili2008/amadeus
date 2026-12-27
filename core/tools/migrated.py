"""Dialogue tools for desktop actions, study, search, and memory. Each calls the validated core route."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from core.tools.registry import Tier, ToolRegistry

Post = Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]]
GetQ = Callable[..., tuple[int, dict[str, Any]]]

SNOOZE_MIN = 60
STUDY_OPS = ("enter", "exit", "sleep")
SEARCH_HEADER = "## Web search results"
STUDY_LOCK_MINUTES = 120  # LockFlow.STUDY_LOCK: the study lock is always 2 hours

_NONE: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
_STEP = {"type": "object", "additionalProperties": False,
         "properties": {"step": {"type": "number", "minimum": 0.05, "maximum": 0.5}}}  # fmt: skip
_TEXT = {"type": "object", "additionalProperties": False, "required": ["text"],
         "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 500}}}  # fmt: skip


def send_intent(post: Post, intent: dict[str, Any]) -> dict[str, Any]:
    """In-process twin of the bridge's `intent.send_intent` (hub branch; the hub cannot be down in-process,
    so there is no hands fallback). Returns {"ok", "route", "status", ...hub reply}. Never raises."""
    action = {k: v for k, v in intent.items() if k != "intent"}
    try:
        if action.get("type") == "task_done":
            route, body = "task/done", {"task": action.get("task")}
        elif action.get("type") == "study":
            op = action.get("op")
            if op not in STUDY_OPS:
                return {"ok": False, "error": f"bad study op {op!r}"}
            route, body = f"study/{op}", {"source": "speech"}
        else:
            route, body = "intent/action", action
        code, reply = post(route, body)
        if intent.get("intent") == "lights":
            post("lights/snooze", {"minutes": SNOOZE_MIN})
    except Exception as exc:  # noqa: BLE001 - a feature bug never stops the turn
        return {"ok": False, "error": type(exc).__name__}
    out = {k: v for k, v in (reply or {}).items() if k != "ok"}
    return {"ok": 200 <= code < 300, "route": route, "status": code, **out}


# --- builders (same bounds and defaults as llm_actions.SPECS) ------------------------------------------

def _window(op: str, default_step: float) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def build(args: dict[str, Any]) -> dict[str, Any]:
        step = float(args.get("step", default_step))
        scale = 1.0 + step if op == "grow" else 1.0 - step
        return {"type": "window_self", "op": op, "scale": round(scale, 3), "intent": op}

    return build


def _dim(args: dict[str, Any]) -> dict[str, Any]:
    level = float(args.get("level", 0.55))
    fade = int(args.get("fade_ms", 1200))
    return {"type": "dim", "level": round(min(level, 0.85), 3), "fade_ms": fade, "intent": "dim"}  # core caps at 0.85


def _fixed(action: dict[str, Any]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    return lambda _args: dict(action)


# name -> (description, schema, builder of the bridge intent)
ACTION_TOOLS: dict[str, tuple[str, dict[str, Any], Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "study": ("Start study mode when the user asks to study or focus, in any language, even if study mode is already on (opens the study lock card when locking is "
              "available). Say only that you are starting it.", _NONE,
              _fixed({"type": "study", "op": "enter", "intent": "study"})),
    "study_exit": ("Exit study mode or sleep mode.", _NONE, _fixed({"type": "study", "op": "exit", "intent": "study_exit"})),
    "sleep": ("Start sleep mode when the user asks for it.", _NONE, _fixed({"type": "study", "op": "sleep", "intent": "sleep"})),
    "grow": ("Make your own window bigger.", _STEP, _window("grow", 0.25)),
    "shrink": ("Make your own window smaller.", _STEP, _window("shrink", 0.2)),
    "reset": ("Reset your window to its normal size.", _NONE, _fixed({"type": "window_self", "op": "reset", "intent": "reset"})),
    "dismiss": ("Push the user's frontmost other window aside.", _NONE, _fixed({"type": "dismiss_window", "intent": "dismiss"})),
    "restore": ("Bring the pushed-aside window back.", _NONE, _fixed({"type": "window_restore", "intent": "restore"})),
    "dim": ("Dim the screen (level 0..1, capped at 0.85).",
            {"type": "object", "additionalProperties": False,
             "properties": {"level": {"type": "number", "minimum": 0, "maximum": 1},
                            "fade_ms": {"type": "integer", "minimum": 0, "maximum": 5000}}}, _dim),
    "lights": ("Turn the lights back on (clear the dim overlay).", _NONE,
               _fixed({"type": "clear_overlay", "intent": "lights"})),
    "task_done": ("Mark an open task from the agenda as finished, by its [id] or exact title.",
                  {"type": "object", "additionalProperties": False, "required": ["task"],
                   "properties": {"task": {"type": "string", "minLength": 1, "maxLength": 120}}},
                  lambda a: {"type": "task_done", "task": a["task"].strip(), "intent": "task_done"}),
}  # fmt: skip
# The keyword fallback's intent names are the tool names above.
FALLBACK_TOOLS = frozenset(ACTION_TOOLS) - {"task_done"}
MEMORY_TOOLS = ("memory_recall", "memory_remember", "memory_forget")


def _action_tool(post: Post, build: Callable[[dict[str, Any]], dict[str, Any]]) -> Callable[[dict[str, Any]], Any]:
    return lambda args: send_intent(post, build(args))


def _memory_tool(memory: Any, kind: str) -> Callable[[dict[str, Any]], Any]:
    def run(args: dict[str, Any]) -> dict[str, Any]:
        res = memory.command(kind, str(args.get("text") or args.get("query") or "").strip()[:500])
        out: dict[str, Any] = {"ok": bool(res.get("ok", True))}
        for key in ("saved", "deleted", "partial"):
            if res.get(key):
                out[key] = res[key]
        if res.get("hits"):
            out["hits"] = [f"({f}) {x}" for f, x in res["hits"][:10]]
        if res.get("note"):
            out["note"] = res["note"]
        return out

    return run


def _search_tool(get: GetQ) -> Callable[[dict[str, Any]], Any]:
    def run(args: dict[str, Any]) -> dict[str, Any]:
        code, body = get("search", {"q": str(args["query"])[:300]})
        text = body.get("text") if code == 200 else None
        if not isinstance(text, str) or not text.startswith(SEARCH_HEADER):
            return {"ok": False, "error": "no search results"}
        return {"ok": True, "text": text[:3000]}

    return run


def lock_starter(lock: Any) -> Callable[[dict[str, Any]], Any]:
    """start_study_lock, wired to LockFlow (runs only after the confirm card was approved).

    The approved confirm card counts as the user's "confirm": open the study lock card (LockFlow.enter_gate,
    as "I want to study" does) and answer it at once with LockFlow.voice("confirm"), the same path a spoken
    yes takes today. The app then runs the 5 s countdown and asks the root helper; LockFlow says the fixed
    line. The lock is always 2 hours; a requested length is reported back, not used."""

    def run(args: dict[str, Any]) -> dict[str, Any]:
        gate = lock.enter_gate({"origin": "user"}, "speech")
        if gate is None:
            return {"ok": False, "error": "study lock not available (lock helper or app not ready)"}
        _code, body = gate
        if body.get("lock") == "running":
            return {"ok": True, "lock": "already running"}
        ans = lock.voice({"answer": "confirm"})
        if not ans.get("handled"):
            return {"ok": False, "error": str(ans.get("reason") or "lock card not open")}
        out = {"ok": True, "minutes": STUDY_LOCK_MINUTES, "ends_at": ans.get("ends_at"),
               "note": "Countdown started; the study lock is always 2 hours and Amadeus says the fixed line."}  # fmt: skip
        if "minutes" in args and args["minutes"] != STUDY_LOCK_MINUTES:
            out["requested_minutes"] = args["minutes"]
        return out

    return run


def register_migrated_tools(reg: ToolRegistry, *, post: Post, get: GetQ | None = None, memory: Any = None) -> None:
    """Register the C.4 migration set on `reg` (tiers fixed here, in code)."""
    for name, (desc, schema, build) in ACTION_TOOLS.items():
        reg.register(name, description=desc, schema=schema, tier=Tier.READ_ONLY, handler=_action_tool(post, build))
    if memory is not None and callable(getattr(memory, "command", None)):
        reg.register("memory_recall", description="Look up what your long-term notes say about something.",
                     tier=Tier.READ_ONLY, handler=_memory_tool(memory, "recall"),
                     schema={"type": "object", "additionalProperties": False, "required": ["query"],
                             "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 200}}})  # fmt: skip
        reg.register("memory_remember", description="Save a fact the user explicitly asks you to remember.",
                     tier=Tier.READ_ONLY, schema=_TEXT, handler=_memory_tool(memory, "remember"))  # fmt: skip
        reg.register("memory_forget", description="Delete notes the user explicitly asks you to forget.",
                     tier=Tier.NEEDS_CONFIRM, schema=_TEXT, handler=_memory_tool(memory, "forget"))  # fmt: skip
    if get is not None:
        reg.register("web_search", description="Search the web (weather, news, prices, facts).", tier=Tier.READ_ONLY,
                     schema={"type": "object", "additionalProperties": False, "required": ["query"],
                             "properties": {"query": {"type": "string", "minLength": 2, "maxLength": 300}}},
                     handler=_search_tool(get))  # fmt: skip
