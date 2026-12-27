"""POST /api/teaching/math: a short SymPy program of a lesson is run for real, and what it worked out comes back.

    {"code"}  ->  {"ok", "results": [{"label", "latex", "text", "numeric"}], "stdout", "error": null | {"type", "message", "line"}, "elapsed_ms"}

    latex    from sympy.latex(); null for plain words
    numeric  a decimal value where the exact one is a constant and not a decimal or whole number already; else null
    error    type = syntax | runtime | timeout | blocked | busy | unavailable

The program calls show(label, expression) for each result; without any, its last expression or its named results are taken.
It runs like a program of the stepper (py_tracer: a process of its own, empty environment and folder, the system sandbox), in
math_child.py. That process may also read SymPy, mpmath and NumPy where they are installed. SymPy is never imported in here.
"""

from __future__ import annotations

import functools
import json
import os
import threading
import time
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from core.teaching import py_tracer

WALL_S = 3.5
AT_ONCE = 2
CHILD = Path(__file__).resolve().with_name("math_child.py")
PACKAGES = ("sympy", "mpmath", "numpy")

_free = threading.BoundedSemaphore(AT_ONCE)


@functools.lru_cache(1)
def site() -> str | None:
    """The folder SymPy is installed in; None = it is not. Nothing is imported to find out."""
    spec = find_spec("sympy")
    return os.path.realpath(Path(spec.origin).parents[1]) if spec and spec.origin else None


def command(where: str) -> list[str]:
    # the folder itself can be listed (that is how Python finds a package in it); only these packages can be read
    return py_tracer.command(CHILD, files=(str(py_tracer.CHILD), where), folders=[os.path.join(where, p) for p in PACKAGES], args=(where,))


def solve(code: str) -> dict[str, Any]:
    """Run `code` and return its results. Never raises for anything the program does."""
    begun, where = time.monotonic(), site()
    if where is None:
        return _answer(begun, [], "", "unavailable", "SymPy is not installed")
    try:
        raw, late = py_tracer.run_child(command(where), code, WALL_S)
    except OSError:
        return _answer(begun, [], "", "unavailable", "Python could not be started")
    results: list[dict[str, Any]] = []
    out = ""
    for line in raw.split(b"\n"):
        try:
            row = json.loads(line)
        except ValueError:                                    # the end, or a line that was cut off by the kill
            continue
        out += row.get("out", "")
        if row.get("end"):
            err = row["error"] or {}
            return _answer(begun, results, out, err.get("type"), err.get("message"), err.get("line"))
        if "of" in row:                                       # the decimal value of a result that was sent before it
            results[row["of"]]["numeric"] = row["numeric"]
        elif "label" in row:
            results.append({"label": row["label"], "latex": row["latex"], "text": row["text"], "numeric": None})
    if late:
        return _answer(begun, results, out, "timeout", f"Stopped after {WALL_S:g} seconds")
    return _answer(begun, results, out, "runtime", "The program used too much time or memory and was stopped")


def _answer(begun: float, results: list[dict[str, Any]], out: str, kind: str | None = None, message: str | None = None, line: int | None = None) -> dict[str, Any]:
    return {"ok": kind is None, "results": results, "stdout": out, "error": {"type": kind, "message": message, "line": line} if kind else None,
            "elapsed_ms": round((time.monotonic() - begun) * 1000)}


def handle(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return py_tracer.serve(body, solve, _free, WALL_S)
