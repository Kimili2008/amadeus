"""Hub routes for the core dialogue loop (spec v0.8.2 C.3 step 1 and 7, C.4 confirm card).

Routes (registered on the stdlib hub, `core/hub.py`):

    POST /turn              {"text", "beat"?}  (beat: the lesson step on the page, teaching.lesson_step) start a turn; replies at once with {"turn_id"} (events follow on SSE).
                            A short confirm / cancel word while a confirm card is open answers the card
                            instead ({"confirm_answered": true}, no LLM call).
    POST /chat              {"text", "timeout_s"?}  the same, but waits for the finished reply (202 if still running).
    POST /dialogue/confirm  {"id", "decision": "approve" | "deny" | "timeout"} (card tap / card timer) or
                            {"text"} (verbal confirm keyword).
    POST /dialogue/plugin   {"id"}  switch plugin (validated now, applied at the next idle moment).
    GET  /dialogue/status   engine, active plugin, pending confirm, running turn.
    GET  /dialogue/plugins  installed plugins and whether each one is valid.
    GET  /api/teaching-model   the teaching model, its effort, and the ones to choose from.
    POST /api/teaching-model   {"model"?, "effort"?}  used from the next turn, and after a restart.
    /api/curricula, /api/curriculum/...  topic lists (core/curriculum/service.py).

SSE events (hub.publish): reply.delta, reply.done, emotion, tool.pending, tool.resolved, tool.done.

"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from core.clock import Clock
from core.curriculum import submission, tasks
from core.curriculum.claude_search import claude_search
from core.curriculum.enrich import Searcher
from core.curriculum.service import OFF_NOW, CurriculumService
from core.dialogue.teaching import lesson_line, lesson_step, teaching_clients
from core.dialogue.widget import WidgetMaker
from core.teaching import math_solver, py_tracer
from core.llm.providers import local_cli
from core.llm.providers.local_worker import head_text, topic_key
from core.voice_bridge import formula_from_reply

ROUTES_POST = ("turn", "chat", "dialogue/confirm", "dialogue/plugin")
ROUTES_GET = ("dialogue/status", "dialogue/plugins")
EVENTS = ("reply.delta", "reply.speech", "reply.done", "emotion", "tool.pending", "tool.resolved", "tool.done")
MAX_TEXT = 4000
CHAT_WAIT_S = 60.0
CALL_REASONS = ("lock_end", "sleep_soon", "night_1", "night_2", "idle", "briefing")  # call_turn.REASONS
PROACTIVE_PROMPT = "(Proactive turn: the user has not spoken. Say one short opening line.)"
# LANG2: the first turn of the answered daily briefing call. Its note (context.lock_context) says what to say; with
# PROACTIVE_PROMPT ("one short opening line") and an older topic in the history the model ignored it.
BRIEFING_PROMPT = ("(Proactive turn: the user has just answered your daily briefing call and has not spoken yet. "
                   "Give the briefing the call note in context.lock_context describes, in the length it asks for; "
                   "the earlier conversation does not change it.)")
# AMA-60 LOCAL-TOOLS: the Decider (a model, no keyword list) said this is a local job (shell / files / download / code)
LOCAL_NOTE = ("The user asked for a job on their Mac that needs no screen (files, folders, downloads, code, scripts). "
              "Do it now with the local tools (run_shell, write_file, read_file, list_dir, download_file), not "
              "screen_task. A file you wrote earlier in this session is listed under the earlier local job: use that "
              "path (to open a file for the user to look at: run_shell `open <path>`) and never ask for it. Only if "
              "part of the job needs eyes or clicks inside an app's window, call screen_task for that part. Then "
              "report the real result in your reply (for a script: its actual output; for an error: what failed). "
              "If a tool was refused or not confirmed, say so honestly; never claim it ran. "
              # BRIEF-A 1.2 / 2.4 (Run 2: four mkdir guesses in three places, then a Finder clicking loop)
              "Create a new file or folder in ONE place only, with ONE command; never try several names or places. "
              "If the name or place is unclear, ask first. In the reply, say the real absolute path. To delete a "
              "file or folder whose path is known, use trash_path (never rm, never Finder clicks).")
MAX_PICTURE = 2 * 1024 * 1024     # base64 characters of the camera frame that may come with a turn
LOOK_ONLY_NOTE = None  # BRIEF-A: set from core.look_only.LOOK_NOTE on use (kept here for the turn notes)
SCOPE_NOTE = ("This request is outside what you do on the screen as a learning assistant (complex creative or "
              "professional app work, games, long formatting by mouse, sending messages or email for the user, "
              "online exams or quizzes, payments). Decline in ONE short line, suggest one thing you can help with "
              "instead (explaining, studying, notes, files), and do not call screen_task or any tool.")  # fmt: skip
MEMORY_LINE_KEYS = {"saved": "memory_saved", "saved_part": "memory_saved", "known": "memory_saved",
                    "deleted": "memory_forgotten"}  # outcome -> required lines.yaml key  # fmt: skip

SELECT_ASK_TURNS = {"select_ask_explain": "explain", "select_ask_cancel": "cancel"}  # a spoken turn about a screenshot

LESSON_OPEN_S = 30 * 60.0   # a lesson stays what "go on" means for so long after its last turn ...
TASK_OPEN_S = 3 * 3600.0    # a curriculum task waits longer: solving the exercises on paper takes a while
LESSON_CHATS = 2            # ... or until this many ordinary turns in a row were about something else

Reply = tuple[int, dict[str, Any]]


class DialogueService:
    def __init__(self, engine: str = "core", *, reason: str | None = None,
                 publish: Callable[[str, dict[str, Any]], Any] | None = None,
                 busy: Callable[[], bool] | None = None, chat_wait_s: float = CHAT_WAIT_S,
                 lock_reply: Callable[[str], bool] | None = None) -> None:  # fmt: skip
        self.engine = engine
        self.reason = reason            # why an engine=core service is not available (e.g. no model key)
        self.publish = publish
        self.busy = busy                # app-side busy check (ringing call, lock card)
        self.chat_wait_s = chat_wait_s
        # CORE83S3 (llm_actions._lock_reply_used, moved): a clear yes / no to the open study lock card goes to
        # LockFlow.voice before any LLM call; True = used (LockFlow says the fixed line itself).
        self.lock_reply = lock_reply
        self.loop: Any = None
        self.plugins: Any = None
        self.teaching: TeachingChoice | None = None   # Settings > Teaching model
        self.widgets = WidgetMaker(lambda: self.loop)
        self.curriculum: CurriculumService | None = None   # "I want to learn ___"
        self.board: Any = None                  # OPEN-BOARD: core.board.BoardService, when it is on
        self.competitive: Any = None            # COMPETITIVE: core.competitive.CompetitiveService, when it is on
        self.voice_engine: str | None = None  # V85S3: "core" when core/voice speaks the replies
        self._topics: dict[str, str] = {}  # UI84FIX2: turn id -> the user's words (formula drawer title)

    # --- wiring ------------------------------------------------------------------------------------

    def attach(self, loop: Any, plugins: Any = None) -> DialogueService:
        self.loop = loop
        self.plugins = plugins
        if loop is not None:
            loop.on_verdict = self._on_verdict
        if plugins is not None and getattr(plugins, "on_change", "absent") is None:
            # UI84S1: an applied switch (now or at the next idle moment) -> SSE plugin_changed with the CSS vars
            def changed(_p: Any) -> None:
                self.emit("plugin_changed", plugins.theme_payload())
                if self.on_switch is not None:
                    self.on_switch()

            plugins.on_change = changed
        return self

    on_switch: Callable[[], Any] | None = None  # prepares the translations of the new plugin's fixed lines

    # --- LANG: voice / subtitle language -----------------------------------------------------------------

    def get_language(self) -> dict[str, Any]:
        from core.language import current

        return {"ok": True, **current().get()}

    def set_language(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /settings/language {"voice": "zh|en|ja", "subtitle": "zh|en|ja"} (either or both). Applies from
        the next reply; a turn already running keeps its languages. SSE language_changed + plugin_changed."""
        from core.language import current

        if not isinstance(body, dict) or not ({"voice", "subtitle"} & set(body)):
            return 400, {"ok": False, "error": "voice or subtitle required"}
        try:
            changed, state = current().set(body.get("voice"), body.get("subtitle"))
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        if changed:
            self.emit("language_changed", {k: state[k] for k in ("voice", "subtitle", "mono")})
            if self.plugins is not None and hasattr(self.plugins, "theme_payload"):
                self.emit("plugin_changed", self.plugins.theme_payload())
        return 200, {"ok": True, "changed": changed, **state}

    def get_tone(self) -> dict[str, Any]:
        """GET /settings/tone: the setting, its options, and one line of the active companion's own examples (in the
        subtitle language, "" when it has none) for the silent preview in Settings."""
        from core import language, tone

        sample, sub = "", language.current().get()["subtitle"]
        try:
            persona = self.plugins.active_persona() if self.plugins is not None else None
            marker = getattr(persona, "subtitle_marker", None)
            for ex in getattr(persona, "examples", None) or ():
                parts = [language.speech_part(p, None) for p in (ex.reply.split(marker) if marker else [ex.reply])]
                clean = [" ".join(re.sub(r"\[[A-Za-z_]{1,20}\]", " ", p).split()) for p in parts]
                sample = next((c for c in reversed(clean) if 12 <= len(c) <= 160 and language.detect(c) == sub), "")
                if sample:
                    break
        except Exception:  # noqa: BLE001 - only a preview
            pass
        return {"ok": True, "tone": tone.current().value, "options": list(tone.TONES), "sample": sample}

    def set_tone(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /settings/tone {"tone"}: applies from the next reply."""
        from core import tone

        try:
            changed = tone.current().set(body.get("tone"))
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        return 200, {**self.get_tone(), "changed": changed}

    def get_teaching(self) -> dict[str, Any]:
        """GET /settings/teaching: the choice and, for each option, whether it can be used on this Mac."""
        return self.teaching.get() if self.teaching is not None else {"ok": False, "error": "not available"}

    def set_teaching(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /settings/teaching {"model": "openrouter" | "claude" | "codex"}: saved, and used from the next lesson."""
        if self.teaching is None:
            return 409, {"ok": False, "error": "not available"}
        return self.teaching.set(body.get("model"))

    def get_teaching_model(self) -> dict[str, Any]:
        """GET /api/teaching-model: for the switcher beside the microphone; never waits for a CLI."""
        return self.teaching.switcher() if self.teaching is not None else {"ok": False, "error": "not available"}

    def set_teaching_model(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /api/teaching-model {"model"?, "effort"?}."""
        if self.teaching is None:
            return 409, {"ok": False, "error": "not available"}
        return self.teaching.switch(body.get("model"), body.get("effort"))

    def close_lesson(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /lesson/close {"topic"}: the page no longer shows this lesson, so a local CLI can end its conversation."""
        topic, end = body.get("topic"), getattr(getattr(self.loop, "teach_llm", None), "end_topic", None)
        if not isinstance(topic, str) or not topic.strip():
            return 400, {"ok": False, "error": "topic required"}
        if self._open is not None and topic_key(topic) == topic_key(self._open[0]):
            self._open = self._task = None
        return 200, {"ok": True, "closed": bool(end(topic)) if callable(end) else False}

    def make_widget(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /api/widget {"spec", "label"?, "context"?}: the visual behind a lesson's button (core/dialogue/widget.py)."""
        return self._disabled() or self.widgets.make(body)

    @property
    def enabled(self) -> bool:
        return self.engine == "core" and self.loop is not None

    def register(self, hub: Any) -> DialogueService:
        hub.on("turn", self.turn)
        hub.on("chat", self.chat)
        for route in ("turn", "chat"):
            hub.allow_body(route, MAX_PICTURE + 64 * 1024)
        hub.on("dialogue/confirm", self.confirm)
        hub.on("dialogue/plugin", self.switch_plugin)
        hub.on("settings/language", self.set_language)    # LANG: voice / subtitle language (the app pushes it)
        hub.on_get("settings/language", self.get_language)
        hub.on("settings/tone", self.set_tone)
        hub.on_get("settings/tone", self.get_tone)
        hub.on("lesson/close", self.close_lesson)
        hub.on("api/widget", self.make_widget)
        hub.on("api/teaching/trace", py_tracer.handle)
        hub.on("api/teaching/math", math_solver.handle)
        if self.curriculum is not None:
            self.curriculum.register(hub)
            hub.on("api/curriculum-task/resume", self.resume_task)
            hub.allow_body("api/curriculum-task/submit", submission.MAX_BODY)
            hub.on("api/curriculum-task/submit", self.submit_work)
        if self.board is not None:
            self.board.register(hub)
        if self.competitive is not None:
            self.competitive.register(hub)
        hub.on("settings/teaching", self.set_teaching)
        hub.on_get("settings/teaching", self.get_teaching)
        hub.on("api/teaching-model", self.set_teaching_model)
        hub.on_get("api/teaching-model", self.get_teaching_model)
        hub.on_get("dialogue/status", self.status)
        hub.on_get("dialogue/plugins", self.plugin_list)
        if self.publish is None:
            self.publish = hub.publish
        return self

    def emit(self, name: str, payload: dict[str, Any]) -> None:
        """The loop's event sink -> SSE. UI84FIX2: a finished reply with LaTeX also opens the formula drawer."""
        if self.publish is not None:
            self.publish(name, payload)
            if name == "reply.done" and payload.get("md"):         # a Markdown answer has its formulas in the text
                self._topics.pop(payload.get("turn_id"), None)  # type: ignore[arg-type]
            elif name == "reply.done" and not payload.get("beats"):  # a lesson sent its own `formula` event already
                self._formula(payload)

    def _formula(self, done: dict[str, Any]) -> None:
        tid = done.get("turn_id")
        topic = self._topics.pop(tid, None) if isinstance(tid, str) else None
        try:
            payload = formula_from_reply(done.get("text") or "", topic=topic, turn_id=tid)
        except Exception:  # noqa: BLE001 - a bad formula never breaks the reply
            return
        if payload is not None and self.publish is not None:
            self.publish("formula", payload)

    def is_idle(self) -> bool:
        """No turn running, no confirm card, no call ringing, no lock card (plugin switches wait for this)."""
        if self.loop is not None and (self.loop.current is not None or self.loop.gate.pending is not None):
            return False
        if self.busy is not None:
            try:
                return not self.busy()
            except Exception:  # noqa: BLE001 - unknown = busy
                return False
        return True

    # --- routes ------------------------------------------------------------------------------------

    def _disabled(self) -> Reply | None:
        if self.engine != "core":
            return 409, {"ok": False, "error": "disabled", "engine": self.engine,
                         "detail": "Dialogue routes require the core engine."}  # fmt: skip
        if self.loop is None:
            return 503, {"ok": False, "error": "unavailable", "engine": self.engine,
                         "detail": self.reason or "core dialogue is not set up"}  # fmt: skip
        return None

    @staticmethod
    def _text(body: dict[str, Any]) -> str | Reply:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return 400, {"ok": False, "error": "text must be a non-empty string"}
        if len(text) > MAX_TEXT:
            return 413, {"ok": False, "error": f"text longer than {MAX_TEXT} characters"}
        return text.strip()

    @staticmethod
    def _meta(body: dict[str, Any]) -> dict[str, Any] | None:
        """CORE83S3: {"proactive": true} (a proactive turn: idle open, call opening) and
        {"call": {"reason", "answered_at"}} (an answered call's first turn, call_turn.py moved)."""
        if body.get("proactive") is not True:
            return None
        meta: dict[str, Any] = {"proactive": True}
        if body.get("opening_reported") is True:  # the client posts /lock/opening itself
            meta["opening_reported"] = True
        call = body.get("call")
        if isinstance(call, dict) and isinstance(call.get("reason"), str) and call["reason"] in CALL_REASONS:
            at = call.get("answered_at")
            meta["call"] = {"reason": call["reason"],
                            "answered_at": float(at) if isinstance(at, int | float) and at > 0 else None,
                            "greeting": call.get("greeting") is True}  # fmt: skip
        return meta

    @staticmethod
    def _picture(body: dict[str, Any]) -> str | None | Reply:
        """`picture`: a base64 JPEG, the camera frame of the moment the user spoke. It goes to the model with their words and is
        kept nowhere."""
        raw = body.get("picture")
        if raw is None:
            return None
        try:
            data = base64.b64decode(raw, validate=True) if isinstance(raw, str) and len(raw) <= MAX_PICTURE else b""
        except ValueError:
            data = b""
        return raw if data.startswith(b"\xff\xd8\xff") else (400, {"ok": False, "error": "picture must be a base64 JPEG"})

    def _start(self, body: dict[str, Any]) -> Any:
        off = self._disabled()
        if off:
            return off
        picture = self._picture(body)
        if isinstance(picture, tuple):
            return picture
        meta = self._meta(body)
        if meta is not None and self.allowed is not None and not self.allowed("calls" if "call" in meta else "idle_opener"):
            return 409, {"ok": False, "error": "no active plugin may speak first", "code": "capability_off"}
        if meta is not None and not (isinstance(body.get("text"), str) and body["text"].strip()):
            briefing = (meta.get("call") or {}).get("reason") == "briefing"
            text: Any = BRIEFING_PROMPT if briefing else PROACTIVE_PROMPT
        else:
            text = self._text(body)
        if isinstance(text, tuple):
            return text
        launch = None                           # a curriculum task that this turn opens
        if meta is None and body.get("task_context") is not None:
            launch = self._launch(body["task_context"])
            if isinstance(launch, tuple):
                return launch
        screen = getattr(self, "screen", None)  # SCREEN: a spoken "stop" kills screen control before any LLM call
        if meta is None and screen is not None:
            try:
                from core.screen import is_stop_utterance

                if screen.busy() and is_stop_utterance(text):
                    screen.stop(reason="voice")
            except Exception:  # noqa: BLE001 - never block the turn
                pass
        # AMA-62: while a confirm card is open, a spoken or typed reply answers it (yes / no, zh / en / ja) and never
        # starts a turn or reaches screen control. An ambiguous reply leaves the card open (no barge-in cancel).
        # The lock card is untouched: lock_reply below only runs with no tool card pending, exactly as before.
        gate = self.loop.gate
        if meta is None and gate.pending is not None:
            if gate.offer_utterance(text):
                return None
            if gate.pending is not None:
                return "confirm_wait"
        if meta is None and screen is not None:
            try:
                if callable(getattr(screen, "note_utterance", None)):
                    screen.note_utterance(text)  # SPEEDFIX: the replay key is the user's words, not the paraphrase
            except Exception:  # noqa: BLE001 - never block the turn
                pass
        if meta is None and launch is None and self.loop.gate.pending is None and self.lock_reply is not None:
            try:
                if self.lock_reply(text):
                    return "lock"
            except Exception:  # noqa: BLE001 - never block the turn
                pass
        if meta is None and launch is None and (said := self._contest(text)) is not None:
            return said
        used = self._capture_turn(body, text) if meta is None else None
        if used:
            return used
        # REAL-BUGS: a built-in voice command (study card, window, memory, ...) never goes to the screen pipeline;
        # the chat turn and its keyword fallback handle it (the Decider model once sent "I want to study" there)
        to_screen = (meta is None and launch is None and screen is not None and self.loop.gate.pending is None
                     and not builtin_command(text))
        if meta is None:
            try:
                from core.screen_confirm import note_utterance

                note_utterance(text)  # BRIEF-A: cards outside a screen task follow the language the user spoke
            except Exception:  # noqa: BLE001
                pass
        # BRIEF-A 1.2 / 2.3: words naming a file from a recent local job (persistent record) stay on the local tools
        local_job = to_screen and self._record_route(screen, text)
        if local_job:
            to_screen = False
        if to_screen and self._screen_direct(screen, text):
            return "screen"
        # AMA-55: an utterance the Decider sends to the screen pipeline (a new task or a follow-up to the running
        # one) gets no chat turn: no spoken monologue over the screen action; the screen's own say / result lines speak
        self._turn_meta = self._decision = None
        self._has_picture = picture is not None
        own_words = meta is None
        lesson = lesson_step(body.get("beat")) if meta is None else None  # the lesson step the user is looking at
        self._lesson = lesson_line(lesson) if lesson else None
        if to_screen and self._screen_route(screen, text):
            return "screen"
        if launch is not None:
            self._task, self._open, lesson, self._turn_meta = launch, (launch.title, time.monotonic()), None, {"teach": True}
            self._lesson = None
        elif meta is None and not getattr(getattr(screen, "cfg", None), "enabled", False) and not builtin_command(text):
            self._judge_teaching(text)  # no screen control, so its Decider has not read these words
        if meta is None and self._turn_meta:  # BRIEF-A: a look-only (screenshot) or out-of-scope turn; a lesson
            meta = self._turn_meta
            self._turn_meta = None
            if meta.pop("new_topic", False):   # a different subject: its own lesson, in a fresh conversation
                lesson = self._lesson = self._open = self._task = None
        graded = self._task_turn(text, meta, launch is not None) if own_words and not local_job else None
        if graded:
            meta, lesson = {"teach": True, "task": graded}, None
        if own_words:
            self._follow_lesson(text, bool((meta or {}).get("teach")))
        if lesson:
            meta = {**(meta or {}), "lesson": lesson}
        plain = meta is None
        if picture is not None and own_words:
            meta = {**(meta or {}), "picture": picture}
        if self.plugins is not None:
            self.plugins.apply_pending()  # a switch requested earlier applies before this turn, if idle
            self.plugins.turn_scope = "calls" if (meta or {}).get("proactive") else "chat"
        handle = self.loop.submit(text, meta) if meta is not None else self.loop.submit(text)
        if meta is not None and meta.get("look_only") and picture is None and handle is not None and screen is not None:
            self._escalate_if_failed(screen, text, handle)
        if ((plain or meta.get("teach") or meta.get("lesson")) and handle is not None
                and isinstance(getattr(handle, "id", None), str)):  # fmt: skip
            while len(self._topics) >= 16:  # drawer titles of recent turns (the user's words), bounded
                self._topics.pop(next(iter(self._topics)))
            self._topics[handle.id] = text
        return handle

    def _contest(self, text: str) -> Any:
        """COMPETITIVE: while a match runs, typed or spoken words about its problem get one fixed sentence and no turn. None = go on. The
        state of the match and the paper decide (core/competitive/guard.py); without a match this costs nothing."""
        guard = getattr(self.competitive, "guard", None)
        if guard is None or not guard.live() or self.loop.gate.pending is not None or builtin_command(text):
            return None
        task = self._task
        if not (task is not None and task.problem_id and guard.problem(task.curriculum_id, task.topic_id, task.problem_id)) and not guard.text(text, self._open_topic() or ""):
            return None
        from core.competitive.guard import REFUSAL

        tid = f"match-{uuid.uuid4().hex[:12]}"
        self.emit("reply.delta", {"turn_id": tid, "text": REFUSAL})
        self.emit("reply.done", {"turn_id": tid, "text": REFUSAL, "emotion": None, "status": "done", "tool_rounds": 0})
        res = SimpleNamespace(turn_id=tid, status="done", reply=REFUSAL, emotion=None, tool_rounds=0)
        return SimpleNamespace(id=tid, join=lambda _wait=None: res)

    judge: Any = None  # Teaching Beats: the routing Decider (screen control's own one when there is one)
    _lesson: str | None = None  # the open lesson of the turn being routed, for that Decider

    _open: tuple[str, float] | None = None  # the lesson under way: its topic, when it was last taught (monotonic)
    _chats = 0  # ordinary turns since then

    # --- a curriculum task in the chat (core/curriculum/tasks.py) ---------------------------------------------------

    _task: tasks.ActiveTask | None = None   # until it is passed, another task or subject is opened, or the user talks of other things
    _decision: Any = None                   # what the Decider said about the words of this turn

    def _launch(self, raw: Any) -> tasks.ActiveTask | Reply:
        """POST /turn with `task_context`: the page opens a task. It is `in_progress` from now on; nothing is earned by this."""
        got = tasks.context(raw)
        if got is None or self.curriculum is None:
            return 400, {"ok": False, "error": "bad task_context"}
        if self.loop.gate.pending is not None:      # these words are not an answer to the card that is open
            return 409, {"ok": False, "error": "a question is waiting for an answer"}
        cid, tid, kind, pid = got
        code, out = self.curriculum.open_task(cid, tid, {"task_kind": kind, **({"problem_id": pid} if pid else {})})
        if code != 200:
            return code, out
        return tasks.ActiveTask(cid, tid, kind, f"{tasks.NAMES[kind]}: {out['topic']['title']}", problem_id=pid)

    def resume_task(self, body: dict[str, Any]) -> Reply:
        """POST /api/curriculum-task/resume, with the fields of a `task_context`: goes on with a task that was opened before, without
        a turn. The next words of the user are graded for it, also after a restart or another task. {"resumed": false}: it was never
        opened, and nothing has changed; the page then opens it with its first message."""
        if off := self._disabled():
            return off
        got = tasks.context(body)
        if got is None or self.curriculum is None:
            return 400, {"ok": False, "error": "bad task_context"}
        cid, tid, kind, pid = got
        if self.curriculum.held(cid, tid, pid) and kind == "problem_set":
            return OFF_NOW
        info = self.curriculum.task_info(cid, tid, kind, pid)
        if info is None:
            return 404, {"ok": False, "error": "not found"}
        task = tasks.ActiveTask(cid, tid, kind, f"{tasks.NAMES[kind]}: {info['topic']}", problem_id=pid)
        active = self._task is not None and self._task.same(task)
        if not active and not self.curriculum.opened(cid, tid, kind, pid):
            return 200, {"ok": True, "resumed": False}
        if not active:             # else it keeps its last verdict
            self._task = task
        self._open, self._chats = (task.title, time.monotonic()), 0
        return 200, {"ok": True, "resumed": True}

    def submit_work(self, body: dict[str, Any]) -> Reply:
        """POST /api/curriculum-task/submit: the fields of a `task_context`, and the solution as `pages` (of the board) or `file`. It is
        marked by one graded turn in the chat, and what is said there next belongs to the same task."""
        if off := self._disabled():
            return off
        got = tasks.context(body)
        if got is None or self.curriculum is None:
            return 400, {"ok": False, "error": "bad task_context"}
        if self.loop.gate.pending is not None:
            return 409, {"ok": False, "error": "a question is waiting for an answer"}
        cid, tid, kind, pid = got
        if self.curriculum.held(cid, tid, pid) and kind == "problem_set":
            return OFF_NOW
        try:
            words, pictures = submission.read(body)
        except submission.UploadError as exc:
            return 422, {"ok": False, "error": str(exc)}
        task = self._launch({k: body[k] for k in ("curriculum_id", "topic_id", "task_kind", "problem_id") if k in body})
        if isinstance(task, tuple):
            return task
        if self._task is None or not self._task.same(task):      # else it keeps its last verdict
            self._task = task
        task = self._task
        self._open, self._chats, self._decision, self._lesson = (task.title, time.monotonic()), 0, None, None
        info = self.curriculum.task_info(cid, tid, kind, pid)
        if info is None:
            return 404, {"ok": False, "error": "not found"}
        if self.plugins is not None:
            self.plugins.apply_pending()
        graded = {"note": tasks.note(task, info, False), "graded": True, "ref": task, "images": pictures}
        said = f"My solution, please mark it.\n\n{words}"
        handle = self.loop.submit(said, {"teach": True, "task": graded})
        if handle is None:
            return 409, {"ok": False, "error": "The core is busy. Try again in a moment."}
        return 200, {"ok": True, "turn_id": handle.id, "text": said}

    def _task_turn(self, text: str, meta: dict[str, Any] | None, launch: bool) -> dict[str, Any] | None:
        """This turn as a part of the open task, for the loop. None = an ordinary turn: a command, a local job, a look at the
        screen. Words the Decider takes for small talk still belong to the task, since the answer to a checkpoint question can
        be "yes" or "one half"; if they are about something else the teacher says so (`off`) and the task is closed."""
        task, d = self._task, self._decision
        if task is None:
            return None
        if self._open is None or time.monotonic() - self._open[1] > TASK_OPEN_S:
            self._task = None
            return None
        if not launch and (builtin_command(text) or getattr(d, "local", False) or set(meta or {}) - {"teach"}):
            return None
        info = self.curriculum.task_info(task.curriculum_id, task.topic_id, task.kind, task.problem_id) if self.curriculum is not None else None
        if info is None:      # deleted meanwhile
            self._task = None
            return None
        return {"note": tasks.note(task, info, launch), "graded": not launch, "ref": task}

    def _on_verdict(self, task: tasks.ActiveTask, verdict: tasks.Verdict) -> None:
        """From the loop, after a graded answer. The task may have been left while the answer was being written."""
        task.last = verdict.reason if verdict.result == "retry" else ""
        if self.curriculum is not None:
            self.curriculum.judged(task, verdict)
        if verdict.result != "retry" and self._task is task:
            self._task = None

    def _follow_lesson(self, text: str, taught: bool) -> None:
        """Keep the open lesson for the Decider: it sees one utterance and no history, so without this a "go on" after a
        lesson that has no steps on the page (Markdown, the default) names nothing and would be small talk."""
        if taught:
            self._open, self._chats = (self._open_topic() or text, time.monotonic()), 0
        elif self._open is not None:
            self._chats += 1
            if self._chats >= LESSON_CHATS:
                self._open = None

    def _open_topic(self) -> str | None:
        """What the routing Decider is told about a lesson: the step on the page, else the lesson under way."""
        if self._lesson:
            return self._lesson
        if self._open is None or time.monotonic() - self._open[1] > (TASK_OPEN_S if self._task else LESSON_OPEN_S):
            return None
        return self._open[0]

    def _open_at(self) -> float:
        return float("inf") if self._lesson or self._open is None else self._open[1]

    def _judge_teaching(self, text: str) -> None:
        """Does the user want to be taught something? The Decider's judgment of the words, no keyword list. With screen
        control on, `_screen_route` has already asked it (one routing call per turn, never two)."""
        if self.judge is None:
            return
        try:
            self._decision = self.judge.decide(text)
            self._note_teaching(text, self._decision)
        except Exception:  # noqa: BLE001 - an ordinary reply
            pass

    def _note_teaching(self, text: str, decision: Any) -> None:
        if not getattr(decision, "teach", False):
            return
        self._turn_meta = {"teach": True, **({"new_topic": True} if getattr(decision, "new_topic", False) else {})}
        self.loop.gate.record("teaching_route", {"text": text[:200]}, str(decision.source),
                              f"{decision.latency_ms:.0f}ms", None)  # fmt: skip

    capture_reply: Callable[[str], str | None] | None = None  # SELECT-ASK V2: core.select_ask.SelectAsk.on_voice_turn

    def _capture_turn(self, body: dict[str, Any], text: str) -> str | None:
        """SELECT-ASK V2: a spoken turn while a fresh screenshot waits is about that screenshot ("select_ask_explain" /
        "select_ask_cancel"). None = a normal turn: typed, nothing waits, a confirm / lock card or a ringing call is
        open, a screen task is running (it hears its follow-ups) or the words are a built-in voice command."""
        if self.capture_reply is None or body.get("source") != "voice" or self.loop.gate.pending is not None:
            return None
        try:
            screen = getattr(self, "screen", None)
            if builtin_command(text) or (screen is not None and screen.busy()) or self._card_open():
                return None
            kind = self.capture_reply(text)
        except Exception:  # noqa: BLE001 - never block the turn
            return None
        return f"select_ask_{kind}" if kind else None

    def _card_open(self) -> bool:
        """A call is ringing or the study lock card is open. `card_open` (set by build_dialogue_service), unlike `busy`,
        is False while the lock itself runs: studying is when screenshots are taken."""
        check = getattr(self, "card_open", None)
        return bool(check()) if callable(check) else False

    def _screen_direct(self, screen: Any, text: str) -> bool:
        """FIX: a plain screen request the free path can do runs without the chat model (whose reply could say
        "done" before anything happened); the screen controller says the result line when it has finished."""
        try:
            if not screen.direct_ok(text):
                return False
        except Exception:  # noqa: BLE001 - never block the turn
            return False
        gate = self.loop.gate

        def run() -> None:
            out: dict[str, Any] = {}
            try:
                out = screen.run_and_report(text)
            finally:
                try:
                    gate.record("screen_task", {"instruction": text[:200]}, "direct",
                                "ok" if out.get("ok") else str(out.get("refused") or out.get("error")
                                                               or out.get("summary") or "error"), None)  # fmt: skip
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=run, name="amadeus-screen-direct", daemon=True).start()
        return True

    _turn_meta: dict[str, Any] | None = None
    allowed: Callable[[str], bool] | None = None  # PluginManager.allowed; None = no limit (a service without plugins)
    reader: Any = None  # BRIEF-B: core.screen_read.ScreenReader (set by build_dialogue_service)
    records: Any = None  # BRIEF-A: core.task_record.TaskRecordStore (set by build_dialogue_service)

    def _record_route(self, screen: Any, text: str) -> bool:
        """BRIEF-A 1.2 / 2.1 tier 1: the words name a file or folder of a recent local job (persistent record,
        case-insensitive): route to the local tools with that verified path; no Decider call, no Finder clicks.
        Only when no screen task runs (a running task hears its follow-ups)."""
        guards = getattr(screen, "guards", None)
        recs = self.records
        if recs is None or (guards is not None and not guards.local_followup):
            return False
        try:
            if screen.busy():
                return False
            hits = recs.find(text)
        except Exception:  # noqa: BLE001 - routing falls back to the Decider
            return False
        if not hits:
            return False
        from core.screen_decider import LOCAL, Decision

        screen.last_route = (text.strip(), Decision(LOCAL, "record"))
        self._audit_route(screen, text, "record", hits)
        return True

    @staticmethod
    def _audit_route(screen: Any, text: str, source: str, detail: Any) -> None:
        try:
            screen._audit("route", {"text": str(text)[:200], "source": source, "detail": str(detail)[:300]}, "ok")
        except Exception:  # noqa: BLE001 - audit only
            pass

    def _look_ladder(self, screen: Any, text: str, guards: Any, visual: bool = False) -> dict[str, Any] | None:
        """BRIEF-A 2.1: tier 3 (a registered AX / OCR provider's text) then tier 4 (one screenshot). None = escalate
        to tier 5 (a screen task). BRIEF-B: a `visual` question (formula, picture, layout) starts at tier 4; a
        tier-3 turn that finds the text is not enough takes tier 4 itself (meta["escalate"], DialogueLoop)."""
        from core import escalation as esc
        from core.look_only import capture

        def axocr(_req: Any) -> esc.Outcome:
            got = esc.read_front_text()
            if got is None:
                return esc.Outcome(esc.UNSURE, "no readable text")
            return esc.Outcome(esc.DONE, {"look_only": True, "front_text": got.text[:4000], "front_source": got.source,
                                          "escalate": lambda: run(esc.Tier.LOOK)})  # fmt: skip

        def look(_req: Any) -> esc.Outcome:
            img, why = capture(screen)
            return esc.Outcome(esc.DONE, {"look_only": True, "image": img}) if img else esc.Outcome(esc.FAILED, why)

        ladder = esc.Ladder({esc.Tier.AXOCR: axocr, esc.Tier.LOOK: look},
                            enabled=guards is None or guards.escalation,
                            log=lambda t, o, ms: self._audit_route(screen, text, f"tier{int(t)}", f"{o.status} {ms:.0f}ms"
                                                                   + (f" {o.detail}" if o.status != esc.DONE
                                                                      else f" {o.detail.get('front_source') or 'image'}")))  # fmt: skip

        def run(start: esc.Tier) -> dict[str, Any] | None:
            out = ladder.run(text, start, esc.Tier.LOOK)
            return out.detail if out.done else None

        got = run(esc.Tier.LOOK if visual else esc.Tier.AXOCR)
        reader = getattr(self, "reader", None)
        if got is not None and reader is not None:
            try:
                line = reader.cursor_line()
            except Exception:  # noqa: BLE001 - a hint only
                line = ""
            if line:
                got = {**got, "under_mouse": line}
        return got

    def _escalate_if_failed(self, screen: Any, text: str, handle: Any) -> None:
        """BRIEF-A 1.1: a look-only turn that could not answer (model error, e.g. no image support) becomes a
        normal screen task (tier 5)."""

        def watch() -> None:
            try:
                res = handle.join(60)
            except Exception:  # noqa: BLE001
                return
            if res is None or res.status not in ("model_error", "escalated"):
                return
            self._audit_route(screen, text, "tier5", f"look-only turn {res.status}: escalated")
            try:
                screen.run_and_report(text)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=watch, name="amadeus-look-escalate", daemon=True).start()

    def _screen_route(self, screen: Any, text: str) -> bool:
        """NATIVE1: the stateless, persona-free Decider routes the user's CURRENT words only. Screen / app /
        lookup / gameplay requests go straight to the screen pipeline with the raw words (no history, no
        rewrite). AMA-55: when this returns True the caller skips the chat turn entirely (stays silent)."""
        try:
            from core.screen import is_stop_utterance

            if not getattr(screen.cfg, "enabled", False) or not callable(getattr(screen, "route", None)):
                return False
            if is_stop_utterance(text):
                return False
            goal = text
            # NATIVE-SKYDIVE: no nudge word list. The router sees the running / just-ended screen task, so a
            # correction or follow-up routes to the screen; there, run_task passes it to the running task's next
            # planner turn (continue) instead of restarting it.
            d = screen.route(text)
            screen.last_route, self._decision = (text.strip(), d), d
            DialogueService._audit_route(screen, text, "decider", " ".join(
                str(x) for x in (d.route, d.source, f"{getattr(d, 'latency_ms', 0) or 0:.0f}ms",
                                 getattr(d, "error", None)) if x))  # fmt: skip
            guards = getattr(screen, "guards", None)
            if getattr(d, "out_of_scope", False):  # BRIEF-A 1.6: one-line decline, no screen task
                self._turn_meta = {"scope": True}
                return False
            if getattr(d, "look", False):  # BRIEF-A 1.1: look-only -> tiers 3 (AX / OCR) and 4 (one screenshot)
                if guards is None or guards.look_only:
                    got = self._look_ladder(screen, text, guards, visual=not getattr(d, "read", False) or self._has_picture)
                    if got is not None:
                        self._turn_meta = got
                        return False
                if self._has_picture:    # the camera's picture may be what they mean: the model answers
                    return False
                # tier 5: no readable screenshot (or look-only off): a normal screen task
            elif not d.screen:
                self._note_teaching(text, d)
                return False
            screen.mark_routed(text)
        except Exception:  # noqa: BLE001 - never block the turn
            return False
        gate = self.loop.gate
        source = d.source

        def run() -> None:
            out: dict[str, Any] = {}
            try:
                out = screen.run_and_report(goal)
            finally:
                try:
                    gate.record("screen_task", {"instruction": goal[:200], "route": source}, "decider",
                                "ok" if out.get("ok") else str(out.get("refused") or out.get("error")
                                                               or out.get("summary") or "error"), None)  # fmt: skip
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=run, name="amadeus-screen-routed", daemon=True).start()
        return True

    def turn(self, body: dict[str, Any]) -> Reply:
        handle = self._start(body)
        if isinstance(handle, tuple):
            return handle
        if handle == "lock":
            return 200, {"ok": True, "lock_answered": True}
        if handle == "screen":
            return 200, {"ok": True, "screen_answered": True}
        if handle == "confirm_wait":
            return 200, {"ok": True, "confirm_waiting": True}
        if isinstance(handle, str) and handle in SELECT_ASK_TURNS:
            return 200, {"ok": True, "select_ask": SELECT_ASK_TURNS[handle]}
        if handle is None:
            return 200, {"ok": True, "confirm_answered": True}
        return 200, {"ok": True, "turn_id": handle.id}

    def chat(self, body: dict[str, Any]) -> Reply:
        wait = body.get("timeout_s", self.chat_wait_s)
        wait = min(float(wait), self.chat_wait_s) if isinstance(wait, int | float) and wait > 0 else self.chat_wait_s
        handle = self._start(body)
        if isinstance(handle, tuple):
            return handle
        if handle == "lock":
            return 200, {"ok": True, "lock_answered": True, "reply": ""}
        if handle == "screen":
            return 200, {"ok": True, "screen_answered": True, "reply": ""}
        if handle == "confirm_wait":
            return 200, {"ok": True, "confirm_waiting": True, "reply": ""}
        if isinstance(handle, str) and handle in SELECT_ASK_TURNS:
            return 200, {"ok": True, "select_ask": SELECT_ASK_TURNS[handle], "reply": ""}
        if handle is None:
            return 200, {"ok": True, "confirm_answered": True, "reply": ""}
        res = handle.join(wait)
        if res is None:
            return 202, {"ok": True, "turn_id": handle.id, "status": "running"}
        return 200, {"ok": True, "turn_id": res.turn_id, "status": res.status, "reply": res.reply,
                     "emotion": res.emotion, "tool_rounds": res.tool_rounds,
                     **({"spoken": res.spoken} if getattr(res, "spoken", None) is not None else {}),   # `reply` is Markdown
                     "usage": dict(getattr(res, "usage", {}) or {})}  # fmt: skip

    def confirm(self, body: dict[str, Any]) -> Reply:
        off = self._disabled()
        if off:
            return off
        gate = self.loop.gate
        pending = gate.pending
        if isinstance(body.get("text"), str) and "decision" not in body:
            ok = gate.offer_utterance(body["text"])
            return (200, {"ok": True, "resolved": True}) if ok else (
                409, {"ok": False, "error": "no confirm answer", "pending": gate.pending is not None})
        cid, decision = body.get("id"), body.get("decision")
        if decision not in ("approve", "deny", "timeout"):
            return 400, {"ok": False, "error": "decision must be approve, deny or timeout"}
        if pending is None or not isinstance(cid, str) or pending.call.id != cid:
            return 404, {"ok": False, "error": "no such pending confirm"}
        if decision == "timeout":
            ok = pending.resolve("timeout")
        else:
            ok = gate.resolve(cid, decision == "approve")
        return (200, {"ok": True, "resolved": True, "decision": decision}) if ok else (
            409, {"ok": False, "error": "already resolved"})

    def switch_plugin(self, body: dict[str, Any]) -> Reply:
        if self.plugins is None:  # UI84S1: plugins work without a model; only an unwired service is refused
            off = self._disabled()
            return off or (503, {"ok": False, "error": "plugins not set up"})
        pid = body.get("id")
        if pid is not None and (not isinstance(pid, str) or len(pid) > 100):
            return 400, {"ok": False, "error": "id must be a string or null"}
        out = self.plugins.request_switch(pid)
        if out.get("ok") and getattr(self.plugins, "theme_payload", None):
            out["theme"] = self.plugins.theme_payload()
        return (200 if out.get("ok") else 422), out

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"engine": self.engine, "enabled": self.enabled}
        if self.voice_engine:
            out["voice"] = self.voice_engine
        if self.reason:
            out["reason"] = self.reason
        if self.loop is not None:
            p = self.loop.gate.pending
            out["pending_confirm"] = ({"id": p.call.id, "name": p.call.name, "args": dict(p.call.args)} if p else None)
            cur = self.loop.current
            out["turn_running"] = cur.id if cur is not None else None
        if self.plugins is not None:
            self.plugins.apply_pending()
            out["plugin"] = self.plugins.status()
        return out

    def plugin_list(self) -> dict[str, Any]:
        if self.plugins is None:
            return {"engine": self.engine, "plugins": []}
        out = {"engine": self.engine, "plugins": self.plugins.list_plugins(), "active": self.plugins.active.id}
        if getattr(self.plugins, "theme_payload", None):
            out["theme"] = self.plugins.theme_payload()  # UI84S1: the active plugin's CSS vars and look
        return out


