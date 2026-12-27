"""The core turn loop (spec v0.8.2 Part C.3): build context, call model, parse tools, run, repeat.

- Model: one `LLMClient` (default Gemini Flash-Lite via OpenRouter, from config/llm.yaml) plus an
  optional tool-round client (`dialogue.tool_model`, unset = same model) for rounds after a tool ran.
- Tools: native tool calling when the client supports it (`supports_native_tools`: `complete_tools`
  plus the `supports_tools` flag); otherwise the JSON action block format
  (`<act>[{"name": ..., "args": {...}}]</act>` before the reply). A provider that refuses the native
  `tools` parameter (`ToolsUnsupportedError`) is switched to the block format for the rest of the
  process, and the same round is retried once in that format.
- Persona per turn: the builder may hold a callable persona source (the plugin manager), so a plugin
  switch applies on the next turn. Fixed lines (`core_offline`) come from `line_source`.
- At most `max_tool_rounds` (4) tool rounds per turn; then one last call without tools, and the reply
  says what is known. Every tool call goes through `PermissionGate` (tiers, confirm, audit).
- Barge-in: `submit()` with new input cancels the running turn (and any pending confirm card) first.
  A short confirm/cancel utterance while a card is open answers the card instead (no LLM call).
- Events (SSE-ready, via `emit(name, payload)`): reply.delta, reply.done, emotion, tool.pending, tool.done. A lesson in
  Markdown: reply.delta with `md` (the next piece of the text, only shown), then reply.speech (what is said about it).
- Model error or timeout (15 s): speak the offline line, never promise an action, audit it.

Wired into the hub by core/dialogue/service.py only when `dialogue.engine` is `core`.
"""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from core.clock import Clock
from core.curriculum.tasks import EvalFilter
from core.curriculum.tasks import split as split_eval
from core.dialogue import markdown, teaching
from core.dialogue.context import (FINAL_ARG, ConversationWindow, DialogueContextBuilder, compact_schemas,
                                   with_final_flag)  # fmt: skip
from core.language import FALLBACK_MARKER, join_text, missing_subtitle
from core.llm.base import (ChatMessage, LLMClient, LLMError, ToolCallingClient, ToolReply, ToolsUnsupportedError,
                           supports_native_tools)  # fmt: skip
from core.llm.providers.local_worker import Session, topic_key
from core.look_only import CAMERA_NOTE, LOOK_MARK
from core.tools.permissions import Emit, PermissionGate, ToolCall, ToolResult
from core.tools.registry import Tier
from core.voice_bridge import beats_event

MAX_CALLS_PER_ROUND = 3
LOCAL_TOOL_NAMES = ("run_shell", "read_file", "write_file", "list_dir", "download_file",
                    "trash_path", "element_under_cursor",
                    "read_front_window")  # AMA-60 (core/tools/local.py); BRIEF-A trash_path; BRIEF-B core/screen_read.py
READER_TOOL_NAMES = ("element_under_cursor", "read_front_window")  # they only look: no job to follow up on
# BRIEF-B: the tools a slim local round offers (a local job may also need one web lookup or a hand-over to the screen)
SLIM_TOOL_NAMES = (*LOCAL_TOOL_NAMES, "web_search", "screen_task")


def attach_image(msgs: list[ChatMessage], *images: str) -> list[ChatMessage]:
    """BRIEF-A look-only: the last user message (the user's words) carries the screenshot, or the pages of a solution."""
    for i in range(len(msgs) - 1, -1, -1):
        if msgs[i].role == "user":
            return [*msgs[:i], ChatMessage("user", msgs[i].content, images=images), *msgs[i + 1:]]
    return msgs


def with_camera(msgs: list[ChatMessage], picture: str | None) -> list[ChatMessage]:
    """The camera frame that came with the user's words (POST /turn `picture`): the last picture of their message, behind a
    note that says what it is."""
    at = next((i for i in range(len(msgs) - 1, -1, -1) if msgs[i].role == "user"), None)
    if not picture or at is None:
        return msgs
    m = msgs[at]
    return [*msgs[:at], ChatMessage("system", CAMERA_NOTE), ChatMessage("user", m.content, images=(*m.images, picture)), *msgs[at + 1:]]



DEFAULT_OFFLINE_LINE = "[neutral] The core is not answering right now. Try again in a moment."
LIMIT_NOTE = "Tool limit for this turn reached. Do not call tools; reply with what is known."
# AMA-61: after slim tool rounds, the full-persona call that writes the spoken reply from the tool results
FINISH_NOTE = ("The tool work for this turn is finished (results above). Do not call tools; reply to the user now "
               "with the real results, or ask what you need to know.")
# BRIEF-B: replaces the tool instructions (LOCAL_NOTE) once the tools have run
FINISH_NOTE_TRIM = (FINISH_NOTE + " State only facts the tool results show, no jokes about them. Say the real "
                    "absolute path of a file or folder you made or changed. If a step failed, was refused or not "
                    "confirmed, or part of the job is not done, say so honestly.")


def call_summary(calls: Sequence[ToolCall], limit: int = 400) -> str:
    """BRIEF-B: what a slim round called, for the next round (a tool result alone does not name its command)."""
    return "(called " + "; ".join(f"{c.name} {json.dumps(c.args, ensure_ascii=False)}" for c in calls)[:limit] + ")"


# --- parsing ---------------------------------------------------------------------------------------

_ACT = re.compile(r"<act>(.*?)</act>", re.DOTALL | re.IGNORECASE)
_ACT_OPEN = re.compile(r"<act>.*$", re.DOTALL | re.IGNORECASE)  # an unclosed block is never spoken
_EMOTION = re.compile(r"^\s*\[([a-z_]{1,20})\]\s*", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?\u3002\uff01\uff1f])\s*")


