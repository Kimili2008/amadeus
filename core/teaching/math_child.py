"""The child process of math_solver: runs one SymPy program and writes what it shows, one JSON line per result.

    python -I -S -B math_child.py SITE < program        (started by math_solver only, inside the macOS sandbox)

SITE = the folder with sympy, mpmath and numpy, added behind the standard library; no .pth file or other site setup is run.
The checks on names, attributes and builtins are those of the stepper (trace_child.py). One thing is added: SymPy itself turns
text into code (sympify, parse_expr, lambdify), so what it hands to eval, exec and compile goes through the same checks.

Lines on stdout: a result {"label", "latex", "text", "out"}, its decimal value {"of": index, "numeric"} once that is known,
and at the end {"end", "error", "out"}.
"""

from __future__ import annotations

import ast
import builtins
import importlib.util
import os
import re
import sys
import types
from pathlib import Path
from typing import Any

FILE = "<lesson>"
CPU_S = 5                       # the parent stops everything earlier (math_solver.WALL_S)
MEMORY = 512 << 20
MAX_RESULTS, MAX_NAMED = 30, 8
MAX_LATEX, MAX_TEXT, MAX_LABEL = 8000, 2000, 200
DIGITS = 10

PLAIN = ("math", "cmath", "fractions", "decimal", "itertools", "functools", "__future__")
NUMPY = ("numpy", "numpy.linalg", "numpy.fft", "numpy.polynomial", "numpy.random")
# parts of SymPy that load modules by name, write files, start programs or draw
CLOSED = re.compile(r"sympy\.(?:external|testing|plotting|interactive|conftest|galgebra|printing\.preview|parsing\.(?!sympy_parser$).*"
                    r"|utilities\.(?:autowrap|codegen|runtests|pytest|tmpfiles|source|magic|pkgdata|matchpy_connector|_compilation)|.*\btests\b)(?:\.|$)")
LEFT_OUT = {"import_module", "test", "doctest", "preview", "source", "init_session", "autowrap", "ufuncify", "binary_function",
            "load", "save", "savez", "savez_compressed", "fromfile", "memmap", "genfromtxt", "loadtxt", "savetxt", "fromregex", "show_config", "show_runtime",
            "get_include", "info"}
OWNERS = ("sympy", "mpmath", "numpy")

_spec = importlib.util.spec_from_file_location("trace_child", Path(__file__).with_name("trace_child.py"))
tc: Any = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(tc)  # type: ignore[union-attr]
Blocked = tc.Blocked


def allowed(name: Any) -> bool:
    return type(name) is str and (name in PLAIN + NUMPY or name == "sympy" or (name.startswith("sympy.") and "._" not in name and not CLOSED.match(name)))


def inside(name: Any) -> bool:
    """What the code SymPy writes for itself may import."""
    return allowed(name) or name == "mpmath"


# --- modules and builtins ------------------------------------------------------------------------------------------------------

def owned(v: Any) -> bool:
    """Something of the library itself, not a helper a module of it has imported from elsewhere."""
    where = getattr(v, "__module__", None)
    return type(where) is not str or where.split(".")[0] in OWNERS


