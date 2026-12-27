"""UI84FIX2: formulas in /ui and the Orb B glass look.

1. LaTeX the model writes in a reply (`\\(..\\)`, `\\[..\\]`, `$$..$$`, `$..$`) becomes one SSE `formula` event
   (F1 drawer) after `reply.done`, and /ui draws the math with a vendored KaTeX (no network).
2. Orb B: translucent glass, light ring and stipple, a centred expand icon (static checks of ui/orb.js).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from core.dialogue.context import CORE_RULES, Budgets, estimate_tokens
from core.dialogue.service import DialogueService
from core.hub import Hub
from core.voice_bridge import FormulaError, formula_event, formula_from_reply, tex_spans

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"
KATEX = UI / "katex"
JP_A = "\u96fb\u5834\u306e\u30ac\u30a6\u30b9\u5247\u306f"  # the recorded reply's Japanese lead-in
JP_B = "\u3088\u3002"
GAUSS = r"\nabla \cdot \mathbf{E} = \rho/\varepsilon_0"
# The live turn from data/dialogue/window.json (2026-12-13): the formula is in both halves, never rendered.
RECORDED = f"{JP_A} ${GAUSS}$ {JP_B} ||EN|| Gauss's law for electric fields is \\({GAUSS}\\)."


# --- 1a. core: extraction ------------------------------------------------------------------------------

def test_recorded_reply_gives_one_formula():
    assert tex_spans(RECORDED) == [GAUSS]  # the subtitle copy is the same formula
    p = formula_from_reply(RECORDED, topic="  Where's your\n formula ", turn_id="t1")
    assert p == {"topic": "Where's your formula", "steps": [{"tex": GAUSS}], "step": 0, "turn_id": "t1"}
    assert formula_event(**p) == p  # the shape the /formula route and the page accept


@pytest.mark.parametrize("text,want", [
    (r"\[ \int_0^1 x\,dx \]", [r"\int_0^1 x\,dx"]),
    (r"$$E = mc^2$$", ["E = mc^2"]),
    (r"so \(a^2+b^2=c^2\) and \(F = ma\)", ["a^2+b^2=c^2", "F = ma"]),
    (r"inline $x_1$ here", ["x_1"]),
    ("costs $5 and $10 today", []),
    ("a $ b $ c", []),
    ("price $3.50$ flat", []),
    ("no math at all", []),
    (r"costs \$5 and \$10 today", []),
    (r"from $5 to \$10 and back to x$", []),
    (r"so $S_0 = \$50$ here", [r"S_0 = \$50"]),
    ("the lines $$ and $$ still show it", []),
    (r"$$a=1$$ and $$\text{if $x$} = 2$$", ["a=1", r"\text{if $x$} = 2"]),
    ("", []),
])
def test_tex_spans(text, want):
    assert tex_spans(text) == want


def test_no_formula_without_math_and_long_lists_capped():
    assert formula_from_reply("plain words only") is None
    many = " ".join(f"\\(x_{{{i}}}=1\\)" for i in range(80))
    p = formula_from_reply(many)
    assert len(p["steps"]) == 60 and p["step"] == 59 and p["topic"] == ""
    with pytest.raises(FormulaError):
        formula_event(steps=[{"tex": "x"}], step=1)


# --- 1b. core: the service publishes it after reply.done ---------------------------------------------

class _Handle:
    def __init__(self, i: str) -> None:
        self.id = i


class _Loop:
    def __init__(self) -> None:
        self.current = None
        self.gate = type("G", (), {"pending": None})()

    def submit(self, text, meta=None):
        return _Handle("turn-1")


def _service():
    sent: list[tuple[str, dict]] = []
    svc = DialogueService("core", publish=lambda n, p: sent.append((n, p)))
    svc.attach(_Loop())
    return svc, sent


def test_service_emits_formula_after_reply_done():
    svc, sent = _service()
    code, body = svc.turn({"text": "Show me Gauss's law"})
    assert code == 200 and body["turn_id"] == "turn-1"
    svc.emit("reply.delta", {"text": RECORDED, "turn_id": "turn-1"})
    svc.emit("reply.done", {"text": RECORDED, "turn_id": "turn-1", "status": "done"})
    assert [n for n, _ in sent] == ["reply.delta", "reply.done", "formula"]
    f = sent[-1][1]
    assert f["topic"] == "Show me Gauss's law" and f["steps"] == [{"tex": GAUSS}] and f["turn_id"] == "turn-1"
    assert svc._topics == {}


def test_service_no_formula_for_plain_reply_and_bounded_topics():
    svc, sent = _service()
    svc.emit("reply.done", {"text": "[neutral] Hello.", "turn_id": "x"})
    assert [n for n, _ in sent] == ["reply.done"]
    for i in range(40):
        svc.loop.submit = lambda text, meta=None, i=i: _Handle(f"t{i}")
        svc.turn({"text": f"q{i}"})
    assert len(svc._topics) <= 16


def test_core_rules_ask_for_latex_and_fit_budget():
    assert "LaTeX" in CORE_RULES and "\\(" in CORE_RULES
    assert estimate_tokens(CORE_RULES) <= Budgets().rules


# --- 1c. /ui: vendored KaTeX, served by the hub, used for replies and drawer steps -----------------------

def test_katex_vendored_and_served(tmp_path):
    for name in ("katex.min.js", "katex.min.css", "LICENSE.txt"):
        assert (KATEX / name).is_file()
    css = (KATEX / "katex.min.css").read_text()
    fonts = set(re.findall(r"url\(fonts/([\w-]+\.woff2)\)", css))
    assert fonts and all((KATEX / "fonts" / f).is_file() for f in fonts)
    hub = Hub(port=0).serve_ui(UI)
    for rel in ("katex/katex.min.js", "katex/katex.min.css", "katex/fonts/KaTeX_Main-Regular.woff2"):
        assert hub.ui_file(rel)[0] == 200, rel


def test_index_loads_local_katex_before_app():
    html = (UI / "index.html").read_text()
    assert 'href="katex/katex.min.css"' in html
    k, a = html.index('src="katex/katex.min.js"'), html.index('src="app.js"')
    assert k < a and "http" not in html.split("<body>")[0].replace("http-equiv", "")


def test_app_renders_math_in_replies_and_drawer():
    js = (UI / "app.js").read_text()
    assert "setRich(el.firstChild, onceMath(shownText(el, raw, partial), el._drawn));" in js  # LANG2  # UI84FIX4  # UI84FIX3: English line only
    assert "texInto(f, s.tex.slice(0, 400), true)" in js
    assert "f.textContent = s.tex" not in js
    body = js[js.index("function setRich"):js.index("function setReplyText")]
    assert "innerHTML" not in body and "createTextNode" in body  # reply text is never parsed as HTML
    assert "trust: false" in js and "throwOnError: false" in js


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_app_math_regex_matches_core():
    js = (UI / "app.js").read_text()
    rx = re.search(r"const MATH = (/.*/g);", js).group(1)
    mathy = re.search(r"const MATHY = (/.*/);", js).group(1)
    script = f"""
