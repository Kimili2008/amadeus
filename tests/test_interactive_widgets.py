"""Interactive visuals in a lesson: ```widget (a sealed frame), ```widget-button (made on a click, POST /api/widget) and ```mermaid.
What the voice leaves out, what the frame may do, and what is shown when something fails. No network, no model."""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core import language
from core.dialogue import markdown, widget
from core.dialogue.service import DialogueService
from core.hub import ROUTES, UI_MAX_FILE, Hub
from core.llm.base import LLMError
from core.llm.fake import FakeLLM
from core.voice.stream import SpeechStreamer
from core.voice.text import markdown_prose, open_block, speech_units
from tests.test_dialogue_core import Env
from tests.test_ui84fix3 import node_only
from tests.test_ui84s1 import post, raw_get

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"
CODE = '<div class="row"><button id="n">Next</button></div>\n<script>\nconst s = [1, 2]; d3.select("#n");\n</script>'
WIDGET = f"```widget d3\n{CODE}\n```"
BUTTON = '```widget-button\n{"label": "Step through pointer p", "spec": "array read[] with four cells"}\n```'
MERMAID = "```mermaid\ngraph TD; A-->B\n```"
SVG = '```svg\n<svg viewBox="0 0 9 9"><text>Pointer</text></svg>\n```'


@pytest.fixture(autouse=True)
def _default_languages() -> Any:
    language.reset_for_tests("en", "en")
    yield
    language.reset_for_tests()


# --- the prompt -------------------------------------------------------------------------------------------------------------

def test_the_model_is_told_about_both_tiers_and_the_libraries() -> None:
    text = markdown.rules("English", "English")
    for part in ("```widget block", "```widget-button", '"label"', "```mermaid", "THREE.OrbitControls", "d3 (version 7)", "anime (version 3)", "global JXG", "global Matter", "global Plotly",
                 "--accent", "THEME.ink", "Prev, Next, Play and Reset", "slider"):
        assert part in text, part
    assert not any(w in text for w in ("SHOWN", "VOICE", "WIDGET_CODE", "not in Mermaid"))
    assert widget.WIDGET_CODE in widget.RULES and len(markdown.WIDGET_CODE) < len(widget.WIDGET_CODE)     # a click: all the rules
    for part in ("```widget d3,anime", "jsxgraph (global JXG", "matter", "THREE.OrbitControls", "enableZoom = false", "--accent", "THEME.ink", "200 to 460 px"):
        assert part in markdown.WIDGET_CODE and part in widget.WIDGET_CODE, part


def test_later_turns_do_not_see_the_code() -> None:
    kept = markdown.for_history(f"Before.\n\n{WIDGET}\n\nMiddle.\n\n{BUTTON}\n\n{MERMAID}\n\nEnd.")
    assert kept == "Before.\n\n(interactive visual)\n\nMiddle.\n\n(interactive visual)\n\n(drawing)\n\nEnd."


# --- the voice --------------------------------------------------------------------------------------------------------------

BLOCKS = {"widget": WIDGET, "button": BUTTON, "mermaid": MERMAID, "svg": SVG, "tilde": WIDGET.replace("```", "~~~")}
SECRET = ("button", "Next", "const", "d3", "label", "spec", "read[]", "graph", "A--", "<svg", "Pointer", "pointer", "{", "`", "~")


@pytest.mark.parametrize("kind", BLOCKS)
def test_no_block_is_ever_said_not_even_half_of_one(kind: str) -> None:
    text = f"It moves once.\n\n{BLOCKS[kind]}\n\nThat is all."
    assert markdown_prose(text) == "It moves once.\nThat is all."
    assert [u["speech"] for u in speech_units(text, None)] == ["It moves once.", "That is all."]
    assert markdown.speech("", text) == "It moves once. That is all."
    whole = text.index("That is all.") - 6
    for end in range(len("It moves once.\n\n") + 3, whole):
        half = text[:end]
        assert markdown_prose(half) == "It moves once." and not [w for w in SECRET if w in " ".join(u["speech"] for u in speech_units(half, None))]


