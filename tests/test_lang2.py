"""LANG2: no spoken request can end study mode or an active lock (hard rule in the /study/exit route).

The keyword fallback, the core LLM tool (core.tools.migrated.send_intent) all post
/study/exit with source "speech". The route refuses it while study mode is on or a lock is running.
Only the lock end (LockFlow.ended), the CLI and debug calls end study mode."""

from __future__ import annotations

from core.tools.migrated import send_intent
from tests.test_lock1 import FakeHub, make, present


def wired(tmp_path, log, clock):
    flow, study, gk, runner, sent, said, audit = make(tmp_path, log, clock)
    study.lock_flow = flow
    hub = FakeHub()
    study.register(hub)
    flow.register(hub)
    return flow, study, gk, hub, audit


def test_speech_exit_refused_while_locked(tmp_path, log, clock):
    flow, study, gk, hub, audit = wired(tmp_path, log, clock)
    present(flow, phase="starting")
    flow.started({"kind": "study", "end": "2026-12-01T14:00:00Z"})
    present(flow, phase="locked", lock={"kind": "study", "start": "x", "end": "2026-12-01T14:00:00Z"})
    for body in ({"source": "speech"}, {}, {"source": "probe"}):
        code, out = hub.routes["study/exit"](body)
        assert code == 409 and out["refused"] and out["locked"]
    assert study.mode == "study" and gk.state.focus_mode
    assert any(r["type"] == "study" and r["status"] == "refused" for r in audit.read())
    # the lock end still ends study mode
    assert flow.ended({"kind": "study", "end": "2026-12-01T14:00:00Z"})["study_exit"] and study.mode == "off"


def test_speech_exit_refused_in_study_mode_without_lock(tmp_path, log, clock):
    flow, study, gk, hub, _ = wired(tmp_path, log, clock)
    study.request("enter")
    code, out = hub.routes["study/exit"]({"source": "speech"})
    assert code == 409 and out["refused"] and not out["locked"] and study.mode == "study"


def test_llm_tool_and_fallback_path_cannot_exit(tmp_path, log, clock):
    flow, study, gk, hub, _ = wired(tmp_path, log, clock)
    study.request("enter")

    def post(route, body):
        return hub.routes[route](body)

    out = send_intent(post, {"type": "study", "op": "exit", "intent": "study_exit"})
    assert out["ok"] is False and out["status"] == 409 and study.mode == "study"


def test_sleep_lock_also_refused(tmp_path, log, clock):
    flow, study, gk, hub, _ = wired(tmp_path, log, clock)
    study.request("sleep")
    present(flow, phase="locked", lock={"kind": "sleep", "start": "x", "end": "y"})
    code, _ = hub.routes["study/exit"]({"source": "speech"})
    assert code == 409 and study.mode == "sleep"


def test_sleep_mode_without_lock_still_ends_by_voice(tmp_path, log, clock):
    flow, study, gk, hub, _ = wired(tmp_path, log, clock)
    study.request("sleep")
    code, _ = hub.routes["study/exit"]({"source": "speech"})
    assert code == 200 and study.mode == "off"


def test_cli_and_debug_exit_still_work(tmp_path, log, clock):
    flow, study, gk, hub, _ = wired(tmp_path, log, clock)
    for src in ("cli", "debug"):
        study.request("enter")
        code, _ = hub.routes["study/exit"]({"source": src})
        assert code == 200 and study.mode == "off"


def test_study_enter_by_voice_still_opens_card(tmp_path, log, clock):
    flow, study, gk, hub, _ = wired(tmp_path, log, clock)
    present(flow)
    code, out = hub.routes["study/enter"]({"source": "speech"})
    assert code == 200 and out["lock_card"] is True


# --- main view (ui/app.js): always the subtitle language -----------------------------------------------------

import json  # noqa: E402
import subprocess  # noqa: E402

from tests.test_core83final import JP1, JP2, MARKER  # noqa: E402
from tests.test_ui84fix3 import FAKE_DOM, JS, _between, node_only  # noqa: E402

ZH = "".join(map(chr, (0x732B, 0x5F88, 0x53EF, 0x7231, 0x3002)))  # short Chinese sentence


def _main_view(langs: dict, steps: list[list], core_voice: bool = True) -> list[str]:
    """Steps: ["reply", raw, partial] | ["sub", sentence, subtitle] | ["end"]; returns the bubble text after each."""
    code = (FAKE_DOM + "const SHELL = { emit() {} };\n"    # ui/shell.js: it is told about a new language
            + _between(JS, "  // UI84FIX1: loose subtitle-marker regexes", "  function applyTheme(")
            + "let marker = " + json.dumps(MARKER) + ";\n"
            + f"let CORE_VOICE = {json.dumps(core_voice)};\n"
            + _between(JS, "  function splitSub(raw, partial)", "  function clearThinking(")
            + "buildMarker(marker); setLangs(" + json.dumps(langs) + ");\n"
            + "const el = new N(); el.appendChild(new N()); el._turn = 't1'; const msgs = { children: [el] };\n"
            + "const out = [];\n"
            + "for (const s of " + json.dumps(steps) + ") {\n"
            + "  if (s[0] === 'reply') setReplyText(el, s[1], s[2]);\n"
            + "  else if (s[0] === 'sub') onVoiceSub({ turn_id: 't1', part: 0, sentence: s[1], subtitle: s[2] });\n"
            + "  else { el._settled = true; setReplyText(el, el._raw, el._partial); }\n"
            + "  out.push(el.textContent); }\n"
            + "process.stdout.write(JSON.stringify(out));\n")  # fmt: skip
    res = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@node_only
