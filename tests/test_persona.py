"""core/persona.py, on the old-style persona folder that is still in the repository. Nothing loads that folder by default any
more, and without it these tests are skipped."""

from __future__ import annotations

import re

import pytest

from core.config import REPO_ROOT
from core.persona import load_persona, render_prompt, write_prompt
from core.validation import OutputValidator, count_sentences, find_tags

from tests.test_repo_hygiene import CJK_RE

DEFAULT_TAGS = {"neutral", "anger", "disgust", "fear", "joy", "smirk", "sadness", "surprise"}
REQUIRED_TOPICS = [
    "greeting", "study reminder before class", "science question", "procrastinating", "late night",
    "being teased", "praise embarrassment", "should_speak false", "Maths study help", "Essay study help",
    "calendar event coming up",
]  # fmt: skip


FOLDER = REPO_ROOT / "persona" / "kurisu"
pytestmark = pytest.mark.skipif(not (FOLDER / "persona.yaml").is_file(), reason="no old-style persona folder")


@pytest.fixture(scope="module")
def persona():
    return load_persona(FOLDER)


def test_persona_meta(persona):
    assert persona.meta.name == "kurisu"
    assert set(persona.meta.emotion_tags) == DEFAULT_TAGS and len(persona.meta.emotion_tags) == 8
    assert persona.meta.reply_language == "zh-CN" and persona.meta.max_sentences == 3


def test_few_shot_count(persona):
    assert 20 <= len(persona.few_shots) <= 30


def test_all_few_shots_pass_validator(persona):
    v = OutputValidator(persona.meta.emotion_tags, max_sentences=persona.meta.max_sentences)
    for shot in persona.few_shots:
        result = v.validate(shot.assistant_turn())
        assert result.ok, (shot.id, result.error)


def test_speaking_few_shots_start_with_one_allowed_tag(persona):
    for shot in persona.few_shots:
        if shot.reply.should_speak:
            msg = shot.reply.message
            assert re.match(r"^\[[a-z]+\] \S", msg), shot.id
            assert set(find_tags(msg)) <= DEFAULT_TAGS, shot.id
            assert 1 <= count_sentences(msg) <= 3, shot.id
        else:
            assert shot.reply.message == ""


def test_topics_covered(persona):
    topics = " | ".join(s.topic for s in persona.few_shots)
    for topic in REQUIRED_TOPICS:
        assert topic in topics, topic
    assert sum(1 for s in persona.few_shots if not s.reply.should_speak) >= 2


def test_persona_files_have_no_cjk(persona):
    for path in persona.directory.iterdir():
        assert not CJK_RE.search(path.read_text(encoding="utf-8")), path


def test_system_prompt_language_substitution(persona):
    assert "{reply_language}" in persona.system_prompt_template
    assert "Reply in en-GB" in persona.system_prompt("en-GB")
    assert "Reply in zh-CN" in persona.system_prompt()


def test_prompt_is_up_to_date(persona):
    committed = (REPO_ROOT / "persona" / "kurisu" / "persona_prompt.txt").read_text(encoding="utf-8")
    assert committed == render_prompt(persona), "run `uv run amadeus render-persona`"


def test_prompt_content(persona, tmp_path):
    text = render_prompt(persona, "en-GB")
    assert "Reply in en-GB" in text and "## Example exchanges" in text
    assert "should_speak" not in text  # standalone prompts omit the JSON contract
    for sid in persona.meta.prompt_few_shots:
        shot = next(s for s in persona.few_shots if s.id == sid)
        assert shot.reply.message in text
    out = write_prompt(persona, tmp_path / "x.txt")
    assert out.read_text(encoding="utf-8") == render_prompt(persona)


def test_prompt_falls_back_when_no_selection(persona):
    p = persona.model_copy(update={"meta": persona.meta.model_copy(update={"prompt_few_shots": []})})
    assert persona.few_shots[0].reply.message in render_prompt(p)


def test_duplicate_ids_rejected(tmp_path):
    import shutil

    src = FOLDER
    for name in ("persona.yaml", "system_prompt.md"):
        shutil.copy(src / name, tmp_path / name)
    shot = "  - {id: a, topic: t, situation: s, input: i, reply: {should_speak: false, message: ''}}\n"
    (tmp_path / "few_shots.yaml").write_text("examples:\n" + shot + shot)
    with pytest.raises(ValueError, match="duplicate"):
        load_persona(tmp_path)
