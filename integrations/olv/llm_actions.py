"""LLM-decided actions for the OLV conversation (the primary speech-action path).

The conversation LLM (Kurisu's persona) may put ONE compact markup block in its normal
reply when the user asks for something on the Mac:

    <act>[{"name":"dim","args":{"level":0.5}}]</act>[neutral] ...Japanese... ||EN|| ...

No extra LLM call and no native tool round trip (OLV's tool loop would call the LLM a
second time after every tool call); the cost is a few tokens in the existing reply.

Flow, per conversation turn (installed on OLV's BasicMemoryAgent by amadeus_bridge.py):

1. `wrap_chat` wraps `agent.chat`: it opens a `Turn` for the user's input text.
2. `filter_stream` wraps `agent._llm.chat_completion`: the raw token stream goes through
   `ActStripper` BEFORE OLV's sentence divider, so the markup never reaches TTS, the
   subtitles/display text, the stored chat history or the agent memory, even when the tag
   is split across streamed chunks. Each completed payload goes to the current Turn.
3. `Turn.on_payload` parses and validates every action against `SPECS` (whitelist, typed
   and bounded args), dedupes by name, caps at MAX_ACTIONS per turn and dispatches the
   valid ones at once (daemon thread; hub /intent/action, hands fallback, see intent.py).
   Invalid ones are dropped and logged with the reason.
4. When the turn ends (normally, by error or by interruption) `Turn.finish` runs the
   keyword fallback (intent.match_intent) ONLY if no LLM action was dispatched in the
   turn. Never both, so nothing runs twice.

Proactive turns (metadata proactive_speak) never execute actions; markup is still stripped.
Standard library only; also imported by the Amadeus test suite.
"""

from __future__ import annotations

import contextvars
import json
import logging
import math
import re
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

import agenda_context as _agenda
import intent as _intent
import call_turn as _call
import core_status as _core
import lock_context as _lock
import memory_context as _mem
import web_context as _web

log: Any = logging.getLogger("amadeus.llm_actions")  # the bridge swaps in loguru's logger

MAX_ACTIONS = 3
MAX_PAYLOAD = 600  # characters inside one <act> block; longer is dropped unparsed
PREFIX_CHARS = 16  # at most this much of the user's words ever reaches the log
TOOLS_SENTINEL = "__API_NOT_SUPPORT_TOOLS__"  # OLV's in-band "no native tools" marker

TAG_RE = re.compile(r"<\s*(/?)\s*act\s*>", re.IGNORECASE)
# A tail that could still grow into "<act>" or "</act>" once the next chunk arrives.
PARTIAL_RE = re.compile(r"<\s*/?\s*(a(c(t\s*)?)?)?$", re.IGNORECASE)
PARTIAL_MAX = 12


def short(text: Any) -> str:
    """A log-safe prefix of user text."""
    s = " ".join(str(text or "").split())
    return s[:PREFIX_CHARS] + ("..." if len(s) > PREFIX_CHARS else "")


# --- streaming stripper ------------------------------------------------------------------


class ActStripper:
    """Remove <act>...</act> blocks from a streamed text; collect their payloads.

    `feed` returns the text that is safe to pass on now. A tail that might be the start
    of a tag is held back until the next chunk (or `flush`). Text inside a tag is never
    returned, also when the closing tag never comes. Stray closing tags are removed.
    """

    def __init__(self) -> None:
        self._pending = ""  # held-back tail outside a tag
        self._inside = False
        self._payload: list[str] = []
        self._size = 0
        self._eat_space = False
        self.payloads: list[str | None] = []  # None = block too long (dropped unparsed)

    def feed(self, text: str) -> str:
        s, self._pending = self._pending + (text or ""), ""
        out: list[str] = []
        while s:
            if self._inside:
                # The first closing tag ends the block ("<act>" again inside is just content).
                close = next((x for x in TAG_RE.finditer(s) if x.group(1) == "/"), None)
                if close is None:
                    keep = self._partial_len(s)
                    self._add_payload(s[: len(s) - keep])
                    self._pending, s = s[len(s) - keep :], ""
                    break
                self._add_payload(s[: close.start()])
                self._end_block()
                s = s[close.end() :]
                continue
            m = TAG_RE.search(s)
            if m is None:
                keep = self._partial_len(s)
                out.append(self._lstrip(s[: len(s) - keep]))
                self._pending, s = s[len(s) - keep :], ""
                break
            out.append(self._lstrip(s[: m.start()]))
            if m.group(1) != "/":  # opening tag; a stray closing tag is simply dropped
                self._inside, self._payload, self._size = True, [], 0
            s = s[m.end() :]
        return "".join(out)

    def flush(self) -> str:
        """End of the text segment: release a held-back tail, close an open block."""
        rest, self._pending = self._pending, ""
        if self._inside:
            self._add_payload(rest)
            self._end_block()
            return ""
        return self._lstrip(rest)

    def take_payloads(self) -> list[str | None]:
        got, self.payloads = self.payloads, []
        return got

    def _partial_len(self, s: str) -> int:
        i = s.rfind("<")
        if i < 0 or len(s) - i > PARTIAL_MAX:
            return 0
        return len(s) - i if PARTIAL_RE.fullmatch(s[i:]) else 0

    def _add_payload(self, part: str) -> None:
        if self._size <= MAX_PAYLOAD:
            self._payload.append(part)
        self._size += len(part)

    def _end_block(self) -> None:
        self.payloads.append("".join(self._payload) if self._size <= MAX_PAYLOAD else None)
        self._inside, self._payload, self._size = False, [], 0
        self._eat_space = True  # drop the newline/space that followed the block

    def _lstrip(self, s: str) -> str:
        if self._eat_space and s:
            s = s.lstrip(" \t\r\n")
            if s:
                self._eat_space = False
        return s