def test_ja_voice_untranslated_reply_waits_for_checked_subtitle():
    got = _main_view({"voice": "ja", "subtitle": "zh"},
                     [["reply", f"[smirk] {JP1}", True], ["reply", f"[smirk] {JP1} {JP2}", False],
                      ["sub", 0, ZH], ["end"]])  # fmt: skip
    assert got == ["", "", ZH, ZH]


@node_only
def test_ja_voice_en_subtitle_without_marker_uses_checked_subtitle():
    got = _main_view({"voice": "ja", "subtitle": "en"},
                     [["reply", f"[smirk] {JP1}", False], ["sub", 1, "Study well."], ["sub", 0, "Hmph."]])
    assert got == ["", "Study well.", "Hmph. Study well."]


@node_only
def test_good_reply_is_drawn_from_the_reply_text():
    got = _main_view({"voice": "ja", "subtitle": "zh"}, [["reply", f"[neutral] {JP1} {MARKER} {ZH}", False],
                                                        ["sub", 0, "other"]])  # fmt: skip
    assert got == [ZH, ZH]


@node_only
def test_mono_wrong_language_reply_uses_checked_subtitle():
    got = _main_view({"voice": "ja", "subtitle": "ja"}, [["reply", ZH, False], ["sub", 0, JP1]])
    assert got == ["", JP1]


@node_only
def test_no_core_voice_or_no_subtitle_falls_back_to_reply_text():
    assert _main_view({"voice": "ja", "subtitle": "zh"}, [["reply", JP1, False]], core_voice=False) == [JP1]
    assert _main_view({"voice": "ja", "subtitle": "zh"}, [["reply", JP1, False], ["end"]]) == ["", JP1]


def test_voice_audio_feeds_the_main_view():
    assert "on(es, 'voice.audio', onVoiceSub);" in JS
    assert "setRich(el.firstChild, onceMath(shownText(el, raw, partial), el._drawn));" in JS


# --- daily briefing: language named in the note, a call prompt that points at it ---------------------------------

from datetime import datetime  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

import pytest  # noqa: E402

from core import language  # noqa: E402
from core.briefing import LANGUAGE_UNKNOWN, collect, language_line, note  # noqa: E402
from core.dialogue.service import BRIEFING_PROMPT, PROACTIVE_PROMPT, DialogueService  # noqa: E402

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=ZoneInfo("Europe/London"))


@pytest.mark.parametrize("voice,sub,want", [
    ("zh", "en", "Speak Simplified Chinese (Mandarin); write the subtitle part in English"),
    ("en", "en", "Speak only English, one language, no subtitle part."),
    ("ja", "zh", "Speak Japanese; write the subtitle part in Simplified Chinese (Mandarin)"),
])
def test_briefing_note_names_the_languages(voice, sub, want):
    language.reset_for_tests(voice, sub)
    try:
        for facts in (collect(now=NOW, tz=NOW.tzinfo), collect(now=NOW, tz=NOW.tzinfo, sleep_lock_at="00:00")):
            t = note(facts)
            assert want in t and "usual language" not in t and "{language}" not in t
    finally:
        language.reset_for_tests("ja", "en")


def test_language_line_without_setting(monkeypatch):
    monkeypatch.setattr(language, "current", lambda: (_ for _ in ()).throw(RuntimeError()))
    assert language_line() == LANGUAGE_UNKNOWN


def test_briefing_fallback_note_names_the_language(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "briefing"})  # no Briefing wired: the fallback note
    text = flow.context({"proactive": True})["text"]
    assert "Speak Japanese; write the subtitle part in English" in text and "{language}" not in text


@pytest.mark.parametrize("call,want", [
    ({"reason": "briefing"}, BRIEFING_PROMPT), ({"reason": "lock_end"}, PROACTIVE_PROMPT), (None, PROACTIVE_PROMPT)])
def test_briefing_call_turn_gets_its_own_prompt(call, want):
    svc = DialogueService("core")
    got = []
    svc.loop = SimpleNamespace(gate=SimpleNamespace(pending=None), submit=lambda text, meta=None: got.append(text))
    svc._disabled = lambda: None
    svc.plugins = None
    body = {"proactive": True, **({"call": call} if call else {})}
    svc._start(body)
    assert got == [want]


def test_fix_unit_drops_invented_placeholders():
    language.reset_for_tests("ja", "zh")
    try:
        zh = "".join(map(chr, (0x732B, 0x7684, 0x9891, 0x7387, 0x5927, 0x7EA6, 0x5728, 0x5DE6, 0x53F3, 0x3002)))
        ja = "".join(map(chr, (0x732B, 0x306E, 0x5468, 0x6CE2, 0x6570, 0x306F, 0x7D04)))
        out = language.fix_unit(zh, zh, translate=lambda t, lang: ja + "{n0}" + chr(0x304B) + "{n1}" + chr(0x3002))
        assert "{n" not in out[0] and out[0].startswith(ja) and out[1] == zh
    finally:
        language.reset_for_tests("ja", "en")