def lock_reply_hook(post: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]],
                    get: Callable[..., tuple[int, dict[str, Any]]]) -> Callable[[str], bool]:  # fmt: skip
    """llm_actions._lock_reply_used, moved: a clear yes / no while the study lock card is open -> lock/voice."""
    from core.dialogue.speech_intents import match_lock_reply
    from core.lock import CARD_PHASES

    def used(text: str) -> bool:
        answer = match_lock_reply(text)
        if answer is None:
            return False
        code, st = get("lock/status")
        if code != 200 or st.get("phase") not in CARD_PHASES:
            return False
        code, out = post("lock/voice", {"answer": answer})
        return code == 200 and out.get("handled") is True

    return used


def dialogue_usage_sink(path: Any, clock: Any) -> Callable[[Any, Any, str | None], None]:
    """SPEEDFIX: DialogueLoop.usage_sink writing each dialogue model call to the LLM usage audit."""
    from core.llm.audit import UsageAudit

    audit = UsageAudit(path)

    def sink(client: Any, out: Any, error: str | None) -> None:
        audit.record(ts=clock.now(), provider=str(getattr(out, "provider", None) or getattr(client, "provider", "")),
                     model=str(getattr(out, "model", None) or getattr(client, "model", "")),
                     usage=getattr(out, "usage", None), ok=error is None, batch_id="dialogue", error=error)  # fmt: skip

    return sink


