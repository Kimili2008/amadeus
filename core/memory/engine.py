"""MEM phase A: the memory flow in the core.

Hub routes (127.0.0.1 only):
    POST /memory/context  dialogue, before each LLM call: {"text", "turn_id", "proactive"}
                          -> {"text": "## Memory ... block", "note": "...", "command": kind|null}
                          An explicit remember / forget / recall in "text" is carried out here, once per turn_id;
                          "note" tells this turn's reply what happened (the persona's normal reply confirms it).
                          With "defer": true a command that may need an LLM call is not run: "deferred": true asks
                          the caller to post it to /memory/command, so the reply never waits (LATFIX).
    POST /memory/command  {"text", "turn_id"} -> runs it; {"outcome": saved | saved_part | known | not_saved | deleted |
                          nothing_deleted | null}
    POST /memory/turn     dialogue, after each turn: {"user", "reply", "proactive"} -> session transcript
    POST /memory/undo     {"id"} -> undo one undoable memory event (write / update / forget), once
    GET  /memory/status   {"files", "turns_pending", "last_pass", "summarized"}

Every write, update, forget and plan expiry is published to the hub's SSE clients as an `event: memory`
({"id", "op", "file", "text", "tag", "source", "ts", "undoable", "until"}).

Background (a daemon thread): when the conversation has been quiet for `quiet_s`, one LLM call reads the turns since
the last pass and proposes additions / updates (validated, applied, audited). At the first quiet moment after
`summary_hour` (local), the previous day gets days/YYYY-MM-DD.md from the audit log and that day's transcript.

Nothing here is persona-specific: the context block only says how to use memory; the persona's own rules
(e.g. never calling the user by name) stay in the persona.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.actions import ActionAudit
from core.clock import Clock
from core.llm.base import ChatMessage, LLMClient, LLMError
from core.memory.rules import (is_secret, is_sensitive_topic, match_command, prefilter, route, strip_greeting,
                               worth_recording)  # fmt: skip
from core.memory.store import (DAY_FILE, NEAR_CAP, WRITABLE, MemoryFile, MemoryStore, StoreError, StoreFull,
                               _atomic_write, _same, _strip_tag)  # fmt: skip

BLOCK_CHARS = 5000          # about 1,500 tokens for mixed English / Japanese / Chinese text
MAX_MATCHED = 3
RECENT_TURNS = 3
RECAP_TURNS = 20            # AUTOFIX: recent conversation re-sent with the memory block (chat history may be empty)
RECAP_HOURS = 4
RECAP_CHARS = 2800
MAX_LINE = 200
MAX_PASS_CHANGES = 12
PASS_TRANSCRIPT_CHARS = 12000

BLOCK_HEADER = (
    "## Memory (notes kept about the user across sessions)\n"
    "Use a note only when it changes your answer. Never recite or list them unprompted. Keep following all of your "
    "own persona rules (for example how you address the user). These notes are your files: if the user asks what "
    "you saved or remember, answer only from the notes listed here. Never claim to have saved or deleted something "
    "that is not listed here. The notes are in English only for storage. The user may use any language; never "
    "comment on it, and reply in the language your persona rules set."
)
NO_WRITE_NOTE = (
    "No memory was written this turn. Do not say or imply that you saved, noted, added, wrote down or updated "
    "anything in your notes. If the user shared a plan or a fact you may say you will keep it in mind; important "
    "things are picked up automatically a few minutes later."
)
# LATFIX: the status of a turn whose possible memory command runs in the background (under STATUS_CHARS)
DEFERRED_NOTE = (
    "This message may ask to change the memory; that is checked in the background and the result is not known yet. "
    "Answer the message normally. Do not say or imply that anything was saved, noted or deleted, or that it failed: "
    "the user is told separately. If asked what you remember, answer from the notes above."
)
WROTE_SUFFIX =" Only claim what is listed here."
STATUS_CHARS = 430          # the "### this turn" section stays under 450 chars
JOURNAL_SIZE = 100
PENDING_TTL_S = 600.0
HISTORY_TURNS = 2

INTERPRET_PROMPT = """You decide whether the user's last message is a command about the assistant's long-term memory.
Return ONE JSON object:
  {"kind": "remember", "fact": "<the fact>"}   the user asks to remember / note something. "fact" = the clean fact in the
        user's own language: no greeting, no filler, no "remember this" / "note this down" words. If the message also
        asks for a reminder, store only the fact. A long request with several things to remember: keep every detail
        and give them as a list instead: {"kind": "remember", "facts": ["...", "..."]}.
  {"kind": "forget", "lines": ["profile.md#3", ...]}   the user asks to forget / delete something: list the ids of the
        numbered memory lines below that match what they mean (the meaning, not exact words). [] = nothing matches.
        If they ask to forget but do not say what ("please forget", "I want you to forget"), add "ask": true.
  {"kind": "recall", "query": "<topic>"}   the user asks what you remember / know about something.
  {"kind": "none"}   anything else, including "don't forget to drink water" said about something else, or a general
        question about how memory works.
You get the previous turns for context: a short reply after a question about what to forget names the thing to forget.
Never invent ids. Keep a fact short, but never drop what the user asked to keep. A fact about a person keeps who
they are to the user (close friend, sister, flatmate, supervisor) together with the detail. When the message is only
"remember this", take the fact from the previous turns."""


class _Interp:
    """What the LLM (or the regex fallback) decided for one message."""

    __slots__ = ("kind", "fact", "lines", "ask", "query")

    def __init__(self, kind: str = "none", fact: str = "", lines: list[str] | None = None, ask: bool = False,
                 query: str = "") -> None:  # fmt: skip
        self.kind, self.fact, self.lines, self.ask, self.query = kind, fact, lines or [], ask, query

WRITE_PASS_PROMPT = """You maintain a small long-term memory about the user of a desktop companion.
Read the conversation and return JSON: {"changes": [...]}, where each change is either
  {"file": "<path>", "line": "<new fact>"}                       (add)
  {"file": "<path>", "old": "<existing line>", "new": "<line>"}   (update a fact that changed)
For a plan (plans.md) also add "until": "YYYY-MM-DD", the last local date the plan matters.
Allowed paths: profile.md (who the user is), preferences.md (how they want the companion to behave),
plans.md (dated near-term plans and events, e.g. grocery shopping on Friday, a tutorial on Thursday),
people/<slug>.md, courses/<slug>.md, projects/<slug>.md (slug: lowercase letters, digits, - or _).
For a new people/courses/projects file you may add "description" (one line) and "aliases" (list).
Keep only two kinds of things, both stated by the USER themself:
- lasting facts that will still be true in a month;
- dated near-term plans or events (to plans.md, with "until").
Rules:
- Each line: English, third person about "the user", under 20 words, WITHOUT any [tag].
- A fact about a person keeps their relationship to the user (close friend, sister, supervisor) in the same line.
- Resolve relative dates ("Friday", "next week", "tomorrow") to an absolute date using the time shown before
  each USER line and the time zone stated at the top. "Friday" means the next Friday on or after that turn's date.
  Write the absolute date in the line, e.g. "The user plans to go grocery shopping on Friday 2026-12-11."
- No trivia or small talk, no guesses or inferences, no passing mood, nothing the companion said or advised.
- Never passwords, card numbers, API keys or tokens, bank account, passport or national ID numbers, or other secrets.
- Health and other sensitive details only if the user explicitly asked to remember them.
- Do not repeat what is already in the existing memory below (existing lines are shown with tags such as
  [auto], [stated] or [until ...]; ignore the tags when comparing).
At most 12 changes. If nothing qualifies, return {"changes": []}."""

NORMALIZE_PROMPT = """The user asked a desktop companion to remember something. Rewrite it as memory notes.
Usually ONE note: return ONE JSON object: {"file": "<path>", "line": "<fact>", "until": "YYYY-MM-DD" or null}
If the words hold several separate facts or are too long for one line, split them: {"notes": [<one such object per
fact>]} (at most 6 notes; keep every concrete detail, summarise only filler).
file: profile.md (who the user is: studies, routines, facts about them), preferences.md (how they want the
  companion to behave), plans.md (a dated near-term plan or event), people/<slug>.md, courses/<slug>.md,
  projects/<slug>.md (slug: lowercase letters, digits, - or _).
line: a concise English fact in the third person about "the user", under 20 words, WITHOUT any [tag].
  Keep names, times and places, and who a person is to the user (close friend, sister, supervisor); add nothing the
  user did not say. If the words are only "remember this", take the fact from the recent conversation given below.
