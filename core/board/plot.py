"""A plot the tutor asks for is data, never code: a small JSON object that is checked here and again by the page, which draws it
itself (ui/board_core.js). A formula may only use numbers, its variables, the listed functions and + - * / ^ ( )."""

from __future__ import annotations

import json
import math
import re
from typing import Any

MAX_SERIES, MAX_EXPR, MAX_LABEL, MAX_POINTS, MAX_NODES, MAX_EDGES = 4, 120, 24, 200, 12, 20
FUNCTIONS = {"sin": 1, "cos": 1, "tan": 1, "asin": 1, "acos": 1, "atan": 1, "sinh": 1, "cosh": 1, "tanh": 1, "exp": 1, "ln": 1, "log": 1,
             "sqrt": 1, "abs": 1, "sign": 1, "floor": 1, "step": 1, "min": 2, "max": 2}  # fmt: skip
NAMES = {"x", "t", "e", "pi"}
STYLES = ("solid", "dashed", "faint")
PROCESSES = ("brownian", "quadratic_variation", "random_walk", "poisson")
_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d*)?|\.\d+)|([A-Za-z]+)|(.))")


class PlotError(ValueError):
    """The text is ours and safe to log."""


def check_expr(text: Any) -> str:
    """A formula of the small grammar, or PlotError. Products may be written 2x and 3(x+1)."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_EXPR:
        raise PlotError("formula missing or too long")
    tokens = [(m[1], m[2], m[3]) for m in _TOKEN.finditer(text.strip())]
    at = 0

    def peek() -> str:
        return (tokens[at][1] or tokens[at][2] or "0") if at < len(tokens) else ""

    def take(want: str) -> None:
        nonlocal at
        if peek() != want:
            raise PlotError("formula not understood")
        at += 1

    def total(depth: int) -> None:
        nonlocal at
        product(depth)
        while peek() in ("+", "-"):
            at += 1
            product(depth)

    def product(depth: int) -> None:
        nonlocal at
        signed(depth)
        while True:
            if peek() in ("*", "/"):
                at += 1
                signed(depth)
            elif at < len(tokens) and (tokens[at][0] or tokens[at][1] or peek() == "("):
                signed(depth)
            else:
                return

    def signed(depth: int) -> None:
        nonlocal at
        while peek() in ("+", "-"):
            at += 1
        atom(depth)
        if peek() == "^":
            at += 1
            signed(depth)

    def atom(depth: int) -> None:
        nonlocal at
        if at >= len(tokens) or depth > 20:
            raise PlotError("formula not understood")
        number, name, sign = tokens[at]
        at += 1
        if number:
            return
        if name in FUNCTIONS:
            take("(")
            for i in range(FUNCTIONS[name]):
                if i:
                    take(",")
                total(depth + 1)
            take(")")
        elif sign == "(":
            total(depth + 1)
            take(")")
        elif name not in NAMES:
            raise PlotError("formula uses an unknown name")

    total(0)
    if at != len(tokens):
        raise PlotError("formula not understood")
    return text.strip()


def _num(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e6:
        raise PlotError("not a number")
    return float(v)


def _label(v: Any) -> str:
    if v is None:
        return ""
    if not isinstance(v, str):
        raise PlotError("a label must be text")
    return " ".join(v.split())[:MAX_LABEL]


def _range(v: Any) -> list[float]:
    if not isinstance(v, list) or len(v) != 2:
        raise PlotError("a range is two numbers")
    a, b = _num(v[0]), _num(v[1])
    if not a < b:
        raise PlotError("an empty range")
    return [a, b]


def _series(s: Any) -> dict[str, Any]:
    if not isinstance(s, dict):
        raise PlotError("a series is an object")
    out: dict[str, Any] = {"label": _label(s.get("label")), "style": s.get("style") if s.get("style") in STYLES else "solid"}
    if "expr" in s:
        out["expr"] = check_expr(s["expr"])
    elif "process" in s:
        if s["process"] not in PROCESSES:
            raise PlotError("an unknown process")
        out["process"] = s["process"]
    elif isinstance(s.get("points"), list) and 1 <= len(s["points"]) <= MAX_POINTS:
        if not all(isinstance(p, list) and len(p) == 2 for p in s["points"]):
            raise PlotError("a point is two numbers")
        out["points"] = [[_num(p[0]), _num(p[1])] for p in s["points"]]
        out["dots"] = s.get("dots") is True
    else:
        raise PlotError("a series needs expr, process or points")
    return out


def validate(raw: Any) -> dict[str, Any]:
    """The clean spec: only known keys and checked values, or PlotError."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise PlotError("not JSON") from None
    if not isinstance(raw, dict):
        raise PlotError("not an object")
    if raw.get("kind") == "diagram":
        nodes, edges = raw.get("nodes"), raw.get("edges") or []
        if not isinstance(nodes, list) or not 1 <= len(nodes) <= MAX_NODES or not isinstance(edges, list) or len(edges) > MAX_EDGES:
            raise PlotError("nodes or edges")
        clean, ids = [], set()
        for n in nodes:
            if not isinstance(n, dict) or not isinstance(n.get("id"), str) or not n["id"] or n["id"] in ids:
                raise PlotError("a node needs its own id")
            ids.add(n["id"])
            x, y = _num(n.get("x")), _num(n.get("y"))
            if not (0 <= x <= 1 and 0 <= y <= 1):
                raise PlotError("a node lies outside")
            clean.append({"id": n["id"][:24], "label": _label(n.get("label")), "x": x, "y": y,
                          "shape": n.get("shape") if n.get("shape") in ("circle", "box", "dot", "none") else "none"})  # fmt: skip
        lines = []
        for e in edges:
            if not isinstance(e, dict) or e.get("from") not in ids or e.get("to") not in ids:
                raise PlotError("an edge leads nowhere")
            lines.append({"from": e["from"][:24], "to": e["to"][:24], "label": _label(e.get("label")), "arrow": e.get("arrow") is not False})
        return {"kind": "diagram", "nodes": clean, "edges": lines}
    if raw.get("kind", "graph") != "graph":
        raise PlotError("an unknown kind")
    series = raw.get("series")
    if not isinstance(series, list) or not 1 <= len(series) <= MAX_SERIES:
        raise PlotError("one to four series")
    out = {"kind": "graph", "x": _range(raw.get("x", [0, 1])), "series": [_series(s) for s in series],
           "xlabel": _label(raw.get("xlabel")), "ylabel": _label(raw.get("ylabel"))}  # fmt: skip
    if raw.get("y") is not None:
        out["y"] = _range(raw["y"])
    if any("process" in s for s in out["series"]) and out["x"][0] != 0:
        raise PlotError("a process starts at 0")
    return out
