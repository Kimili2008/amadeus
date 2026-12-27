"""V85S5FIX2: "I want to study" in Chinese / Japanese opens the study lock card with `voice.engine: core`.

Live bug: with the core voice the model answered "I want to study" (ZH) without calling the
`study` tool, and the keyword fallback only knew the English loose phrases, so POST /study/enter never
ran and no lock card appeared. The core fallback now has the ZH / JA twins of EN_STUDY_LOOSE.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core.dialogue import speech_intents
from core.dialogue.service import AfterTurn
from core.hub import Hub
from core.llm.fake import FakeLLM
from core.tools import migrated
from tests.test_core83s3 import Rig
from tests.test_dialogue_s2 import Env
from tests.test_lock1 import make as make_lock
from tests.test_lock1 import present


def z(*codes: str) -> str:
    return speech_intents._k(*codes)[0]


WANT_STUDY_ZH = z("6211 60f3 5b66 4e60")  # the exact live utterance
STUDY_PHRASES = [
    WANT_STUDY_ZH,
    z("6211 8981 5b66 4e60"),  # I am going to study
    z("6211 60f3 5b66 4e60 4e86"),  # I want to study now
    z("5f00 59cb 5b66 4e60 5427"),  # let's start studying
    z("6211 60f3 5b66 4e60 82f1 8bed"),  # I want to study English
    z("52c9 5f37 3057 305f 3044"),  # want to study (JA)
    z("52c9 5f37 3057 3088 3046"),  # let's study (JA)
]
NOT_STUDY = [
    z("6211 4e0d 60f3 5b66 4e60"),  # I don't want to study
    z("6211 4e0d 8981 5b66 4e60"),  # I don't want to study
    z("6211 6ca1 60f3 5b66 4e60"),  # I didn't want to study
    z("52c9 5f37 3057 305f 304f 306a 3044"),  # don't want to study (JA)
    z("6211 60f3 5b66 4e60 600e 4e48 505a 996d 4f46 662f 6ca1 6709 65f6 95f4 554a"),  # long, with "not"
    z("6211 6628 5929 5f88 60f3 5b66 4e60 4f46 662f 592a 7d2f 4e86 4eca 5929 5148 4f11 606f"),  # long sentence
    z("4f60 597d"),  # hello
]


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


@pytest.mark.parametrize("text", STUDY_PHRASES)
def test_cjk_want_to_study_matches_study(text: str):
    assert speech_intents.match_intent(text) == {"type": "study", "op": "enter", "intent": "study"}


@pytest.mark.parametrize("text", NOT_STUDY)
def test_negated_long_or_unrelated_cjk_does_not_match(text: str):
    m = speech_intents.match_intent(text)
    assert m is None or m.get("intent") != "study"


def test_existing_study_mode_and_exit_phrases_unchanged():
    assert speech_intents.match_intent(z("5b66 4e60 6a21 5f0f"))["intent"] == "study"
    assert speech_intents.match_intent(z("9000 51fa 5b66 4e60 6a21 5f0f"))["intent"] == "study_exit"
    assert speech_intents.match_intent("i want to study")["intent"] == "study"


def test_study_tool_text_says_any_language():
    assert "in any language" in migrated.ACTION_TOOLS["study"][0]


def test_core_fallback_posts_study_enter_when_model_calls_no_tool(env: Env):
    rig = Rig(env)
    rig.loop(FakeLLM(default="[neutral] Sure.")).run_turn(WANT_STUDY_ZH)
    assert rig.posts == [("study/enter", {"source": "speech"})]
    assert [x["status"] for x in env.audit.read() if x["type"] == "study"] == ["keyword_fallback"]


def test_fallback_opens_lock_card_even_when_study_mode_restored(tmp_path: Path, log, clock):
    """The live state: core restarted with study mode restored; the model replied with no tool call."""
    lock, study, _gk, _runner, sent, _said, _audit = make_lock(tmp_path, log, clock)
    hub = Hub(0)
    study.register(hub)
    lock.register(hub)
    study.request("enter", source="speech")  # study mode already on, as restored at start-up
    present(lock)
    sent.clear()
    after = AfterTurn(post=hub._post, spawn=lambda fn: fn())
    res = SimpleNamespace(tool_results=[], status="done", turn_id="t1", reply="[neutral] ok.")
    after(WANT_STUDY_ZH, res, {})
    assert any(a.get("type") == "lock_card" for a in sent)
    assert lock.phase() == "card"
