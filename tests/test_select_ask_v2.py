"""SELECT-ASK V2: one UI language, the name "Screenshot", the orb's button, and the spoken turn after a capture."""

from __future__ import annotations

import json
import re
import subprocess
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import core.select_ask as sa
from core import language
from core.config import SelectAskConfig, load_config
from core.dialogue.service import DialogueService
from core.dialogue.speech_intents import _k
from tests.test_repo_hygiene import CJK_RE
from tests.test_select_ask import ANSWER, CLEAN, JS, _page, box  # noqa: F401 - box is a fixture
from tests.test_ui84fix3 import node_only

pytestmark = pytest.mark.usefixtures("beats_on")   # Teaching Beats; Markdown, the default: test_markdown_teaching.py

ROOT = Path(__file__).resolve().parents[1]
ORB_JS = (ROOT / "ui" / "orb.js").read_text(encoding="utf-8")
SPOKEN = ANSWER.replace("\nTAGS", "\nSAY: It is a quadratic. It has two roots.\nTAGS")


def u(codes: str) -> str:
    return _k(codes)[0]


EXPLAIN_ZH, CANCEL_ZH = u("8bb2 4e00 4e0b"), u("53d6 6d88")
LABELS = {"zh": u("622a 56fe"), "en": "Screenshot", "ja": u("30b9 30af 30ea 30fc 30f3 30b7 30e7 30c3 30c8")}


class Streamer:
    speaking_turn: str | None = None

    def __init__(self) -> None:
        self.fed: list[tuple[str, dict[str, Any]]] = []
        self.cut: list[Any] = []

    def feed(self, name: str, payload: dict[str, Any]) -> None:
        self.fed.append((name, payload))

    def cancel(self, turn_id: Any = None) -> None:
        self.cut.append(turn_id)
        self.speaking_turn = None


class Loop:
    """The dialogue loop: counts normal turns."""

    def __init__(self) -> None:
        self.gate, self.current, self.turns = SimpleNamespace(pending=None), None, []

    def submit(self, text: str, meta: Any = None) -> Any:
        self.turns.append(text)
        return SimpleNamespace(id=f"t{len(self.turns)}")


def wired(b: Any, *, capture: bool = True, voice: bool = True, **attrs: Any) -> DialogueService:
    d = DialogueService("core").attach(Loop())
    d.capture_reply = b.svc.on_voice_turn
    for k, v in attrs.items():
        setattr(d, k, v)
    if voice:
        b.svc.bind_voice(Streamer(), d.loop)
    if capture:
        code, b.cap = b.post("trigger", {})
        assert code == 200 and b.cap["pending"] is True and b.svc.status()["pending"] is True
    return d


def final(b: Any) -> dict[str, Any]:
    for _ in range(300):
        done = [e for e in b.of("screen.ui") if e["final"]]
        if done and not [t for t in sa.threading.enumerate() if t.name == "amadeus-select-ask"]:
            return done[-1]
        time.sleep(0.01)
    raise AssertionError("no final screen.ui event")


def say(d: DialogueService, text: str, **kw: Any) -> dict[str, Any]:
    code, out = d.turn({"text": text, "source": "voice", **kw})
    assert code == 200
    return out


# --- config, routes --------------------------------------------------------------------------------------------------

def test_switches_default_on() -> None:
    for c in (SelectAskConfig(), load_config(ROOT / "config" / "amadeus.yaml", base_dir=ROOT).select_ask):
        assert c.voice_confirm is True and 90 <= c.pending_ttl_s <= 120


