"""The Python stepper of a lesson: what a trace holds, what stops a program, what it may not do, POST /api/teaching/trace, and the
```widget pytrace block on the page. Every program here really runs in the child process. No network, no model."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from core.dialogue import markdown, widget
from core.dialogue.service import DialogueService
from core.hub import ROUTES, Hub
from core.teaching import py_tracer
from core.teaching.py_tracer import MAX_CODE, trace
from tests.test_interactive_widgets import _page
from tests.test_ui84fix3 import node_only
from tests.test_ui84s1 import post, raw_get

UI = Path(__file__).resolve().parents[1] / "ui"

FACT = "def fact(n):\n    if n == 0:\n        return 1\n    return n * fact(n - 1)\n\nprint(fact(3))\n"
ROB = """nums = [2, 7, 9, 3, 1]
dp = [0] * len(nums)
dp[0] = nums[0]
dp[1] = max(nums[0], nums[1])
for i in range(2, len(nums)):
    dp[i] = max(dp[i - 1], dp[i - 2] + nums[i])
print(dp[-1])
"""


def plain(v: dict[str, Any]) -> Any:
    if v["t"] == "list":
        return [plain(x) for x in v["v"]]
    if v["t"] in ("dict", "obj"):
        return {(plain(k) if isinstance(k, dict) else k): plain(x) for k, x in v["v"]}
    return v.get("v", v["t"]) if v["t"] != "set" else {plain(x) for x in v["v"]}


def variables(step: dict[str, Any], frame: int = -1) -> dict[str, Any]:
    return {n: plain(v) for n, v in step["call_stack"][frame]["locals"]}


def good(code: str) -> list[dict[str, Any]]:
    out = trace(code)
    assert out["ok"] and out["error"] is None and not out["truncated"], out["error"]
    return out["steps"]


# --- what a trace holds -------------------------------------------------------------------------------------------------------

def test_recursion_and_the_call_stack() -> None:
    steps = good(FACT)
    deep = max(steps, key=lambda s: len(s["call_stack"]))
    assert [f["func"] for f in deep["call_stack"]] == ["", "fact", "fact", "fact", "fact"]
    assert [dict(f["locals"])["n"]["v"] for f in deep["call_stack"][1:]] == ["3", "2", "1", "0"]
    assert [(s["func"], s["value"]["v"]) for s in steps if s["event"] == "return" and s["func"]] == [("fact", v) for v in ("1", "1", "2", "6")]
    assert [s["event"] for s in steps].count("call") == 4 and [s["step"] for s in steps] == list(range(1, len(steps) + 1))
    call = next(s for s in steps if s["event"] == "call")
    assert call["line"] == 1 and call["changed_vars"] == [{"frame": 1, "name": "n", "new": True}]
    assert steps[-1]["stdout"] == "6\n" and steps[0]["stdout"] == "" and steps[0]["line"] == 6       # the def line has nothing to show


def test_a_dp_array_cell_by_cell() -> None:
    steps = good(ROB)
    hits = [(s["line"], c["cells"]) for s in steps for c in s["changed_vars"] if c["name"] == "dp" and "cells" in c]
    assert hits == [(4, [0]), (5, [1]), (5, [2]), (5, [3]), (5, [4])]
    assert variables(steps[-1]) == {"nums": ["2", "7", "9", "3", "1"], "dp": ["2", "7", "11", "11", "12"], "i": "4"}


def test_a_dp_table_cell_by_cell() -> None:
    steps = good("m = [[0] * 3 for _ in range(2)]\nfor i in range(2):\n    for j in range(3):\n        m[i][j] = i * 3 + j + 1\n")
    cells = [c["cells"] for s in steps for c in s["changed_vars"] if c["name"] == "m" and "cells" in c]
    assert cells == [[[i, j]] for i in range(2) for j in range(3)]
    assert plain(dict(steps[-1]["call_stack"][0]["locals"])["m"]) == [["1", "2", "3"], ["4", "5", "6"]]


def test_other_values() -> None:
    steps = good("""from __future__ import annotations
from collections import deque, defaultdict, Counter, namedtuple
from dataclasses import dataclass
from typing import List, Optional, NamedTuple, Generic, TypeVar
from fractions import Fraction
import heapq, math
T = TypeVar("T")
class Node:
    def __init__(self, val: int, next: Optional["Node"] = None):
        self.val = val
        self.next = next
    def __repr__(self):
        while True: pass
class P(NamedTuple):
    x: int
    y: int
class Box(Generic[T]):
    __slots__ = ("v",)
    def __init__(self, v): self.v = v
@dataclass
class D:
    a: int
    b: List[int]