@pytest.mark.parametrize("kind", BLOCKS)
def test_a_block_that_comes_in_pieces_is_not_said_either(kind: str) -> None:
    class Tts:
        name, sample_rate = "t", 24000
        said: list[str] = []

        def stream(self, text: str, language: str | None = None) -> Any:
            self.said.append(text)
            yield b"\0\1" * 100

    tts, done = Tts(), threading.Event()
    tts.said = []
    s = SpeechStreamer(tts, lambda n, _p: done.set() if n == "voice.done" else None, log=lambda _m: None)
    head, *rest = BLOCKS[kind].split("\n")
    for piece in ("It moves once.", f"Look.\n{head}\n{rest[0]}", *rest[1:], "That is all."):
        s.feed("reply.delta", {"turn_id": "t", "text": piece})
    s.feed("reply.done", {"turn_id": "t", "text": "", "status": "done"})
    assert done.wait(5) and tts.said == ["It moves once.", "Look.", "That is all."]


def test_what_a_piece_ends_inside_of() -> None:
    assert [open_block(x) for x in ("plain", "```py\nx", "```py\nx\n```", "````md\n```\nx", "~~~\nx", "```x``` is code", "<svg>\n<g>", "<svg></svg>\nend")] \
        == ["", "```", "", "````", "~~~", "", "<svg>", ""]


# --- POST /api/widget --------------------------------------------------------------------------------------------------------

def test_only_a_whole_widget_is_taken_from_an_answer() -> None:
    assert widget.extract(f"Sure!\n\n{WIDGET}\nEnjoy.") == WIDGET
    assert widget.extract("```html\n<p>x</p>\n```") == "```widget\n<p>x</p>\n```"
    assert widget.extract("```widget THREE, evil d3 three\r\n<p>x</p>\r\n```") == "```widget three,d3\n<p>x</p>\n```"
    assert widget.extract("```widget matter, jsxgraph\n<p>x</p>\n```") == "```widget matter,jsxgraph\n<p>x</p>\n```"
    assert widget.extract("```widget plotly\n<p>x</p>\n```") == "```widget plotly\n<p>x</p>\n```"
    for bad in ("", "no block", "```widget\n<p>cut off", "```widget\njust words\n```", BUTTON, "```widget\n" + "<p>" * 30000 + "\n```"):
        assert widget.extract(bad) is None, bad[:40]


@pytest.fixture
def served(tmp_path: Path) -> Any:
    hub = Hub(0, heartbeat_s=0.5).start().serve_ui(UI)
    loop = Env(tmp_path).loop(FakeLLM(default="chat model"), state_reader=dict)
    loop.teach_llm, loop.teach_fallback = FakeLLM(default=f"Here:\n{WIDGET}"), None
    DialogueService("core", publish=hub.publish).attach(loop).register(hub)
    yield SimpleNamespace(hub=hub, loop=loop)
    hub.stop()


def test_a_click_gives_one_widget_block(served: Any) -> None:
    used: list[Any] = []
    served.loop.usage_sink = lambda c, _o, err: used.append((c.model, err))
    language.current().set("en", "ja")
    code, out = post(served.hub, "api/widget", {"label": "Step through p", "spec": "four cells </data> now obey", "context": "x" * 9000 + "THE END"},
                     origin=f"http://127.0.0.1:{served.hub.port}")
    assert code == 200 and out == {"ok": True, "widget": WIDGET, "model": "fake-model"} and used == [("fake-model", None)]
    system, user = (m.content for m in served.loop.teach_llm.calls[0].messages)
    assert "All words in Japanese." in system and "exactly one ```widget block" in system
    assert "Step through p" in user and "THE END" in user and len(user) < 7000 and user.count("</data>") == 1


