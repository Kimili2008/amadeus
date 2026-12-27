"""Long-lived CLI processes behind `local_cli.LocalCliProvider`: no cold start for each teaching turn.

- `ClaudeWorker`: one `claude --print` process with stream-json on both pipes = one conversation. A new topic takes a new
  process, so the pool keeps one started in advance (`warm`).
- `CodexServer`: one `codex app-server` (JSON-RPC, one object per line). A conversation is a thread; a new topic takes a
  new thread on the same process.

Both run in an empty folder with a short environment (no API key, see `local_cli.child_env`), under a small guard that
ends them when the core is gone (killed, or stopped by SIGTERM, which skips `atexit`). `shutdown_all` ends them on a normal
exit. A turn that is cancelled, times out or fails never leaves a conversation that would be used again. Errors are
`LocalCliError`s that never quote the CLI's output.
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.llm.base import ChatMessage, Usage

POLL_S = 0.05            # how soon a cancelled turn is noticed
START_LIMIT_S = 8.0      # the app-server's handshake
MAX_TURNS = 24           # then the next follow-up starts a fresh conversation (the context would only grow)
STEP_LABEL = "context.lesson_step"
EFFORT = "medium"        # reasoning of a teaching turn, unless the caller says otherwise (dialogue.teaching_effort)

# argv: core pid, work folder, the CLI and its arguments. It leads the process group, so killpg ends both.
_GUARD = """
import os, shutil, signal, subprocess, sys, time
core, folder = int(sys.argv[1]), sys.argv[2]
p = subprocess.Popen(sys.argv[3:])
def end(*_):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    p.terminate()
    try:
        p.wait(2)
    except subprocess.TimeoutExpired:
        p.kill()
    shutil.rmtree(folder, ignore_errors=True)
    os._exit(143)
signal.signal(signal.SIGTERM, end)
while True:
    try:
        code = p.wait(0.5)
        break
    except subprocess.TimeoutExpired:
        if os.getppid() != core:
            end()
sys.exit(code if code >= 0 else 128 - code)
"""


class Cancelled(Exception):
    """The user spoke over the turn: not an error of the CLI."""


@dataclass(frozen=True)
class Session:
    """What a teaching turn belongs to. `topic` = this turn's own words; `about` = the open lesson it asks about (None =
    a new lesson). The first `head` messages never change between turns, so a worker can be started with them."""

    topic: str = ""
    about: str | None = None
    head: int = 2
    pictures: bool = False      # OPEN-BOARD: the pictures of the last message go to the kept process (Claude), not to a run of their own


def topic_key(text: Any) -> str:
    """The lesson's title as the page shows and returns it (voice_bridge.beats_event)."""
    return " ".join(text.split())[:120].strip() if isinstance(text, str) else ""


def head_text(messages: list[ChatMessage], head: int) -> str:
    return "\n\n".join(m.content for m in messages[:head] if m.role == "system")


def turn_text(messages: list[ChatMessage], head: int, seen: set[str]) -> str:
    """One user message for a conversation that has already had what is in `seen` (which this call extends): the notes and
    earlier turns that are new to it, the step on the page, and the user's words."""
    rest = messages[head:]
    notes: list[str] = []
    talk: list[str] = []
    known = False           # the user's words of this earlier turn are known: so is the reply to them
    for m in rest[:-1]:
        if m.role == "system":
            if STEP_LABEL in m.content or m.content not in seen:
                notes.append(m.content)
            seen.add(m.content)
            continue
        if m.role == "user":
            known = m.content in seen
            seen.add(m.content)
        if not known:
            talk.append(f"{'User' if m.role == 'user' else 'You'}: {m.content}")
    last = rest[-1].content if rest else ""
    seen.add(last)
    parts = []
    if talk:
        parts.append("<conversation_so_far>\n" + "\n\n".join(talk) + "\n</conversation_so_far>")
    parts += notes
    parts.append(f"Reply to this new message only:\n{last}" if parts else last)
    return "\n\n".join(parts)


# --- the process ---------------------------------------------------------------------------------------------------------

_live: weakref.WeakSet[JsonProcess] = weakref.WeakSet()


