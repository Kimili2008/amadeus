"""COMPETITIVE, the page side: the clock, the pace strip, the lobby's line (node), and what the files may contain. Also the Footprints strip of
the Open Board, which shows a hint once. The pages themselves are looked at in Phase 2."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core.hub import Hub
from tests.test_competitive import has_cjk, service
from tests.test_ui84fix3 import node_only

UI = Path(__file__).resolve().parents[1] / "ui"
JS, CSS = UI / "competitive.js", UI / "competitive.css"
PAGE, APP, CURR, PROB, BOARD = ((UI / n).read_text(encoding="utf-8") for n in ("index.html", "app.js", "curriculum.js", "curriculum_problems.js", "board.js"))


def node(code: str) -> Any:
    js = f"const M = require({json.dumps(str(JS))}), C = require({json.dumps(str(UI / 'board_core.js'))}); console.log(JSON.stringify((() => {{ {code} }})()));"
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, env={**os.environ, "TZ": "UTC"})
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


MATCH = "const m = {me: {log: [300], handed: {a: 300}}, others: 2, past_record: false, paper: {parts: [{label: 'a'}, {label: 'b'}]}, rows: [{name: 'Maya', live: true, log: [200, 900]}, {name: 'x', live: false, log: [100]}]};"


@node_only
def test_only_you_until_the_others_are_asked_for() -> None:
    assert node(MATCH + "return M.pace(m, 600, false)") == [{"name": "You", "kind": "you", "to": 600, "ticks": [300], "head": True}]
    assert len(node(MATCH + "delete m.rows; return M.pace(m, 600, true)")) == 1
    _, maya, past = node(MATCH + "return M.pace(m, 600, true)")
    assert maya["head"] is True and maya["ticks"] == [200]
    assert past == {"name": "Past record", "kind": "past", "to": 600, "ticks": [100], "head": False}      # no head: that person is not here
    assert "shown: false" in JS.read_text(encoding="utf-8")


@node_only
def test_the_words_of_the_toggle() -> None:
    said = "return [[2, false, 0], [1, false, 0], [1, true, 0], [2, true, 0], [1, true, 1]].map(([others, past_record, on]) => M.toggle({others, past_record}, on))"
    assert node(said) == ["Show 2 others", "Show 1 other", "Show past record", "Show 2 others", "Hide"]


@node_only
def test_the_clock_and_the_next_part() -> None:
    assert node("return [2999.2, 61, 9, -4, 5999].map(M.clock)") == ["50:00", "1:01", "0:09", "0:00", "1:39:59"]
    assert node(MATCH + "const a = M.current(m); m.me.handed.b = 5; return [a, M.current(m)]") == ["b", "b"]
    assert node("return [7.2, -6.1, .2, 0].map(M.signed)") == ["+7", "−6", "0", "0"]
    assert node("return M.headline({score: {total: 7.194}}, [{name: 'Maya', score: {total: 9.37}}])") == "Maya 9.37, you 7.19"


@node_only
def test_the_lobbys_line_is_to_scale() -> None:
    a = node("const t = Date.UTC(2026, 11, 1, 17, 40) / 1000; return M.axis(t, t + 140 * 60, 50, 928)")
    hour = a["block"] * 60 / 50
    assert a["arena"] - a["now"] == pytest.approx(hour * 140 / 60) and 0 < a["now"] and a["arena"] + a["block"] < 928
    assert [t["label"] for t in a["ticks"]][:2] == ["19:00", "20:00"] or a["ticks"][0]["label"] == "18:00"
    far = node("const t = Date.UTC(2026, 11, 1, 20, 40) / 1000; return M.axis(t, t + 23.3 * 3600, 150, 560)")
    assert far["arena"] + far["block"] < 560 and all(b["x"] - a_["x"] >= 57 for a_, b in zip(far["ticks"], far["ticks"][1:], strict=False))


# --- the page against a real core, on a stand-in for the document -------------------------------------------------------------------------------

DOM = r"""
class El {
  constructor(tag) { Object.assign(this, { tag, childNodes: [], parent: null, attrs: {}, on: {}, dataset: {}, hidden: false, disabled: false, value: '', files: [], clientWidth: 1388, scrollTop: 0, className: '' }); this.style = { setProperty() {} }; }
  get children() { return this.childNodes.filter(c => c instanceof El); } get firstChild() { return this.childNodes[0] || null; }
  get textContent() { return this.childNodes.map(c => (c instanceof El ? c.textContent : c)).join(''); } set textContent(v) { this.childNodes = v === '' ? [] : [String(v)]; }
  set innerHTML(v) { this.childNodes = []; } get classList() { const e = this, all = () => new Set(e.className.split(' ').filter(Boolean)); return { add: c => { e.className = [...all().add(c)].join(' '); }, contains: c => all().has(c), toggle: (c, on) => { const s = all(); if (on) s.add(c); else s.delete(c); e.className = [...s].join(' '); } }; }
  append(...k) { for (const c of k) { if (c instanceof El) { c.remove(); c.parent = this; } this.childNodes.push(c); } } prepend(...k) { for (const c of k) { c.remove(); c.parent = this; } this.childNodes.unshift(...k); }
  replaceChildren(...k) { this.childNodes = []; this.append(...k); } replaceWith(n) { const p = this.parent; if (p) { n.remove(); n.parent = p; p.childNodes[p.childNodes.indexOf(this)] = n; } }
  remove() { if (this.parent) this.parent.childNodes = this.parent.childNodes.filter(c => c !== this); this.parent = null; }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; } addEventListener(k, f) { (this.on[k] = this.on[k] || []).push(f); }
  all() { return this.children.flatMap(c => [c, ...c.all()]); } contains(n) { return n === this || this.all().includes(n); }
  querySelector(q) { const m = /data-v="([^"]+)"/.exec(q); return this.all().find(e => (m ? e.dataset.v === m[1] : e.className.split(' ').includes(q.slice(1)))) || null; }
  focus() {} select() {} scrollIntoView() {} showModal() {} close() {} click() { if (!this.disabled) return Promise.all((this.on.click || []).map(f => f({ stopPropagation() {}, target: this }))); }
}
const root = new El('section'), hashes = [], store = {}, opened = [], boards = []; let live = false;
Object.assign(globalThis, { window: globalThis, document: { createElement: t => new El(t), activeElement: null, hidden: false }, location: { origin: 'http://x', pathname: '/ui/', hash: '' }, ResizeObserver: class { observe() {} }, localStorage: { getItem: k => store[k] || null, setItem: (k, v) => { store[k] = v; } }, setInterval: () => 0 });
require(JSFILE);
const base = process.env.BASE, getJSON = p => fetch(base + p).then(r => r.json()), postJSON = async (p, b) => { const r = await fetch(base + p, { method: 'POST', body: JSON.stringify(b), headers: { 'Content-Type': 'application/json' } }); return { status: r.status, body: await r.json() }; };
const page = window.AnagnoCompete.create({ root, getJSON, postJSON, rich: (e, t) => { e.textContent = t; }, rail() {}, hash: h => hashes.push(h), live: v => { live = v; }, openBoard: w => opened.push(w),
  board: async (_r, opt) => { boards.push(opt); return { open: w => opened.push(w), leave: async () => {}, event() {}, frame() {}, ask() {}, work: () => ({ lines: ['f_t = 0, f_s = 1/S, f_ss = -1/S^2'], picture: '' }) }; } });