def _recent(screen: Any) -> bool:
    """LIVEFIX3: a screen task is running or ended a short while ago (a fake controller may not have it)."""
    try:
        return bool(screen.recent())
    except Exception:  # noqa: BLE001
        return False


def screen_turn_notes(screen: Any, text: str, meta: dict[str, Any] | None = None) -> list[str]:
    """LIVEFIX3: the turn's screen note. A request (or the next step right after a task) gets the "call
    screen_task, never refuse" note; a request or a "did it open?" while a task runs gets the "on it" note."""
    from core.screen import (SCREEN_BUSY_NOTE, SCREEN_PENDING_NOTE, SCREEN_REPLACE_NOTE, SCREEN_ROUTED_NOTE,
                             is_complaint, is_nudge, match_screen_request)  # fmt: skip

    try:
        if (meta or {}).get("proactive") or screen is None or not getattr(screen.cfg, "enabled", False):
            return []
        busy = bool(screen.busy())
        routed = getattr(screen, "routed_recently", None)
        if callable(routed) and routed(text) is True:  # NATIVE1: already running from the Decider: ack only
            return [SCREEN_ROUTED_NOTE]
        if _decider_said_chat(screen, text):  # NATIVE1: the model Decider said chat: no keyword override
            return [SCREEN_BUSY_NOTE] if busy and is_complaint(text) else []
        if match_screen_request(text, recent=_recent(screen)):
            # SPEEDFIX: a new request while a task runs replaces it (no "stop the other one first")
            if busy:
                return [SCREEN_BUSY_NOTE if is_nudge(text) else SCREEN_REPLACE_NOTE]
            return [SCREEN_PENDING_NOTE]
        return [SCREEN_BUSY_NOTE] if busy and is_complaint(text) else []
    except Exception:  # noqa: BLE001 - never block the turn
        return []