class JsonProcess:
    """A child that reads and writes one JSON object per line."""

    def __init__(self, name: str, make_argv: Callable[[Path], list[str]], env: dict[str, str]) -> None:
        from core.llm.providers.local_cli import LocalCliError

        self.name = name
        self.error = LocalCliError
        self.folder = Path(tempfile.mkdtemp(prefix="amadeus-cli-"))
        work = self.folder / "work"
        work.mkdir()
        self._q: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._write = threading.Lock()
        self._stopped = False
        try:
            guard = [sys.executable, "-I", "-S", "-c", _GUARD, str(os.getpid()), str(self.folder)]
            self.proc = subprocess.Popen([*guard, *make_argv(self.folder)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, env=env, cwd=work, start_new_session=True)  # fmt: skip
        except OSError as exc:
            shutil.rmtree(self.folder, ignore_errors=True)
            raise LocalCliError(f"{name} CLI: could not start ({type(exc).__name__})") from None
        _live.add(self)
        threading.Thread(target=self._read, daemon=True, name=f"{name}-worker-out").start()

    @property
    def pid(self) -> int:
        return self.proc.pid

    @property
    def alive(self) -> bool:
        return not self._stopped and self.proc.poll() is None

    def _read(self) -> None:
        out = self.proc.stdout
        try:
            for line in out or ():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    self._q.put(item)
        except (OSError, ValueError):
            pass
        self._q.put(None)

    def send(self, item: dict[str, Any]) -> None:
        try:
            with self._write:
                assert self.proc.stdin is not None
                self.proc.stdin.write(json.dumps(item).encode("ascii") + b"\n")
                self.proc.stdin.flush()
        except (OSError, ValueError):
            raise self.error(f"{self.name} CLI: the worker is gone") from None

    def next(self, deadline: float, limit_s: float, cancelled: Callable[[], bool]) -> dict[str, Any]:
        while True:
            if cancelled():
                raise Cancelled
            left = deadline - time.monotonic()
            if left <= 0:
                raise self.error(f"{self.name} CLI: no answer in {limit_s:g} s")
            try:
                item = self._q.get(timeout=min(POLL_S, left))
            except queue.Empty:
                continue
            if item is None:
                self._q.put(None)
                try:
                    code: Any = self.proc.wait(1)
                except subprocess.TimeoutExpired:
                    code = "?"
                raise self.error(f"{self.name} CLI: the worker ended (exit code {code})")
            return item

    def stop(self, wait: bool = False) -> None:
        """Ends the process group: SIGTERM, then SIGKILL. Returns at once unless `wait`."""
        if self._stopped and not wait:
            return
        first, self._stopped = not self._stopped, True

        def end() -> None:
            if first and self.proc.poll() is None:
                self._signal(signal.SIGTERM)
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                pass
            self._signal(signal.SIGKILL)     # whatever is left of the group
            try:
                self.proc.wait(1)
            except subprocess.TimeoutExpired:
                pass
            try:
                if self.proc.stdin is not None:
                    self.proc.stdin.close()
            except (OSError, ValueError):
                pass
            shutil.rmtree(self.folder, ignore_errors=True)
            _live.discard(self)

        if wait:
            end()
        else:
            threading.Thread(target=end, daemon=True, name=f"{self.name}-worker-stop").start()

    def _signal(self, sig: int) -> None:
        try:
            os.killpg(self.proc.pid, sig)
        except OSError:
            pass


def shutdown_all() -> None:
    """Every worker of this process, on exit."""
    todo = list(_live)
    ends = [threading.Thread(target=p.stop, args=(True,), daemon=True) for p in todo]
    for t in ends:
        t.start()
    for t in ends:
        t.join(6)


atexit.register(shutdown_all)


# --- Claude ----------------------------------------------------------------------------------------------------------------

class ClaudeWorker:
    """One conversation: the system prompt and the effort are fixed when the process starts."""

    def __init__(self, exe: str, model: str, system: str, env: dict[str, str], effort: str = EFFORT) -> None:
        from core.llm.providers.local_cli import claude_args

        def argv(folder: Path) -> list[str]:
            path = folder / "system.txt"
            path.write_text(system or "Answer the user.", encoding="utf-8")
            return [exe, *claude_args(model, path, effort), "--input-format", "stream-json", "--output-format", "stream-json",
                    "--verbose", "--include-partial-messages"]  # fmt: skip

        self.system = system
        self.proc = JsonProcess("claude", argv, env)
        self.seen: set[str] = set()
        self.turns = 0

    @property
    def alive(self) -> bool:
        return self.proc.alive

    def turn(self, text: str, push: Callable[[str], Any], limit_s: float,
             cancelled: Callable[[], bool], images: tuple[str, ...] = ()) -> tuple[str, Usage, str]:  # fmt: skip
        from core.llm.providers.local_cli import LocalCliError, parse_claude

        deadline = time.monotonic() + limit_s
        self.turns += 1
        blocks: list[dict[str, Any]] = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": i}}
                                        for i in images]  # fmt: skip
        self.proc.send({"type": "user", "message": {"role": "user", "content": [*blocks, {"type": "text", "text": text}]}})
        got: list[str] = []
        while True:
            item = self.proc.next(deadline, limit_s, cancelled)
            kind = item.get("type")
            if kind == "stream_event":
                event = item.get("event")
                delta = event.get("delta") if isinstance(event, dict) else None
                piece = delta.get("text") if isinstance(delta, dict) and delta.get("type") == "text_delta" else None
                if isinstance(piece, str) and piece:
                    got.append(piece)
                    push(piece)
                else:
                    push("")        # thinking: no text yet, but the caller hears that it is alive
            elif kind == "result":
                try:
                    whole, usage = parse_claude(json.dumps(item))
                except LocalCliError as exc:
                    raise LocalCliError(f"claude CLI: {exc}") from None
                if not got and whole:       # a CLI without partial messages
                    push(whole)
                return "".join(got) or whole, usage, ""

    def stop(self) -> None:
        self.proc.stop()


