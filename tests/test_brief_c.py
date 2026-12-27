"""BRIEF-C: Freefall's overlay is hidden by default, and what a screen task says (progress, question, result, formula,
confirm) goes out on Amadeus's own UI channel (SSE screen.ui / formula) and is shown by ui/app.js."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from core import language, screen_ui
from core.config import ScreenConfig, load_config
from core.screen import ScreenController, ScreenSupervisor, _Task
from tests.test_screen_saving import BLOCKLIST, make
from tests.test_ui84fix3 import FAKE_DOM, JS, _between, node_only

ROOT = Path(__file__).resolve().parents[1]
TEX = "The result is $$E = mc^2$$ as shown."


@pytest.fixture
def blockfile(tmp_path: Path) -> Path:
    p = tmp_path / "blocklist.yaml"
    p.write_text(BLOCKLIST, encoding="utf-8")
    return p


@pytest.fixture(autouse=True)
def _langs() -> Any:
    language.reset_for_tests(voice="ja", subtitle="en")
    yield
    language.reset_for_tests()


def ui(events: list, kind: str | None = None) -> list[dict[str, Any]]:
    return [p for n, p in events if n == "screen.ui" and kind in (None, p["kind"])]


def tex(events: list) -> list[dict[str, Any]]:
    return [p for n, p in events if n == "formula"]


def running(ctl: ScreenController, text: str = "do the job") -> _Task:
    t = _Task(7, text, time.monotonic())
    t.via = "model"
    ctl._task = t
    return t


# --- part 1: the overlay switch --------------------------------------------------------------------------------


def test_switch_is_on_by_default_and_in_the_shipped_config() -> None:
    assert ScreenConfig().ui.hide_freefall_overlay is True
    assert load_config(ROOT / "config" / "amadeus.yaml", base_dir=ROOT).screen.ui.hide_freefall_overlay is True


@pytest.mark.parametrize("hide", [True, False])
def test_switch_reaches_the_client_command_line(tmp_path: Path, hide: bool) -> None:
    cfg = ScreenConfig(ui={"hide_freefall_overlay": hide}, vendor_dir=str(tmp_path))
    sup = ScreenController(cfg, audit=None, clock=None, base_dir=tmp_path).supervisor
    assert isinstance(sup, ScreenSupervisor) and sup.overlay is True
    sup.mode = "guide"
    assert ("--overlay" in sup._client_argv(None)) is not hide
    sup.mode, sup.live = "drive", "gemini-live:x"  # auto mode with a Gemini key: this is what put the HUD on screen
    argv = sup._client_argv(None)
    assert ("--overlay" in argv) is not hide
    assert "--live" in argv and "--drive-consent" in argv  # execution is untouched


# --- part 2: the core's events ---------------------------------------------------------------------------------


def test_progress_is_plain_words_without_typed_text_or_addresses(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, events, _s, _sh = make(blockfile, tmp_path)
    running(ctl)
    for verb, line in (("open", 'open "Notes"'), ("open", 'open "https://example.org/x?q=private"'),
                       ("type", 'type "my secret words"'), ("el_click", "click #4"), ("done", 'done "ok"')):
        ctl.hook({"kind": "acting", "verb": verb, "line": line})
    assert [p["text"] for p in ui(events)] == ["Opening Notes", "Opening example.org", "Typing", "Clicking"]
    assert all(p["kind"] == "progress" and p["task_id"] == 7 and not p["final"] for p in ui(events))
    assert screen_ui.progress_text(lang="zh") == "\u6b63\u5728\u770b\u5c4f\u5e55"


def test_free_path_task_reports_progress_and_result(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, events, _s, _sh = make(blockfile, tmp_path)
    assert ctl.run_task("open Notes")["via"] == "free"
    assert [(p["kind"], p["text"]) for p in ui(events)] == [("progress", "Opening Notes"), ("result", "Done.")]


def test_question_is_shown_and_stays_the_last_word(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, events, said, _sh = make(blockfile, tmp_path)
    t = running(ctl)
    ctl.hook({"kind": "say", "text": "Which account?"})
    ctl.hook({"kind": "outcome", "task_id": 7, "status": "asked", "said": "Which account?"})
    ctl._end_from_brain(t, "done", "asked")
    q = ui(events)
    assert [(p["kind"], p["text"], p["final"]) for p in q] == [
        ("question", "Which account?", False), ("question", "Which account?", True)]
    assert said == ["[neutral] Which account?"]


@pytest.mark.parametrize("verified", [0.9, None])
def test_result_with_latex_opens_the_drawer_and_is_honest(blockfile: Path, tmp_path: Path, verified: Any) -> None:
    ctl, _a, events, _s, _sh = make(blockfile, tmp_path)
    t = running(ctl)
    ctl.hook({"kind": "outcome", "task_id": 7, "status": "done" if verified else "unverified", "summary": TEX,
              "verified_p": verified})
    ctl._end_from_brain(t, "done", "x")
    (r,) = ui(events, "result")
    assert r["final"] and not r["spoken"] and TEX in r["text"]
    assert ("couldn't confirm" in r["text"]) is (verified is None)
    (f,) = tex(events)
    assert f["steps"] == [{"tex": "E = mc^2"}] and f["source"] == "screen" and f["turn_id"] == "screen-7"


@pytest.mark.parametrize("state,reason,want", [("error", None, ["That didn't work."]), ("error", "stopped", [])])
def test_failure_line_but_nothing_after_a_stop(blockfile: Path, tmp_path: Path, state: str, reason: Any,
                                               want: list[str]) -> None:
    ctl, _a, events, _s, _sh = make(blockfile, tmp_path)
    t = running(ctl)
    t.stop_reason = reason
    ctl._finish(t, state, "some internal reason")
    assert [p["text"] for p in ui(events, "result")] == want


def test_confirm_prompt_is_on_the_channel_and_answers_still_work(blockfile: Path, tmp_path: Path) -> None:
    ctl, _a, events, _s, _sh = make(blockfile, tmp_path)
    running(ctl, 'delete the note "Groceries"')
    ctl.confirm_fn = lambda a: "confirm"
    r = ctl.hook({"kind": "confirm", "line": "click #2", "verb": "click", "summary": 'click #2 (button "Delete")'})
    assert r["approved"] is True
    assert [(p["kind"], p["text"]) for p in ui(events)] == [("confirm", "Delete Groceries?"), ("progress", "Clicking")]


def test_text_cards_and_live_words_move_to_amadeus_only_when_hidden(blockfile: Path, tmp_path: Path) -> None:
    for hide in (True, False):
        ctl, _a, events, _s, _sh = make(blockfile, tmp_path / str(hide), ui={"hide_freefall_overlay": hide})
        ctl.live.set(True, "fake", "fake:fixture")
        ctl.hook({"kind": "live", "text": "Here it is."})
        running(ctl)
        ctl.hook({"kind": "live", "text": "Done!"})  # a running task reports its own, checked result
        ctl.hook({"kind": "acting", "verb": "el_answer", "line": 'answer #3 "So $$\\frac{a}{b} = c$$"'})
        assert [p["text"] for p in ui(events)] == (["Here it is.", "So $$\\frac{a}{b} = c$$"] if hide else [])
        assert [f["steps"][0]["tex"] for f in tex(events)] == (["\\frac{a}{b} = c"] if hide else [])


def test_mcp_reply_is_parsed_unless_raw_is_asked_for() -> None:
    """Brief A's `raw` flag was overwritten by the reply body: every call came back as a content list, so a task had
    no id and never ended."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from core.screen import MCPClient

    content = [{"type": "text", "text": '{"task_id": 3}'}]
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": content}}).encode()

    class H(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a: Any) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        mcp = MCPClient(f"http://127.0.0.1:{srv.server_port}/mcp", "t")
        assert mcp.call("freefall_run_task") == {"task_id": 3}
        assert mcp.call("freefall_observe", raw=True) == content
    finally:
        srv.shutdown()
        srv.server_close()