def builtin_command(text: Any) -> bool:
    """REAL-BUGS: the user's words match a built-in voice command (speech_intents.match_intent: study, sleep,
    window, dim, ...; or an explicit memory command). Such a turn never starts a screen-control task."""
    if not isinstance(text, str) or not text.strip():
        return False
    try:
        from core.dialogue.speech_intents import match_intent

        if match_intent(text):
            return True
    except Exception:  # noqa: BLE001 - a matcher bug never blocks the turn
        pass
    try:
        from core.memory.rules import match_command

        return match_command(text) is not None
    except Exception:  # noqa: BLE001
        return False


def _decider_said_local(screen: Any, text: str) -> bool:
    """AMA-60: the model Decider routed these exact words to the local tools."""
    last = getattr(screen, "last_route", None)
    try:
        return (isinstance(last, tuple) and last[0] == (text or "").strip() and last[1].source in ("model", "speculative", "record")
                and getattr(last[1], "route", None) == "local")  # fmt: skip
    except AttributeError:
        return False


class LocalJobMemo:
    """AMA-61: the last turn in which a local tool ran (the user's words plus the paths it touched), for the
    routing Decider: a follow-up about that script or file ("edit it so it shows a picture") stays on the local
    tools instead of going to screen control. Generic: built from tool arguments, no word lists."""

    PATH_KEYS = ("path", "cwd", "folder", "filename")

    def __init__(self, ttl_s: float = 15 * 60, clock: Callable[[], float] | None = None,
                 files: Callable[[], list[str]] | None = None) -> None:  # fmt: skip
        import time

        self.ttl_s = ttl_s
        self.clock = clock or time.monotonic
        self.last: tuple[str, float] | None = None
        # AMA-62 follow-up: the files the local tools really wrote this session, newest first
        # (LocalTools.recent_files). Tool arguments miss files a run_shell command writes (`cat > x.cpp`, a compiler's -o output).
        self.files = files
        self.records: Any = None  # BRIEF-A 2.3: core.task_record.TaskRecordStore (persistent, verified paths)

    def record(self, text: str, res: Any, meta: dict[str, Any] | None = None) -> None:
        from core.dialogue.loop import LOCAL_TOOL_NAMES, READER_TOOL_NAMES

        if (meta or {}).get("proactive"):
            return
        # BRIEF-B: "what is under my mouse" changes nothing; as the current job it pulled the next question to L
        local = [r for r in getattr(res, "tool_results", [])
                 if r.call.name in LOCAL_TOOL_NAMES and r.call.name not in READER_TOOL_NAMES]
        if not local:
            return
        paths: list[str] = []
        try:
            written = [str(f) for f in (self.files() if self.files is not None else [])][:4]
        except Exception:  # noqa: BLE001 - a hint only
            written = []
        for v in written:
            if v not in paths:
                paths.append(v[:120])
        for r in local:
            for k in self.PATH_KEYS:
                v = r.call.args.get(k) if isinstance(r.call.args, dict) else None
                if isinstance(v, str) and v.strip() and v.strip() not in paths:
                    paths.append(v.strip()[:120])
        verified = self._persist(text, local, written)
        # BRIEF-A 1.2: the real absolute paths come first (the Decider and the reply use them)
        paths = [*verified, *[p for p in paths if p not in verified]]
        words = " ".join(str(text or "").split())[:140]
        line = words + (f" (files: {', '.join(paths[:5])})" if paths else "")
        try:
            from core.screen_decider import redact_text

            line = redact_text(line)
        except Exception:  # noqa: BLE001
            pass
        self.last = (line, self.clock())

    def _persist(self, text: str, local: list[Any], written: list[str]) -> list[str]:
        """BRIEF-A 2.3: verified paths of this job (tool args, paths in run_shell commands, files written) -> disk."""
        if self.records is None:
            return []
        try:
            from core.task_record import command_paths

            cand: list[str] = list(written)
            for r in local:
                args = r.call.args if isinstance(r.call.args, dict) else {}
                cwd = args.get("cwd") if isinstance(args.get("cwd"), str) else None
                for k in self.PATH_KEYS:
                    v = args.get(k)
                    if isinstance(v, str) and v.strip():
                        cand.append(v.strip())
                if isinstance(args.get("command"), str):
                    cand.extend(command_paths(args["command"], cwd))
            rec = self.records.add(" ".join(str(text or "").split())[:200], cand)
            return [str(p) for p in (rec or {}).get("paths", [])][:5]
        except Exception:  # noqa: BLE001 - a hint only
            return []

    def context(self) -> tuple[str, float] | None:
        if self.last is None or self.clock() - self.last[1] > self.ttl_s:
            return None
        return self.last


