"""SELECT-ASK: region capture, local OCR + vision question, Formula Drawer event, stuck points, routes, switches.
No test opens the overlay, captures the real screen or calls a model; the native tests need macOS with swiftc."""

from __future__ import annotations

import base64
import json
import struct
import subprocess
import sys
import threading
import urllib.request
import zlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

import core.screen_read as sr
import core.select_ask as sa
from core import language
from core.config import SelectAskConfig, load_config
from core.dialogue.context import DialogueContextBuilder
from core.hub import Hub, post_to_hub
from core.llm.fake import FakeLLM
from core.stuck_points import StuckPointStore
from tests.conftest import make_config
from tests.test_repo_hygiene import CJK_RE
from tests.test_ui84fix3 import FAKE_DOM, _between, node_only

pytestmark = pytest.mark.usefixtures("beats_on")   # Teaching Beats; Markdown, the default: test_markdown_teaching.py

ROOT = Path(__file__).resolve().parents[1]
APP = Path.home() / "Developer" / "amadeus-app" / "Sources"
JS = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
ANSWER = "[neutral] This solves a **quadratic**.\n$$x = \\frac{-b}{2a}$$\nTAGS: algebra, quadratics"
CLEAN = "This solves a quadratic.\n$$x = \\frac{-b}{2a}$$"


def png(path: Path, w: int = 40, h: int = 20) -> Path:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\0" + b"\xff\xff\xff" * w for _ in range(h))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))  # fmt: skip
    return path


class FakeRegion:
    """Stands in for the compiled helper: writes a picture, or answers with `reply`."""

    def __init__(self, reply: dict[str, Any] | None = None) -> None:
        self.reply, self.calls = reply, []

    def select(self, args: list[str], timeout_s: float) -> dict[str, Any]:
        self.calls.append(args)
        if self.reply is not None:
            return self.reply
        png(Path(args[args.index("--out") + 1]))
        return {"ok": True, "status": "captured", "rect": [1, 2, 40, 20], "width": 40, "height": 20}


class FakeOcr:
    def ready(self) -> Path:
        return Path("/bin/true")

    def call(self, args: list[str], timeout_s: float) -> dict[str, Any]:
        if args[0] == "front":
            return {"ok": True, "app": "Preview", "title": "Lecture 3", "bundle": "com.apple.Preview"}
        return {"ok": True, "lines": [{"text": "ax^2 + bx + c = 0"}, {"text": "Solve for x"}]}


