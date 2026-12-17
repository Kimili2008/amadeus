"""AMA-22 M1: run the user's macOS Shortcuts with a hard timeout.

`/usr/bin/shortcuts run "<name>"` is started in its own session (= own process group), so a
hanging shortcut and everything it spawned can be killed together: SIGTERM to the group,
then SIGKILL after `kill_grace_s`. Only names in the allowlist (config `study.shortcuts`)
may run. Never raises: every problem becomes a ShortcutResult with ok=False.

When `input_text` is set, it is written to a temp file and passed as `--input-path` (the
bundled "Amadeus Focus" shortcut reads study / sleep / off).

Exit code 0 only means the CLI finished; it is NOT evidence that Focus really changed.
"""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from typing import Any

STDERR_CHARS = 300


@dataclass(frozen=True)
class ShortcutResult:
    name: str
    ok: bool  # finished with exit code 0 within the timeout (not proof of its effect)
    timed_out: bool = False
    exit_code: int | None = None
    stderr: str = ""
    duration_s: float = 0.0
    error: str | None = None  # not_allowed | not_found | spawn_failed | exit_<code> | timeout

    @property
    def status(self) -> str:
        if self.ok:
            return "finished"
        return "timed_out" if self.timed_out else (self.error or "failed")

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "status": self.status}


def _trim(raw: bytes | str | None) -> str:
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else (raw or "")
    text = " ".join(text.split())
    return text[:STDERR_CHARS] + ("..." if len(text) > STDERR_CHARS else "")


def _killpg(pgid: int, sig: int) -> None:
    killpg_fn = getattr(os, "killpg", None)
    if killpg_fn is None:
        return
    try:
        killpg_fn(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _taskkill_tree(pid: int) -> None:
    try:
        kwargs: dict[str, Any] = {"capture_output": True, "timeout": 5.0, "check": False}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], **kwargs)
    except (OSError, subprocess.SubprocessError):
        pass


class ShortcutRunner:
    """`command(name)` builds the argv; tests inject a fake (e.g. /bin/sleep)."""

    def __init__(
        self, allowed: Iterable[str], *, timeout_s: float = 20.0, kill_grace_s: float = 2.0,
        shortcuts_bin: str = "/usr/bin/shortcuts", command: Callable[[str], Sequence[str]] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:  # fmt: skip
        self.allowed = frozenset(n for n in allowed if n)
        self.timeout_s = timeout_s
        self.kill_grace_s = kill_grace_s
        self.shortcuts_bin = shortcuts_bin
        self.has_custom_command = command is not None
        self._command = command or (lambda name: [self.shortcuts_bin, "run", name])
        self._now = monotonic

    def run(self, name: str, input_text: str | None = None) -> ShortcutResult:
        if name not in self.allowed:
            return ShortcutResult(name, False, error="not_allowed")
        argv = list(self._command(name))
        tmp: str | None = None
        if input_text is not None:
            fd, tmp = tempfile.mkstemp(prefix="amadeus-shortcut-", suffix=".txt")
            try:
                data = input_text.encode("utf-8")
                if not data.endswith(b"\n"):
                    data += b"\n"
                os.write(fd, data)
            finally:
                os.close(fd)
            argv.extend(["--input-path", tmp])
        start = self._now()
        try:
            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.PIPE,
            }
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                popen_kwargs["creationflags"] = flags
            else:
                popen_kwargs["start_new_session"] = True
            try:
                proc = subprocess.Popen(argv, **popen_kwargs)
            except FileNotFoundError:
                return ShortcutResult(name, False, error="not_found", stderr=f"{argv[0]} not found")
            except OSError as exc:
                return ShortcutResult(name, False, error="spawn_failed", stderr=_trim(f"{type(exc).__name__}: {exc}"))
            try:
                _, err = proc.communicate(timeout=self.timeout_s)
            except subprocess.TimeoutExpired:
                err = self._kill_group(proc)
                return ShortcutResult(
                    name, False, timed_out=True, exit_code=proc.returncode, stderr=_trim(err),
                    duration_s=round(self._now() - start, 3), error="timeout",
                )  # fmt: skip
            code = proc.returncode
            return ShortcutResult(
                name, code == 0, exit_code=code, stderr=_trim(err), duration_s=round(self._now() - start, 3),
                error=None if code == 0 else f"exit_{code}",
            )  # fmt: skip
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _kill_group(self, proc: subprocess.Popen[bytes]) -> bytes:
        if os.name == "nt":
            err = b""
            try:
                proc.terminate()
                _, err = proc.communicate(timeout=self.kill_grace_s)
            except subprocess.TimeoutExpired:
                pass
            except (OSError, ValueError):
                pass
            _taskkill_tree(proc.pid)
            try:
                _, more = proc.communicate(timeout=2.0)
                err = (err or b"") + (more or b"")
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
            return err or b""
        pgid = proc.pid  # start_new_session: the child leads its own group
        _killpg(pgid, signal.SIGTERM)
        err = b""
        try:
            _, err = proc.communicate(timeout=self.kill_grace_s)
        except subprocess.TimeoutExpired:
            pass
        _killpg(pgid, signal.SIGKILL)  # always: children that ignored SIGTERM may outlive the leader
        try:
            _, more = proc.communicate(timeout=2.0)
            err = (err or b"") + (more or b"")
        except (subprocess.TimeoutExpired, ValueError):
            pass
        return err or b""
