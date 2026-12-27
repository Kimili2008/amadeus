"""The teaching prompt follows the selected voice and display languages: every pair of en / zh / ja, in the chat and in
Screenshot-to-Ask. The text to read (display language) is asked for before the text to say. No network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core import language
from core.dialogue import teaching
from core.dialogue.context import DialogueContextBuilder
from core.language import NAMES
from tests.test_lang import persona
from tests.test_select_ask import box, png  # noqa: F401 - box is a fixture

pytestmark = pytest.mark.usefixtures("beats_on")   # Teaching Beats; Markdown, the default: test_markdown_teaching.py

CODES = ("en", "zh", "ja")
BILINGUAL = [(v, s) for v in CODES for s in CODES if v != s]
EVERY = [*BILINGUAL, *((c, c) for c in CODES)]
PLACEHOLDERS = ("SHOWN", "VOICE", "INTRO", "TEXT_", "LINES", "LANGUAGE")


@pytest.fixture(autouse=True)
def _default_languages() -> Any:
    yield
    language.reset_for_tests()


def check(text: str, voice: str, shown: str) -> None:
    """`text` asks for exactly this pair and names no third language."""
    lines = text.splitlines()
    fields = [x.split(":")[0] for x in lines if x.startswith(("SUBTITLE:", "SPOKEN:", "TEX:", "NOTE:"))]
    spoken = next(x for x in lines if x.startswith("SPOKEN:"))
    assert f"in {NAMES[voice]}," in spoken
    assert f"The user reads {NAMES[shown]} and must follow it" in text
    assert f"NOTE is one sentence of 6 to 18 words in {NAMES[shown]}," in text
    if voice == shown:
        assert fields == ["SPOKEN", "TEX", "NOTE"] and "SUBTITLE" not in text
    else:
        assert fields == ["SUBTITLE", "SPOKEN", "TEX", "NOTE"]
        subtitle = next(x for x in lines if x.startswith("SUBTITLE:"))
        assert f"in {NAMES[shown]}," in subtitle and NAMES[voice] not in subtitle and NAMES[shown] not in spoken
        assert f"SUBTITLE is composed directly in {NAMES[shown]}, the way a lecturer who teaches the subject in {NAMES[shown]}" in text
        assert f"aloud in natural, fluent {NAMES[voice]} with" in text
    for other in set(CODES) - {voice, shown}:
        # "as an English one says" introduces the sample terms, whatever the languages are
        assert NAMES[other] not in text.replace("as an English one says", "")
    assert not any(w in text for w in PLACEHOLDERS)


@pytest.mark.parametrize("voice,shown", EVERY)
def test_the_rules_name_the_pair(voice: str, shown: str) -> None:
    sub = NAMES[shown] if voice != shown else None
    check(teaching.rules(NAMES[voice], sub), voice, shown)
    step = teaching.step_rule(sub)
    assert ("SUBTITLE and SPOKEN only, in that order" in step) is bool(sub)
    assert ("with SPOKEN only" in step) is not bool(sub) and not any(w in step for w in PLACEHOLDERS)


@pytest.mark.parametrize("voice,shown,said,read", [
    ("ja", "en", "Japanese", "English"),
    ("ja", "zh", "Japanese", "Simplified Chinese (Mandarin)"),
    ("en", "ja", "English", "Japanese"),
])
def test_the_two_lines_word_for_word(voice: str, shown: str, said: str, read: str) -> None:
    assert (f"\nBEAT\nSUBTITLE: one to three sentences in {read}, the explanation the user reads beside the equation.\n"
            f"SPOKEN: the same step in {said}, said aloud while the equation appears. Every beat has both lines.\n"
            "TEX: ") in teaching.rules(NAMES[voice], NAMES[shown])


@pytest.mark.parametrize("voice,shown", EVERY)
def test_a_lesson_follows_the_setting_not_the_persona_or_config(tmp_path: Path, voice: str, shown: str) -> None:
    """The persona says Japanese with an English subtitle, as the config does; the stored setting wins, also after a restart
    and after a change while running."""
    builder = DialogueContextBuilder(language.persona_source(lambda: persona()))
    path = tmp_path / "language.json"
    language.configure(path).set("zh", "zh")
    check(builder.teaching_head()[1].content, "zh", "zh")
    language.current().set(voice, shown)
    check(builder.teaching_head()[1].content, voice, shown)
    language.configure(path)
    check(builder.build_teaching("derive it")[1].content, voice, shown)


@pytest.mark.parametrize("aloud", [True, False], ids=["aloud", "shown only"])
@pytest.mark.parametrize("voice,shown", EVERY)
def test_a_screenshot_lesson_follows_the_setting(box: Any, tmp_path: Path, voice: str, shown: str, aloud: bool) -> None:  # noqa: F811
    b = box()
    b.svc.persona = lambda: persona()
    b.svc.streamer, b.svc._may_speak = object(), lambda: False
    language.reset_for_tests(voice, shown)
    code, _out = b.svc._answer({"image_path": str(png(tmp_path / "a.png")), "question": "why?"}, aloud=aloud)
    assert code == 200
    text = b.llm.calls[0].messages[1].content
    # nothing is said: one text, in the language of the page
    check(text[text.index("## Teaching reply"):], voice if aloud else shown, shown)
    assert f"Write the whole answer in {NAMES[shown]}." in text