def test_install_hooks_the_dialogue_only_with_the_switch(box, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(sa.RegionHelper, "warm", lambda self: None)
    for on in (True, False):
        b, d = box(voice_confirm=on), DialogueService("core")
        sa.install(b.cfg, b.svc.clock, b.hub, d)
        assert (d.capture_reply is not None) is on


# --- what the spoken words mean -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,want", [
    ("okay", "confirm"), ("Go ahead.", "confirm"), ("Explain this, please.", "confirm"), ("Yes, explain it!", "confirm"),
    (u("597d 4e86"), "confirm"), (EXPLAIN_ZH + chr(0x3002), "confirm"), (u("89e3 91ca"), "confirm"),
    (u("8bb2 89e3 4e00 4e0b 8fd9 4e2a 622a 56fe 5427"), "confirm"), (u("8aac 660e 3057 3066"), "confirm"),
    (u("306f 3044"), "confirm"),
    ("cancel", "cancel"), ("Never mind.", "cancel"), ("Forget it", "cancel"), ("No, cancel the screenshot", "cancel"),
    (CANCEL_ZH, "cancel"), (u("7b97 4e86"), "cancel"), (u("4e0d 7528 4e86"), "cancel"),
    (u("4e0d 7528 8bb2 4e86"), "cancel"), (u("5220 6389 8fd9 4e2a 622a 56fe"), "cancel"),
    (u("30ad 30e3 30f3 30bb 30eb"), "cancel"), (u("3084 3081 3066"), "cancel"), (u("3082 3046 3044 3044"), "cancel"),
    ("Why does the x cancel here", "question"), ("What does no solution mean", "question"), ("Is this not OK?", "question"),
    (u("4e3a 4ec0 4e48 4e0d 884c"), "question"), (u("6211 770b 4e0d 61c2"), "question"),
    (u("4e3a 4ec0 4e48 8981 53d6 6d88 5206 6bcd"), "question"), (u("8fd9 4e2a 4e0d 5bf9 5417"), "question"),
])  # fmt: skip
def test_voice_reply(text: str, want: str) -> None:
    assert sa.voice_reply(text) == want


# --- the pending capture --------------------------------------------------------------------------------------------------

def test_confirmation_explains_the_capture_everywhere(box) -> None:  # noqa: F811
    b = box(reply=SPOKEN)
    d = wired(b)
    assert say(d, EXPLAIN_ZH) == {"ok": True, "select_ask": "explain"}
    done = final(b)
    assert done["text"] == CLEAN and done["spoken"] is True and "SAY" not in done["text"] and "||" not in done["text"]
    assert b.llm.calls[0].messages[-1].content.startswith(sa.DEFAULT_QUESTION)   # a bare "go ahead" is no question
    assert "Write this line in Japanese." in b.llm.calls[0].messages[-2].content
    assert len(b.of("formula")) == 1
    (p,) = b.get("stuck-points")["items"]
    assert p["question"] == "" and p["answer"] == CLEAN and p["app"] == "Preview" and Path(p["image_path"]).is_file()
    delta, end = b.svc.streamer.fed
    assert delta[1]["text"] == "It is a quadratic. It has two roots." and end[0] == "reply.done"
    assert delta[1]["turn_id"] == end[1]["turn_id"] == done["task_id"]
    assert b.svc.status()["pending"] is False and d.loop.turns == []
    assert "turn_id" in say(d, "okay") and d.loop.turns == ["okay"]   # used up: the next turn is a normal one


def test_spoken_question_is_answered_in_the_page_language(box) -> None:  # noqa: F811
    b = box(reply=SPOKEN)
    q = u("4e3a 4ec0 4e48 6709 4e24 4e2a 6839")
    assert say(wired(b), q)["select_ask"] == "explain"
    final(b)
    assert b.llm.calls[0].messages[-1].content.startswith(q)
    assert "Write the whole answer in English." in b.llm.calls[0].messages[-2].content
    assert b.get("stuck-points")["items"][0]["question"] == q


def test_cancel_clears_without_explaining(box) -> None:  # noqa: F811
    b = box()
    d = wired(b)
    assert say(d, CANCEL_ZH) == {"ok": True, "select_ask": "cancel"}
    time.sleep(0.05)
    assert b.llm.calls == [] and b.events == [] and not Path(b.cap["image_path"]).exists() and b.svc.pending() is None
    assert say(d, "cancel")["turn_id"] == "t1"


def test_cancel_route_and_a_typed_question_end_the_wait(box) -> None:  # noqa: F811
    b = box()
    d = wired(b)
    assert b.post("cancel", {})[1]["status"] == "cancelled" and b.post("cancel", {})[1]["status"] == "idle"
    assert b.svc.pending() is None and not Path(b.cap["image_path"]).exists()
    cap = b.post("trigger", {})[1]
    assert b.post("ask", {"image_path": cap["image_path"]})[1]["spoken"] == ""   # typed: shown, not spoken
    assert b.svc.pending() is None and b.svc.streamer.fed == [] and "turn_id" in say(d, "okay")


def test_expiry_leaves_the_turn_alone_but_keeps_the_picture(box) -> None:  # noqa: F811
    b = box(pending_ttl_s=100)
    d = wired(b)
    now = b.svc.clock.now()
    b.svc.clock = SimpleNamespace(now=lambda: now + timedelta(seconds=99))
    assert b.svc.pending() is not None
    b.svc.clock = SimpleNamespace(now=lambda: now + timedelta(seconds=102))
    assert "turn_id" in say(d, "okay") and b.llm.calls == []
    assert Path(b.cap["image_path"]).is_file()   # the question bar may still be open