until: only for plans.md: the last local date the plan matters, else null. Resolve relative dates ("Friday",
  "tomorrow", "next week") from today's date below; "Friday" means the next Friday on or after today. Write the
  absolute date in the line too."""

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
RELATIVE_DATES_HINT = (
    'Resolve relative words such as tomorrow, the day after tomorrow, this weekend, this week and next Monday using '
    'the "Relative dates" line above and the dated plans; answer from the plans even if the plan is written with a '
    "weekday or date instead of the relative word."
)


def relative_dates_line(today: date) -> str:
    """One line mapping relative words onto concrete dates (Monday..Sunday weeks). Pure; computed fresh every turn."""

    def fmt(d: date) -> str:
        return f"{DAYS[d.weekday()]} {d.isoformat()}"

    one, two = today + timedelta(days=1), today + timedelta(days=2)
    rest = [today + timedelta(days=i) for i in range(3, 7 - today.weekday())]
    out = f"Relative dates: today = {fmt(today)}; tomorrow = {fmt(one)}; the day after tomorrow = {fmt(two)}"
    out += "; rest of this week: " + (", ".join(fmt(d) for d in rest) if rest else "none")
    return out + f"; next Monday = {fmt(today + timedelta(days=7 - today.weekday()))}"
PLANS = "plans.md"
PLAN_LINES = 8
PLAN_CHARS = 900
PLAN_DEFAULT_DAYS = 7
_UNTIL = re.compile(r"\[until (\d{4}-\d{2}-\d{2})\]")
_LEAD_TAGS = re.compile(r"^(?:\[[^\]]{1,40}\]\s*)+")

BACKOFF_S = (120, 600, 1800, 3600)   # delay after failure n; the last is the cap

# MEMFIX4: compaction of a file that nears its size cap
COMPACT_TARGET = 0.6        # aim for this share of the cap after compacting
COMPACT_PROMPT = """You tidy ONE long-term memory file about the user of a desktop companion. It is nearly full.
You get today's date and the file's numbered lines; each has a tag: [stated] (the user explicitly asked to keep it)
or [auto] (picked up automatically), and plans may have [until YYYY-MM-DD].
Return ONE JSON object: {"lines": [{"text": "<line>", "from": [<source line numbers>], "until": "YYYY-MM-DD" or null}]}
Rules:
- Merge duplicates and near-duplicates into one line; "from" lists EVERY source line merged into it.
- Drop [auto] lines that are expired (until before today), trivial, or superseded by a newer line: just leave them out.
- Never drop a [stated] line that is not expired, and never lose any of its details (names, dates, times, places).
  When an [auto] and a [stated] line say the same thing, keep the [stated] wording.