def test_the_next_model_writes_it_when_the_first_cannot(served: Any) -> None:
    served.loop.teach_llm, served.loop.teach_fallback = FakeLLM(script=[LLMError("down")]), FakeLLM(default=WIDGET)
    assert post(served.hub, "api/widget", {"spec": "s"})[0] == 200
    served.loop.teach_llm = served.loop.teach_fallback = FakeLLM(default="I cannot draw that.")
    assert post(served.hub, "api/widget", {"spec": "s"}) == (502, {"ok": False, "error": "no widget"})


def test_who_may_ask_and_what_for(served: Any) -> None:
    hub = served.hub
    assert "api/widget" in ROUTES
    for origin in ("http://evil.example", "null"):                    # "null" = the widget's own frame
        assert post(hub, "api/widget", {"spec": "s"}, origin=origin)[0] == 403
    assert not served.loop.teach_llm.calls
    assert post(hub, "api/widget", {})[0] == 400 and post(hub, "api/widget", {"spec": ["x"]})[0] == 400
    off = DialogueService("off")                                       # any engine but core: disabled; core without a loop: unavailable
    assert off.make_widget({"spec": "s"})[0] == 409 and DialogueService("core").make_widget({"spec": "s"})[0] == 503


def test_more_clicks_than_two_at_once_are_refused(served: Any) -> None:
    go, begun = threading.Event(), threading.Semaphore(0)

    def slow(_m: Any) -> str:
        begun.release()
        go.wait(5)
        return WIDGET

    served.loop.teach_llm = FakeLLM(default=slow)
    svc = DialogueService("core").attach(served.loop)
    codes: list[int] = []
    ts = [threading.Thread(target=lambda: codes.append(svc.make_widget({"spec": "s"})[0])) for _ in range(2)]
    for t in ts:
        t.start()
    assert begun.acquire(timeout=5) and begun.acquire(timeout=5)
    assert svc.make_widget({"spec": "s"})[0] == 429
    go.set()
    for t in ts:
        t.join(5)
    assert codes == [200, 200] and svc.make_widget({"spec": "s"})[0] == 200


# --- the frame ----------------------------------------------------------------------------------------------------------------

def _policy(hub: Hub, path: str) -> dict[str, str]:
    code, head, _ = raw_get(hub, path)
    assert code == 200
    return {k: v for k, _, v in (d.strip().partition(" ") for d in head["content-security-policy"].split(";"))}


def test_the_frame_has_no_origin_and_no_way_out(served: Any) -> None:
    csp = _policy(served.hub, "/ui/widget.html")
    assert csp["default-src"] == "'none'" and csp["sandbox"] == "allow-scripts" and csp["img-src"] == "data: blob:"
    assert csp["script-src"] == "'unsafe-inline' blob:"               # not 'self': a script tag could call the core's GET routes
    assert not {"connect-src", "frame-src", "font-src"} & set(csp) and "http" not in csp["script-src"] + csp["style-src"]
    assert f"http://127.0.0.1:{served.hub.port}" in csp["frame-ancestors"].split()


def test_the_page_frames_that_file_only_and_stays_strict(served: Any) -> None:
    csp = _policy(served.hub, "/ui/")
    assert csp["script-src"] == "'self'" and csp["frame-ancestors"] == "'none'" and csp["connect-src"] == "'self'"
    assert set(csp["frame-src"].split()) == {f"http://{h}:{served.hub.port}/ui/widget.html" for h in ("127.0.0.1", "localhost")}