class Modules:
    """The modules as a program sees them: copies with public names, like trace_child.module, and their submodules on demand."""

    def __init__(self, out: Any) -> None:
        self.out, self.made = out, {}

    def get(self, name: str) -> Any:
        if name in PLAIN:
            return tc.module(name, self.made)
        if name in self.made:
            return self.made[name]
        __import__(name)
        real = sys.modules[name]
        m = self.made[name] = types.ModuleType(name)
        for n in getattr(real, "__all__", None) or list(vars(real)):
            v = getattr(real, n, None)
            if not n.startswith("_") and n not in LEFT_OUT and not isinstance(v, types.ModuleType) and owned(v):
                setattr(m, n, v)

        def part(n: str) -> Any:             # an unknown attribute; Python would look in sys.modules after an AttributeError
            sub = f"{name}.{n}"
            if sub in sys.modules and allowed(sub):
                return self.get(sub)
            if sub in sys.modules or isinstance(getattr(real, n, None), types.ModuleType):
                raise Blocked(f"{sub} is not available here")
            raise AttributeError(f"module '{name}' has no attribute '{n}'")

        m.__dict__["__getattr__"] = part
        if name.split(".")[0] == "sympy":
            self.printing(m)
        return m

    def printing(self, m: Any) -> None:
        import sympy

        def pretty(expr: Any, **kw: Any) -> None:
            self.out.print(sympy.pretty(expr, **kw))

        for n, fn in (("pprint", pretty), ("pretty_print", pretty), ("init_printing", lambda *_a, **_k: None),
                      ("print_latex", lambda expr, **kw: self.out.print(sympy.latex(expr, **kw)))):
            if n in m.__dict__:
                setattr(m, n, fn)

    def loader(self, ok: Any, refuse: type[BaseException]) -> Any:
        def load(name: str, _g: Any = None, _l: Any = None, fromlist: Any = (), level: int = 0) -> Any:
            if type(name) is not str or level or not ok(name):
                raise refuse("this import is not available here")
            m = self.get(name)
            for n in fromlist or ():         # from sympy import stats: a part that is not loaded yet
                if type(n) is str and name.startswith("sympy") and n not in m.__dict__ and ok(f"{name}.{n}"):
                    if hasattr(sys.modules[name], "__path__") and importlib.util.find_spec(f"{name}.{n}"):
                        self.get(f"{name}.{n}")
            return m if fromlist else self.get(name.split(".")[0])
        return load


def guard_text(names: dict[str, Any], loader: Any) -> None:
    """eval, exec and compile as SymPy's modules find them: the text is checked, and it runs with the program's builtins."""
    run, execute, make = builtins.eval, builtins.exec, builtins.compile
    names = {**names, "__import__": loader}
    raw = {id(v) for n, v in vars(builtins).items() if isinstance(v, types.BuiltinFunctionType) and names.get(n) is not v}
    public = types.SimpleNamespace(**{n: v for n, v in names.items() if not n.startswith("_")})

    def of_sympy(frame: Any) -> bool:
        return str(frame.f_globals.get("__name__")).split(".")[0] == "sympy"

    def checked(code: Any, mode: str) -> Any:
        if isinstance(code, types.CodeType):                 # made by compile_ below
            return code
        tree = code if isinstance(code, ast.AST) else ast.parse(code.lstrip(" \t") if isinstance(code, str) else code, "<text>", mode)
        try:
            tc.check(tree, lambda _name: True)               # an import is decided by the loader: lambdify goes on without SciPy
        except Blocked as e:
            raise Blocked(e.args[0]) from None
        return make(tree, "<text>", mode, dont_inherit=True)

    def space(frame: Any, g: Any, loc: Any) -> tuple[Any, Any]:
        if g is None:                                        # SymPy's own globals, as they are, under the program's builtins
            return {**frame.f_globals, "__builtins__": names}, frame.f_locals if loc is None else loc
        for k in [k for k, v in g.items() if id(v) in raw]:
            del g[k]
        g["__builtins__"] = names
        if isinstance(g.get("builtins"), types.ModuleType):
            g["builtins"] = public
        return g, g if loc is None else loc

    def eval_(code: Any, g: Any = None, loc: Any = None, /) -> Any:
        frame = sys._getframe(1)
        if of_sympy(frame):
            return run(checked(code, "eval"), *space(frame, g, loc))
        return run(code, frame.f_globals if g is None else g, (frame.f_locals if g is None else g) if loc is None else loc)

    def exec_(code: Any, g: Any = None, loc: Any = None, /, **kw: Any) -> None:
        frame = sys._getframe(1)
        if of_sympy(frame):
            execute(checked(code, "exec"), *space(frame, g, loc))
        else:
            execute(code, frame.f_globals if g is None else g, (frame.f_locals if g is None else g) if loc is None else loc, **kw)

    def compile_(code: Any, filename: Any, mode: str, *a: Any, **kw: Any) -> Any:
        return checked(code, mode) if of_sympy(sys._getframe(1)) else make(code, filename, mode, *a, **kw)

    builtins.eval, builtins.exec, builtins.compile = eval_, exec_, compile_  # type: ignore[assignment]


