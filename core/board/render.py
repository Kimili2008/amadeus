"""board_render: a clean figure for the board, made here from data, never from code a model wrote.

    render({"kind": "math", "source": "..."})  ->  what the page puts on the board, or RenderError with a short reason

A kind is one entry of KINDS: `register(Kind(name, draw))` adds another one, and nothing else has to change. `draw(source)` gives
the parts of a JSON object for the page: `svg` (shown as a picture, so nothing in it can run), `tex` (set by the page with its own
KaTeX) or `rows` (code as [class, text] pieces). matplotlib and schemdraw are loaded with the first figure that needs them, and use
the font files that come with them and the one in core/board/fonts: nothing is fetched.
"""

from __future__ import annotations

import io
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.board.plot import _TOKEN, PROCESSES, PlotError, check_expr

FONT = Path(__file__).with_name("fonts") / "NotoSansSC-Regular.ttf"      # OFL.txt beside it; for the signs DejaVu Sans has not
MAX_SOURCE, MAX_SVG, MAX_TEX = 12_000, 900_000, 1500
MAX_ROWS, MAX_COLUMNS = 60, 110
MAX_SERIES, MAX_POINTS, MAX_LABEL = 6, 400, 60
MAX_PARTS = 60          # elements of a circuit
SLATE, INK, FAINT, LIVE = "#3F6283", "#2B2925", "#A49D93", "#C2593F"

# what a model is told; the grammar of a source is explained again only when one was wrong (HELP)
TOOL = "Draw a clean figure on the open board. kind: math, code, plot or circuit. Prefer it to describing or sketching one."
SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False, "required": ["kind", "source"], "properties": {
    "kind": {"type": "string", "enum": ["math", "code", "plot", "circuit"]}, "source": {"type": "string", "minLength": 1, "maxLength": MAX_SOURCE}}}  # fmt: skip
LINE = """\
BOARD_RENDER: {"kind":K,"source":S} on one line. K and S:
math: "LaTeX". code: {"lang":"python","text":"..."}
plot: {"x":[0,1],"xlabel":"t","ylabel":"y","series":[{"expr":"x^2","label":"a","style":"solid"}]}; or "points":[[x,y],...] or "process":"brownian"|"quadratic_variation" for expr; draw it, never hand over plotting code; style solid, dashed, faint, dots, bars
circuit: [{"el":"SourceV","dir":"up","label":"V","id":"V"},{"el":"Resistor","dir":"right","label":"R"},{"el":"Line","to":"V.start"}]"""
HELP = {
    "math": "source is one LaTeX formula without $ signs, with every brace and environment closed.",
    "code": 'source is {"lang":"python","text":"the program, with \\n between lines"}.',
    "plot": 'source is {"x":[from,to],"series":[...]}. expr uses only numbers, x or t, + - * / ^ ( ), sin cos tan asin acos atan sinh cosh tanh exp '
            'ln sqrt abs sign floor step min(a,b) max(a,b), e, pi. A series has expr, points or "process" (brownian, quadratic_variation, '
            "random_walk, poisson).",
    "circuit": 'source is a list of elements in drawing order, each from the end of the one before or from "at":"id.anchor". dir is up, down, left or '
               'right; "to":"id.anchor" ends it there; "tox" and "toy" take the same and end level with it. Common el: SourceV, SourceI, Battery, '
               "Resistor, Capacitor, Inductor, Diode, Switch, Opamp, BjtNpn, NFet, Ground, Line, Dot, MeterV, MeterA, Gap.",
}


class RenderError(ValueError):
    """The reason is ours, short, and safe to log and to give back to the model."""


@dataclass(frozen=True)
class Kind:
    name: str
    draw: Callable[[Any], dict[str, Any]]


KINDS: dict[str, Kind] = {}
_lock = threading.Lock()        # matplotlib and schemdraw keep state of their own


def register(kind: Kind) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,23}", kind.name):
        raise ValueError(f"bad kind {kind.name!r}")
    KINDS[kind.name] = kind