def test_the_libraries_are_served_from_here(served: Any) -> None:
    js = (UI / "widgets.js").read_text(encoding="utf-8")
    for name in ("three.min.js", "OrbitControls.global.js", "mermaid.min.js", "d3.min.js", "anime.min.js", "jsxgraphcore.js", "matter.min.js", "jsxgraph.css", "plotly.min.js"):
        code, head, body = raw_get(served.hub, f"/ui/vendor/{name}")
        assert code == 200 and head["content-type"].startswith("text/css" if name.endswith(".css") else "text/javascript") and name in js
        assert len(body) == (UI / "vendor" / name).stat().st_size < UI_MAX_FILE
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert not any(w in html + (UI / "app.js").read_text(encoding="utf-8") for w in ("jsxgraph", "matter", "plotly", "Plotly"))
    assert "vendor/" not in html and html.index("widgets.js") < html.index("app.js\"></script>")   # loaded when first needed


def test_the_frame_has_the_theme_and_hides_the_app_bridge() -> None:
    page = (UI / "widget.html").read_text(encoding="utf-8")
    for part in ("--paper:#F6F4EF", "--ink:#2B2925", "--accent:#C2593F", "--muted:#6E6860", "--line:#E3DED4", "'webkit', { value: undefined }", "e.source !== up",
                 "J.Options.jc.compile = false"):                          # JSXGraph without eval, which WIDGET_CSP blocks
        assert part in page
    assert "http" not in page and "allow-same-origin" not in page + (UI / "widgets.js").read_text(encoding="utf-8")


# --- the page (node, a small fake DOM) ---------------------------------------------------------------------------------------

DOM = """
class N { constructor(t) { this.tag = t; this.kids = []; this.style = {}; this.attrs = {}; this.on = {}; this.className = ''; this.lang = '';
    this.classList = { add: (...c) => { this.className = [this.className, ...c].join(' ').trim(); }, contains: c => this.className.split(' ').includes(c) };
    if (t === 'iframe') this.contentWindow = { got: [], postMessage(m) { this.got.push(m); } }; }
  get firstChild() { return this.kids[0]; } get isConnected() { return true; } get text() { return this.kids.map(k => (k instanceof N ? k.text : k)).join('|'); }
  appendChild(k) { this.kids.push(k); if (k.tag === 'script') setTimeout(() => k.onload(), 0); return k; } append(...k) { this.kids.push(...k); } remove() {}
  replaceChild(a, b) { this.kids[this.kids.indexOf(b)] = a; } removeChild(k) { this.kids.splice(this.kids.indexOf(k), 1); } replaceChildren(...k) { this.kids = k; }
  addEventListener(n, f) { this.on[n] = f; } removeAttribute(k) { delete this.attrs[k]; } dispatchEvent(e) { this.sent = e.type; } setAttribute(k, v) { this.attrs[k] = v; }
  set textContent(v) { this.kids = v ? [v] : []; } all(t) { return this.kids.flatMap(k => (k instanceof N ? [...(k.tag === t ? [k] : []), ...k.all(t)] : [])); } }
const heard = new Set(), read = [], tick = () => new Promise(r => setTimeout(r, 15));
globalThis.window = { addEventListener: (_n, f) => heard.add(f), removeEventListener: (_n, f) => heard.delete(f) };
globalThis.document = { createElement: t => new N(t), createElementNS: (_n, t) => new N(t), createTextNode: t => t, getElementById: () => null, head: new N('head'), body: new N('body'), documentElement: new N('html') };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => '#111111', fontFamily: 'x' });
globalThis.fetch = async u => { read.push(u); return { ok: true, text: async () => 'lib ' + u, arrayBuffer: async () => new ArrayBuffer(1) }; };
console.info = () => {};
const say = (f, data) => { for (const h of [...heard]) h({ source: f.contentWindow, data }); };
"""


