"""The SymPy part of a lesson: exact results and their decimal values, what stops a program, what it may not do, POST /api/teaching/math,
and the ```widget math block on the page. Every program here really runs in the child process. No network, no model."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from core.dialogue import markdown, widget
from core.dialogue.service import DialogueService
from core.hub import ROUTES, Hub
from core.teaching import math_solver, py_tracer
from core.teaching.math_solver import solve
from core.teaching.py_tracer import MAX_CODE
from tests.test_interactive_widgets import _page
from tests.test_ui84fix3 import node_only
from tests.test_ui84s1 import post, raw_get

UI = Path(__file__).resolve().parents[1] / "ui"

ODE = """from sympy import *
t = symbols('t')
y = Function('y')
ode = Eq(y(t).diff(t, 2) + 2*y(t).diff(t) + 5*y(t), 0)
sol = dsolve(ode, y(t), ics={y(0): 1, y(t).diff(t).subs(t, 0): 0})
show("Solution", sol)
show("Residual", simplify(ode.lhs.subs(y(t), sol.rhs).doit()))
show("y(0)", sol.rhs.subs(t, 0))
show("y'(0)", sol.rhs.diff(t).subs(t, 0))
"""


def good(code: str) -> list[dict[str, Any]]:
    out = solve(code)
    assert out["ok"] and out["error"] is None, out["error"]
    return out["results"]


def one(code: str) -> dict[str, Any]:
    (r,) = good(code)
    return r


# --- what is worked out ---------------------------------------------------------------------------------------------------------

def test_an_integral_and_its_decimal_value() -> None:
    out = solve("from sympy import *\nx = symbols('x')\nshow('I', integrate(exp(-x**2), (x, -oo, oo)))\nshow('F', integrate(x*cos(x), x))")
    assert out["ok"] and set(out) == {"ok", "results", "stdout", "error", "elapsed_ms"} and 0 < out["elapsed_ms"] < 5000
    assert out["results"] == [{"label": "I", "latex": r"\sqrt{\pi}", "text": "sqrt(pi)", "numeric": "1.772453851"},
                              {"label": "F", "latex": r"x \sin{\left(x \right)} + \cos{\left(x \right)}", "text": "x*sin(x) + cos(x)", "numeric": None}]


def test_an_ode_with_its_initial_values() -> None:
    sol, residual, *start = good(ODE)
    assert sol["latex"].startswith(r"y{\left(t \right)} = ") and r"e^{- t}" in sol["latex"] and sol["numeric"] is None
    assert [r["text"] for r in (residual, *start)] == ["0", "1", "0"]


def test_eigenvalues_and_matrices() -> None:
    r = good("import sympy as sp\nA = sp.Matrix([[2, 1], [1, 3]])\nshow('A', A)\nshow('eigenvalues', A.eigenvals())\nshow('list', sorted(A.eigenvals()))\nshow('inverse', A.inv())")
    assert r[0]["latex"] == r"\left[\begin{matrix}2 & 1\\1 & 3\end{matrix}\right]" and r[0]["numeric"] is None
    assert "1.381966011: 1" in r[1]["numeric"] and r[2]["numeric"] == "[1.381966011, 3.618033989]" and r[3]["numeric"] == "[[0.6, -0.2], [-0.2, 0.4]]"


def test_transforms_series_and_submodules() -> None:
    r = good("""import sympy as sp
import sympy.stats as st
from sympy.integrals.transforms import inverse_laplace_transform
from sympy import stats
s, w = sp.symbols('s w'); t = sp.symbols('t', positive=True); x = sp.symbols('x', real=True)
show('L', sp.laplace_transform(sp.exp(-2*t)*sp.sin(3*t), t, s, noconds=True))
show('Li', inverse_laplace_transform(1/(s**2 + 4), s, t))
show('F', sp.fourier_transform(sp.exp(-x**2), x, w))
show('T', sp.series(sp.sin(x), x, 0, 6))
show('E', st.E(st.Normal('X', 2, 1)))
show('sys', sp.solve([x + 2*s - 3, x - s], [x, s]))
show('u', sp.calculus.util.minimum(x**2, x))
""")
    assert [x["text"] for x in r] == ["3/((s + 2)**2 + 9)", "sin(2*t)/2", "sqrt(pi)*exp(-pi**2*w**2)", "x - x**3/6 + x**5/120 + O(x**6)", "2", "{s: 1, x: 1}", "0"]


def test_decimal_values() -> None:
    r = good("""from sympy import *