def loads(text: str) -> Any:
    """JSON as models write it: a backslash of LaTeX is often left single."""
    text = text.strip()
    try:
        return json.loads(text, strict=False)
    except ValueError:
        try:
            return json.loads(re.sub(r'\\(?!["\\/bfnrtu])|\\(?=u(?![0-9a-fA-F]{4}))', r"\\\\", text), strict=False)
        except ValueError:
            raise RenderError("the JSON is broken") from None


def render(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        if len(raw) > 2 * MAX_SOURCE:
            raise RenderError("too long")
        raw = loads(raw)
    if not isinstance(raw, dict):
        raise RenderError("a JSON object with kind and source is needed")
    kind = KINDS.get(raw["kind"]) if isinstance(raw.get("kind"), str) else None
    if kind is None:
        raise RenderError(f"kind must be one of {', '.join(KINDS)}")
    source = raw.get("source")
    if source in (None, "", [], {}):
        raise RenderError("source is empty")
    if len(source if isinstance(source, str) else json.dumps(source)) > MAX_SOURCE:
        raise RenderError("source is too long")
    try:
        out = kind.draw(source)
    except (RenderError, PlotError) as exc:
        raise RenderError(f"{exc}. {HELP.get(kind.name, '')}".strip()) from None
    except Exception as exc:  # noqa: BLE001 - whatever a library makes of odd data is one failed figure
        raise RenderError(f"it could not be drawn ({type(exc).__name__}). {HELP.get(kind.name, '')}".strip()) from None
    if len(out.get("svg", "")) > MAX_SVG:
        raise RenderError("the picture is too large; use fewer points or elements")
    return {"kind": kind.name, **out}


def ack(out: dict[str, Any]) -> str:
    """All the model hears of a figure that worked."""
    return f"{out['kind']}: on the board"


def _line(v: Any, limit: int = MAX_LABEL) -> str:
    return " ".join(v.split())[:limit] if isinstance(v, str) else ""


def _object(source: Any, kind: type) -> Any:
    got = loads(source) if isinstance(source, str) else source
    if not isinstance(got, kind):
        raise RenderError(f"source must be a JSON {'list' if kind is list else 'object'}")
    return got


# --- math ---------------------------------------------------------------------------------------------------------------------

_LOST = {"\t": "\\t", "\f": "\\f", "\b": "\\b", "\r": "\\r"}      # "\theta" read as a JSON string is a tab and "heta"


def _math(source: Any) -> dict[str, Any]:
    if not isinstance(source, str):
        raise RenderError("source must be text")
    tex = re.sub(r"\n(?=(?:abla|eq?|u|ot|eg|i|mid|leq|geq)\b)", r"\\n", re.sub(r"[\t\f\b\r](?=[A-Za-z])", lambda m: _LOST[m[0]], source)).strip()
    for a, b in (("$$", "$$"), ("\\[", "\\]"), ("\\(", "\\)"), ("$", "$")):
        if tex.startswith(a) and tex.endswith(b) and len(tex) > len(a) + len(b):
            tex = tex[len(a): -len(b)].strip()
    if not tex or len(tex) > MAX_TEX:
        raise RenderError("the formula is empty or too long")
    if re.search(r"\\(?:href|url|includegraphics|html\w*|def|gdef|edef|let|newcommand|input|write)\b", tex):
        raise RenderError("this command is not allowed")
    depth = 0
    for c in re.sub(r"\\[\\{}$]", "", tex):
        depth += (c == "{") - (c == "}")
        if depth < 0:
            break
    begins, ends = (re.findall(rf"\\{w}\{{([^{{}}]*)\}}", tex) for w in ("begin", "end"))
    if depth or sorted(begins) != sorted(ends) or len(re.findall(r"\\left\b", tex)) != len(re.findall(r"\\right\b", tex)):
        raise RenderError("a brace, environment or \\left is not closed")
    if re.search(r"(?<!\\)\$", tex):
        raise RenderError("a $ stands inside the formula")
    return {"tex": tex}


# --- code ---------------------------------------------------------------------------------------------------------------------

def _code(source: Any) -> dict[str, Any]:
    from pygments.lexers import get_lexer_by_name
    from pygments.token import Comment, Keyword, Name, Number, Operator, String
    from pygments.util import ClassNotFound

    if isinstance(source, str) and source.lstrip().startswith("{") and '"text"' in source:
        try:
            source = loads(source)
        except RenderError:
            pass
    text, lang = (source.get("text"), source.get("lang")) if isinstance(source, dict) else (source, "")
    if not isinstance(text, str) or not text.strip():
        raise RenderError("the program is empty")
    if m := re.fullmatch(r"\s*```(\w*)\n(.*?)\n?```\s*", text, re.DOTALL):
        lang, text = lang or m[1], m[2]
    text = text.replace("\r\n", "\n").expandtabs(4).strip("\n")
    lines = text.split("\n")
    if len(lines) > MAX_ROWS or max(map(len, lines)) > MAX_COLUMNS:
        raise RenderError(f"at most {MAX_ROWS} lines of {MAX_COLUMNS} signs")
    lang = _line(lang, 24).lower()
    try:
        lexer = get_lexer_by_name(lang or "text", stripnl=False, ensurenl=False)
    except ClassNotFound:
        lang, lexer = "", get_lexer_by_name("text", stripnl=False, ensurenl=False)
    classes = ((Comment, "c"), (String, "s"), (Number, "n"), (Keyword, "k"), (Name.Function, "f"), (Name.Class, "f"), (Name.Builtin, "b"),
               (Name.Decorator, "f"), (Operator.Word, "k"))  # fmt: skip
    rows: list[list[list[str]]] = [[]]
    for token, piece in lexer.get_tokens(text):
        name = next((c for t, c in classes if token in t), "")
        for n, part in enumerate(piece.split("\n")):
            if n:
                rows.append([])
            if part and rows[-1] and rows[-1][-1][0] == name:
                rows[-1][-1][1] += part
            elif part:
                rows[-1].append([name, part])
    return {"lang": lang, "rows": rows}


# --- plot ---------------------------------------------------------------------------------------------------------------------

def _plain(expr: Any) -> Any:
    """The same formula as Python or LaTeX writes it: x**2, np.sin(x), \\sin(x)."""
    return re.sub(r"\b(?:np|numpy|math)\.|\\(?=[A-Za-z])", "", expr).replace("**", "^") if isinstance(expr, str) else expr


def _function(text: str) -> Callable[[Any], Any]:
    """The formula check_expr has accepted, worked out on an array. The same reading as `compile` in ui/board_core.js."""
    import numpy as np

    names: dict[str, Any] = {"sin": np.sin, "cos": np.cos, "tan": np.tan, "asin": np.arcsin, "acos": np.arccos, "atan": np.arctan, "sinh": np.sinh,
                             "cosh": np.cosh, "tanh": np.tanh, "exp": np.exp, "ln": np.log, "log": np.log, "sqrt": np.sqrt, "abs": np.abs, "sign": np.sign,
                             "floor": np.floor, "step": lambda v: np.where(v >= 0, 1.0, 0.0), "min": np.minimum, "max": np.maximum}  # fmt: skip
    tokens = [m[1] or m[2] or m[3] for m in _TOKEN.finditer(text.strip())]

    def run(x: Any) -> Any:
        at = 0

        def peek() -> str:
            return tokens[at] if at < len(tokens) else ""

        def total() -> Any:
            nonlocal at
            a = product()
            while peek() in ("+", "-"):
                at += 1
                a = a + product() if tokens[at - 1] == "+" else a - product()
            return a

        def product() -> Any:
            nonlocal at
            a = signed()
            while True:
                if peek() in ("*", "/"):
                    at += 1
                    a = a * signed() if tokens[at - 1] == "*" else a / signed()
                elif re.match(r"[\d.A-Za-z(]", peek()):
                    a = a * signed()
                else:
                    return a

        def signed() -> Any:
            nonlocal at
            minus = False
            while peek() in ("+", "-"):
                minus ^= peek() == "-"
                at += 1
            a = atom()
            if peek() == "^":
                at += 1
                a = np.power(a, signed())
            return -a if minus else a

        def atom() -> Any:
            nonlocal at
            t = tokens[at]
            at += 1
            if re.match(r"[\d.]", t):
                return np.full_like(x, float(t))
            if t in names:
                at += 1         # (
                a = total()
                if t in ("min", "max"):
                    at += 1     # ,
                    a = names[t](a, total())
                else:
                    a = names[t](a)
                at += 1         # )
                return a
            if t == "(":
                a = total()
                at += 1
                return a
            return x if t in ("x", "t") else np.full_like(x, np.e if t == "e" else np.pi)

        with np.errstate(all="ignore"):
            return total()

    return run


def _process(name: str, end: float) -> tuple[Any, Any]:
    """One sample path on [0, end]; always the same one, and the quadratic variation is that of the same Brownian path."""
    import numpy as np

    rnd = np.random.default_rng(7)
    if name == "random_walk":
        n = 40
        return np.linspace(0, end, n + 1), np.concatenate([[0], np.cumsum(rnd.choice([-1, 1], n))])
    if name == "poisson":
        times = np.cumsum(rnd.exponential(end / 6, 40))
        times = times[times < end]
        return np.concatenate([[0], np.repeat(times, 2), [end]]), np.repeat(np.arange(len(times) + 1), 2)
    steps = rnd.normal(0, np.sqrt(end / 400), 400)
    return np.linspace(0, end, 401), np.concatenate([[0], np.cumsum(steps if name == "brownian" else steps**2)])


def _label(text: Any) -> str:
    """A label for matplotlib: what stands between $ signs, or a bare formula like R_1 = 2, is set as mathematics, the rest as words."""
    t = _line(text)
    if not t:
        return ""
    if "$" not in t and re.search(r"[_^\\]", t) and not re.search(r"(?<![\\A-Za-z])[A-Za-z]{3,}|[^\x00-\x7f]", t):
        t = f"${t}$"
    if "$" in t:
        from matplotlib.mathtext import MathTextParser

        try:
            if t.count("$") % 2 == 0:
                MathTextParser("path").parse(t)
                return t
        except Exception:  # noqa: BLE001 - shown as it was written
            pass
    return t.replace("$", r"\$")


def _figure(w: float, h: float) -> Any:
    _setup()
    from matplotlib.figure import Figure

    return Figure(figsize=(w, h))


_ready = False


def _setup() -> None:
    """The caller holds _lock. Never a window: the pictures are made on the threads of the hub."""
    global _ready
    if _ready:
        return
    import matplotlib

    matplotlib.use("Agg", force=True)
    from matplotlib import font_manager

    families = ["DejaVu Sans"]
    if FONT.is_file():
        font_manager.fontManager.addfont(str(FONT))
        families.append(font_manager.FontProperties(fname=str(FONT)).get_name())
    matplotlib.rcParams.update({"svg.fonttype": "path", "font.family": families, "font.sans-serif": families,
                                "mathtext.fontset": "cm", "font.size": 11, "axes.unicode_minus": True, "svg.hashsalt": "board"})  # fmt: skip
    _ready = True


def _family(text: str) -> str:
    """schemdraw takes one font for a drawing: the bundled one when a sign needs it."""
    import matplotlib

    return matplotlib.rcParams["font.sans-serif"][-1 if re.search(r"[\u2e80-\u9fff\uac00-\ud7af\uff00-\uffef]", text) else 0]


def warm() -> None:
    """The libraries take a second or two the first time: loaded beside the board's workers, not in the middle of an answer."""
    def run() -> None:
        try:
            render({"kind": "plot", "source": {"x": [0, 1], "series": [{"expr": "x"}]}})
            import schemdraw.elements  # noqa: F401
        except Exception:  # noqa: BLE001 - said when a figure is really wanted
            pass

    if not _ready:
        threading.Thread(target=run, daemon=True, name="board-render-warm").start()


def _svg(text: str) -> dict[str, Any]:
    """The picture and its size in pixels of the page (matplotlib counts in points)."""
    start = text.find("<svg")
    m = re.search(r'<svg[^>]*?\bviewBox="([-\d. e]+)"', text)
    if start < 0 or m is None:
        raise RenderError("no picture came out")
    _, _, w, h = map(float, m[1].split())
    return {"svg": re.sub(r"<metadata>.*?</metadata>\s*", "", text[start:], flags=re.DOTALL), "w": round(w * 4 / 3), "h": round(h * 4 / 3)}


def _range(v: Any, name: str) -> tuple[float, float]:
    if not isinstance(v, list) or len(v) != 2 or not all(_number(a) for a in v) or not v[0] < v[1]:
        raise RenderError(f"{name} must be [from, to]")
    return float(v[0]), float(v[1])


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e12


def _plot(source: Any) -> dict[str, Any]:
    spec = _object(source, dict)
    series = spec.get("series")
    if not isinstance(series, list) or not 0 < len(series) <= MAX_SERIES or not all(isinstance(s, dict) for s in series):
        raise RenderError(f"series must have 1 to {MAX_SERIES} entries")
    given = [p for s in series for p in (s.get("points") if isinstance(s.get("points"), list) else [])]
    if not all(isinstance(p, list) and len(p) == 2 and all(_number(v) for v in p) for p in given) or len(given) > MAX_POINTS:
        raise RenderError(f"points must be pairs of numbers, at most {MAX_POINTS}")
    if "x" in spec or not given:
        x0, x1 = _range(spec.get("x"), "x")
    else:
        xs = [p[0] for p in given]
        pad = (max(xs) - min(xs)) * 0.04 or 1.0
        x0, x1 = min(xs) - pad, max(xs) + pad
    limits = _range(spec["y"], "y") if spec.get("y") is not None else None
    with _lock:
        import numpy as np

        fig = _figure(5.0, 3.05)
        ax = fig.add_subplot()
        colours, values, named = iter((SLATE, LIVE, INK, "#5E7F56", "#8A5A83", "#9A7434")), [], False
        for s in series:
            style = s.get("style") if s.get("style") in ("solid", "dashed", "faint", "dots", "bars") else "solid"
            if s.get("dots") is True:
                style = "dots"
            if s.get("points"):
                x, y = (np.array(v, dtype=float) for v in zip(*s["points"], strict=True))
            elif s.get("process") in PROCESSES:
                if x0 != 0:
                    raise RenderError("a process starts at x = 0")
                x, y = _process(s["process"], x1)
            else:
                expr = check_expr(_plain(s.get("expr")))
                x = np.linspace(x0, x1, 600)
                y = np.array(_function(expr)(x), dtype=float)
                if not np.isfinite(y).any():
                    raise RenderError(f"{expr} has no value on this x range")
                y[~np.isfinite(y)] = np.nan
                jumps = np.abs(np.diff(y))       # a pole or a jump is not joined by a line
                spread = np.nanpercentile(y, 95) - np.nanpercentile(y, 5)
                if spread > 0:
                    y[1:][np.nan_to_num(jumps) > 4 * spread] = np.nan
            values.append(y[np.isfinite(y)])
            name, colour = _label(s.get("label")), FAINT if style == "faint" else next(colours)
            named = named or bool(name)
            label = name or "_"
            if style == "bars":
                ax.bar(x, y, width=0.7 * (np.min(np.diff(np.sort(np.unique(x)))) if len(np.unique(x)) > 1 else 1), color=colour, alpha=0.85, label=label)
            elif style == "dots":
                ax.plot(x, y, "o", color=colour, ms=5, label=label)
            else:
                ax.plot(x, y, color=colour, lw=1.3 if style == "faint" else 2, ls="--" if style == "dashed" else "-", label=label)
        ax.set_xlim(x0, x1)
        if limits:
            ax.set_ylim(*limits)
        else:
            every = np.concatenate(values)
            low, high = every.min(), every.max()
            a, b = np.percentile(every, [4, 96])
            if b > a and (high > b + 3 * (b - a) or low < a - 3 * (b - a)):      # a pole must not flatten the rest
                ax.set_ylim(max(low, a - 0.6 * (b - a)), min(high, b + 0.6 * (b - a)))
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color("#6E6860")
        low, high = ax.get_ylim()
        if low < 0 < high:
            ax.axhline(0, color="#6E6860", lw=0.7, zorder=0)
        ax.tick_params(colors="#6E6860", labelsize=9.5)
        ax.grid(color="#E3DED4", lw=0.6)
        ax.set_axisbelow(True)
        ax.set_xlabel(_label(spec.get("xlabel")) or "x", color=INK)
        ax.set_ylabel(_label(spec.get("ylabel")), color=INK)
        if named:
            ax.legend(frameon=False, fontsize=10, labelcolor=INK)
        out = io.StringIO()
        fig.savefig(out, format="svg", transparent=True, bbox_inches="tight", pad_inches=0.06)
    return _svg(out.getvalue())


# --- circuit ------------------------------------------------------------------------------------------------------------------

NOT_DRAWN = {"element", "elementdrawing", "element2term", "container", "elementimage", "elementcompound", "ic", "icdip", "multiplexer"}
OTHER_NAMES = {"wire": "line", "voltagesource": "sourcev", "vsource": "sourcev", "currentsource": "sourcei", "isource": "sourcei", "acsource": "sourcesin",
               "npn": "bjtnpn", "pnp": "bjtpnp", "nmos": "nfet", "pmos": "pfet", "gnd": "ground", "voltmeter": "meterv", "ammeter": "metera",
               "node": "dot", "open": "gap", "buffer": "buf", "inverter": "not"}  # fmt: skip


def _elements() -> dict[str, Any]:
    import inspect

    from schemdraw import elements, logic
    from schemdraw.elements import Element

    found = {n.lower(): c for m in (logic, elements) for n, c in vars(m).items() if inspect.isclass(c) and issubclass(c, Element)}
    return {n: c for n, c in found.items() if n not in NOT_DRAWN}


def _circuit(source: Any) -> dict[str, Any]:
    parts = _object(source, list)
    if len(parts) > MAX_PARTS or not all(isinstance(p, dict) for p in parts):
        raise RenderError(f"at most {MAX_PARTS} elements, each a JSON object")
    with _lock:
        _setup()
        import schemdraw

        known, ids = _elements(), {}
        d = schemdraw.Drawing(show=False, canvas="matplotlib")
        d.config(fontsize=13, lw=1.7, color=INK, bgcolor="none", font=_family(json.dumps(parts, ensure_ascii=False)))

        def place(ref: Any, n: int) -> Any:
            name, _, anchor = str(ref).partition(".")
            el = ids.get(name)
            if el is None:
                raise RenderError(f"element {n}: there is no earlier id {_line(name, 20)!r}")
            points = {**el.anchors, **el.absanchors}
            anchor = anchor or ("end" if "end" in points else "center")
            if anchor not in points:
                raise RenderError(f"element {n}: {_line(name, 20)} has the anchors {', '.join(sorted(map(str, points))[:14])}")
            return el.absanchors.get(anchor) or getattr(el, anchor)

        for n, p in enumerate(parts, 1):
            name = re.sub(r"[^a-z0-9]", "", str(p.get("el") or "").lower())
            cls = known.get(OTHER_NAMES.get(name, name)) or known.get(name)
            if cls is None:
                raise RenderError(f"element {n}: {_line(str(p.get('el')), 24)!r} is not known")
            el = cls()
            if p.get("at") is not None:
                el.at(place(p["at"], n))
            if p.get("dir") in ("up", "down", "left", "right"):
                getattr(el, p["dir"])()
            elif isinstance(p.get("dir"), (int, float)) and hasattr(el, "theta"):
                el.theta(float(p["dir"]))
            if _number(p.get("len")) and hasattr(el, "length"):
                el.length(max(0.2, min(12.0, float(p["len"]))))
            for word in ("to", "tox", "toy"):
                if p.get(word) is not None:
                    if not hasattr(el, word):
                        raise RenderError(f"element {n} cannot end at a place; put a Line there")
                    getattr(el, word)(place(p[word], n))
            for word in ("flip", "reverse"):
                if p.get(word) is True:
                    getattr(el, word)()
            label = p.get("label")
            texts = [_label(str(x)) for x in label[:3]] if isinstance(label, list) else _label(str(label)) if label not in (None, "") else ""
            if texts:
                loc = p.get("loc") if p.get("loc") in ("top", "bottom", "left", "right", "center") else None
                el.label(texts, **({"loc": loc} if loc else {}))
            placed = d.add(el)
            if isinstance(p.get("id"), str) and p["id"]:
                ids[p["id"]] = placed
        data = d.get_imagedata("svg")
    return _svg(data.decode("utf-8") if isinstance(data, bytes) else data)


for _kind in (Kind("math", _math), Kind("code", _code), Kind("plot", _plot), Kind("circuit", _circuit)):
    register(_kind)