# --- validation --------------------------------------------------------------------------


class Invalid(ValueError):
    pass


def _num(args: dict[str, Any], key: str, lo: float, hi: float, default: float) -> float:
    v = args.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise Invalid(f"{key} must be a number")
    if not lo <= v <= hi:
        raise Invalid(f"{key}={v} outside {lo}..{hi}")
    return float(v)


def _window(op: str, default_step: float) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def build(args: dict[str, Any]) -> dict[str, Any]:
        step = _num(args, "step", 0.05, 0.5, default_step)
        scale = 1.0 + step if op == "grow" else 1.0 - step
        return {"type": "window_self", "op": op, "scale": round(scale, 3)}

    return build


def _dim(args: dict[str, Any]) -> dict[str, Any]:
    level = _num(args, "level", 0.0, 1.0, 0.55)
    fade = _num(args, "fade_ms", 0, 5000, 1200)
    return {"type": "dim", "level": round(min(level, 0.85), 3), "fade_ms": int(fade)}  # core caps dim at 0.85


def _task_done(args: dict[str, Any]) -> dict[str, Any]:
    task = args.get("task")
    if not isinstance(task, str) or not task.strip() or len(task) > 120:
        raise Invalid("task must be a non-empty string (id or title, max 120 chars)")
    return {"type": "task_done", "task": task.strip()}


