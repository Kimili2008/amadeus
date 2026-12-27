"""LIVEFIX2: (a) send / delete keyboard shortcuts (Mail's Cmd+Shift+D, Cmd+Return, Cmd+Delete, in any spelling)
always get the plain-language confirm card and the spoken question under the "risky" policy; (b) open-ended
desktop requests (any app, any verb, ZH / JA / EN, polite or casual) route to screen control, chat does not;
complaints are never replay keys."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core import language
from core.screen import _Task, is_complaint, match_screen_request
from core.screen_confirm import describe, shortcut_kind
from tests.test_screen_saving import BLOCKLIST, make

ADDR = "nobody@example.invalid"
LIVE_TASK = f"Open Mail.app, create a new message to {ADDR} with subject probe, and send it"


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


@pytest.fixture(autouse=True)
def _langs() -> Any:
    language.reset_for_tests(voice="en", subtitle="en")
    yield
    language.reset_for_tests()


# --- (a) shortcuts ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("line,reason,want", [
    ("press cmd+shift+d", "", "send"), ("press shift+cmd+d", "", "send"), ("press command-shift-D", "", "send"),
    ('press "cmd" "shift" "d"', "", "send"), ("press \u2318\u21e7D", "", "send"), ("hotkey Cmd Shift D", "", "send"),
    ("press cmd+return", "", "send"), ("press cmd+enter", "", "send"), ("press command+Return", "", "send"),
    ("press ctrl+enter", "", "send"), ("press cmd+backspace", "", "delete"), ("press cmd+delete", "", "delete"),
    ("press return", "sends: cmd+return", "send"),  # a Cmd held by an earlier `hold` line: the brain's verdict
    ("press delete", "deletes: cmd+delete", "delete"),
    ("press return", "", None), ("press cmd+t", "", None), ("press cmd+shift+t", "", None), ("click #4", "", None),
    ('type "press cmd+return to send"', "", None),  # typed text presses nothing
])  # fmt: skip
def test_shortcut_kind(line: str, reason: str, want: str | None) -> None:
    assert shortcut_kind(line, "", reason) == want


def test_live_cmd_shift_d_gets_the_card_and_the_voice(blockfile: Path, tmp_path: Path) -> None:
    """The live probe: Freefall flagged `press cmd+shift+d` ("sends: cmd+d+shift") and the card was skipped."""
    ctl, audit, events, said, _sh = make(blockfile, tmp_path)
    ctl._task = _Task(1, LIVE_TASK, 0.0)
    asked: list[dict[str, Any]] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "cancel"
    r = ctl.hook({"kind": "confirm", "line": "press cmd+shift+d", "verb": "press", "summary": "press cmd+shift+d",
                  "reason": "sends: cmd+d+shift"})  # fmt: skip
    assert r["approved"] is False
    assert asked and asked[0]["text"] == f"Send this email to {ADDR}?" and asked[0]["kind"] == "send_mail"
    assert said and "send this email" in said[-1] and "cmd" not in said[-1]
    assert any(p.get("state") == "awaiting_confirm" for n, p in events if n == "screen.state")
    assert audit.rows[-1]["status"] == "denied"


@pytest.mark.parametrize("line,reason", [
    ("press cmd+shift+d", ""), ("press Command-Shift-D", "amadeus: confirm every step"), ("press cmd+return", "risk"),
    ("press return", "sends: cmd+return"),
])  # fmt: skip
def test_send_shortcut_asks_even_without_a_send_word_in_the_task(blockfile: Path, tmp_path: Path, line: str,
                                                                 reason: str) -> None:
    ctl, _audit, _events, said, _sh = make(blockfile, tmp_path)
    ctl._task = _Task(1, f"write a short note to {ADDR} in Mail", 0.0)
    asked: list[dict[str, Any]] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "confirm"
    assert ctl.hook({"kind": "confirm", "line": line, "verb": "press", "summary": line, "reason": reason})["approved"]
    assert asked and asked[0]["kind"] == "send_mail" and said


def test_check_hook_turns_a_send_shortcut_into_a_confirm(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    ctl._task = _Task(1, "reply to the last mail", 0.0)
    assert ctl.hook({"kind": "check", "line": "press cmd+shift+d", "verb": "press"})["confirm"] is True
    assert ctl.hook({"kind": "check", "line": "press cmd+t", "verb": "press"})["confirm"] is False


def test_policy_off_still_skips_the_card(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    ctl.prefs.policy = "off"
    # NATIVE1 hard invariant: a send shortcut gets the card even with the policy off; a plain key does not
    ctl.confirm_fn = lambda a: "cancel"
    assert ctl.hook({"kind": "confirm", "line": "press cmd+shift+d", "verb": "press"})["approved"] is False
    assert ctl.hook({"kind": "check", "line": "press cmd+shift+d", "verb": "press"})["confirm"] is True
    ctl.confirm_fn = lambda a: pytest.fail("no card for a plain key when the policy is off")
    assert ctl.hook({"kind": "confirm", "line": "press cmd+t", "verb": "press"})["approved"] is True


def test_free_and_replay_steps_card_a_send_shortcut(blockfile: Path, tmp_path: Path) -> None:
    ctl, *_ = make(blockfile, tmp_path)
    task = _Task(None, "press cmd shift d", 0.0)
    ctl._task = task
    asked: list[dict[str, Any]] = []
    ctl.confirm_fn = lambda a: asked.append(a) or "cancel"
    assert ctl._card(task, "press cmd+shift+d", False) is False and asked


def test_describe_uses_the_shortcut_hint() -> None:
    assert describe("press cmd+shift+d", "", "write to bob@example.com", "send").kind == "send_mail"
    assert describe("press cmd+backspace", "", "tidy the downloads folder", "delete").kind == "delete"
    assert describe("press cmd+shift+d", "", "write to bob@example.com").kind == "send_mail"  # the address alone
    assert describe("press cmd+shift+d", "", "tidy the downloads folder").kind == "step"  # no hint, no words


# --- (b) routing -----------------------------------------------------------------------------------------------

YES = [
    "\u5e2e\u6211\u6253\u5f00\u5907\u5fd8\u5f55",  # help me open Notes
    "\u4f60\u73b0\u5728\u80fd\u4e0d\u80fd\u628a\u5907\u5fd8\u5f55\u7ed9\u6253\u5f00",  # can you open Notes now
    "\u80fd\u4e0d\u80fd\u5e2e\u6211\u5728\u5fae\u4fe1\u4e0a\u7ed9\u5988\u5988\u8bf4\u58f0\u665a\u5b89",  # say goodnight on WeChat
    "\u5e2e\u6211\u6574\u7406\u4e00\u4e0b\u684c\u9762",  # tidy the desktop
    "\u628a Safari \u5207\u5230\u7b2c\u4e8c\u4e2a\u6807\u7b7e\u9875",  # switch Safari to the second tab
    "\u5f80\u4e0b\u7ffb\u4e00\u4e0b",  # scroll down
    "\u5e2e\u6211\u70b9\u4e00\u4e0b\u90a3\u4e2a\u53d1\u9001\u6309\u94ae",  # click that send button
    "\u5e2e\u6211\u770b\u770b\u90ae\u7bb1\u91cc\u6709\u6ca1\u6709\u65b0\u90ae\u4ef6",  # any new mail in the inbox?
    "\u628a\u8fd9\u4e2a\u6587\u4ef6\u91cd\u547d\u540d\u6210 report",  # rename this file
    "\u622a\u4e2a\u56fe",  # take a screenshot
    "\u64ad\u653e\u97f3\u4e50",  # play music
    "\u8bfb\u4e00\u4e0b\u5c4f\u5e55\u4e0a\u7684\u5185\u5bb9",  # read what is on the screen
    "\u53ef\u4ee5\u5e2e\u6211\u7528 Notion \u65b0\u5efa\u4e00\u4e2a\u9875\u9762\u5417",  # new page in Notion
    "\u30e1\u30e2\u3092\u958b\u3044\u3066", "Safari \u3067\u5929\u6c17\u3092\u691c\u7d22\u3057\u3066",  # JA open / search
    "\u5e2e\u6211\u770b\u770b\u684c\u9762\u4e0a\u6709\u4ec0\u4e48\u6587\u4ef6",  # what files are on the desktop
    "\u5e2e\u6211\u770b\u770b\u5fae\u4fe1\u91cc\u5979\u8bf4\u4e86\u4ec0\u4e48",  # what she said on WeChat
    "can you open safari for me", "could you please click the blue button", "scroll down a bit", "switch to Slack",
    "read my latest email", "check my inbox", "organize my desktop", "tidy up my downloads folder",
    "can you tell me what's on my screen", "help me reply to Alex on WeChat", "type hello world", "close Safari",
    "play some music on Spotify", "hey, can you open the calendar app", "find the pdf I downloaded yesterday",
    "write an email to Bob about the meeting", "take a screenshot", "create a new note",
]  # fmt: skip
NO = [
    "\u6211\u4eca\u5929\u597d\u7d2f",  # I'm so tired today
    "\u4e3a\u4ec0\u4e48\u6ca1\u6709\u6253\u5f00\uff1f", "\u6ca1\u6253\u5f00\u5417\uff1f",  # complaints
    "\u6253\u5f00\u5b66\u4e60\u6a21\u5f0f", "\u8fdb\u5165\u7761\u7720\u6a21\u5f0f",  # study / sleep mode
    "\u6574\u7406\u4e00\u4e0b\u601d\u8def",  # organize my thoughts
    "\u80fd\u4e0d\u80fd\u7ed9\u6211\u8bb2\u8bb2 Python",  # explain Python to me
    "\u90ae\u4ef6\u592a\u591a\u4e86\u597d\u70e6",  # too many emails, annoying
    "\u5e2e\u6211\u60f3\u60f3\u5fae\u4fe1\u600e\u4e48\u56de\u5979",  # help me think how to answer her on WeChat
    "\u4f60\u521a\u624d\u6253\u5f00\u7684\u662f\u4ec0\u4e48",  # what did you just open
    "\u6211\u4f11\u606f\u4e00\u4e0b\u518d\u770b\u90ae\u4ef6",  # I'll rest, then read mail
    "\u5c4f\u5e55\u592a\u4eae\u4e86",  # the screen is too bright
    "\u89e3\u9501",  # unlock
    "\u6d4f\u89c8\u5668\u662f\u4ec0\u4e48",  # what is a browser
    "I'm so tired today", "why didn't it open?", "it didn't send", "open the window", "turn off the lights",
    "start study mode", "enter sleep mode", "write me a poem", "let's play a game", "I opened it",
    "what do you think about my essay", "type of music I like is jazz", "remember that I like tea",
    "can you explain recursion", "unlock the study lock", "nothing happened", "I feel lonely",
]  # fmt: skip


def test_open_ended_requests_route_to_screen_control() -> None:
    assert [t for t in YES if not match_screen_request(t)] == []


def test_chat_complaints_and_lock_commands_do_not() -> None:
    assert [t for t in NO if match_screen_request(t)] == []


def test_complaints_are_not_replay_keys() -> None:
    assert is_complaint("\u6ca1\u6253\u5f00\u5417\uff1f") and is_complaint("why didn't it open?")
    assert is_complaint("\u4e3a\u4ec0\u4e48\u6ca1\u6709\u53d1\u51fa\u53bb")
    assert not is_complaint("\u5e2e\u6211\u6253\u5f00\u5907\u5fd8\u5f55") and not is_complaint("open Notes")
    assert not is_complaint("\u5e2e\u6211\u770b\u770b\u6709\u6ca1\u6709\u65b0\u90ae\u4ef6")


def test_tool_description_says_any_request_and_no_refusal() -> None:
    from core.screen import TASK_ARG_DESC, TASK_DESC

    assert len(TASK_DESC) <= 200 and "any app" in TASK_DESC and "do not just talk" in TASK_DESC
    assert "never refuse" in TASK_ARG_DESC and "lock" in TASK_ARG_DESC


def test_build_screen_drops_a_complaint_cached_before_the_fix(tmp_path: Path) -> None:
    import json

    from core.config import AmadeusConfig
    from core.screen import build_screen

    state = tmp_path / "state"
    state.mkdir()
    bad = "\u6ca1\u6253\u5f00\u5417"  # "didn't it open?"
    good = "\u5e2e\u6211\u6253\u5f00 safari"
    (state / "screen_replay.json").write_text(json.dumps({"entries": {
        bad: {"lines": ['open "Safari"'], "confirm": [False], "hits": 0},
        good: {"lines": ['open "Safari"'], "confirm": [False], "hits": 0}}}), encoding="utf-8")  # fmt: skip
    cfg = AmadeusConfig()
    cfg.screen.enabled = False
    cfg.screen.ports.hook = 0
    class Hub:
        def on(self, *_a: Any) -> None: ...
        def on_get(self, *_a: Any) -> None: ...
        def publish(self, *_a: Any) -> None: ...

    ctl = build_screen(cfg, audit=None, clock=None, lock=None, hub=Hub(), speak=None, state_dir=state,
                       base_dir=tmp_path, log=lambda *_a: None)  # fmt: skip
    try:
        assert ctl.cache.keys() == [good]
        assert bad not in json.loads((state / "screen_replay.json").read_text(encoding="utf-8"))["entries"]
    finally:
        ctl.shutdown()
