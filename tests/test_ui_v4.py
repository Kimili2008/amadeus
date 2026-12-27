"""UI v4: the tone setting, the review and picture routes, how the derivation column cuts a reply, and what is gone."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core import tone
from core.dialogue.service import DialogueService
from core.hub import Hub
from tests.test_select_ask import box, png  # noqa: F401 - box is a fixture
from tests.test_ui84fix3 import _between, node_only

ROOT = Path(__file__).resolve().parents[1]
JS, HTML, CSS = ((ROOT / "ui" / n).read_text(encoding="utf-8") for n in ("app.js", "index.html", "app.css"))


@pytest.fixture(autouse=True)
def _default_tone():
    yield
    tone.configure(None)


# --- tone ------------------------------------------------------------------------------------------------------------

def test_tone_is_kept_and_unknown_values_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "state" / "tone.json"
    pref = tone.configure(path)
    assert (pref.value, pref.line()) == ("natural", "")
    assert pref.set("warm") is True and pref.set("warm") is False
    assert tone.TonePref(path).value == "warm" and "warm" in pref.line()
    with pytest.raises(ValueError):
        pref.set("rude")
    path.write_text('{"tone": "rude"}', encoding="utf-8")
    assert tone.TonePref(path).value == "natural"


def test_tone_routes(tmp_path: Path) -> None:
    tone.configure(tmp_path / "tone.json")
    hub = Hub(0)
    DialogueService("core").register(hub)
    code, got = hub._get("settings/tone")
    assert code == 200 and got["tone"] == "natural" and got["options"] == ["natural", "warm", "direct"]
    assert hub._post("settings/tone", {"tone": "direct"})[0] == 200 and tone.current().value == "direct"
    assert hub._post("settings/tone", {"tone": "x"})[0] == 400 and tone.current().value == "direct"


# --- saved questions ---------------------------------------------------------------------------------------------------

def test_reviewed_questions_leave_the_waiting_list(box, tmp_path: Path) -> None:  # noqa: F811
    b = box()
    _, cap = b.post("trigger", {"image": str(png(tmp_path / "a.png"))})
    assert b.post("ask", {"image_path": cap["image_path"], "question": "Why?"})[0] == 200
    [item] = b.get("stuck-points?status=new")["items"]
    review = lambda body: b.hub._post("api/stuck-points/review", body)[0]  # noqa: E731
    assert review({"id": "nope", "status": "reviewed"}) == 404 and review({"status": "reviewed"}) == 400
    assert review({"id": item["id"], "status": "gone"}) == 400
    assert review({"id": item["id"], "status": "reviewed"}) == 200
    assert b.get("stuck-points?status=new")["items"] == [] and len(b.get("stuck-points")["items"]) == 1


def test_picture_route_reads_captures_only(box, tmp_path: Path) -> None:  # noqa: F811
    b = box()
    _, cap = b.post("trigger", {"image": str(png(tmp_path / "a.png"))})
    name = Path(cap["image_path"]).name
    assert b.get("select-ask/image?name=" + name)["src"] == "data:image/jpeg;base64,SlBFRw=="
    secret = png(Path(cap["image_path"]).parent.parent / "secret.png")
    (Path(cap["image_path"]).parent / "link.png").symlink_to(secret)
    for bad in ("../secret.png", "%2e%2e%2fsecret.png", str(secret), "link.png", "", "."):
        assert b.get("select-ask/image?name=" + bad)["src"] is None, bad


# --- the page --------------------------------------------------------------------------------------------------------

def _derive(steps: list[dict[str, Any]], text: str, fn: str = "derive") -> Any:
    code = ("const PENDING = 'pending';\n" + _between(JS, "  const MATH = ", "  const MATHY") + _between(JS, "  const EQ = ", "  function onceMath(")
            + _between(JS, "  const tidy = ", "  function drawPanel(")
            + f"process.stdout.write(JSON.stringify({fn}({json.dumps(steps)},{json.dumps(text)})));")
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@node_only
def test_column_steps_are_the_replys_own_words() -> None:
    text = ("The equation is \\(s^2 + a = 0\\). its roots, for real \\(a\\):\n$$s = \\pm\\sqrt{-a}$$\nSo the sign of \\(a\\) decides.")
    got = _derive([{"tex": "s^2 + a = 0"}, {"tex": "a"}, {"tex": "s = \\pm\\sqrt{-a}"}], text)
    assert got == [{"cap": "The equation is", "tex": "s^2 + a = 0"}, {"cap": "Its roots, for real \\(a\\)", "tex": "s = \\pm\\sqrt{-a}"},
                   {"cap": "So the sign of \\(a\\) decides.", "tex": ""}]


@node_only
def test_column_without_matching_text_or_with_titles() -> None:
    assert _derive([{"tex": "a = b"}], "No formula here.") == [{"cap": "", "tex": "a = b"}]
    assert _derive([{"sec": "Start"}, {"tex": "a = b"}, {"tex": "b = c"}], "\\(a = b\\)") == [
        {"cap": "Start", "tex": "a = b"}, {"cap": "", "tex": "b = c"}]
    assert _derive([{"tex": "x"}], "") == [{"cap": "", "tex": "x"}]  # only a symbol: still shown


AB = [{"tex": "a = b"}, {"tex": "b = c^2"}]


@node_only
@pytest.mark.parametrize(("text", "lead", "words"), [
    # the opening prose is the short answer (one paragraph, or the sentences before the first formula's own)
    ("It falls as \\(a\\) grows. Start with \\(a = b\\). Then \\(b = c^2\\). So it falls.",
     "It falls as \\(a\\) grows.", ["Start with", "Then", "So it falls."]),
    ("Damping sets it.\n\n1. Take a look.\n2. Write $$a = b$$\n3. Then $$b = c^2$$", "Damping sets it.", ["1. Take a look.\n2. Write", "Then"]),
    # no opening prose: the closing prose is
    ("The law is \\(a = b\\), so \\(b = c^2\\), where \\(c\\) is a speed. It grows fast.", "It grows fast.",
     ["The law is", "So", "Where \\(c\\) is a speed."]),
    ("1. Write it. Use $$a = b$$\n2. Then $$b = c^2$$", "The derivation is shown on the right.", ["Write it. Use", "Then"]),
    # one formula is no derivation: the words stay in the chat, the formula goes to the column
    ("The law is \\(a = b\\). It is old.", None, [""]),
])
def test_an_answer_is_split_between_chat_and_column_never_copied(text: str, lead: str | None, words: list[str]) -> None:
    steps = [s for s in AB if s["tex"] in text]
    got = _derive(steps, text, "share")
    assert got["lead"] == lead and [s["cap"].removeprefix("1. ") for s in got["items"]] == [w.removeprefix("1. ") for w in words]
    assert [s["tex"] for s in got["items"] if s["tex"]] == [s["tex"] for s in steps]
    if lead:
        assert not any(lead in s["cap"] for s in got["items"])


def test_the_chat_is_whole_again_when_the_column_does_not_show_the_steps() -> None:
    sync = _between(JS, "  function syncPane()", "  function redraw(")
    assert "atSide()" in sync and "panel.shown.has(s) && s.tex.length <= 400" in sync
    assert "syncPane();" in _between(JS, "  function drawPanel()", "  function inlineAgain(")
    assert "syncPane();" in _between(JS, "  function layout(now)", "  // ---- A2 Ink Orrery")


def test_the_old_drawer_is_gone() -> None:
    assert not re.search(r"drawer", HTML + CSS, re.I) and "closeDrawer" not in JS and "openDrawer" not in JS
    for i in set(re.findall(r"\$\('([\w-]+)'\)", JS)):
        assert f'id="{i}"' in HTML, i


def test_preview_is_silent_and_hear_is_the_only_sound() -> None:
    board = "say: (t, task) => { if (!CORE_VOICE || !PREF.speak) return false; OB.say++; postJSON('/voice/say'"      # the Open Board's tutor, only with speech on
    assert JS.count(board) == 1 and JS.count("'/voice/say'") == 2 and "'/voice/say'" in _between(JS, "  hear.addEventListener(", "  function openSettings(")
    assert "/voice/" not in _between(JS, "  function drawPreview(", "  function drawLangs(")


def test_the_page_never_asks_the_app_for_a_wider_window() -> None:
    kinds = set(re.findall(r"bridge\(\{ type: '(\w+)'", JS))
    assert kinds <= {"state", "orb", "orbSub", "orbMove", "mic", "micState", "mouth", "cam", "ui", "selectAsk", "returnFocus", "language"}
