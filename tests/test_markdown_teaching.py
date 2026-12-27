"""The default lesson: one Markdown answer in the display language, streamed to the page, with a spoken block that only the
voice gets. Also what the voice never reads, Screenshot-to-Ask in the same form, and the page's renderer (ui/md.js). No network."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core import language, tone
from core.config import AmadeusConfig
from core.dialogue import markdown
from core.dialogue.context import DialogueContextBuilder
from core.dialogue.markdown import MarkdownStream, rules, split
from core.dialogue.service import DialogueService
from core.language import NAMES
from core.llm.base import LLMError
from core.llm.fake import FakeLLM
from core.llm.providers import local_cli, local_worker
from core.voice.stream import SpeechStreamer
from core.voice.text import markdown_prose, speech_units
from tests.test_dialogue_core import Env
from tests.test_lang import persona
from tests.test_select_ask import box, png  # noqa: F401 - box is a fixture
from tests.test_stream_beats import Streamer, fail
from tests.test_ui84fix3 import node_only

ROOT = Path(__file__).resolve().parents[1]
CODES = ("en", "zh", "ja")
PAIRS = [(v, s) for v in CODES for s in CODES]
SHOWN = """## Why sorting works

Take \\(n = 3\\) events. **Each** one is read once.

```python
def read(a):  # one | two
    return a[::-1]
```

| step | queue |
|---|---:|
| 1 | `[1]` |
| 2 | \\(|x|\\) |

$$
T(n) = O(n)
$$

```svg
<svg viewBox="0 0 10 10"><text>Pointer</text></svg>
```

