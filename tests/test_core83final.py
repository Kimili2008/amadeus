"""CORE83FINAL: engine `core` with the default persona speaks the bilingual speech/subtitle format.

- config: dialogue.subtitle_marker / subtitle_language / lines fill in the default persona; the reply
  language follows context.reply_language;
- prompt: a persona with a marker gets the output-format rule (exact marker, never trimmed) and no name;
- stream: a bilingual reply goes through the loop and core_turn as tokens, and the Japanese / English
  split by the core splitter leaks no English into speech.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

from core.config import REPO_ROOT, load_config
from core.dialogue.context import DialogueContextBuilder
from core.dialogue.loop import DialogueLoop
from core.dialogue.service import build_dialogue_service, configured_default_persona
from core.hub import Hub
from core.llm.fake import FakeLLM
from core.plugins.loader import default_persona
from tests.test_dialogue_s2 import Env, _cfg



MEMORY_LINES = {k: "[neutral] Test. ||EN|| Test." for k in ("saved", "known", "deleted", "nothing_deleted")}
MARKER = "||EN||"
JP1 = "".join(map(chr, (0x3075, 0x3093, 0x3001, 0x5F53, 0x7136, 0x3088, 0x3002)))  # short Japanese sentence
JP2 = "".join(map(chr, (0x3061, 0x3083, 0x3093, 0x3068, 0x52C9, 0x5F37, 0x3057, 0x306A, 0x3055, 0x3044, 0x3002)))
REPLY = f"[smirk] {JP1} {MARKER} Hmph, of course.\n{JP2} {MARKER} Study properly.\n"


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def _bilingual_config():
    """The real config with what a bilingual default persona needs."""
    cfg = load_config()
    cfg.context.reply_language = "ja-JP"
    cfg.dialogue.subtitle_marker, cfg.dialogue.subtitle_language = MARKER, "English"
    cfg.dialogue.lines = {f"memory_{k}": [MEMORY_LINES[v]] for k, v in (
        ("saved", "saved"), ("known", "known"), ("forgotten", "deleted"), ("nothing_deleted", "nothing_deleted"))}  # fmt: skip
    return cfg


def test_the_config_fills_the_default_persona():
    p = configured_default_persona(_bilingual_config(),default_persona(None))
    assert p.reply_language == "ja-JP" and p.subtitle_marker == MARKER and p.subtitle_language == "English"
    assert p.lines["memory_saved"] == (MEMORY_LINES["saved"],)
    assert p.lines["memory_nothing_deleted"] == (MEMORY_LINES["nothing_deleted"],)
    assert "ja-JP" in p.system_prompt() and "zh-CN" not in p.system_prompt()


def test_the_real_config_has_a_neutral_default():
    cfg = load_config()
    p = configured_default_persona(cfg, default_persona(cfg.paths.persona_dir))
    assert p.subtitle_marker is None and p.reply_language == "en" and "tutor" in p.system_prompt()
    said = " ".join([p.system_prompt(), *(v for vs in p.lines.values() for v in vs)])
    assert said.isascii() and not any(w in said for w in ("Kurisu", "Amadeus", MARKER))


def test_lines_without_the_marker_are_ignored(tmp_path: Path):
    cfg = _cfg(tmp_path, "core")
    cfg.dialogue.subtitle_marker = MARKER
    cfg.dialogue.lines = {"core_offline": ["[neutral] no marker here."], "memory_saved": ["  "]}
    p = configured_default_persona(cfg, default_persona(None))
    assert MARKER not in p.lines["core_offline"][0]  # the generic line stays; the bad override is dropped
    assert p.lines["memory_saved"] == ("[neutral] Noted.",)


def test_format_rule_only_with_a_marker_and_exact():
    p = configured_default_persona(_bilingual_config(),default_persona(None))
    text = "\n".join(m.content for m in DialogueContextBuilder(p).build("hi"))
    assert "## Output format (required)" in text and f"exactly as {MARKER}" in text
    assert "<the same line in English>" in text and "ja-JP" in text
    assert "Never address the user by name." in text
    plain = "\n".join(m.content for m in DialogueContextBuilder("You are a test companion.").build("hi"))
    assert "Output format" not in plain and MARKER not in plain


def test_format_rule_survives_the_action_block_format():
    p = configured_default_persona(_bilingual_config(),default_persona(None))
    rules = DialogueContextBuilder(p).rules_block([{"name": "x", "parameters": {}}], native_tools=False)
    assert "<act>" in rules and rules.rstrip().endswith("its letters do not name a language.")


def test_build_service_uses_the_configured_default(tmp_path: Path, env: Env):
    cfg = _cfg(tmp_path, "core")
    cfg.context.reply_language = "ja-JP"
    cfg.dialogue.subtitle_marker = MARKER
    cfg.dialogue.lines = {"core_offline": [f"[sad] {JP1} {MARKER} Offline."]}
    llm = FakeLLM(default=REPLY)
    svc = build_dialogue_service(cfg, env.clock, Hub(0), env.dispatcher, clients=(llm, llm), log=lambda m: None)
    assert svc.plugins.subtitle_marker() == MARKER
    assert svc.loop.offline_text() == f"[sad] {JP1} {MARKER} Offline."
    res = svc.loop.run_turn("hello")
    assert res.status == "done" and res.emotion == "smirk"
    assert "Output format" in "\n".join(m.content for m in llm.calls[0].messages)


def _stream_reply(env: Env, reply: str, marker: str | None) -> tuple[list[tuple[str, dict]], list[str]]:
    """The loop's events for `reply`, then the streamed reply pieces."""
    events: list[tuple[str, dict]] = []
    loop = DialogueLoop(FakeLLM(default=reply), env.gate, env.builder, env.clock, window=env.window,
                        emit=lambda n, p: events.append((n, p)), marker_source=lambda: marker)  # fmt: skip
    res = loop.run_turn("hi")

    pieces = [p["text"] for n, p in events if n == "reply.delta" and not p.get("md")]
    # reply.done folds the line breaks away; rebuild the lines from the streamed pieces (a piece that starts
    # with the marker continues the current line, any other piece starts a new one)
    text = ""
    for i, piece in enumerate(pieces):
        if i and not piece.lstrip().startswith(MARKER):
            text += "\n"
        text += piece
    return events, [text]


def _split(tokens):
    from core.voice.text import split_reply

    units = split_reply("".join(tokens), MARKER, mono=False, voice="ja", subtitle="en")
    return "".join(u["speech"] for u in units), [u["subtitle"] for u in units]


@pytest.mark.parametrize("marker", [MARKER, None])
def test_bilingual_reply_splits_cleanly_through_core_turn(env: Env, marker):
    events, tokens = _stream_reply(env, REPLY, marker)
    assert [n for n, _ in events][-1] == "reply.done"
    jp, subs = _split(tokens)
    assert subs == ["Hmph, of course.", "Study properly."]
    assert JP1 in jp and JP2 in jp
    assert "EN" not in jp and "Hmph" not in jp and "Study" not in jp
    saved = env.window.turns[-1].reply
    assert saved.count(MARKER) == 2  # the window keeps the format for the next turns