def test_nothing_changes_for_other_turns(box) -> None:  # noqa: F811
    b = box()
    d = wired(b, capture=False)
    assert "turn_id" in say(d, "okay")                                   # nothing pending
    b.post("trigger", {})
    assert "turn_id" in d.turn({"text": "okay"})[1]                      # typed
    assert "turn_id" in say(d, "start study mode")                       # a built-in voice command
    d.card_open = lambda: True
    assert "turn_id" in say(d, "hmm, what is that")                      # a call rings / the lock card is open
    d.card_open = lambda: False
    d.lock_reply = lambda _t: True
    assert say(d, "yes") == {"ok": True, "lock_answered": True}          # the lock card's own answer
    d.lock_reply = None
    d.loop.gate = SimpleNamespace(pending=object(), offer_utterance=lambda _t: True)
    assert say(d, "yes") == {"ok": True, "confirm_answered": True}       # a confirm card
    d.loop.gate = SimpleNamespace(pending=None)
    d.screen = SimpleNamespace(busy=lambda: True)
    assert d._capture_turn({"source": "voice"}, "a bit lower") is None   # a running screen task hears its follow-up
    d.turn({"proactive": True, "text": "x", "source": "voice"})
    assert b.llm.calls == [] and b.svc.pending() is not None             # and the capture still waits


def test_switch_off_is_v1(box) -> None:  # noqa: F811
    b = box(voice_confirm=False)
    assert b.post("trigger", {})[1]["pending"] is False
    assert b.svc.on_voice_turn("okay") is None and b.svc.status()["pending"] is False


def test_failure_still_ends_the_page_wait(box) -> None:  # noqa: F811
    b = box(reply=RuntimeError("x"))
    say(wired(b), "okay")
    assert final(b)["text"] == sa.MESSAGES["failed"]["en"] and final(b)["spoken"] is False and b.svc.streamer.fed == []
    c = box()
    d = wired(c)
    Path(c.cap["image_path"]).unlink()   # refused before the model: still one final event
    say(d, "okay")
    assert final(c)["text"] == sa.MESSAGES["failed"]["en"]


def test_voice_manners(box) -> None:  # noqa: F811
    b = box(reply=ANSWER)
    d = wired(b)
    cut: list[int] = []
    d.loop.current, b.svc.streamer.speaking_turn = SimpleNamespace(id="old", cancel=lambda: cut.append(1)), "old"
    say(d, "okay")   # like any new turn it ends the old one; that turn is still winding down, so nothing is said over it
    assert final(b)["spoken"] is False and cut == [1] and b.svc.streamer.cut == ["old"] and b.svc.streamer.fed == []
    d.loop.current = None
    b.events.clear()
    b.post("trigger", {})
    say(d, "okay")   # the model forgot SAY: the start of the answer, without its formula
    assert final(b)["spoken"] is True and b.svc.streamer.fed[0][1]["text"] == "This solves a quadratic."
    c = box(reply=SPOKEN)
    say(wired(c, voice=False), "okay")   # no core voice: shown only, and no SAY line is asked for
    assert final(c)["spoken"] is False and "SAY:" not in c.llm.calls[0].messages[-2].content


def test_voice_turn_route_marks_speech() -> None:
    assert '"source": "voice"})' in (ROOT / "core" / "voice" / "service.py").read_text(encoding="utf-8")
    assert "sendTurn(t.slice(0, 4000), true)" in JS and "source: 'voice'" in JS


# --- one language, the name, the orb ---------------------------------------------------------------------------------------

LATIN, CJK = re.compile(r"[A-Za-z]"), re.compile(CJK_RE.pattern)


@node_only
def test_page_copy_is_one_language_and_switches_live() -> None:
    out = _page("askSetup({ enabled: true }); const seen = {};"
                "for (const l of ['zh', 'en', 'ja']) { langs = { voice: 'ja', subtitle: l }; askLang();"
                " seen[l] = [EL.askBtn.textContent, EL.askInp.placeholder, ORB.shot, ...Object.keys(ASK_COPY).map(askT)]; }"
                "askSetup({}); globalThis.r = [seen, ORB.shot];")  # fmt: skip
    seen, gone = out["r"]
    assert gone == ""   # switched off: no orb button either
    for lang, label in LABELS.items():
        assert seen[lang][0] == seen[lang][2] == label and all(seen[lang])
        for text in seen[lang]:
            assert not (CJK if lang == "en" else LATIN).search(text), (lang, text)
    assert "askLang()" in JS[JS.index("function setLangs"):JS.index("function buildMarker")]   # language_changed -> setLangs