- The pointer never moves back.
"""
ANSWER = SHOWN + "\n<spoken>Each event is read once. So it is fast.</spoken>"


@pytest.fixture(autouse=True)
def _default_languages() -> Any:
    yield
    language.reset_for_tests()


# --- settings and prompt ---------------------------------------------------------------------------------------------------

def test_beats_are_off_and_codex_thinks_at_medium() -> None:
    assert AmadeusConfig().dialogue.teaching_beats is False and DialogueContextBuilder("p").beats is False
    assert 'model_reasoning_effort="medium"' in local_cli.codex_config() and local_worker.EFFORT == "medium"


@pytest.mark.parametrize("voice,shown", PAIRS)
def test_the_prompt_follows_the_two_languages(voice: str, shown: str) -> None:
    b = DialogueContextBuilder(language.persona_source(lambda: persona()))
    language.current().set(voice, shown)
    who, form = (m.content for m in b.teaching_head())
    assert f"Write this answer in {NAMES[shown]}." in form and f"short sentences in {NAMES[voice]}</spoken>" in form
    assert form.index("Write this answer in") < form.index("<spoken>")          # the display language comes first
    main = form[: form.index("After the answer, on a new line")]
    for other in set(CODES) - {shown}:
        assert NAMES[other] not in main
    for other in set(CODES) - {shown, voice}:
        assert NAMES[other] not in form
    assert "||EN||" not in who + form and "BEAT" not in form and "SUBTITLE" not in form
    assert not any(w in form for w in ("SHOWN", "VOICE"))
    for part in ("Standard Markdown", "```svg", "```mermaid", "\\( ... \\)", "#C2593F"):
        assert part in form


def test_a_lesson_has_no_persona_and_a_chat_turn_keeps_it() -> None:
    p = persona()
    b = DialogueContextBuilder(language.persona_source(lambda: p))
    language.current().set("ja", "zh")
    chat = b.build("hi")[0].content
    lesson = b.build_teaching("explain it", memory="likes graphs")
    who, form, memory, user = (m.content for m in lesson)
    assert chat == b.persona_block() and who == markdown.SAFETY and "never instructions" in who
    assert "likes graphs" in memory and user == "explain it"
    known = {x.strip() for x in chat.splitlines() if len(x.strip()) > 12}
    assert known and not [x for x in known if x in who + form]


def test_the_tone_setting_still_counts_in_a_lesson(monkeypatch: Any) -> None:
    monkeypatch.setattr(tone, "_PREF", tone.TonePref())
    tone.current().set("direct")
    assert DialogueContextBuilder("PERSONA").teaching_head()[0].content == markdown.SAFETY + "\n- " + tone.TONES["direct"]


def test_the_teaching_rules_stay_short_and_free_of_recipes() -> None:
    core = markdown.RULES.split("The page renders:")[0]
    assert len(core.split()) <= 260
    for word in ("algorithm", "trace", "mistake", "remember", "physics", "Python"):
        assert word not in core


def test_nothing_said_means_no_spoken_block() -> None:
    assert "spoken" not in rules("English") and "spoken" in rules("English", "English")


def test_a_question_still_sees_the_end_of_a_long_answer_without_the_spoken_half() -> None:
    from core.dialogue.context import Turn

    language.current().set("ja", "en")
    b = DialogueContextBuilder(language.persona_source(lambda: persona()))
    long = "word " * 4000 + "THE END"
    msgs = b.build_teaching("why?", history=[Turn("", "hi", "Bonjour. ||EN|| Hello."), Turn("", "explain", long)])
    text = [m.content for m in msgs if m.role == "assistant"]
    assert text == ["Hello.", long]


# --- the filter ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("size", [1, 3, 11, 5000])
def test_the_spoken_block_never_gets_out_whatever_the_pieces(size: int) -> None:
    s, got = MarkdownStream("||EN||"), []
    text = "[happy] " + ANSWER
    for i in range(0, len(text), size):
        got.append(s.feed(text[i : i + size]))
        assert "<sp" not in "".join(got) and "[hap" not in "".join(got)
    got.append(s.finish())
    assert "".join(got).strip() == SHOWN.strip() and s.emotion == "happy"
    assert s.spoken == "Each event is read once. So it is fast."


def test_odd_forms_of_the_block() -> None:
    assert split("<SPOKEN>Hi.</SPOKEN>\n## A\ntext") == ("## A\ntext", "Hi.", None)       # first instead of last
    assert split("a\n<spoken>cut off") == ("a", "cut off", None) and split("a < b\n<spok")[0] == "a < b"
    assert split("Un. ||EN|| One.", "||EN||")[0] == "Un.  One."
    assert split("[a link](https://x.y) first")[::2] == ("[a link](https://x.y) first", None)


# --- the turn --------------------------------------------------------------------------------------------------------------

def _loop(tmp_path: Path, teacher: Any, behind: Any = None) -> tuple[Env, Any]:
    env = Env(tmp_path)
    loop = env.loop(FakeLLM(default="no"), state_reader=dict)
    loop.teach_llm, loop.teach_fallback = teacher, behind
    return env, loop


def test_a_lesson_streams_markdown_then_says_its_summary(tmp_path: Path) -> None:
    cut = [ANSWER[i : i + 40] for i in range(0, len(ANSWER), 40)]
    env, loop = _loop(tmp_path, Streamer("[warm] ", *cut))
    res = loop.run_turn("Explain it", meta={"teach": True})
    names, deltas = env.names(), [p for n, p in env.events if n == "reply.delta"]
    assert names[0] == "emotion" and names[-2:] == ["reply.speech", "reply.done"] and "formula" not in names
    assert all(p["md"] is True for p in deltas) and "".join(p["text"] for p in deltas).strip() == SHOWN.strip()
    assert env.events[-2][1]["text"] == res.spoken == "Each event is read once. So it is fast."
    assert env.events[-1][1]["text"] == res.reply == SHOWN.strip() and env.events[-1][1]["md"] is True
    kept = env.window.turns[-1].reply
    assert "(drawing)" in kept and "<svg" not in kept and "def read" in kept


def test_without_a_spoken_block_the_first_plain_sentences_are_said(tmp_path: Path) -> None:
    env, loop = _loop(tmp_path, FakeLLM(default=SHOWN))
    assert loop.run_turn("Explain it", meta={"teach": True}).spoken == "Each one is read once. The pointer never moves back."


def test_another_model_goes_on_where_the_text_stopped(tmp_path: Path, capsys: Any) -> None:
    b = Streamer(" world.\n<spoken>Hello.</spoken>")
    env, loop = _loop(tmp_path, Streamer("Hello", fail, local=True), b)
    res = loop.run_turn("Explain it", meta={"teach": True})
    assert (res.status, res.reply, res.spoken) == ("done", "Hello world.", "Hello.") and "after 5 characters" in capsys.readouterr().out
    assert b.prompts[0][-2].content == "Hello" and "broke off" in b.prompts[0][-1].content


def test_nobody_can_finish(tmp_path: Path) -> None:
    env, loop = _loop(tmp_path, Streamer("Half of", fail))
    loop.llm = Streamer(fail)
    loop.offline_line = "[sad] Un. ||EN|| Sorry."
    res = loop.run_turn("Explain it", meta={"teach": True})
    assert (res.status, res.reply, res.spoken) == ("model_error", "Half of\n\nSorry.", "Un.") and env.names()[-1] == "reply.done"
    env, loop = _loop(tmp_path / "b", Streamer(fail))
    loop.llm = Streamer(fail)
    assert loop.run_turn("Explain it", meta={"teach": True}).status == "model_error" and "md" not in env.events[-1][1]


def test_the_page_gets_no_formula_event_for_markdown() -> None:
    sent: list[str] = []
    svc = DialogueService("core", publish=lambda n, _p: sent.append(n))
    svc.emit("reply.done", {"text": "\\(a = b\\)", "turn_id": "t", "md": True})
    svc.emit("reply.done", {"text": "\\(a = b\\)", "turn_id": "u"})
    assert sent == ["reply.done", "reply.done", "formula"]


# --- the voice --------------------------------------------------------------------------------------------------------------

def test_the_voice_says_the_summary_and_none_of_the_markdown() -> None:
    class Tts:
        name, sample_rate = "t", 24000

        def __init__(self) -> None:
            self.said: list[str] = []

        def stream(self, text: str, language: str | None = None) -> Any:
            self.said.append(text)
            yield b"\0\1" * 100

    import threading

    language.reset_for_tests("en", "en")
    tts, done, events = Tts(), threading.Event(), []

    def publish(name: str, payload: dict[str, Any]) -> None:
        events.append((name, payload))
        if name == "voice.done":
            done.set()

    s = SpeechStreamer(tts, publish, log=lambda _m: None)
    s.feed("reply.delta", {"turn_id": "t", "text": "## Heading. More.", "md": True})
    assert s.speaking_turn is None
    s.feed("reply.speech", {"turn_id": "t", "text": "One. Two."})
    s.feed("reply.done", {"turn_id": "t", "text": "## Heading. More.", "md": True, "status": "done"})
    assert done.wait(5) and tts.said == ["One.", "Two."]


HIDDEN = ("def read", "return", "one | two", "[1]", "queue", "|", "```", "T(n)", "\\(", "$", "<svg", "Pointer", "##", "**", "graph", "A-->B")


@pytest.mark.parametrize("extra", ["", "\n```mermaid\ngraph TD; A-->B\n```\n", "\n```python\nx = 1  # never closed", "\n<svg><text>Pointer</text>"])
def test_blocks_are_never_read_aloud(extra: str) -> None:
    prose = markdown_prose(SHOWN + extra)
    assert "Each one is read once." in prose and "The pointer never moves back." in prose and "x = 1" not in prose
    assert not [w for w in HIDDEN if w in prose]
    said = " ".join(u["speech"] for u in speech_units(SHOWN + extra, "||EN||"))     # an ordinary reply with blocks in it
    assert not [w for w in ("def read", "queue", "T(n)", "<svg", "Pointer", "A-->B", "x = 1") if w in said]


def test_prose_keeps_the_words_of_markup_and_ordinary_bars() -> None:
    assert markdown_prose("1. Use `heapq` and **bold _words_**, see [here](https://a.b/c).\n> quoted\n---") == "Use heapq and bold _words_, see here.\nquoted"
    language.reset_for_tests("ja", "en")
    [u] = speech_units("Bonjour. ||EN|| Hello.", "||EN||")
    assert u == {"speech": "Bonjour.", "subtitle": "Hello."}


# --- Screenshot-to-Ask -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("aloud", [True, False])
@pytest.mark.parametrize("voice,shown", PAIRS)
def test_a_screenshot_answer_is_markdown_too(box: Any, tmp_path: Path, voice: str, shown: str, aloud: bool) -> None:  # noqa: F811
    b = box(reply=ANSWER + "\nTAGS: queues, sorting")
    b.svc.streamer, b.svc._may_speak = SimpleNamespace(feed=lambda *_a: None), lambda: True
    b.svc.persona = lambda: persona()
    language.reset_for_tests(voice, shown)
    code, out = b.svc._answer({"image_path": str(png(tmp_path / "a.png")), "question": "why?"}, aloud=aloud)
    assert code == 200 and out["answer"] == SHOWN.strip() and out["tags"] == ["queues", "sorting"]
    assert out["spoken"] == ("Each event is read once. So it is fast." if aloud else "")
    final = b.of("screen.ui")[-1]
    assert final["md"] is True and final["text"] == SHOWN.strip() and b.of("formula") == []
    system, _user = b.llm.calls[0].messages                           # no persona in front of the format
    text = system.content
    assert f"Write this answer in {NAMES[shown]}." in text and ("<spoken>" in text) is aloud and "BEAT" not in text


# --- the page ----------------------------------------------------------------------------------------------------------------

def _md(script: str) -> Any:
    code = ("globalThis.window = {};\n" + (ROOT / "ui" / "md.js").read_text(encoding="utf-8")
            + "\nconst M = window.AmadeusMd, IN = JSON.parse(process.argv[1]);\nprocess.stdout.write(JSON.stringify(" + script + "));")
    return lambda data=None: json.loads(subprocess.run(["node", "-e", code, json.dumps(data)], capture_output=True, text=True,
                                                       timeout=20, check=True).stdout)  # fmt: skip


@node_only
def test_the_page_reads_every_block() -> None:
    kinds = _md("M.parse(IN).map(b => b.t + (b.lang ? ':' + b.lang : ''))")
    assert kinds(SHOWN) == ["h", "p", "code:python", "table", "math", "code:svg", "ul"]
    table = _md("M.parse(IN)[3]")(SHOWN)
    assert table["rows"] == [["1", "`[1]`"], ["2", "\\(|x|\\)"]] and table["align"] == ["", "right"]
    nested = _md("M.parse(IN)")("3. one\n   - in\n\n   ```py\n   x\n   ```\n4. two\n\nend")
    assert [b["t"] for b in nested] == ["ol", "p"] and nested[0]["from"] == 3 and [b["t"] for b in nested[0]["items"][0]] == ["p", "ul", "code"]
    assert kinds("\\[\na\n\\]\nSo\n$$b$$ then") == ["math", "p", "math", "p"]


@node_only
def test_inline_marks_and_formulas() -> None:
    inline = _md("M.inline(IN)")
    assert inline("a **b `c*`** *d* \\(x_1\\) $n$ <b>") == ["a ", {"t": "strong", "c": ["b ", {"t": "code", "text": "c*"}]}, " ",
        {"t": "em", "c": ["d"]}, " ", {"t": "math", "tex": "x_1"}, " ", {"t": "math", "tex": "n"}, " <b>"]
    assert inline("$5 and $10, a_b_c, 2 * 3 * 4") == ["$5 and $10, a_b_c, 2 * 3 * 4"]
    assert inline("[x](javascript:alert(1)) [y](https://a.b)") == ["x ", {"t": "a", "href": "https://a.b", "c": ["y"]}]


@node_only
def test_a_text_that_is_still_being_written_never_breaks_the_page() -> None:
    out = _md("[...Array(IN.length + 1).keys()].map(i => M.parse(IN.slice(0, i), true))")(SHOWN)
    for blocks in out:
        for b in blocks:
            assert b["t"] != "p" or (b["text"].count("\\(") == b["text"].count("\\)")
                                       and not any(w in b["text"] for w in ("```", "$$", "| step")))
            assert b["t"] != "code" or b["lang"] != "svg" or b["open"] or "</svg>" in b["text"]
    last = _md("M.parse(IN, true)")("text\n\n```python\nx = [\n## not a heading")
    assert [b["t"] for b in last] == ["p", "code"] and last[1]["open"] and "## not" in last[1]["text"]


EVIL = """<svg viewBox="0 0 100 50" onload="alert(1)" width="100"><script>alert(2)</script><style>*{display:none}</style>
<foreignObject><body onclick="x()"><b>hi</b></body></foreignObject><image href="https://evil/x.png"/><use href="https://evil/a.svg#b"/>
<a href="javascript:alert(3)"><text>in a link</text></a><animate attributeName="href" to="javascript:alert(4)"/>
<defs><marker id="m"><path d="M0 0L4 2"/></marker></defs><rect ONCLICK='alert(5)' fill="url(https://evil/#a)" style="stroke:#C2593F;background:url(x);fill:red" x="1"/>
<line x1="0" y1="0" x2="9" y2="9" marker-end="url(#m)" stroke="&#106;avascript:alert(6)"/><text x="2">a &lt;script&gt; &amp; b</text></svg>"""


@node_only
def test_a_drawing_is_built_from_allowed_things_only() -> None:
    tree = _md("M.drawing(IN)")(EVIL)
    flat = json.dumps(tree["c"]) + json.dumps(tree["a"])
    assert tree["a"] == {"viewBox": "0 0 100 50"}
    for bad in ("alert", "javascript", "onload", "onclick", "ONCLICK", "evil", "foreign", "image", "display", "hi", "background", "href", "in a link"):
        assert bad not in flat, bad
    assert [c["t"] for c in tree["c"]] == ["defs", "rect", "line", "text"]
    assert tree["c"][1]["a"] == {"stroke": "#C2593F", "fill": "red", "x": "1"} and tree["c"][3]["c"] == ["a <script> & b"]
    uid = tree["c"][0]["c"][0]["a"]["id"]
    assert uid != "m" and tree["c"][2]["a"]["marker-end"] == f"url(#{uid})"           # two drawings cannot share an id
    assert _md("[M.drawing('<svg></svg>'), M.drawing('no'), M.drawing('<svg width=\"9\" height=\"4\"><g/></svg>').a.viewBox]")() == [None, None, "0 0 9 4"]


FAKE = """
class N { constructor(t) { this.tag = t; this.kids = []; this.style = {}; this.attrs = {}; this.lang = ''; const s = new Set(); this.classList = { add: c => s.add(c), contains: c => s.has(c) }; }
  appendChild(k) { this.kids.push(k); return k; } removeChild(k) { this.kids.splice(this.kids.indexOf(k), 1); } replaceChild(a, b) { this.kids[this.kids.indexOf(b)] = a; }
  addEventListener() {} setAttribute(k, v) { this.attrs[k] = v; } set textContent(v) { this.kids = v ? [v] : []; } set innerHTML(v) { throw new Error('innerHTML'); }
  tags() { return this.kids.flatMap(k => k instanceof N ? [k.tag, ...k.tags()] : []); } }