# --- part 2: the page ------------------------------------------------------------------------------------------


def _page(steps: list[list]) -> list[dict[str, Any]]:
    """Runs the real screen-card code of app.js on a fake DOM; returns the bridge messages and the card after steps."""
    code = (FAKE_DOM + "const RAF = null; let state = 'idle'; const out = [];\n"
            "const EMBED = true, CSSX = new Set();\n"
            "const mk = () => { const n = new N(); n.classList2 = new Set(); Object.defineProperty(n, 'classList', { value: {"
            " toggle: (c, v) => { v ? n.classList2.add(c) : n.classList2.delete(c); }, remove: c => n.classList2.delete(c) } });"
            " n.addEventListener = () => {}; return n; };\n"
            "const EL = {}; const $ = id => (EL[id] = EL[id] || mk()); const ORB = { inst: null };\n"
            "const bridge = m => out.push(m); const postJSON = () => Promise.resolve();\n"
            "let langs = { subtitle: 'en' }; const setTimeout = () => 1, clearTimeout = () => {};\n"
            + _between(JS, "  const MATH = ", "  // UI84FIX3: /ui shows only")
            + _between(JS, "  const ORBSUB = ", "  function showThinking(")
            + _between(JS, "  const scr = $('scr')", "  $('scrok')")
            + "ORBSUB.on = true;\nfor (const [f, a] of " + json.dumps(steps) + ") {\n"
            "  if (f === 'state') state = a; else ({ ui: onScreenUi, st: onScreenState, pend: onToolPending })[f](a);\n"
            "  out.push({ card: $('scrv').textContent, cls: [...$('scr').classList2].sort().join(' '), hold: SCRN.hold }); }\n"
            "process.stdout.write(JSON.stringify(out));\n")  # fmt: skip
    res = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@node_only