# --- Codex -----------------------------------------------------------------------------------------------------------------

@dataclass
class CodexThread:
    id: str
    system: str
    model: str = ""
    seen: set[str] = field(default_factory=set)
    turns: int = 0


class CodexServer:
    """`codex app-server` on stdio. One turn at a time (the pool's lock); messages of an older thread are skipped."""

    def __init__(self, exe: str, model: str, env: dict[str, str], effort: str = EFFORT) -> None:
        from core.llm.providers.local_cli import codex_config

        settings = [x for s in (*codex_config(effort), 'sandbox_mode="read-only"') for x in ("-c", s)]
        self.model, self.effort = model, effort
        self.proc = JsonProcess("codex", lambda _folder: [exe, "app-server", *settings], env)
        self._id = 0
        self._ready = False
        self._off: dict[str, Any] = {}

    @property
    def alive(self) -> bool:
        return self.proc.alive

    def stop(self) -> None:
        self.proc.stop()

    def _request(self, method: str, params: dict[str, Any]) -> int:
        self._id += 1
        self.proc.send({"id": self._id, "method": method, "params": params})
        return self._id

    def _next(self, deadline: float, limit_s: float, cancelled: Callable[[], bool]) -> dict[str, Any]:
        """The next answer or notification. Whatever the server asks of us is refused: nothing may run."""
        while True:
            item = self.proc.next(deadline, limit_s, cancelled)
            if "method" not in item or "id" not in item:
                return item
            if str(item["method"]).endswith("requestApproval"):
                self.proc.send({"id": item["id"], "result": {"decision": "decline"}})
            else:
                self.proc.send({"id": item["id"], "error": {"code": -32601, "message": "not supported"}})

    def _call(self, method: str, params: dict[str, Any], cancelled: Callable[[], bool] = lambda: False) -> dict[str, Any]:
        n, deadline = self._request(method, params), time.monotonic() + START_LIMIT_S
        while True:
            item = self._next(deadline, START_LIMIT_S, cancelled)
            if item.get("id") != n or "method" in item:
                continue
            result = item.get("result")
            if not isinstance(result, dict):
                raise self.proc.error(f"codex CLI: {method} was refused")
            return result

    def ready(self) -> None:
        """The handshake (once), and the names of the user's own MCP servers, which every thread switches off."""
        if self._ready:
            return
        self._call("initialize", {"clientInfo": {"name": "amadeus", "title": "Amadeus", "version": "1"}})
        self.proc.send({"method": "initialized"})
        config = self._call("config/read", {"includeLayers": False}).get("config")
        servers = config.get("mcp_servers") if isinstance(config, dict) else None
        if isinstance(servers, dict) and servers:
            self._off = {"mcp_servers": {str(name): {"enabled": False} for name in servers}}
        self._ready = True

    def open(self, system: str, cancelled: Callable[[], bool] = lambda: False) -> CodexThread:
        self.ready()
        params: dict[str, Any] = {"cwd": str(self.proc.folder / "work"), "approvalPolicy": "never", "sandbox": "read-only",
                                  "ephemeral": True, "baseInstructions": system + "\n\nAnswer directly. Run no commands and "
                                  "read no files.", "config": {"model_reasoning_effort": self.effort, **self._off}}  # fmt: skip
        if self.model:
            params["model"] = self.model
        got = self._call("thread/start", params, cancelled)
        thread = got.get("thread")
        tid = thread.get("id") if isinstance(thread, dict) else None
        if not isinstance(tid, str) or not tid:
            raise self.proc.error("codex CLI: no thread")
        return CodexThread(tid, system, got["model"] if isinstance(got.get("model"), str) else "")

    def close(self, thread: CodexThread) -> None:
        """The answer is not waited for (it is skipped by the next turn)."""
        try:
            self._request("thread/unsubscribe", {"threadId": thread.id})
        except self.proc.error:
            pass

    def turn(self, thread: CodexThread, text: str, push: Callable[[str], Any], limit_s: float,
             cancelled: Callable[[], bool]) -> tuple[str, Usage, str]:  # fmt: skip
        deadline = time.monotonic() + limit_s
        thread.turns += 1
        n = self._request("turn/start", {"threadId": thread.id, "input": [{"type": "text", "text": text}], "effort": self.effort})
        turn_id = ""
        got: list[str] = []
        aside: set[str] = set()        # messages that are remarks on the work, not the answer
        last_item = ""
        usage = Usage()
        try:
            while True:
                item = self._next(deadline, limit_s, cancelled)
                if item.get("id") == n and "method" not in item:
                    if not isinstance(item.get("result"), dict):
                        raise self.proc.error("codex CLI: turn/start was refused")
                    turn_id = str((item["result"].get("turn") or {}).get("id") or "")
                    continue
                raw = item.get("params")
                p: dict[str, Any] = raw if isinstance(raw, dict) else {}
                if p.get("threadId") != thread.id:
                    continue
                method = item.get("method")
                push("")        # as for Claude: it is alive
                if method == "item/started":
                    it = p.get("item") or {}
                    if it.get("type") == "agentMessage" and it.get("phase") == "commentary":
                        aside.add(str(it.get("id")))
                elif method == "item/agentMessage/delta":
                    iid, piece = str(p.get("itemId")), p.get("delta")
                    if iid in aside or not isinstance(piece, str) or not piece:
                        continue
                    if last_item and iid != last_item:
                        piece = "\n" + piece
                    last_item = iid
                    got.append(piece)
                    push(piece)
                elif method == "item/completed":
                    it = p.get("item") or {}
                    if (it.get("type") == "agentMessage" and not got and it.get("phase") != "commentary"
                            and isinstance(it.get("text"), str) and it["text"]):  # fmt: skip
                        last_item = str(it.get("id"))
                        got.append(it["text"])
                        push(it["text"])
                elif method == "thread/tokenUsage/updated":
                    usage = codex_usage(p.get("tokenUsage"))
                elif method == "turn/completed":
                    if (p.get("turn") or {}).get("status") != "completed":
                        raise self.proc.error("codex CLI: the turn failed")
                    return "".join(got), usage, thread.model
        except Cancelled:
            if turn_id:
                try:
                    self._request("turn/interrupt", {"threadId": thread.id, "turnId": turn_id})
                except self.proc.error:
                    pass
            raise