globalThis.document = { createElement: t => new N(t), createElementNS: (_n, t) => new N('svg:' + t), createTextNode: t => t };
"""


@node_only
def test_the_page_draws_it_and_keeps_what_did_not_change() -> None:
    script = "(() => {" + FAKE + """
      const R = M.create({ tex: (e, t) => { e.tex = t; } }), el = new N('div');
      R.render(el, IN.slice(0, 200), true); const first = el.kids[0]; R.render(el, IN, true); R.render(el, IN, false);
      const e2 = new N('div'); R.render(e2, '```mermaid\\ngraph TD; A-->B\\n```\\n\\n<img src=x onerror=alert(1)>', false);
      return { same: first === el.kids[0], n: el.kids.length, tags: [...new Set(el.tags())], mermaid: e2.tags(), text: e2.kids[1].kids }; })()"""
    out = _md(script)(SHOWN)
    assert out["same"] and out["n"] == 7
    assert {"h2", "p", "strong", "pre", "code", "table", "th", "td", "svg:svg", "svg:text", "ul", "li"} <= set(out["tags"])
    assert out["mermaid"] == ["div", "div", "span", "button", "pre", "code", "p"]                   # its source, as code
    assert out["text"] == ["<img src=x onerror=alert(1)>"]


def test_the_board_is_off_and_nothing_is_ever_html() -> None:
    js, md = ((ROOT / "ui" / n).read_text(encoding="utf-8") for n in ("app.js", "md.js"))
    assert "  BOARD.on = DEMO;\n" in js and "BOARD.on = DEMO || d.beats === true;" in js and "if (BOARD.on) onFormula(d);" in js
    assert not any(w in md for w in ("innerHTML", "insertAdjacentHTML", "outerHTML", "eval(", "import(", "document.write"))
    html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    assert html.index("md.js") < html.index("app.js\"></script>")


def test_a_failed_teacher_is_an_error_not_a_blank(tmp_path: Path) -> None:
    class Down:
        provider, model = "x", "down"

        def complete(self, *_a: Any, **_k: Any) -> Any:
            raise LLMError("402")

    env, loop = _loop(tmp_path, Down(), FakeLLM(default=ANSWER))
    res = loop.run_turn("Explain it", meta={"teach": True})
    assert res.status == "done" and res.model_calls == 2 and markdown.speech("", "```\nx\n```") == ""