def wire_local_memo(screen: Any, memo: LocalJobMemo) -> None:
    """AMA-61: give the routing Decider the last local job and when the screen task was last active."""
    import time

    dec = getattr(screen, "decider", None)
    if dec is None:
        return
    dec.local_context = memo.context

    def screen_at() -> float:
        if screen.busy():
            return time.monotonic()
        return float(getattr(screen, "_last_end", 0.0) or 0.0)

    dec.context_at = screen_at


def brief_a_notes(meta: dict[str, Any] | None) -> list[str]:
    """BRIEF-A: a look-only turn answers from the attached screenshot / front text; an out-of-scope request gets
    one line plus a suggestion (no screen task)."""
    m = meta or {}
    out: list[str] = []
    if m.get("look_only"):
        from core.look_only import CURSOR_NOTE, LOOK_NOTE, TEXT_NOTE

        # BRIEF-B: the window's text itself is untrusted: read_state adds it as a data block, never as a directive
        out.append(TEXT_NOTE if m.get("front_text") else LOOK_NOTE)
        if m.get("under_mouse"):
            out.append(CURSOR_NOTE)
    if m.get("scope"):
        out.append(SCOPE_NOTE)
    return out


def local_turn_notes(screen: Any, text: str, meta: dict[str, Any] | None = None) -> list[str]:
    if (meta or {}).get("proactive") or screen is None:
        return []
    return [LOCAL_NOTE] if _decider_said_local(screen, text) else []


def build_local_tools(registry: Any, gate: Any, cfg: Any, *, emit: Callable[[str, dict[str, Any]], Any],
                      screen: Any = None, lock: Any = None, speak: Callable[[str], Any] | None = None,
                      log: Callable[[str], Any] = print) -> Any:  # fmt: skip
    """AMA-60: register run_shell / read_file / write_file / list_dir / download_file. Risky calls use this gate's
    confirm card (the same one as screen control's risky steps); the study-lock rules are screen control's LockGate."""
    from pathlib import Path

    from core.screen import LockGate, confirm_via_gate
    from core.tools.local import LocalTools, register_local_tools

    lock_gate = getattr(screen, "gate", None)
    if lock_gate is None:
        sc = getattr(cfg, "screen", None)
        paths = [Path(getattr(sc, "blocklist_file", "~/Library/Application Support/Amadeus/blocklist.yaml")).expanduser(),
                 Path.home() / "Developer" / "amadeus-app" / "blocklist.yaml"]  # fmt: skip
        lock_gate = LockGate(lock, paths)
    say = getattr(screen, "_say", None) if screen is not None else None
    tools = LocalTools(lock_gate=lock_gate, confirm=confirm_via_gate(gate, emit), speak=say or speak)
    register_local_tools(registry, tools)
    log("dialogue: local tools on (run_shell, read_file, write_file, list_dir, download_file)")
    return tools