def parse_action_block(text: str) -> tuple[str, list[Any]]:
    """Fallback format -> (text without the blocks, raw call items). Bad JSON yields one bad item."""
    items: list[Any] = []
    for m in _ACT.finditer(text):
        try:
            payload = json.loads(m.group(1))
        except ValueError:
            items.append({"_bad": "action block is not JSON"})
            continue
        items.extend(payload if isinstance(payload, list) else [payload])
    clean = _ACT_OPEN.sub("", _ACT.sub("", text)).strip()
    return clean, items


def to_tool_call(raw: Any) -> ToolCall | str:
    """A raw call item -> ToolCall, or a drop reason. Any `tier` key from the model is ignored."""
    if not isinstance(raw, dict):
        return "call is not an object"
    if "_bad" in raw:
        return str(raw["_bad"])
    name = raw.get("name")
    args = raw.get("args", raw.get("arguments", {}))
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except ValueError:
            return "args are not JSON"
    if not isinstance(name, str) or not name:
        return "missing name"
    if not isinstance(args, dict):
        return "args must be an object"
    cid = raw.get("id")
    return ToolCall(name, args, cid) if isinstance(cid, str) and cid else ToolCall(name, args)


def split_emotion(text: str) -> tuple[str | None, str]:
    m = _EMOTION.match(text)
    return (m.group(1).lower(), text[m.end():]) if m else (None, text)


def sentences(text: str) -> list[str]:
    return [s for s in (x.strip() for x in _SENTENCE.split(text)) if s]


# UI84FIX1: models do not always write the subtitle marker exactly (`||EN|`, `|EN|`, fullwidth bars). A marker of
# the shape <punct><label><punct> (e.g. `||EN||`) also matches 1-3 of its punctuation characters (ASCII or the
# fullwidth twin) on each side, or 2-3 in front with none behind. Generic: built from whatever marker is active.
_MARKER_SHAPE = re.compile(r"([^\w\s]+)[ \t]*([A-Za-z0-9]+)[ \t]*([^\w\s]+)")
_MARKER_CACHE: dict[str, re.Pattern[str] | None] = {}


def marker_pattern(marker: str | None) -> re.Pattern[str] | None:
    """Regex for the loose forms of `marker`, or None when the marker has no <punct><label><punct> shape."""
    if not isinstance(marker, str) or not marker.strip():
        return None
    if marker in _MARKER_CACHE:
        return _MARKER_CACHE[marker]
    m = _MARKER_SHAPE.fullmatch(marker.strip())
    pat = None
    if m:
        chars = set(m.group(1) + m.group(3))
        chars |= {chr(ord(c) + 0xFEE0) for c in list(chars) if 0x21 <= ord(c) <= 0x7E}  # fullwidth twins
        cls = "[" + "".join(re.escape(c) for c in sorted(chars)) + "]"
        # BRIEF13: each label letter also matches its fullwidth twin (`\uff25\uff2e`), and 2-3 punctuation
        # characters behind the label with none in front (`EN||`) are a marker too.
        label = "".join(f"[{re.escape(c)}{re.escape(chr(ord(c) + 0xFEE0))}]" if 0x21 <= ord(c) <= 0x7E else re.escape(c)
                        for c in m.group(2))  # fmt: skip
        pat = re.compile(rf"{cls}{{1,3}}[ \t]*{label}[ \t]*{cls}{{1,3}}|{cls}{{2,3}}[ \t]*{label}(?![A-Za-z0-9])"
                         rf"|(?<![A-Za-z0-9\uff10-\uff5a]){label}[ \t]*{cls}{{2,3}}", re.IGNORECASE)  # fmt: skip
    _MARKER_CACHE[marker] = pat
    return pat


def normalize_marker(text: str, marker: str | None) -> str:
    """`text` with every loose form of the subtitle marker rewritten as the exact marker."""
    pat = marker_pattern(marker)
    if pat is None or not text:
        return text
    return pat.sub(marker.strip(), text)  # type: ignore[union-attr]


# --- turn state ------------------------------------------------------------------------------------


@dataclass
class TurnHandle:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    cancel_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    result: TurnResult | None = None

    def cancel(self) -> None:
        self.cancel_event.set()

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def join(self, timeout: float | None = None) -> TurnResult | None:
        if self.thread is not None:
            self.thread.join(timeout)
        return self.result


@dataclass
class TurnResult:
    turn_id: str
    status: str  # done | cancelled | model_error | escalated (BRIEF-B: a look-only turn goes on as a screen task)
    reply: str = ""
    spoken: str | None = None    # a Markdown lesson: what is said; `reply` is the text on the page
    emotion: str | None = None
    tool_rounds: int = 0
    model_calls: int = 0
    tool_results: list[ToolResult] = field(default_factory=list)
    started_at: Any = None       # clock time the turn started (CORE83S3: call-turn latency)
    first_delta_at: Any = None   # clock time of the first reply.delta
    # AMA-60: tokens summed over this turn's model calls (prompt_tokens, completion_tokens, total_tokens)
    usage: dict[str, int] = field(default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0,
                                                           "total_tokens": 0})  # fmt: skip


class _ModelTimeout(LLMError):
    pass


MD_PIECE_S = 0.06          # the model's pieces of a Markdown answer go out together at this pace
TEACH_SILENCE_S = 45.0   # a streaming teacher that writes nothing for so long is given up, whatever its limit for a lesson


# --- loop ------------------------------------------------------------------------------------------


