"""LANG: separate voice and subtitle language settings (core/language.py and its users)."""

from __future__ import annotations

import json

import pytest

from core import language
from core.dialogue.context import LANGUAGE_RULES, DialogueContextBuilder, Turn
from core.dialogue.service import DialogueService
from core.dialogue.speech_intents import match_intent
from core.plugins.loader import Example, PluginManager, PluginPersona
from core.voice.stream import with_language
from core.voice.text import split_reply, speech_units

MK = "||EN||"
JA = "\u305d\u3046\u306d\u3002"            # Japanese (kana)
ZH = "\u4f60\u597d\u3002"                  # Chinese (Han only)
ZH_STUDY = "\u6211\u60f3\u5b66\u4e60"      # "I want to study"
ZH_END = "\u7ed3\u675f\u5b66\u4e60"        # "end study"


def persona(**kw):
    base = dict(id="t.p", name="T", source="plugin", system_template="Reply in {reply_language}.",
                reply_language="ja-JP", examples=(Example("hi", f"[joy] {JA} {MK} Right."),),
                lines={"memory_saved": (f"[neutral] {JA} {MK} Noted.",)}, subtitle_marker=MK,
                subtitle_language="English")
    base.update(kw)
    return PluginPersona(**base)


# --- setting ------------------------------------------------------------------------------------------

def test_default_is_chinese_for_both(tmp_path):
    p = language.LanguagePrefs(tmp_path / "language.json")
    assert (p.voice, p.subtitle) == ("zh", "zh") and p.get()["mono"] is True


def test_set_persists_and_reloads(tmp_path):
    path = tmp_path / "state" / "language.json"
    p = language.LanguagePrefs(path)
    seen = []
    p.on_change.append(seen.append)
    changed, st = p.set("en", "ja")
    assert changed and st["voice"] == "en" and st["subtitle"] == "ja" and not st["mono"]
    assert json.loads(path.read_text()) == {"voice": "en", "subtitle": "ja"}
    assert language.LanguagePrefs(path).get()["voice"] == "en"
    assert p.set("en", None)[0] is False and len(seen) == 1   # no change, no event
    with pytest.raises(ValueError):
        p.set("fr")


@pytest.mark.parametrize("raw,code", [("Chinese", "zh"), ("zh-CN", "zh"), ("ja-JP", "ja"), ("English", "en"),
                                      ("EN", "en"), ("xx", None), (None, None)])
def test_code_of(raw, code):
    assert language.code_of(raw) == code


def test_detect():
    assert language.detect(JA) == "ja" and language.detect(ZH) == "zh" and language.detect("[joy] Hi") == "en"
    assert language.detect("123 !") is None


# --- prompt ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("voice,sub", [("zh", "en"), ("en", "en"), ("ja", "zh"), ("zh", "zh"), ("en", "ja")])
def test_prompt_follows_both_settings(voice, sub):
    language.reset_for_tests(voice, sub)
    b = DialogueContextBuilder(language.persona_source(lambda: persona()))
    msgs = b.build("hello")
    system = msgs[0].content + "\n" + msgs[1].content
    assert f"Reply in {language.NAMES[voice]}." in system
    if voice == sub:
        assert LANGUAGE_RULES.splitlines()[0] in system and MK not in system   # no marker anywhere, examples cut
        assert "Right." not in system
    else:
        assert f"<the same line in {language.NAMES[sub]}>" in system and f"exactly as {MK}" in system


def test_one_language_history_loses_its_subtitle():
    language.reset_for_tests("zh", "zh")
    b = DialogueContextBuilder(language.persona_source(lambda: persona()))
    b.history_marker_source = lambda: MK
    msgs = b.build("again", history=[Turn("t0", "hi", f"[joy] {JA} {MK} Right.")])
    assert msgs[-2].role == "assistant" and msgs[-2].content == f"[joy] {JA}"


def test_change_applies_on_next_build():
    language.reset_for_tests("zh", "zh")
    b = DialogueContextBuilder(language.persona_source(lambda: persona()))
    assert MK not in b.build("x")[1].content
    language.current().set("zh", "en")
    assert MK in b.build("x")[1].content


# --- split (voice + subtitle) ---------------------------------------------------------------------------

def test_one_language_subtitle_is_the_spoken_text_and_no_marker_leaks():
    language.reset_for_tests("zh", "zh")
    out = split_reply(f"[joy] {ZH} {MK} Hello.", MK)
    assert out == [{"speech": ZH, "subtitle": ZH}]
    assert speech_units(f"[joy] {ZH}", MK) == [{"speech": ZH, "subtitle": ZH}]


