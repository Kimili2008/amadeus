from __future__ import annotations

import json

import pytest

from core.validation import OutputValidator, count_sentences, find_tags, strip_tags

TAGS = ["neutral", "anger", "disgust", "fear", "joy", "smirk", "sadness", "surprise"]

# CJK test strings are written with escapes so the source stays ASCII.
NI_HAO = "\u4f60\u597d"  # "hello"
FULL_STOP = "\u3002"
FW_EXCL = "\uff01"
FW_QUEST = "\uff1f"


@pytest.fixture
def v() -> OutputValidator:
    return OutputValidator(TAGS, max_sentences=3)


def j(should_speak, message, **extra) -> str:
    return json.dumps({"should_speak": should_speak, "message": message, **extra})


def test_good_json(v):
    r = v.validate(j(True, "[joy] Nice work. Keep going."))
    assert r.ok and r.output.should_speak and r.output.message.startswith("[joy]") and r.error is None


@pytest.mark.parametrize("fence", ["```json\n{}\n```", "```\n{}\n```", "  ```JSON\n{}\n```  \n"])
def test_single_fenced_block_is_tolerated(v, fence):
    raw = fence.replace("{}", j(True, "[neutral] Fine."))
    assert v.validate(raw).ok


@pytest.mark.parametrize(
    "raw",
    [
        "Sure! Here you go: " + j(True, "[joy] Hi."),
        "```json\n" + j(True, "[joy] Hi.") + "\n```\nHope that helps",
        "```json\n" + j(True, "[joy] Hi.") + "\n```\n```json\n" + j(True, "[joy] Hi.") + "\n```",
        "not json at all",
        "",
    ],
)
def test_non_json_or_extra_text_rejected(v, raw):
    r = v.validate(raw)
    assert not r.ok and r.output is None and r.error


def test_top_level_must_be_object(v):
    assert v.validate("[1, 2]").error.startswith("not_object")


def test_missing_field(v):
    r = v.validate(json.dumps({"should_speak": True}))
    assert not r.ok and "message" in r.error


@pytest.mark.parametrize(
    "payload",
    [
        {"should_speak": "true", "message": "[joy] Hi."},
        {"should_speak": 1, "message": "[joy] Hi."},
        {"should_speak": True, "message": 42},
        {"should_speak": True, "message": None},
        {"should_speak": None, "message": ""},
    ],
)
def test_wrong_types_rejected_strictly(v, payload):
    r = v.validate(json.dumps(payload))
    assert not r.ok and r.error.startswith("schema")


def test_extra_field_rejected(v):
    r = v.validate(j(True, "[joy] Hi.", emotion="joy"))
    assert not r.ok and "emotion" in r.error


@pytest.mark.parametrize("message", ["", "   ", "[joy]", "[joy]  [smirk] "])
def test_empty_message_when_speaking(v, message):
    assert v.validate(j(True, message)).error.startswith("empty_message")


def test_silent_with_empty_message_ok(v):
    r = v.validate(j(False, ""))
    assert r.ok and not r.output.should_speak


def test_silent_message_not_checked(v):
    assert v.validate(j(False, "no tag here. two. three. four. five.")).ok


def test_four_sentences_rejected(v):
    r = v.validate(j(True, "[neutral] One. Two! Three? Four."))
    assert r.error == "too_many_sentences: 4 > 3"


def test_three_sentences_ok(v):
    assert v.validate(j(True, "[neutral] One. Two! Three?")).ok


def test_cjk_sentences_counted(v):
    three = f"[joy] {NI_HAO}{FULL_STOP}{NI_HAO}{FW_EXCL}{NI_HAO}{FW_QUEST}"
    assert count_sentences(three) == 3
    assert v.validate(j(True, three)).ok
    four = three + f"{NI_HAO}{FULL_STOP}"
    assert v.validate(j(True, four)).error.startswith("too_many_sentences")


def test_cjk_without_spaces_after_terminators():
    assert count_sentences(f"{NI_HAO}{FULL_STOP}{NI_HAO}") == 2
    assert count_sentences(f"{NI_HAO}\uff0e{NI_HAO}\uff0e") == 2


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The gain is 3.5 times larger.", 1),
        ("Use v0.1 and config.yaml today.", 1),
        ("Well... maybe. Fine.", 2),
        ("Hmm\u2026 I suppose so.", 1),
        (f"{NI_HAO}\u3002\u3002\u3002{NI_HAO}{FULL_STOP}", 1),
        ("Really?! You did it.", 2),
        ("Wait!!! Stop.", 2),
        ("e.g. resistors and capacitors are passive.", 1),
        ("No terminator at the end", 1),
        ("[joy] [smirk] Tags. Do not. Count.", 3),
        ('She said "fine." Then left.', 2),
        ("", 0),
        ("...", 0),
    ],
)
def test_sentence_counting_edge_cases(text, expected):
    assert count_sentences(text) == expected


def test_decimals_and_ellipsis_do_not_trip_limit(v):
    msg = "[neutral] Tau is 0.5 ms... so after 2.5 ms it is basically charged. Easy. Next one?"
    assert v.validate(j(True, msg)).ok


def test_unknown_emotion_tag(v):
    r = v.validate(j(True, "[happy] Hi."))
    assert r.error == "unknown_emotion_tag: happy"


def test_unknown_tag_anywhere_rejected(v):
    assert v.validate(j(True, "[joy] Hi [blush] there.")).error == "unknown_emotion_tag: blush"


def test_missing_tag(v):
    assert v.validate(j(True, "Hello there.")).error == "missing_emotion_tag"


def test_tag_not_required_when_configured():
    lenient = OutputValidator(TAGS, require_emotion_tag=False)
    assert lenient.validate(j(True, "Hello there.")).ok
    assert not lenient.validate(j(True, "[happy] Hello.")).ok


def test_tag_helpers():
    assert find_tags("[joy] a [smirk] b") == ["joy", "smirk"]
    assert strip_tags("[joy] a") == " a"