class DialogueLoop:
    def __init__(
        self, llm: LLMClient, gate: PermissionGate, builder: DialogueContextBuilder, clock: Clock, *,
        tool_llm: LLMClient | None = None, window: ConversationWindow | None = None, emit: Emit | None = None,
        memory_reader: Callable[[str], str] | None = None, state_reader: Callable[[], Any] | None = None,
        on_exchange: Callable[[str, str], Any] | None = None, max_tool_rounds: int = 4,
        model_timeout_s: float = 15.0, max_tokens: int = 400, temperature: float | None = None,
        offline_line: str = DEFAULT_OFFLINE_LINE,
        line_source: Callable[[str], str | None] | None = None,
        marker_source: Callable[[], str | None] | None = None,
        after_turn: Callable[[str, TurnResult, dict[str, Any]], Any] | None = None,
    ) -> None:  # fmt: skip
        # CORE83S3: runs after every turn (done, model_error, cancelled) with the turn's meta: keyword
        # fallback, memory record / deferred command, call-opening report (service.py).
        self.after_turn = after_turn
        # SKYDIVE-FIX: (user words, reply) -> a replacement reply or None. The screen controller's honest-ack guard:
        # a reply that says a handed-off screen action already happened becomes "working on it".
        self.reply_guard: Callable[[str, str, bool], str | None] | None = None
        self.line_source = line_source        # plugin fixed lines (lines.yaml), e.g. "core_offline"
        self.marker_source = marker_source    # plugin subtitle marker; a reply holding it is not split
        self._no_native: set[int] = set()     # clients that refused native tools (id())
        self.llm = llm
        self.tool_llm = tool_llm or llm
        self.gate = gate
        self.builder = builder
        self.clock = clock
        self.window = window
        self.emit_cb = emit
        self.memory_reader = memory_reader
        self.state_reader = state_reader
        self.on_exchange = on_exchange
        self.max_tool_rounds = max(1, min(4, max_tool_rounds))
        self.model_timeout_s = model_timeout_s
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.offline_line = offline_line
        self._lock = threading.Lock()
        self._current: TurnHandle | None = None
        self._tl = threading.local()  # AMA-60: the running turn's usage accumulator (per turn thread)
        # AMA-60: a tool round may write a whole script into write_file's arguments; 400 tokens cut it off
        self.tool_max_tokens = max(max_tokens, 1500)
        self.local_trim = True  # BRIEF-B: screen.guards.local_prompt_trim
        # Teaching Beats (set by build_dialogue_service); None = the chat client also teaches
        self.teach_llm: LLMClient | None = None
        # a curriculum task (meta["task"]: {"note", "graded", "ref"}): (ref, tasks.Verdict) after an answer of the user was judged
        self.on_verdict: Callable[[Any, Any], Any] | None = None
        self.teach_fallback: LLMClient | None = None   # behind a local CLI teacher (teaching.teaching_clients)
        self.teach_max_tokens = 8000
        self.teach_timeout_s = 100.0

    # --- entry points ------------------------------------------------------------------------------

    def submit(self, text: str, meta: dict[str, Any] | None = None) -> TurnHandle | None:
        """New user input. Answers an open confirm card by keyword (returns None, no LLM call);
        otherwise cancels the running turn (barge-in) and starts a new one in a thread.
        `meta` (CORE83S3): {"proactive": bool, "call": {...}}; a proactive turn never runs tools."""
        if not (meta or {}).get("proactive") and self.gate.offer_utterance(text):
            return None
        handle = TurnHandle()
        self._take_over(handle)
        handle.thread = threading.Thread(target=self._run_handle, args=(text, handle, meta), daemon=True,
                                         name=f"dialogue-turn-{handle.id}")  # fmt: skip
        handle.thread.start()
        return handle

    def run_turn(self, text: str, handle: TurnHandle | None = None, meta: dict[str, Any] | None = None) -> TurnResult:
        """One turn, synchronously (the thread body of `submit`; also used directly by tests/CLI)."""
        if handle is None:
            handle = TurnHandle()
            self._take_over(handle)
        return self._run_handle(text, handle, meta)

    @property
    def current(self) -> TurnHandle | None:
        return self._current

    def _take_over(self, handle: TurnHandle) -> None:
        with self._lock:
            prev, self._current = self._current, handle
        if prev is not None and prev is not handle:
            prev.cancel()
            self.gate.cancel_pending("barge_in")

    def _run_handle(self, text: str, handle: TurnHandle, meta: dict[str, Any] | None = None) -> TurnResult:
        m = dict(meta or {})
        m["turn_id"] = handle.id
        try:
            handle.result = self._turn(text, handle, m)
        finally:
            with self._lock:
                if self._current is handle:
                    self._current = None
        if self.after_turn is not None and handle.result is not None:
            self._safe(lambda: self.after_turn(text, handle.result, m), None)
        return handle.result

    @staticmethod
    def _read(fn: Callable[..., Any] | None, text: str, meta: dict[str, Any], *default_args: Any) -> Any:
        """Call a context reader; readers marked `wants_turn` get the turn's (text, meta)."""
        if fn is None:
            return None
        if getattr(fn, "wants_turn", False):
            return fn(text, meta)
        return fn(*default_args)

    # --- the turn ----------------------------------------------------------------------------------

    def _emit(self, handle: TurnHandle, name: str, payload: dict[str, Any]) -> None:
        if handle.cancelled or self.emit_cb is None:
            return
        try:
            self.emit_cb(name, {**payload, "turn_id": handle.id})
        except Exception:  # noqa: BLE001 - a broken sink never stops the loop
            pass

    def _turn(self, text: str, handle: TurnHandle, meta: dict[str, Any] | None = None) -> TurnResult:
        meta = meta if meta is not None else {}
        proactive = bool(meta.get("proactive"))
        res = TurnResult(handle.id, "done", started_at=self._safe(self.clock.now, None))
        self._tl.usage = res.usage
        local_tools = bool(self._safe(lambda: "write_file" in self.gate.registry, False))
        memory = self._safe(lambda: self._read(self.memory_reader, text, meta, text) or "", "")
        history = self.window.turns if self.window else []
        if meta.get("teach") and not proactive and hasattr(self.builder, "build_teaching"):
            return self._teach(text, handle, res, memory or "", history, meta.get("lesson"), meta.get("task"), meta.get("picture"))
        state = self._safe(lambda: self._read(self.state_reader, text, meta), None)
        if meta.get("lesson") and hasattr(state, "extras"):  # an ordinary turn while a lesson is on the page
            state.extras.append(("lesson_step", json.dumps(meta["lesson"], ensure_ascii=False)))
            state.directives.append(teaching.LESSON_NOTE)
        # A proactive turn (call opening, idle open) never runs tools, including when a call opens.
        # BRIEF-A look-only: the screenshot rides on the user message; the turn only answers (no tools, no screen task)
        image = meta.get("image") if isinstance(meta.get("image"), str) else None
        # BRIEF-B: an out-of-scope turn only declines (SCOPE_NOTE: no tools), so it carries no tool schemas either
        no_tools = proactive or meta.get("look_only") or (self.local_trim and meta.get("scope"))
        schemas = [] if no_tools else self.gate.registry.model_schemas()
        spoken: list[str] = []
        rounds: list[tuple[str, list[dict[str, Any]]]] = []
        # AMA-61: tool rounds of a local job run on a slim prompt (compact rules and schemas, no persona, few-shots or
        # memory); their text is never spoken. The spoken reply comes from one full-persona call afterwards.
        local_turn = bool(getattr(state, "local_job", False)) and not proactive
        compact: list[dict[str, Any]] = self._safe(lambda: compact_schemas(schemas), []) if local_tools else []
        trim = self.local_trim and bool(compact)
        if trim:
            compact = with_final_flag([s for s in compact if s.get("name") in SLIM_TOOL_NAMES])
        finishing = False
        all_tools = False  # BRIEF-B: the slim rounds asked for a tool they do not offer

        for round_no in range(self.max_tool_rounds + 1):
            if handle.cancelled:
                res.status = "cancelled"
                return res
            allow_tools = not finishing and round_no < self.max_tool_rounds and bool(schemas)
            slim = (allow_tools and not all_tools and local_tools and bool(compact) and hasattr(self.builder, "build_tool_round")
                    and self._slim_round(round_no, local_turn, res.tool_results))  # fmt: skip
            client = self.llm if round_no == 0 else self.tool_llm

            def attempt(native: bool) -> tuple[str, list[Any]]:
                if slim:
                    msgs = self.builder.build_tool_round(text, state=state, history=history, tool_schemas=compact,
                                                         native_tools=native, tool_rounds=rounds,
                                                         **({"trim": True} if trim else {}))  # fmt: skip
                    return self._call(client, msgs, compact, native, self.tool_max_tokens)
                st = state.for_reply() if finishing and trim and hasattr(state, "for_reply") else state
                msgs = self.builder.build(text, memory=memory or "", state=st, history=history,
                                          tool_schemas=schemas if allow_tools else None, native_tools=native,
                                          tool_rounds=rounds)  # fmt: skip
                if not allow_tools and rounds:
                    msgs.append(ChatMessage("system", (FINISH_NOTE_TRIM if trim else FINISH_NOTE) if finishing
                                            else LIMIT_NOTE))  # fmt: skip
                if image:
                    msgs = attach_image(msgs, image)
                msgs = with_camera(msgs, meta.get("picture"))
                return self._call(client, msgs, schemas if allow_tools else [], native,
                                  self.tool_max_tokens if allow_tools and local_tools else self.max_tokens)

            try:
                native = self.native_for(client)
                try:
                    body, raw_calls = attempt(native)
                except ToolsUnsupportedError:
                    if not native:
                        raise
                    self._no_native.add(id(client))  # this provider/model: block format from now on
                    self.gate.record("native_tools_refused", {"model": getattr(client, "model", None)},
                                     "fallback", "using the action block format", handle.id)  # fmt: skip
                    res.model_calls += 1
                    body, raw_calls = attempt(False)
            except Exception as exc:  # noqa: BLE001 - LLMError, timeout, SDK errors alike
                res.model_calls += 1
                if handle.cancelled:
                    res.status = "cancelled"
                    return res
                self.gate.record("model_error", {"round": round_no}, "error", type(exc).__name__, handle.id)
                return self._offline(handle, res, spoken)
            res.model_calls += 1
            if handle.cancelled:
                res.status = "cancelled"
                return res

            if meta.get("front_text") and LOOK_MARK in body:  # BRIEF-B: the local text is not enough: tier 4
                more = self._safe(lambda: meta["escalate"](), None)
                if not isinstance(more, dict) or not isinstance(more.get("image"), str):
                    res.status = "escalated"  # no screenshot either: the service starts a screen task (tier 5)
                    self._emit(handle, "reply.done", {"text": "", "emotion": None, "status": res.status,
                                                      "tool_rounds": 0})  # fmt: skip
                    return res
                meta.pop("front_text")
                meta.update(more)
                image = more["image"]
                state = self._safe(lambda: self._read(self.state_reader, text, meta), None)
                continue
            body = body.replace(LOOK_MARK, "").strip()

            calls: list[ToolCall] = []
            for raw in raw_calls:
                c = to_tool_call(raw)
                if isinstance(c, str):
                    self.gate.record(raw.get("name") if isinstance(raw, dict) else None, raw, "dropped", c, handle.id)
                elif not allow_tools:
                    self.gate.record(c.name, c.args, "dropped", "max tool rounds reached", handle.id)
                elif len(calls) >= MAX_CALLS_PER_ROUND:
                    self.gate.record(c.name, c.args, "dropped", f"more than {MAX_CALLS_PER_ROUND} calls", handle.id)
                else:
                    calls.append(c)

            if slim and not calls:  # AMA-61: the tool work is done: the full-persona call writes the reply
                if rounds and trim and body.strip().upper().startswith("MORE"):
                    all_tools = True
                elif rounds:
                    finishing = True
                else:  # no tool was needed after all: an ordinary full turn (tools still allowed)
                    local_turn = False
                continue
            job_done = False
            if slim and trim:  # BRIEF-B: the model's own "this call ends the job" flag, never seen by the tool
                flags = [c.args.pop(FINAL_ARG, False) is True for c in calls]
                job_done = flags[-1] and len(calls) == len(raw_calls)
            emotion, reply = split_emotion(body)
            # AMA-60: a reply reporting local tool results (no screen_task in this turn) is about those results,
            # not a screen action: the screen's honest-ack guard does not apply to it
            local_only = (any(r.call.name in LOCAL_TOOL_NAMES for r in res.tool_results)
                          and not any(r.call.name == "screen_task" for r in res.tool_results)
                          and not any(c.name == "screen_task" for c in calls))  # fmt: skip
            if self.reply_guard is not None and not proactive and not local_only and not slim:
                emotion, reply = self._guard(handle, text, emotion, reply,
                                             any(c.name == "screen_task" for c in calls))  # fmt: skip
            if not slim:
                reply = self._with_subtitle(reply, self._safe(lambda: self.builder.marker(), None))
            confirm_in_round = any(self.gate.registry.tier_of(c.name) is Tier.NEEDS_CONFIRM for c in calls)
            if not confirm_in_round and not slim:  # stream now; with a confirm pending, hold the line until answered
                self._speak(handle, res, emotion, reply, spoken)
            if not calls:
                break
            results: list[ToolResult] = []
            for c in calls:
                r = self.gate.execute(c, turn_id=handle.id, emit=lambda n, p: self._emit(handle, n, p),
                                      cancelled=lambda: handle.cancelled)  # fmt: skip
                results.append(r)
                self._emit(handle, "tool.done", {"id": c.id, "name": c.name, "status": r.status,
                                                 "result": r.data})  # fmt: skip
            res.tool_results.extend(results)
            res.tool_rounds += 1
            if confirm_in_round and not slim and all(r.ok for r in results):
                self._speak(handle, res, emotion, reply, spoken)
            if handle.cancelled:
                res.status = "cancelled"
                return res
            rounds.append((body or call_summary(calls) if slim and trim else body, [r.for_model() for r in results]))
            if job_done and all(r.ok and not (isinstance(r.data, dict) and r.data.get("ok") is False) for r in results):
                finishing = True

        res.reply = join_text(spoken, self._safe(lambda: self.marker_source() if self.marker_source else None, None))
        self._emit(handle, "reply.done", {"text": res.reply, "emotion": res.emotion, "status": res.status,
                                          "tool_rounds": res.tool_rounds})  # fmt: skip
        if handle.cancelled:
            res.status = "cancelled"
            return res
        said = "" if proactive else text  # a proactive turn's prompt is not the user's words
        if self.window is not None:
            self._safe(lambda: self.window.append(said, res.reply), None)
        if self.on_exchange is not None:
            self._safe(lambda: self.on_exchange(said, res.reply), None)
        return res

    def _teach(self, text: str, handle: TurnHandle, res: TurnResult, memory: str, history: Sequence[Any],
               lesson: dict[str, Any] | None, task: dict[str, Any] | None = None, picture: str | None = None) -> TurnResult:  # fmt: skip
        """Teaching Beats: one call to the teaching model, no tools. Each beat goes out as soon as it is whole: a `formula`
        event with all beats so far, then its reply.delta (`beat` = its index), so the voice starts on the first one while
        the rest is still being written. A short answer (fewer than two beats) is an ordinary reply. When a model fails, the
        next one gets the prompt, together with the beats that are already out if there are any: the fallback teaching model
        behind a local CLI (also when its answer has no beat in it), then the chat model."""
        if not getattr(self.builder, "beats", False):
            return self._teach_markdown(text, handle, res, memory, history, task, picture)
        noted = {"task": task["note"]} if task else {}
        msgs = self.builder.build_teaching(text, memory=memory, history=history, lesson=lesson, **noted)
        images = tuple((task or {}).get("images") or ())
        msgs = with_camera(attach_image(msgs, *images) if images else msgs, picture)
        session = Session(topic=text, about=topic_key((lesson or {}).get("lesson")) or None, pictures=bool(images or picture))
        marker = self._safe(lambda: self.builder.marker(), None)
        beats: list[teaching.Beat] = []       # what the page and the voice have
        head: dict[str, Any] = {}             # the emotion tag in front of the answer
        t0, first_s = time.monotonic(), 0.0

        def fix(line: str) -> str:
            line = normalize_marker(line, marker) if marker else line
            if "emotion" not in head and line.strip():
                head["emotion"], line = split_emotion(line)
            return line

        def show(new: list[teaching.Beat]) -> None:
            nonlocal first_s
            new = [self._beat_subtitle(b, marker) for b in new[: teaching.MAX_BEATS - len(beats)]]
            if not new:
                return
            if not beats:
                first_s = time.monotonic() - t0
                res.first_delta_at = self._safe(self.clock.now, None)
                if head.get("emotion"):
                    res.emotion = head["emotion"]
                    self._emit(handle, "emotion", {"emotion": res.emotion})
            at = len(beats)
            beats.extend(new)
            self._emit(handle, "formula", beats_event([b.payload() for b in beats], topic=text, turn_id=handle.id))
            for i, b in enumerate(new, at):
                if b.spoken:
                    self._emit(handle, "reply.delta", {"text": b.line(marker), "beat": i})

        clients = self._teachers()
        body, used = "", None
        last: list[teaching.Beat] = []
        for client in clients:
            local = getattr(client, "local_cli", False)
            limit = client.timeout_s + 5 if local else self.teach_timeout_s   # a CLI ends its own process first
            why, last = "empty answer", []
            head.clear()
            parts, cut = teaching.BeatStream(marker, fix), EvalFilter() if task else None
            prompt = teaching.go_on(msgs, beats) if beats else msgs
            before = len(beats)
            try:
                if callable(getattr(client, "stream", None)):
                    body = self._stream(client, prompt, session, handle,
                                        lambda s: show(parts.feed(cut.feed(s) if cut else s)), limit)  # noqa: B023
                    last = (parts.feed(cut.finish()) if cut else []) + parts.finish()
                    body = split_eval(body)[0] if cut else body
                else:
                    body, _ = self._call(client, prompt, [], False, self.teach_max_tokens, limit)
                    body = cut.feed(body) + cut.finish() if cut else body
                    last = parts.feed(body) + parts.finish()
                if local and body.strip() and not last and len(beats) == before:
                    body, why = "", "no beats in the answer"
            except Exception as exc:  # noqa: BLE001 - LLMError, timeout, SDK errors alike
                body, last, why = "", [], teaching.fallback_reason(exc)
            res.model_calls += 1
            if handle.cancelled:
                res.status = "cancelled"
                return res
            if body.strip():
                used = client
                break
            self.gate.record("model_error", {"teaching": True, "model": getattr(client, "model", None)}, "error",
                             why, handle.id)  # fmt: skip
            if local or beats:
                print(f"dialogue: teaching fallback: {why}" + (f" (after {len(beats)} beats)" if beats else ""), flush=True)
        if used is None:
            if not beats:
                return self._offline(handle, res, [])
            self._offline(handle, res, [b.line(marker) for b in beats if b.spoken], beats=len(beats))   # it broke off
            if self.window is not None:
                self._safe(lambda: self.window.append(text, teaching.transcript(beats, marker)), None)
            return res
        if beats or len(last) > 1:
            show(last)
            res.reply = "\n".join(b.line(marker) for b in beats if b.spoken)
            kept = teaching.transcript(beats, marker)
            if callable(getattr(used, "renamed", None)):
                self._safe(lambda: used.renamed(text), None)   # the page now shows this lesson: questions name it
            print(f"dialogue: teaching: first beat {first_s:.1f} s, {len(beats)} beats {time.monotonic() - t0:.1f} s "
                  f"({getattr(used, 'model', '?')})", flush=True)  # fmt: skip
        else:
            emotion, plain = split_emotion(normalize_marker(body, marker) if marker else body)
            spoken: list[str] = []
            if last:
                reply = self._beat_subtitle(last[0], marker).line(marker)
            else:
                reply = self._with_subtitle(parse_action_block(plain)[0], marker)
            if last and last[0].latex:
                reply = f"{reply} \\({teaching.plain_tex(last[0].latex)}\\)".strip()
            self._speak(handle, res, emotion, reply, spoken)
            res.reply = kept = join_text(spoken, marker)
        self._emit(handle, "reply.done", {"text": res.reply, "emotion": res.emotion, "status": res.status, "tool_rounds": 0,
                                          **({"beats": len(beats)} if beats else {})})  # fmt: skip
        if handle.cancelled:
            res.status = "cancelled"
            return res
        self._judged(task, cut)
        if self.window is not None:
            self._safe(lambda: self.window.append(text, kept), None)
        if self.on_exchange is not None:
            self._safe(lambda: self.on_exchange(text, kept), None)
        return res

    def _judged(self, task: dict[str, Any] | None, cut: EvalFilter | None) -> None:
        """Pass on the teacher's verdict on a curriculum task. The turn that opened the task is not `graded`: whatever the model
        wrote there, the user has not answered yet."""
        if task and task.get("graded") and cut is not None and cut.verdict is not None and self.on_verdict is not None:
            self._safe(lambda: self.on_verdict(task["ref"], cut.verdict), None)

    def _teachers(self) -> list[Any]:
        """Who teaches, in order: the teaching model, the one behind a local CLI, the chat model."""
        out: list[Any] = []
        for c in (self.teach_llm, self.teach_fallback, self.llm):
            if c is not None and not any(c is x for x in out):
                out.append(c)
        return out

    def _teach_markdown(self, text: str, handle: TurnHandle, res: TurnResult, memory: str, history: Sequence[Any],
                        task: dict[str, Any] | None = None, picture: str | None = None) -> TurnResult:  # fmt: skip
        """The default lesson: one Markdown answer, shown while it is written (reply.delta with `md`: the next piece of the
        text as it is). What the voice says comes from the answer's own <spoken> block, which never reaches the page
        (reply.speech, at the end). When a model fails in the middle, the next one goes on where the text stopped."""
        msgs = self.builder.build_teaching(text, memory=memory, history=history, **({"task": task["note"]} if task else {}))
        images = tuple((task or {}).get("images") or ())       # the pages of a solution that was handed in
        msgs = with_camera(attach_image(msgs, *images) if images else msgs, picture)
        session = Session(topic=text, pictures=bool(images or picture))
        marker = self._safe(lambda: self.builder.marker(), None)
        shown = held = spoken = ""
        t0, first_s, sent = time.monotonic(), 0.0, 0.0

        def put(piece: str, emotion: str | None = None, now: bool = False) -> None:
            nonlocal shown, held, first_s, sent
            held += piece
            if not held or (shown and not now and time.monotonic() - sent < MD_PIECE_S):
                return
            if not shown:
                first_s = time.monotonic() - t0
                res.first_delta_at = self._safe(self.clock.now, None)
                if emotion:
                    res.emotion = emotion
                    self._emit(handle, "emotion", {"emotion": emotion})
            shown, piece, held, sent = shown + held, held, "", time.monotonic()
            self._emit(handle, "reply.delta", {"text": piece, "md": True})

        used = cut = None
        for client in self._teachers():
            local = getattr(client, "local_cli", False)
            limit = client.timeout_s + 5 if local else self.teach_timeout_s   # a CLI ends its own process first
            why, before = "empty answer", len(shown)
            parts, cut = markdown.MarkdownStream(marker or FALLBACK_MARKER, head=not shown), EvalFilter() if task else None
            prompt = markdown.go_on(msgs, shown) if shown else msgs
            try:
                if callable(getattr(client, "stream", None)):
                    self._stream(client, prompt, session, handle,
                                 lambda s: put(parts.feed(cut.feed(s) if cut else s), parts.emotion), limit)  # noqa: B023
                else:
                    body = self._call(client, prompt, [], False, self.teach_max_tokens, limit)[0]
                    put(parts.feed(cut.feed(body) if cut else body), parts.emotion)
                if cut:
                    put(parts.feed(cut.finish()), parts.emotion)
                put(parts.finish(), parts.emotion, now=True)
                if len(shown) > before or parts.spoken.strip():
                    used, spoken = client, parts.spoken
            except Exception as exc:  # noqa: BLE001 - LLMError, timeout, SDK errors alike
                why = teaching.fallback_reason(exc)
                put("", now=True)
            res.model_calls += 1
            if handle.cancelled:
                res.status = "cancelled"
                return res
            if used is not None and shown.strip():
                break
            used = None
            self.gate.record("model_error", {"teaching": True, "model": getattr(client, "model", None)}, "error",
                             why, handle.id)  # fmt: skip
            if local or shown:
                print(f"dialogue: teaching fallback: {why}" + (f" (after {len(shown)} characters)" if shown else ""), flush=True)
        if used is None:
            if not shown.strip():
                return self._offline(handle, res, [])
            res.status = "model_error"                         # it broke off and nobody could go on
            said, *read = normalize_marker(split_emotion(self.offline_text())[1], FALLBACK_MARKER).split(FALLBACK_MARKER)
            spoken = said.strip()
            put("\n\n" + (read[-1] if read else said).strip(), now=True)
        res.reply = shown.strip()
        res.spoken = self._safe(lambda: markdown.speech(spoken, res.reply), "")
        print(f"dialogue: teaching: first text {first_s:.1f} s, {len(res.reply)} characters {time.monotonic() - t0:.1f} s "
              f"({getattr(used, 'model', '?')})", flush=True)  # fmt: skip
        if res.spoken:
            kind = getattr((task or {}).get("ref"), "kind", None)       # a tutorial has a voice by default (core/voice/router.py)
            self._emit(handle, "reply.speech", {"text": res.spoken, **({"task_kind": kind} if kind else {})})
        self._emit(handle, "reply.done", {"text": res.reply, "emotion": res.emotion, "status": res.status, "tool_rounds": 0,
                                          "md": True, "spoken": res.spoken})  # fmt: skip
        if handle.cancelled:
            res.status = "cancelled"
            return res
        if used is not None:
            self._judged(task, cut)
        kept = markdown.for_history(res.reply)
        if self.window is not None:
            self._safe(lambda: self.window.append(text, kept), None)
        if self.on_exchange is not None and res.status == "done":
            self._safe(lambda: self.on_exchange(text, kept), None)
        return res

    def _stream(self, client: Any, msgs: list[ChatMessage], session: Session, handle: TurnHandle,
                push: Callable[[str], Any], limit_s: float) -> str:  # fmt: skip
        """`client.stream` with the turn's time limit. `push` runs here, on the turn's own thread, so nothing can go out
        once this has returned or raised. A cancelled turn leaves at once; the client then stops by itself."""
        box: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        stop = threading.Event()

        def run() -> None:
            try:
                box.put(("done", client.stream(msgs, lambda s: box.put(("text", s)), max_tokens=self.teach_max_tokens,
                                               temperature=self.temperature, session=session,
                                               cancelled=lambda: stop.is_set() or handle.cancelled)))  # fmt: skip
            except BaseException as exc:  # noqa: BLE001
                box.put(("error", exc))

        threading.Thread(target=run, daemon=True, name="dialogue-model-stream").start()
        # a local CLI without a worker runs once and gives its whole answer in one piece at the end
        pieces = not getattr(client, "local_cli", False) or getattr(client, "pool", None) is not None
        silence = TEACH_SILENCE_S if pieces else limit_s
        heard = time.monotonic()
        end = heard + limit_s
        try:
            while True:
                now = time.monotonic()
                left = min(end, heard + silence) - now
                if handle.cancelled:
                    raise LLMError("cancelled")
                if left <= 0:
                    raise _ModelTimeout(f"model call over {limit_s}s" if now >= end else f"model silent for {silence}s")
                try:
                    kind, value = box.get(timeout=min(0.05, left))
                except queue.Empty:
                    continue
                if kind == "error":
                    raise value
                if kind == "done":
                    break
                push(value)
                heard = time.monotonic()
        except Exception as exc:
            self._usage(client, None, type(exc).__name__)
            raise
        finally:
            stop.set()
        self._usage(client, value, None)
        self._add_usage(value)
        return value.text or ""

    def _beat_subtitle(self, beat: teaching.Beat, marker: str | None) -> teaching.Beat:
        """Two languages and a beat without its SUBTITLE line: it gets one, or the page would show the voice language."""
        if not marker or not beat.spoken or beat.subtitle:
            return beat
        return replace(beat, subtitle=self._safe(lambda: missing_subtitle(beat.spoken), ""))

    def _with_subtitle(self, reply: str, marker: str | None) -> str:
        """The same for an ordinary reply. `marker` = this turn's one (None = one language, nothing to add)."""
        if not marker or not reply.strip() or marker in normalize_marker(reply, marker):
            return reply
        sub = self._safe(lambda: missing_subtitle(reply), "")
        return f"{join_text(x.strip() for x in reply.splitlines() if x.strip())} {marker} {sub}" if sub else reply

    @staticmethod
    def _slim_round(round_no: int, local_turn: bool, done: Sequence[ToolResult]) -> bool:
        """AMA-61: a slim tool round? The first round of a turn the Decider called a local job, and any later round
        in which every tool run so far was a local tool (a screen_task or other tool keeps the full prompt)."""
        if round_no == 0 or not done:
            return local_turn
        return all(r.call.name in LOCAL_TOOL_NAMES for r in done)

    def _guard(self, handle: TurnHandle, text: str, emotion: str | None, reply: str,
               calling: bool = False) -> tuple[str | None, str]:  # fmt: skip
        """`calling`: this round also calls screen_task (the action has not even started yet)."""
        guard = self.reply_guard
        fixed = self._safe(lambda: guard(text, reply, calling) if guard else None, None)
        if not isinstance(fixed, str) or fixed == reply:
            return emotion, reply
        self._safe(lambda: self.gate.record("reply_guard", {"reply": reply[:160]}, "replaced",
                                            "screen action not finished", handle.id), None)  # fmt: skip
        if not fixed:
            return emotion, ""
        tag, line = split_emotion(fixed)
        return tag or emotion, line

    def native_for(self, client: Any) -> bool:
        """Native tool calling for this client? (capability flag, minus clients that refused it)."""
        return supports_native_tools(client) and id(client) not in self._no_native

    def _speak(self, handle: TurnHandle, res: TurnResult, emotion: str | None, reply: str, spoken: list[str]) -> None:
        if emotion and res.emotion is None:
            res.emotion = emotion
            self._emit(handle, "emotion", {"emotion": emotion})
        marker = self._safe(lambda: self.marker_source() if self.marker_source else None, None)
        if marker:  # UI84FIX1: `||EN|`, fullwidth bars, ... -> the exact marker (TTS split and /ui display)
            reply = normalize_marker(reply, marker)
        # A bilingual reply (main text + subtitle marker + subtitle) is one unit: splitting it by
        # sentence would separate the subtitle from its line.
        parts = [reply.strip()] if marker and marker in reply and reply.strip() else sentences(reply)
        if parts and res.first_delta_at is None:
            res.first_delta_at = self._safe(self.clock.now, None)
        for s in parts:
            spoken.append(s)
            self._emit(handle, "reply.delta", {"text": s})

    def offline_text(self) -> str:
        line = self._safe(lambda: self.line_source("core_offline") if self.line_source else None, None)
        return line if isinstance(line, str) and line.strip() else self.offline_line

    def _offline(self, handle: TurnHandle, res: TurnResult, spoken: list[str], beats: int = 0) -> TurnResult:
        res.status = "model_error"
        emotion, line = split_emotion(self.offline_text())
        self._speak(handle, res, emotion, line, spoken)
        res.reply = join_text(spoken, self._safe(lambda: self.marker_source() if self.marker_source else None, None))
        self._emit(handle, "reply.done", {"text": res.reply, "emotion": res.emotion, "status": res.status,
                                          "tool_rounds": res.tool_rounds, **({"beats": beats} if beats else {})})  # fmt: skip
        return res

    def _call(self, client: Any, msgs: list[ChatMessage], tools: list[dict[str, Any]],
              native: bool, max_tokens: int | None = None,
              timeout_s: float | None = None) -> tuple[str, list[Any]]:  # fmt: skip
        """Model call with the turn timeout -> (spoken text, raw tool call items)."""
        cap = max_tokens or self.max_tokens
        try:
            if native:
                out = self._with_timeout(lambda: client.complete_tools(msgs, tools, max_tokens=cap,
                                                                       temperature=self.temperature))  # fmt: skip
            else:
                out = self._with_timeout(lambda: client.complete(msgs, json_mode=False, max_tokens=cap,
                                                                 temperature=self.temperature), timeout_s)  # fmt: skip
        except Exception as exc:
            self._usage(client, None, type(exc).__name__)
            raise
        self._usage(client, out, None)
        self._add_usage(out)
        if native:
            text, extra = parse_action_block(out.text or "")  # a stray block is stripped, never spoken
            return text, list(out.tool_calls or []) + extra
        return parse_action_block(out.text or "")

    # SPEEDFIX: every dialogue model call's tokens go to llm_usage.jsonl (set by build_dialogue_service)
    usage_sink: Callable[[Any, Any, str | None], Any] | None = None

    def _add_usage(self, out: Any) -> None:
        """AMA-60: add one model call's tokens to the running turn's TurnResult.usage."""
        acc = getattr(self._tl, "usage", None)
        u = getattr(out, "usage", None)
        if acc is None or u is None:
            return
        try:
            tin, tout = int(getattr(u, "input_tokens", 0) or 0), int(getattr(u, "output_tokens", 0) or 0)
            acc["prompt_tokens"] += tin
            acc["completion_tokens"] += tout
            acc["total_tokens"] += int(getattr(u, "total_tokens", 0) or 0) or tin + tout
        except (TypeError, ValueError):
            pass

    def _usage(self, client: Any, out: Any, error: str | None) -> None:
        sink = self.usage_sink
        if sink is None:
            return
        try:
            sink(client, out, error)
        except Exception:  # noqa: BLE001 - logging never breaks a turn
            pass

    def _with_timeout(self, fn: Callable[[], Any], timeout_s: float | None = None) -> Any:
        limit = timeout_s or self.model_timeout_s
        box: dict[str, Any] = {}
        done = threading.Event()

        def run() -> None:
            try:
                box["value"] = fn()
            except BaseException as exc:  # noqa: BLE001
                box["error"] = exc
            finally:
                done.set()

        threading.Thread(target=run, daemon=True, name="dialogue-model-call").start()
        if not done.wait(limit):
            raise _ModelTimeout(f"model call over {limit}s")
        if "error" in box:
            raise box["error"]
        return box["value"]

    @staticmethod
    def _safe(fn: Callable[[], Any], default: Any) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001
            return default


