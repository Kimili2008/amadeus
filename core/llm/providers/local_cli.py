"""A coding CLI on this Mac (Claude Code, Codex) as a plain text model, on the user's own subscription.

Spec: `local-cli:claude`, `local-cli:claude/<model>`, `local-cli:codex`, `local-cli:codex/<model>`.

`complete` is one headless run in a new empty folder; `stream` can keep a process per lesson (local_worker.py). Tools,
hooks, MCP servers, memory files and session history are off, so it can neither change files nor load this project's own
instructions. The prompt goes in by file and stdin, never as an argument (arguments show in `ps`). The child gets a short
list of environment variables: no API key, so a run is never billed to one, and no other secret. Any problem is a
`LocalCliError` whose text is safe to log; the caller then uses its next model.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.llm.base import ChatMessage, LLMError, LLMResponse, Usage, split_system
from core.llm.providers.local_worker import (EFFORT, ClaudePool, ClaudeWorker, CodexPool, CodexServer, Pool, ServerBroken,
                                             Session, head_text, topic_key, turn_text)  # fmt: skip

PREFIX = "local-cli:"
PROVIDER = "local-cli"
KINDS = ("claude", "codex")
DEFAULT_MODEL = {"claude": "sonnet", "codex": ""}   # "" = the CLI's own default
BIN_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")   # an app started by launchd has none of them on PATH
# The ChatGPT / Codex desktop app carries the CLI: a wrapper script, and the program it starts.
APP_DIRS = ("/Applications", "~/Applications")
APP_BINS = tuple(f"{app}.app/Contents/Resources/{sub}" for app in ("ChatGPT", "Codex") for sub in (
    "codex-cli/bin", "codex-cli/CodexCLI.app/Contents/MacOS", "codex-cli/codex-path", ""))
ENV_KEPT = ("HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN",
            "CODEX_HOME", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE")  # fmt: skip
# Codex has no "no tools" switch: these take away the shell, the web, connected apps, sub-agents and AGENTS.md. The
# read-only sandbox stays behind them.
CODEX_CONFIG = ('approval_policy="never"',"project_doc_max_bytes=0", 'web_search="disabled"',
                "features.shell_tool=false", "features.apps=false", "features.plugins=false", "features.multi_agent=false")  # fmt: skip
EFFORTS = ("low", "medium", "high")
STATUS_ARGS = {"claude": ("auth", "status"), "codex": ("login", "status")}   # exit code 0 = signed in
STATUS_TIMEOUT_S = 8.0
STATUS_TTL_S = 60.0
READY, MISSING, SIGNED_OUT = "ready", "not installed", "not signed in"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,63}")


class LocalCliError(LLMError):
    """The message is ours (never the CLI's output), so it can be logged."""


def is_local(spec: str | None) -> bool:
    return bool(spec) and str(spec).strip().startswith(PREFIX)


def parse_spec(spec: str) -> tuple[str, str]:
    """`local-cli:claude/haiku` -> ("claude", "haiku"). ValueError for anything else."""
    kind, _, model = spec.strip().removeprefix(PREFIX).partition("/")
    if not is_local(spec) or kind not in KINDS or (model and not _MODEL.fullmatch(model)):
        raise ValueError(f"not a local CLI model: {spec[:80]!r}")
    return kind, model or DEFAULT_MODEL[kind]


def find_cli(kind: str, path: str = "") -> str | None:
    """`path` (dialogue.teaching_cli_paths) first, then PATH, BIN_DIRS and, for Codex, the desktop app."""
    dirs = [Path(d).expanduser() for d in BIN_DIRS]
    if kind == "codex":
        dirs += [Path(d).expanduser() / b for d in APP_DIRS for b in APP_BINS]
    return ((shutil.which(str(Path(path).expanduser())) if path else None) or shutil.which(kind)
            or shutil.which(kind, path=os.pathsep.join(map(str, dirs))))


def child_env(exe: str, env: Mapping[str, str] | None = None) -> dict[str, str]:
    src = os.environ if env is None else env
    out = {k: src[k] for k in ENV_KEPT if src.get(k)}
    dirs = [str(Path(exe).parent), *(str(Path(d).expanduser()) for d in BIN_DIRS), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    out["PATH"] = os.pathsep.join(dict.fromkeys(dirs))
    return out


# --- detection ---------------------------------------------------------------------------------------------------------

_status: dict[str, tuple[float, str]] = {}
_status_lock = threading.Lock()


def cli_status(kind: str, path: str = "") -> str:
    """READY, MISSING or SIGNED_OUT; a sign-in answer is kept for a minute. A check that hangs counts as ready: the
    first real call then decides."""
    exe = find_cli(kind, path)
    if exe is None:
        return MISSING
    with _status_lock:
        at, known = _status.get(exe, (0.0, ""))
        if known and time.monotonic() - at < STATUS_TTL_S:
            return known
        try:
            done = subprocess.run([exe, *STATUS_ARGS[kind]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, env=child_env(exe), cwd=tempfile.gettempdir(),
                                  timeout=STATUS_TIMEOUT_S, check=False)  # fmt: skip
            state = READY if done.returncode == 0 else SIGNED_OUT
        except (OSError, subprocess.TimeoutExpired):
            state = READY
        _status[exe] = (time.monotonic(), state)
        return state


def known_status(kind: str, path: str = "") -> str:
    """`cli_status` without waiting for the CLI: the last sign-in answer, however old, or "" when there is none yet."""
    exe = find_cli(kind, path)
    return MISSING if exe is None else _status.get(exe, (0.0, ""))[1]


# --- the prompt and the answer -----------------------------------------------------------------------------------------

def user_prompt(messages: list[ChatMessage]) -> str:
    """The non-system messages as one text: a headless run takes a single user message."""
    if len(messages) == 1:
        return messages[0].content
    talk = "\n\n".join(f"{'User' if m.role == 'user' else 'You'}: {m.content}" for m in messages[:-1])
    last = messages[-1].content if messages else ""
    return f"<conversation_so_far>\n{talk}\n</conversation_so_far>\n\nReply to this new message only:\n{last}"


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def parse_claude(out: str) -> tuple[str, Usage]:
    """The `result` object of --output-format json (one object) or stream-json (one per line, the result last)."""
    found: dict[str, Any] | None = None
    for line in reversed(out.strip().splitlines()):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("type") == "result":
            found = item
            break
    if found is None:
        raise LocalCliError("no result in the output")
    if found.get("is_error") or not isinstance(found.get("result"), str):
        code = _int(found.get("api_error_status"))
        raise LocalCliError("the CLI reported an error" + (f" (HTTP {code})" if code else ""))
    raw = found.get("usage")
    u: dict[str, Any] = raw if isinstance(raw, dict) else {}
    cached, written = _int(u.get("cache_read_input_tokens")), _int(u.get("cache_creation_input_tokens"))
    tin, tout = (_int(u.get("input_tokens")) or 0) + (cached or 0) + (written or 0), _int(u.get("output_tokens")) or 0
    return found["result"], Usage(tin, tout, tin + tout, cached, written)


def codex_model(err: str) -> str:
    """The model named in the summary `codex exec` prints on stderr before it starts; "" if there is none."""
    found = re.search(r"^model: *([A-Za-z0-9._-]{1,64})\s*$", err[:2000], re.MULTILINE)
    return found[1] if found else ""


@dataclass
class _Run:
    args: list[str]
    stdin: str
    answer: Path | None = None   # the CLI writes its last message here


def codex_config(effort: str = EFFORT) -> tuple[str, ...]:
    return (f'model_reasoning_effort="{effort}"', *CODEX_CONFIG)


def claude_args(model: str, system_file: Path, effort: str = EFFORT) -> list[str]:
    """One conversation with no tools, hooks, MCP servers, memory files, commands or saved session."""
    return ["--print", "--model", model, "--effort", effort, "--system-prompt-file", str(system_file),
            "--tools", "", "--safe-mode", "--restricted", "--strict-mcp-config", "--disable-slash-commands",
            "--no-session-persistence", "--permission-mode", "dontAsk"]  # fmt: skip


def _say(line: str) -> None:
    print(line, flush=True)


class LocalCliProvider:
    """`LLMClient` over a CLI. `max_tokens`, `temperature` and `json_mode` have no headless equivalent and are ignored."""

    provider = PROVIDER
    supports_tools = False
    local_cli = True

    def __init__(self, spec: str, *, timeout_s: float = 45.0, executable: str | None = None, path: str = "",
                 persistent: bool = False, idle_s: float = 1200.0, effort: str = EFFORT, spare: bool = True,
                 log: Callable[[str], Any] = _say) -> None:  # fmt: skip
        self.kind, self.cli_model = parse_spec(spec)
        if effort not in EFFORTS:
            raise ValueError(f"effort must be one of {', '.join(EFFORTS)}")
        self.effort = effort
        self.model = f"{self.kind}/{self.cli_model}" if self.cli_model else self.kind
        self.timeout_s = timeout_s
        self.executable = executable     # None = look it up for every call, so a later install is found
        self.path = path                 # where to look first
        self.log = log
        self.pool: Pool | None = None    # `stream` then keeps the process and the conversation of a lesson
        if persistent:
            self.pool = (ClaudePool(self._claude_worker, idle_s, log, spare) if self.kind == "claude"
                         else CodexPool(self._codex_server, idle_s, log))  # fmt: skip

    # --- long-lived workers (core/llm/providers/local_worker.py) ----------------------------------------------------------

    def _exe(self) -> str:
        exe = self.executable or find_cli(self.kind, self.path)
        if exe is None:
            raise LocalCliError(f"{self.kind} CLI: {MISSING}")
        return exe

    def _claude_worker(self, system: str) -> ClaudeWorker:
        exe = self._exe()
        return ClaudeWorker(exe, self.cli_model, system, child_env(exe), self.effort)

    def _codex_server(self) -> CodexServer:
        exe = self._exe()
        return CodexServer(exe, self.cli_model, child_env(exe), self.effort)

    def warm(self, system: str) -> None:
        """Start a worker in the background for the next lesson, whose prompt begins with `system`."""
        if self.pool is not None:
            self.pool.warm(system)

    def end_topic(self, topic: str | None = None) -> bool:
        return self.pool.end_topic(topic) if self.pool is not None else False

    def renamed(self, topic: str) -> None:
        """The open conversation has just written the lesson `topic`: questions about it go on there."""
        if self.pool is not None and self.pool.topic is not None:
            self.pool.topic = topic_key(topic)

    def close(self) -> None:
        if self.pool is not None:
            self.pool.close()

    def stream(self, messages: list[ChatMessage], push: Callable[[str], Any], *, max_tokens: int = 400,
               temperature: float | None = None, cancelled: Callable[[], bool] = lambda: False,
               session: Session | None = None) -> LLMResponse:  # fmt: skip
        """`complete`, with `push(text)` for each piece as it is written ("" = still thinking). A picture, or Codex without
        its server, takes one single run and one piece; `session.pictures` keeps a picture on the open Claude conversation."""
        kept = session is not None and session.pictures and isinstance(self.pool, ClaudePool)
        if (self.pool is not None or self.kind == "claude") and (kept or not any(m.images for m in messages)):
            try:
                run = self.pool.stream if self.pool is not None else self._stream_once
                text, usage, model = run(messages, session or Session(), push, self.timeout_s, cancelled)
                if not text.strip():
                    raise LocalCliError(f"{self.kind} CLI: empty answer")
                return LLMResponse(text, self.provider, f"codex/{model}" if model else self.model, usage)
            except ServerBroken as exc:
                self.log(f"teaching worker: {exc}; one codex exec run instead")
        out = self.complete(messages, max_tokens=max_tokens, temperature=temperature)
        if not cancelled():
            push(out.text)
        return out

    def _stream_once(self, messages: list[ChatMessage], session: Session, push: Callable[[str], Any], limit_s: float,
                     cancelled: Callable[[], bool]) -> tuple[str, Usage, str]:  # fmt: skip
        """A Claude process for this turn only (`teaching_cli_persistent: false`): it streams like the kept ones."""
        worker = self._claude_worker(head_text(messages, session.head))
        try:
            return worker.turn(turn_text(messages, session.head, set()), push, limit_s, cancelled)
        finally:
            worker.stop()

    def complete(self, messages: list[ChatMessage], *, json_mode: bool = True, max_tokens: int = 400,
                 temperature: float | None = None) -> LLMResponse:  # fmt: skip
        exe = self._exe()
        with tempfile.TemporaryDirectory(prefix="amadeus-cli-", ignore_cleanup_errors=True) as tmp:
            work, private = Path(tmp) / "work", Path(tmp) / "io"
            work.mkdir()
            private.mkdir()
            run = (self._claude if self.kind == "claude" else self._codex)(messages, private)
            out, err = self._run([exe, *run.args], run.stdin, child_env(exe), work)
            try:
                if run.answer is None:
                    text, usage = parse_claude(out)
                else:
                    text, usage = run.answer.read_text(encoding="utf-8"), Usage()
            except OSError:
                raise LocalCliError(f"{self.kind} CLI: no answer file") from None
            except LocalCliError as exc:
                raise LocalCliError(f"{self.kind} CLI: {exc}") from None
        if not text.strip():
            raise LocalCliError(f"{self.kind} CLI: empty answer")
        used = codex_model(err) if self.kind == "codex" else ""
        return LLMResponse(text.strip(), self.provider, f"codex/{used}" if used else self.model, usage)

    def _claude(self, messages: list[ChatMessage], tmp: Path) -> _Run:
        system, rest = split_system(messages)
        path = tmp / "system.txt"
        path.write_text(system or "Answer the user.", encoding="utf-8")
        args = claude_args(self.cli_model, path, self.effort)
        images = [i for m in rest for i in m.images]
        if not images:
            return _Run([*args, "--output-format", "json"], user_prompt(rest))
        blocks: list[dict[str, Any]] = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": i}}
                                        for i in images]  # fmt: skip
        blocks.append({"type": "text", "text": user_prompt(rest)})
        line = json.dumps({"type": "user", "message": {"role": "user", "content": blocks}})
        return _Run([*args, "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"], line + "\n")

    def _codex(self, messages: list[ChatMessage], tmp: Path) -> _Run:
        system, rest = split_system(messages)
        answer = tmp / "answer.txt"
        args = ["exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
                "--color", "never"]  # fmt: skip
        for setting in codex_config(self.effort):
            args += ["-c", setting]
        for n, image in enumerate(i for m in rest for i in m.images):
            path = tmp / f"image-{n}.jpg"
            path.write_bytes(base64.b64decode(image))
            args += ["--image", str(path)]
        args += ["--output-last-message", str(answer)]   # after --image, which takes every value up to the next option
        if self.cli_model:
            args += ["--model", self.cli_model]
        head = f"<instructions>\n{system}\n</instructions>\n\nAnswer directly. Run no commands and read no files.\n\n"
        return _Run([*args, "-"], head + user_prompt(rest), answer)

    def _run(self, argv: list[str], stdin: str, env: dict[str, str], cwd: Path) -> tuple[str, str]:
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=env, cwd=cwd, start_new_session=True)  # fmt: skip
        except OSError as exc:
            raise LocalCliError(f"{self.kind} CLI: could not start ({type(exc).__name__})") from None
        try:
            out, err = proc.communicate(stdin.encode("utf-8"), timeout=self.timeout_s)
        except subprocess.TimeoutExpired:
            raise LocalCliError(f"{self.kind} CLI: no answer in {self.timeout_s:g} s") from None
        finally:
            if proc.poll() is None:
                self._stop(proc)
        text = out.decode("utf-8", "replace")
        if proc.returncode != 0:
            detail = ""
            if self.kind == "claude":
                try:
                    parse_claude(text)
                except LocalCliError as exc:
                    detail = f", {exc}" if "error" in str(exc) else ""
            raise LocalCliError(f"{self.kind} CLI: exit code {proc.returncode}{detail}")
        return text, err.decode("utf-8", "replace")

    @staticmethod
    def _stop(proc: subprocess.Popen[bytes]) -> None:
        """Our own child and anything it started (it leads its own process group)."""
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.communicate(timeout=2)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass
