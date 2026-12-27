"""TEACHING-ROUTING-FIX: problems and follow-ups reach the teacher; small talk and desktop jobs do not.

The judgment itself is a model's: briefs/teaching-routing-verify/eval_routes.py asks the real one. Here: what it is told, and
what each of its answers does.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from core.dialogue import service as service_mod
from core.dialogue.service import DialogueService
from core.llm.base import LLMResponse, Usage
from core.screen_decider import (CHAT, DECIDER_SYSTEM, LETTERS, LOCAL, SCREEN, TEACH, FastDecider, continued,
                                 is_primitive)  # fmt: skip

GO_ON = "\u7136\u540e\u5462"  # and then?
OKAY = "\u53ef\u4ee5"  # okay
NORMAL = "\u4f60\u5c31\u6b63\u5e38\u8bb2\u5c31\u884c\u4e86"  # just explain it normally
UNFINISHED = "\u4e0d\u80fd\u8bf4\u5b8c\u5417"  # can't you finish it?
TIRED = "\u6211\u6709\u70b9\u7d2f\u4e86"  # I am a bit tired
SETUP_ZH = ("\u5149\u6ed1\u6c34\u5e73\u9762\u4e0a\u6709\u4e24\u4e2a\u8d28\u91cf\u5206\u522b\u4e3a m1 \u548c m2 "
            "\u7684\u7269\u5757\uff0c\u4e2d\u95f4\u7528\u8f7b\u5f39\u7c27\u8fde\u63a5\uff0c\u538b\u7f29 d "
            "\u540e\u9759\u6b62\u91ca\u653e\u3002")  # two blocks on a smooth surface joined by a light spring, compressed, released
EXPLAIN_ZH = "\u8bf7\u8bb2\u6e05\u695a\u5b83\u4eec\u7684\u8fd0\u52a8\u89c4\u5f8b"  # please explain their motion clearly
TEACH_ME_ZH = "\u6559\u6211"  # teach me
SETUP_EN = "Two blocks m1 and m2 are joined by a light spring, compressed by d and released from rest."
AMPLIFIER = "\u653e\u5927\u7535\u8def\u4e3a\u4ec0\u4e48\u8981\u52a0\u504f\u7f6e"  # why does an amplifier circuit need a bias
BY_DEFINITION = "\u6309\u7167\u5b9a\u4e49\u8bc1\u660e\u6536\u655b"  # prove convergence by the definition


class Model:
    """Answers with the letters in turn (the last one again and again) and keeps what it was asked."""

    def __init__(self, letters: str) -> None:
        self.letters, self.asked = list(letters), []

    def complete(self, messages: Any, **_k: Any) -> LLMResponse:
        self.asked.append(messages[-1].content)
        return LLMResponse(self.letters.pop(0) if len(self.letters) > 1 else self.letters[0], "fake", "stub", Usage(1, 1))


def _service(letters: str) -> tuple[DialogueService, Model, list[Any]]:
    sent: list[Any] = []
    loop = SimpleNamespace(gate=SimpleNamespace(pending=None, record=lambda *a: None), current=None, teach_llm=None,
                           submit=lambda text, meta=None: (sent.append(meta), SimpleNamespace(id="t"))[1])  # fmt: skip
    svc, model = DialogueService("core").attach(loop), Model(letters)
    svc.judge = FastDecider(model)
    svc.judge.lesson, svc.judge.lesson_at = svc._open_topic, svc._open_at
    return svc, model, sent


@pytest.mark.parametrize("text", [SETUP_ZH, SETUP_ZH + EXPLAIN_ZH, TEACH_ME_ZH + SETUP_ZH, SETUP_EN,
                                  "Explain this: " + SETUP_EN, SETUP_EN + " Animate it with play and pause.", AMPLIFIER,
                                  BY_DEFINITION, "open sets and closed sets"])  # fmt: skip
def test_a_problem_statement_is_judged_whole_and_taught(text: str) -> None:
    svc, model, sent = _service("E")
    svc.turn({"text": text})
    assert model.asked == [text] and sent == [{"teach": True}]   # no word gate in front of the model


def test_the_prompt_asks_for_the_goal_first_and_names_no_topic() -> None:
    assert DECIDER_SYSTEM.isascii() and set(LETTERS) == set("SLMVTXENCG")
    assert DECIDER_SYSTEM.index("\nE = ") < DECIDER_SYSTEM.index("\nL = ") < DECIDER_SYSTEM.index("\nX = ")
    assert "never says explain, solve or teach" in DECIDER_SYSTEM
    for topic in ("spring", "physics", "RLC", "block"):
        assert topic.lower() not in DECIDER_SYSTEM.lower()


def test_follow_ups_stay_with_the_lesson_that_has_no_steps_on_the_page() -> None:
    svc, model, sent = _service("EG")
    svc.turn({"text": SETUP_EN})
    for words in (NORMAL, GO_ON, UNFINISHED, OKAY):
        svc.turn({"text": words})
        assert model.asked[-1] == f"Lesson: {SETUP_EN}\nUser: {words}"   # the topic, not the last "go on"
    assert sent == [{"teach": True}] * 5


def test_small_talk_is_chat_and_closes_the_lesson_after_a_while() -> None:
    svc, model, sent = _service("ECGCCG")
    svc.turn({"text": SETUP_EN})
    svc.turn({"text": TIRED})
    svc.turn({"text": GO_ON})   # one remark in between: still the lesson
    assert sent == [{"teach": True}, None, {"teach": True}]
    for words in (TIRED, "hello", GO_ON):
        svc.turn({"text": words})
    assert sent[3:] == [None] * 3 and model.asked[-1] == GO_ON


def test_another_subject_replaces_the_lesson_and_an_old_one_is_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, model, sent = _service("ENG")
    for words in ("Explain entropy", "Explain Fourier series", GO_ON):
        svc.turn({"text": words})
    assert model.asked[-1] == f"Lesson: Explain Fourier series\nUser: {GO_ON}" and sent == [{"teach": True}] * 3
    svc.close_lesson({"topic": "Explain entropy"})
    assert svc._open_topic() == "Explain Fourier series"
    monkeypatch.setattr(service_mod, "LESSON_OPEN_S", -1.0)
    svc.turn({"text": GO_ON})
    assert sent[-1] is None
    monkeypatch.undo()
    svc._open = ("Explain Fourier series", time.monotonic())
    svc.close_lesson({"topic": "Explain Fourier series"})
    assert svc._open_topic() is None


def test_go_on_belongs_to_the_current_job() -> None:
    assert [continued(t) for t in (None, "Lesson: a", "Screen task: a\nLesson: b", "Lesson: b\nScreen task: a", "Local job: a",
                                   "open Notes")] == [CHAT, TEACH, TEACH, SCREEN, LOCAL, SCREEN]  # fmt: skip


def test_a_newer_screen_task_or_local_job_is_current_not_the_lesson() -> None:
    d = FastDecider(Model("G"))
    d.lesson, d.lesson_at = (lambda: "Entropy"), (lambda: 10.0)
    assert d.decide(GO_ON).teach
    d.context, d.context_at = (lambda: "search flights"), (lambda: 20.0)
    assert d.decide(GO_ON).screen and d.client.asked[-1].startswith("Lesson: Entropy\nScreen task: search flights\n")
    d.context_at = lambda: 5.0
    assert d.decide(GO_ON).teach
    d.local_context = lambda: ("make a folder", 30.0)
    assert d.decide(GO_ON).local
    d.lesson_at = lambda: float("inf")   # its step is on the page now
    assert d.decide(GO_ON).teach


@pytest.mark.parametrize(("letter", "route"), [("S", SCREEN), ("L", LOCAL), ("C", CHAT)])
def test_a_desktop_job_or_small_talk_during_a_lesson_keeps_its_route(letter: str, route: str) -> None:
    d = FastDecider(Model(letter))
    d.lesson = lambda: "Entropy"
    got = d.decide("words")
    assert got.route == route and not got.teach


def test_instant_commands_are_whole_utterances() -> None:
    for command in ("open Safari", "open Visual Studio Code", "scroll down", "\u653e\u5927", "\u5f80\u4e0b\u6eda\u4e00\u70b9",
                    "\u6253\u5f00\u5907\u5fd8\u5f55"):  # zoom in, scroll down a bit, open Notes
        assert is_primitive(command), command
    for words in (AMPLIFIER, BY_DEFINITION, "open sets and closed sets"):
        assert not is_primitive(words), words


def test_an_early_reading_keeps_that_the_subject_is_new() -> None:
    d = FastDecider(Model("N"))
    d.lesson = lambda: "Entropy"
    d.precheck("Explain Fourier series")
    got = d.decide("Explain Fourier series")
    assert got.source == "speculative" and got.teach and got.new_topic
