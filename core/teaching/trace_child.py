"""The child process of py_tracer: runs one lesson program under sys.settrace and writes what happens, one JSON line per step.

    python -I -S -B trace_child.py < program        (started by py_tracer only, inside the macOS sandbox)

Standard library only, and nothing of this project: the process knows no path, key or setting of the app. The guards here
(names, attributes, modules) keep the program inside the language; the resource limits and the sandbox hold if one of them fails.

Lines on stdout: a step {"line", "event", "func", "stack", "changed", "out", "value"?}, and at the end {"end", "truncated", "error"}.
A value is tagged: {"t": "v", "v"} a scalar as text, "list" (k: list | tuple | deque) and "set" with items, "dict" with
[key, value] pairs, "obj" with [attribute, value] pairs, "ref" = something it is itself part of, "more" = deeper than shown.
"n" is the real length where items were left out.
"""

from __future__ import annotations

import ast
import builtins
import collections
import functools
import json
import os
import re
import resource
import sys
import time
import types
from typing import Any

FILE = "<lesson>"
MAX_STEPS = 500
RUN_S = 2.0                     # the parent stops everything a little later, also inside one long operation
MEMORY = 256 << 20              # on top of what the interpreter has mapped at the start
MAX_OUT = 4000                  # characters printed
MAX_BYTES = 3_000_000           # of all steps together
MAX_FRAMES = 12                 # of a deep recursion: the outermost one and the innermost ones
MAX_ITEMS, MAX_ROW, MAX_TEXT, MAX_DEPTH, MAX_NODES = 60, 30, 80, 5, 1200

MODULES = ("math", "collections", "heapq", "bisect", "itertools", "functools", "typing", "dataclasses", "random", "copy", "string",
           "re", "statistics", "fractions", "decimal")
ALSO = ("collections.abc", "__future__")
# public names that would read an attribute or run code named by a string, and so go around the checks below
LEFT_OUT = {"functools": {"update_wrapper", "singledispatch", "singledispatchmethod", "WRAPPER_ASSIGNMENTS", "WRAPPER_UPDATES"},
            "string": {"Formatter"}, "dataclasses": {"make_dataclass"}, "random": {"SystemRandom"}}
BUILTINS = ("abs all any ascii bin bool bytearray bytes callable chr classmethod complex dict divmod enumerate filter float format frozenset hash hex id "
            "int isinstance issubclass iter len list map max min next object oct ord pow property range repr reversed round set slice sorted staticmethod "
            "str sum super tuple zip NotImplemented Ellipsis").split()
CLOSED = ("open exec eval compile input globals locals vars dir breakpoint help memoryview exit quit").split()
# double-underscore names a program may define or use; every other one is refused before anything runs
DUNDERS = {f"__{n}__" for n in (
    "name init new repr str len eq ne lt le gt ge hash bool int float index iter next reversed contains getitem setitem delitem missing call "
    "add radd iadd sub rsub isub mul rmul imul truediv rtruediv floordiv rfloordiv mod rmod divmod pow rpow neg pos abs invert and or xor lshift "
    "rshift matmul round enter exit post_init slots doc").split()}
# attributes without underscores that lead from a generator, traceback or function to the interpreter's own frames and names
INNER = re.compile(r"(?:gi|cr|ag)_(?:frame|code|running|await|yieldfrom|suspended|origin)|f_(?:back|globals|locals|builtins|code|lasti|lineno|trace\w*)"
                   r"|tb_(?:frame|next|lasti|lineno)|co_(?:code|consts|names|filename)|mro|format_map|with_traceback|_evaluate")


class Blocked(Exception):
    """Something the stepper does not run."""


# --- what a program may say ---------------------------------------------------------------------------------------------------

def bad_name(name: Any) -> bool:
    return type(name) is not str or (name.startswith("__") and name.endswith("__") and name not in DUNDERS) or INNER.fullmatch(name) is not None


def allowed(name: Any) -> bool:
    return name in MODULES + ALSO


def check(tree: ast.AST, allowed: Any = allowed) -> None:
    """Refuse the program before it starts: (message, line) in the exception. `allowed` = the modules it may import."""
    def no(node: Any, what: str) -> None:
        raise Blocked(what, getattr(node, "lineno", None))

    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if not allowed(a.name):
                    no(n, f"import {a.name} is not available here")
        elif isinstance(n, ast.ImportFrom):
            if n.level or not allowed(n.module):
                no(n, f"import from {n.module or '.'} is not available here")
        elif isinstance(n, ast.Attribute):
            if bad_name(n.attr):
                no(n, f".{n.attr} is not available here")
            if n.attr == "format" and not (isinstance(n.value, ast.Constant) and isinstance(n.value.value, str) and "__" not in n.value.value):
                no(n, ".format is only available on a plain text literal; use an f-string")
        elif isinstance(n, ast.MatchClass) and any(bad_name(k) for k in n.kwd_attrs):
            no(n, "this pattern is not available here")
        for field in ("id", "name", "arg", "asname", "rest"):     # variables, functions, classes, parameters, aliases, captures
            v = getattr(n, field, None)
            if isinstance(v, str) and bad_name(v) and not INNER.fullmatch(v):
                no(n, f"{v} is not available here")


def guarded(fn: Any) -> Any:
    def call(obj: Any, name: Any, *rest: Any) -> Any:
        if bad_name(name) or name == "format":
            raise Blocked(f"the attribute {name if type(name) is str else '?'} is not available here")
        return fn(obj, name, *rest)
    return call


def closed(name: str) -> Any:
    def call(*_a: Any, **_k: Any) -> Any:
        raise Blocked(f"{name}() is not available here")
    return call


class Hint:
    """Every name of `typing`: it can be written wherever an annotation can, and does nothing (the real ones evaluate text)."""

    def __getitem__(self, _x: Any) -> Hint:
        return self

    def __call__(self, *_a: Any, **_k: Any) -> Hint:
        return self

    def __or__(self, _x: Any) -> Hint:
        return self

    __ror__ = __or__

    def __mro_entries__(self, _bases: Any) -> tuple:
        return ()


class DictHint(Hint):
    def __mro_entries__(self, _bases: Any) -> tuple:
        return (dict,)


def wraps(wrapped: Any) -> Any:
    def mark(fn: Any) -> Any:
        fn.__name__, fn.__doc__ = getattr(wrapped, "__name__", fn.__name__), getattr(wrapped, "__doc__", None)
        return fn
    return mark


def module(name: str, made: dict[str, Any]) -> Any:
    """A copy of a module with its public names only: the real ones carry `sys`, `builtins` and others along."""
    if name in made:
        return made[name]
    real = __import__(name, fromlist=["*"])
    public = getattr(real, "__all__", None) or [n for n in vars(real) if not n.startswith("_")]
    m = made[name] = types.ModuleType(name)
    for n in public:
        v = getattr(real, n, None)
        if n.startswith("_") or n in LEFT_OUT.get(name, ()) or isinstance(v, types.ModuleType):
            continue
        setattr(m, n, Hint() if name == "typing" else v)
    if name == "typing":
        same = lambda x: x  # noqa: E731
        for n in ("get_type_hints", "get_args", "get_origin", "ForwardRef"):
            m.__dict__.pop(n, None)
        m.__dict__.update(TYPE_CHECKING=False, cast=lambda _t, v: v, final=same, overload=same, override=same, runtime_checkable=same,
                          no_type_check=same, TypedDict=DictHint(), NamedTuple=real.NamedTuple)
    elif name == "functools":
        m.__dict__["wraps"] = wraps
    elif name == "collections":
        m.__dict__["abc"] = module("collections.abc", made)
    return m


class Printed:
    def __init__(self) -> None:
        self.size, self.new = 0, ""

    def print(self, *args: Any, sep: Any = " ", end: Any = "\n", file: Any = None, flush: Any = False) -> None:
        text = (" " if sep is None else sep).join([str(a) for a in args]) + ("\n" if end is None else end)
        if file is not None:
            file.write(text)
            return
        room = MAX_OUT - self.size
        if room > 0:
            self.new += text[:room] + ("\n..." if len(text) > room else "")
        self.size += len(text)

    def take(self) -> str:
        text, self.new = self.new, ""
        return text


def namespace(out: Printed) -> dict[str, Any]:
    made: dict[str, Any] = {}

    def load(name: str, _g: Any = None, _l: Any = None, fromlist: Any = (), level: int = 0) -> Any:
        if type(name) is not str or level or name not in MODULES + ALSO:
            raise Blocked("this import is not available here")
        if name == "collections.abc" and not fromlist:
            return module("collections", made)
        return module(name, made)

    def kind(*args: Any) -> Any:                         # type(x) only; the class of a class would build classes from text
        if len(args) != 1:
            raise Blocked("type() with three arguments is not available here")
        return kind if isinstance(args[0], type) else type(args[0])

    names = {n: getattr(builtins, n) for n in BUILTINS}
    names.update({n: v for n, v in vars(builtins).items() if isinstance(v, type) and issubclass(v, BaseException)})
    names.update({n: closed(n) for n in CLOSED})
    names.update(getattr=guarded(getattr), hasattr=guarded(hasattr), setattr=guarded(setattr), delattr=guarded(delattr), type=kind, print=out.print,
                 __import__=load, __build_class__=builtins.__build_class__, __name__="builtins")
    return {"__name__": "__main__", "__builtins__": names}