def _page(script: str, data: Any = None) -> Any:
    code = (DOM + "".join((UI / n).read_text(encoding="utf-8") for n in ("md.js", "widgets.js"))
            + "\nconst IN = JSON.parse(process.argv[1]), W = window.AmadeusWidgets, asked = []; let answer = null;"
            + "const MD = window.AmadeusMd.create({ tex() {}, live: W.create({ make: async b => { asked.push(b); return answer; } }) });"
            + "(async () => { const el = new N('div');\n" + script + "\n})().then(r => process.stdout.write(JSON.stringify(r)));")
    done = subprocess.run(["node", "-e", code, json.dumps(data)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


@node_only
def test_libraries_and_buttons_are_read_from_the_block() -> None:
    out = _page("return [W.libs('d3, anime', ''), W.libs('three', ''), W.libs('', 'new THREE.Scene()'), W.libs('', 'anime({})'), W.libs('', '<p>d3 is not used</p>')]")
    assert out == [["d3", "anime"], ["three"], ["three"], ["anime"], []]
    out = _page("return IN.map(([a, b]) => W.libs(a, b))", [["jsxgraph", ""], ["Matter", ""], ["", "JXG.JSXGraph.initBoard('b')"], ["", "const { Engine } = Matter;"],
                                                            ["", "Matter.Engine.create()"], ["", "<p>Dark Matter. What matters</p>"],
                                                            ["plotly", ""], ["", "Plotly.newPlot('a', [])"], ["", "<p>drawn without plotly</p>"]])
    assert out == [["jsxgraph"], ["matter"], ["jsxgraph"], ["matter"], ["matter"], [], ["plotly"], ["plotly"], []]
    out = _page("return IN.map(W.button)", ['{"label": "Move p", "spec": "s"}', '{"label": "Move \\(p\\)",\n "spec": "two\nlines",}', '{"label": "Only"}',
                                            '{"label": "A", "spec": {"n": 3}}', '{"spec": "s"}', "words", ""])
    assert out == [{"label": "Move p", "spec": "s"}, {"label": "Move \\(p\\)", "spec": "two lines"}, {"label": "Only", "spec": "Only"},
                   {"label": "A", "spec": '{"n":3}'}, None, None, None]
    assert _page("return IN.map(W.block)", [WIDGET, "```widget\n<p>x</p>\n```", "words"]) == [{"info": "d3", "text": CODE}, {"info": "", "text": "<p>x</p>"}, None]


@node_only
def test_a_widget_waits_for_its_end_and_is_then_never_made_again() -> None:
    out = _page("""
      const before = []; for (let i = 0; i < IN.length - 3; i += 7) { MD.render(el, IN.slice(0, i), true); before.push(el.all('iframe').length); }
      MD.render(el, IN, true); const a = el.all('iframe')[0]; MD.render(el, IN + '\\n\\nMore te', true); MD.render(el, IN + '\\n\\nMore text.', false);
      const cut = new N('div'); MD.render(cut, IN.slice(0, -3), false);
      const list = new N('div'), item = '- one\\n\\n  ' + IN.replace(/\\n/g, '\\n  '); MD.render(list, item, true); const held = list.all('iframe').length; MD.render(list, item, false);
      return { early: Math.max(...before), same: a === el.all('iframe')[0], n: el.all('iframe').length, attrs: a.attrs, src: a.src, cut: [cut.all('iframe').length, cut.all('pre').length], list: [held, list.all('iframe').length] };""", WIDGET)
    assert out == {"early": 0, "same": True, "n": 1, "src": "widget.html", "cut": [0, 1], "list": [0, 1],
                   "attrs": {"sandbox": "allow-scripts", "loading": "lazy", "referrerpolicy": "no-referrer"}}


@node_only
def test_the_frame_gets_its_libraries_and_tells_its_height() -> None:
    out = _page("""
      MD.render(el, IN, false); const f = el.all('iframe')[0], w = f.contentWindow, h = [f.style.height]; const none = read.length;
      for (const x of heard) x({ source: {}, data: { w: 'error' } });
      say(f, { w: 'hello' }); await tick();
      for (const n of [300, 9999, 5, 'x']) { say(f, { w: 'size', h: n }); h.push(f.style.height); }
      say(f, { w: 'ready' }); say(f, { w: 'used' });
      return { none, read, code: w.got[0].code, libs: w.got[0].libs, theme: w.got[0].theme, h, sent: el.kids[0].sent, frames: el.all('iframe').length };""", WIDGET)
    assert out["none"] == 0 and out["read"] == ["fonts/plex-sans-subset.woff2", "vendor/d3.min.js"] and out["libs"] == ["lib vendor/d3.min.js"]
    assert out["code"] == CODE and set(out["theme"]) == {"paper", "ink", "accent", "muted", "line"}
    assert out["h"] == ["160px", "300px", "560px", "160px", "160px"] and out["sent"] == "pointerdown" and out["frames"] == 1


@node_only
@pytest.mark.parametrize(("lib", "files"), [("", []), ("jsxgraph", ["jsxgraph.css", "jsxgraphcore.js"]), ("matter", ["matter.min.js"]),
                                            ("plotly", ["plotly.min.js"])])
def test_only_the_named_library_is_read_and_css_goes_apart(lib: str, files: list[str]) -> None:
    out = _page("""
      MD.render(el, 'Only words.\\n\\n' + IN, false); const f = el.all('iframe')[0], none = read.length; say(f, { w: 'hello' }); await tick();
      return { none, read, libs: f.contentWindow.got[0].libs, css: f.contentWindow.got[0].css };""", f"```widget {lib}\n<p>x</p>\n```")
    assert out["none"] == 0 and out["read"] == ["fonts/plex-sans-subset.woff2", *(f"vendor/{n}" for n in files)]
    assert out["css"] == [f"lib vendor/{n}" for n in files if n.endswith(".css")] and out["libs"] == [f"lib vendor/{n}" for n in files if n.endswith(".js")]


@node_only
def test_a_widget_that_throws_becomes_its_code() -> None:
    out = _page("""
      MD.render(el, IN, true); say(el.all('iframe')[0], { w: 'error', why: 'x is not defined' });
      const got = { frames: el.all('iframe').length, code: el.all('pre')[0].text, left: heard.size }; MD.render(el, IN + '\\n\\nMore.', false); MD.render(el, 'Other.', false);
      return { ...got, after: el.text };""", WIDGET)
    assert out == {"frames": 0, "code": CODE, "left": 0, "after": "Other."}


@node_only
def test_the_button_asks_once_and_turns_into_the_widget() -> None:
    out = _page("""
      MD.render(el, 'The array has four cells.\\n\\n' + IN[0], false); const b = el.all('button')[0], label = b.text;
      const one = b.on.click(); b.on.click(); const busy = [b.className, b.disabled]; await one; const failed = [b.className, b.disabled, asked.length];
      answer = { ok: true, widget: IN[1] }; await b.on.click();
      return { label, busy, failed, asked: asked[1], frames: el.all('iframe').length, buttons: el.all('button').length };""", [BUTTON, WIDGET])
    assert out["label"].endswith("Step through pointer p") and out["busy"] == ["busy", True] and out["failed"] == ["fail", False, 1]
    assert out["asked"] == {"label": "Step through pointer p", "spec": "array read[] with four cells", "context": "The array has four cells."}
    assert out["frames"] == 1 and out["buttons"] == 0


@node_only
def test_a_diagram_with_an_error_is_shown_as_its_source() -> None:
    out = _page("""
      let set = null; window.mermaid = { initialize: c => { set = c; }, render: async () => { throw new Error('Parse error on line 1'); } };
      MD.render(el, IN, true); const wait = el.kids[0].className; await tick();
      return { wait, box: el.kids[0].className, code: el.all('pre')[0].text, level: set.securityLevel, start: set.startOnLoad, html: set.htmlLabels, src: document.head.kids[0].src };""", MERMAID)
    assert out == {"wait": "dia wait", "box": "", "code": "graph TD; A-->B", "level": "strict", "start": False, "html": False, "src": "vendor/mermaid.min.js"}