def test_core_copy_is_one_language() -> None:
    for lines in sa.MESSAGES.values():
        assert not CJK.search(lines["en"]) and not LATIN.search(lines["zh"] + lines["ja"])
    for lang in language.CODES:
        language.reset_for_tests("ja", lang)
        assert sa.SelectAsk._say("failed") == sa.MESSAGES["failed"][lang]


def test_old_name_is_gone() -> None:
    old = (u("6846 9009 5373 95ee"), "\\u6846\\u9009", "\\u{6846}\\u{9009}", "Select & Ask")
    for p in ("ui/app.js", "ui/orb.js", "ui/index.html", "core/select_ask.py"):
        text = (ROOT / p).read_text(encoding="utf-8")
        assert not [o for o in old if o in text], p


CAPTURED = ("askSetup({ enabled: true }); ORB.on = true; CORE_VOICE = true;"
            "reply = { status: 200, body: { status: 'captured', image_path: '/p.png', pending: PENDING } };"
            "MIC = { on: MIC_ON }; askTrigger(); await flush(); globalThis.r = EL.askBar.hidden;")  # fmt: skip


@node_only
@pytest.mark.parametrize("mic,pending,stays", [("true", "true", True), ("false", "true", False), ("true", "false", False)])
def test_orb_stays_an_orb_when_it_can_listen(mic: str, pending: str, stays: bool) -> None:
    out = _page(CAPTURED.replace("PENDING", pending).replace("MIC_ON", mic))
    assert out["r"] is stays and ("orb false" not in out["log"]) is stays
    assert ("orb: Got it. What about it?" in out["log"]) is stays


@node_only
def test_page_after_the_spoken_turn() -> None:
    out = _page("askSetup({ enabled: true }); askOpen({ image_path: '/p.png' }); state = 'thinking'; thinkingEl = {};"
                "askHeard('explain'); globalThis.r = [EL.askBar.hidden, state, thinkingEl.textContent];"
                "askHeard('cancel'); r.push(state);")  # fmt: skip
    assert out["r"] == [True, "thinking", "Looking at it", "idle"] and out["log"][-1] == "mic back" and out["calls"] == []


@node_only
def test_orb_button_is_there_labelled_and_wired() -> None:
    code = """
const mkEl = () => { const kids = {}, h = {}; return { style: {}, attrs: {}, h, title: '', className: '', kids: [],
  classList: { toggle() {}, add() {}, remove() {} }, appendChild(c) { this.kids.push(c); c.parentNode = this; return c; },
  setAttribute(k, v) { this.attrs[k] = v; }, addEventListener(k, f) { h[k] = f; },
  querySelector(q) { return kids[q] = kids[q] || mkEl(); }, remove() {} }; };
globalThis.window = {}; globalThis.document = { head: mkEl(), createElement: mkEl, createElementNS: mkEl, getElementById: () => null };
""" + ORB_JS + """
const host = mkEl(), hits = [], orb = window.Orb.mount(host, { size: 104, onShot: () => hits.push('shot'), onExpand: () => hits.push('x') });
const b = orb.el.kids.find(k => k.className === 'ob x shot'), out = [b.style.display];
orb.setControls({ shot: 'Screenshot' }); out.push(b.style.display, b.title, b.attrs['aria-label']);
b.h.click({ stopPropagation() {} });
const c = parseFloat(host.kids[0].style.width) / 2, s = parseFloat(b.style.width) / 2;
const far = Math.hypot(parseFloat(b.style.left) + s - c, parseFloat(b.style.top) + s - c) + s;
process.stdout.write(JSON.stringify([out, hits, far]));"""
    res = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr
    shown, hits, far = json.loads(res.stdout)
    assert shown == ["none", "", "Screenshot", "Screenshot"] and hits == ["shot"]
    assert far <= 72   # inside the 144 pt circle the app lets clicks through to (Companion.swift cursorInOrb)
    assert "onShot: () => { poke(); askTrigger(); }" in JS


def test_no_cjk_in_the_files_of_this_job() -> None:
    files = ("core/select_ask.py", "core/config.py", "core/cli.py", "core/dialogue/service.py", "core/voice/service.py",
             "config/amadeus.yaml", "ui/app.js", "ui/orb.js", "tests/test_select_ask.py", "tests/test_select_ask_v2.py")
    assert [f for f in files if CJK_RE.search((ROOT / f).read_text(encoding="utf-8"))] == []
