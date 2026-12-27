"""V85S5FIX1: the local phone page (call / lock screens with `voice.engine: core`) must look like the old phone page did
in mini: a see-through window around the phone, no stray key-guide "?" button, no docked phone behind the
big-window lock card.

Static checks on the private app's Resources/ui/phone.html (skipped when that folder is absent).
No literal CJK here (repo hygiene).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

APP_DIR = Path(os.environ.get("AMADEUS_APP_DIR", str(Path.home() / "Developer" / "amadeus-app")))
UI = APP_DIR / "Resources" / "ui"
PAGE = UI / "phone.html"

pytestmark = pytest.mark.skipif(not PAGE.exists(), reason="private app folder not available")


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _inline_css() -> str:
    return "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", _page(), flags=re.S))


def _rules(css: str) -> list[tuple[str, str]]:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def _opaque(value: str) -> bool:
    v = value.strip().lower().replace("!important", "").strip()
    if v in ("transparent", "none", "inherit", "initial", "unset"):
        return False
    m = re.match(r"rgba\([^)]*,\s*([0-9.]+)\s*\)", v)
    return not (m and float(m.group(1)) == 0)


def _decls(body: str) -> dict[str, str]:
    out = {}
    for d in body.split(";"):
        if ":" in d:
            k, v = d.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def test_page_backdrop_is_transparent():
    """The white / black backdrop: html, body and #root must never paint an opaque background on this page."""
    seen = False
    for sel, body in _rules(_inline_css()):
        names = {s.strip() for s in sel.split(",")}
        if names & {"html", "body", "#root"}:
            d = _decls(body)
            for k in ("background", "background-color"):
                if k in d:
                    seen = True
                    assert not _opaque(d[k]), f"opaque page backdrop: {sel} {{{k}: {d[k]}}}"
    assert seen, "phone.html must set its backdrop explicitly (transparent)"
    assert "#050403" not in _inline_css()


def test_page_backdrop_wins_over_shared_css():
    """The page rule must beat the shared phone CSS (it is !important and comes after the stylesheet links)."""
    page = _page()
    assert page.index("<style") > page.index('href="phone/amadeus-phone.css"')
    assert page.index("<style") > page.index('href="phone/amadeus-lock.css"')
    rules = [(s, _decls(b)) for s, b in _rules(_inline_css())]
    html_body = [d for s, d in rules if {x.strip() for x in s.split(",")} >= {"html", "body"}]
    assert any("!important" in d.get("background", "") and "transparent" in d.get("background", "") for d in html_body)


def test_key_guide_question_button_hidden():
    """The stray black box with a white '?': amadeus-phone.js adds #amdph-hint-tog; this page hides it."""
    js = (UI / "phone" / "amadeus-phone.js").read_text(encoding="utf-8")
    assert "amdph-hint-tog" in js   # the shared script still creates it ...
    hidden = [s for s, b in _rules(_inline_css())
              if "#amdph-hint-tog" in s and re.search(r"display\s*:\s*none\s*!important", b)]
    assert hidden, "phone.html must hide #amdph-hint-tog"   # ... so the page must hide it


def test_no_phone_behind_big_window_lock_card():
    """The faint phone behind the lock card: while the big-window card panel is up (html.amd-lock-panel, not mini)
    the docked phone is hidden. Opacity, not visibility: #amadeus-phone sets its own visibility."""
    found = False
    for sel, body in _rules(_inline_css()):
        if "amd-lock-panel" in sel and "#amdph-dock" in sel:
            assert ":not(.amd-mini)" in sel   # mini: the lock LCD lives inside the small phone
            d = _decls(body)
            assert d.get("opacity", "").startswith("0"), "hide the docked phone with opacity: 0"
            found = True
    assert found


def test_app_logs_page_backdrop():
    swift = (APP_DIR / "Sources" / "Companion.swift").read_text(encoding="utf-8")
    assert "v85s5fix1: phone page" in swift
    assert "window.isOpaque" in swift