a = Node(1); a.next = a
q = deque([1, 2]); g = defaultdict(list); g["k"].append(3); c = Counter("aab")
s = {3, 1}; p = P(1, 2); d = D(1, [2]); f = Fraction(1, 3); e = (1, "x"); h = [3, 1, 2]; b = Box(5)
heapq.heapify(h)
loop = [1]; loop.append(loop)
big = 10 ** 500; long = list(range(1000)); r = math.inf
""")
    v = variables(steps[-1])
    assert v["a"] == {"val": "1", "next": "ref"} and v["q"] == ["1", "2"] and v["g"] == {"'k'": ["3"]} and v["c"] == {"'a'": "2", "'b'": "1"}
    assert v["s"] == {"1", "3"} and v["p"] == {"x": "1", "y": "2"} and v["d"] == {"a": "1", "b": ["2"]} and v["f"] == "1/3" and v["b"] == {"v": "5"}
    assert v["e"] == ["1", "'x'"] and v["h"] == ["1", "3", "2"] and v["loop"] == ["1", "ref"] and "bits" in v["big"] and len(v["long"]) == 60
    raw = dict(steps[-1]["call_stack"][0]["locals"])
    assert raw["long"]["n"] == 1000 and raw["q"]["k"] == "deque" and not {"T", "Node", "math", "D"} & set(raw)


def test_library_code_and_comprehensions_are_not_steps() -> None:
    steps = good("from functools import lru_cache\n@lru_cache(None)\ndef f(n):\n    return n if n < 2 else f(n - 1) + f(n - 2)\nx = [f(i) for i in range(4)]\ny = sorted(x, key=lambda v: -v)\n")
    assert {s["func"] for s in steps} == {"", "f"} and variables(steps[-1]) == {"x": ["0", "1", "1", "2"], "y": ["2", "1", "1", "0"]}
    assert len([s for s in good("x = [i for i in range(300)]\n")]) <= 3


def test_what_is_printed_comes_step_by_step_and_is_capped() -> None:
    steps = good("for i in range(3):\n    print(i, end=' ')\nprint('end')")
    assert [s["stdout"] for s in steps][-1] == "0 1 2 end\n" and "0 1 " in [s["stdout"] for s in steps]
    out = trace("for i in range(100):\n    print('x' * 1000)")
    assert len(out["steps"][-1]["stdout"]) < 4100


# --- what goes wrong ------------------------------------------------------------------------------------------------------------

def test_a_syntax_error() -> None:
    out = trace("x = 1\nif x\n    pass")
    assert not out["ok"] and out["steps"] == [] and out["error"]["type"] == "syntax" and out["error"]["line"] == 2


def test_a_runtime_error_keeps_its_steps() -> None:
    out = trace("def f(a):\n    return a[5]\nx = [1]\nf(x)\n")
    assert out["error"] == {"type": "runtime", "message": "IndexError: list index out of range", "line": 2}
    assert out["steps"][-1]["event"] == "exception" and out["steps"][-1]["value"]["v"].startswith("IndexError") and out["steps"][-1]["func"] == "f"
    assert variables(out["steps"][-1]) == {"a": ["1"]}
    caught = good("def f():\n    raise ValueError('no')\ntry:\n    f()\nexcept ValueError:\n    y = 1\n")
    assert variables(caught[-1]) == {"y": "1"} and [s["event"] for s in caught].count("exception") == 1
    assert trace("{}['k']")["error"]["message"] == "KeyError: 'k'"


@pytest.mark.parametrize("code", ["while True:\n    pass", "while True:\n    try:\n        x = 1\n    except BaseException:\n        pass", "def f(n):\n    return f(n + 1)\nf(0)",
                                  "i = 0\nwhile True:\n    i += 1"])
def test_the_step_limit(code: str) -> None:
    out = trace(code)
    assert out["ok"] and out["truncated"] and len(out["steps"]) == 500
    assert all(len(s["call_stack"]) <= 12 for s in out["steps"])
    if "f(n" in code:
        assert out["steps"][-1]["hidden_frames"] > 200 and out["steps"][-1]["call_stack"][0]["func"] == ""


@pytest.mark.parametrize("code", ["x = 1\ny = sum(1 for _ in iter(int, 1))", "x = 1\ny = 10 ** 10 ** 9", "x = 1\nimport itertools\ny = any(i < 0 for i in itertools.count())",
                                  "import re\nx = 1\nre.match('(a+)+$', 'a' * 60 + 'b')"])
def test_a_program_that_never_ends_is_stopped_with_what_it_did(code: str) -> None:
    begun = time.monotonic()
    out = trace(code)
    assert time.monotonic() - begun < 4 and out["error"]["type"] == "timeout" and out["truncated"]
    assert variables(out["steps"][-1])["x"] == "1"


def test_memory_and_output_are_limited() -> None:
    out = trace("x = 1\ny = [0] * 10 ** 9")
    assert out["error"]["type"] == "runtime" and "MemoryError" in out["error"]["message"]
    out = trace("g = [[('a' * 70) for _ in range(30)] for _ in range(60)]\nfor i in range(1000):\n    g[0][0] = i")
    assert out["truncated"] and 1 < len(out["steps"]) < 500


# --- what it may not do ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("code", [
    "import os", "import sys", "import subprocess", "import socket", "import pathlib", "import shutil", "import urllib.request", "import http.client", "import ctypes",
    "import importlib", "import builtins", "import math, os", "from os import path", "from . import x", "from os.path import join",
    "open('/etc/passwd')", "exec('x = 1')", "eval('1')", "compile('1', 'x', 'eval')", "input()", "__import__('os')", "globals()", "vars()", "f = open\nf('x')",
    "__builtins__", "__builtins__['open']", "x = __loader__", "().__class__.__bases__[0].__subclasses__()", "(lambda: 0).__globals__", "[].__class__", "int.mro()",
    "print(f'{[].__class__}')", "'{0.__class__}'.format(1)", "t = '{0.__cl' + 'ass__}'\nt.format(1)", "str.format('{0.__class__}', 1)", "getattr([], '__cl' + 'ass__')",
    "getattr('', 'format')", "setattr(print, '__code__', 1)", "g = (i for i in [1])\ng.gi_frame.f_back", "try:\n    1 / 0\nexcept Exception as e:\n    e.__traceback__.tb_frame",
    "class T:\n    def __exit__(self, a, b, tb): tb.tb_frame", "class R:\n    def __reduce_ex__(self, p): return 1", "match 1:\n    case int(__class__=c): pass",
    "class A:\n    __match_args__ = ('__class__',)", "type('X', (), {})", "type(int)('X', (), {})", "class S(str): pass\ngetattr([], S('x'))", "def f(__class__): pass",
    "import random\nrandom.__dict__", "from math import __loader__"])
def test_a_way_out_is_refused(code: str) -> None:
    out = trace(code)
    assert not out["ok"] and out["error"]["type"] == "blocked" and "available" in out["error"]["message"], out["error"]


@pytest.mark.parametrize("code", ["import random\nrandom._os", "import dataclasses\ndataclasses.sys", "import dataclasses\ndataclasses.builtins", "import typing\ntyping.sys",
                                  "from typing import get_type_hints", "from typing import ForwardRef", "import functools\nfunctools.update_wrapper", "import string\nstring.Formatter",
                                  "from dataclasses import make_dataclass", "import statistics\nstatistics.sys", "import collections\ncollections._sys", "import re\nre.enum"])
def test_a_module_has_its_public_names_only(code: str) -> None:
    out = trace(code)
    assert not out["ok"] and out["error"]["type"] == "runtime" and out["error"]["message"].split(":")[0] in ("AttributeError", "ImportError"), out["error"]


def test_allowed_modules_work() -> None:
    steps = good("import math, heapq, bisect, itertools, functools, random, copy, string, re, statistics, decimal, collections\nfrom collections.abc import Iterable\n"
                 "def deco(f):\n    @functools.wraps(f)\n    def g(*a): return f(*a)\n    return g\n@deco\ndef h(x): return x + 1\n"
                 "v = [math.gcd(4, 6), bisect.bisect([1, 3], 2), list(itertools.accumulate([1, 2])), functools.reduce(max, [1, 5]), copy.deepcopy([[1]]), string.digits[:2],\n"
                 "     re.sub('a', 'b', 'aa'), statistics.mean([1, 3]), str(decimal.Decimal('1.5')), h(1), h.__name__, isinstance([], Iterable), '{:>3}|{x:.1f}'.format(7, x=2)]\n"
                 "random.seed(1)\nk = 0 <= random.randint(0, 5) <= 5\nif __name__ == '__main__':\n    z = type(k).__name__\n")
    assert variables(steps[-1])["v"] == ["2", "1", ["1", "3"], "5", [["1"]], "'01'", "'bb'", "2", "'1.5'", "2", "'h'", "True", "'  7|2.0'"] and variables(steps[-1])["z"] == "'bool'"


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS sandbox")
def test_behind_the_checks_the_process_itself_can_do_nothing(tmp_path: Path) -> None:
    (tmp_path / "x").write_text("secret")
    cmd = py_tracer.command()
    assert cmd[0] == py_tracer.SANDBOX
    code = (f"import os, socket\nprint(dict(os.environ).keys() - {{'__CF_USER_TEXT_ENCODING', 'LC_CTYPE'}})\n"
            f"for f in (lambda: open({str(tmp_path / 'x')!r}).read(), lambda: open({str(Path(__file__))!r}).read(), lambda: open('/tmp/amadeus-trace-x', 'w'), os.fork,\n"
            "          lambda: os.execv('/bin/ls', ['ls']), lambda: socket.create_connection(('127.0.0.1', 9), 1)):\n    try: f(); print('ALLOWED')\n    except PermissionError: print('no')\n")
    done = subprocess.run([*cmd[:-3], "-S", "-c", code], capture_output=True, text=True, env={}, cwd=tmp_path, timeout=20)
    assert done.stdout.split("\n") == ["set()", *["no"] * 6, ""], done


# --- POST /api/teaching/trace ------------------------------------------------------------------------------------------------------

@pytest.fixture
def hub() -> Any:
    h = Hub(0, heartbeat_s=0.5).start().serve_ui(UI)
    DialogueService("core", publish=h.publish).register(h)
    yield h
    h.stop()


def test_the_endpoint(hub: Hub) -> None:
    assert "api/teaching/trace" in ROUTES
    code, out = post(hub, "api/teaching/trace", {"code": ROB}, origin=f"http://127.0.0.1:{hub.port}")
    assert code == 200 and out["ok"] and out["code"] == ROB and set(out["steps"][0]) == {"step", "line", "event", "func", "call_stack", "stdout", "changed_vars"}
    for bad in ("import os", "x = (", "1 / 0"):
        code, out = post(hub, "api/teaching/trace", {"code": bad})
        assert code == 200 and not out["ok"] and "Traceback" not in str(out) and out["error"]["message"]


def test_the_endpoint_refuses_what_is_not_a_request(hub: Hub) -> None:
    for body, want in (({}, 400), ({"code": 5}, 400), ({"code": "  "}, 400), ({"code": "x" * (MAX_CODE + 1)}, 413), ({"code": "x" * 70000}, 413)):
        code, out = post(hub, "api/teaching/trace", body)
        assert code == want and out["error"]
    for origin in ("http://evil.example", "null"):             # "null" = a widget's own frame: only the page may ask
        assert post(hub, "api/teaching/trace", {"code": "x = 1"}, origin=origin)[0] == 403


def test_no_python_is_a_clean_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(py_tracer, "command", lambda: ["/nowhere/python"])
    out = trace("x = 1")
    assert out["error"]["type"] == "unavailable" and out["steps"] == []


# --- the prompt and the page --------------------------------------------------------------------------------------------------------

BLOCK = f"```widget pytrace\n{ROB}```"


def test_the_model_is_told_about_it() -> None:
    assert "```widget pytrace" in markdown.rules("English", "English") and "```widget pytrace" in widget.RULES
    assert widget.extract(f"Here:\n{BLOCK}") == BLOCK and widget.extract("```widget pytrace\n\n```") is None
    assert markdown.for_history(f"A.\n\n{BLOCK}\n\nB.") == "A.\n\n(interactive visual)\n\nB."


def test_the_stepper_is_served_from_here_and_only_loaded_when_needed(hub: Hub) -> None:
    code, head, body = raw_get(hub, "/ui/pytrace.js")
    assert code == 200 and head["content-type"].startswith("text/javascript") and b"http" not in body and b"innerHTML" not in body
    assert "pytrace" not in (UI / "index.html").read_text(encoding="utf-8")


@node_only
def test_the_page_runs_the_code_for_its_frame() -> None:
    out = _page("""
      const ran = [], M = window.AmadeusMd.create({ tex() {}, live: W.create({ make: async () => null, trace: async b => { ran.push(b); return { ok: true, steps: [] }; } }) });
      M.render(el, IN, false); const f = el.all('iframe')[0], w = f.contentWindow, none = read.length; say(f, { w: 'hello' }); await tick();
      const first = w.got[0]; say(f, { w: 'trace', id: 7, code: 'x = 1' }); say(f, { w: 'trace', id: 8, code: 5 }); await tick();
      return { none, read, libs: first.libs, code: first.code, ran, back: w.got.slice(1), attrs: f.attrs };""", BLOCK)
    assert out["none"] == 0 and out["read"] == ["fonts/plex-sans-subset.woff2", "pytrace.js"] and out["libs"] == ["lib pytrace.js"]
    assert out["ran"] == [{"code": "x = 1"}] and out["back"] == [{"w": "trace", "id": 7, "result": {"ok": True, "steps": []}}]
    assert out["code"].startswith("<div") and "</script>" not in out["code"][:-9] and out["attrs"]["sandbox"] == "allow-scripts"


@node_only
def test_another_widget_cannot_have_code_run() -> None:
    out = _page("""
      const ran = [], M = window.AmadeusMd.create({ tex() {}, live: W.create({ make: async () => null, trace: async b => { ran.push(b); } }) });
      M.render(el, IN, false); const f = el.all('iframe')[0]; say(f, { w: 'hello' }); await tick(); say(f, { w: 'trace', id: 1, code: 'x = 1' }); await tick();
      return ran.length;""", "```widget d3\n<p>pytrace</p>\n```")
    assert out == 0
