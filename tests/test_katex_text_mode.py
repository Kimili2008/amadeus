"""Formulas inside the words of a formula (\\mbox{with probability $0.5$}): found whole by every splitter, and drawn by the real KaTeX."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from core.voice_bridge import tex_spans
from tests.test_ui84fix3 import JS, UI, _between, node_only

CASES = r"S_T=\left \{ \begin{array}{ll} 120& \mbox{with probability $0.5$},\\ 60& \mbox{with probability $0.5$}. \end{array} \right."
TEX = [
    CASES, r"\text{if $x > 0$}", r"\mbox{cost is \$5}", "a+b", r"\mbox{a {b $\frac{1}{2}$} c}", r"\mbox{pay \$100 or \$0.50 if $x_{1}$}",
    r"x_\mbox{if \(i\)}", r"\text{a \mbox{b $x$}}", r"\hbox{$x$ and $y$}",
    *(rf"\{c}{{for $n^2$ and \(m\)}}" for c in ("textrm", "textsf", "textit", "textbf", "texttt", "textsc", "textsl")),
]  # fmt: skip
WRAPS = [("$", "$"), ("$$", "$$"), (r"\(", r"\)"), (r"\[", r"\]")]


def _run(body: str, data: Any) -> Any:
    head = f"""
globalThis.window = {{ addEventListener() {{}} }}; const IN = JSON.parse(process.argv[1]);
window.katex = require({json.dumps(str(UI / 'katex' / 'katex.min.js'))});
const seen = [], real = window.katex.renderToString;
window.katex.render = (t, el, o) => {{ const h = real(t, o); seen.push({{ tex: t, bad: /katex-error|#cc0000/.test(h), html: h }}); el.className = 'k'; }};
class N {{ constructor() {{ this.kids = []; this.classList = {{ add() {{}}, contains: () => false }}; }} appendChild(k) {{ this.kids.push(k); }} append(...k) {{ this.kids.push(...k); }}
  setAttribute() {{}} set textContent(v) {{ this.kids = []; }} }}
globalThis.document = {{ createElement: () => new N(), createTextNode: t => t }};
require({json.dumps(str(UI / 'md.js'))}); require({json.dumps(str(UI / 'math_widget.js'))});
const langs = {{ subtitle: 'en' }};
"""
    code = head + _between(JS, "  const MATH = ", "  // UI84FIX4: each formula once") + f"process.stdout.write(JSON.stringify((() => {{ {body} }})()));"
    r = subprocess.run(["node", "-e", code, json.dumps(data)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


@node_only
@pytest.mark.parametrize("a,b", WRAPS)
def test_every_way_to_the_page_draws_it_whole(a: str, b: str) -> None:
    texts = [f"Let {a}{t}{b} hold." for t in TEX]
    chat = _run("IN.forEach(t => setRich(new N(), t)); return seen;", texts)
    page = _run("const M = window.AmadeusMd.create({ tex: texInto }); IN.forEach(t => M.render(new N(), t, false)); return seen;", texts)
    for got in (chat, page):
        assert [x["tex"] for x in got] == TEX and not [x["tex"] for x in got if x["bad"]]
    assert [tex_spans(t) for t in texts if t != f"Let {a}a+b{b} hold."] == [[t] for t in TEX if t != "a+b"]      # the core finds the same


@node_only
def test_a_displayed_block_and_the_labels_of_a_widget() -> None:
    got = _run("const M = window.AmadeusMd.create({ tex: texInto }); IN.forEach(t => M.render(new N(), t, false)); return seen;", [f"$$\n{CASES}\n$$", f"\\[\n{CASES}\n\\]"])
    assert [(x["tex"], x["bad"]) for x in got] == [(CASES, False)] * 2
    parts = _run("return IN.map(window.MathWidget.parts);", [f"y at {a}{CASES}{b} here" for a, b in (WRAPS[0], WRAPS[2])])
    assert parts == [[{"text": "y at "}, {"tex": CASES}, {"text": " here"}]] * 2


@node_only
def test_money_stays_money() -> None:
    [one] = _run(r"setRich(new N(), IN); return seen;", r"$\mbox{cost is \$5}$")
    assert "$" in one["html"] and not one["bad"]
    assert _run("IN.forEach(t => setRich(new N(), t)); return seen;", ["It costs $5 and $10.", r"From \$100 to \$0.50."]) == []


@node_only
def test_many_or_open_text_parts_are_read_quickly() -> None:
    text = ["$$" + r"\mbox{a $x$} " * 200 + "x", "$" + r"\text{a} " * 200, r"\(" + r"\mbox{" * 200, r"$a \mbox{b $c$"]
    _run("IN.forEach(t => { setRich(new N(), t); window.AmadeusMd.inline(t); }); return 0;", text)
    for t in text:
        tex_spans(t)