# --- what is seen ---------------------------------------------------------------------------------------------------------------

HIDDEN = (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, types.MethodType, type(functools.lru_cache(len)), functools.partial, type, Hint,
          classmethod, staticmethod, property)
PLAIN = (int, float, complex, str, bytes, bytearray, range, slice)


class View:
    """One step's values as JSON. Never calls the program's own code (a __repr__ of its own could do anything, or never end)."""

    def __init__(self) -> None:
        self.nodes = 0

    def text(self, v: Any) -> str:
        t = type(v)
        if t is int and v.bit_length() > 300:
            return f"int, {v.bit_length()} bits"
        if t in (str, bytes, bytearray) and len(v) > MAX_TEXT:
            return repr(v[:MAX_TEXT]) + "…"
        if v is None or v is Ellipsis or v is NotImplemented or t in PLAIN or t is bool:
            return repr(v)
        if t.__module__ in ("fractions", "decimal") and t.__name__ in ("Fraction", "Decimal"):
            return str(v)[:MAX_TEXT]
        if isinstance(v, (types.FunctionType, types.BuiltinFunctionType, type)):
            return v.__name__
        return f"<{t.__name__}>"

    def see(self, v: Any, depth: int = 0, path: tuple[int, ...] = ()) -> dict[str, Any]:
        self.nodes += 1
        t = type(v)
        for base, kind in ((list, "list"), (tuple, "tuple"), (collections.deque, "deque"), (dict, "dict"), (set, "set"), (frozenset, "set")):
            if issubclass(t, base):
                break
        else:
            fields = self.fields(v, t)
            if fields is None:
                return {"t": "v", "v": self.text(v)}
            base, kind = object, "obj"
        if id(v) in path:
            return {"t": "ref"}
        if depth >= MAX_DEPTH or self.nodes > MAX_NODES:
            return {"t": "more"}
        path += (id(v),)
        limit = MAX_ITEMS if depth == 0 else MAX_ROW
        if kind == "obj":
            return {"t": "obj", "k": t.__name__, "v": [[n, self.see(x, depth + 1, path)] for n, x in fields[:MAX_ROW]]}
        size = base.__len__(v)
        items: list[Any] = []
        for x in (dict.items(v) if kind == "dict" else base.__iter__(v)):
            if len(items) >= limit:
                break
            items.append([self.see(x[0], depth + 1, path), self.see(x[1], depth + 1, path)] if kind == "dict" else self.see(x, depth + 1, path))
        out: dict[str, Any] = {"t": kind if kind in ("dict", "set") else "list", "v": items}
        if out["t"] == "list":
            out["k"] = kind
            names = t.__dict__.get("_fields") if kind == "tuple" and t is not tuple else None
            if isinstance(names, tuple) and len(names) == len(items):
                return {"t": "obj", "k": t.__name__, "v": [[str(n), x] for n, x in zip(names, items, strict=True)]}
        elif kind == "set":
            items.sort(key=lambda x: (len(x["v"]), x["v"]) if x["t"] == "v" else (999, ""))
        if size > len(items):
            out["n"] = size
        return out

    @staticmethod
    def fields(v: Any, t: type) -> list[tuple[str, Any]] | None:
        """The attributes of an object of a class of the program, read past any __getattr__ or property of its own."""
        if t.__module__ != "__main__" or isinstance(v, type):
            return None
        out: list[tuple[str, Any]] = []
        for c in reversed(t.__mro__):
            slots = c.__dict__.get("__slots__", ())
            for n in (slots,) if isinstance(slots, str) else tuple(slots):
                d = c.__dict__.get(n)
                if isinstance(d, types.MemberDescriptorType):
                    try:
                        out.append((n, d.__get__(v, t)))
                    except AttributeError:
                        pass
        try:
            out += list(object.__getattribute__(v, "__dict__").items())
        except AttributeError:
            pass
        return [(str(n), x) for n, x in out if not isinstance(x, HIDDEN)]