@pytest.mark.parametrize("voice,sub,speech,shown", [
    ("zh", "en", ZH, "Hello."),
    ("en", "zh", "Hello.", ZH),
    ("ja", "zh", JA, ZH),
    ("en", "ja", "Hello.", JA),
])
def test_two_languages_split(voice, sub, speech, shown):
    language.reset_for_tests(voice, sub)
    out = split_reply(f"[joy] {speech} |EN| {shown}", MK)   # a loose marker form too
    assert out == [{"speech": speech, "subtitle": shown}]
    assert all("EN" not in x["subtitle"] and "|" not in x["subtitle"] for x in out)


def test_line_without_marker_in_subtitle_language_is_shown_not_spoken():
    language.reset_for_tests("en", "zh")
    out = split_reply(f"[joy] Hello. {MK} {ZH}\n{ZH}", MK)
    assert out[1] == {"speech": "", "subtitle": ZH}
    language.reset_for_tests("ja", "en")  # the pre-LANG rule: plain ASCII line = English subtitle
    assert split_reply(f"{JA} {MK} Yes.\nPlain line.", MK)[1] == {"speech": "", "subtitle": "Plain line."}


# --- fixed lines ----------------------------------------------------------------------------------------

class FakeTranslator:
    def __init__(self):
        self.calls = []

    def __call__(self, text, lang):
        self.calls.append((text, lang))
        return {"zh": "\u597d\u7684{n0}" if "{n0}" in text else ZH, "ja": JA, "en": "Okay."}[lang]


@pytest.fixture
def translator(tmp_path):
    t = FakeTranslator()
    language.line_cache().configure(tmp_path / "line_translations.json")
    language.set_translator(t)
    yield t
    language.set_translator(None)
    language.line_cache().configure(None)


LINE = f"[neutral] {JA} {MK} Noted."


def test_fixed_line_unchanged_when_already_right(translator):
    language.reset_for_tests("ja", "en")
    language.set_translator(translator)
    assert language.localize_line(LINE, MK) == LINE and translator.calls == []


@pytest.mark.parametrize("voice,sub,want", [
    ("en", "en", "[neutral] Noted."),
    ("ja", "ja", f"[neutral] {JA}"),
    ("en", "ja", f"[neutral] Noted. {MK} {JA}"),
    ("zh", "en", f"[neutral] {ZH} {MK} Noted."),
    ("zh", "zh", f"[neutral] {ZH}"),
    ("ja", "zh", f"[neutral] {JA} {MK} {ZH}"),
])
def test_fixed_line_every_combination(translator, voice, sub, want):
    language.reset_for_tests(voice, sub)
    language.set_translator(translator)
    assert language.localize_line(LINE, MK) == want
    assert all(t[0] == "Noted." for t in translator.calls)   # translated from the English part


def test_fixed_line_translation_is_cached_with_numbers(translator, tmp_path):
    language.reset_for_tests("zh", "zh")
    language.line_cache().configure(tmp_path / "lt.json")
    language.set_translator(translator)
    a = language.localize_line(f"[neutral] {JA} {MK} Until 14:00.", MK)
    b = language.localize_line(f"[neutral] {JA} {MK} Until 16:30.", MK)
    assert a.endswith("14:00") and b.endswith("16:30") and len(translator.calls) == 1
    assert "{n0}" in (tmp_path / "lt.json").read_text()


def test_fixed_line_without_translator_falls_back_without_leak():
    language.reset_for_tests("zh", "zh")
    out = language.localize_line(LINE, MK)
    assert MK not in out and out == f"[neutral] {JA}"
    assert language.localize_line(LINE, MK, allow_call=False) == out


# --- route, theme, TTS ------------------------------------------------------------------------------------

def test_settings_route_and_events():
    language.reset_for_tests("zh", "zh")
    events = []
    svc = DialogueService("core", publish=lambda n, p: events.append((n, p)))
    pm = PluginManager(None, persona())
    svc.attach(None, pm)
    assert svc.set_language({})[0] == 400
    assert svc.set_language({"voice": "klingon"})[0] == 400
    code, body = svc.set_language({"voice": "zh", "subtitle": "en"})
    assert code == 200 and body["changed"] and body["voice"] == "zh" and body["subtitle"] == "en"
    names = [n for n, _ in events]
    assert names == ["language_changed", "plugin_changed"]
    assert events[1][1]["languages"] == {"voice": "zh", "subtitle": "en", "mono": False}
    assert svc.get_language()["subtitle"] == "en"
    events.clear()
    assert svc.set_language({"voice": "zh"})[1]["changed"] is False and events == []


