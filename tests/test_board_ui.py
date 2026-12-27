"""OPEN-BOARD, the page side: pen rules, typed lines, plots, the pause, where a hint goes, Footprints (node), and what the files may
contain. The page itself is driven in headless Chrome by briefs/open-board-verify."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core.board.store import MAX_PAGES
from tests.test_ui84fix3 import FAKE_DOM, _between, node_only

UI = Path(__file__).resolve().parents[1] / "ui"
CORE, HAND, BOARD, CSS = (UI / n for n in ("board_core.js", "board_hand.js", "board.js", "board.css"))


def node(code: str) -> Any:
    """The value of `code` (a function body with C = board_core, H = board_hand)."""
    js = f"const C = require({json.dumps(str(CORE))}), H = require({json.dumps(str(HAND))}); console.log(JSON.stringify((() => {{ {code} }})()));"
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


# --- pen ---------------------------------------------------------------------------------------------------------------------------

@node_only
def test_pressure_makes_the_line_thinner_or_thicker() -> None:
    w = node("const pen = p => C.widthOf({pointerType: 'pen', pressure: p}); return [pen(.1), pen(.5), pen(.9), pen(0), C.widthOf({pointerType: 'mouse', pressure: .9}), C.PEN];")
    assert w[0] < w[1] == w[5] == w[3] == w[4] < w[2] and w[2] / w[0] < 2.5       # subtle; without real pressure one even line


@node_only
def test_one_pointer_draws_and_a_resting_hand_does_not() -> None:
    got = node("""const g = C.pointerGate(), e = (id, type, more) => ({pointerId: id, pointerType: type, isPrimary: true, button: 0, buttons: 1, ...more});
      return [g.down(e(1, 'touch')), g.up(e(1, 'touch')), g.down(e(2, 'pen')), g.down(e(3, 'touch')), g.down(e(4, 'touch', {isPrimary: false})), g.owns(e(3, 'touch')), g.owns(e(2, 'pen')),
              g.up(e(3, 'touch')), g.active, g.up(e(2, 'pen')), g.down(e(5, 'touch')), g.down(e(6, 'mouse', {button: 2})), g.down(e(7, 'mouse'))];""")
    assert got == [True, True, True, False, False, False, True, False, True, True, False, False, True]


@node_only
def test_the_eraser_end_of_a_pen_and_the_points_between_two_events() -> None:
    assert node("return [{pointerType:'pen',button:5,buttons:32},{pointerType:'pen',button:-1,buttons:32},{pointerType:'pen',button:0,buttons:1},{pointerType:'mouse',button:5,buttons:32}].map(C.erases)") == [True, True, False, False]
    assert node("const e = {id: 1}; return [C.samples({getCoalescedEvents: () => [1, 2, 3]}), C.samples({getCoalescedEvents: () => []}).length, C.samples(e)]") == [[1, 2, 3], 1, [{"id": 1}]]
    assert node("const it = {type:'ink', box:[0,0,100,0], pts:[[0,0,2],[100,0,2]]}; return [C.touches(it, 50, 5, 8), C.touches(it, 50, 30, 8)]") == [True, False]


@node_only
def test_a_stroke_follows_its_width() -> None:
    even, varied, dot = node("""const P = f => { const p = []; for (let i = 0; i < 40; i++) C.addPoint(p, i * 4, 0, f(i)); return C.strokePaths(p); };
      return [P(() => 2.3).length, P(i => 1.5 + i / 20).length, C.strokePaths([[1, 1, 2]]).length];""")
    assert even == 1 and varied > 3 and dot == 1


# --- typed lines, and who writes in which hand ----------------------------------------------------------------------------------------

@node_only
@pytest.mark.parametrize(("raw", "tex"), [
    ("f_xx", "f_{xx}"), ("x^2", "x^{2}"), ("a/b", r"\frac{a}{b}"), ("sqrt(x)", r"\sqrt{x}"), ("(x+1)/(x-1)", r"\frac{x+1}{x-1}"), ("e^(-t/2)", r"e^{-\frac{t}{2}}"), (r"\frac{1}{2}", r"\frac{1}{2}"),
])  # fmt: skip
def test_a_typed_line_is_typeset(raw: str, tex: str) -> None:
    assert node(f"return C.toTeX({json.dumps(raw)})") == tex


@node_only
def test_typed_words_stay_words_and_subjects_are_all_the_same() -> None:
    assert node("return ['The matrix is invertible here', 'x^2 + 1 = 0', 'let $x$ be real'].map(C.isProse)") == [True, False, True]
    assert node(r"return C.toTeX('int_0^t s ds').startsWith('\\int_{0}^{t}')")
    assert node("return C.typeset('Look at f_xx here, not at $f_x$.')") == "Look at $f_{xx}$ here, not at $f_x$."


def test_the_tutor_writes_by_hand_and_only_the_statement_and_typed_lines_are_typeset() -> None:
    js, hand, css = (p.read_text(encoding="utf-8") for p in (BOARD, HAND, CSS))
    assert "#3F6283" in hand and "#3f6283" in (css + hand).lower()
    assert "katex" not in hand.lower()
    assert "H.create(" in js or "hand.create(" in js.lower()
    assert "prefers-reduced-motion" in css


@node_only
def test_every_sign_a_tutor_may_write_has_a_glyph_and_long_marks_break_between_words() -> None:
    assert node("return H.clean('f_xx')") == "f_{xx}"
    rows, w = node("const r = H.wrap('look at the second line once more please', 150); return [r, r.map(x => H.width(x))];")
    assert len(rows) > 1 and " ".join(rows) == "look at the second line once more please" and max(w) <= 150


# --- plots ----------------------------------------------------------------------------------------------------------------------------

@node_only
def test_a_formula_is_read_not_run() -> None:
    assert node("return [C.compile('2x^2 - 1')(3), C.compile('-x^2')(2), C.compile('min(x, 1)')(5), C.compile('2^3^2')(0)]") == [17, -4, 1, 512]
    bad = ["alert(1)", "x.constructor", "constructor", "toString(x)", "x;1", "", "(x", "x=>x", "min(x)", "__proto__"]
    assert node(f"return {json.dumps(bad)}.map(C.compile)") == [None] * len(bad)


@node_only
def test_a_plot_is_checked_by_the_page_too_and_is_the_same_each_time() -> None:
    assert node("""return [null, {kind: 'html'}, {kind: 'graph', x: [0, 1], series: [{expr: 'fetch(x)'}]}, {kind: 'graph', x: [1, 0], series: [{expr: 'x'}]},
      {kind: 'diagram', nodes: [{id: 'a', x: 3, y: 0}], edges: []}].map(C.checkPlot)""") == [None] * 5
    same, up, end = node("""const s = C.checkPlot({kind: 'graph', x: [0, 2], series: [{process: 'brownian'}, {process: 'quadratic_variation'}]});
      const a = C.series(s, 5), q = a[1].pts; return [JSON.stringify(a) === JSON.stringify(C.series(s, 5)), q.every((p, i) => !i || p[1] >= q[i - 1][1]), q[q.length - 1][1]];""")
    assert same and up and 1.2 < end < 2.8       # the quadratic variation climbs to about t
    assert node("return C.pieces([[0, 0], [1, 9], [2, 0]], -1, 1).length") == 2


PLOTS = {
    "four lines that end together": {"kind": "graph", "x": [0, 1], "xlabel": "t", "series": [{"expr": f"x*{k}", "label": n, "style": s} for k, n, s in ((1, "delta hedge", "solid"), (.98, "rebalance", "dashed"), (.95, "cash", "faint"), (.9, "stock", "dashed"))]},
    "a point on a curve": {"kind": "graph", "x": [50, 150], "xlabel": "S", "ylabel": "option value", "series": [{"expr": "max(x-100,0)", "label": "payoff", "style": "dashed"}, {"expr": "ln(1+exp((x-100)/8))*8", "label": "C(S)"}, {"points": [[100, 5.5]], "dots": True, "label": "rebalance"}]},
    "long axis names": {"kind": "graph", "x": [0, 10], "xlabel": "number of items", "ylabel": "steps", "series": [{"expr": "x", "label": "n"}, {"expr": "ln(x+1)", "label": "log n"}, {"expr": "x^2/10", "label": "n^2"}]},
    "a line that ends on the axis": {"kind": "graph", "x": [0, 10], "xlabel": "time", "series": [{"expr": "exp(-x)", "label": "decay"}, {"expr": "0.02", "label": "limit", "style": "dashed"}]},
    "both ways between two nodes": {"kind": "diagram", "nodes": [{"id": "a", "label": "m", "x": .2, "y": .5, "shape": "box"}, {"id": "b", "label": "wall", "x": .8, "y": .5, "shape": "box"}, {"id": "c", "label": "centre", "x": .5, "y": .5, "shape": "dot"}],
                                    "edges": [{"from": "a", "to": "b", "label": "spring force"}, {"from": "b", "to": "a", "label": "-kx"}]},
}  # fmt: skip


@node_only
@pytest.mark.parametrize("name", PLOTS)
def test_the_words_of_a_plot_do_not_cover_each_other(name: str) -> None:
    got = node(f"""const labels = []; H.plot(C.checkPlot({json.dumps(PLOTS[name])}), {{x: 100, y: 50, w: 380, h: 230}}, C, 7, {{labels}});
      const hit = []; labels.forEach((a, i) => labels.slice(i + 1).forEach(b => {{ if (C.meets(a.box, b.box)) hit.push([a.text, b.text]); }}));
      return {{hit, texts: labels.map(l => l.text).filter(Boolean), out: labels.filter(l => l.box[0] < 70 || l.box[2] > 580 || l.box[1] < 34 || l.box[3] > 310).map(l => l.text)}};""")
    spec = PLOTS[name]
    want = {s["label"] for s in spec.get("series", [])} | {e["label"] for e in spec.get("edges", [])}
    assert got["hit"] == [] and got["out"] == [] and want <= set(got["texts"])


@node_only
def test_the_zero_of_an_axis_stands_there_once_and_no_word_of_a_hint_alone() -> None:
    assert node("""const labels = []; H.plot(C.checkPlot({kind: 'graph', x: [1, 2], series: [{expr: 'x-1', label: 'f'}, {expr: '0', label: '0'}]}), {x: 100, y: 50, w: 380, h: 230}, C, 7, {labels});
      return labels.map(l => l.text).sort()""") == ["0", "f", "x"]
    rows = node("return H.wrap('How does m a combine m and a?', H.width('How does m a combine m and') + 4)")
    assert len(rows) == 2 and len(rows[1]) > 8


@node_only
def test_a_name_far_from_its_line_is_tied_to_it_and_a_near_one_is_not() -> None:
    thin = "s => H.plot(C.checkPlot({kind: 'graph', x: [0, 1], series: s}), {x: 0, y: 0, w: 380, h: 230}, C, 7).filter(p => p.w === .9).length"
    assert node(f"const thin = {thin}; return [thin([{{expr: 'x', label: 'one'}}]), thin([{{expr: 'x', label: 'one'}}, {{expr: 'x', label: 'two'}}, {{expr: 'x', label: 'three'}}]) > 0]") == [0, True]


# --- formulas among words (app.js setRich: notes of the tutor, briefs, the chat) ----------------------------------------------------------

def rich(text: str) -> list[str]:
    """What stands in the page, in order: formulas as <i>..</i> and displayed ones as <d>..</d>."""
    app = (UI / "app.js").read_text(encoding="utf-8")
    js = (FAKE_DOM + "const langs = {subtitle: 'en'};\n" + _between(app, "  const MATH = ", "  // UI84FIX4: each formula once") + f"const el = new N(); setRich(el, {json.dumps(text)});"
          + "process.stdout.write(JSON.stringify(el.kids.map(k => k.className ? (k.className === 'tex disp' ? ['d', k.text] : ['i', k.text]) : ['', k.text])))")  # fmt: skip
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-800:]
    out: list[str] = []
    for kind, t in json.loads(r.stdout):
        t = t.replace("<K>", "").replace("</K>", "")
        if kind or not out or out[-1].startswith("<"):
            out.append(f"<{kind}>{t}" if kind else t)
        else:
            out[-1] += t
    return out


@node_only
@pytest.mark.parametrize(("text", "want"), [
    ("The lines $d(B_t^2)=2B_t\\,dB_t$ and $B_T^2=0$ still show it.", ["The lines ", "<i>d(B_t^2)=2B_t\\,dB_t", " and ", "<i>B_T^2=0", " still show it."]),
    ("The lines\n$a^2$\nand\n$b^2$\nstill show it.", ["The lines\n", "<i>a^2", "\nand\n", "<i>b^2", "\nstill show it."]),
    ("First $$a=1$$\nand\n$$b=2$$ then.", ["First ", "<d>a=1", "\nand\n", "<d>b=2", " then."]),
    ("Let $S$ satisfy $dS$, and $x + 1$.", ["Let ", "<i>S", " satisfy ", "<i>dS", ", and ", "<i>x + 1", "."]),
    ("It costs $5 and $10 today.", ["It costs $5 and $10 today."]),
    ("From $5 to $10, or \\$3 and \\$4.", ["From $5 to $10, or $3 and $4."]),
    ("At \\$50, \\(K = 50\\) and $x = \\$2$.", ["At $50, ", "<i>K = 50", " and ", "<i>x = \\$2", "."]),
    ("$$\\text{if $x$ is } 0,\\ \\$5$$", ["<d>\\text{if $x$ is } 0,\\ \\$5"]),
    ("The earlier lines $$ and $$ still show it.", ["The earlier lines  and  still show it."]),        # two empty formulas: the words between them are words
    ("Then $$a$ and $$b=2$$.", ["Then $$a$ and ", "<d>b=2", "."]),        # one stray sign does not turn the rest round
    ("\\(a\\) and \\[b\\]", ["<i>a", " and ", "<d>b"]),
])  # fmt: skip
def test_formulas_among_words(text: str, want: list[str]) -> None:
    assert rich(text) == want


@node_only
def test_many_text_parts_without_an_end_are_read_quickly() -> None:
    text = "$$" + "\\text{a} " * 60 + "x"
    assert rich(text) == [text]


@node_only
def test_the_markdown_chat_reads_formulas_the_same_way() -> None:
    js = f"globalThis.window = {{}}; require({json.dumps(str(UI / 'md.js'))});"
    r = subprocess.run(["node", "-e", js + "console.log(Object.keys(window.AmadeusMd || {}).join(' '))"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-400:]
    md, app = (UI / "md.js").read_text(encoding="utf-8"), (UI / "app.js").read_text(encoding="utf-8")
    shown, inline = _between(app, "(?<!\\\\)\\$\\$", "|\\\\\\(("), _between(app, "\\\\\\(((?:", "|(?<![\\\\$\\w])")
    dollar = _between(app, "(?<![\\\\$\\w])\\$(?=\\S)", "/g;")
    assert all(f"/{x}/," in md for x in (shown, inline, dollar)) and _between(app, "WORDS = ", ";") in md


@node_only
def test_a_pipe_table_of_a_statement_is_a_table_and_the_lines_round_it_stay() -> None:
    text = "At \\$50:\n\n| \\(\\sigma\\) | 20% | 25% |\n|---|:-:|---|\n| Price | 2.243 | $x^2$ |\n\n(a) One?\n(b) Two | three?"
    js = f"globalThis.window = {{}}; require({json.dumps(str(UI / 'md.js'))}); console.log(JSON.stringify([{json.dumps(text)}, 'a | b', '', '|a|b|\\n|-|-|'].map(window.AmadeusMd.split)));"
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-400:]
    got, plain, empty, bare = json.loads(r.stdout)
    assert got == ["At \\$50:", {"head": [r"\(\sigma\)", "20%", "25%"], "align": ["", "center", ""], "rows": [["Price", "2.243", "$x^2$"]]}, "(a) One?\n(b) Two | three?"]
    assert plain == ["a | b"] and empty == [] and bare == [{"head": ["a", "b"], "align": ["", ""], "rows": []}]
    js = BOARD.read_text(encoding="utf-8")
    assert "AmadeusMd.split(text)" in js and "o.rich(c, r[i]" in js            # the cells are set like the words: formulas in them are formulas


def test_the_statement_is_ink_and_only_the_tutor_is_slate() -> None:
    css = CSS.read_text(encoding="utf-8")
    assert re.search(r"\.bd-top\{[^}]*color:var\(--ink\)", css) and re.search(r"\.bd-brief\{color:var\(--tutor\)", css)
    assert not re.search(r"\.bd-(?:top|set)[^{}]*\{[^}]*--tutor", css)


# --- select, and pages -----------------------------------------------------------------------------------------------------------------

BOARD_ITEMS = """const items = [{id: 'a', type: 'ink', pts: [[10, 10, 2], [40, 10, 2]], box: [10, 10, 40, 10]}, {id: 't', type: 'typed', raw: 'x', x: 10, y: 100, box: [10, 100, 60, 130]},
  {id: 'm', type: 'mark', rid: 'r', x: 200, y: 142, box: [198, 100, 300, 156]}, {id: 'w', type: 'arrow', rid: 'r', pts: [[190, 120], [100, 120]], box: [100, 120, 190, 120]}, {id: 'q', type: 'q', box: [0, 0, 900, 900]}];"""


@node_only
def test_select_takes_strokes_and_typed_lines_and_a_note_with_its_arrow() -> None:
    assert node(BOARD_ITEMS + "return [[20, 12], [20, 40], [30, 110], [250, 120]].map(([x, y]) => C.pickAt(items, x, y, 8))") == [["a"], [], ["t"], ["m", "w"]]
    assert node(BOARD_ITEMS + "return [C.pickIn(items, [0, 0, 70, 140]), C.pickIn(items, [0, 200, 900, 300])]") == [["a", "t"], []]


@node_only
def test_a_moved_item_is_a_new_one_with_the_same_content() -> None:
    a, t, w = node(BOARD_ITEMS + "return [C.moved(items[0], 5.4, -3, 'n'), C.moved(items[1], 5, 6, 'n2'), items[0].box]")
    assert a == {"id": "n", "type": "ink", "pts": [[15, 7, 2], [45, 7, 2]], "box": [15, 7, 45, 7]} and w == [10, 10, 40, 10]
    assert (t["x"], t["y"], t["box"], t["raw"]) == (15, 106, [15, 106, 65, 136], "x")


@node_only
def test_pages_of_old_and_new_boards_and_the_steps_of_each() -> None:
    items = "const items = {a: {type: 'ink'}, b: {type: 'typed'}, q: {type: 'q'}};"
    assert node(items + "return C.pagesOf({items, now: ['a', 'q', 'gone']})") == {"pages": [["a"]], "page": 0}                     # a board from before
    assert node(items + "return C.pagesOf({items, now: ['b'], pages: [['a'], ['b', 'q']], page: 1})") == {"pages": [["a"], ["b"]], "page": 1}
    assert node(items + "return C.pagesOf({items, pages: [['a'], []], page: 9}).page") == 1
    steps = "const s = [{add: ['a'], del: []}, {add: ['b'], del: [], p: 1}, {add: ['c'], del: ['a']}, {add: ['d'], del: [], p: 1}];"
    assert node(steps + "return [0, 1, 2, 3].map(n => C.pageAt(s, n))") == [["a"], ["b"], ["c"], ["b", "d"]]


@node_only
def test_a_board_knows_the_task_it_belongs_to() -> None:
    keys = ["cu/topic/25aad3d5c6ba", "cu/topic/tutorial", "cu/topic/problem_set", "free", "match/ab/0", "match-work/ab/a", "match-next/ab/cd", "", None]
    got = node(f"return {json.dumps(keys)}.map(C.taskOf)")
    where = {"curriculum_id": "cu", "topic_id": "topic"}
    assert got[:3] == [{**where, "task_kind": "problem_set", "problem_id": "25aad3d5c6ba"}, {**where, "task_kind": "tutorial"}, {**where, "task_kind": "problem_set"}] and got[3:] == [None] * 6


def test_exit_select_pages_and_submit_are_on_the_board_but_not_on_the_sheet_of_a_match() -> None:
    js = BOARD.read_text(encoding="utf-8")
    assert "!o.only && S.tool === k ? 'select' : k" in js and "if (!o.bare) tools.append(pager)" in js and "if (o.exit) root.append(exit)" in js and "if (o.submit) root.append(hand)" in js
    assert "pages: S.pages, page: S.page" in js
    assert "next.disabled" not in js and "'New page' : 'Next page'" in js          # after the last page there is always a new one
    assert int(re.search(r"MAX_PAGES = (\d+)", js)[1]) == MAX_PAGES
    sheet = js.index("root.append(scroll")     # the sheet covers the whole board: a button put in before it is seen and gets no click
    assert sheet < js.index("root.append(exit)") and sheet < js.index("root.append(hand)")


# --- submit solution ---------------------------------------------------------------------------------------------------------------------

@node_only
def test_the_chooser_knows_its_files_and_when_there_is_no_camera() -> None:
    js = f"const S = require({json.dumps(str(UI / 'submit.js'))}); console.log(JSON.stringify([['a.PDF', 'b.jpeg', 'c.heic', 'pdf'].map(S.typeOf), [['a.pdf', 5], ['a.png', 0], ['a.exe', 5], ['a.jpg', 2e7]].map(([name, size]) => S.refused({{name, size}})), [{{touch: true, camera: true}}, {{camera: true}}, {{}}].map(S.wayOf)]))"
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-400:]
    types, refused, ways = json.loads(r.stdout)
    assert types == ["application/pdf", "image/jpeg", "", ""] and refused[0] == "" and all(refused[1:]) and ways == ["field", "live", "none"]
    text = (UI / "submit.js").read_text(encoding="utf-8")
    assert re.findall(r"btn\('', '([^']+)', pick", text) == ["Board", "Upload file", "Take photo"] and "'capture', 'environment'" in text and "innerHTML" not in text


# --- lines and the pause ---------------------------------------------------------------------------------------------------------------

@node_only
def test_strokes_make_lines_from_top_to_bottom() -> None:
    got = node("""const i = (id, ...box) => ({id, type: 'ink', box});
      return C.linesOf([i('b', 10, 100, 40, 130), i('a', 10, 10, 40, 40), i('a2', 50, 12, 80, 38), {id: 't', type: 'typed', raw: 'x', box: [10, 200, 60, 230]}, {id: 'p', type: 'plot', box: [0, 0, 9, 9]}]).map(l => [l.key, l.ids, l.raw])""")
    assert got == [["a", ["a", "a2"], ""], ["b", ["b"], ""], ["t", ["t"], "x"]]


@node_only
def test_one_hint_for_a_line_until_it_is_written_again() -> None:
    got = node("const h = [{ids: ['a', 'b']}]; return [['a', 'b'], ['a', 'b', 'c'], ['a', 'c'], ['a', 'b', 'c', 'd', 'e'], ['z']].map(ids => C.wasHinted({ids}, h))")
    assert got == [True, True, False, False, False]
    assert node("return C.circled([0, 0, 50, 50], [{id: 1, box: [5, 5, 40, 40]}, {id: 2, box: [5, 90, 40, 120]}]).map(l => l.id)") == [1]


GATE = """let t = 0; const log = [], g = C.pauseGate({pause: 12, prepare: 6, now: () => t * 1000, ask: () => log.push('ask@' + t), show: () => log.push('show@' + t), drop: () => log.push('drop@' + t)});
  const run = (to, ready = true, busy = false) => { while (t < to) { t++; g.tick(ready, busy); } };"""


@node_only
def test_a_pause_of_twelve_seconds_asks_once() -> None:
    assert node(GATE + "g.input(true); run(60); return log;") == ["ask@6", "show@12"]
    assert node(GATE + "run(60); return log;") == [] and node(GATE + "g.input(true); run(60, false); return log;") == []      # nothing written; not ready


@node_only
def test_writing_on_drops_what_was_asked_for_and_starts_the_time_again() -> None:
    assert node(GATE + "g.input(true); run(8); g.input(true); run(40); return log;") == ["ask@6", "drop@8", "ask@14", "show@20"]


@node_only
def test_nothing_while_typing_or_a_question_or_speech() -> None:
    assert node(GATE + "g.input(true); run(40, true, true); return log;") == []
    assert node(GATE + "g.input(true); run(8); run(20, true, true); const n = log.slice(); run(60); return [n, log.filter(x => x.startsWith('show')).length];") == [["ask@6", "drop@9"], 1]


@node_only
def test_no_answer_is_asked_for_once_more_and_silence_is_not() -> None:
    gate = GATE.replace("log.push('ask@' + t)", "{ log.push('ask@' + t); if (fail) g.done(true); }").replace("let t = 0;", "let t = 0, fail = true;")
    assert node(gate + "g.input(true); run(60); return log;") == ["ask@6", "ask@7"]
    assert node(gate + "g.input(true); run(6); fail = false; run(60); return log;") == ["ask@6", "ask@7", "show@12"]
    assert node(GATE + "g.input(true); run(7); g.done(); run(60); return log;") == ["ask@6"]


@node_only
def test_the_empty_line_that_waits_after_enter_does_not_hold_a_hint_back() -> None:
    assert node("const f = (v, commit = 1) => ({commit, el: {value: v}}); return [C.writing(null), C.writing(f('  ')), C.writing(f('x =')), C.writing(f('', null))]") == [False, False, True, True]
    assert "C.writing(field)" in BOARD.read_text(encoding="utf-8")


def test_a_narrow_sheet_ends_above_the_tools() -> None:
    css = CSS.read_text(encoding="utf-8")
    tools = re.search(r"\.bd-tools\{[^}]*bottom:(\d+)px", css)
    clear = re.search(r"\.bd\.narrow \.bd-scroll\{[^}]*bottom:(\d+)px", css)
    assert tools and clear and int(clear[1]) >= int(tools[1]) + 36 + 8


@node_only
def test_a_hint_goes_beside_its_line_and_never_over_other_work() -> None:
    side, under, free = node("""const area = {w: 1000}, line = [40, 100, 300, 130];
      const a = C.hintPlace(line, 200, 60, [line], area), b = C.hintPlace([40, 100, 900, 130], 200, 60, [[40, 100, 900, 130], [40, 150, 900, 220]], area);
      return [a, b, [[40, 100, 900, 130], [40, 150, 900, 220]].some(t => C.meets([b.x, b.y, b.x + 200, b.y + 60], t))];""")
    assert side["side"] and side["x"] > 300 and not under["side"] and under["y"] > 220 and free is False


# --- Footprints -------------------------------------------------------------------------------------------------------------------------

@node_only
def test_the_clock_shows_the_board_as_it_was() -> None:
    steps = "const s = [{add: ['a'], del: []}, {add: ['b'], del: []}, {add: ['c'], del: ['a'], end: true}, {add: ['a'], del: []}];"
    assert node(steps + "return [0, 1, 2, 3].map(n => C.boardAt(s, n).sort())") == [["a"], ["a", "b"], ["b", "c"], ["a", "b", "c"]]
    assert node(steps + "return C.stagesOf(s)") == [{"n": 1, "from": 0, "to": 2}, {"n": 2, "from": 3, "to": 3}]
    assert node("return C.difference(['a', 'b'], ['b', 'c'])") == {"add": ["c"], "del": ["a"]}


@node_only
def test_subtitles_are_short() -> None:
    text = "Look at the second line, and then at what the first line gives you there. What is still missing?"
    got = node(f"return C.phrases({json.dumps(text)})")
    assert " ".join(got) == text and max(map(len, got)) <= 61


# --- the files --------------------------------------------------------------------------------------------------------------------------

@node_only
@pytest.mark.parametrize("name", ["board.js", "board_core.js", "board_hand.js", "submit.js", "app.js", "curriculum.js", "curriculum_problems.js"])
def test_the_scripts_parse(name: str) -> None:
    assert subprocess.run(["node", "--check", str(UI / name)], capture_output=True, timeout=30).returncode == 0


@pytest.mark.parametrize("path", [CORE, HAND, BOARD, CSS], ids=lambda p: p.name)
def test_no_code_from_text_nothing_from_outside_no_cjk(path: Path) -> None:
    s = path.read_text(encoding="utf-8")
    assert not re.search(r"\beval\(|new Function|javascript:|\son\w+=\"", s)
    assert not re.search(r"https?://(?!www\.w3\.org/)", s) and "@import" not in s
    assert not re.search(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]", s)


def test_what_was_cut_stays_cut() -> None:
    page = (UI / "index.html").read_text(encoding="utf-8")
    board = page[page.index('id="openboard"') : page.index("</section>", page.index('id="openboard"'))]
    for words in ("Look at my work", "Teaching Studio", "Notebook", "Whiteboard", "AI", "Correct", "Great job"):
        assert words not in board + BOARD.read_text(encoding="utf-8"), words
    assert "<script>" not in page and " onclick=" not in page


def test_the_ways_in() -> None:
    page, app, cur, prob = ((UI / n).read_text(encoding="utf-8") for n in ("index.html", "app.js", "curriculum.js", "curriculum_problems.js"))
    assert 'id="boardBtn"' in page and "#board" in app and "Open board" not in cur and "Open board" in prob      # a task has Start alone
    assert "o.board" in prob       # without the board the problem page is as before
