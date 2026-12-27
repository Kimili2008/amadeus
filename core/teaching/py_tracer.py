"""POST /api/teaching/trace: a short Python program of a lesson is run for real, and every step of it comes back.

    {"code"}  ->  {"ok", "steps": [...], "truncated", "error": null | {"type", "message", "line"}, "code"}

    step   {"step", "line", "event": call | line | return | exception, "func", "call_stack": [{"func", "line", "locals": [[name, value]]}],
            "stdout", "changed_vars": [{"frame", "name", "new"? | "cells"?}], "value"? (returned, or the exception), "hidden_frames"?}
    error  type = syntax | runtime | timeout | blocked | busy | unavailable

A program that fails is still an answer (HTTP 200, its steps and the error); 4xx is only for a request that is not one.
"line" is the line about to run, as in any debugger; "changed_vars" is what the step before it did. Values: see trace_child.

The program runs in a process of its own (trace_child.py): no environment, an empty temporary folder, limits on time, memory and
output. On macOS that process is also inside the system sandbox: no network, no writing, no other program, no reading of files
outside of Python itself. That is the wall; the checks on names and modules in the child are the fence before it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

MAX_CODE = 20000
WALL_S = 2.5
AT_ONCE = 2
CHILD = Path(__file__).resolve().with_name("trace_child.py")
SANDBOX = "/usr/bin/sandbox-exec"

_free = threading.BoundedSemaphore(AT_ONCE)


def command(child: Path = CHILD, files: Sequence[str] = (), folders: Sequence[str] = (), args: Sequence[str] = ()) -> list[str]:
    """How a child is started. It reads Python itself, its own script, and `files` and `folders` (whole trees); nothing else of the user."""
    exe, home = os.path.realpath(sys.executable), os.path.realpath(sys.base_prefix)
    run = [exe, "-I", "-S", "-B", str(child), *args]
    if sys.platform != "darwin" or not os.path.exists(SANDBOX):
        return run
    quoted = {k: json.dumps(v, ensure_ascii=False) for k, v in (("home", home), ("exe", exe))}
    quoted["also"] = " ".join(f"({kind} {json.dumps(p, ensure_ascii=False)})" for kind, paths in (("literal", (str(child), *files)), ("subpath", folders)) for p in paths)
    profile = ("(version 1)(allow default)(deny network*)(deny file-write*)(deny process-fork)(deny mach-lookup)(deny signal (target others))"
               '(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/Library") (subpath "/private") (subpath "/opt") (subpath "/Applications"))'
               "(allow file-read-data (subpath {home}) (literal {exe}) {also})"
               "(deny process-exec*)(allow process-exec* (subpath {home}) (literal {exe}))").format(**quoted)
    return [SANDBOX, "-p", profile, *run]


def run_child(cmd: list[str], code: str, wall_s: float) -> tuple[bytes, bool]:
    """What the child wrote, and whether it had to be stopped. OSError = it could not be started."""
    with tempfile.TemporaryDirectory(prefix="amadeus-trace-") as cwd:
        try:
            return subprocess.run(cmd, input=code.encode("utf-8", "replace"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env={}, cwd=cwd, timeout=wall_s, close_fds=True, start_new_session=True).stdout, False
        except subprocess.TimeoutExpired as exc:              # run() has killed it; what it had written is kept
            return exc.stdout or b"", True


def trace(code: str) -> dict[str, Any]:
    """Run `code` and return its steps. Never raises for anything the program does."""
    try:
        raw, late = run_child(command(), code, WALL_S)
    except OSError:
        return _answer(code, [], False, "unavailable", "Python could not be started")
    return _read(code, raw, late)


def _read(code: str, raw: bytes, late: bool) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    out = ""
    for line in raw.split(b"\n"):
        try:
            row = json.loads(line)
        except ValueError:                                    # the end, or a line that was cut off by the kill
            continue
        out += row.get("out", "")
        if row.get("end"):
            if steps:
                steps[-1]["stdout"] = out
            err = row["error"] or {}
            return {**_answer(code, steps, row["truncated"], err.get("type"), err.get("message"), err.get("line")), **({} if steps else {"stdout": out})}
        step = {"step": len(steps) + 1, "line": row["line"], "event": row["event"], "func": row["func"], "call_stack": row["stack"], "stdout": out,
                "changed_vars": row["changed"]}
        if "value" in row:
            step["value"] = row["value"]
        if "hidden" in row:
            step["hidden_frames"] = row["hidden"]
        steps.append(step)
    at = steps[-1]["line"] if steps else None
    if late:
        return _answer(code, steps, True, "timeout", f"Stopped after {WALL_S:g} seconds", at)
    return _answer(code, steps, True, "runtime", "The program used too much time or memory and was stopped", at)


def _answer(code: str, steps: list[dict[str, Any]], truncated: bool, kind: str | None = None, message: str | None = None, line: int | None = None) -> dict[str, Any]:
    return {"ok": kind is None, "steps": steps, "truncated": truncated, "error": {"type": kind, "message": message, "line": line} if kind else None, "code": code}


def handle(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return serve(body, trace, _free, WALL_S)


def serve(body: dict[str, Any], run: Callable[[str], dict[str, Any]], free: threading.BoundedSemaphore, wall_s: float) -> tuple[int, dict[str, Any]]:
    """One request {"code"} for a program that `run` runs, at most as many at once as `free` lets in."""
    code = body.get("code")
    if not isinstance(code, str) or not code.strip():
        return 400, {"ok": False, "error": {"type": "request", "message": "code required", "line": None}}
    if len(code) > MAX_CODE:
        return 413, {"ok": False, "error": {"type": "request", "message": f"code is longer than {MAX_CODE} characters", "line": None}}
    if not free.acquire(timeout=wall_s * 2):                  # a page with several of them asks for all together
        return 429, {"ok": False, "error": {"type": "busy", "message": "Another program is still running", "line": None}}
    try:
        return 200, run(code.replace("\r\n", "\n"))
    finally:
        free.release()