def cells(old: dict[str, Any], new: dict[str, Any]) -> list[Any] | None:
    """Which items of a list, table or dict are not what they were. None = the whole value is another one."""
    if old["t"] != new["t"] or old.get("k") != new.get("k") or new["t"] not in ("list", "dict"):
        return None
    if new["t"] == "dict":
        was = {json.dumps(k): v for k, v in old["v"]}
        return [i for i, (k, v) in enumerate(new["v"]) if was.get(json.dumps(k)) != v]
    out: list[Any] = []
    for i, x in enumerate(new["v"]):
        o = old["v"][i] if i < len(old["v"]) else None
        if o == x:
            continue
        if o and o["t"] == x["t"] == "list" and len(o["v"]) == len(x["v"]):
            out += [[i, j] for j, (a, b) in enumerate(zip(o["v"], x["v"], strict=True)) if a != b]
        else:
            out.append(i)
    return out


class Tracer:
    def __init__(self, tree: ast.Module, out: Printed, send: Any) -> None:
        self.out, self.send = out, send
        self.end_at = time.monotonic() + RUN_S
        self.steps = 0
        self.serial = 0
        self.ids: dict[Any, int] = {}                        # frame -> its number, so a new call is never taken for an old one
        self.was: dict[int, dict[str, Any]] = {}
        self.raised: Any = None                              # the frame an exception is leaving
        self.last: tuple[Any, int] | None = None
        self.loops = {n.lineno for n in ast.walk(tree) if isinstance(n, (ast.For, ast.While))}
        self.setup: set[int] = set()                         # top-level lines that only define things: nothing to see there
        for n in tree.body:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                self.setup.update(range(n.lineno, (n.end_lineno or n.lineno) + 1))
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.setup.update([n.lineno, *(d.lineno for d in n.decorator_list)])
        self.doc = {n.lineno for n in tree.body[:1] if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}

    @staticmethod
    def shown(frame: Any) -> bool:
        """A function or the program itself; not a lambda, a comprehension, a class body or library code."""
        c = frame.f_code
        return c.co_filename == FILE and (c.co_name == "<module>" or (not c.co_name.startswith("<") and bool(c.co_flags & 1)))

    def trace(self, frame: Any, event: str, arg: Any) -> Any:
        if time.monotonic() > self.end_at:
            self.finish(True, {"type": "timeout", "message": f"Stopped after {RUN_S:g} seconds", "line": None})
        if not self.shown(frame):
            return self.trace if frame.f_code.co_filename == FILE else None     # still watched for the time
        name, line, top = frame.f_code.co_name, frame.f_lineno, frame.f_code.co_name == "<module>"
        if event == "line":
            self.raised = None
            if (top and line in self.setup | self.doc) or (self.last == (frame, line) and line not in self.loops):
                return self.trace
        elif event == "call":
            if top:
                return self.trace
        elif event == "exception":
            if arg[0] in (StopIteration, GeneratorExit) or self.raised is not None:      # it is passing through: shown where it began
                self.raised = frame if self.raised is not None else None
                return self.trace
            self.raised = frame
        elif event == "return":
            if self.raised is frame:                                                     # it did not return, the exception left it
                self.ids.pop(frame, None)
                return self.trace
        else:
            return self.trace
        self.last = (frame, line)
        if self.steps >= MAX_STEPS:
            self.finish(True, None)
        self.steps += 1
        self.step(frame, event, arg, "" if top else name, line)
        if event == "return" and not frame.f_code.co_flags & 0x20:                       # a generator goes on in the same frame
            self.ids.pop(frame, None)
        return self.trace

    def step(self, frame: Any, event: str, arg: Any, name: str, line: int) -> None:
        frames, f = [], frame
        while f is not None:
            if self.shown(f):
                frames.append(f)
            f = f.f_back
        frames.reverse()
        left_out = max(0, len(frames) - MAX_FRAMES)
        if left_out:
            frames = frames[:1] + frames[1 + left_out:]
        view, now, stack, changed = View(), {}, [], []
        for i, f in enumerate(frames):
            if f not in self.ids:
                self.serial += 1
                self.ids[f] = self.serial
            values = {n: view.see(v) for n, v in dict(f.f_locals).items() if not n.startswith("__") and not n.startswith(".") and not isinstance(v, HIDDEN)}
            now[self.ids[f]] = values
            old = self.was.get(self.ids[f], {})
            for n, v in values.items():
                if n not in old:
                    changed.append({"frame": i, "name": n, "new": True})
                elif old[n] != v:
                    changed.append({"frame": i, "name": n, "cells": cells(old[n], v)})
            stack.append({"func": "" if f.f_code.co_name == "<module>" else f.f_code.co_name, "line": f.f_lineno, "locals": [[n, v] for n, v in values.items()]})
        self.was = now
        step = {"line": line, "event": event, "func": name, "stack": stack, "changed": changed, "out": self.out.take()}
        if left_out:
            step["hidden"] = left_out
        if event == "return" and name:
            step["value"] = view.see(arg)
        elif event == "exception":
            step["value"] = {"t": "v", "v": said(arg[1] if isinstance(arg[1], BaseException) else arg[0]())}
        if not self.send(step):
            self.finish(True, None)

    def finish(self, truncated: bool, error: dict[str, Any] | None) -> None:
        """The last line, and out at once: a program that catches everything cannot go on."""
        self.send({"end": True, "truncated": truncated, "error": error, "out": self.out.take()}, last=True)
        os._exit(0)


