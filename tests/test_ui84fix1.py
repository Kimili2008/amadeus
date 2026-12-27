"""UI84FIX1: live-test fixes for the app renderer (ui.renderer: app).

1. Loose subtitle markers (`||EN|`, `|EN|`, fullwidth bars \\uff5c) are normalised by the core loop and split by
   /ui (app.js), also while a reply is still streaming and the marker is cut between chunks.
2. Static checks of the /ui orb mode (transparent page) and the Swift window / audio rules.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from core.dialogue.loop import marker_pattern, normalize_marker
from tests.test_core83final import JP1, JP2, MARKER, _split, _stream_reply
from tests.test_dialogue_s2 import Env

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"
APP_SWIFT = Path.home() / "Developer" / "amadeus-app" / "Sources" / "Companion.swift"
FW = "\uff5c"  # fullwidth vertical bar


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


# --- 1a. core: normalize_marker ------------------------------------------------------------------------

LOOSE = [f"{FW}{FW}EN{FW}", f"{FW}{FW}EN{FW}{FW}", "||EN|", "|EN||", "|EN|", "||EN", f"{FW}EN{FW}", "|| EN ||",
         f"|{FW}EN|", "||en||"]  # fmt: skip


@pytest.mark.parametrize("loose", LOOSE)
def test_loose_marker_becomes_exact(loose):
    text = f"{JP1} {loose} Hmph, of course."
    assert normalize_marker(text, MARKER) == f"{JP1} {MARKER} Hmph, of course."


@pytest.mark.parametrize("text", ["a|b EN c", "use ||ENV|| here", "x || y", "ENGLISH", "|ENTER| key", ""])
def test_no_false_markers(text):
    assert normalize_marker(text, MARKER) == text


def test_marker_pattern_is_generic():
    assert marker_pattern("<<SUB>>") is not None
    assert normalize_marker("a <SUB> b", "<<SUB>>") == "a <<SUB>> b"
    assert normalize_marker("a \uff1c\uff1cSUB\uff1e b", "<<SUB>>") == "a <<SUB>> b"   # fullwidth twins
    assert marker_pattern("no marker here") is None and marker_pattern(None) is None
    assert normalize_marker("a ||EN| b", None) == "a ||EN| b"


@pytest.mark.parametrize("loose", [f"{FW}{FW}EN{FW}", "||EN|", "|EN|"])
def test_loop_emits_exact_marker_and_one_unit(env: Env, loose):
    reply = f"[smirk] {JP1} {loose} Hmph, of course.\n{JP2} {loose} Study properly.\n"
    events, tokens = _stream_reply(env, reply, MARKER)
    deltas = [p["text"] for n, p in events if n == "reply.delta"]
    done = [p["text"] for n, p in events if n == "reply.done"][0]
    assert len(deltas) == 1   # a bilingual reply is one unit: the subtitle is never cut from its line
    for text in deltas + [done]:
        assert text.count(MARKER) == 2 and FW not in text and "||EN| " not in text.replace(MARKER, "")
    jp, subs = _split(tokens)   # the voice splitter still gets clean Japanese and both subtitles
    assert subs == ["Hmph, of course.", "Study properly."]
    assert "EN" not in jp and FW not in jp


# --- 1b. /ui: app.js splitSub (node) ---------------------------------------------------------------------

def _between(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def _split_js(cases: list[tuple[str, bool]], marker: str | None = MARKER) -> list[list[str]]:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    src = (UI / "app.js").read_text(encoding="utf-8")
    code = (_between(src, "  // UI84FIX1: loose subtitle-marker regexes", "  function applyTheme(")
            + "let marker = " + json.dumps(marker) + ";\n"
            + _between(src, "  function splitSub(raw, partial)", "  function setReplyText(")
            + "buildMarker(marker);\n"
            + "const cases = " + json.dumps(cases) + ";\n"
            + "process.stdout.write(JSON.stringify(cases.map(c => splitSub(c[0], c[1]))));\n")  # fmt: skip
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_ui_split_fullwidth_and_asymmetric():
    cases = [(f"{JP1} {m} Hmph, of course.", False) for m in [MARKER] + LOOSE]
    for main, sub in _split_js(cases):
        assert (main, sub) == (JP1, "Hmph, of course.")


def test_ui_split_multiline_and_missing_newline():
    two = f"[smirk] {JP1} ||EN| Hmph, of course.\n{JP2} {FW}{FW}EN{FW} Study properly."
    glued = f"{JP1} ||EN|| Hmph, of course. [sad] {JP2} ||EN|| Study properly."
    for main, sub in _split_js([(two, False), (glued, False)]):
        assert main == f"{JP1} {JP2}" and sub == "Hmph, of course. Study properly."


def test_ui_split_streamed_chunks_never_show_marker_pieces():
    # deltas are joined with a space in onDelta: every prefix of the streamed reply must render clean
    chunks = [JP1, f" {FW}", f"{FW}E", f"N{FW}", " Hmph,", " of course."]
    raw, cases = "", []
    for c in chunks:
        raw = raw + " " + c if raw else c
        cases.append((raw, True))
    cases.append((raw, False))
    res = _split_js(cases)
    for main, sub in res:
        for piece in (main, sub):
            assert FW not in piece and "|" not in piece and "EN" not in piece
    assert res[-1] == [JP1, "Hmph, of course."]
    assert res[1][0] == JP1 and res[2][0] == JP1   # a cut marker is held back, not shown


def test_ui_split_without_marker_unchanged():
    assert _split_js([("plain reply", False)], marker=None) == [["plain reply", ""]]


# --- 3. /ui orb mode: transparent page, only the orb ------------------------------------------------------

def test_ui_orb_mode_css_is_transparent():
    css = (UI / "app.css").read_text(encoding="utf-8")
    rule = re.search(r"html\.orb,html\.orb body[^{]*\{([^}]*)\}", css)
    assert rule and "background:transparent!important" in rule.group(1)
    assert "html.orb .stage" in css and "html.orb .win{box-shadow:none" in css
    assert re.search(r"html\.orb #note\{display:none", css)


def test_ui_orb_mode_class_follows_the_morph():
    js = (UI / "app.js").read_text(encoding="utf-8")
    assert "const EMBED = Q.has('embed');" in js
    assert "if (EMBED) document.documentElement.classList.toggle('orb', ORB.on || m > 0.001);" in js
    # the study chrome is hidden once the orb is fully out (existing rule, still there)
    assert "win.style.visibility = m >= 0.999 ? 'hidden' : '';" in js


# --- 2 + 3. Swift (static) ---------------------------------------------------------------------------------

def _swift() -> str:
    if not APP_SWIFT.is_file():
        pytest.skip("amadeus-app is not present")
    return APP_SWIFT.read_text(encoding="utf-8")






def test_swift_orb_window_is_clear_and_study_restores():
    src = _swift()
    chrome = _between(src, "private func applyAppChrome()", "// MARK: UI84FIX1 OLV audio")
    compact, study = chrome.split("} else {", 1)
    assert "window.styleMask = [.borderless]" in compact and "window.hasShadow = false" in compact
    assert "window.hasShadow = true" in study and ".titled" in study
    assert "window.isOpaque = false" in chrome and "window.backgroundColor = .clear" in chrome
    assert 'av.setValue(false, forKey: "drawsBackground")' in chrome and "av.underPageBackgroundColor = .clear" in chrome
    sc = _between(src, "private func setAppCompact(", "/// Dragging the compact orb")
    on, off = sc.split("} else {", 1)
    assert on.index("applyAppChrome()") < on.index("asyncAfter")   # borderless before the morph
    assert "CompanionController.orbSize" in on and "window.setFrame(studyFrame(), display: true)" in off and "invalidateShadow" in off


def test_ui_split_no_false_markers():
    texts = ["a|b EN c", "use ||ENV|| here", "x || y", "ENGLISH words", "press |ENTER| key"]
    assert _split_js([(t, False) for t in texts]) == [[t, ""] for t in texts]