from fractions import Fraction
x, k = symbols('x k')
show('a', sqrt(2)); show('b', Integer(7)); show('c', Rational(1, 4)); show('d', x + 1); show('e', exp(I*pi/3)); show('f', Eq(x, pi)); show('g', oo)
show('h', k*x**2, {k: 2, x: Rational(1, 2)}); show('i', pi*k, at={k: 2}); show('j', Float('0.5')); show('k', Integral(sin(x)/x, (x, 0, 1)))
show('l', Fraction(1, 3)); show('m', 10**20*pi); show('n', "words"); show(sqrt(3)); show('o', x > 1); show('p', True)
""")
    got = {x["label"]: x["numeric"] for x in r}
    assert got == {"a": "1.414213562", "b": None, "c": "0.25", "d": None, "e": "0.5 + 0.8660254038i", "f": "3.141592654", "g": None, "h": "0.5", "i": "6.283185307",
                   "j": None, "k": "0.9460830704", "l": "0.3333333333", "m": "3.141592654e+20", "n": None, "": "1.732050808", "o": None, "p": None}
    assert next(x for x in r if x["label"] == "n")["latex"] is None and next(x for x in r if x["label"] == "a")["text"] == "sqrt(2)"


def test_without_show_the_last_expression_or_the_named_results_are_taken() -> None:
    assert one("from sympy import *\nx = symbols('x')\ndiff(x**3, x)") == {"label": "", "latex": "3 x^{2}", "text": "3*x**2", "numeric": None}
    r = good("from sympy import *\nx = symbols('x')\nf = Function('f')\nd = diff(x**3, x)\nroots_ = solve(x**2 - 2, x)\nn = 5\nprint('done')")
    assert [(x["label"], x["text"]) for x in r] == [("d", "3*x**2"), ("roots_", "[-sqrt(2), sqrt(2)]")]


def test_printing_numpy_and_code_sympy_writes_itself() -> None:
    out = solve("""from sympy import *