const has = t => root.textContent.includes(t), button = t => root.all().find(e => e.tag === 'button' && e.textContent === t), rest = ms => new Promise(ok => setTimeout(ok, ms)), out = {};
"""


@node_only
def test_the_pages_from_the_lobby_to_the_replay(tmp_path: Path) -> None:
    """Every page is drawn from what the core really sends."""
    s, _, _ = service(tmp_path)
    hub = Hub(0)
    s.register(hub)
    hub.start()
    js = DOM.replace("JSFILE", json.dumps(str(JS))) + r"""(async () => {
      await page.open(); out.lobby = [has('Sample record'), has('No one has a seat yet.'), has('cannot lift anyone above 1,720'), has('A sample record changes no rating'), has('20:00')];
      await root.querySelector('[data-v="seat"]').click(); out.seat = [has('You have the only seat so far.'), has('Release your seat')];
      await root.querySelector('[data-v="copy"]').click(); out.invite = [has('Nobody has opened it yet.'), root.all().filter(e => e.attrs.role === 'switch').map(e => e.attrs['aria-checked'])];
      await root.querySelector('[data-v="go"]').click(); await rest(150);
      out.live = [live, has('Handed in'), has('Off for this problem until the match ends.'), ['View answer', 'Submit solution'].map(t => button(t).disabled), button('Hand in (a)') !== undefined, has('Show past record'), root.all().filter(e => e.className.startsWith('cp-run')).length, boards[0].quiet()];
      out.secret = ['logarithm of geometric', 'second-order'].some(has); out.top = opened[0].statement;
      await button('Hand in (a)').click(); out.handed = [has('Handed in after 0 min'), button('Hand in (b)') !== undefined, has('2 of 2')];
      await button('Show past record').click(); await rest(100); out.rows = [root.all().filter(e => e.className.startsWith('cp-run')).map(e => e.className), root.all().filter(e => e.className === 'cp-head').length, has('Nobody is here now.')];
      await button('Finish early').click(); await button('End it').click(); await rest(200);
      out.replay = [live, has('Past record 9.'), has('you 2.90') || has('you 2.'), has('Source problem and answer'), hashes[hashes.length - 1].startsWith('#compete/replay/'), root.all().some(e => ['cp-head', 'cp-clock'].includes(e.className))];
      await button('Source problem and answer').click(); out.source = has('The logarithm of geometric Brownian motion'); await button('Question a mark').click(); out.mark = has('It does not change the marks');
      await root.querySelector('[data-v="next"]').click(); out.next = opened[opened.length - 1].statement;
      await page.open({ topic: '-/black-scholes-pde-and-pricing-formula', mode: 'deep' }); await root.querySelector('[data-v="go"]').click(); await rest(150);
      out.deep = [has('The problem opens at 0:50.'), has('European call'), has('Learn'), has('Solve'), root.all().filter(e => e.className === 'cp-learn').length];
      console.log(JSON.stringify(out)); process.exit(0);
    })().catch(e => { console.error(e); process.exit(1); });"""
    try:
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, env={**os.environ, "BASE": f"http://127.0.0.1:{hub.port}"})
    finally:
        hub.stop()
        s.close()
    assert r.returncode == 0, r.stderr[-1500:]
    got = json.loads(r.stdout)
    assert got["lobby"] == [True] * 5 and got["seat"] == [True, True] and got["invite"] == [True, ["false"]]
    assert got["live"] == [True, False, True, [True, True], True, True, 1, True] and got["secret"] is False
    assert "satisfy" not in got["top"]       # the board of a match has no words of the problem in it
    assert got["handed"] == [True, True, False]
    assert got["rows"] == [["cp-run you", "cp-run past"], 1, True]
    assert got["replay"] == [False, True, True, True, True, False] and got["source"] and got["mark"] and got["next"] == "Find $d(B^2)$."
    assert got["deep"] == [True, False, True, True, 1]


# --- Open Board: a hint once in Footprints --------------------------------------------------------------------------------------------------

@node_only
def test_a_hint_is_one_thumbnail_even_when_it_was_dismissed() -> None:
    steps = """const items = {h1: {type: 'mark', rows: ['f_x is not 0']}, h2: {type: 'mark', rows: ['f_x is not 0']}, h3: {type: 'mark', rows: ['other']}, i: {type: 'ink'}}, get = k => items[k];
      const s = (kind, add, del = []) => ({kind, add, del});"""
    assert node(steps + "return C.repeats([s('work', ['i']), s('hint', ['h1']), s('dismiss', [], ['h1']), s('hint', ['h2']), s('hint', ['h3']), s('work', ['i']), s('hint', ['h1'])], get)") == [
        False, False, True, True, False, False, False]  # fmt: skip
    assert node(steps + "return C.repeats([s('ask', ['h1']), s('ask', ['h2'])], get)") == [False, False] and "C.repeats(" in BOARD      # two questions are two


# --- the files ---------------------------------------------------------------------------------------------------------------------------------

@node_only
@pytest.mark.parametrize("name", ["competitive.js", "app.js", "board.js", "board_core.js", "curriculum.js", "curriculum_problems.js"])
def test_the_scripts_parse(name: str) -> None:
    assert subprocess.run(["node", "--check", str(UI / name)], capture_output=True, timeout=30).returncode == 0


@pytest.mark.parametrize("path", [JS, CSS], ids=lambda p: p.name)
def test_no_code_from_text_nothing_from_outside_no_cjk(path: Path) -> None:
    s = path.read_text(encoding="utf-8")
    assert not re.search(r"\beval\(|new Function|javascript:|\son\w+=\"|insertAdjacentHTML", s) and "@import" not in s and not re.search(r"https?://", s)
    assert not has_cjk(s)
    for m in re.finditer(r"\.innerHTML = ([^;]+);", s):        # own drawings only, never a name or a text
        assert m[1].startswith(("ICON.", "'<svg")), m[0]


def test_terracotta_is_only_the_clock_and_the_live_heads() -> None:
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text(encoding="utf-8"), flags=re.S)
    used = [rule.split("{")[0].strip() for rule in css.split("}") if "var(--live)" in rule]
    assert used == [".cp-clock", ".cp-head"] and "#C2593F" not in css and "dashed" not in "".join(r for r in css.split("}") if ".cp-file" in r)
    js = JS.read_text(encoding="utf-8")
    assert "--live" not in js and "C2593F" not in js


def test_the_size_of_an_icon_is_not_for_the_ink_or_a_formula() -> None:
    css = CSS.read_text(encoding="utf-8")
    assert ".cp svg:where(:not(.bd svg,.katex svg)){width" in css and ".cp svg{" not in css
    assert "picture(1600, 2400, false)" in BOARD and "if (named) {" in BOARD       # what is handed in has no names of lines on it


@node_only
def test_a_single_letter_between_dollars_is_a_formula() -> None:
    mathy = re.search(r"const MATHY = (/.*?/);", APP).group(1)       # type: ignore[union-attr]
    assert node(f"return ['S','df','x + 1','(t, S)','x_1','HOME','the price'].map(t => {mathy}.test(t))") == [True] * 5 + [False] * 2


def test_what_a_running_match_shows() -> None:
    s = JS.read_text(encoding="utf-8")
    for words in ("Off for this problem until the match ends.", "View answer", "Submit solution", "Hand in (", "help with this problem until the match ends.", "This person is not here now.",
                  "Learn", "Solve", "Copy link", "Hold a seat", "Start against this record", "Source problem and answer", "Question a mark", "Try another problem on "):  # fmt: skip
        assert words in s, words
    assert "b.disabled = true" in s and "quiet: () => true" in s and "only: ['pen', 'eraser', 'type']" in s
    for words in ("Drop your", "drag", "option 1", "Option A", "leaderboard", "streak", "Congrat", "ghost-"):
        assert words.lower() not in s.lower(), words


def test_the_small_things_of_a_match_stand_clear_of_each_other() -> None:
    s, css = JS.read_text(encoding="utf-8"), (JS.parent / "competitive.css").read_text(encoding="utf-8")
    assert "calc(${pc(Math.max(...r.ticks))} + 12px)" in s       # the live dot beside the last mark, also in the first minute
    assert re.search(r"\.cp-ink\{[^}]*mix-blend-mode:multiply", css)
    assert "'--clear'" in s and ".cp-work .bd .bd-scroll{bottom:var(--clear,66px)}" in css        # narrow: no ink behind the button and the files


def test_an_invitation_starts_without_a_rating() -> None:
    s = JS.read_text(encoding="utf-8")
    assert "want: false" in s and "if (S.want) await post('rated'" in s


def test_the_ways_in() -> None:
    assert 'id="compete"' in PAGE and 'id="arenaLine"' in PAGE and PAGE.count('data-page="competition"') == 1
    assert "<script>" not in PAGE and " onclick=" not in PAGE
    assert "#compete" in APP and "on(es, 'compete'" in APP and "/api/competitive/matches" in APP and "quiet: () => CP.live" in APP
    assert "o.compete" in CURR and "x.match" in PROB
