"""Teaching Beats: the format and its parser, the one-call teaching turn, routing, the step a follow-up is about, the voice's
beat index, and Screenshot-to-Ask lessons. No network."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import AmadeusConfig
from core.dialogue import teaching
from core.dialogue.service import DialogueService
from core.dialogue.teaching import parse
from core.llm.fake import FakeLLM
from core.screen_decider import Decision, FastDecider
from tests.test_dialogue_core import Env
from tests.test_select_ask import box, png  # noqa: F401 - box is a fixture

pytestmark = pytest.mark.usefixtures("beats_on")   # Teaching Beats; Markdown, the default: test_markdown_teaching.py

ROOT = Path(__file__).resolve().parents[1]
LESSON = """BEAT
SPOKEN: The transform weighs the derivative by a decaying exponential. Keep an eye on that weight.
TEX: \\int_0^\\infty e^{-st} f'(t)\\,dt
BEAT
SPOKEN: Now we move the derivative off f and onto the exponential. That is the whole trick.
TEX: = \\hl{[e^{-st} f(t)]_0^\\infty} + s\\int_0^\\infty e^{-st} f(t)\\,dt
NOTE: \\(\\mathrm{Re}(s) > a\\) kills the upper bound
BEAT
SPOKEN: Only the starting value survives. So differentiating becomes multiplying by s, less that value.
TEX: = sF(s) - f(0)
"""


# --- the parser ------------------------------------------------------------------------------------------------------

def test_a_lesson_is_parsed_and_the_note_is_optional() -> None:
    beats = parse(LESSON)
    assert [bool(b.note) for b in beats] == [False, True, False]
    assert beats[1].latex.startswith("= \\hl{[e^{-st}") and beats[2].latex == "= sF(s) - f(0)"
    assert beats[1].payload()["note"] == "\\(\\mathrm{Re}(s) > a\\) kills the upper bound" and "note" not in beats[0].payload()


@pytest.mark.parametrize("label", ["Start from the definition", "Apply integration by parts", "Simplify", "Rearrange both sides."])
def test_step_titles_are_never_kept_wherever_the_model_puts_them(label: str) -> None:
    text = (f"## {label}\nBEAT 1: {label}\n**{label}**\nTITLE: {label}\nSPOKEN: Step 1: The weight decays, so late times hardly count.\n"
            f"TEX: \\text{{{label}:}} a = b\nNOTE: {label}\n\n2. {label}\nBEAT\nSPOKEN: {label}\nThe rest is bookkeeping, and it is short.\n"
            "TEX: b = c\n")  # fmt: skip
    beats = parse(text)
    assert [(b.spoken, b.latex, b.note) for b in beats] == [
        ("The weight decays, so late times hardly count.", "a = b", ""), ("The rest is bookkeeping, and it is short.", "b = c", "")]


def test_the_parser_repairs_common_slips() -> None:
    [a, b] = parse("**SPOKEN:** One thing to see.\nLATEX: $$x = \\textcolor{red}{y} \\\\\n\n z = w$$\nNOTE: one thing to see\nSPOKEN: Two.\nTEX: \\[q\\]")
    assert a.latex == "\\begin{aligned}x = \\hl{y} \\\\\n z = w\\end{aligned}" and a.note == ""  # no new insight in it
    assert b.latex == "q" and teaching.plain_tex(a.latex).count("\\hl") == 0
    assert parse("Just a sentence.") == [] and parse("") == []


def test_two_languages_share_one_line() -> None:
    [a] = parse("SPOKEN: Bonjour a tous.\nSUBTITLE: Hello all.\nTEX: x", "||EN||")
    assert a.line("||EN||") == "Bonjour a tous. ||EN|| Hello all." and a.payload()["spoken"] == "Hello all."
    assert "SUBTITLE" in teaching.rules("French", "English") and "SUBTITLE" not in teaching.rules("English")


# --- the turn ----------------------------------------------------------------------------------------------------------

def _loop(tmp_path: Path, teacher: Any, chat: Any = None) -> tuple[Env, Any]:
    env = Env(tmp_path)
    loop = env.loop(chat or FakeLLM(default="[neutral] Chat answer."), state_reader=dict)
    loop.teach_llm = teacher
    return env, loop


def test_a_lesson_takes_one_call_and_streams_beat_by_beat(tmp_path: Path) -> None:
    chat, teacher = FakeLLM(default="no"), FakeLLM(default=LESSON)
    env, loop = _loop(tmp_path, teacher, chat)
    res = loop.run_turn("Derive it", meta={"teach": True})
    assert (res.status, res.model_calls, len(teacher.calls), len(chat.calls)) == ("done", 1, 1, 0)
    assert env.names() == ["formula", "reply.delta", "reply.delta", "reply.delta", "reply.done"]   # the page knows them first
    formula = env.events[0][1]
    assert len(formula["beats"]) == 3 and "\\hl" in formula["beats"][1]["latex"] and formula["turn_id"] == res.turn_id
    assert not any("\\hl" in s["tex"] for s in formula["steps"])                                     # a page without beats
    assert [p["beat"] for n, p in env.events if n == "reply.delta"] == [0, 1, 2]
    assert env.events[-1][1]["beats"] == 3 and "sF(s)" not in res.reply and "sF(s)" in env.window.turns[-1].reply


def test_a_short_answer_about_a_step_is_an_ordinary_reply(tmp_path: Path) -> None:
    teacher = FakeLLM(default="BEAT\nSPOKEN: The exponential wins there. So that end is zero.")
    env, loop = _loop(tmp_path, teacher)
    step = teaching.lesson_step({"beat_index": 1, "total": 3, "latex": "x_2", "spoken": "Now we move it.", "note": "n"})
    res = loop.run_turn("why does the upper bound vanish here?", meta={"teach": True, "lesson": step})
    assert res.reply == "The exponential wins there. So that end is zero." and "formula" not in env.names()
    prompt = "\n".join(m.content for m in teacher.calls[0].messages)
    assert '"step": 2' in prompt and '"equation": "x_2"' in prompt and "context.lesson_step" in prompt


def test_a_failed_teaching_model_falls_back_to_the_chat_model(tmp_path: Path) -> None:
    from core.llm.base import LLMError

    class Down:
        provider, model = "x", "down"

        def complete(self, *_a: Any, **_k: Any) -> Any:
            raise LLMError("402")

    env, loop = _loop(tmp_path, Down(), FakeLLM(default=LESSON))
    res = loop.run_turn("Derive it", meta={"teach": True})
    assert res.status == "done" and res.model_calls == 2 and "formula" in env.names()


def test_an_ordinary_turn_never_reaches_the_teaching_model(tmp_path: Path) -> None:
    teacher = FakeLLM(default=LESSON)
    env, loop = _loop(tmp_path, teacher)
    assert loop.run_turn("hello").reply == "Chat answer." and teacher.calls == []


# --- routing and the client ------------------------------------------------------------------------------------------------

def _service(route: str) -> tuple[DialogueService, list[Any]]:
    sent: list[Any] = []
    loop = SimpleNamespace(gate=SimpleNamespace(pending=None, record=lambda *a: None), current=None,
                           submit=lambda text, meta=None: (sent.append(meta), SimpleNamespace(id="t1"))[1])  # fmt: skip
    svc = DialogueService("core").attach(loop)
    svc.judge = SimpleNamespace(decide=lambda _t: Decision(route, "model"))
    return svc, sent


def test_the_decider_routes_and_the_step_goes_along() -> None:
    svc, sent = _service("teach")
    assert svc.turn({"text": "Walk me through entropy"})[0] == 200 and sent == [{"teach": True}]
    svc.turn({"text": "why?", "beat": {"beat_index": 1, "latex": "a = b"}})
    assert sent[-1] == {"teach": True, "lesson": {"step": 2, "equation": "a = b"}}
    svc, sent = _service("chat")
    svc.turn({"text": "hi there"})
    assert sent == [None]


@pytest.mark.parametrize("bad", [None, "x", {}, {"beat_index": True, "latex": "a"}, {"beat_index": -1, "latex": "a"},
                                 {"beat_index": 99, "latex": "a"}, {"beat_index": 0}])
def test_a_bad_step_is_ignored(bad: Any) -> None:
    assert teaching.lesson_step(bad) is None


def test_the_decider_sees_an_open_lesson_last() -> None:
    llm = FakeLLM(default="E")
    d = FastDecider(llm)
    d.context, d.lesson = (lambda: "open Notes"), (lambda: "Derive the transform")
    assert d.decide("why does this vanish?").teach
    assert llm.calls[0].messages[1].content == "Screen task: open Notes\nLesson: Derive the transform\nUser: why does this vanish?"


def test_teaching_client_and_its_fallbacks(tmp_path: Path) -> None:
    pytest.importorskip("openai")
    y = tmp_path / "llm.yaml"
    prov = "\n".join(f"  {n}:\n    api: openai\n    base_url: https://example.invalid/v1\n    key_env: {k}\n    model: m/{n}"
                     for n, k in (("openrouter", "OR_KEY"), ("openai", "OA_KEY")))
    y.write_text(f"active: openrouter\nproviders:\n{prov}\n")
    primary = object()

    def client(env: dict[str, str], **d: Any) -> Any:
        cfg = AmadeusConfig(base_dir=tmp_path, dialogue=d, llm={"config_file": str(y)})
        return teaching.teaching_client(cfg, env, primary, log=lambda _m: None)

    c = client({"OR_KEY": "x"})
    assert c.model == "openai/gpt-6.1-terra" and c.provider == "openrouter" and c.extra_body == {"reasoning": {"effort": "low"}}
    assert client({"OR_KEY": "x"}, teaching_model="some/model:free").model == "some/model:free"
    assert client({"OA_KEY": "x"}, teaching_model="openai:gpt-x").extra_body is None
    assert client({}) is primary and client({"OR_KEY": "x"}, teaching_model=None) is primary


# --- voice and Screenshot-to-Ask --------------------------------------------------------------------------------------------

def test_audio_carries_the_beat() -> None:
    from core import language
    from core.voice.stream import SpeechStreamer

    language.reset_for_tests("en", "en")
    try:
        out: list[Any] = []
        s = SpeechStreamer(SimpleNamespace(name="t", sample_rate=8000, stream=lambda _t: iter([b"\1\0" * 80])),
                           lambda n, p: out.append((n, p)), log=lambda _m: None)  # fmt: skip
        s.feed("reply.delta", {"turn_id": "a", "text": "One. Two.", "beat": 0})
        s.feed("reply.delta", {"turn_id": "a", "text": "Three.", "beat": 1})
        s.feed("reply.done", {"turn_id": "a", "status": "done"})
        s._worker.join(0.5)
        assert [p["beat"] for n, p in out if n == "voice.audio"] == [0, 0, 1]
    finally:
        language.reset_for_tests()


def test_a_screenshot_problem_becomes_a_lesson_from_the_teaching_model(box, tmp_path: Path) -> None:  # noqa: F811
    b = box()
    teacher = FakeLLM(default=LESSON + "TAGS: calculus")
    b.svc.teacher = lambda: teacher
    _, cap = b.post("trigger", {"image": str(png(tmp_path / "a.png"))})
    code, out = b.post("ask", {"image_path": cap["image_path"], "question": "Why?"})
    assert code == 200 and len(teacher.calls) == 1 and b.llm.calls == [] and out["tags"] == ["calculus"]
    [f] = b.of("formula")
    assert len(f["beats"]) == 3 and f["source"] == "screen" and f["turn_id"] == "screen-" + out["id"]
    assert "BEAT" not in out["answer"] and "$$= sF(s) - f(0)$$" in out["answer"]


def test_the_page_names_match() -> None:
    js, html = ((ROOT / "ui" / n).read_text(encoding="utf-8") for n in ("app.js", "index.html"))
    assert "inWords('Ask about step {n}...', deck.i + 1)" in js and 'data-step="1"' in html
    assert json.dumps("teaching_model").strip('"') in (ROOT / "config" / "amadeus.yaml").read_text(encoding="utf-8")
