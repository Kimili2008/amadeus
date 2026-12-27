"""Final results compared by SymPy, in the sandbox of the lessons (core/teaching/math_solver.py). Nothing a person or a model wrote is run
before `safe` has found only known names, numbers and arithmetic in it."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{0,15}(?:_[A-Za-z0-9]{1,8})?")
FUNCTIONS = {"exp", "log", "ln", "sqrt", "sin", "cos", "tan", "pi"}
_GREEK = {"\u03bc": "mu", "\u00b5": "mu", "\u03c3": "sigma", "\u03c0": "pi", "\u03bb": "lambda", "\u03b1": "alpha", "\u03b2": "beta", "\u03b8": "theta", "\u0394": "Delta",
          "\u2212": "-", "\u00b7": "*", "\u00d7": "*", "\u00b2": "^2", "\u00b3": "^3", "\u00bd": "(1/2)"}  # fmt: skip
Solve = Callable[[str], dict[str, Any]]


def _solve(code: str) -> dict[str, Any]:
    from core.teaching.math_solver import solve

    return solve(code)


def safe(expr: Any, symbols: Sequence[str]) -> bool:
    if not isinstance(expr, str) or not 0 < len(expr) <= 300 or not re.fullmatch(r"[A-Za-z0-9_+\-*/^()., ]+", expr):
        return False
    if re.search(r"\.(?!\d)|(?<!\d)\.|\*\*\s*\(?\s*\d{4,}|(?:\*\*|\^)\s*\(*-?\w+\)*\s*(?:\*\*|\^)|(?<![A-Za-z0-9_])\d+[A-Za-z_]", expr):      # attributes, towers of powers, 2x
        return False
    return all(w in FUNCTIONS or w in symbols for w in re.findall(r"[A-Za-z_]\w*", expr))


def typed(text: str) -> str:
    """A typed line in the form SymPy reads; what is not simple stays as it is, and `safe` then refuses it."""
    for a, b in _GREEK.items():
        text = text.replace(a, b)
    text = re.sub(r"\\(?:left|right|,|;|!|quad|qquad)", " ", text).replace("\\cdot", "*").replace("\\times", "*")
    for _ in range(4):
        text = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"((\1)/(\2))", text)
        text = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r"sqrt(\1)", text)
        text = re.sub(r"([_^])\{([A-Za-z0-9]+)\}", r"\1\2", text)
        text = re.sub(r"\^\{([^{}]*)\}", r"^(\1)", text)
    text = re.sub(r"\\([A-Za-z]+)", r"\1 ", text).replace("$", "")
    text = re.sub(r"(?<![A-Za-z0-9_])e\s*\^", "exp^", text)
    text = re.sub(r"exp\^\(", "exp(", text)
    text = re.sub(r"(?<=[A-Za-z0-9_)])\s+(?=[A-Za-z0-9_(])", "*", text.strip()).replace("^", "**")
    text = re.sub(r"\)(?=[A-Za-z0-9(])", ")*", text)
    text = re.sub(rf"\b({'|'.join(FUNCTIONS - {'pi'})})\*\(", r"\1(", text)
    return re.sub(r"\s+", "", text)


def fit(expr: Any, symbols: Sequence[str]) -> Any:
    """A name that is no symbol of the paper but differs from exactly one only in its case is taken for it (1/s for 1/S)."""
    def one(m: re.Match[str]) -> str:
        w = m[0]
        same = [s for s in symbols if s.casefold() == w.casefold()]
        return same[0] if w not in symbols and w not in FUNCTIONS and len(same) == 1 else w

    return re.sub(r"[A-Za-z_]\w*", one, expr) if isinstance(expr, str) else expr


def assignments(lines: Sequence[str], names: Sequence[str]) -> dict[str, str]:
    """`name = expression` in typed lines, the last one of each name. In a chain a = b = c the last expression counts."""
    want, out = {_key(n): n for n in names}, {}
    for line in lines:
        for piece in re.split(r"[;\n]|,(?![^()]*\))|\\quad|\\qquad", line):
            sides = piece.split("=")
            if len(sides) > 1 and (name := want.get(_key(typed(sides[0])))):
                out[name] = typed(sides[-1])
    return out


def _key(name: str) -> str:
    return re.sub(r"[{}\s]", "", name).casefold()


def _exact(expr: str) -> str:
    """1/2 would be the float 0.5 in Python, and SymPy does not find exp(0.5*x) - exp(x/2) to be 0. So every number is a Rational."""
    return re.sub(r"(?<![\w.])\d+(?:\.\d+)?", lambda m: f"Rational('{m[0]}')", expr)


def equal(pairs: Sequence[tuple[Any, str]], symbols: Sequence[str], solve: Solve | None = None) -> list[bool | None]:
    """For each (given, right): True, False, or None when it cannot be decided."""
    out: list[bool | None] = [None] * len(pairs)
    known = [s for s in symbols if NAME.fullmatch(s) and s not in FUNCTIONS and s != "lambda"]
    pairs = [(fit(a, known), b) for a, b in pairs]
    good = [i for i, (a, b) in enumerate(pairs) if safe(a, known) and safe(b, known)]
    if not good:
        return out
    code = ["from sympy import *"]
    if known:
        code.append(f"{', '.join(known)}, = symbols({','.join(known) + ','!r}, positive=True)")
    for i in good:
        a, b = (_exact(x.replace("^", "**")) for x in pairs[i])
        code.append(f"show('{i}', simplify(({a}) - ({b})) == 0)")
    for row in (solve or _solve)("\n".join(code)).get("results") or []:
        if row["label"].isdigit() and row["text"] in ("True", "False"):
            out[int(row["label"])] = row["text"] == "True"
    return out


def derived(code: str, solve: Solve | None = None) -> dict[str, str]:
    """What a program works out: {label: expression}. The sandbox checks the program itself."""
    if not code:
        return {}
    return {str(r["label"]): str(r["text"]) for r in (solve or _solve)(code).get("results") or []}
