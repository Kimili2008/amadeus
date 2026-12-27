"""UI84FIX3: live-test fixes for the app renderer (ui.renderer: app).

1. /ui draws only the English subtitle of a reply, in the primary reply style. The raw reply (spoken by the
   voice) is unchanged; while streaming, speech whose subtitle has not arrived yet is never drawn.
2. The shrink button (Study Window -> Orb B) has a 32 x 32 hit area on top of the pane, the app keeps that corner
   out of its title-bar drag strip, and the orb toggle is guarded against repeats and in-flight morphs.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_core83final import JP1, JP2, MARKER

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"
JS = (UI / "app.js").read_text(encoding="utf-8")
CSS = (UI / "app.css").read_text(encoding="utf-8")
SOURCES = Path.home() / "Developer" / "amadeus-app" / "Sources"
FW = "\uff5c"  # fullwidth vertical bar
GAUSS = r"\nabla \cdot \mathbf{E} = \rho/\varepsilon_0"

node_only = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def _between(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


# A tiny fake DOM: enough for setRich / setReplyText / addReply (KaTeX stubbed, it records what it renders).
FAKE_DOM = r"""
class N { constructor(t) { this.kids = []; this.text = t || ''; this.className = ''; this.cl = new Set(); }
  appendChild(c) { this.kids.push(c); return c; }
  set textContent(v) { this.kids = []; this.text = v; } get textContent() { return this.text + this.kids.map(k => k.textContent).join(''); }
  get firstChild() { return this.kids[0]; } get lastChild() { return this.kids[this.kids.length - 1]; }
  get classList() { const s = this.cl; return { add: c => s.add(c), contains: c => s.has(c) }; } }