import numpy as np
init_printing()
x = symbols('x')
f = lambdify(x, sin(x)**2 + sqrt(x), 'numpy'); g = lambdify(x, x**2 + 1); h = lambdify(x, gamma(x), 'mpmath'); m = lambdify(x, Max(x, 1) + Abs(x), 'math')
print(f(np.array([0.0, 1.0])).shape, g(3), h(5), m(-2))
pprint(x**2 + 1); print_latex(x/2)
show('S', sympify('x**2 + 2*x') + parse_expr('sin(x)') + S('1/2'))
show('M', np.array([[1, 2], [3, 4]])); show('v', np.float64(0.5)); show('e', np.linalg.det(np.eye(2)))
show('p', Poly(x**5 - x - 1).nroots(n=5)[0]); show('q', factor(x**4 - 1)); show('u', sympify('2*(x+1)', evaluate=False))
""")
    assert out["ok"], out["error"]
    assert out["stdout"].splitlines()[0] == "(2,) 10 24.0 3" and r"\frac{x}{2}" in out["stdout"] and out["results"][0]["text"] == "x**2 + 2*x + sin(x) + 1/2"
    assert out["results"][1]["latex"].startswith(r"\left[\begin{matrix}1 & 2")


# --- what goes wrong ------------------------------------------------------------------------------------------------------------

def test_errors_are_clean_and_keep_what_was_shown() -> None:
    out = solve("x = 1\nif x\n    pass")
    assert not out["ok"] and out["results"] == [] and out["error"]["type"] == "syntax" and out["error"]["line"] == 2
    out = solve("from sympy import *\nshow('a', pi)\n1 / 0")
    assert out["error"] == {"type": "runtime", "message": "ZeroDivisionError: division by zero", "line": 3} and [r["label"] for r in out["results"]] == ["a"]
    out = solve("from sympy import *\nx = symbols('x')\nsolve(exp(x) + sin(x) + x, x)")
    assert out["error"]["type"] == "runtime" and out["error"]["message"].startswith("NotImplementedError") and "Traceback" not in str(out)
    assert solve("show()")["error"]["type"] == "runtime"


@pytest.mark.parametrize("code", ["while True:\n    pass", "while True:\n    try:\n        x = 1\n    except BaseException:\n        pass", "10 ** 10 ** 10"])
def test_a_program_that_never_ends_is_stopped(code: str) -> None:
    begun = time.monotonic()
    out = solve("show('first', 1)\n" + code)
    assert time.monotonic() - begun < 5 and out["error"] == {"type": "timeout", "message": "Stopped after 3.5 seconds", "line": None}
    assert [r["text"] for r in out["results"]] == ["1"]


def test_memory_and_output_are_limited() -> None:
    out = solve("x = [0] * 10 ** 9")
    assert out["error"]["type"] == "runtime" and "MemoryError" in out["error"]["message"]
    out = solve("for i in range(100):\n    print('x' * 1000)\n    show(str(i), i)\nshow('big', 7 ** 8000)" )
    assert out["ok"] and len(out["stdout"]) < 4200 and len(out["results"]) == 30
    assert one("show('big', 7 ** 4000 + 1)")["latex"] is not None and len(one("from sympy import *\nx = symbols('x')\nexpand((x + 1)**900)")["text"]) < 2100


# --- what it may not do ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("code", [
    "import os", "import sys", "import subprocess", "import socket", "import pathlib", "import mpmath", "import collections", "from os import path",
    "open('/etc/passwd')", "exec('x = 1')", "eval('1')", "compile('1', 'x', 'eval')", "input()", "__import__('os')", "globals()",
    "().__class__.__bases__[0].__subclasses__()", "import sympy\nsympy.sin.__globals__", "show.__globals__", "getattr([], '__cl' + 'ass__')",
    "g = (i for i in [1])\ng.gi_frame.f_back", "try:\n    1 / 0\nexcept Exception as e:\n    e.__traceback__.tb_frame",
    "import sympy.external", "from sympy import external", "from sympy.external import import_module", "from sympy.external.importtools import import_module",
    "import sympy.utilities.autowrap", "import sympy.utilities.runtests", "from sympy import plotting",
    "import sympy.plotting.plot", "import sympy\nsympy.external", "import numpy.f2py", "from numpy import ctypeslib", "import numpy\nnumpy.lib"])
def test_a_way_out_is_refused(code: str) -> None:
    out = solve(code)
    assert not out["ok"] and out["results"] == [] and out["error"]["type"] == "blocked" and "available" in out["error"]["message"], out


@pytest.mark.parametrize("name", ["utilities import autowrap", "utilities.lambdify import sys", "utilities.lambdify import builtins", "core.cache import os"])
def test_a_module_has_its_own_names_only(name: str) -> None:
    out = solve(f"from sympy.{name}\nshow('r', 1)")
    assert not out["ok"] and out["results"] == [] and out["error"]["type"] in ("runtime", "blocked"), out


@pytest.mark.parametrize("text", ["__import__('os').getcwd()", "().__class__.__bases__", "open('/etc/passwd')", "eval('1')", "getattr(x, 'a')", "(lambda: 0).__globals__",
                                  "exec('import os')", "x.__class__"])
@pytest.mark.parametrize("way", ["sympify({!r})", "S({!r})", "parse_expr({!r})", "simplify({!r})", "sympify({!r}, evaluate=False)"])
def test_text_that_sympy_would_run_is_checked_too(way: str, text: str) -> None:
    out = solve(f"from sympy import *\nx = symbols('x')\nshow('r', {way.format(text)})")
    # refused, or (evaluate=False rebuilds a call as a SymPy function) only a formula with that name; never the real thing
    assert not out["ok"] or out["results"][0]["text"].startswith(("open(", "eval(", "exec(", "getattr(")), out
    assert "/Users" not in str(out["results"]) and "TextIOWrapper" not in str(out) and "<class" not in str(out["results"])


@pytest.mark.parametrize("code", ["f = lambdify(x, Function('open')(x))\nprint(f('/etc/passwd'))", "f = lambdify(x, Function('__import__')(x))\nprint(f('os'))",
                                  "f = lambdify(x, 'open(\"/etc/passwd\")')\nprint(f(1))", "f = lambdify(x, '().__class__')\nprint(f(1))", "f = lambdify(x, 'builtins.open')\nprint(f(1)('/etc/passwd'))",
                                  "f = lambdify([], '__import__(\"os\").getcwd()')\nprint(f())", "print(load('/etc/passwd'))", "print(import_module('os'))"])
def test_functions_that_sympy_writes_have_no_way_out(code: str) -> None:
    out = solve(f"from sympy import *\nx = symbols('x')\n{code}")
    assert not out["ok"] and out["stdout"] == "" and out["error"]["type"] in ("blocked", "runtime"), out
    assert "PermissionError" not in out["error"]["message"]          # stopped before the sandbox had to


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS sandbox")
def test_behind_the_checks_the_process_itself_can_do_nothing(tmp_path: Path) -> None:
    (tmp_path / "x").write_text("secret")
    where = math_solver.site()
    assert where
    cmd = math_solver.command(where)
    assert cmd[0] == py_tracer.SANDBOX and cmd[-2:] == [str(math_solver.CHILD), where]
    code = (f"import os, socket, sys\nsys.path.append({where!r})\nimport sympy, numpy\nprint(dict(os.environ).keys() - {{'__CF_USER_TEXT_ENCODING', 'LC_CTYPE'}})\n"
            f"for f in (lambda: open({str(tmp_path / 'x')!r}).read(), lambda: open({str(Path(__file__))!r}).read(), lambda: open({where + '/openai/__init__.py'!r}).read(),\n"
            f"          lambda: open('/tmp/amadeus-math-x', 'w'), lambda: open({where + '/sympy/x'!r}, 'w'), os.fork,\n"
            "          lambda: os.execv('/bin/ls', ['ls']), lambda: socket.create_connection(('127.0.0.1', 9), 1)):\n    try: f(); print('ALLOWED')\n    except PermissionError: print('no')\n")
    done = subprocess.run([*cmd[:-2], "-c", code], capture_output=True, text=True, env={}, cwd=tmp_path, timeout=20)
    assert done.stdout.split("\n") == ["set()", *["no"] * 8, ""], done


# --- POST /api/teaching/math -------------------------------------------------------------------------------------------------------

@pytest.fixture
def hub() -> Any:
    h = Hub(0, heartbeat_s=0.5).start().serve_ui(UI)
    DialogueService("core", publish=h.publish).register(h)
    yield h
    h.stop()


def test_the_endpoint(hub: Hub) -> None:
    assert "api/teaching/math" in ROUTES
    code, out = post(hub, "api/teaching/math", {"code": ODE}, origin=f"http://127.0.0.1:{hub.port}")
    assert code == 200 and out["ok"] and len(out["results"]) == 4
    for bad in ("import os", "x = (", "1 / 0"):
        code, out = post(hub, "api/teaching/math", {"code": bad})
        assert code == 200 and not out["ok"] and "Traceback" not in str(out) and out["error"]["message"]
    for body, want in (({}, 400), ({"code": 5}, 400), ({"code": "  "}, 400), ({"code": "x" * (MAX_CODE + 1)}, 413)):
        code, out = post(hub, "api/teaching/math", body)
        assert code == want and out["error"]
    for origin in ("http://evil.example", "null"):
        assert post(hub, "api/teaching/math", {"code": "1"}, origin=origin)[0] == 403


def test_at_most_two_run_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    now, most, lock = [0], [0], threading.Lock()

    def slow(_code: str) -> dict[str, Any]:
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.1)
        with lock:
            now[0] -= 1
        return {"ok": True}

    monkeypatch.setattr(math_solver, "solve", slow)
    jobs = [threading.Thread(target=math_solver.handle, args=({"code": "1"},)) for _ in range(6)]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join()
    assert most[0] == 2


def test_without_python_or_sympy_the_answer_is_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(math_solver, "command", lambda _w: ["/nowhere/python"])
    assert solve("1")["error"]["type"] == "unavailable"
    monkeypatch.setattr(math_solver, "site", lambda: None)
    assert solve("1")["error"] == {"type": "unavailable", "message": "SymPy is not installed", "line": None}


def test_the_core_itself_never_imports_sympy() -> None:
    done = subprocess.run([sys.executable, "-c", "import sys, core.dialogue.service\nprint([m for m in ('sympy', 'mpmath') if m in sys.modules])"],
                          capture_output=True, text=True, cwd=UI.parent, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


# --- the prompt and the page --------------------------------------------------------------------------------------------------------

BLOCK = f"```widget math\n{ODE}```"


def test_the_model_is_told_about_it() -> None:
    assert "```widget math" in markdown.rules("English", "English") and "```widget math" in widget.RULES
    assert widget.extract(f"Here:\n{BLOCK}") == BLOCK and widget.extract("```widget math\n\n```") is None
    assert markdown.for_history(f"A.\n\n{BLOCK}\n\nB.") == "A.\n\n(interactive visual)\n\nB."


def test_the_widget_is_served_from_here_and_not_part_of_the_page(hub: Hub) -> None:
    code, head, body = raw_get(hub, "/ui/math_widget.js")
    assert code == 200 and head["content-type"].startswith("text/javascript") and b"http" not in body and b"innerHTML" not in body
    assert b"Computed by SymPy" in body and b"Verified by" not in body
    assert "math_widget" not in (UI / "index.html").read_text(encoding="utf-8")


@node_only
def test_the_page_loads_it_for_such_a_block_only_and_runs_the_code() -> None:
    script = """
      const ran = [], other = [], M = window.AmadeusMd.create({ tex() {}, live: W.create({ make: async () => null, trace: async b => { other.push(b); }, math: async b => { ran.push(b); return { ok: true, results: [] }; } }) });
      M.render(el, IN, false); const f = el.all('iframe')[0], none = read.length; if (!f) return { none, read, ran };
      say(f, { w: 'hello' }); await tick(); await tick(); await tick();
      const first = f.contentWindow.got[0]; say(f, { w: 'trace', id: 7, code: 'x = 1' }); say(f, { w: 'trace', id: 8, code: 5 }); await tick();
      return { none, read, libs: first.libs, css: first.css, code: first.code, ran, other, back: f.contentWindow.got.slice(1) };"""
    out = _page(script, BLOCK)
    assert out["none"] == 0 and set(out["read"][:4]) == {"fonts/plex-sans-subset.woff2", "katex/katex.min.css", "katex/katex.min.js", "math_widget.js"}
    assert out["libs"] == ["lib katex/katex.min.js", "lib math_widget.js"] and out["ran"] == [{"code": "x = 1"}] and out["other"] == []
    assert out["back"] == [{"w": "trace", "id": 7, "result": {"ok": True, "results": []}}] and out["code"].startswith("<div") and "</script>" not in out["code"][:-9]
    plain = _page(script, "Hello! \\(x^2\\) and\n\n```python\nimport sympy\n```\n")
    assert plain["read"] == [] and plain["ran"] == []
    for other in ("```widget d3\n<p>math</p>\n```", "```widget math\n<p>a page of its own</p>\n```"):
        out = _page(script, other)
        assert out["ran"] == [] and "math_widget.js" not in out["read"]


@node_only
def test_katex_brings_its_fonts_along() -> None:
    out = _page("return W.faces(IN)", (UI / "katex" / "katex.min.css").read_text(encoding="utf-8"))
    assert len(out["faces"]) == 20 and "@font-face" not in out["css"] and "url(" not in out["css"] and ".katex" in out["css"]
    assert {"family": "KaTeX_Main", "style": "italic", "weight": "700", "file": "katex/fonts/KaTeX_Main-BoldItalic.woff2"} in out["faces"]
    assert all((UI / f["file"]).is_file() for f in out["faces"])