def test_route_is_allowed_by_the_hub():
    from core.hub import ROUTES

    assert "settings/language" in ROUTES


def test_tts_gets_the_language_as_a_plain_parameter():
    got = []

    def with_kw(text, language=None):
        got.append((text, language))

    def without(text):
        got.append((text, "none"))

    with_language(with_kw, "a", "zh")
    with_language(without, "b", "zh")
    assert got == [("a", "zh"), ("b", "none")]


def test_backends_accept_language():
    import inspect

    from core.voice.tts import FishTTS, OpenAITTS

    for cls in (FishTTS, OpenAITTS):
        assert "language" in inspect.signature(cls.synth).parameters
    assert "language" in inspect.signature(FishTTS.stream).parameters


# --- Chinese voice commands do not depend on the language setting --------------------------------------

@pytest.mark.parametrize("voice,sub", [("zh", "zh"), ("en", "en"), ("ja", "zh"), ("en", "ja")])
def test_chinese_commands_whatever_the_setting(voice, sub):
    language.reset_for_tests(voice, sub)
    want = match_intent(ZH_STUDY)
    assert want is not None and "study" in json.dumps(want)
    end = match_intent(ZH_END)
    assert end is None or "exit" not in json.dumps(end)


def test_language_module_is_ascii():
    from pathlib import Path

    assert Path(language.__file__).read_text(encoding="utf-8").isascii()


def test_subtitle_rule_pins_languages_whatever_user_writes() -> None:
    from core.dialogue.context import SUBTITLE_RULES

    assert "whatever language the user writes in" in SUBTITLE_RULES
    assert "do not name a language" in SUBTITLE_RULES


def test_language_reminder_only_for_non_english_subtitle() -> None:
    from core import language
    from core.dialogue.context import DialogueContextBuilder

    class P:
        reply_language = "Japanese"
        subtitle_marker = "||EN||"
        subtitle_language = "English"
        single_language = False

    b = DialogueContextBuilder(lambda: P())
    assert b.language_reminder() == ""
    P.subtitle_language = language.NAMES["zh"]
    assert "write the subtitle after it in " + language.NAMES["zh"] in b.language_reminder()
    assert "speak Japanese before ||EN||" in b.language_reminder()


ZH_LONG = "\u732b\u7684\u8033\u6735\u6709\u5927\u7ea6\u4e09\u5341\u4e8c\u5757\u808c\u8089\u3002"
JA_LINE = "\u732b\u306e\u8033\u306b\u306f\u7b4b\u8089\u304c\u3042\u308b\u308f\u3002"


def _fake_translate(text: str, lang: str) -> str:
    return {"ja": JA_LINE, "en": "Cats have ear muscles.", "zh": ZH_LONG}[lang]


def test_fix_unit_wrong_speech_language_is_translated_and_original_kept_as_subtitle() -> None:
    from core import language

    prefs = language.LanguagePrefs(voice="ja", subtitle="zh")
    sp, sub = language.fix_unit(ZH_LONG, "Cats have ear muscles.", prefs, _fake_translate)
    assert (sp, sub) == (JA_LINE, ZH_LONG)


def test_fix_unit_right_pair_untouched_and_no_call() -> None:
    from core import language

    def boom(text: str, lang: str) -> str:
        raise AssertionError("no call expected")

    prefs = language.LanguagePrefs(voice="ja", subtitle="zh")
    assert language.fix_unit(JA_LINE, ZH_LONG, prefs, boom) == (JA_LINE, ZH_LONG)
    # a short kanji-only line is not sure enough to translate
    assert language.fix_unit("\u4e86\u89e3\u3002", ZH_LONG, prefs, boom) == ("\u4e86\u89e3\u3002", ZH_LONG)


def test_fix_unit_wrong_subtitle_and_mono() -> None:
    from core import language

    prefs = language.LanguagePrefs(voice="zh", subtitle="en")
    assert language.fix_unit(ZH_LONG, ZH_LONG, prefs, _fake_translate) == (ZH_LONG, "Cats have ear muscles.")
    mono = language.LanguagePrefs(voice="en", subtitle="en")
    assert language.fix_unit(ZH_LONG, ZH_LONG, mono, _fake_translate) == ("Cats have ear muscles.",) * 2
    assert language.fix_unit("Hi.", "Hi.", mono, None) == ("Hi.", "Hi.")