class Box:
    """A service on a real hub (random port) with fakes around it."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, reply: Any = ANSWER, region: Any = None,
                 secure: bool = False, reader: Any = None, **select_ask: Any) -> None:  # fmt: skip
        self.cfg = make_config(tmp_path, select_ask=SelectAskConfig(**select_ask))
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.usage: list[tuple[Any, str | None]] = []
        self.llm = FakeLLM(default=reply)
        self.region = region or FakeRegion()
        monkeypatch.setattr(sa, "model_image", lambda path, runner=None: "SlBFRw==")
        from core.clock import SystemClock

        self.svc = sa.SelectAsk(self.cfg, SystemClock(), lambda n, p: self.events.append((n, p)), client=lambda: self.llm,
                                marker="||EN||", usage_sink=lambda _c, out, err: self.usage.append((out, err)),
                                reader=reader, region=self.region, ocr=FakeOcr(), secure_check=lambda: secure,
                                log=lambda _m: None)  # fmt: skip
        self.hub = Hub(0).start()
        self.svc.register(self.hub)

    def post(self, route: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return post_to_hub(self.hub.url, "api/select-ask/" + route, body)

    def get(self, route: str) -> dict[str, Any]:
        with urllib.request.urlopen(f"{self.hub.url}/api/{route}", timeout=5) as r:
            return json.loads(r.read())

    def of(self, name: str) -> list[dict[str, Any]]:
        return [p for n, p in self.events if n == name]


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    made: list[Box] = []

    def make(**kw: Any) -> Box:
        made.append(Box(tmp_path, monkeypatch, **kw))
        return made[-1]

    yield make
    for b in made:
        b.hub.stop()


# --- config ----------------------------------------------------------------------------------------------------------

def test_switches_default_on_in_code_and_in_the_shipped_file() -> None:
    for c in (SelectAskConfig(), load_config(ROOT / "config" / "amadeus.yaml", base_dir=ROOT).select_ask):
        assert c.enabled and c.auto_save_stuck_points and c.hotkey_enabled and c.hotkey == "Cmd+Shift+A"
        assert (c.stuck_points_path, c.captures_dir) == ("data/state/stuck_points.json", "data/state/captures")


@pytest.mark.parametrize("bad", ["A", "Shift+A", "Cmd+", "Cmd+F13", "Hyper+A", "cmd+a"])
def test_bad_hotkey_is_refused(bad: str) -> None:
    with pytest.raises(ValidationError):
        SelectAskConfig(hotkey=bad)


def test_disabled_registers_nothing(tmp_path: Path) -> None:
    hub = Hub(0)
    cfg = make_config(tmp_path, select_ask=SelectAskConfig(enabled=False))
    assert sa.install(cfg, None, hub, SimpleNamespace()) is None
    assert hub._get("api/select-ask/status")[0] == 404 and hub._post("api/select-ask/trigger", {})[0] == 404


def test_install_wires_the_routes_and_survives_a_missing_model(tmp_path: Path) -> None:
    hub = Hub(0)
    svc = sa.install(make_config(tmp_path), None, hub, SimpleNamespace(loop=None, plugins=None))
    assert svc is not None and hub._get("api/select-ask/status")[1]["enabled"] is True
    assert hub._post("api/select-ask/ask", {"image_path": str(png(tmp_path / "a.png"))})[0] == 503


def test_hotkey_switch(box) -> None:
    assert box().get("select-ask/status")["hotkey"] == "Cmd+Shift+A"
    assert box(hotkey_enabled=False).get("select-ask/status")["hotkey"] is None


# --- trigger ---------------------------------------------------------------------------------------------------------

def test_trigger_returns_the_capture_and_its_source(box) -> None:
    b = box()
    code, r = b.post("trigger", {})
    assert code == 200 and r["status"] == "captured" and r["rect"] == [1, 2, 40, 20]
    assert (r["app"], r["window_title"]) == ("Preview", "Lecture 3")
    path = Path(r["image_path"])
    assert path.is_file() and path.parent == b.cfg.resolve("data/state/captures")
    assert "--timeout-ms" in b.region.calls[0]
    b.post("trigger", {"rect": [5, 6, 70, 80]})
    assert b.region.calls[1][-2:] == ["--rect", "5,6,70,80"]
    assert not path.exists()   # nobody asked about the first one


@pytest.mark.parametrize("reason", ["esc", "small", "timeout"])
def test_cancel_is_a_clean_answer(box, reason: str) -> None:
    b = box(region=FakeRegion({"ok": True, "status": "cancelled", "reason": reason}))
    assert b.post("trigger", {}) == (200, {"ok": True, "status": "cancelled", "reason": reason})
    assert b.events == [] and b.llm.calls == []


def test_trigger_refusals(box, tmp_path: Path) -> None:
    b = box()
    assert b.post("trigger", {"rect": [1, 2, 3]})[0] == 400
    assert b.post("trigger", {"image": "/etc/hosts"})[0] == 400
    b.svc._busy.acquire()
    assert b.post("trigger", {})[0] == 409
    code, r = box(secure=True).post("trigger", {})
    assert code == 403 and r["message"] == "I can't read the screen right now."
    code, r = box(region=FakeRegion({"ok": False, "error": "capture failed"})).post("trigger", {})
    assert code == 502 and r["message"]


def test_trigger_respects_the_lock_on_the_app_it_reads(box) -> None:
    reader = SimpleNamespace(lock_gate=None, helper=None, _app_allowed=lambda snap: snap["bundle"] != "com.apple.Preview")
    b = box(reader=reader)
    assert b.post("trigger", {})[0] == 403 and b.region.calls == []


# --- ask -------------------------------------------------------------------------------------------------------------

def test_ask_end_to_end(box) -> None:
    b = box()
    cap = b.post("trigger", {})[1]
    code, r = b.post("ask", {"image_path": cap["image_path"], "question": "Why two roots?"})
    assert code == 200 and r["answer"] == CLEAN and r["formulas"] == ["x = \\frac{-b}{2a}"]
    assert r["tags"] == ["algebra", "quadratics"] and r["usage"]["input_tokens"] > 0 and r["app"] == "Preview"
    ui = b.of("screen.ui")
    assert [(e["kind"], e["final"], e["source"]) for e in ui] == [("progress", False, "select_ask"), ("result", True, "select_ask")]
    assert ui[1]["text"] == CLEAN
    (f,) = b.of("formula")
    assert f["steps"] == [{"tex": "x = \\frac{-b}{2a}"}] and f["topic"] == "Why two roots?" and f["source"] == "screen"
    (p,) = b.get("stuck-points")["items"]
    assert p["id"] == r["stuck_point_id"] and p["review_status"] == "new" and p["rect"] == [1, 2, 40, 20]
    assert p["ocr_text"] == "ax^2 + bx + c = 0\nSolve for x" and p["question"] == "Why two roots?" and p["answer"] == CLEAN
    assert len(b.usage) == 1 and b.usage[0][1] is None
    b.post("trigger", {})
    assert Path(p["image_path"]).is_file()   # an asked capture is kept


def test_prompt_holds_question_text_source_and_picture(box, tmp_path: Path) -> None:
    b = box()
    img = str(png(tmp_path / "x.png"))
    b.post("ask", {"image_path": img, "question": "", "app": "Safari", "window_title": "Notes"})
    b.post("ask", {"image_path": img, "question": "\u4e3a\u4ec0\u4e48\uff1f"})
    first, second = (c.messages for c in b.llm.calls)
    user = first[-1]
    assert user.role == "user" and user.images == ("SlBFRw==",) and user.content.startswith(sa.DEFAULT_QUESTION)
    assert 'label="selection.text"' in user.content and "ax^2 + bx" in user.content and "Safari" in user.content
    assert "Write the whole answer in English." in first[-2].content   # no question: the subtitle language
    assert "Write the whole answer in English." in second[-2].content  # V2: also when asked in another language
    assert all("||EN||" not in m.content for m in (*first, *second))
    assert b.llm.calls[0].json_mode is False


def test_persona_is_kept_but_without_its_marker(box, tmp_path: Path) -> None:
    """The shipped persona is neutral and has no marker; a persona with one (as a bilingual plugin has) is kept without it."""
    from core.dialogue.service import plugin_manager
    from core.plugins.loader import Example

    b = box()
    b.cfg.dialogue = load_config(ROOT / "config" / "amadeus.yaml", base_dir=ROOT).dialogue
    b.cfg.dialogue.plugins_dir, b.cfg.dialogue.local_plugins_dir = str(tmp_path / "none"), None

    def kept_without_marker(msgs: list[Any]) -> bool:   # its own words are the first message
        return len(msgs) == 3 and "tutor and study assistant" in msgs[0].content and "||EN||" not in "".join(m.content for m in msgs)

    b.svc.persona = plugin_manager(b.cfg, lambda: True, lambda _m: None).active_persona
    neutral, msgs = b.svc.persona(), b.svc.messages("", "text", {"app": "", "window_title": ""}, "en", "x")
    assert neutral.subtitle_marker is None and "tutor and study assistant" in neutral.system_prompt()
    assert kept_without_marker(msgs)

    marked = replace(neutral, subtitle_marker="||EN||", subtitle_language="English", reply_language="ja-JP",
                     examples=(Example("Is it so?", "Spoken words. ||EN|| Subtitle words."),))  # fmt: skip
    assert "||EN||" in DialogueContextBuilder(marked).persona_block()   # in the chat its examples show it
    b.svc.persona = lambda: marked
    msgs = b.svc.messages("", "text", {"app": "", "window_title": ""}, "en", "x")
    assert kept_without_marker(msgs) and "Spoken words." in msgs[0].content and "Subtitle words." not in msgs[0].content


@pytest.mark.parametrize("raw,lang,want", [
    ("[smirk] \u305d\u3046\u3088\u3002 ||EN|| It is so.", "en", "It is so."),
    ("It is so. |EN| It is so.", "en", "It is so."),
    ("\u5c31\u662f\u8fd9\u6837\u3002||EN||", "zh", "\u5c31\u662f\u8fd9\u6837\u3002"),
    ("## Idea\n\n\n\n**Bold** and $a_1$", "en", "Idea\n\nBold and $a_1$"),
])
def test_clean_answer(raw: str, lang: str, want: str) -> None:
    assert sa.clean_answer(raw, lang, "||EN||") == want


def test_split_tags_only_takes_the_last_line() -> None:
    assert sa.split_tags("Use hashtags: like this") == ("Use hashtags: like this", [])
    assert sa.split_tags("A.\n**TAGS:** a, b, c, d") == ("A.", ["a", "b", "c"])


def test_ask_failures_and_bad_paths(box, tmp_path: Path) -> None:
    b = box(reply=RuntimeError("secret-key-text"))
    (tmp_path / "t.png").write_text("not a picture")
    for bad in (None, "/no/such.png", str(tmp_path / "t.png"), str(tmp_path)):
        assert b.post("ask", {"image_path": bad})[0] == 400
    code, r = b.post("ask", {"image_path": str(png(tmp_path / "x.png"))})
    assert code == 502 and r["error"] == "RuntimeError" and "secret" not in json.dumps([r, b.events])
    assert b.of("screen.ui")[-1]["final"] and not b.of("formula") and b.get("stuck-points")["count"] == 0
    assert b.usage == [(None, "RuntimeError")]


def test_lone_symbols_are_not_formulas(box, tmp_path: Path) -> None:
    b = box(reply="For \\(x\\) and \\(a_1\\) we get $$x = 4$$ and \\(\\frac{a}{b}\\).")
    r = b.post("ask", {"image_path": str(png(tmp_path / "x.png"))})[1]
    assert r["formulas"] == ["x = 4", "\\frac{a}{b}"]
    assert [s["tex"] for s in b.of("formula")[0]["steps"]] == r["formulas"]


def test_no_formula_no_event_and_autosave_off(box, tmp_path: Path) -> None:
    b = box(reply="Just \\(x\\).", auto_save_stuck_points=False)
    code, r = b.post("ask", {"image_path": str(png(tmp_path / "x.png"))})
    assert code == 200 and r["formula_event"] is False and r["stuck_point_id"] is None
    assert not b.of("formula") and not b.svc.store.path.exists()


def test_recognised_secrets_are_redacted(box, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    b = box()
    key = "sk-" + "a1B2" * 10
    monkeypatch.setattr(b.svc.ocr_helper, "call", lambda a, t: {"ok": True, "lines": [{"text": f"key {key}"}]})
    b.post("ask", {"image_path": str(png(tmp_path / "x.png"))})
    assert key not in b.llm.calls[0].messages[-1].content and key not in b.svc.store.path.read_text()


# --- stuck points ------------------------------------------------------------------------------------------------------

def test_store_crud_and_order(tmp_path: Path, clock) -> None:
    s = StuckPointStore(tmp_path / "deep" / "s.json")
    assert s.list() == [] and s.delete("x") is False
    a, b = s.add(clock.now(), question="q1"), s.add(clock.now(), question="q2", tags=["t"])
    assert [x["question"] for x in s.list()] == ["q2", "q1"] and s.list(limit=1) == [b] and s.list(status="done") == []
    assert set(a) == {"id", "ts", "app", "window_title", "rect", "image_path", "ocr_text", "question", "answer",
                      "formulas", "tags", "review_status"}  # fmt: skip
    assert s.get(a["id"]) == a and s.delete(a["id"]) and s.get(a["id"]) is None and s.list() == [b]
    assert [p.name for p in s.path.parent.iterdir()] == ["s.json"]   # no temp file left
    with pytest.raises(ValueError):
        s.add(clock.now(), nope=1)


def test_store_survives_a_failed_write_and_a_broken_file(tmp_path: Path, clock, monkeypatch: pytest.MonkeyPatch) -> None:
    import core.stuck_points as sp

    s = StuckPointStore(tmp_path / "s.json")
    s.add(clock.now(), question="kept")
    with monkeypatch.context() as m:
        m.setattr(sp.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("disk")))
        with pytest.raises(OSError):
            s.add(clock.now(), question="lost")
    assert [x["question"] for x in s.list()] == ["kept"] and len(list(tmp_path.iterdir())) == 1
    s.path.write_text("{broken")
    s.add(clock.now(), question="after")
    assert [x["question"] for x in s.list()] == ["after"]
    assert [p.read_text() for p in tmp_path.glob("s.json.corrupt-*")] == ["{broken"]


def test_store_parallel_adds(tmp_path: Path, clock) -> None:
    s = StuckPointStore(tmp_path / "s.json")
    ts = [threading.Thread(target=s.add, args=(clock.now(),)) for _ in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(s.list()) == 12


# --- native ------------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def region_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if sys.platform != "darwin" or not Path("/usr/bin/swiftc").exists():
        pytest.skip("macOS with swiftc only")
    h = sa.RegionHelper(tmp_path_factory.mktemp("bin"))
    assert h.build(), h.failed
    assert h.target().name.startswith("amadeus-regionselect-") and h.build()   # the second call finds it
    return h.bin_dir


def test_native_image_mode_and_tiny_rect(region_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sr, "NATIVE", True)
    h, out = sa.RegionHelper(region_bin), tmp_path / "o.png"
    got = h.select(["--out", str(out), "--image", str(png(tmp_path / "i.png", 64, 32))], 20)
    assert got["status"] == "captured" and (got["width"], got["height"]) == (64, 32) and sa.image_kind(out) == "png"
    small = tmp_path / "small.png"
    for rect in ("0,0,9,200", "0,0,200,9"):
        assert h.select(["--out", str(small), "--rect", rect], 20) == {"ok": True, "status": "cancelled", "reason": "small"}
    assert not small.exists()
    assert h.select(["--out", str(small), "--rect", "1,2"], 20)["ok"] is False
    assert h.select(["--out", str(small), "--image", "/etc/hosts"], 20)["ok"] is False


def test_model_image_is_jpeg_and_never_enlarged(tmp_path: Path) -> None:
    if sys.platform != "darwin":
        pytest.skip("sips")

    def width(p: Path) -> int:
        out = tmp_path / "check.jpg"
        out.write_bytes(base64.b64decode(sa.model_image(p) or ""))
        assert sa.image_kind(out) == "jpg"
        r = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", str(out)], capture_output=True, text=True, timeout=20)
        return int(r.stdout.split()[-1])

    assert width(png(tmp_path / "s.png", 60, 30)) == 60
    assert width(png(tmp_path / "l.png", 2400, 30)) == sa.MAX_EDGE


def test_helper_is_off_in_tests_and_reports_it(tmp_path: Path) -> None:
    assert sa.RegionHelper(tmp_path).select([], 1) == {"ok": False, "error": "the region selector is not available"}


# --- page and app --------------------------------------------------------------------------------------------------------

def _page(script: str) -> Any:
    """The real SELECT-ASK code of app.js on a fake DOM. `calls` = requests, `log` = what the page did."""
    code = (FAKE_DOM + "const EL = {}, H = {}, log = [], calls = []; let reply = {}; let state = 'idle', ORB = { on: false };\n"
            "const mk = id => { const n = new N(); n.hidden = true; n.value = ''; n.setAttribute = () => {};"
            " n.focus = () => log.push('focus ' + id); n.addEventListener = (k, f) => { H[id + ':' + k] = f; }; return n; };\n"
            "const $ = id => (EL[id] = EL[id] || mk(id)); document.addEventListener = (k, f) => { H['doc:' + k] = f; };\n"
            "const getJSON = () => Promise.resolve({}), bridge = m => log.push(m.type);\n"
            "const postJSON = (p, b) => { calls.push([p, b]); return Promise.resolve(reply); };\n"
            "const requestOrb = v => log.push('orb ' + v), scrNewTurn = () => {}, showThinking = () => { state = 'thinking'; };\n"
            "const endSpeak = () => { state = 'idle'; }, addUser = t => { log.push('user ' + t); return new N(); };\n"
            "let langs = { voice: 'ja', subtitle: 'en' }, CORE_VOICE = false, MIC = { on: false }, thinkingEl = null, scrTimer = null;\n"
            "const SCRN = {}, scrPlain = () => {}, scrHold = () => {}, scrShow = () => {}, orbNote = t => log.push('orb: ' + t);\n"
            "const micBack = () => log.push('mic back'), syncOrbCtl = () => {};\n"
            "const onScreenUi = d => log.push('ui ' + d.text), flush = () => new Promise(r => setImmediate(r));\n"
            + _between(JS, "  const ASK = {", "  collapseBtn.innerHTML")
            + "(async () => {\n" + script + "\nprocess.stdout.write(JSON.stringify({ log, calls, r: globalThis.r }));"
            " process.exit(0); })();\n")  # fmt: skip
    res = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


KEY = "H['doc:keydown']({ code: 'KeyA', metaKey: true, shiftKey: true, ctrlKey: false, altKey: false, preventDefault() {} });"
SUBMIT = "H['askBar:submit']({ preventDefault() {} }); await flush();"


@node_only
def test_page_shortcut_question_bar_and_ask() -> None:
    out = _page("askSetup({ enabled: true, hotkey: 'Cmd+Shift+A' }); ORB.on = true;"
                "reply = { status: 200, body: { status: 'captured', image_path: '/p.png', app: 'Safari' } };"
                + KEY + KEY + "await flush(); globalThis.r = [EL.askBar.hidden, EL.askBtn.hidden];"
                "reply = { status: 200, body: {} };" + SUBMIT + SUBMIT)  # fmt: skip
    assert [c[0] for c in out["calls"]] == ["/api/select-ask/trigger", "/api/select-ask/ask"]   # repeats are dropped
    assert out["calls"][1][1]["image_path"] == "/p.png" and out["calls"][1][1]["question"] == ""
    assert out["r"] == [False, False] and out["log"][:3] == ["orb false", "selectAsk", "focus askInp"]
    assert "user Screenshot" in out["log"]


@node_only
def test_page_escape_cancel_and_switches() -> None:
    out = _page("askSetup({ enabled: true, hotkey: null });" + KEY + "globalThis.r = [calls.length];"
                "reply = { status: 200, body: { status: 'cancelled' } }; H['askBtn:click'](); await flush();"
                "r.push(EL.askBar.hidden); reply = { status: 200, body: { status: 'captured', image_path: '/p.png' } };"
                "H['askBtn:click'](); await flush(); r.push(EL.askBar.hidden);"
                "H['askInp:keydown']({ key: 'Escape', preventDefault() {} }); r.push(EL.askBar.hidden);" + SUBMIT +
                "reply = { status: 403, body: { message: 'no' } }; H['askBtn:click'](); await flush();"
                "askSetup({ error: 'not found' }); H['askBtn:click'](); r.push(EL.askBtn.hidden);")  # fmt: skip
    assert out["r"] == [0, True, False, True, True]
    trigger, cancel = "/api/select-ask/trigger", "/api/select-ask/cancel"
    assert [c[0] for c in out["calls"]] == [trigger, trigger, cancel, trigger] and "ui no" in out["log"]


def test_page_and_app_wiring() -> None:
    html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "ui" / "app.css").read_text(encoding="utf-8")
    assert 'id="askBtn" type="button" hidden' in html and 'id="askBar"' in html
    assert all(c in css for c in ("#2B2925", "#F6F4EF", "#C2593F", "#E0765A", "#6E6860", "#E3DED4"))
    assert "if (text && d.final) askShow(text, !!d.spoken, !!d.md);" in JS
    if not APP.is_dir():
        pytest.skip("the app sources are not here")
    settings = (APP / "Settings.swift").read_text(encoding="utf-8")
    assert "sizeReset\n    case selectAsk" in settings   # last: the Carbon ids of the others do not move
    assert "case .selectAsk: companion.selectAsk()" in (APP / "AppController.swift").read_text(encoding="utf-8")
    assert "window.__amdSelectAsk" in (APP / "Companion.swift").read_text(encoding="utf-8")


def test_no_cjk_in_the_files_of_this_job() -> None:
    files = [ROOT / p for p in ("core/select_ask.py", "core/stuck_points.py", "core/native/regionselect.swift", "core/config.py",
                                "core/cli.py", "config/amadeus.yaml", "ui/app.js", "ui/app.css", "ui/index.html",
                                "tests/test_select_ask.py")]  # fmt: skip
    files += [APP / n for n in ("AppController.swift", "Companion.swift") if APP.is_dir()]
    assert [p.name for p in files if CJK_RE.search(p.read_text(encoding="utf-8"))] == []


def test_messages_exist_in_every_language() -> None:
    assert all(set(v) == set(language.CODES) for v in sa.MESSAGES.values())
