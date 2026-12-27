"""CONFIRM: screen-control confirm in plain language. The card sentence follows the subtitle language, the spoken
question the voice language; the raw step (`click #4 (button "Send")`) is never shown; spoken yes / no answers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core import language
from core.screen import _Task
from core.screen_confirm import Plain, card_text, describe, spoken_line
from core.tools.permissions import match_confirm_keyword
from tests.test_screen_saving import BLOCKLIST, make

ROOT = Path(__file__).resolve().parents[1]
SEND_TASK = "\u7528\u90ae\u4ef6\u7ed9 nobody@example.invalid \u53d1\u4e00\u5c01\u90ae\u4ef6\uff0c\u4e3b\u9898\u5199 probe\uff0c\u7136\u540e\u53d1\u9001"
ADDR = "nobody@example.invalid"


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


@pytest.fixture(autouse=True)
def _langs() -> Any:
    yield
    language.reset_for_tests()


# --- describe ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("line,summary,task,kind,target", [
    ('type "nobody@example.invalid\\n"', "", SEND_TASK, "send_mail", ADDR),
    ("click #4", 'click #4 (button "Send")', "email bob@example.com about lunch", "send_mail", "bob@example.com"),
    ("click #2", 'click #2 (button "Delete")', 'delete the note "Groceries"', "delete", "Groceries"),
    ("click #6", 'click #6 (button "Delete") on row "Old draft"', "clean up mail", "delete", "Old draft"),
    ("click #9", "Pay \u00a312.50", "pay the invoice", "pay", "\u00a312.50"),
    ("click #3", 'click #3 (button "Place order")', "buy the blue kettle", "buy", None),
    ("press return", "", "\u5220\u9664\u300c\u65e7\u7b14\u8bb0\u300d", "delete", "\u65e7\u7b14\u8bb0"),
    ("click #5", "click #5", "tidy the desktop", "step", None),
])  # fmt: skip
def test_describe(line: str, summary: str, task: str, kind: str, target: str | None) -> None:
    assert describe(line.replace("\\n", "\n"), summary, task) == Plain(kind, target)


def test_card_text_in_three_languages() -> None:
    p = describe('type "nobody@example.invalid\n"', "", SEND_TASK)
    assert card_text(p, "zh") == f"\u8981\u53d1\u9001\u8fd9\u5c01\u90ae\u4ef6\u7ed9 {ADDR} \u5417\uff1f"
    assert card_text(p, "en") == f"Send this email to {ADDR}?"
    assert card_text(p, "ja") == f"{ADDR} \u306b\u3053\u306e\u30e1\u30fc\u30eb\u3092\u9001\u4fe1\u3057\u307e\u3059\u304b\uff1f"
    assert card_text(describe("press return", "", "\u5220\u9664\u300c\u65e7\u7b14\u8bb0\u300d"), "zh") == "\u8981\u5220\u9664\u65e7\u7b14\u8bb0\u5417\uff1f"
    assert card_text(Plain("step", None), "en") == "Go ahead with this step?"


@pytest.mark.parametrize("summary", ['click #4 (button "Send")', 'click #7 (link "Continue")', "press cmd+return"])
def test_card_never_shows_the_raw_step(summary: str) -> None:
    for lang in ("zh", "en", "ja"):
        t = card_text(describe("click #4", summary, "do it"), lang)
        assert "#" not in t and "click" not in t.lower() and "button" not in t.lower()


def test_spoken_line_follows_both_languages() -> None:
    p = describe('type "x\n"', "", SEND_TASK)
    two = spoken_line(p, "ja", "en")
    assert two.startswith("[neutral] ") and two.endswith(f"||EN|| Send this email to {ADDR}?")
    assert "\u30e1\u30fc\u30eb" in two.split("||EN||")[0]
    assert spoken_line(p, "zh", "zh") == f"[neutral] \u8fd9\u5c01\u90ae\u4ef6\u8981\u53d1\u7ed9 {ADDR}\uff0c\u53ef\u4ee5\u5417\uff1f"
    assert "||EN||" not in spoken_line(p, "en", "en")


# --- the controller --------------------------------------------------------------------------------------------


def test_confirm_card_and_voice_use_the_settings(blockfile: Path, tmp_path: Path) -> None:
    language.reset_for_tests(voice="ja", subtitle="zh")
    ctl, audit, events, said, _sh = make(blockfile, tmp_path)
    ctl._task = _Task(1, SEND_TASK, 0.0)  # the running task's words give the recipient
    asked: list[dict[str, Any]] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "cancel"
    r = ctl.hook({"kind": "confirm", "line": 'type "nobody@example.invalid\n"', "verb": "type",
                  "summary": 'click #4 (button "Send")', "reason": "risk"})  # fmt: skip
    assert r["approved"] is False
    assert asked[0]["text"] == f"\u8981\u53d1\u9001\u8fd9\u5c01\u90ae\u4ef6\u7ed9 {ADDR} \u5417\uff1f" and asked[0]["lang"] == "zh"
    assert said == [spoken_line(Plain("send_mail", ADDR), "ja", "zh")]
    shown = [p for n, p in events if n == "screen.state" and p.get("state") == "awaiting_confirm"]
    assert shown and shown[-1]["action"] == asked[0]["text"]
    assert audit.rows[-1]["status"] == "denied"


# --- spoken answers --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text,want", [
    ("\u53ef\u4ee5", "confirm"), ("\u53ef\u4ee5\u554a", "confirm"), ("\u884c", "confirm"), ("\u597d\u7684", "confirm"), ("\u3044\u3044\u3088", "confirm"),
    ("\u306f\u3044", "confirm"), ("yes", "confirm"),
    ("\u4e0d\u53ef\u4ee5", "cancel"), ("\u4e0d\u884c", "cancel"), ("\u3044\u3044\u3048", "cancel"), ("\u30c0\u30e1", "cancel"), ("no", "cancel"),
])  # fmt: skip
def test_spoken_answers(text: str, want: str) -> None:
    assert match_confirm_keyword(text) == want


# --- the page --------------------------------------------------------------------------------------------------


def test_page_shows_plain_text_and_the_question_mark() -> None:
    js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "ui" / "app.css").read_text(encoding="utf-8")
    assert "scrAskText(a.kind === 'local' ? a.action : a.text)" in js and "String(a.action)" not in js  # AMA-62 local cards
    assert ".orbw.ask::before{content:'?'" in css
    assert "prefers-reduced-motion:reduce){.orbw.ask::before{animation:none" in css