# --- what is shown -------------------------------------------------------------------------------------------------------------

def tidy(x: Any) -> str:
    """A SymPy number in decimals without the zeros at its end."""
    whole, dot, rest = str(x).partition(".")
    digits, e, power = rest.partition("e")
    digits = digits.rstrip("0")
    return whole + (dot + digits if digits else "") + e + power


class Shown:
    def __init__(self, sp: Any, out: Any) -> None:
        self.sp, self.out, self.n = sp, out, 0

    def plain(self, v: Any) -> Any:
        """Values of the standard library and of NumPy as SymPy's."""
        if type(v).__module__ in ("fractions", "decimal"):
            return self.sp.sympify(v)
        if type(v).__module__.split(".")[0] == "numpy":
            if getattr(v, "ndim", 9) == 0:
                return v.item()
            if getattr(v, "ndim", 9) <= 2:
                return self.sp.Matrix(v.tolist())
        return v

    def number(self, v: Any) -> tuple[str | None, bool]:
        """(decimal value, whether it says more than the exact one). None = not a constant."""
        sp = self.sp
        if isinstance(v, bool) or not isinstance(v, (int, float, complex, sp.Expr)):
            return None, False
        v = sp.sympify(v)
        if v.free_symbols or v.has(sp.core.function.AppliedUndef):
            return None, False
        parts = v.evalf(DIGITS, chop=True).as_real_imag()
        if not all(isinstance(p, (sp.Float, sp.Rational)) for p in parts):
            return None, False
        re_, im = (tidy(p.evalf(DIGITS)) for p in parts)
        if parts[1] == 0:
            return re_, not isinstance(v, (sp.Integer, sp.Float))
        text = f"{im}i" if parts[0] == 0 else f"{re_} {'-' if im.startswith('-') else '+'} {im.lstrip('-')}i"
        return text, not all(p.is_Integer or p.is_Float for p in v.as_real_imag())

    def numeric(self, v: Any) -> tuple[str | None, bool]:
        sp = self.sp
        if isinstance(v, sp.Eq):
            return self.numeric(v.rhs)
        if isinstance(v, sp.MatrixBase):
            v = v.tolist() if v.cols > 1 else list(v)
        if isinstance(v, (dict, sp.Dict)):
            pairs = [(self.numeric(k), self.numeric(x)) for k, x in v.items()]
            ok = bool(pairs) and all(a[0] and b[0] for a, b in pairs)
            return ("{" + ", ".join(f"{a[0]}: {b[0]}" for a, b in pairs) + "}" if ok else None), any(a[1] or b[1] for a, b in pairs)
        for kinds, (a, b) in (((list,), "[]"), ((tuple, sp.Tuple), "()"), ((set, frozenset, sp.FiniteSet), "{}")):
            if isinstance(v, kinds):
                items = [self.numeric(x) for x in v]
                return (a + ", ".join(str(x[0]) for x in items) + b if items and all(x[0] for x in items) else None), any(x[1] for x in items)
        return self.number(v)

    def show(self, *args: Any, at: Any = None) -> None:
        """show(label, value), show(value), and a third argument or at={symbol: number}: the values its decimal form is taken at."""
        if not 1 <= len(args) <= 3:
            raise TypeError("show(label, expression) takes a label and one expression")
        label, v = args[:2] if len(args) > 1 else ("", args[0])
        if not isinstance(label, str) and isinstance(v, str):
            label, v = v, label
        at = args[2] if len(args) > 2 else at
        if self.n >= MAX_RESULTS:
            if self.n == MAX_RESULTS:
                self.out.print(f"Only the first {MAX_RESULTS} results are shown")
                self.n += 1
            return
        v = self.plain(v)
        latex = None if isinstance(v, str) or v is None else self.sp.latex(v)
        if latex is not None and len(latex) > MAX_LATEX:     # nobody reads it, and half of it is not LaTeX
            latex = None
        text = str(v)
        tc.write(tc.packed({"label": str(label)[:MAX_LABEL], "latex": latex, "text": text[:MAX_TEXT] + ("..." if len(text) > MAX_TEXT else ""), "out": self.out.take()}))
        self.n += 1
        try:
            value, more = self.numeric(v.subs(at) if at and hasattr(v, "subs") else v)
        except Blocked:
            raise
        except Exception:  # noqa: BLE001 - the exact result stands without it
            return
        if value and (more or at) and len(value) <= MAX_TEXT:
            tc.write(tc.packed({"of": self.n - 1, "numeric": value}))

    def result(self, v: Any) -> bool:
        """A named value worth showing when the program shows nothing itself: not a bare symbol, function or helper."""
        sp = self.sp
        if isinstance(v, (list, tuple, set, dict)):
            return bool(v) and any(self.result(x) for x in (v.values() if isinstance(v, dict) else v))
        return isinstance(v, (sp.Basic, sp.MatrixBase)) and not isinstance(v, (sp.Symbol, sp.core.function.AppliedUndef))