def _decider_said_chat(screen: Any, text: str) -> bool:
    last = getattr(screen, "last_route", None)
    try:
        return (isinstance(last, tuple) and last[0] == (text or "").strip() and last[1].source in ("model", "speculative")
                and not last[1].screen)  # fmt: skip
    except AttributeError:
        return False


def screen_history_hide(user: str) -> bool:
    """LIVEFIX3: an older turn that asked for something on the Mac (its reply is not shown on a screen turn)."""
    from core.screen import match_screen_request

    return match_screen_request(user, recent=True)


class AfterTurn:
    """Runs on the turn thread after the reply:

    - keyword fallback (llm_actions `turn.finish`): a user turn in which no tool ran -> `match_intent`
      -> the same hub route, audited as `keyword_fallback`;
    - memory (memory_context.py): the turn is recorded (POST /memory/turn twin), and a deferred
      remember / forget request runs after the reply, its outcome said with the plugin's fixed line;
    - call opening (call_turn.py): an answered call's first turn reports its text and latency to
      LockFlow.opening (POST /lock/opening twin)."""

    def __init__(self, *, post: Callable[[str, dict[str, Any]], Any], gate: Any = None, memory: Any = None,
                 clock: Any = None, line: Callable[[str], str | None] | None = None,
                 speak: Callable[[str], Any] | None = None,
                 spawn: Callable[[Callable[[], Any]], Any] | None = None) -> None:  # fmt: skip
        self.post, self.gate, self.memory, self.clock = post, gate, memory, clock
        self.line, self.speak = line, speak
        self.spawn = spawn or (lambda fn: __import__("threading").Thread(target=fn, daemon=True).start())
        # V85S4 (voice.engine core): turn id -> ms to the first audio the core voice sent, or None
        self.first_audio: Callable[[str], int | None] | None = None
        self.audio_wait_s, self.audio_poll_s = 8.0, 0.1
        self.screen: Any = None  # SCREEN: keyword fallback for an explicit screen request the model ran no tool for
        self.turn_log: Callable[[str, Any, dict[str, Any]], Any] | None = None  # AMA-60: local-tool turn log
        self.local_memo: Any = None  # AMA-61: LocalJobMemo (the last local job, for the routing Decider)

    def __call__(self, text: str, res: Any, meta: dict[str, Any]) -> None:
        proactive = bool(meta.get("proactive"))
        ran = [r for r in res.tool_results if r.status not in ("invalid", "unknown", "rejected")]
        for step in (lambda: self._fallback(text, res, proactive, ran), lambda: self._memory(text, res, meta, ran),
                     lambda: self._call(res, meta),
                     lambda: self.turn_log(text, res, meta) if self.turn_log is not None else None,
                     lambda: self.local_memo.record(text, res, meta) if self.local_memo is not None else None):  # fmt: skip
            try:
                step()
            except Exception:  # noqa: BLE001 - one duty failing never stops the others
                pass

    def _fallback(self, text: str, res: Any, proactive: bool, ran: list[Any]) -> None:
        if proactive or ran or res.status not in ("done", "cancelled"):
            return
        from core.dialogue.speech_intents import match_intent
        from core.tools.migrated import FALLBACK_TOOLS, send_intent

        intent = match_intent(text)
        if not intent or intent.get("intent") not in FALLBACK_TOOLS:
            self._screen_fallback(text, res)
            return
        out = send_intent(self.post, intent)
        if self.gate is not None:
            self.gate.record(intent.get("intent"), {k: v for k, v in intent.items() if k != "intent"},
                             "keyword_fallback", "ok" if out.get("ok") else str(out.get("error") or out.get("status")),
                             res.turn_id)  # fmt: skip

    def _screen_fallback(self, text: str, res: Any) -> None:
        from core.screen import match_screen_request

        sc = self.screen
        if sc is None or not getattr(sc.cfg, "enabled", False) or sc.busy():
            return
        routed = getattr(sc, "routed_recently", None)
        if (callable(routed) and routed(text) is True) or _decider_said_chat(sc, text):
            return  # NATIVE1: the Decider already ran it, or its model said chat
        if not match_screen_request(text, recent=_recent(sc)):  # LIVEFIX3: a next step right after a task counts
            return

        def run() -> None:
            out = sc.run_and_report(text)  # FIX: the done / failed line only after the task has finished
            if self.gate is not None:
                self.gate.record("screen_task", {"instruction": text[:200]}, "keyword_fallback",
                                 "ok" if out.get("ok") else str(out.get("refused") or out.get("error") or "error"),
                                 res.turn_id)  # fmt: skip

        self.spawn(run)

    def _memory(self, text: str, res: Any, meta: dict[str, Any], ran: list[Any]) -> None:
        if self.memory is None or res.status != "done":
            return
        proactive = bool(meta.get("proactive"))
        self.memory.turn({"user": "" if proactive else text, "reply": res.reply, "proactive": proactive})
        used_tool = any(r.call.name.startswith("memory_") for r in ran)
        if not meta.get("memory_deferred") or used_tool or not callable(getattr(self.memory, "run_deferred", None)):
            return

        def run() -> None:
            out = self.memory.run_deferred({"text": text, "turn_id": res.turn_id})
            outcome = out.get("outcome") if isinstance(out, dict) else None
            if not outcome:
                return
            key = MEMORY_LINE_KEYS.get(str(outcome))
            said = None
            for k in (f"memory_{outcome}", key):
                said = self.line(k) if self.line and k else None
                if said:
                    break
            if said and self.speak is not None:
                self.speak(said)

        self.spawn(run)

    def _call(self, res: Any, meta: dict[str, Any]) -> None:
        if not meta.get("proactive") or meta.get("opening_reported"):
            return  # the client reports the opening itself, with audio latency
        call = meta.get("call")
        if not isinstance(call, dict):
            if meta.get("lock_check"):  # lock_context.report_opening twin: a checked call note, no call data
                self.post("lock/opening", {"text": res.reply[:1500], "check": meta["lock_check"]})
            return
        ms = None
        if res.first_delta_at is not None and res.started_at is not None:
            ms = int((res.first_delta_at - res.started_at).total_seconds() * 1000)
        body = {"reason": call["reason"], "text": res.reply[:1500],
                "greeting": bool(call.get("greeting")), "greeting_ms": None,
                "first_token_ms": ms, "first_audio_ms": None,
                "from": "answer" if call.get("answered_at") else "signal",
                "interrupted": res.status == "cancelled"}  # fmt: skip
        audio = self.first_audio
        if audio is None or res.status == "cancelled":
            self.post("lock/opening", body)
            return

        def report() -> None:  # V85S4: wait (bounded) for the core voice's first audio of this turn
            import time

            waited = 0.0
            while waited < self.audio_wait_s:
                got = audio(res.turn_id)
                if got is not None:
                    body["first_audio_ms"] = (ms or 0) + got  # model start -> first delta -> first audio
                    break
                time.sleep(self.audio_poll_s)
                waited += self.audio_poll_s
            self.post("lock/opening", body)

        self.spawn(report)


def fixed_lock_lines() -> list[str]:
    """LANG: the lock flow's fixed lines (templates filled with sample values; numbers are cached as {n0})."""
    from core import lines

    return [line for key, line in zip(lines.NEUTRAL, lines.samples(), strict=True) if not key.startswith("study_")]


def configured_default_persona(cfg: Any, persona: Any) -> Any:
    """CORE83FINAL: the default persona (no plugin) with the config's reply language (dialogue.reply_language,
    else context.reply_language), subtitle marker / language and fixed lines. A plugin brings its own."""
    from dataclasses import replace

    d = cfg.dialogue
    ctx = getattr(cfg, "context", None)
    ctx_lang = ctx.reply_language if ctx is not None and "reply_language" in ctx.model_fields_set else None
    lang = d.reply_language or ctx_lang or persona.reply_language  # context.reply_language only if set in the file
    lines = dict(persona.lines)
    for key, variants in (d.lines or {}).items():
        kept = tuple(v for v in variants if isinstance(v, str) and v.strip()
                     and (not d.subtitle_marker or d.subtitle_marker in v))  # fmt: skip
        if kept:
            lines[key] = kept
    return replace(persona, reply_language=lang, subtitle_marker=d.subtitle_marker or persona.subtitle_marker,
                   subtitle_language=d.subtitle_language or persona.subtitle_language, lines=lines)  # fmt: skip


def plugin_manager(cfg: Any, is_idle: Callable[[], bool], log: Callable[[str], Any] = print) -> Any:
    """The PluginManager for both engines: plugins_dir, then the git-ignored local folder (UI84S2). Its active plugin and
    the user's grants are those of <state_dir>/plugin.json; the core's fixed lines are said in its words from now on."""
    from core import lines
    from core.plugins.loader import PluginManager, default_persona
    from core.plugins.state import PluginStore

    d = cfg.dialogue
    local = getattr(d, "local_plugins_dir", None)
    extra = (cfg.resolve(local),) if local else ()
    folder = cfg.paths.persona_dir
    modules = getattr(getattr(cfg, "plugins", None), "modules", None)
    store = PluginStore(Path(cfg.resolve(cfg.paths.state_dir)) / "plugin.json",
                        modules=modules.model_dump() if modules is not None else None)  # fmt: skip
    manager = PluginManager(d.plugins_dir, configured_default_persona(cfg, default_persona(cfg.resolve(folder) if folder else None)),
                            active_id=d.plugin, is_idle=is_idle, log=log, extra_dirs=extra, store=store)  # fmt: skip
    lines.set_source(manager.line, manager.subtitle_marker)
    return manager