def test_page_shows_progress_then_result_in_card_and_subtitle() -> None:
    out = _page([["st", {"state": "acting", "action": 'type "secret"'}],
                 ["ui", {"kind": "progress", "text": "Typing"}],
                 ["ui", {"kind": "result", "text": TEX, "final": True, "spoken": False}]])
    assert "secret" not in json.dumps(out)
    assert {"type": "orbSub", "text": "Typing"} in out
    assert {"type": "orbSub", "text": "The result is E = mc^2 as shown."} in out
    assert out[-1]["cls"] == "on res" and out[-1]["hold"] is True
    assert "shown alongside" in out[-1]["card"]  # the equation itself is in the tray or column


@node_only
def test_page_keeps_the_confirm_card_and_the_spoken_reply() -> None:
    out = _page([["pend", {"name": "screen_confirm", "id": "a", "args": {"text": "Send this?"}}],
                 ["ui", {"kind": "progress", "text": "Clicking"}]])
    assert out[-1]["card"] == "Send this?" and "ask" in out[-1]["cls"]
    out = _page([["state", "speaking"], ["ui", {"kind": "progress", "text": "Clicking"}]])
    assert not [m for m in out if m.get("type") == "orbSub"]  # the reply being spoken owns the subtitle


def test_page_wiring() -> None:
    assert "on(es, 'screen.ui', onScreenUi);" in JS
    assert JS.count("&& !SCRN.tex) closePanel();") == 2  # a "done" line never closes a screen result's formula
    assert ".note.scr.res{white-space:normal" in (ROOT / "ui" / "app.css").read_text(encoding="utf-8")


def test_vendor_patch_matches_the_vendor_files() -> None:
    vendor = ROOT / "data" / "vendor" / "freefall"
    if not vendor.is_dir():
        pytest.skip("Freefall is not installed")
    patch = (ROOT / "scripts" / "freefall-amadeus.patch").read_text(encoding="utf-8")
    for name in ("live/agent.py", "server/session.py"):
        rel = "src/freefall/" + name
        src = (vendor / rel).read_text(encoding="utf-8").splitlines()
        section = patch.split(f"diff --git a/{rel} b/{rel}\n", 1)[1].split("\ndiff --git ", 1)[0]
        for hunk in section.split("\n@@ ")[1:]:
            start = int(hunk.split("+", 1)[1].split(",")[0])
            new = [ln[1:] for ln in hunk.split("\n")[1:] if ln[:1] in (" ", "+")]
            assert src[start - 1:start - 1 + len(new)] == new, (rel, start)
