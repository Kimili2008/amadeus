"""Derivations without gaps. From the live session of 22 Dec 2026: Galilei to Lorentz in four beats, each with several
inferences in it. The prompt asked for 3 to 5 beats, the parser and the page kept 8, and the time and token limits were made
for short lessons."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from core import select_ask
from core.config import AmadeusConfig
from core.dialogue import loop as loop_module
from core.dialogue import teaching
from core.dialogue.context import DialogueContextBuilder, Turn, estimate_tokens
from core.llm.fake import FakeLLM
from tests.test_stream_beats import Streamer
from tests.test_stream_beats import _loop as stream_loop
from tests.test_ui84fix3 import JS, _between

pytestmark = pytest.mark.usefixtures("beats_on")   # Teaching Beats; Markdown, the default: test_markdown_teaching.py

node_only = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
LONG = "".join(f"BEAT\nSPOKEN: This is inference number {i} of the long chain.\nTEX: x_{{{i}}} = x_{{{i - 1}}} + 1\n" for i in range(1, 15))


# --- the prompt ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sub", [None, "Simplified Chinese (Mandarin)"])
@pytest.mark.parametrize("intro", [teaching.INTRO_CHAT, select_ask.BEATS_INTRO])
def test_the_length_follows_the_argument_and_every_link_is_asked_for(sub: str | None, intro: str) -> None:
    text = " ".join(teaching.rules("Japanese", sub, intro=intro).split())
    assert "as many beats as the argument has inferences" in text and "Write 3 to 5 beats" not in text
    for rule in ("One inference per beat", "begins from something already on the board", "which principle or assumption is used",
                 "the equation with the substitution made", "stand on the board separately", "the missing link gets its own beat",
                 "Never write step titles"):
        assert rule in text, rule
    assert "only what is new in this beat" not in text            # it kept the line a step starts from off the board


@pytest.mark.parametrize("sub", [None, "English"])
def test_asking_for_the_derivation_again_is_not_a_question_about_one_step(sub: str | None) -> None:
    """Live: "Derive this more clearly" with a step on the board got one dense paragraph about that step."""
    rule = " ".join(teaching.step_rule(sub).split())
    assert "write a single beat" in rule and "write the whole lesson anew in beats, each with its working in TEX" in rule
    assert "more clearly is about the whole lesson" in teaching.LESSON_NOTE


def test_the_limits_leave_room_for_what_the_prompt_allows() -> None:
    most = max(int(n) for n in re.findall(r"\d+", teaching.LENGTH))
    assert teaching.MAX_BEATS >= most and f"const MAX_BEATS = {teaching.MAX_BEATS};" in JS and "beats.slice(0, MAX_BEATS)" in JS
    d = AmadeusConfig().dialogue
    assert d.teaching_max_tokens >= 6000 and min(d.teaching_timeout_s, d.teaching_cli_timeout_s) >= 90
    assert loop_module.TEACH_SILENCE_S < d.teaching_cli_timeout_s


# --- the turn --------------------------------------------------------------------------------------------------------------

def test_a_long_derivation_arrives_whole_and_can_be_asked_about(tmp_path: Path) -> None:
    env, loop = stream_loop(tmp_path, Streamer(*(LONG[i : i + 50] for i in range(0, len(LONG), 50))))
    loop.run_turn("Derive it", meta={"teach": True})
    assert [p["beat"] for n, p in env.events if n == "reply.delta"] == list(range(14))
    shown = [p for n, p in env.events if n == "formula"][-1]["beats"]
    assert shown[-1]["latex"] == "x_{14} = x_{13} + 1"             # the result is not cut off
    step = teaching.lesson_step({"beat_index": 13, "total": 14, "latex": "x"})
    assert step is not None and (step["step"], step["of"]) == (14, 14)


def test_a_silent_teacher_is_given_up_long_before_the_limit_of_a_lesson(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loop_module, "TEACH_SILENCE_S", 0.3)
    slow = [x for i in range(0, len(LONG), 200) for x in (LONG[i : i + 200], lambda _c: time.sleep(0.1))]
    env, loop = stream_loop(tmp_path, Streamer(*slow))             # longer than the silence limit, but never silent
    assert loop.run_turn("Derive it", meta={"teach": True}).model_calls == 1
    env, loop = stream_loop(tmp_path / "b", Streamer(lambda _c: time.sleep(1.5), LONG), Streamer(LONG))
    t0 = time.monotonic()
    res = loop.run_turn("Derive it", meta={"teach": True})
    assert (res.status, res.model_calls) == ("done", 2) and time.monotonic() - t0 < 1.4


def test_the_next_question_still_knows_a_lesson_longer_than_the_history_budget() -> None:
    b = DialogueContextBuilder("persona")
    lines = [f"Line {i} of the derivation, with a few more words in it." for i in range(400)]
    old = Turn(ts="2026-12-22T22:00:00+00:00", user="earlier", reply="short")
    lesson = Turn(ts="2026-12-22T22:44:00+00:00", user="Derive it", reply="\n".join(lines))
    got = b.history_messages([old, lesson])
    assert [m.role for m in got] == ["user", "assistant"] and got[0].content == "Derive it"
    kept = got[1].content.splitlines()
    assert 5 < len(kept) < 400 and kept == lines[: len(kept)]
    assert estimate_tokens(got[1].content) <= b.budgets.conversation
    assert b.history_messages([old, lesson], budget=600) == []      # tool rounds stay as small as they were


# --- the page --------------------------------------------------------------------------------------------------------------

@node_only
def test_a_step_in_words_leaves_no_empty_row_or_column() -> None:
    code = "const deck = { beats: [], i: 0, all: false };\n" + _between(JS, "  const bare = b =>", "  const deckText = () =>") + """
const W = { spoken: 'w' }, E = { spoken: 'e', latex: 'x' }, N = { spoken: 'n', note: 'y' };
const rows = (beats, i, all) => { Object.assign(deck, { beats, i, all }); return [hasBoard(), beats.map((_, k) => k).filter(k => !offBoard(k))]; };
process.stdout.write(JSON.stringify([rows([W, W, W], 1, true), rows([W, E, E], 0, false), rows([W, E, W, N], 2, false), rows([W, E, W, N], 0, true)]));
"""
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [[False, []], [True, [1]], [True, [1]], [True, [1, 3]]]
    assert "deck.on || hasBoard()" in JS.replace("!deck.on", "deck.on") and "deck.on ? hasBoard()" in JS


def test_a_lesson_in_words_is_still_a_lesson(tmp_path: Path) -> None:
    words = "BEAT\nSPOKEN: First the picture, in plain words.\nBEAT\nSPOKEN: Then what it means for the clock."
    env, loop = stream_loop(tmp_path, FakeLLM(default=words))
    loop.run_turn("Explain it", meta={"teach": True})
    assert [set(b) for b in [p for n, p in env.events if n == "formula"][-1]["beats"]] == [{"spoken"}, {"spoken"}]