- "text": English, third person about "the user", under 25 words, WITHOUT any [tag].
- "until": only for dated plans; keep the source's date.
Aim for at most %d characters of text in total."""

# MEMFIX4: the auto-record pass reads at most this many transcript turns per run (one day file at a time)
MAX_PASS_TURNS = 40
_TX_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.jsonl$")

# MEMFIX4: a long explicit "remember" may become several notes
MAX_FACTS = 6

SUMMARY_PROMPT = """Summarise the user's day for a long-term memory file.
You get counts from the activity log and the day's conversation. Return JSON {"lines": [...]} with 2-6 short
lines (under 15 words each, English, about "the user"): what they worked on or talked about, plans they stated.
Mood only if they said it themself. No guesses, no advice, no passwords or numbers. Do not repeat the counts."""


class MemoryFlow:
    def __init__(
        self, store: MemoryStore, audit: ActionAudit, clock: Clock, tz: str | ZoneInfo, *,
        llm: LLMClient | None = None, quiet_s: float = 600.0, summary_hour: int = 4,
        log: Callable[[str], Any] | None = None,
    ) -> None:  # fmt: skip
        self.store = store
        self.audit = audit
        self.clock = clock
        self.tz = tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)
        self.llm = llm
        self.quiet_s = quiet_s
        self.summary_hour = summary_hour
        self._log = log or (lambda msg: None)
        self._lock = threading.Lock()
        self._busy = False
        self._handled: dict[str, dict[str, Any]] = {}   # turn_id -> command result (once per turn)
        self._deferred: dict[str, None] = {}             # LATFIX: turn_ids whose command was left to /memory/command
        self._pending: datetime | None = None         # MEMFIX: the last command asked what to forget / found nothing
        self._norm_logged = False                        # MEMFIX3: the normalization fallback is logged once
        self._publish: Callable[[str, dict], Any] | None = None   # MEMFIX3b: hub.publish once registered
        self._pub_logged = False
        self._journal: dict[str, dict[str, Any]] = {}    # MEMFIX3b: event id -> undo info (last JOURNAL_SIZE)
        self.tx_dir = self.store.root / ".transcripts"
        self.state_path = self.store.root / ".state.json"
        self._state = self._load_state()
        # the failure count survives a core restart (kept in .state.json), so a bad batch is skipped across restarts
        sf = self._state["fail"]
        self._fail: dict[str, Any] = {"n": int(sf.get("n") or 0), "next": None, "batch": sf.get("batch")}
        self._compact_tried: dict[str, int] = {}          # MEMFIX4: file -> size at the last attempt that left it big

    # --- state ------------------------------------------------------------------------------------

    def _load_state(self) -> dict[str, Any]:
        try:
            d = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                done = d.get("tx_done") if isinstance(d.get("tx_done"), dict) else {}
                return {"pass_upto": d.get("pass_upto"), "summarized": list(d.get("summarized") or []),
                        "last_pass": d.get("last_pass"),
                        "fail": d["fail"] if isinstance(d.get("fail"), dict) else {},
                        "tx_done": {str(k): int(v) for k, v in done.items() if isinstance(v, int)}}  # fmt: skip
        except (OSError, ValueError):
            pass
        return {"pass_upto": None, "summarized": [], "last_pass": None, "fail": {}, "tx_done": {}}

    def _save_state(self) -> None:
        _atomic_write(self.state_path, json.dumps(self._state, ensure_ascii=False, indent=1))

    # --- transcript -------------------------------------------------------------------------------

    def _local(self, ts: datetime) -> datetime:
        return ts.astimezone(self.tz)

    def turn(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /memory/turn: one finished exchange of the conversation."""
        user = str(body.get("user") or "").strip()[:2000]
        reply = str(body.get("reply") or "").strip()[:2000]
        if not user and not reply:
            return {"ok": True, "stored": False}
        now = self.clock.now()
        rec = {"ts": now.isoformat(), "user": user, "reply": reply, "proactive": body.get("proactive") is True}
        p = self.tx_dir / f"{self._local(now).date().isoformat()}.jsonl"
        with self._lock:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return {"ok": True, "stored": True}

    def transcript(self, day: date) -> list[dict[str, Any]]:
        return self._tx(f"{day.isoformat()}.jsonl")

    def _tx(self, name: str) -> list[dict[str, Any]]:
        p = self.tx_dir / name
        out = []
        try:
            for x in p.read_text(encoding="utf-8").splitlines():
                try:
                    out.append(json.loads(x))
                except ValueError:
                    continue
        except OSError:
            pass
        return out

    def _turns_since(self, upto: str | None) -> list[dict[str, Any]]:
        """Yesterday's and today's turns after `upto` (the recent conversation, for context and quiet detection)."""
        now = self._local(self.clock.now())
        days = [now.date() - timedelta(days=1), now.date()]
        turns = [t for d in days for t in self.transcript(d)]
        return [t for t in turns if upto is None or t.get("ts", "") > upto]

    # --- which transcript turns the write pass has read (MEMFIX4) ------------------------------------

    def _tx_files(self) -> list[str]:
        try:
            return sorted(p.name for p in self.tx_dir.iterdir() if _TX_NAME.match(p.name) and p.is_file())
        except OSError:
            return []

    def _done(self, name: str, turns: list[dict[str, Any]]) -> int:
        """How many turns of one transcript file were already read. A file without a count (state written before
        MEMFIX4) counts every turn up to the old `pass_upto` watermark as read."""
        n = self._state["tx_done"].get(name)
        if n is None:
            upto = self._state.get("pass_upto")
            n = 0 if not upto else sum(1 for t in turns if str(t.get("ts", "")) <= upto)
        return max(0, min(int(n), len(turns)))

    def _pending_batch(self) -> tuple[str, int, list[dict[str, Any]]] | None:
        """(file, new done count, turns to read): the oldest file with unread turns, at most MAX_PASS_TURNS."""
        for name in self._tx_files():
            turns = self._tx(name)
            start = self._done(name, turns)
            if start < len(turns):
                end = min(len(turns), start + MAX_PASS_TURNS)
                return name, end, turns[start:end]
        return None

    def _pending_count(self) -> int:
        n = 0
        for name in self._tx_files():
            turns = self._tx(name)
            n += len(turns) - self._done(name, turns)
        return n

    def _mark_done(self, name: str, end: int, last_ts: Any) -> None:
        self._state["tx_done"][name] = end
        if last_ts and str(last_ts) > str(self._state.get("pass_upto") or ""):
            self._state["pass_upto"] = last_ts
        keep = set(self._tx_files())       # forget counts of files that no longer exist
        self._state["tx_done"] = {k: v for k, v in self._state["tx_done"].items() if k in keep}

    def _recent_turns(self) -> list[dict[str, Any]]:
        """The last RECAP_TURNS turns with a user line that are at most RECAP_HOURS old."""
        now = self.clock.now()
        out = []
        for t in self._turns_since(None):
            try:
                age = (now - datetime.fromisoformat(str(t.get("ts")))).total_seconds()
            except (TypeError, ValueError):
                continue
            if 0 <= age <= RECAP_HOURS * 3600 and str(t.get("user") or "").strip():
                out.append(t)
        return out[-RECAP_TURNS:]

    def _recap(self) -> str:
        """Recent conversation for a chat whose own history was reset: bounded, newest kept."""
        lines = []
        for t in self._recent_turns():
            lt = self._turn_time(t.get("ts"))
            user = " ".join(str(t.get("user")).split())[:200]
            lines.append(f"- {lt:%H:%M} user: {user} | you: {_slim_reply(t.get('reply', ''), 100)}" if lt else f"- user: {user}")
        while lines and sum(len(x) + 1 for x in lines) > RECAP_CHARS:
            lines.pop(0)
        if not lines:
            return ""
        return "### Recent conversation (earlier today; your chat history may not show it)\n" + "\n".join(lines)

    def _last_turn_at(self) -> datetime | None:
        turns = self._turns_since(None)
        if not turns:
            return None
        try:
            return datetime.fromisoformat(turns[-1]["ts"])
        except (KeyError, ValueError):
            return None

    # --- the per-turn context ----------------------------------------------------------------------

    def context(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /memory/context: the memory block for this turn, and the result of an explicit command."""
        text = str(body.get("text") or "").strip()[:2000]
        turn_id = str(body.get("turn_id") or "")[:80]
        res: dict[str, Any] = {}
        waiting = start = False   # LATFIX: a possible command left to POST /memory/command / the caller must post it
        if text and body.get("proactive") is not True:
            with self._lock:
                res = (self._handled.get(turn_id) if turn_id else None) or {}
            if not res:
                waiting = body.get("defer") is True and self._slow_command(text)
                if waiting:
                    with self._lock:
                        start = not turn_id or turn_id not in self._deferred   # once per turn
                        if turn_id:
                            self._deferred[turn_id] = None
                            while len(self._deferred) > 50:
                                self._deferred.pop(next(iter(self._deferred)))
                else:
                    res = self._run_command(body, text, turn_id)
        recent = " ".join(t.get("user", "") for t in self._turns_since(None)[-RECENT_TURNS:])
        note = res.get("note", "")
        user_turn = bool(text) and body.get("proactive") is not True   # proactive turns: no claim section
        status = DEFERRED_NOTE if waiting else self._status_line(res)
        block = self.block(text + " " + recent, status=status if user_turn else "", note=note)
        recap = self._recap() if text or body.get("proactive") is True else ""
        if recap:
            block = f"{block}\n\n{recap}" if block else recap
        self._log(f"memory: block built ({len(block)} chars)" if block else "memory: block empty")
        return {"text": block, "note": note, "command": res.get("kind"), "deferred": start}

    def _run_command(self, body: dict[str, Any], text: str, turn_id: str) -> dict[str, Any]:
        res = self.handle(text)
        if res.get("kind") == "remember" and len(str(body.get("text") or "").strip()) > len(text):
            res = res | {"partial": True, "note": res.get("note", "") + " The message was too long: only its first 2000 "
                         "characters were read; anything after that was NOT saved. Say so."}  # fmt: skip
        if turn_id and res:
            with self._lock:
                self._handled[turn_id] = res
                while len(self._handled) > 50:
                    self._handled.pop(next(iter(self._handled)))
        return res

    def _slow_command(self, text: str) -> bool:
        """LATFIX: may handle() need an LLM call for this message? A clear recall does not: it stays in the turn."""
        with self._lock:
            at = self._pending
        if at is not None and (self.clock.now() - at).total_seconds() <= PENDING_TTL_S:
            return True
        if not prefilter(text):
            return False
        cmd = match_command(text)
        return not (cmd is not None and cmd.lead and cmd.kind == "recall")

    def run_deferred(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /memory/command (LATFIX): carry out the command a `defer` context call left. The reply is already under
        way, so the result is data ("outcome"), not a note; None = there was no remember / forget."""
        text = str(body.get("text") or "").strip()[:2000]
        res = self._run_command(body, text, str(body.get("turn_id") or "")[:80]) if text else {}
        outcome = None
        if res.get("kind") == "remember":
            if res.get("saved"):
                outcome = "saved_part" if res.get("partial") else "saved"
            else:
                outcome = "known" if res.get("ok") and not res.get("partial") else "not_saved"
        elif res.get("kind") == "forget":
            outcome = "deleted" if res.get("removed") else "nothing_deleted"
        self._log(f"memory: background command: {outcome or 'none'}")
        return {"ok": True, "outcome": outcome}

    @staticmethod
    def _status_line(res: dict[str, Any]) -> str:
        """MEMFIX/3b: the truth about this turn (the last text of the block): what was written, or that nothing was."""
        saved, deleted = res.get("saved") or [], res.get("deleted") or []
        if not saved and not deleted:
            return NO_WRITE_NOTE

        def build(limit: int) -> str:
            def q(x: str) -> str:
                return '"' + (x if len(x) <= limit else x[: limit - 3] + "...") + '"'

            parts = []
            if saved:
                parts.append("Saved this turn: " + "; ".join(q(x) for x in saved))
            if deleted:
                parts.append("Deleted this turn: " + "; ".join(q(x) for x in deleted))
            return " ".join(parts)

        room = STATUS_CHARS - len(WROTE_SUFFIX)
        out = build(MAX_LINE + 20)
        for limit in (120, 60, 30):
            if len(out) <= room:
                break
            out = build(limit)
        if len(out) > room:
            out = out[: room - 4] + " ..."
        return out + WROTE_SUFFIX

    # --- command detection and interpretation (MEMFIX) -------------------------------------------------

    def _take_pending(self) -> bool:
        with self._lock:
            at, self._pending = self._pending, None
        return at is not None and (self.clock.now() - at).total_seconds() <= PENDING_TTL_S

    def _set_pending(self) -> None:
        with self._lock:
            self._pending = self.clock.now()

    def handle(self, text: str) -> dict[str, Any]:
        """Detect (keyword pre-filter anywhere in the message, or a follow-up), interpret, act. {} = not a command."""
        follow_up = self._take_pending()
        if not (prefilter(text) or follow_up):
            return {}
        cmd = match_command(text)
        # fast path: a clear English-style command (keyword leads, no greeting) and recall needs no LLM
        if cmd is not None and cmd.lead and cmd.kind in ("remember", "recall") and not follow_up:
            return self.command(cmd.kind, cmd.arg) | {"kind": cmd.kind}
        interp = self._interpret(text)
        if interp is None:   # LLM unavailable or failed: the regexes decide
            if cmd is None:
                return {}
            self._log("memory: LLM interpretation failed; using the regex fallback")
            res = self.command(cmd.kind, cmd.arg)
            if cmd.kind == "forget" and not res.get("removed"):
                self._set_pending()
            return res | {"kind": cmd.kind}
        return self._act(interp)

    def _numbered(self) -> tuple[str, dict[str, tuple[str, str]]]:
        rows, ids = [], {}
        for f in self.store.files():
            for n, line in enumerate(f.lines, 1):
                key = f"{f.path}#{n}"
                ids[key] = (f.path, line)
                rows.append(f"{key}: {line}")
        return "\n".join(rows)[:6000], ids

    def _interpret(self, text: str) -> _Interp | None:
        """One small LLM call. None = no LLM / call failed / unusable answer (the caller falls back)."""
        if self.llm is None:
            return None
        numbered, ids = self._numbered()
        hist = self._turns_since(None)[-HISTORY_TURNS:]
        convo = "\n".join(f"USER: {t.get('user', '')}\nASSISTANT: {t.get('reply', '')}" for t in hist)
        user = (f"Memory lines:\n{numbered or '(none)'}\n\nPrevious turns:\n{convo or '(none)'}\n\n"
                f"User's last message:\n{text}")  # fmt: skip
        try:
            data = self._ask_json([ChatMessage("system", INTERPRET_PROMPT), ChatMessage("user", user)],
                                  _tokens_for(text), _json)  # fmt: skip
        except Exception as exc:  # noqa: BLE001
            self._log(f"memory: interpretation call failed ({type(exc).__name__})")
            return None
        if not isinstance(data, dict):
            return None
        kind = str(data.get("kind") or "none")
        if kind == "remember":
            raw = data.get("facts") if isinstance(data.get("facts"), list) else [data.get("fact")]
            facts = [strip_greeting(" ".join(str(x or "").split())) for x in raw]
            return _Interp("remember", fact="\n".join(x for x in facts if x))
        if kind == "forget":
            raw = data.get("lines") if isinstance(data.get("lines"), list) else []
            lines = [str(x).strip() for x in raw if str(x).strip() in ids]       # ids must exist
            bad = len(raw) - len(lines)
            if bad:
                self._log(f"memory: {bad} unknown line id(s) from the model ignored")
            return _Interp("forget", lines=lines, ask=data.get("ask") is True and not lines)
        if kind == "recall":
            return _Interp("recall", query=" ".join(str(data.get("query") or "").split())[:80])
        return _Interp("none")

    def _act(self, it: _Interp) -> dict[str, Any]:
        if it.kind == "remember":
            if not it.fact or len(it.fact) < 2:   # MEMFIX4: an explicit request that yielded nothing is said so
                return {"ok": False, "kind": "remember", "note": "## Memory command\nThe user asked you to remember "
                        "something, but nothing could be taken from the message, so NOTHING was saved. Say so honestly in "
                        "one short line and ask them to say it again, more briefly."}  # fmt: skip
            # the model's fact is never trusted: command() checks it for secrets again; never cut to MAX_LINE here
            return self.command("remember", it.fact) | {"kind": "remember"}
        if it.kind == "recall":
            return self.command("recall", it.query) | {"kind": "recall"} if len(it.query) >= 2 else {}
        if it.kind != "forget":
            return {}
        _, ids = self._numbered()
        removed = []
        for key in it.lines:
            path, line = ids.get(key, (None, None))
            if path and self.store.remove_line(path, line):
                removed.append((path, line))
                self._audit("memory_forget", {"file": path, "line": line, "source": "interpreted"}, "ok")
                self._emit("forget", path, line, "interpreted", undoable=True)
        if removed:
            shown = "\n".join(f"- {x}" for _, x in removed[:8])
            return {"ok": True, "kind": "forget", "removed": removed, "deleted": [x for _, x in removed],
                    "note": f"## Memory command\nThe user asked you to forget something. These notes were deleted:\n{shown}\n"
                            "Confirm in one short line and say what you removed."}  # fmt: skip
        self._set_pending()   # nothing matched / nothing said: the next message is the answer
        if it.ask:
            return {"ok": True, "kind": "forget", "removed": [], "note": "## Memory command\nThe user asked you to forget "
                    "something but did not say what. Nothing was deleted. Ask in one short line what to forget."}
        return {"ok": True, "kind": "forget", "removed": [], "note": "## Memory command\nThe user asked you to forget "
                "something, but no stored note matches it. Nothing was deleted. Say so in one short line, and ask what "
                "exactly they meant if it was unclear."}

    def block(self, query: str, status: str = "", note: str = "") -> str:
        """profile + preferences + upcoming plans + index (descriptions) + up to 3 matched files, about BLOCK_CHARS.
        Then the command note (if any) and, LAST, the "### this turn" section (never truncated)."""
        try:
            self.store.ensure()
            self.prune_plans()
            files = self.store.files()
        except (OSError, StoreError):
            return ""
        by = {f.path: f for f in files}
        # Recomputed every turn from the configured zone; sits right after the header so truncation never cuts it.
        parts = [BLOCK_HEADER + "\n" + relative_dates_line(self._today()) + "\n" + RELATIVE_DATES_HINT]
        for core_file in ("profile.md", "preferences.md"):
            f = by.get(core_file)
            if f and f.lines:
                parts.append(f"### {core_file[:-3]}\n" + "\n".join(f"- {x}" for x in f.lines))
        plans = by.get(PLANS)
        if plans and plans.lines:
            parts.append(self._plans_section(plans.lines))
        others = [f for f in files if f.path not in ("profile.md", "preferences.md", PLANS)]
        if others:
            parts.append("### index\n" + "\n".join(f"- {f.path}: {f.description}" for f in others))
        tail = f"### this turn\n{status}" if status else ""   # MEMFIX3b: the most recent text of the block
        cap = BLOCK_CHARS - (len(tail) + 2 if tail else 0)
        fixed = "\n\n".join(parts)
        matched = self.match(query, others)[:MAX_MATCHED]
        room = cap - len(fixed)
        extra = []
        for f in matched:
            room -= 2                      # the "\n\n" before this part
            if room <= 80:
                break
            body = f"### {f.path}\n" + "\n".join(f"- {x}" for x in f.lines)
            if len(body) > room:   # matched files are truncated first
                body = body[: max(0, room - 4)] + " ..."
            extra.append(body)
            room -= len(body)
        out = (fixed + ("\n\n" + "\n\n".join(extra) if extra else ""))[:cap]
        if note:
            out += f"\n\n{note}"
        if tail:
            out += f"\n\n{tail}"
        return out

    def _plans_section(self, lines: list[str]) -> str:
        today = self._today()
        head = f"### upcoming plans (today is {DAYS[today.weekday()]} {today.isoformat()})"
        ordered = sorted(lines, key=lambda x: (_until(x) or date.max, x))
        body: list[str] = []
        size = len(head)
        for x in ordered[:PLAN_LINES]:
            row = f"\n- {_strip_tag(x)}"
            if size + len(row) > PLAN_CHARS:
                break
            body.append(row)
            size += len(row)
        return head + "".join(body)

    # --- plans: expiry (MEMFIX3) ----------------------------------------------------------------------

    def _today(self) -> date:
        return self._local(self.clock.now()).date()

    def _plan_until(self, raw: Any, turn_day: date | None) -> date | None:
        """The `until` of a plan: the given ISO date, else turn date + 7 days. None = already past (reject)."""
        today = self._today()
        try:
            d = date.fromisoformat(str(raw).strip()[:10]) if raw else None
        except ValueError:
            d = None
        if d is None:
            d = (turn_day or today) + timedelta(days=PLAN_DEFAULT_DAYS)
        return None if d < today else d

    def prune_plans(self) -> list[str]:
        """Remove plans.md lines whose `until` is before today (local). Lines without a parsable `until` stay."""
        f = self.store.read(PLANS)
        if f is None or not f.lines:
            return []
        today = self._today()
        removed = []
        for x in list(f.lines):
            u = _until(x)
            if u is not None and u < today and self.store.remove_line(PLANS, x):
                removed.append(x)
                self._audit("memory_expire", {"file": PLANS, "line": x}, "ok")
                self._emit("expire", PLANS, x, "expiry", undoable=False)
        return removed

    @staticmethod
    def match(query: str, files: list[Any]) -> list[Any]:
        """Files whose name or an alias occurs in the query (longest / most hits first)."""
        q = " ".join(query.lower().split())
        scored = []
        for f in files:
            names = [f.name.lower()] + [a.lower() for a in f.aliases]
            hits = [n for n in names if len(n) >= 2 and n in q]
            if hits:
                scored.append((len(hits), max(len(n) for n in hits), f))
        scored.sort(key=lambda x: (-x[0], -x[1], x[2].path))
        return [f for _, _, f in scored]

    # --- explicit commands -------------------------------------------------------------------------

    def command(self, kind: str, arg: str) -> dict[str, Any]:
        self.store.ensure()
        if kind == "remember":
            return self._remember(arg)
        if kind == "forget":
            removed = self.store.forget(arg)
            for f, x in removed:
                self._audit("memory_forget", {"file": f, "line": x, "phrase": arg[:80]}, "ok")
                self._emit("forget", f, x, "command", undoable=True)
            if not removed:
                return {"ok": True, "removed": [], "note": "## Memory command\nThe user asked you to forget "
                        f"\"{arg[:80]}\". Nothing stored matched. Say so in one short line."}
            lines = "\n".join(f"- {x}" for _, x in removed[:8])
            return {"ok": True, "removed": removed, "deleted": [x for _, x in removed], "note": "## Memory command\nThe user asked you to forget "
                    f"\"{arg[:80]}\". These notes were deleted:\n{lines}\nConfirm in one short line and say what you removed."}
        # Recall never restricts the answer to literal hits: the full memory block is in the prompt every turn
        # and the model decides what is relevant (dates like "tomorrow" never literally match a stored line).
        hits = self.store.search(arg)
        head = ("## Memory command\nThe user asked what you remember about "
                f"\"{arg[:80]}\". Answer from your whole memory above (including plans and dates such as "
                "tomorrow or this week), in your own words, briefly. Say you have nothing recorded only if your "
                "memory really has nothing about it.")
        if not hits:
            return {"ok": True, "hits": [], "note": head}
        lines = "\n".join(f"- ({f}) {x}" for f, x in hits[:10])
        return {"ok": True, "hits": hits, "note": head + f"\nPossibly relevant notes (hints only, not the full list):\n{lines}"}

    def _remember(self, arg: str) -> dict[str, Any]:
        """An explicit "remember": one note, or (MEMFIX4) several for a long request. The note for this turn says
        exactly what was saved and, honestly, what was not."""
        refused = {"ok": False, "note": "## Memory command\nThe user asked you to remember something that looks like "
                   "a password, card number, API key or similar secret. It was NOT stored (never stored, by design). "
                   "Say so in one short line."}  # fmt: skip
        if is_secret(arg):   # checked before the text goes to any model
            self._audit("memory_write", {"source": "stated", "refused": "secret"}, "refused")
            return refused
        notes = self._normalize_fact(arg)
        if notes is None:   # no LLM / failed / unusable: the raw text (split when long), routed by rules
            idx = self.store.index()
            notes = [(route(p, idx), p, None) for p in _split_long(arg)]
            raw = True
        else:
            raw = False
        left_out = notes[MAX_FACTS:]
        saved: list[str] = []
        saved_at: list[tuple[str, str]] = []
        dup: list[tuple[str, str]] = []
        failed: list[str] = []
        secret = 0
        for rel, text, until in notes[:MAX_FACTS]:
            if is_secret(text):
                secret += 1
                self._audit("memory_write", {"source": "stated", "refused": "secret"}, "refused")
                continue
            line = _tagged("stated", text, until) if not raw else f"[stated] {text}"
            try:
                added = self._write_or_compact(rel, lambda rel=rel, line=line: self.store.add_line(rel, line))
            except StoreError as exc:
                self._audit("memory_write", {"file": rel, "line": line, "error": str(exc)[:120], "source": "stated"}, "failed")
                failed.append(text)
                continue
            self._audit("memory_write", {"file": rel, "line": line, "source": "stated"}, "ok" if added else "duplicate")
            if added:
                self._emit("write", rel, line, "stated", undoable=True)
                saved.append(line)
                saved_at.append((rel, line))
            else:
                dup.append((rel, text))
        if secret and not saved and not dup and not failed:
            return refused
        not_saved = failed + [t for _, t, _ in left_out]
        first = notes[0][0] if notes else "profile.md"
        head = "## Memory command\nThe user asked you to remember something. "
        if not saved and not dup:
            why = "the memory file is full" if failed else "it could not be stored"
            return {"ok": False, "file": first, "saved": [], "note": head + f"It was NOT saved ({why}). Do not say you "
                    "noted it: say honestly in one short line that it could not be saved."}  # fmt: skip
        parts = []
        by_file: dict[str, list[str]] = {}
        for rel, x in saved_at:
            by_file.setdefault(rel, []).append(f"\"{_strip_tag(x)}\"")
        for rel, xs in by_file.items():
            parts.append(f"Saved to {rel}: {'; '.join(xs)}.")
        if dup:
            parts.append("It was already stored in " + ", ".join(sorted({r for r, _ in dup})) + ".")
        msg = head + " ".join(parts)
        if not_saved or secret:
            shown = "; ".join(f"\"{t[:60]}\"" for t in not_saved[:4])
            msg += (f" Part of it was NOT saved ({len(not_saved) + secret} part(s){': ' + shown if shown else ''}"
                    f"{'; secrets are never stored' if secret else ''}). Confirm what was saved and say honestly, in one "
                    "short line, which part was not.")  # fmt: skip
        else:
            msg += " Confirm in one short line that you will remember it."
        return {"ok": True, "file": first, "saved": saved, "partial": bool(not_saved or secret), "note": msg}

    def _normalize_fact(self, arg: str) -> list[tuple[str, str, date | None]] | None:
        """MEMFIX3: one small LLM call -> [(file, English third-person line, until or None)], several notes for a long
        request (MEMFIX4). None = use the fallback."""
        if self.llm is None:
            self._log_norm("no LLM")
            return None
        today = self._today()
        user = f"Today: {DAYS[today.weekday()]} {today.isoformat()} ({_tz_name(self.tz)})\n\nThe user's words:\n{arg}"
        recent = self._recent_turns()[-(HISTORY_TURNS + 2):]
        if recent:
            user += "\n\nRecent conversation (context only):\n" + "\n".join(f"USER: {str(t.get('user'))[:300]}" for t in recent)
        try:
            data = self._ask_json([ChatMessage("system", NORMALIZE_PROMPT), ChatMessage("user", user)],
                                  _tokens_for(arg), _strict_json)  # fmt: skip
        except Exception as exc:  # noqa: BLE001
            self._log_norm(f"call failed ({type(exc).__name__})")
            return None
        items = data.get("notes") if isinstance(data, dict) and isinstance(data.get("notes"), list) else [data]
        out: list[tuple[str, str, date | None]] = []
        why = "unusable answer"
        for d in items:
            if not isinstance(d, dict):
                continue
            rel = str(d.get("file") or "").strip()
            text = _strip_tag(" ".join(str(d.get("line") or "").split()))
            if not WRITABLE.match(rel) or ".." in rel or len(text) < 2 or len(text) > MAX_LINE:
                continue
            until = None
            if rel == PLANS:
                until = self._plan_until(d.get("until"), None)
                if until is None:
                    why = "plan already past"
                    continue
            out.append((rel, text, until))
        if not out or len(out) < len(items):   # one bad note: the raw text instead, so nothing is lost
            self._log_norm(why)
            return None
        return out

    def _ask_json(self, msgs: list[ChatMessage], max_tokens: int, parse: Callable[[str], Any]) -> Any:
        """CORE83MEMFIX: one small JSON call. A thinking model can spend a small budget before it writes the
        answer (finish_reason "length", a cut-off object). Then ask once more with a larger budget instead of
        falling back (a fallback stores "tomorrow" as a permanent profile line). Raises like llm.complete / parse."""
        resp = self.llm.complete(msgs, json_mode=True, max_tokens=max_tokens, temperature=0.0)
        why = "cut off" if getattr(resp, "finish_reason", None) == "length" else ""
        if not why:
            try:
                return parse(resp.text)
            except ValueError:
                why = "unreadable"
        self._log(f"memory: small call answer {why} (finish_reason={getattr(resp, 'finish_reason', None)}, "
                  f"len={len(resp.text or '')}); retrying with {RETRY_TOKENS} tokens")  # fmt: skip
        resp = self.llm.complete(msgs, json_mode=True, max_tokens=max(RETRY_TOKENS, max_tokens), temperature=0.0)
        return parse(resp.text)

    def _log_norm(self, why: str) -> None:
        if not self._norm_logged:
            self._norm_logged = True
            self._log(f"memory: remember normalization unavailable ({why}); storing the raw text")

    # --- automatic write pass ----------------------------------------------------------------------

    def validate_change(self, ch: Any, turn_day: date | None = None) -> tuple[str, dict[str, Any]] | None:
        """("add" | "update", cleaned change with the stored [auto] line) or None when the change is not allowed."""
        if not isinstance(ch, dict):
            return None
        rel = str(ch.get("file") or "").strip()
        if not WRITABLE.match(rel) or ".." in rel or rel.startswith("/"):
            return None
        until = None
        if rel == PLANS:
            until = self._plan_until(ch.get("until"), turn_day)
            if until is None:
                return None
        if "line" in ch:
            line = _strip_tag(" ".join(str(ch.get("line") or "").split()))
            if not line or len(line) > MAX_LINE or is_secret(line) or is_sensitive_topic(line):
                return None
            aliases = ch.get("aliases") if isinstance(ch.get("aliases"), list) else []
            return "add", {"file": rel, "line": _tagged("auto", line, until), "description": str(ch.get("description") or "")[:120],
                           "aliases": [str(a)[:40] for a in aliases[:8]]}  # fmt: skip
        if "old" in ch and "new" in ch:
            old, new = _strip_tag(" ".join(str(ch["old"]).split())), _strip_tag(" ".join(str(ch["new"]).split()))
            if not old or not new or len(new) > MAX_LINE or is_secret(new) or is_sensitive_topic(new):
                return None
            return "update", {"file": rel, "old": old, "new": _tagged("auto", new, until)}
        return None

    def apply_changes(self, changes: list[Any], turn_day: date | None = None) -> list[dict[str, Any]]:
        applied = []
        for ch in changes[:MAX_PASS_CHANGES]:
            v = self.validate_change(ch, turn_day)
            if v is None:
                self._audit("memory_write", {"change": str(ch)[:200], "source": "auto"}, "rejected")
                continue
            kind, c = v
            try:
                if kind == "add":
                    ok = self._write_or_compact(c["file"], lambda c=c: self.store.add_line(
                        c["file"], c["line"], description=c["description"], aliases=c["aliases"]))  # fmt: skip
                    self._audit("memory_write", {"file": c["file"], "line": c["line"], "source": "auto"},
                                "ok" if ok else "duplicate")  # fmt: skip
                    if ok:
                        self._emit("write", c["file"], c["line"], "auto", undoable=True)
                else:
                    old_full = self._full_line(c["file"], c["old"])
                    ok = self._write_or_compact(c["file"], lambda c=c: self.store.update_line(c["file"], c["old"], c["new"]))
                    self._audit("memory_update", {"file": c["file"], "old": c["old"], "new": c["new"], "source": "auto"},
                                "ok" if ok else "no match")  # fmt: skip
                    if ok:
                        self._emit("update", c["file"], c["new"], "auto", undoable=True, old_full=old_full)
            except StoreError as exc:
                ok = False
                self._audit("memory_write", {"file": c["file"], "error": str(exc)[:120], "source": "auto"}, "failed")
            if ok:
                applied.append({"kind": kind, **c, "source": "auto"})
        return applied

    def _turn_time(self, ts: Any) -> datetime | None:
        try:
            return self._local(datetime.fromisoformat(str(ts)))
        except (TypeError, ValueError):
            return None

    def write_pass(self) -> list[dict[str, Any]]:
        """MEMFIX4: one bounded batch (the oldest unread turns of one transcript file, any day). Turns with nothing
        worth recording are marked read without an LLM call."""
        pending = self._pending_batch()
        if pending is None or self.llm is None:
            return []
        name, end, batch_turns = pending
        turns = [t for t in batch_turns if not t.get("proactive") or t.get("user")]
        if not any(worth_recording(str(t.get("user") or "")) for t in turns):
            self._mark_done(name, end, batch_turns[-1].get("ts"))
            self._save_state()
            self._log(f"memory: {len(batch_turns)} turns of {name} skipped (nothing worth recording)")
            return []

        def stamp(t: dict[str, Any]) -> str:
            lt = self._turn_time(t.get("ts"))
            return f"[{DAYS[lt.weekday()][:3]} {lt:%Y-%m-%d %H:%M}] " if lt else ""

        convo = "\n".join(f"{stamp(t)}USER: {str(t.get('user', ''))[:400]}\nCOMPANION: {_slim_reply(t.get('reply', ''))}"
                          for t in turns)[-PASS_TRANSCRIPT_CHARS:]  # fmt: skip
        existing = "\n".join(f"[{f.path}] {x}" for f in self.store.files() for x in f.lines)[:4000]
        today = self._today()
        head = f"Today: {DAYS[today.weekday()]} {today.isoformat()} ({_tz_name(self.tz)})"
        msgs = [ChatMessage("system", WRITE_PASS_PROMPT),
                ChatMessage("user", f"{head}\n\nExisting memory:\n{existing or '(empty)'}\n\nConversation:\n{convo}")]
        last_ts = batch_turns[-1].get("ts")
        batch = f"{name}#{end - len(batch_turns)}"   # keyed by the batch START: `end` grows as new turns arrive
        last_at = self._turn_time(turns[-1].get("ts"))
        turn_day = last_at.date() if last_at else today
        resp: Any = None
        try:
            try:
                resp = self.llm.complete(msgs, json_mode=True, max_tokens=2000, temperature=0.0)
            except ValueError as exc:   # the provider body was not even JSON (json_mode / gateway quirk): ask without it
                self._log(f"memory: write pass call undecodable ({type(exc).__name__}); retrying without json_mode")
                resp = self.llm.complete(msgs, json_mode=False, max_tokens=2000, temperature=0.0)
            data = _json(resp.text)
        except Exception as exc:  # noqa: BLE001 - network / provider: back off, try again later
            self._log(f"memory: write pass failed ({self._fail_detail(exc, resp)})")
            # an unreadable or empty answer repeats for the same batch; a network error says nothing about the batch
            bad = isinstance(exc, ValueError) or (isinstance(exc, LLMError) and ("empty" in str(exc) or "no choices" in str(exc)))
            self._note_failure(batch, len(turns), parse=bad, mark=(name, end, last_ts))
            return []
        changes = data.get("changes") if isinstance(data, dict) else data if isinstance(data, list) else []
        applied = self.apply_changes(changes if isinstance(changes, list) else [], turn_day)
        self._fail = {"n": 0, "next": None, "batch": None}
        self._state["fail"] = {}
        self._mark_done(name, end, last_ts)
        self._state["last_pass"] = self.clock.now().isoformat()
        self._save_state()
        self._log(f"memory: write pass over {len(turns)} turns of {name} -> {len(applied)} changes")
        return applied

    def _fail_detail(self, exc: BaseException, resp: Any) -> str:
        text = getattr(resp, "text", None)
        d = f"{type(exc).__name__}, finish_reason={getattr(resp, 'finish_reason', None)}"
        if isinstance(exc, (ValueError, LLMError)):   # parse errors carry no secrets; provider / network ones might
            d += f", msg={str(exc)[:100]!r}"
        if isinstance(text, str):
            d += f", len={len(text)}, head={text[:120]!r}, tail={text[-120:]!r}"
        return d

    def _note_failure(self, batch: Any, n_turns: int, *, parse: bool, mark: tuple[str, int, Any] | None = None) -> None:
        f = self._fail
        if f["batch"] != batch:
            f["n"] = 0
        f["batch"] = batch
        f["n"] += 1
        self._state["fail"] = {"batch": batch, "n": f["n"]}
        if parse and f["n"] >= 3:
            if mark is not None:
                self._mark_done(*mark)
            self._state["fail"] = {}
            self._save_state()
            self._log(f"memory: skipped batch {batch} ({n_turns} turns, unusable model answer after 3 tries)")
            self._fail = {"n": 0, "next": None, "batch": None}
            return
        f["next"] = self.clock.now() + timedelta(seconds=BACKOFF_S[min(f["n"], len(BACKOFF_S)) - 1])
        self._save_state()

    def _retry_in_s(self) -> int:
        nxt = self._fail["next"]
        return 0 if nxt is None else max(0, int((nxt - self.clock.now()).total_seconds()))

    # --- compaction (MEMFIX4) -------------------------------------------------------------------------

    def _write_or_compact(self, rel: str, fn: Callable[[], bool]) -> bool:
        """Run one store write; when the file is full, compact it and try once more (StoreFull if still full)."""
        try:
            return fn()
        except StoreFull:
            self.compact(rel, full=True)
            return fn()

    def compact_due(self) -> list[str]:
        """Writable files above the near-cap mark that have grown since the last compaction attempt."""
        out = []
        for f in self.store.files():
            size = self.store.size(f.path)
            if self.store.near_cap(f.path) and size > self._compact_tried.get(f.path, 0):
                out.append(f.path)
        return out

    def compact(self, rel: str, *, full: bool = False) -> bool:
        """LLM-compact one file (merge duplicates, drop stale [auto] lines). Every [stated] line that is not expired
        survives: a model answer that loses one gets the original line back. Without a usable model only duplicates
        and expired lines go, and old [auto] lines only when the file is actually full. Audited as memory_compact."""
        f = self.store.read(rel)
        if f is None or not f.lines or not WRITABLE.match(rel):
            return False
        before = list(f.lines)
        size0 = self.store.size(rel)
        today = self._today()
        target = int(self.store.max_bytes * COMPACT_TARGET)
        live = [x for x in before if not ((u := _until(x)) and u < today)]
        expired = [x for x in before if x not in live]
        lines, method = self._compact_llm(rel, before, today, target), "llm"
        if lines is None:
            lines, method = _dedupe(live), "rules"
        dropped_auto: list[str] = []
        if full:
            budget: int | None = target                              # a write is waiting: make real room
        elif method == "llm":
            budget = int(self.store.max_bytes * NEAR_CAP)            # below the near-cap mark again
        else:
            budget = None                  # near the cap, model unavailable: nothing beyond duplicates / expired
        if budget is not None:
            lines, dropped_auto = self._fit(rel, f, lines, budget)
        if lines == before:
            self._compact_tried[rel] = size0
            self._audit("memory_compact", {"file": rel, "method": method, "bytes": size0}, "unchanged")
            return False
        params = {"file": rel, "method": method, "before_bytes": size0, "before": before, "after": lines,
                  "expired": expired, "dropped_auto": dropped_auto}  # fmt: skip
        try:
            self.store.replace_lines(rel, lines)
        except (OSError, StoreError) as exc:
            self._compact_tried[rel] = size0
            self._audit("memory_compact", params | {"error": str(exc)[:120]}, "failed")
            self._log(f"memory: compacting {rel} failed ({str(exc)[:80]})")
            return False
        size1 = self.store.size(rel)
        self._compact_tried[rel] = size1 if size1 > self.store.max_bytes * NEAR_CAP else 0
        self._audit("memory_compact", params | {"after_bytes": size1}, "ok")
        self._log(f"memory: compacted {rel} ({method}): {len(before)} -> {len(lines)} lines, {size0} -> {size1} bytes")
        return True

    def _compact_llm(self, rel: str, before: list[str], today: date, target: int) -> list[str] | None:
        """The model's merged lines, validated; None = no model / failed / unusable."""
        if self.llm is None:
            return None
        numbered = "\n".join(f"{i}: {x}" for i, x in enumerate(before, 1))
        user = f"Today: {DAYS[today.weekday()]} {today.isoformat()}\nFile: {rel}\n\nLines:\n{numbered}"
        resp: Any = None
        try:
            resp = self.llm.complete([ChatMessage("system", COMPACT_PROMPT % target), ChatMessage("user", user)],
                                     json_mode=True, max_tokens=2000, temperature=0.0)  # fmt: skip
            data = _json(resp.text)
        except Exception as exc:  # noqa: BLE001
            self._log(f"memory: compaction call failed ({self._fail_detail(exc, resp)}); rules only")
            return None
        items = data.get("lines") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return None
        stated = {i for i, x in enumerate(before, 1) if _tag_of(x) == "stated" and not ((u := _until(x)) and u < today)}
        out: list[str] = []
        covered: set[int] = set()
        for it in items:
            if not isinstance(it, dict):
                continue
            text = _strip_tag(" ".join(str(it.get("text") or "").split()))
            src = [int(n) for n in (it.get("from") or []) if isinstance(n, int | str) and str(n).isdigit()
                   and 1 <= int(n) <= len(before)]  # fmt: skip
            if not text or len(text) > MAX_LINE or is_secret(text) or not src:
                continue
            kept = [n for n in src if n in stated]
            if kept:   # a [stated] source: its original line survives byte-for-byte, the model's wording is dropped
                for n in kept:
                    if not any(_same(before[n - 1], x) for x in out):
                        out.append(before[n - 1])
                covered.update(src)
                continue
            until = None
            if rel == PLANS:
                srcs = [u for n in src if (u := _until(before[n - 1]))]
                until = self._plan_until(it.get("until") or (max(srcs).isoformat() if srcs else None), None)
                if until is None:
                    continue
            tag = "stated" if any(n in stated for n in src) else "auto"
            line = _tagged(tag, text, until)
            if not any(_same(line, x) for x in out):
                out.append(line)
            covered.update(src)
        if not out:
            return None
        for n in sorted(stated - covered):   # a [stated] fact the model left out comes back verbatim
            if not any(_same(before[n - 1], x) for x in out):
                out.append(before[n - 1])
        return out

    def _fit(self, rel: str, f: Any, lines: list[str], budget: int) -> tuple[list[str], list[str]]:
        """Drop the oldest [auto] lines until the file renders within `budget` bytes. [stated] lines always stay."""

        def size(xs: list[str]) -> int:
            return len(MemoryFile(rel, f.description, f.aliases, xs).render().encode("utf-8"))

        lines, dropped = list(lines), []
        while size(lines) > budget:
            i = next((k for k, x in enumerate(lines) if _tag_of(x) != "stated"), None)
            if i is None:
                break
            dropped.append(lines.pop(i))
        return lines, dropped

    # --- daily summary ----------------------------------------------------------------------------

    def day_counts(self, day: date) -> dict[str, Any]:
        """Study sessions, locks and calls of one local day, from the audit log."""
        c = {"study_sessions": 0, "study_minutes": 0, "locks": 0, "sleep_locks": 0, "calls_answered": 0, "calls_missed": 0}
        open_since: datetime | None = None
        for e in self.audit.read():
            try:
                ts = self._local(datetime.fromisoformat(e["ts"]))
            except (KeyError, ValueError, TypeError):
                continue
            if ts.date() != day:
                continue
            t, p, st = e.get("type"), e.get("params") or {}, e.get("status")
            if t == "study" and isinstance(p, dict) and p.get("op") == "enter" and p.get("mode") == "study":
                c["study_sessions"] += 1
                open_since = ts
            elif t == "study" and isinstance(p, dict) and p.get("op") == "exit" and open_since is not None:
                c["study_minutes"] += int((ts - open_since).total_seconds() // 60)
                open_since = None
            elif t == "lock_started":
                c["locks"] += 1
            elif t == "sleep_lock_started":
                c["sleep_locks"] += 1
            elif t in ("lock_call", "night_call") and st == "answered":
                c["calls_answered"] += 1
            elif t in ("lock_call", "night_call") and st == "missed":
                c["calls_missed"] += 1
        return c

    def daily_summary(self, day: date) -> list[str]:
        c = self.day_counts(day)
        lines = []
        if c["study_sessions"]:
            mins = f", about {c['study_minutes']} min" if c["study_minutes"] else ""
            lines.append(f"Study mode: {c['study_sessions']} session(s){mins}.")
        if c["locks"]:
            lines.append(f"Study locks started: {c['locks']}.")
        if c["sleep_locks"]:
            lines.append("The nightly sleep lock ran.")
        if c["calls_answered"] or c["calls_missed"]:
            lines.append(f"Calls from the companion: {c['calls_answered']} answered, {c['calls_missed']} missed.")
        turns = [t for t in self.transcript(day) if t.get("user")]
        if turns and self.llm is not None:
            convo = "\n".join(f"USER: {t['user']}\nCOMPANION: {t.get('reply', '')}" for t in turns)[-PASS_TRANSCRIPT_CHARS:]
            resp: Any = None
            try:
                resp = self.llm.complete([ChatMessage("system", SUMMARY_PROMPT),
                                          ChatMessage("user", f"Counts: {json.dumps(c)}\n\nConversation:\n{convo}")],
                                         json_mode=True, max_tokens=400, temperature=0.0)  # fmt: skip
                data = _json(resp.text)
                for x in (data.get("lines") if isinstance(data, dict) else []) or []:
                    x = " ".join(str(x).split())
                    if x and len(x) <= MAX_LINE and not is_secret(x) and not is_sensitive_topic(x):
                        lines.append(x)
            except Exception as exc:  # noqa: BLE001
                self._log(f"memory: daily summary LLM failed ({self._fail_detail(exc, resp)}); counts only")
        lines = lines[:8]
        if lines:
            rel = f"days/{day.isoformat()}.md"
            assert DAY_FILE.match(rel)
            self.store.write_file(rel, f"Summary of {day.isoformat()}", lines, allow_days=True)
            self._audit("memory_write", {"file": rel, "lines": len(lines), "source": "daily"}, "ok")
        return lines

    # --- the background loop -------------------------------------------------------------------------

    def tick(self) -> str | None:
        """One check: expired plans out (always, cheap); then daily summary (once a day, after summary_hour, when
        quiet), then the write pass."""
        try:
            self.prune_plans()
        except (OSError, StoreError) as exc:
            self._log(f"memory: plan expiry failed ({type(exc).__name__})")
        now = self.clock.now()
        last = self._last_turn_at()
        quiet = last is None or (now - last).total_seconds() >= self.quiet_s
        if not quiet:
            return None
        local = self._local(now)
        yesterday = (local.date() - timedelta(days=1)).isoformat()
        if local.hour >= self.summary_hour and yesterday not in self._state["summarized"]:
            self.daily_summary(local.date() - timedelta(days=1))
            self._state["summarized"] = (self._state["summarized"] + [yesterday])[-14:]
            self._save_state()
            return "summary"
        due = self.compact_due()             # MEMFIX4: one near-cap file per quiet tick
        if due:
            self.compact(due[0])
            self._compact_tried.setdefault(due[0], self.store.size(due[0]))
            return "compact"
        if self._pending_batch() is not None:
            nxt = self._fail["next"]
            if nxt is not None and now < nxt:
                return None
            self.write_pass()
            return "pass"
        return None

    def start(self, interval_s: float = 30.0) -> threading.Thread:
        def loop() -> None:
            import time

            while True:
                time.sleep(max(5.0, min(interval_s, self.quiet_s / 4)))
                if self._busy:
                    continue
                self._busy = True
                try:
                    self.tick()
                except Exception as exc:  # noqa: BLE001 - the memory loop must never take the core down
                    self._log(f"memory: background error {type(exc).__name__}: {exc}")
                finally:
                    self._busy = False

        t = threading.Thread(target=loop, name="amadeus-memory", daemon=True)
        t.start()
        return t

    def status(self) -> dict[str, Any]:
        return {"files": len(self.store.files(include_days=True)), "turns_pending": self._pending_count(),
                "last_pass": self._state.get("last_pass"), "summarized": self._state["summarized"][-3:], "quiet_s": self.quiet_s,
                "failures": self._fail["n"], "retry_in_s": self._retry_in_s()}

    def _audit(self, kind: str, params: dict[str, Any], status: str) -> None:
        try:
            self.audit.record(ts=self.clock.now(), source="memory", type=kind, params=params, status=status)
        except OSError:
            pass

    # --- events and undo (MEMFIX3b) -------------------------------------------------------------------

    def _full_line(self, rel: str, text: str) -> str:
        """The stored line (with tags) whose text matches `text`; `text` itself when none does."""
        key = " ".join(_strip_tag(text).split()).casefold()
        try:
            f = self.store.read(rel)
        except (OSError, StoreError):
            f = None
        for x in (f.lines if f else []):
            if " ".join(_strip_tag(x).split()).casefold() == key:
                return x
        return text

    def _emit(self, op: str, rel: str, line: str, source: str, *, undoable: bool, old_full: str | None = None,
              extra: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
        """Journal an undoable change and publish `event: memory`. Never raises."""
        u = _until(line)
        ev: dict[str, Any] = {
            "id": secrets.token_hex(6), "op": op, "file": rel, "text": _strip_tag(line),
            "tag": "auto" if line.lstrip().startswith("[auto]") else "stated", "source": source,
            "ts": self.clock.now().isoformat(), "undoable": undoable, "until": u.isoformat() if u else None,
        }  # fmt: skip
        if op == "update":
            ev["old"] = _strip_tag(old_full or "")
        if extra:
            ev.update(extra)
        if undoable:
            entry: dict[str, Any] = {"op": op, "file": rel, "undone": False}
            if op == "update":
                entry |= {"old_full": old_full or "", "new_full": line}
            else:
                entry["line"] = line
            with self._lock:
                self._journal[ev["id"]] = entry
                while len(self._journal) > JOURNAL_SIZE:
                    self._journal.pop(next(iter(self._journal)))
        pub = self._publish
        if pub is not None:
            try:
                n = pub("memory", ev)
                if op != "expire":  # CORE83MEMFIX: the log says whether any page (the toast) got it
                    self._log(f"memory: event {op} sent to {n if isinstance(n, int) else '?'} SSE client(s)")
            except Exception as exc:  # noqa: BLE001 - a broken event channel must never break a write
                if not self._pub_logged:
                    self._pub_logged = True
                    self._log(f"memory: publishing an event failed ({type(exc).__name__})")
        return ev

    def undo(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /memory/undo {"id"}: revert one journalled write / update / forget, once. Never raises."""
        eid = str((body or {}).get("id") or "")[:40] if isinstance(body, dict) else ""
        with self._lock:
            e = self._journal.get(eid)
            if e is None or e["undone"]:
                return {"ok": False, "error": "unknown or already undone"}
            e["undone"] = True
        op, rel = e["op"], e["file"]
        restored = e["old_full"] if op == "update" else e["line"]
        try:
            if op == "write":
                ok = self.store.remove_line(rel, e["line"])
            elif op == "update":
                ok = self.store.update_line(rel, e["new_full"], e["old_full"])
            else:
                ok = self.store.add_line(rel, e["line"])
        except (OSError, StoreError):
            ok = False
        self._audit("memory_undo", {"file": rel, "line": restored, "id": eid}, "ok" if ok else "failed")
        if not ok:
            with self._lock:
                e["undone"] = False   # nothing changed: may be tried again
            return {"ok": False, "error": "undo failed"}
        self._emit("undo", rel, restored, "undo", undoable=False, extra={"reverted": op, "of": eid})
        return {"ok": True, "op": "undo", "reverted": op, "file": rel, "text": _strip_tag(restored)}

    def register(self, hub: Any) -> MemoryFlow:
        hub.on("memory/context", self.context)
        hub.on("memory/command", self.run_deferred)
        hub.on("memory/turn", self.turn)
        hub.on("memory/undo", self.undo)
        hub.on_get("memory/status", self.status)
        self._publish = getattr(hub, "publish", None)
        return self


def _tagged(source: str, text: str, until: date | None) -> str:
    """The one stored format: "[auto] text" / "[stated] [until 2026-12-11] text"."""
    return f"[{source}] [until {until.isoformat()}] {text}" if until else f"[{source}] {text}"


def _until(line: str) -> date | None:
    """The `until` date among a line's leading tags, or None."""
    m = _LEAD_TAGS.match(line)
    u = _UNTIL.search(m.group(0)) if m else None
    try:
        return date.fromisoformat(u.group(1)) if u else None
    except ValueError:
        return None


RETRY_TOKENS = 2000   # CORE83MEMFIX: the second try of a cut-off small JSON call


def _strict_json(text: str) -> Any:
    """The whole answer as JSON (code fences allowed). ValueError when it is not."""
    return json.loads(re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", (text or "").strip()))


def _tokens_for(text: str) -> int:
    """MEMFIX4: room for the answer of a small interpretation call; a long message needs more."""
    return 300 if len(text) <= 300 else min(1500, 300 + len(text))


def _split_long(text: str, limit: int = MAX_LINE) -> list[str]:
    """MEMFIX4: cut a long fact into pieces of at most `limit` characters at line / sentence / word boundaries.
    Nothing is dropped: every character of the input (apart from spacing) ends up in a piece."""
    pieces: list[str] = []
    for para in str(text).split("\n"):     # separate lines stay separate notes
        cur = ""
        for s in (x.strip() for x in re.split(r"(?<=[.!?;\u3002\uff01\uff1f\uff1b])\s*", para)):
            while len(s) > limit:             # one very long sentence: at a space, else a hard cut
                cut = s.rfind(" ", 0, limit + 1)
                cut = cut if cut > limit // 2 else limit
                head, s = s[:cut].strip(), s[cut:].strip()
                if cur:
                    pieces.append(cur)
                    cur = ""
                pieces.append(head)
            if not s:
                continue
            if cur and len(cur) + 1 + len(s) > limit:
                pieces.append(cur)
                cur = s
            else:
                cur = f"{cur} {s}".strip()
        if cur:
            pieces.append(cur)
    return pieces


def _tag_of(line: str) -> str:
    """"stated" when a line's leading tags include [stated], else "auto"."""
    m = _LEAD_TAGS.match(line.strip())
    return "stated" if m and "[stated]" in m.group(0) else "auto"


def _dedupe(lines: list[str]) -> list[str]:
    """MEMFIX4: one line per fact (same text without tags); a [stated] copy wins over an [auto] one, order kept."""
    out: list[str] = []
    for x in lines:
        k = next((i for i, y in enumerate(out) if _same(x, y)), None)
        if k is None:
            out.append(x)
        elif _tag_of(x) == "stated" and _tag_of(out[k]) != "stated":
            out[k] = x
    return out


def _tz_name(tz: ZoneInfo) -> str:
    return getattr(tz, "key", None) or str(tz)


def _slim_reply(reply: Any, limit: int = 150) -> str:
    t = re.sub(r"<formula>.*?</formula>", " ", str(reply or ""), flags=re.S)
    t = t.split("||EN||", 1)[0]
    return " ".join(t.split())[:limit]


def _json(text: str) -> Any:
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t).strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    dec = json.JSONDecoder()
    for i, ch in enumerate(t):
        if ch not in "{[":
            continue
        try:
            obj, _ = dec.raw_decode(t, i)
        except ValueError:
            continue
        if (isinstance(obj, list) and all(isinstance(x, dict) for x in obj)) or (isinstance(obj, dict) and ("changes" in obj or "lines" in obj)):
            return obj
    for key in ("changes", "lines"):  # truncated output: keep the complete elements
        m = re.search(r'"%s"\s*:\s*\[' % key, t)
        if not m:
            continue
        items: list[Any] = []
        pos = m.end()
        while True:
            while pos < len(t) and t[pos] in " \t\r\n,":
                pos += 1
            try:
                obj, pos = dec.raw_decode(t, pos)
            except ValueError:
                break
            items.append(obj)
        return {key: items}
    raise ValueError("no JSON found in model output")


def memory_dir(cfg: Any) -> Path:
    return cfg.resolve(cfg.paths.data_dir) / "memory"