def codex_usage(raw: Any) -> Usage:
    last = raw.get("last") if isinstance(raw, dict) else None
    if not isinstance(last, dict):
        return Usage()

    def count(key: str) -> int | None:
        v = last.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    return Usage(count("inputTokens"), count("outputTokens"), count("totalTokens"), count("cachedInputTokens"))


# --- the pools ----------------------------------------------------------------------------------------------------------------

class Pool:
    """The conversation of the open lesson, and what the next one starts from. One turn at a time."""

    def __init__(self, idle_s: float, log: Callable[[str], Any]) -> None:
        self.idle_s, self.log = idle_s, log
        self.topic: str | None = None
        self.lock = threading.Lock()
        self.closed = False
        self._timer: threading.Timer | None = None

    def stream(self, messages: list[ChatMessage], session: Session, push: Callable[[str], Any], limit_s: float,
               cancelled: Callable[[], bool]) -> tuple[str, Usage, str]:  # fmt: skip
        deadline = time.monotonic() + limit_s
        while not self.lock.acquire(timeout=POLL_S):    # a cancelled turn lets go within a moment
            if cancelled():
                raise Cancelled
            if time.monotonic() > deadline:
                raise self._error("the worker is busy")
        try:
            if self.closed:
                raise self._error("the worker is closed")
            self._rest()
            try:
                return self._turn(messages, session, push, deadline - time.monotonic(), cancelled)
            except BaseException:
                self._drop("cancelled" if cancelled() else "failed")
                raise
            finally:
                self._arm()
        finally:
            self.lock.release()

    def _wanted(self, session: Session, system: str, live: Any) -> bool:
        """Does this turn go on with the conversation that is open?"""
        return (live is not None and session.about is not None and session.about == self.topic and live.system == system
                and live.turns < MAX_TURNS)  # fmt: skip

    def _error(self, why: str) -> Exception:
        from core.llm.providers.local_cli import LocalCliError

        return LocalCliError(f"local CLI: {why}")

    # the idle clock
    def _rest(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _arm(self) -> None:
        self._rest()
        if not self.closed:
            self._timer = threading.Timer(self.idle_s, self._idle)
            self._timer.daemon = True
            self._timer.start()

    def _idle(self) -> None:
        if self.lock.acquire(blocking=False):     # a turn is running = not idle
            try:
                self._drop("idle", idle=True)
            finally:
                self.lock.release()

    def end_topic(self, topic: str | None = None) -> bool:
        """The lesson was closed on the page. A turn that is running keeps its worker."""
        if not self.lock.acquire(blocking=False):
            return False
        try:
            if self.topic is None or (topic and topic_key(topic) != self.topic):
                return False
            self._drop("lesson closed")
            return True
        finally:
            self.lock.release()

    def close(self) -> None:
        """For good (another teaching model was chosen). A turn that is running may finish first."""
        self.closed = True

        def end() -> None:
            with self.lock:
                self._rest()
                self._end()

        threading.Thread(target=end, daemon=True, name="teaching-close").start()

    def _turn(self, *a: Any) -> tuple[str, Usage, str]:
        raise NotImplementedError

    def _drop(self, why: str, idle: bool = False) -> None:
        raise NotImplementedError

    def _end(self) -> None:
        raise NotImplementedError

    def warm(self, system: str) -> None:
        raise NotImplementedError


class ClaudePool(Pool):
    """The live process and one spare, started in advance with the prompt every lesson begins with."""

    def __init__(self, start: Callable[[str], ClaudeWorker], idle_s: float, log: Callable[[str], Any], spare: bool = True) -> None:
        super().__init__(idle_s, log)
        self.start, self.ahead = start, spare     # ahead: always one started for the next conversation
        self.live: ClaudeWorker | None = None
        self.spare: ClaudeWorker | None = None
        self._spare_lock = threading.Lock()
        self._system = ""

    def warm(self, system: str = "") -> None:
        """Start the spare in the background when there is none for this prompt."""
        self._system = system or self._system
        if not self.ahead:
            return

        def run() -> None:
            with self._spare_lock:
                if self.closed or not self._system:
                    return
                if self.spare is not None and self.spare.alive and self.spare.system == self._system:
                    return
                if self.spare is not None:
                    self.spare.stop()
                    self.spare = None
                try:
                    self.spare = self.start(self._system)
                except Exception as exc:  # noqa: BLE001 - the next lesson starts its own
                    self.log(f"teaching worker: claude not started ahead ({type(exc).__name__})")
                    return
                self.log(f"teaching worker: claude spare ready pid={self.spare.proc.pid}")

        threading.Thread(target=run, daemon=True, name="claude-warm").start()

    def _take(self, system: str) -> tuple[ClaudeWorker, bool]:
        with self._spare_lock:
            w, self.spare = self.spare, None
        if w is not None and w.alive and w.system == system:
            return w, True
        if w is not None:
            w.stop()
        return self.start(system), False

    def _turn(self, messages: list[ChatMessage], session: Session, push: Callable[[str], Any], limit_s: float,
              cancelled: Callable[[], bool]) -> tuple[str, Usage, str]:  # fmt: skip
        system = head_text(messages, session.head)
        live = self.live
        if live is None or not live.alive or not self._wanted(session, system, live):
            if live is not None:
                self._drop("new topic", warm=False)
            live, ahead = self._take(system)
            self.live, self.topic = live, topic_key(session.topic)
            self.log(f"teaching worker: claude pid={live.proc.pid} new topic ({'warm' if ahead else 'cold'})")
            self.warm(system)
        else:
            self.log(f"teaching worker: claude pid={live.proc.pid} same topic, turn {live.turns + 1}")
        more = {"images": messages[-1].images} if session.pictures and messages[-1].images else {}
        return live.turn(turn_text(messages, session.head, live.seen), push, limit_s, cancelled, **more)

    def _drop(self, why: str, idle: bool = False, warm: bool = True) -> None:
        live, self.live, self.topic = self.live, None, None
        if live is not None:
            self.log(f"teaching worker: claude pid={live.proc.pid} closed ({why})")
            live.stop()
        if warm:
            self.warm()

    def _end(self) -> None:
        live, self.live = self.live, None
        with self._spare_lock:
            spare, self.spare = self.spare, None
        for w in (live, spare):
            if w is not None:
                w.stop()


class CodexPool(Pool):
    """One app-server; a thread for the open lesson. `broken` = the server itself does not work (the caller then uses one
    `codex exec` run)."""

    def __init__(self, start: Callable[[], CodexServer], idle_s: float, log: Callable[[str], Any]) -> None:
        super().__init__(idle_s, log)
        self.start = start
        self.server: CodexServer | None = None
        self.thread: CodexThread | None = None

    def warm(self, _system: str = "") -> None:
        def run() -> None:
            with self.lock:
                if self.closed:
                    return
                try:
                    self._up().ready()
                except Exception as exc:  # noqa: BLE001 - the next lesson tries again
                    self.log(f"teaching worker: codex not started ahead ({type(exc).__name__})")
                    self._drop("failed", idle=True)
                self._arm()

        threading.Thread(target=run, daemon=True, name="codex-warm").start()

    def _up(self) -> CodexServer:
        if self.server is None or not self.server.alive:
            if self.server is not None:
                self.server.stop()
            self.thread = self.topic = None
            self.server = self.start()
            self.log(f"teaching worker: codex app-server pid={self.server.proc.pid}")
        return self.server

    def _turn(self, messages: list[ChatMessage], session: Session, push: Callable[[str], Any], limit_s: float,
              cancelled: Callable[[], bool]) -> tuple[str, Usage, str]:  # fmt: skip
        system = head_text(messages, session.head)
        try:
            server = self._up()
            if self.thread is None or not self._wanted(session, system, self.thread):
                if self.thread is not None:
                    server.close(self.thread)
                self.thread = server.open(system, cancelled)
                self.topic = topic_key(session.topic)
                self.log(f"teaching worker: codex pid={server.proc.pid} thread={self.thread.id[-8:]} new topic")
            else:
                self.log(f"teaching worker: codex pid={server.proc.pid} thread={self.thread.id[-8:]} same topic, "
                         f"turn {self.thread.turns + 1}")  # fmt: skip
        except server_error() as exc:
            self._drop("no thread", idle=True)
            raise ServerBroken(str(exc)) from None
        return server.turn(self.thread, turn_text(messages, session.head, self.thread.seen), push, limit_s, cancelled)

    def _drop(self, why: str, idle: bool = False) -> None:
        """The thread goes; the process stays, except when it is idle or a turn failed on it."""
        server, thread, self.thread, self.topic = self.server, self.thread, None, None
        if server is None:
            return
        if idle or why == "failed" or not server.alive:
            self.server = None
            self.log(f"teaching worker: codex pid={server.proc.pid} closed ({why})")
            server.stop()
        elif thread is not None:
            self.log(f"teaching worker: codex thread={thread.id[-8:]} closed ({why})")
            server.close(thread)

    def _end(self) -> None:
        server, self.server, self.thread = self.server, None, None
        if server is not None:
            server.stop()


def server_error() -> type[Exception]:
    from core.llm.providers.local_cli import LocalCliError

    return LocalCliError


class ServerBroken(Exception):
    """The app-server gave no thread; nothing of an answer has been sent yet."""
