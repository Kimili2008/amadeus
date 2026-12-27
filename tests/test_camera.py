"""The computer's camera (ui/camera.js, POST /turn `picture`): its frame goes to the model with the user's words, and nowhere else."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from core.dialogue.loop import with_camera
from core.dialogue.service import MAX_PICTURE, DialogueService
from core.llm.base import ChatMessage
from core.look_only import CAMERA_NOTE
from core.plugins.loader import EMOTION_TAGS

ROOT = Path(__file__).resolve().parents[1]
APP, CAMERA, HTML, SHELL = ((ROOT / "ui" / n).read_text(encoding="utf-8") for n in ("app.js", "camera.js", "index.html", "shell.js"))
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\0" * 40).decode()


def test_the_frame_is_the_last_picture_of_the_users_message() -> None:
    msgs = [ChatMessage("system", "s"), ChatMessage("user", "old"), ChatMessage("assistant", "a"), ChatMessage("user", "look", images=("one",))]
    out = with_camera(msgs, JPEG)
    assert out[-1].content == "look" and out[-1].images == ("one", JPEG)
    assert out[-2] == ChatMessage("system", CAMERA_NOTE) and out[1].images == ()
    assert msgs[-1].images == ("one",)    # the caller's list is as it was
    assert with_camera(msgs, None) == msgs and with_camera(msgs[:1], JPEG) == msgs[:1]


@pytest.mark.parametrize("bad", ["", "no base64!", 5, base64.b64encode(b"GIF89a").decode(), "A" * (MAX_PICTURE + 4)])
def test_only_a_jpeg_of_a_sane_size_is_taken(bad: object) -> None:
    got = DialogueService._picture({"picture": bad})
    assert isinstance(got, tuple) and got[0] == 400


def test_a_good_frame_and_no_frame() -> None:
    assert DialogueService._picture({"picture": JPEG}) == JPEG and DialogueService._picture({}) is None


def test_the_page_sends_it_and_loads_the_camera() -> None:
    assert "picture" in APP and "AnagnoCamera.create" in APP and "camera.js" in HTML
    assert "audio: false" in CAMERA and "MediaRecorder" not in CAMERA
    assert "camera" in SHELL and "words" in SHELL and "language" in SHELL


def test_shy_is_a_mood_a_persona_may_use() -> None:
    assert "shy" in EMOTION_TAGS