# --- clients from config ----------------------------------------------------------------------------


def build_dialogue_clients(config: Any, env: Any = None, *,
                           llm_yaml: str | Path | None = None) -> tuple[LLMClient, LLMClient]:  # fmt: skip
    """(chat client, tool-round client) from config/llm.yaml + `dialogue.model` / `dialogue.tool_model`.
    Unset model = the active provider's pinned model; unset tool_model = the chat client itself."""
    from core.llm.factory import build_llm, load_llm_config

    llm_cfg = load_llm_config(llm_yaml or config.resolve(config.llm.config_file))
    d = config.dialogue

    def with_model(model: str | None) -> LLMClient:
        if not model:
            return build_llm(llm_cfg, env)
        cfg = llm_cfg.model_copy(deep=True)
        cfg.providers[cfg.active] = cfg.providers[cfg.active].model_copy(update={"model": model})
        return build_llm(cfg, env)

    chat = with_model(d.model)
    tool = chat if not d.tool_model or d.tool_model == chat.model else with_model(d.tool_model)
    return chat, tool


def default_window(config: Any, clock: Clock) -> ConversationWindow:
    d = config.dialogue
    path = config.resolve(config.paths.data_dir) / "dialogue" / "window.json"
    return ConversationWindow(path, clock, max_turns=d.window_turns, retention_days=d.window_retention_days)


__all__: Sequence[str] = ("DialogueLoop", "ToolReply", "ToolCallingClient", "TurnHandle", "TurnResult",
                          "build_dialogue_clients", "default_window", "parse_action_block")  # fmt: skip