def said(exc: BaseException) -> str:
    """An exception in one line, without running a __str__ of the program."""
    args = [a if type(a) is str and not isinstance(exc, KeyError) else View().text(a) for a in BaseException.args.__get__(exc)]
    return (type(exc).__name__ + (": " + ", ".join(args) if args else ""))[:300]


def limits(cpu_s: int = 3, memory: int = MEMORY) -> None:
    for name, n in (("RLIMIT_CPU", cpu_s),("RLIMIT_CORE", 0), ("RLIMIT_FSIZE", 0), ("RLIMIT_NOFILE", 32)):
        try:
            resource.setrlimit(getattr(resource, name), (n, n))
        except (ValueError, OSError):
            pass
    # macOS refuses an address space limit below what is mapped (hundreds of GB of shared cache): find that floor, then add
    def fits(n: int) -> bool:
        try:
            resource.setrlimit(resource.RLIMIT_AS, (n, resource.RLIM_INFINITY))
            return True
        except (ValueError, OSError):
            return False

    if sys.platform == "darwin":
        low, high = 0, 1 << 50
        while high - low > 16 << 20:
            mid = (low + high) // 2
            low, high = (low, mid) if fits(mid) else (mid, high)
        fits(high + memory)
    else:
        fits(memory * 2)


def packed(row: dict[str, Any]) -> bytes:
    return json.dumps(row, ensure_ascii=True, separators=(",", ":")).encode() + b"\n"


def write(data: bytes) -> None:
    while data:
        data = data[os.write(1, data):]


def main() -> None:
    source = sys.stdin.buffer.read().decode("utf-8")
    total = 0

    def send(row: dict[str, Any], last: bool = False) -> bool:
        nonlocal total
        data = packed(row)
        total += len(data)
        if total > MAX_BYTES and not last:
            return False
        write(data)
        return True

    def end(kind: str, message: str, line: int | None) -> None:
        send({"end": True, "truncated": False, "out": out.take(), "error": {"type": kind, "message": message, "line": line}}, last=True)

    out = Printed()
    try:
        tree = ast.parse(source, FILE)
        check(tree)
        code = compile(tree, FILE, "exec", dont_inherit=True)
    except SyntaxError as e:
        return end("syntax", f"{type(e).__name__}: {e.msg}", e.lineno)
    except Blocked as e:
        return end("blocked", *e.args)
    except (ValueError, RecursionError, MemoryError) as e:
        return end("syntax", said(e), None)
    space = namespace(out)
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    for name in sorted(x for x in names if x):              # before the limits and the clock
        __import__(name, fromlist=["*"])
    limits()
    sys.modules["__main__"] = types.ModuleType("__main__")  # dataclasses looks a class's module up
    sys.stdin = sys.stdout = sys.stderr = None  # type: ignore[assignment]
    tracer = Tracer(tree, out, send)
    try:
        sys.settrace(tracer.trace)
        try:
            exec(code, space)  # noqa: S102 - the purpose of this process
        finally:
            sys.settrace(None)
    except SystemExit:
        tracer.finish(False, None)
    except BaseException as e:  # noqa: BLE001 - whatever the program ended with
        line, tb = None, e.__traceback__
        while tb is not None:
            line = tb.tb_lineno if tb.tb_frame.f_code.co_filename == FILE else line
            tb = tb.tb_next
        blocked = isinstance(e, Blocked)
        tracer.finish(False, {"type": "blocked" if blocked else "runtime", "message": str(e.args[0]) if blocked else said(e), "line": line})
    tracer.finish(False, None)


if __name__ == "__main__":
    main()