const document = { createElement: () => new N(), createTextNode: t => new N(t) };
const window = { katex: { render: (tex, el) => { el.text = '<K>' + tex + '</K>'; } } };
"""


def _render(cases: list[list], marker: str | None = MARKER) -> list[str]:
    """Each case is [raw, partial]; returns what /ui draws for the reply (fake DOM, real app.js code)."""
    code = (FAKE_DOM
            + _between(JS, "  // UI84FIX1: loose subtitle-marker regexes", "  function applyTheme(")
            + "let marker = " + json.dumps(marker) + ";\n"
            + _between(JS, "  function splitSub(raw, partial)", "  function addReply(")
            + "buildMarker(marker);\n"
            + "const cases = " + json.dumps(cases) + ";\n"
            + "process.stdout.write(JSON.stringify(cases.map(c => { const el = new N(); el.appendChild(new N());"
            + " setReplyText(el, c[0], c[1]); return { text: el.textContent, kids: el.kids.length }; })));\n")  # fmt: skip
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert all(r["kids"] == 1 for r in res)  # one line only: no grey subtitle element
    return [r["text"] for r in res]


def _has_jp(s: str) -> bool:
    return bool(re.search("[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]", s))


# --- 1. English only -------------------------------------------------------------------------------------

@node_only
def test_jp_en_reply_shows_only_english():
    loose = [MARKER, "||EN|", "|EN|", f"{FW}{FW}EN{FW}{FW}", "|| EN ||"]
    got = _render([[f"[smirk] {JP1} {m} Hmph, of course.", False] for m in loose])
    assert got == ["Hmph, of course."] * len(loose)


@node_only
def test_multiline_reply_shows_all_english_lines():
    two = f"{JP1} ||EN|| Hmph, of course.\n{JP2} {FW}{FW}EN{FW} Study properly."
    glued = f"{JP1} ||EN|| Hmph, of course. [sad] {JP2} ||EN|| Study properly."
    assert _render([[two, False], [glued, False]]) == ["Hmph, of course. Study properly."] * 2


@node_only
def test_streaming_never_flashes_japanese():
    chunks = [JP1, f" {FW}", f"{FW}E", f"N{FW}", " Hmph,", " of course.", JP2, " ||EN||", " Study", " properly."]
    raw, cases = "", []
    for c in chunks:
        raw = raw + " " + c if raw else c
        cases.append([raw, True])
    cases.append([raw, False])
    got = _render(cases)
    for s in got:
        assert not _has_jp(s) and "|" not in s and FW not in s and "EN" not in s
    assert got[0] == "" and got[3] == ""          # speech only so far: nothing drawn yet
    assert got[5] == "Hmph, of course."            # the subtitle as soon as it arrives
    assert got[6] == "Hmph, of course."            # the next speech line is held back
    assert got[-1] == "Hmph, of course. Study properly."


@node_only
def test_plain_english_reply_renders_normally():
    got = _render([["Plain English reply.", True], ["Plain English reply.", False]])
    assert got == ["Plain English reply."] * 2
    assert _render([["Plain reply without a persona marker.", True]], marker=None) == [
        "Plain reply without a persona marker."]


@node_only
def test_history_replay_is_english_only():
    # a stored / replayed reply is drawn with partial=false through the same path as a live one
    stored = f"{JP1} ||EN|| Hmph, of course.\n{JP2} ||EN|| Study properly."
    assert _render([[stored, False]]) == ["Hmph, of course. Study properly."]


@node_only
def test_katex_still_renders_in_english():
    raw = f"{JP1} $" + GAUSS + "$ ||EN|| Gauss's law: \\(" + GAUSS + "\\)."
    got = _render([[raw, False], [raw, True]])
    assert got == [f"Gauss's law: <K>{GAUSS}</K>."] * 2


def test_raw_reply_is_kept_for_voice():
    # only the drawing changes: the raw text (with the Japanese) stays in curRaw, the estimate uses the speech part
    assert "curRaw = text; if (curReply) setReplyText(curReply, curRaw, false);" in JS
    assert "splitSub(text)[0].length * 0.06" in JS
    body = _between(JS, "function displayText(", "function addReply(")
    assert "innerHTML" not in body
    assert "className = 'sub'" not in JS and ".m.a .sub" not in CSS


# --- 2. shrink button --------------------------------------------------------------------------------------

def _rule(sel: str) -> dict[str, str]:
    m = re.search(r"(?:^|\})" + re.escape(sel) + r"\{([^}]*)\}", CSS, re.M)
    assert m, sel
    return dict(kv.split(":", 1) for kv in m.group(1).split(";") if ":" in kv)


def test_shrink_button_hit_area():
    wb = _rule(".wb")
    assert wb["width"] == wb["height"] == "32px"
    assert wb["pointer-events"] == "auto" and wb["-webkit-app-region"] == "no-drag"
    right, top = int(wb["right"][:-2]), int(wb["top"][:-2])
    assert right >= 110 and top >= 0  # UI v4: left of the logo, which is top right on every page
    zs = [int(z) for z in re.findall(r"z-index:(\d+)", CSS)]
    assert int(wb["z-index"]) == max(zs) and zs.count(max(zs)) == 1  # topmost in the page
    assert ".wb>svg{display:block;width:100%;height:100%;pointer-events:none}" in CSS


def test_index_has_one_collapse_button():
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert html.count('id="collapse"') == 1 and 'class="wb" id="collapse" type="button"' in html


def _orb_sim(script: str) -> dict:
    code = ("let now = 0; const performance = { now: () => now }; const sent = [], sets = [];\n"
            "const bridge = m => sent.push(m);\n"
            "const ORB = { on: false, x: 104, y: 206 };\n"
            "function setOrb(on) { on = !!on; if (on === ORB.on) return; ORB.on = on; sets.push(on);"
            " bridge({ type: 'orb', on, x: ORB.x, y: ORB.y }); }\n"
            + _between(JS, "  let orbBusyUntil = 0;", "  const collapseBtn")
            + script
            + "\nprocess.stdout.write(JSON.stringify({ sets, sent, on: ORB.on }));\n")
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@node_only
def test_orb_toggle_click_enters_orb_every_time():
    # click, repeated clicks, click during the morph, expand, click again (the window size is the app's)
    r = _orb_sim("requestOrb(true); requestOrb(true); now = 100; requestOrb(true);"
                 " now = 900; requestOrb(false); now = 1000; requestOrb(true); now = 1400; requestOrb(true);")
    assert r["sets"] == [True, False, True]
    assert r["on"] is True
    assert all(m["type"] == "orb" for m in r["sent"])
    assert [m["on"] for m in r["sent"]][-1] is True  # the app always ends on the page's state


@node_only
def test_orb_toggle_rapid_expand_is_dropped_not_lost():
    r = _orb_sim("requestOrb(true); now = 200; requestOrb(false); now = 600; requestOrb(false);")
    assert r["sets"] == [True, False] and r["on"] is False


def test_js_wiring():
    assert "collapseBtn.addEventListener('click', e => { e.preventDefault(); e.stopPropagation(); bridge({ type: 'ui', ev: 'shrink clicked' }); requestOrb(true); });" in JS  # UI84FIX4 log
    assert "onExpand: () => { bridge({ type: 'ui', ev: 'expand clicked' }); requestOrb(false); }" in JS  # UI84FIX4
    assert "if (on && (!ORB.placed || EMBED))" in JS  # the orb starts on the figure every time


# --- 2. Swift (static) ----------------------------------------------------------------------------------------

def _swift(name: str) -> str:
    p = SOURCES / name
    if not p.exists():
        pytest.skip("app sources not here")
    return p.read_text(encoding="utf-8")


def test_swift_drag_strip_spares_the_buttons():
    web, comp = _swift("Web.swift"), _swift("Companion.swift")
    assert "var dragExcludeRects: [CGRect] = []" in web
    assert "return !dragExcludeRects.contains { $0.contains(q) }" in web
    assert "guard dragsWindow(at: p), let win = window else {" in web  # UI84FIX4: click-vs-drag
    m = re.search(r"appButtonZone = CGRect\(x: (\d+), y: (\d+), width: (\d+), height: (\d+)\)", comp)
    x, y, w, h = map(int, m.groups())
    wb = _rule(".wb")
    top, rights = int(wb["top"][:-2]), [int(r) for r in re.findall(r"\.wb\{[^}]*right:(\d+)px", CSS)]
    assert len(rights) == 2  # UI v4: wide and narrow window; x counts from the right edge
    for bx in rights:
        assert x <= bx and bx + 32 <= x + w and y <= top and top + 32 <= y + h
    assert "av.dragExcludeRightRects = [CompanionController.appButtonZone]" in comp
    assert "appView?.dragStripHeight = appCompact ? 0 : CompanionController.appDragStrip" in comp


def test_swift_compact_guards():
    comp = _swift("Companion.swift")
    body = _between(comp, "private func setAppCompact(", "/// Dragging the compact orb")
    assert "compactGen += 1" in body and "self.compactGen == gen" in body
    assert "let cur = studyFrame(from: window.frame)" in body and "appStudyFrame = cur" in body
    assert "window.setFrame(studyFrame(), display: true)" in body  # back to the size it had
    assert "drawer" not in comp.lower()  # UI v4: the page never widens the window
    assert "if appCompact { setAppCompact(false, orbAt: nil) }" in comp  # page reload resets the window


def test_no_cjk_literals_here():
    src = Path(__file__).read_text(encoding="utf-8")
    assert not _has_jp(src)
