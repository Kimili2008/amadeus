"""UI84FIX4: shrink button (Study Window -> Orb B) and each formula once.

1. The title-bar drag strip never swallows a click: a press there only drags after the pointer moves 3 pt;
   released in place, the page gets the whole click. The bridge logs "shrink clicked" and "mode -> orb/study".
2. Equations shown in the F1 drawer are not drawn again in the chat bubble (clean prose, a short reference, no
   dangling ", , and ."); without a drawer each equation is drawn once, inline.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from core.dialogue.context import CORE_RULES, Budgets, estimate_tokens
from core.voice_bridge import formula_from_reply
from tests.test_core83final import MARKER
from tests.test_ui84fix3 import FAKE_DOM, JS, SOURCES, _between

node_only = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
swift_only = pytest.mark.skipif(not shutil.which("swiftc") or not (SOURCES / "Web.swift").exists(),
                                reason="swiftc or the app sources are missing")

JP = "\u30de\u30af\u30b9\u30a6\u30a7\u30eb\u65b9\u7a0b\u5f0f\u3088\u3002"
GAUSS_E = r"\nabla \cdot \mathbf{E} = \rho/\varepsilon_0"
GAUSS_B = r"\nabla \cdot \mathbf{B} = 0"
FARADAY = r"\nabla \times \mathbf{E} = -\partial \mathbf{B}/\partial t"
AMPERE = r"\nabla \times \mathbf{B} = \mu_0 \mathbf{J} + \mu_0 \varepsilon_0 \partial \mathbf{E}/\partial t"
EN = (f"Maxwell's equations are four. Gauss's law is ${GAUSS_E}$. "
      f"The remaining equations are \\({GAUSS_B}\\), \\({FARADAY}\\), and ${AMPERE}$.")
MAXWELL = f"[neutral] {JP}{MARKER} {EN}"
ALL4 = [GAUSS_E, GAUSS_B, FARADAY, AMPERE]


def _render(cases: list[dict]) -> list[str]:
    """Each case: {raw, partial, drawn: null | 'pending' | [tex...]} -> the text /ui draws (KaTeX as <K>..</K>)."""
    code = (FAKE_DOM
            + _between(JS, "  // UI84FIX1: loose subtitle-marker regexes", "  function applyTheme(")
            + "let marker = " + json.dumps(MARKER) + ";\n"
            + _between(JS, "  function splitSub(raw, partial)", "  function addReply(")
            + "buildMarker(marker);\n"
            + "const cases = " + json.dumps(cases) + ";\n"
            + "process.stdout.write(JSON.stringify(cases.map(c => { const el = new N(); el.appendChild(new N());"
            + " el._drawn = Array.isArray(c.drawn) ? new Set(c.drawn.map(texKey)) : c.drawn;"
            + " setReplyText(el, c.raw, c.partial); return el.textContent; })));\n")  # fmt: skip
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _drawer_tex(raw: str) -> list[str]:
    payload = formula_from_reply(raw, topic="show me the Maxwell's equations", turn_id="t1")
    assert payload is not None
    return [s["tex"] for s in payload["steps"] if "tex" in s]


def _clean(t: str) -> None:
    for bad in (" ,", ",,", ", ,", ", .", " .", "are .", "and .", "is .", ":.", "()", "  "):
        assert bad not in t, (bad, t)


# ---- formulas once ----------------------------------------------------------------------------------------

def test_prompt_asks_for_each_formula_once():
    assert "each formula once" in CORE_RULES and "LaTeX" in CORE_RULES
    assert estimate_tokens(CORE_RULES) <= Budgets().rules


def test_maxwell_drawer_has_all_four_once():
    assert [t.replace(" ", "") for t in _drawer_tex(MAXWELL)] == [t.replace(" ", "") for t in ALL4]


@node_only
def test_maxwell_with_drawer_chat_is_prose_only():
    [t] = _render([{"raw": MAXWELL, "partial": False, "drawn": _drawer_tex(MAXWELL)}])
    assert "<K>" not in t and "\\nabla" not in t
    assert t == ("Maxwell's equations are four. Gauss's law is shown alongside. "
                 "The remaining equations are shown alongside."), t
    _clean(t)


@node_only
def test_maxwell_without_drawer_each_equation_once_inline():
    [t] = _render([{"raw": MAXWELL, "partial": False, "drawn": None}])
    assert t.count("<K>") == 4
    for tex in ALL4:
        assert t.count("<K>" + tex + "</K>") == 1, tex


@node_only
def test_repeated_equation_drawn_once_without_drawer():
    raw = f"Gauss's law is \\({GAUSS_E}\\). Again: ${GAUSS_E}$. That is all."
    [t] = _render([{"raw": raw, "partial": False, "drawn": None}])
    assert t.count("<K>") == 1
    _clean(t)


@node_only
def test_streaming_reply_holds_equations_for_the_drawer():
    [t] = _render([{"raw": MAXWELL, "partial": True, "drawn": "pending"}])
    assert "<K>" not in t and "shown alongside" in t
    _clean(t)


@node_only
def test_punctuation_cleanup_shapes():
    a, b, c = r"F = ma", r"p = mv", r"E = mc^2"
    cases = [
        {"raw": f"The laws: \\({a}\\), \\({b}\\) and \\({c}\\).", "drawn": [a, b, c]},
        {"raw": f"\\({a}\\) is Newton's second law.", "drawn": [a]},
        {"raw": f"Use \\({a}\\) and \\({b}\\), then rest.", "drawn": [a, b]},
        {"raw": f"Here, \\(\\vec F\\) is force and \\({a}\\) holds.", "drawn": [a, r"\vec F"]},
        {"raw": "No math here, costs $5 and $10.", "drawn": [a]},
    ]
    out = _render([dict(c, partial=False) for c in cases])
    assert out[0] == "The laws (shown alongside).", out[0]
    assert out[1] == "The formula shown is Newton's second law.", out[1]
    assert out[2] == "Use, then rest." or "<K>" not in out[2]
    assert "<K>\\vec F</K>" in out[3] and "F = ma" not in out[3]   # a lone symbol stays inline
    assert out[4] == "No math here, costs $5 and $10."
    for t in out:
        _clean(t)


def test_app_js_wiring():
    assert "bridge({ type: 'ui', ev: 'shrink clicked' }); requestOrb(true);" in JS
    assert "ev: 'expand clicked'" in JS
    of = _between(JS, "  function onFormula(d)", "  pinEl.addEventListener")
    assert "curReply._drawn = new Set(" in of and "setReplyText(curReply" in of
    assert "d._drawn = PENDING" in JS
    done = _between(JS, "curRaw = text; if (curReply) setReplyText(curReply, curRaw, false);", "  function ")
    assert "doneEl._drawn = null" in done   # no drawer -> formulas go back inline


# ---- shrink button: strip hit test + bridge logs ---------------------------------------------------------

SWIFT_TEST = r"""
import AppKit
import WebKit
@MainActor func run() {
    var fails = 0
    func check(_ ok: Bool, _ what: String) { if !ok { fails += 1; print("FAIL", what) } }
    for w in [580.0, 880.0] {
        let v = LocalPageWebView(frame: NSRect(x: 0, y: 0, width: w, height: 420), configuration: WKWebViewConfiguration())
        v.dragStripHeight = 28; v.dragExcludeLeft = 72
        v.dragExcludeRightRects = [CGRect(x: 108, y: 0, width: 56, height: 44)]
        // flipped or not, test points are given top-left (as the page sees them)
        func at(_ x: CGFloat, _ top: CGFloat) -> NSPoint { NSPoint(x: x, y: v.isFlipped ? top : 420 - top) }
        // shrink, 128 (wide) or 112 (narrow) from the right edge, y 7...39: centre and corners never drag
        for (r, y) in [(144, 20), (129, 8), (159, 8), (129, 27), (159, 27), (113, 8), (143, 27)] as [(CGFloat, CGFloat)] {
            let x = w - r
            check(!v.dragsWindow(at: at(x, y)), "w\(w) button (\(x),\(y)) drags")
        }
        check(v.dragsWindow(at: at(300, 10)), "w\(w) empty strip does not drag")
        check(!v.dragsWindow(at: at(300, 40)), "w\(w) below the strip drags")
        check(!v.dragsWindow(at: at(30, 10)), "w\(w) traffic lights drag")
        check(v.dragsWindow(at: at(w - 40, 10)), "w\(w) the logo does not drag")
        v.dragStripHeight = 0
        check(!v.dragsWindow(at: at(300, 10)), "w\(w) orb mode strip drags")
    }
    check(!LocalPageWebView.isDrag(from: .zero, to: NSPoint(x: 2, y: 1)), "2 pt jitter is a drag")
    check(LocalPageWebView.isDrag(from: .zero, to: NSPoint(x: 0, y: 3)), "3 pt is not a drag")
    print(fails == 0 ? "OK" : "FAILED \(fails)")
}
MainActor.assumeIsolated { run() }
"""


@swift_only
def test_swift_strip_hit_test_narrow_and_wide():
    with tempfile.TemporaryDirectory() as d:
        main = Path(d) / "main.swift"
        main.write_text(SWIFT_TEST, encoding="utf-8")
        exe = Path(d) / "hit"
        b = subprocess.run(["swiftc", "-O", str(SOURCES / "Web.swift"), str(main), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
        assert b.returncode == 0, b.stderr[-2000:]
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
        assert r.stdout.strip().endswith("OK"), r.stdout + r.stderr


@pytest.mark.skipif(not (SOURCES / "Web.swift").exists(), reason="the app sources are missing")
def test_swift_strip_forwards_clicks_and_logs():
    web = (SOURCES / "Web.swift").read_text(encoding="utf-8")
    md = _between(web, "    override func mouseDown(with event: NSEvent)", "    override var acceptsFirstResponder")
    assert "performDrag" not in md                       # the strip never takes a press before it moves
    up = _between(md, "if e.type == .leftMouseUp", "return")
    assert up.index("super.mouseDown(with: event)") < up.index("super.mouseUp(with: e)")
    comp = (SOURCES / "Companion.swift").read_text(encoding="utf-8")
    for line in ('"ui84fix4: \\(ev)"', '"ui84fix4: mode -> orb"', '"ui84fix4: mode -> study"', "ui84fix4: strip click"):
        assert line in comp, line
    assert '"shrink clicked"' in comp
    app = (SOURCES / "AppController.swift").read_text(encoding="utf-8")
    assert "ui84fix4: app bundle \\(Bundle.main.bundlePath)" in app