# --- the run ---------------------------------------------------------------------------------------------------------------------

def main() -> None:
    source = sys.stdin.buffer.read().decode("utf-8")
    sys.path.append(sys.argv[1])
    out, last = tc.Printed(), "_last_value"

    def end(kind: str | None = None, message: str | None = None, line: int | None = None) -> None:
        """The last line, and out at once: nothing of the program runs after it."""
        tc.write(tc.packed({"end": True, "error": {"type": kind, "message": message, "line": line} if kind else None, "out": out.take()}))
        os._exit(0)

    try:
        tree = ast.parse(source, FILE)
        tc.check(tree, allowed)
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            e = tree.body[-1]
            tree.body[-1] = ast.copy_location(ast.Assign([ast.copy_location(ast.Name(last, ast.Store()), e)], e.value), e)
        code = compile(tree, FILE, "exec", dont_inherit=True)
    except SyntaxError as e:
        return end("syntax", f"{type(e).__name__}: {e.msg}", e.lineno)
    except Blocked as e:
        return end("blocked", *e.args)
    except (ValueError, RecursionError, MemoryError) as e:
        return end("syntax", tc.said(e))

    import sympy

    modules, space = Modules(out), tc.namespace(out)
    names, shown = space["__builtins__"], Shown(sympy, out)
    names["__import__"] = modules.loader(allowed, Blocked)
    space["show"] = shown.show
    execute = builtins.exec
    guard_text(names, modules.loader(inside, ImportError))
    tc.limits(CPU_S, MEMORY)
    sys.modules["__main__"] = types.ModuleType("__main__")
    sys.stdin = sys.stdout = sys.stderr = None  # type: ignore[assignment]
    try:
        execute(code, space)  # noqa: S102 - the purpose of this process
        if not shown.n:
            value = space.get(last)
            if value is not None:
                shown.show(value)
            else:
                own = dict.fromkeys(n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))   # not what an import * brought
                for n, v in [(n, space[n]) for n in own if n in space and not n.startswith("_") and shown.result(space[n])][-MAX_NAMED:]:
                    shown.show(n, v)
    except SystemExit:
        end()
    except BaseException as e:  # noqa: BLE001 - whatever the program ended with
        line, tb = None, e.__traceback__
        while tb is not None:
            line = tb.tb_lineno if tb.tb_frame.f_code.co_filename == FILE else line
            tb = tb.tb_next
        if isinstance(e, Blocked):
            end("blocked", str(e.args[0]), line)
        try:
            words = " ".join(str(e).split())
        except Exception:  # noqa: BLE001 - a __str__ of the program
            words = ""
        end("runtime", (type(e).__name__ + (": " + words if words else ""))[:300], line)
    end()


if __name__ == "__main__":
    main()
