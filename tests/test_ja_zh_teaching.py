"""AMA-74: Japanese on the page, and Chinese lessons that can be understood. From the live session of 22 Dec 2026:

- voice ja / subtitle en: a follow-up answer came without a subtitle, so the page showed raw Japanese;
- a rate-limited routing model sent "derive this" to the small chat model instead of the teacher;
- "(shown alongside)" and stray spaces inside Chinese and Japanese text, one language's glyphs in the other's text.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core import language
from core.dialogue import teaching
from core.llm.base import LLMError
from core.llm.fake import FakeLLM
from core.screen_decider import CHAT, TEACH, FastDecider
from tests.test_core83final import MARKER
from tests.test_dialogue_core import Env
from tests.test_ui84fix3 import FAKE_DOM, JS, _between

pytestmark = pytest.mark.usefixtures("beats_on")   # Teaching Beats; Markdown, the default: test_markdown_teaching.py

node_only = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
CSS = (Path(__file__).resolve().parents[1] / "ui" / "app.css").read_text(encoding="utf-8")



def _t(codes: str) -> str:
    return "".join(chr(int(c, 16)) for c in codes.split())


JA1 = _t("96fb 8eca 306b 4e57 3063 3066 3044 308b 3088 306d 3002")            # you are on a train.
JA2 = _t("6642 523b 306f 540c 3058 3060 3068 8003 3048 308b 306e 3002")       # the time is taken to be the same.
ZH1 = _t("56e0 5b50 5c31 80fd 81ea 7136 6c42 51fa 6765 3002")                 # the factor follows naturally.
ZH2 = _t("73b0 5728 786e 5b9a 56e0 5b50 3002")                                # now fix the factor.
DERIVE = _t("5e2e 6211 63a8 5bfc 4e00 4e0b 6d1b 4f26 5179 53d8 6362 3002")    # derive the Lorentz transformation for me.
SO, HOLDS = _t("6240 4ee5"), _t("6210 7acb 3002")                             # so <formula> holds.
SEE_ZH = _t("ff08 89c1 65c1 8fb9 7684 516c 5f0f ff09")                        # (see the formula alongside)
KANJI_ONLY = _t("5b9f 9a13 958b 59cb 3002")                                   # the experiment starts.
GAMMA = "\\gamma=\\frac{1}{\\sqrt{1-v^2/c^2}}"


@pytest.fixture
def langs() -> Any:
    yield language.reset_for_tests
    language.reset_for_tests()


# --- a reply always has its subtitle -----------------------------------------------------------------------------------

def test_the_answer_about_a_step_asks_for_a_subtitle_when_there_are_two_languages() -> None:
    assert "SUBTITLE and SPOKEN only, in that order" in teaching.step_rule("English")
    one = teaching.step_rule()
    assert "SPOKEN only" in one and "SUBTITLE" not in one


@pytest.mark.parametrize("sub", [None, "Simplified Chinese (Mandarin)"])
def test_the_rules_leave_no_placeholder_behind(sub: str | None) -> None:
    text = teaching.rules("Japanese", sub) + teaching.step_rule(sub)
    assert not any(w in text for w in ("SHOWN", "CLARITY", "LINES", "VOICE", "INTRO", "TEXT_"))
    assert ("not a translation of SUBTITLE" in text) is bool(sub) and "did not" not in text
    assert "they do not understand" in text


def test_the_text_to_read_is_written_before_the_text_to_say() -> None:
    """Live: the Japanese speech came first and its wording without symbols went into the Chinese subtitle."""
    two = teaching.rules("Japanese", "Simplified Chinese (Mandarin)")
    assert two.index("\nSUBTITLE: ") < two.index("\nSPOKEN: ") < two.index("\nTEX: ") < two.index("\nNOTE: ")
    assert "composed directly in Simplified Chinese" in two and "Only\n  SPOKEN has to do without LaTeX" in two
    one = teaching.rules("Japanese")
    assert "SUBTITLE" not in one and "SPOKEN is plain talk with no LaTeX" in one
    assert not any(w in two + one for w in ("university", "tutor"))


def test_a_subtitle_written_first_reaches_the_voice_and_the_page_in_its_place(tmp_path: Path, langs: Any) -> None:
    langs("ja", "zh")
    env, loop = _loop(tmp_path, f"BEAT\nSUBTITLE: {ZH1}\nSPOKEN: {JA1}\nTEX: a=b\nBEAT\nSUBTITLE: {ZH2}\nSPOKEN: {JA2}\nTEX: b=c")
    loop.run_turn(DERIVE, meta={"teach": True})
    assert [p["text"] for n, p in env.events if n == "reply.delta"] == [f"{JA1} {MARKER} {ZH1}", f"{JA2} {MARKER} {ZH2}"]
    assert [b["spoken"] for b in [p for n, p in env.events if n == "formula"][-1]["beats"]] == [ZH1, ZH2]


def _loop(tmp_path: Path, answer: str) -> tuple[Env, Any]:
    env = Env(tmp_path)
    loop = env.loop(FakeLLM(default=answer), state_reader=dict, marker_source=lambda: MARKER)
    loop.teach_llm = FakeLLM(default=answer)
    loop.builder.marker = lambda: None if language.current().mono else MARKER
    return env, loop


@pytest.mark.parametrize("meta", [{"teach": True}, None], ids=["teach", "chat"])
def test_a_reply_without_a_subtitle_gets_one(tmp_path: Path, langs: Any, meta: Any) -> None:
    langs("ja", "en")
    asked: list[Any] = []
    language.set_translator(lambda t, to: (asked.append((t, to)), "You are on a train. The time is the same.")[1])
    env, loop = _loop(tmp_path, f"BEAT\nSPOKEN: {JA1}{JA2}" if meta else JA1 + JA2)
    res = loop.run_turn("I can't understand", meta=meta)
    assert res.reply == f"{JA1}{JA2} {MARKER} You are on a train. The time is the same."
    assert asked == [(JA1 + JA2, "en")] and env.names().count("reply.delta") == 1      # one unit: words and subtitle


def test_a_beat_without_a_subtitle_gets_one_before_it_is_shown(tmp_path: Path, langs: Any) -> None:
    langs("ja", "zh")
    language.set_translator(lambda _t, _to: ZH1)
    env, loop = _loop(tmp_path, f"BEAT\nSPOKEN: {JA1}\nSUBTITLE: {ZH2}\nTEX: a=b\nBEAT\nSPOKEN: {JA2}\nTEX: b=c")
    loop.run_turn(DERIVE, meta={"teach": True})
    beats = [p for n, p in env.events if n == "formula"][-1]["beats"]
    assert [b["spoken"] for b in beats] == [ZH2, ZH1]


def test_no_translation_when_none_is_needed_or_it_fails(langs: Any) -> None:
    def never(_t: str, _to: str) -> str:
        raise AssertionError("asked")

    assert language.missing_subtitle(JA1, langs("ja", "ja"), never) == ""
    prefs = langs("ja", "en")
    assert language.missing_subtitle("Already English.", prefs, never) == ""
    assert language.missing_subtitle(JA1, prefs, never) == ""                     # a failing translator: as written
    assert language.missing_subtitle(JA1, prefs, lambda _t, _to: JA2) == ""       # an answer in the wrong language


def test_pieces_are_joined_the_way_the_language_writes_them() -> None:
    assert language.join_text([JA1, JA2]) == JA1 + JA2 and language.join_text(["One.", "Two."]) == "One. Two."
    a, b = f"{JA1} {MARKER} {ZH1}", f"{JA2} {MARKER} {ZH2}"
    assert language.join_text([a, b], MARKER) == f"{a}\n{b}"


# --- routing -------------------------------------------------------------------------------------------------------------

class Limited:
    def complete(self, *_a: Any, **_k: Any) -> Any:
        raise LLMError("429")


def test_a_refused_routing_call_asks_the_second_model_once() -> None:
    dec, second = FastDecider(Limited()), FakeLLM(default="E")
    assert dec.decide(DERIVE).route == CHAT                      # the live failure: the keyword route cannot tell
    dec.backup = second
    d = dec.decide(DERIVE)
    assert (d.route, d.source, len(second.calls)) == (TEACH, "model", 1)
    dec.backup = Limited()
    assert (dec.decide(DERIVE).route, dec.last.source) == (CHAT, "fallback")


# --- the page --------------------------------------------------------------------------------------------------------------

def _draw(cases: list[dict[str, Any]]) -> list[list[str]]:
    code = (FAKE_DOM + _between(JS, "  // UI84FIX1: loose subtitle-marker regexes", "  function applyTheme(")
            + "let marker = " + json.dumps(MARKER) + ";\n" + _between(JS, "  function splitSub(raw, partial)", "  function addReply(")
            + "const CORE_VOICE = false; buildMarker(marker);\nconst cases = " + json.dumps(cases) + ";\n"
            + "process.stdout.write(JSON.stringify(cases.map(c => { langs = { voice: 'ja', subtitle: c.sub, mono: c.sub === 'ja' };"
            + " const el = new N(); el.appendChild(new N()); el._settled = true;"
            + " el._drawn = c.drawn ? new Set(c.drawn.map(texKey)) : null; setReplyText(el, c.raw, false);"
            + " return [el.textContent, el.firstChild.lang]; })));\n")  # fmt: skip
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@node_only
def test_chinese_and_japanese_text_is_drawn_clean() -> None:
    [alone, mid, ja, kanji, en] = _draw([
        {"sub": "zh", "raw": f"{JA1} {MARKER} {ZH2} \\({GAMMA}\\)\n{JA2} {MARKER} {ZH1} \\({GAMMA}\\)", "drawn": [GAMMA]},
        {"sub": "zh", "raw": f"{JA1} {MARKER} {SO}\\({GAMMA}\\){HOLDS}", "drawn": [GAMMA]},
        {"sub": "ja", "raw": f"{JA1} {JA2}"},
        {"sub": "ja", "raw": KANJI_ONLY},
        {"sub": "en", "raw": f"{JA1} {MARKER} You are on a train. It moves."},
    ])  # fmt: skip
    assert alone == [ZH2 + ZH1, "zh-Hans"]                          # no English words, no gap, no Japanese
    assert mid[0] == SO + SEE_ZH + HOLDS
    assert ja == [JA1 + JA2, "ja"] and kanji[1] == "ja"
    assert en == ["You are on a train. It moves.", "en"]


def test_each_language_has_its_own_font() -> None:
    assert '[lang="ja"]{font-family:"CJK ja",var(--face)' in CSS and '[lang="zh-Hans"]{font-family:"CJK zh",var(--face)' in CSS
    assert 'local("HiraginoSans-W3")' in CSS and 'font-family:"CJK zh";src:url(fonts/noto-sans-sc-subset.woff2)' in CSS       # AMA-130: bundled