class TeachingChoice:
    """Who teaches, and how long a local CLI thinks first: the switcher beside the microphone (GET / POST
    /api/teaching-model) and Settings > Teaching model. Applied to the running loop at once and kept in
    `<state_dir>/teaching_model.json`, which wins over the config file."""

    GENERATION = ("local-cli:claude/opus", "medium")   # writes a new topic list, unless the user picks another
    GENERATION_TIMEOUT_S = 300.0                       # a whole list in one answer, with more thinking than a lesson
    MODELS = (("local-cli:claude/sonnet", "Claude Sonnet"), ("local-cli:claude/opus", "Claude Opus"),
              ("local-cli:claude/haiku", "Claude Haiku"), ("local-cli:codex/gpt-6.2-astra", "Codex 6.2 Astra"))  # fmt: skip

    def __init__(self, cfg: Any, loop: Any, build: Callable[[], tuple[Any, Any]], log: Callable[[str], Any] = print) -> None:
        self.cfg, self.loop, self.build, self.log = cfg, loop, build, log
        self._lock = threading.Lock()
        self._checking = threading.Lock()
        self._api = ""   # the API model in use before a local CLI was chosen here

    @staticmethod
    def _file(cfg: Any) -> Path:
        return Path(cfg.resolve(cfg.paths.state_dir)) / "teaching_model.json"

    @classmethod
    def restore(cls, cfg: Any) -> None:
        """The last choice, before the first client is built. A missing or broken file changes nothing."""
        try:
            data = json.loads(cls._file(cfg).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        spec, effort = data.get("model"), data.get("effort")
        if isinstance(spec, str) and spec.strip():
            try:
                if local_cli.is_local(spec):
                    local_cli.parse_spec(spec)
                cfg.dialogue.teaching_model = spec
            except ValueError:
                pass
        if effort in local_cli.EFFORTS:
            cfg.dialogue.teaching_effort = effort

    def _save(self) -> None:
        path = self._file(self.cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        d = self.cfg.dialogue
        tmp.write_text(json.dumps({"model": d.teaching_model, "effort": d.teaching_effort}), encoding="utf-8")
        tmp.replace(path)

    def warm(self, _state: Any = None) -> None:
        """A local CLI starts its process now, with the prompt every lesson begins with. Never raises, never waits."""
        start = getattr(self.loop.teach_llm, "warm", None)
        if not callable(start):
            return
        try:
            start(head_text(self.loop.builder.teaching_head(), 2))
        except Exception as exc:  # noqa: BLE001 - the first lesson then starts it
            self.log(f"dialogue: teaching worker not started ahead ({type(exc).__name__})")

    def _spec(self) -> str:
        """The model in use, a CLI's default model by its name (local-cli:claude = local-cli:claude/sonnet)."""
        spec = (self.cfg.dialogue.teaching_model or "").strip()
        try:
            kind, model = local_cli.parse_spec(spec)
        except ValueError:
            return self._api_spec()
        return f"{local_cli.PREFIX}{kind}" + (f"/{model}" if model else "")

    def _now(self) -> str:
        spec = self._spec()
        return local_cli.parse_spec(spec)[0] if local_cli.is_local(spec) else "openrouter"

    def _api_spec(self) -> str:
        spec = (self.cfg.dialogue.teaching_model or "").strip()
        return spec if spec and not local_cli.is_local(spec) else self._api or self.cfg.dialogue.teaching_fallback_model

    def _path(self, kind: str) -> str:
        return self.cfg.dialogue.teaching_cli_paths.get(kind, "")

    def _status(self, kind: str) -> str:
        return local_cli.cli_status(kind, self._path(kind))

    def check(self) -> None:
        """Ask the CLIs in the background whether they are signed in (an answer is good for a minute)."""

        def run() -> None:
            if self._checking.acquire(blocking=False):
                try:
                    for kind in local_cli.KINDS:
                        self._status(kind)
                finally:
                    self._checking.release()

        threading.Thread(target=run, daemon=True, name="teaching-status").start()

    def get(self) -> dict[str, Any]:
        options = [{"id": "openrouter", "model": self._api_spec().rsplit("/", 1)[-1], "status": local_cli.READY}]
        options += [{"id": k, "status": self._status(k)} for k in local_cli.KINDS]
        return {"ok": True, "model": self._now(), "options": options,
                "beats": bool(getattr(self.cfg.dialogue, "teaching_beats", False))}   # the page: tray and column, or none

    def switcher(self) -> dict[str, Any]:
        """Answers at once: a status is the last one known, "" = not checked yet."""
        self.check()
        known = {k: local_cli.known_status(k, self._path(k)) for k in local_cli.KINDS}
        return {"ok": True, "model": self._spec(), "effort": self.cfg.dialogue.teaching_effort, "efforts": list(local_cli.EFFORTS),
                "generation": dict(zip(("model", "effort"), self._generation(), strict=True)),
                "models": [{"id": s, "name": n, "status": known[local_cli.parse_spec(s)[0]]} for s, n in self.MODELS]}  # fmt: skip

    def _generation(self) -> tuple[str, str]:
        """The default for a new topic list; the teaching model where that CLI cannot be used."""
        model, effort = self.GENERATION
        kind = local_cli.parse_spec(model)[0]
        if local_cli.known_status(kind, self._path(kind)) in (local_cli.MISSING, local_cli.SIGNED_OUT):
            return self._spec(), self.cfg.dialogue.teaching_effort
        return model, effort

    def generation(self, model: Any = None, effort: Any = None) -> tuple[str, str, list[Any]]:
        """Who writes a topic list: (model, effort, clients). Only a model of the switcher, or the one that teaches now.
        Behind it stand the teaching models, as for a lesson."""
        spec, level = self._generation()
        if model is not None:
            if model not in [*(s for s, _ in self.MODELS), self._spec()]:
                raise ValueError("unknown model")
            spec = model
        if effort is not None:
            if effort not in local_cli.EFFORTS:
                raise ValueError("effort must be low, medium or high")
            level = effort
        behind = [self.loop.teach_llm, getattr(self.loop, "teach_fallback", None), getattr(self.loop, "llm", None)]
        first = [local_cli.LocalCliProvider(spec, timeout_s=self.GENERATION_TIMEOUT_S, path=self._path(local_cli.parse_spec(spec)[0]),
                                            effort=level, log=self.log)] if local_cli.is_local(spec) else []  # fmt: skip
        return spec, level, [*first, *(c for c in dict.fromkeys(behind) if c is not None)]

    def set(self, want: Any) -> tuple[int, dict[str, Any]]:
        """Settings: a kind of teacher. The one that is in use already keeps its model."""
        if want not in ("openrouter", *local_cli.KINDS):
            return 400, {"ok": False, "error": "model must be openrouter, claude or codex"}
        spec = None
        if want != self._now():
            spec = self._api_spec() if want == "openrouter" else next(s for s, _ in self.MODELS if local_cli.parse_spec(s)[0] == want)
        code, out = self._apply(spec, None)
        return code, {**self.get(), **out} if code == 200 else out

    def switch(self, model: Any = None, effort: Any = None) -> tuple[int, dict[str, Any]]:
        if model is None and effort is None:
            return 400, {"ok": False, "error": "model or effort required"}
        if model is not None and model not in [s for s, _ in self.MODELS]:
            return 400, {"ok": False, "error": "unknown model"}
        if effort is not None and effort not in local_cli.EFFORTS:
            return 400, {"ok": False, "error": "effort must be low, medium or high"}
        code, out = self._apply(model, effort)
        return code, {**self.switcher(), **out} if code == 200 else out

    def _apply(self, model: str | None, effort: str | None) -> tuple[int, dict[str, Any]]:
        """Build the new client, keep the choice, then swap: the next turn uses it. The old CLI processes end (a turn that
        is running finishes first)."""
        with self._lock:
            d = self.cfg.dialogue
            before = d.teaching_model, d.teaching_effort
            model = model if model and model != self._spec() else None
            effort = effort if effort != d.teaching_effort else None
            if model is None and effort is None:
                return 200, {"changed": False}
            if model and local_cli.is_local(model) and (state := self._status(local_cli.parse_spec(model)[0])) != local_cli.READY:
                return 409, {"ok": False, "error": state}
            api = self._api_spec()
            d.teaching_model, d.teaching_effort = model or before[0], effort or before[1]
            try:
                clients = self.build()
                self._save()
            except (OSError, ValueError) as exc:
                d.teaching_model, d.teaching_effort = before
                self.log(f"dialogue: teaching model not saved ({type(exc).__name__})")
                return 500, {"ok": False, "error": "not saved"}
            self._api = api
            old = self.loop.teach_llm
            self.loop.teach_llm, self.loop.teach_fallback = clients
            if callable(getattr(old, "end_topic", None)):   # a local CLI: its processes end
                old.close()
            self.warm()
            self.log(f"dialogue: teaching model {d.teaching_model}, effort {d.teaching_effort}")
        return 200, {"changed": True}


def build_dialogue_service(cfg: Any, clock: Clock, hub: Any, dispatcher: Any, *, memory: Any = None,
                           env: Any = None, clients: tuple[Any, Any] | None = None,
                           log: Callable[[str], Any] = print, lock: Any = None,
                           speak: Callable[[str], Any] | None = None, screen: Any = None,
                           plugins: Any = None) -> DialogueService:  # fmt: skip
    """Everything the core engine needs, or a disabled service. 
    `plugins` = the manager the proactive pipeline has already; None = one of its own.
    CORE83S3: `lock` (LockFlow) backs start_study_lock; `speak` (the output sink) says fixed lines."""
    d = cfg.dialogue
    from core.dialogue.context import ContextReaders, DialogueContextBuilder
    from core.dialogue.loop import DialogueLoop, build_dialogue_clients, default_window
    from core.tools.migrated import lock_starter
    from core.tools.permissions import PermissionGate
    from core.tools.registry import build_default_registry

    readers = ContextReaders.from_hub(hub, clock, cfg.tz, memory=getattr(memory, "block", None),
                                      memory_context=getattr(memory, "context", None), migrated=True)  # fmt: skip

    def busy() -> bool:
        if hub.snapshot().get("ringing"):
            return True
        lock = readers.lock() if readers.lock else None
        return isinstance(lock, dict) and lock.get("phase") not in (None, "idle")

    service = DialogueService("core", busy=busy, publish=hub.publish, lock_reply=lock_reply_hook(hub._post, hub._get))

    def card_open() -> bool:  # SELECT-ASK V2
        from core.lock import CARD_PHASES

        lock = readers.lock() if readers.lock else None
        return bool(hub.snapshot().get("ringing")) or (isinstance(lock, dict) and lock.get("phase") in CARD_PHASES)

    service.card_open = card_open  # type: ignore[attr-defined]
    if plugins is None:
        plugins = plugin_manager(cfg, service.is_idle, log)
    plugins.is_idle = service.is_idle
    service.allowed = plugins.allowed
    try:
        chat, tool = clients or build_dialogue_clients(cfg, env)
    except Exception as exc:  # noqa: BLE001 - ConfigError, MissingAPIKeyError: report, keep the hub up
        service.reason = f"model not configured ({type(exc).__name__})"
        log(f"dialogue: engine core but {service.reason}; /turn and /chat answer 503")
        return service.attach(None, plugins)  # UI84S1: plugin list / switch / theme still work without a model
    registry = build_default_registry(dispatcher, read_state=lambda: dict(readers.read_state()),
                                      start_study_lock=lock_starter(lock) if lock is not None else None,
                                      hub_post=hub._post, hub_get=hub._get, memory=memory)  # fmt: skip
    gate = PermissionGate(registry, dispatcher.audit, clock, confirm_timeout_s=d.confirm_timeout_s)
    local_tools: Any = None
    if getattr(d, "local_tools", True):  # AMA-60: local shell / file / download tools (per-call checks in code)
        try:
            local_tools = build_local_tools(registry, gate, cfg, emit=service.emit, screen=screen, lock=lock,
                                            speak=speak, log=log)  # fmt: skip
        except Exception as exc:  # noqa: BLE001 - the dialogue still works without them
            log(f"dialogue: local tools off ({type(exc).__name__})")
    if screen is not None:  # BRIEF-B: accessibility tree, local OCR, element under the cursor
        try:
            from core.screen_read import install

            service.reader = install(registry, cfg, screen, getattr(local_tools, "lock_gate", None), log=log)
        except Exception as exc:  # noqa: BLE001 - questions then use a screenshot
            log(f"dialogue: screen reader off ({type(exc).__name__})")
    if screen is not None:  # SCREEN: screen_task / screen_stop; risky steps use this gate's confirm card
        from core.screen import confirm_via_gate, register_screen_tools

        register_screen_tools(registry, screen)
        screen.confirm_fn = confirm_via_gate(gate, service.emit)
        service.screen = screen  # type: ignore[attr-defined]
    from core import language

    # LANG: every turn takes the current voice / subtitle language (POST /settings/language) on top of the persona
    builder = DialogueContextBuilder(language.persona_source(plugins.active_persona, fallback_marker=d.subtitle_marker))
    builder.beats = d.teaching_beats
    builder.history_marker_source = plugins.subtitle_marker  # type: ignore[attr-defined]
    if clients is None:  # real model clients only (tests pass their own fakes and keep the cache untouched)
        language.set_translator(language.llm_translator(tool))  # fixed lines: a missing language, translated once

    def line(key: str) -> str | None:  # LANG: fixed lines in the current languages (cache only: never waits)
        text = plugins.line(key)
        return language.localize_line(text, plugins.subtitle_marker(), allow_call=False) if text else text

    def warm(_state: Any = None) -> None:
        lines = [v for vs in dict(getattr(plugins.active_persona(), "lines", {}) or {}).values() for v in vs]
        language.warm_lines([*lines, *fixed_lock_lines()], plugins.subtitle_marker(), log=log)

    if clients is None:
        language.current().on_change.append(warm)
        service.on_switch = warm
        warm()
    read_state: Any = readers.read_state
    if screen is not None:  # FIX: an explicit screen request: the reply must not say it is done before screen_task ran
        def read_state(text: str = "", meta: dict[str, Any] | None = None) -> Any:
            st = readers.read_state(text, meta)
            if hasattr(st, "directives"):  # LIVEFIX3: app instructions after the history, not a data block
                notes = screen_turn_notes(screen, text, meta)
                st.directives.extend(notes)
                local = local_turn_notes(screen, text, meta)
                st.directives.extend(local)  # AMA-60
                st.local_job = bool(local)  # AMA-61: tool rounds of this turn use the slim prompt
                memo = getattr(after, "local_memo", None)
                last = memo.context() if local and memo is not None else None
                if last and hasattr(st, "extras"):  # AMA-61: the earlier local job's words and files ("that script")
                    st.extras.append(("local_job", "Earlier local job: " + last[0]))
                if notes:  # earlier screen requests keep their words, not their (possibly refusing) replies
                    st.hide_reply = screen_history_hide
                st.directives.extend(brief_a_notes(meta))  # BRIEF-A 1.1 / 1.6
                if hasattr(st, "tool_only"):  # BRIEF-B: not needed any more once the tools have run
                    st.tool_only.update((LOCAL_NOTE, "local_job", "task_record"))
                if (meta or {}).get("front_text") and hasattr(st, "extras"):  # BRIEF-B tier 3
                    st.extras.append(("front_window", str(meta["front_text"])[:4000]))
                if (meta or {}).get("under_mouse") and hasattr(st, "extras"):
                    st.extras.append(("under_mouse", str(meta["under_mouse"])))
                recs = getattr(service, "records", None)
                if local and recs is not None and hasattr(st, "extras"):  # BRIEF-A 1.2: verified paths on disk
                    try:
                        hint = recs.hint(3)
                    except Exception:  # noqa: BLE001
                        hint = ""
                    if hint:
                        st.extras.append(("task_record", "Recent local jobs (verified paths): " + hint))
            return st

        read_state.wants_turn = True  # type: ignore[attr-defined]
    after = AfterTurn(post=hub._post, gate=gate, memory=memory, clock=clock, line=line, speak=speak)
    after.screen = screen  # SCREEN
    after.local_memo = LocalJobMemo(files=getattr(local_tools, "recent_files", None))  # AMA-61: follow-ups stay local
    guards = getattr(getattr(cfg, "screen", None), "guards", None)
    if guards is not None and guards.task_record:  # BRIEF-A 2.3: persistent task record under data/state
        try:
            from core.task_record import TaskRecordStore

            store = TaskRecordStore(cfg.resolve(cfg.paths.data_dir) / "state" / "task_records.json")
            service.records = store  # type: ignore[attr-defined]
            after.local_memo.records = store
            if local_tools is not None:
                local_tools.records = store
        except Exception as exc:  # noqa: BLE001
            log(f"dialogue: task record off ({type(exc).__name__})")
    if local_tools is not None and guards is not None:
        local_tools.utterance_language = guards.utterance_language
    if screen is not None and guards is not None and getattr(screen, "decider", None) is not None:
        screen.decider.drop_stale_screen = guards.local_followup
    if screen is not None:
        try:
            wire_local_memo(screen, after.local_memo)
        except Exception as exc:  # noqa: BLE001 - routing still works without the hint
            log(f"dialogue: local job hint off ({type(exc).__name__})")
    try:  # AMA-60: per local-tool turn: latency, summed tokens, tool names -> data/audit/local_tools.jsonl
        from core.tools.local import LocalTurnLog

        after.turn_log = LocalTurnLog(cfg.resolve(cfg.paths.audit_file).parent / "local_tools.jsonl", clock)
    except Exception as exc:  # noqa: BLE001 - logging only
        log(f"dialogue: local tool log off ({type(exc).__name__})")
    loop = DialogueLoop(chat, gate, builder, clock, tool_llm=tool, window=default_window(cfg, clock),
                        emit=service.emit, memory_reader=readers.read_memory, state_reader=read_state,
                        on_exchange=None, after_turn=after, max_tool_rounds=d.max_tool_rounds,
                        model_timeout_s=d.model_timeout_s, line_source=line,
                        marker_source=plugins.subtitle_marker)  # fmt: skip
    loop.teach_llm = chat
    if clients is None:
        TeachingChoice.restore(cfg)
        loop.teach_llm, loop.teach_fallback = teaching_clients(cfg, env, chat, log)
        service.teaching = TeachingChoice(cfg, loop, lambda: teaching_clients(cfg, env, chat, log), log)
        service.teaching.warm()
        service.teaching.check()
        language.current().on_change.append(service.teaching.warm)   # another voice language = another prompt
    loop.teach_max_tokens, loop.teach_timeout_s = d.teaching_max_tokens, d.teaching_timeout_s
    service.judge = getattr(screen, "decider", None)
    if service.judge is None and clients is None:
        try:  # no screen control here: the same small Decider, only for this question
            from core.screen_decider import FastDecider, build_decider_client

            fd = cfg.screen.fast_decider
            if fd.enabled:
                service.judge = FastDecider(build_decider_client(fd, cfg.resolve(cfg.llm.config_file), env),
                                            timeout_s=fd.timeout_s, max_tokens=fd.max_tokens, log=log)  # fmt: skip
        except Exception as exc:  # noqa: BLE001 - every turn stays on the dialogue model
            log(f"dialogue: teaching route off ({type(exc).__name__})")
    if service.judge is not None:
        service.judge.lesson, service.judge.lesson_at = service._open_topic, service._open_at
        if clients is None:
            service.judge.backup = chat   # the routing model refuses (rate limit): the dialogue model reads the words once
    if guards is not None:
        loop.local_trim = guards.local_prompt_trim  # BRIEF-B part 4
    if screen is not None and callable(getattr(screen, "reply_guard", None)):
        loop.reply_guard = screen.reply_guard  # SKYDIVE-FIX: never "already done" before the screen result
    try:  # SPEEDFIX: dialogue model tokens per call (batch_id "dialogue") in llm_usage.jsonl
        loop.usage_sink = dialogue_usage_sink(cfg.resolve(cfg.paths.audit_file), clock)
    except Exception as exc:  # noqa: BLE001 - logging only
        log(f"dialogue: token log off ({type(exc).__name__})")
    # the teaching model of the moment, then the one behind it, then the dialogue model
    service.curriculum = CurriculumService(
        cfg.resolve(cfg.paths.data_dir) / "curricula",
        lambda: [c for c in dict.fromkeys((loop.teach_llm, getattr(loop, "teach_fallback", None), chat)) if c is not None],
        searcher=Searcher(batch=lambda q: claude_search(q, lambda: d.teaching_cli_paths.get("claude", ""))), log=log,
        models=service.teaching.generation if service.teaching is not None else None)  # fmt: skip
    if cfg.board.enabled:   # OPEN-BOARD: the shared whiteboard; its sessions follow the data folder
        from core.board.course import Course
        from core.board.render import SCHEMA, TOOL
        from core.board.service import BoardService, board_client
        from core.tools.registry import Tier

        service.board = BoardService(
            cfg.resolve(cfg.paths.data_dir) / "board", cfg.board,
            board_client(cfg, env, chat, log) if clients is None else lambda: chat,
            lambda: [c for c in dict.fromkeys((getattr(loop, "teach_fallback", None), chat)) if c is not None],
            language=lambda: language.NAMES[language.current().get()["subtitle"]], log=log)  # fmt: skip
        service.board.course = Course(service.curriculum)
        if clients is None:
            service.board.make_marker = board_client(cfg, env, chat, log, timeout_s=max(120.0, cfg.board.timeout_s))
        registry.register("board_render", description=TOOL, schema=SCHEMA, tier=Tier.READ_ONLY, handler=service.board.tool)
    if cfg.competitive.enabled:   # COMPETITIVE: matches; while one runs its guard stands before every way to the tutor
        from core.competitive.service import CompetitiveService

        service.competitive = CompetitiveService(
            cfg.resolve(cfg.paths.data_dir) / "competitive", cfg.competitive, service.curriculum.clients, curricula=service.curriculum,
            tz=lambda: cfg.tz, judges=lambda: [c for c in dict.fromkeys((chat, getattr(loop, "teach_fallback", None))) if c is not None], log=log)  # fmt: skip
        service.curriculum.guard = service.competitive.guard
        if service.board is not None:
            service.board.guard = service.competitive.guard
    service.attach(loop, plugins)
    log(f"dialogue: engine core (model {chat.model}, tool model {tool.model}, teaching model {loop.teach_llm.model}, "
        f"persona {plugins.active.id})")  # fmt: skip
    return service