const MATH = {rx}, MATHY = {mathy};
const spans = t => {{ const o = []; let m; MATH.lastIndex = 0; while ((m = MATH.exec(t))) {{
  const inl = m[4] !== undefined, tex = (m[1] ?? m[2] ?? m[3] ?? m[4]).trim();
  if (tex && !(inl && !MATHY.test(tex))) o.push(tex); }} return o; }};
const cases = JSON.parse(process.argv[1]);
console.log(JSON.stringify(cases.map(spans)));
"""
    import json
    cases = [RECORDED, "costs $5 and $10 today", r"\[ \int_0^1 x\,dx \]", "inline $x_1$ here", "a $ b $ c", r"so $S_0 = \$50$ here"]
    out = subprocess.run(["node", "-e", script, json.dumps(cases)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got[0] == [GAUSS, GAUSS]  # both halves are drawn
    assert got[1:] == [[], [r"\int_0^1 x\,dx"], ["x_1"], [], [r"S_0 = \$50"]]
    for js_spans, text in zip(got, cases):
        assert list(dict.fromkeys(js_spans)) == tex_spans(text)


def test_css_styles_math():
    css = (UI / "app.css").read_text()
    assert ".m.a .katex" in css and ".st .f .katex" in css


def test_an_escaped_dollar_is_said_as_a_dollar():
    from core.voice.text import markdown_prose, speech_text

    said = r"It costs \$50, or \$3.10, and $x = \$2$ holds."
    assert speech_text(said, None) == "It costs $50, or $3.10, and holds."
    assert markdown_prose(said) == "It costs $50, or $3.10, and holds."


# --- 2. Orb B glass ---------------------------------------------------------------------------------

ORB = (UI / "orb.js").read_text()


def test_orb_glass_is_translucent_with_rim():
    assert "'fill-opacity': .5" not in ORB  # the old 50% opaque body
    assert "radialGradient" in ORB and "url(#b-glass-" in ORB
    ops = [float(x) for x in re.findall(r'stop-opacity="([\d.]+)"', ORB)]
    assert ops and max(ops) <= 0.35
    assert "class: 'rim'" in ORB and ".orbw .rim{stroke:var(--orb-glass" in ORB


def test_orb_ring_and_stipple_are_light():
    assert ORB.count("class: 'dotc'") == 3  # ring back, sphere, ring front
    assert ".orbw .dotc{fill:var(--orb-dot,#575149)" in ORB and "--orb-edge,#A7A096" in ORB and "--orb-glass,#E6E1D8" in ORB
    assert "--orb-mid:#7D766D;--orb-rim:#575149" in ORB and "'stroke-opacity': .42" in ORB
    # a theme's own dot or edge colour still drives the middle dots, the rim and the glass edge
    assert "@container not style((--orb-dot:#575149) and (--orb-edge:#A7A096))" in ORB
    assert "--orb-mid:color-mix(in srgb,var(--orb-dot) 75%,var(--orb-edge));--orb-rim:var(--orb-edge)" in ORB
    assert "overflow:visible;stroke:none}" in ORB   # the page's ink outline of every svg would cover the dots
    assert "#14181e" not in ORB and ".orbw .ink{fill:#2B2925}" in ORB       # no black ring round the dots; the eyes are ink in every theme


def test_a_theme_may_set_the_orb_and_need_not() -> None:
    from core.plugins.theme import css_vars, sanitize_theme

    css = (UI / "app.css").read_text()
    for key, value in (("--orb-glass", "#E6E1D8"), ("--orb-dot", "#575149"), ("--orb-edge", "#A7A096")):
        assert css_vars({})[key] == value and f"{key}:{value}" in css
    light, _ = sanitize_theme({"--orb-dot": "#123456"})
    assert css_vars(light)["--orb-dot"] == "#123456" and css_vars(light)["--orb-edge"] == "#A7A096"
    assert "const ringBack = el('g', { class: 'ink' }" not in ORB
    assert "const eyesG = el('g', { class: 'eyes' }" in ORB  # eyes keep the ink colour, apart from the shadow
    assert "--orb-eye:#2B2925" in ORB and ".orbw .eyes{fill:var(--orb-eye)}" in ORB


def test_orb_expand_icon_centred():
    assert ".orbw .ob .ic>svg{display:block;width:100%;height:100%}" in ORB
    css = ORB[ORB.index("const CSS"):ORB.index("function injectCSS")]
    assert "translate(" not in css.split(".orbw .ob .ic")[1].split("}")[0]