def _fixed(action: dict[str, Any]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    return lambda _args: dict(action)


# name -> (allowed arg keys, builder of the hub action). Every type here is in the core's
# SPEECH_ALLOWED (core/lights_out.py), which validates and audits it again; except
# task_done, which intent.send_intent posts to the hub's /task/done (today.json tick), and
# the AMA-22 study actions (type "study"), which it posts to the hub's /study/<op>.
SPECS: dict[str, tuple[frozenset[str], Callable[[dict[str, Any]], dict[str, Any]]]] = {
    "study": (frozenset(), _fixed({"type": "study", "op": "enter"})),
    "study_exit": (frozenset(), _fixed({"type": "study", "op": "exit"})),
    "sleep": (frozenset(), _fixed({"type": "study", "op": "sleep"})),
    "grow": (frozenset({"step"}), _window("grow", 0.25)),
    "shrink": (frozenset({"step"}), _window("shrink", 0.2)),
    "reset": (frozenset(), _fixed({"type": "window_self", "op": "reset"})),
    "dismiss": (frozenset(), _fixed({"type": "dismiss_window"})),  # target chosen and guarded by hands
    "restore": (frozenset(), _fixed({"type": "window_restore"})),
    "dim": (frozenset({"level", "fade_ms"}), _dim),
    "lights": (frozenset(), _fixed({"type": "clear_overlay"})),  # sender also snoozes lights-out
    "task_done": (frozenset({"task"}), _task_done),  # AMA-20: hub POST /task/done, not /intent/action
}


def validate_one(item: Any) -> dict[str, Any]:
    """One LLM action -> hub action dict carrying "intent" (the action name). Raises Invalid."""
    if isinstance(item, str):
        item = {"name": item}
    if not isinstance(item, dict):
        raise Invalid("not an object")
    extra = set(item) - {"name", "args"}
    if extra:
        raise Invalid(f"unknown keys {sorted(extra)}")
    name = item.get("name")
    if not isinstance(name, str) or name.strip().lower() not in SPECS:
        raise Invalid(f"unknown action {str(name)[:20]!r}")
    name = name.strip().lower()
    args = item.get("args", {})
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise Invalid(f"{name}: args must be an object")
    allowed, build = SPECS[name]
    bad = sorted(set(args) - allowed)
    if bad:
        raise Invalid(f"{name}: unknown args {bad}")
    try:
        return {**build(args), "intent": name}
    except Invalid as exc:
        raise Invalid(f"{name}: {exc}") from None


def parse_payload(raw: str | None) -> tuple[list[dict[str, Any]], list[str]]:
    """Payload text -> (valid actions in order, drop reasons). Never raises."""
    if raw is None:
        return [], ["block too long"]
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    if not text:
        return [], ["empty block"]
    try:
        data = json.loads(text)
    except ValueError:
        return [], ["malformed JSON"]
    items = data if isinstance(data, list) else [data]
    actions, drops = [], []
    for item in items:
        try:
            actions.append(validate_one(item))
        except Invalid as exc:
            drops.append(str(exc))
    return actions, drops


# --- turn --------------------------------------------------------------------------------

Sender = Callable[[dict[str, Any]], Any]
Runner = Callable[[Callable[[], None]], None]


def thread_runner(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, daemon=True).start()


class Turn:
    """One user turn: LLM actions first; the keyword fallback only if none was dispatched."""

    def __init__(
        self, user_text: str, *, allow_actions: bool = True, send: Sender | None = None,
        runner: Runner = thread_runner, matcher: Callable[[str], dict[str, Any] | None] | None = None,
    ) -> None:  # fmt: skip
        self.user_text = user_text or ""
        self.allow_actions = allow_actions
        self._send = send or _intent.send_intent
        self._run = runner
        self._match = matcher or _intent.match_intent
        self.names: list[str] = []  # LLM actions dispatched this turn
        self.fallback: dict[str, Any] | None = None
        self.finished = False
        self.reply: list[str] = []  # LOCKCALL: the reply text as streamed (act markup stripped)

    @property
    def llm_acted(self) -> bool:
        return bool(self.names)

    def on_payload(self, raw: str | None) -> list[dict[str, Any]]:
        """Validate one <act> block and dispatch what passes. Returns the dispatched actions."""
        actions, drops = parse_payload(raw)
        accepted: list[dict[str, Any]] = []
        for action in actions:
            name = action["intent"]
            if not self.allow_actions:
                drops.append(f"{name}: not allowed in a proactive turn")
            elif name in self.names or any(a["intent"] == name for a in accepted):
                drops.append(f"{name}: duplicate")
            elif len(self.names) + len(accepted) >= MAX_ACTIONS:
                drops.append(f"{name}: more than {MAX_ACTIONS} actions")
            else:
                accepted.append(action)
        for reason in drops:
            log.warning(f"Amadeus action dropped ({reason}); user said {short(self.user_text)!r}")
        if accepted:
            self.names.extend(a["intent"] for a in accepted)
            log.info(f"Amadeus LLM actions: {[a['intent'] for a in accepted]}")
            self._dispatch(accepted)
        return accepted

    def finish(self) -> dict[str, Any] | None:
        """End of the turn. Runs the keyword fallback if the LLM dispatched nothing. Idempotent."""
        if self.finished:
            return None
        self.finished = True
        if self.llm_acted or not self.allow_actions or not self.user_text.strip():
            return None
        try:
            self.fallback = self._match(self.user_text)
        except Exception as exc:  # noqa: BLE001 - never disturb the conversation
            log.warning(f"Amadeus fallback matcher failed: {type(exc).__name__}")
            return None
        if self.fallback is not None:
            log.info(f"Amadeus keyword fallback: {self.fallback.get('intent')} (LLM emitted no action)")
            self._dispatch([self.fallback])
        return self.fallback

    def _dispatch(self, actions: list[dict[str, Any]]) -> None:
        def run() -> None:
            for action in actions:  # in order, one thread per batch
                try:
                    self._send(action)
                except Exception as exc:  # noqa: BLE001
                    log.warning(f"Amadeus action send failed: {type(exc).__name__}")

        self._run(run)


_TURN: contextvars.ContextVar[Turn | None] = contextvars.ContextVar("amadeus_turn", default=None)


def current_turn() -> Turn | None:
    return _TURN.get()


# --- OLV glue (duck-typed; OLV is not imported here) ---------------------------------------


def user_text_of(input_data: Any) -> str:
    """The user's own words in an OLV BatchInput (TextSource.INPUT only, not clipboard)."""
    parts = []
    for t in getattr(input_data, "texts", None) or []:
        src = getattr(getattr(t, "source", None), "value", getattr(t, "source", None))
        if src == "input" and isinstance(getattr(t, "content", None), str):
            parts.append(t.content)
    return "\n".join(parts).strip()


def is_proactive(input_data: Any) -> bool:
    meta = getattr(input_data, "metadata", None) or {}
    return bool(isinstance(meta, dict) and meta.get("proactive_speak"))


def _handle_payloads(stripper: ActStripper) -> None:
    for raw in stripper.take_payloads():
        turn = current_turn()
        if turn is None:
            log.warning("Amadeus action dropped (no active turn)")
            continue
        try:
            turn.on_payload(raw)
        except Exception as exc:  # noqa: BLE001
            log.warning(f"Amadeus action handling failed: {type(exc).__name__}")


async def filter_stream(stream: AsyncIterator[Any]) -> AsyncIterator[Any]:
    """Strip <act> markup from an OLV LLM event stream (str tokens, Claude text_delta dicts);
    other events (tool calls, message_stop, sentinels) pass through after a flush."""
    stripper = ActStripper()
    as_dict: dict[str, Any] | None = None  # last text event shape, for re-emitting a flushed tail

    def wrap(text: str) -> Any:
        turn = current_turn()
        if turn is not None and text:
            turn.reply.append(text)  # LOCKCALL: kept for the opening check of a lock call
            if not turn.allow_actions:
                _call.mark_token(text)  # CALLFIX4: first token and generated text of an answered call
        return {**as_dict, "text": text} if as_dict is not None else text

    async for event in stream:
        if isinstance(event, str) and event != TOOLS_SENTINEL:
            as_dict, out = None, stripper.feed(event)
        elif isinstance(event, dict) and event.get("type") == "text_delta":
            as_dict, out = event, stripper.feed(str(event.get("text", "")))
        else:
            tail = stripper.flush()
            _handle_payloads(stripper)
            if tail:
                yield wrap(tail)
            yield event
            continue
        _handle_payloads(stripper)
        if out:
            yield wrap(out)
    tail = stripper.flush()
    _handle_payloads(stripper)
    if tail:
        yield wrap(tail)


# AMA-22 M1: the study/sleep actions, appended to every turn's system prompt (the persona in
# OLV's conf.yaml lists the older actions; this keeps conf.yaml unchanged).
STUDY_HINT = (
    "## Study and sleep mode (more action names for the same <act> block)\n"
    "study {}: The user asks to start study mode or focus mode, in any language. It runs the user's \"Study Mode\" "
    "shortcut (Focus on, playlist, course files); your window shrinks and you stay quiet until the user exits. "
    "study_exit {}: The user asks to exit or end study mode (also ends sleep mode). sleep {}: The user asks for sleep mode. "
    "The shortcut's result is not known when you reply: say only that you are starting it, never that it is "
    "already on or done. If it fails, Amadeus tells the user separately. "
    "If a \"Study lock\" section below says so, the study action opens the study lock card instead (LOCK1)."
)


def _system_extras(system: Any) -> Any:
    system = _agenda.augment_system(system)
    if system is not None and not isinstance(system, str):
        return system
    system = f"{system or ''}\n\n{STUDY_HINT}".lstrip()
    turn = current_turn()
    system = _lock.augment_system(system, proactive=turn is not None and not turn.allow_actions)  # LOCK1
    if turn is not None:  # MEM: memory block (+ the result of an explicit remember / forget / recall)
        system = _mem.augment_system(system, turn.user_text, f"{id(turn)}", not turn.allow_actions)
    return _core.augment_system(system)  # COREHEALTH: "core offline" block (cached status, never blocks)


def _with_system(args: tuple[Any, ...], kwargs: dict[str, Any], edit: Callable[[Any], Any]
                 ) -> tuple[tuple[Any, ...], dict[str, Any]]:  # fmt: skip
    """Apply `edit` to the `system` argument of chat_completion(messages, system, tools=...)."""
    if len(args) >= 2:
        return (args[0], edit(args[1]), *args[2:]), kwargs
    if args or "messages" in kwargs:
        return args, {**kwargs, "system": edit(kwargs.get("system"))}
    return args, kwargs


def with_agenda(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[tuple[Any, ...], dict[str, Any]]:
    """AMA-20: append the user's schedule/tasks (from the core) and the AMA-22 study hint to the
    `system` argument of chat_completion(messages, system, tools=...). Unchanged on any problem."""
    try:
        return _with_system(args, kwargs, _system_extras)
    except Exception as exc:  # noqa: BLE001 - never disturb the conversation
        log.warning(f"Amadeus agenda injection failed: {type(exc).__name__}")
    return args, kwargs


def search_query_for_turn() -> str | None:
    """The user's words of the current (non-proactive) turn if they look like a search question."""
    turn = current_turn()
    if turn is None or not turn.allow_actions:
        return None
    try:
        return turn.user_text if _web.is_search_query(turn.user_text) else None
    except Exception:  # noqa: BLE001
        return None


async def _with_search(
    chat_completion: Callable[..., AsyncIterator[Any]], query: str, args: tuple[Any, ...], kwargs: dict[str, Any],
) -> AsyncIterator[Any]:  # fmt: skip
    """AMA-22 M1: fetch web results off the event loop (<= 3 s), then run the same single completion."""
    import asyncio

    try:
        block = await asyncio.to_thread(_web.search_block, query)
    except Exception as exc:  # noqa: BLE001
        log.warning(f"Amadeus web search failed: {type(exc).__name__}")
        block = ""
    if block:
        log.info(f"Amadeus web search: results added for {short(query)!r}")
        try:
            args, kwargs = _with_system(args, kwargs, lambda s: _web.append_block(s, block))
        except Exception as exc:  # noqa: BLE001
            log.warning(f"Amadeus web search injection failed: {type(exc).__name__}")
    async for event in filter_stream(chat_completion(*args, **kwargs)):
        yield event


def wrap_chat_completion(chat_completion: Callable[..., AsyncIterator[Any]]) -> Callable[..., AsyncIterator[Any]]:
    def chat_completion_without_act(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        args, kwargs = with_agenda(args, kwargs)
        query = search_query_for_turn()
        if query:
            return _with_search(chat_completion, query, args, kwargs)
        return filter_stream(chat_completion(*args, **kwargs))

    chat_completion_without_act._amadeus_act = True  # type: ignore[attr-defined]
    return chat_completion_without_act


async def _lock_reply_used(text: str) -> bool:
    """LOCK1: offer a clear yes / no to the study lock card (off the event loop, <= 1 s). Never raises."""
    try:
        if not text or _intent.match_lock_reply(text) is None:
            return False
        import asyncio

        return bool(await asyncio.to_thread(_lock.offer_reply, text))
    except Exception as exc:  # noqa: BLE001 - never disturb the conversation
        log.warning(f"Amadeus lock reply check failed: {type(exc).__name__}")
        return False


def wrap_chat(chat: Callable[..., AsyncIterator[Any]], **turn_kwargs: Any) -> Callable[..., AsyncIterator[Any]]:
    async def chat_with_actions(input_data: Any, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        turn = Turn(user_text_of(input_data), allow_actions=not is_proactive(input_data), **turn_kwargs)
        if turn.allow_actions and await _lock_reply_used(turn.user_text):
            # LOCK1: a clear yes / no to the open study lock card. The core says the fixed line itself
            # (no LLM reply, no keyword fallback, nothing else runs for this turn).
            turn.finished = True
            return
        token = _TURN.set(turn)
        try:
            async for item in chat(input_data, *args, **kwargs):
                yield item
        finally:
            turn.finish()  # also on interruption: The user's request still stands
            _mem.report_turn(turn.user_text, "".join(turn.reply), not turn.allow_actions)  # MEM: session transcript
            if not turn.allow_actions:  # LOCKCALL: a proactive (call) turn may owe the core its opening
                if _call.current() is not None:
                    _lock.drop_check()  # CALLFIX4: call_turn.finish reports it (with latency) when the task ends
                else:
                    _lock.report_opening("".join(turn.reply))
            try:
                _TURN.reset(token)
            except ValueError:  # finalised in another context
                _TURN.set(None)

    chat_with_actions._amadeus_act = True  # type: ignore[attr-defined]
    return chat_with_actions


def install_on_agent(agent: Any, **turn_kwargs: Any) -> bool:
    """Wrap an OLV BasicMemoryAgent instance in place (its LLM stream and its chat entry
    point). The LLM object keeps its class, so OLV's isinstance-based tool-mode checks still
    work. Returns True if the agent is (now) wrapped. Idempotent."""
    llm = getattr(agent, "_llm", None)
    chat = getattr(agent, "chat", None)
    completion = getattr(llm, "chat_completion", None)
    if not callable(chat) or not callable(completion):
        return False
    if not getattr(completion, "_amadeus_act", False):
        llm.chat_completion = wrap_chat_completion(completion)
    if not getattr(chat, "_amadeus_act", False):
        agent.chat = wrap_chat(chat, **turn_kwargs)
    return True
