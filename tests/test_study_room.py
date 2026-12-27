"""STUDY-ROOM slice 1: solo sessions, the strict lock on every exit path, the records on Footprints, the page."""

from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.actions import ActionAudit
from core.config import REPO_ROOT, GatekeeperConfig, QuietHours, StudyConfig
from core.dialogue.speech_intents import match_intent
from core.gatekeeper import Gatekeeper
from core.lock import LockFlow, LockHelperClient
from core.screen import LockGate
from core.shortcuts import ShortcutResult
from core.stuck_points import StuckPointStore
from core.study import StudyMode
from core.study_room import StudyRoom
from core.tools.migrated import send_intent

UI = REPO_ROOT / "ui"
BLOCKLIST = """
modes:
  study: [social, video, time_wasters, adult]
  sleep: [social]
categories:
  social: {sites: [reddit.com, x.com]}
  video: {sites: [youtube.com], apps: [com.netflix.Netflix]}
  time_wasters: {sites: [quora.com]}
  adult: {sites: []}
"""


class FakeHub:
    def __init__(self):
        self.routes, self.gets, self.events = {}, {}, []

    def on(self, route, fn):
        self.routes[route] = fn

    def on_get(self, route, fn):
        self.gets[route] = fn

    def publish(self, event, data):
        self.events.append((event, data["what"]))

    def post(self, route, body):
        out = self.routes[route](body)
        return out if isinstance(out, tuple) else (200, out)


class FakeHelper:
    """The root helper: unlocked until a start is accepted; it has no stop, like the real one."""

    def __init__(self):
        self.started, self.reply = [], {"ok": True}

    def status(self):
        return {"ok": True, "state": "locked" if self.started else "unlocked", "end": self.started[-1][0].isoformat() if self.started else None}

    def start(self, end, sites, apps):
        if self.reply and self.reply.get("ok"):
            self.started.append((end, sites, apps))
        return self.reply


@pytest.fixture
def world(tmp_path, log, clock):
    blocklist = tmp_path / "blocklist.yaml"
    blocklist.write_text(BLOCKLIST, encoding="utf-8")
    points, timers = StuckPointStore(tmp_path / "stuck_points.json"), []

    def build(helper):
        gk = Gatekeeper.from_config(GatekeeperConfig(quiet_hours=QuietHours(enabled=False)), log, clock)
        audit = ActionAudit(tmp_path / "audit.jsonl")
        runner = SimpleNamespace(timeout_s=20.0, run=lambda name, input_text=None: ShortcutResult(name, True, exit_code=0))
        study = StudyMode(StudyConfig(), gk, tmp_path / "study.json", runner=runner, audit=audit, clock=clock, spawn=lambda fn: fn())
        lock = LockFlow(study, audit, clock, "Europe/London", spawn=lambda fn: fn(), helper=helper, blocklist_paths=[blocklist])
        hub = FakeHub()
        study.register(hub)
        lock.register(hub)
        room = StudyRoom(study, lock, tmp_path, points, publish=hub.publish, timer=lambda s, fn: timers.append((s, fn))).register(hub)
        return SimpleNamespace(study=study, lock=lock, hub=hub, room=room, helper=helper, gk=gk)

    w = build(FakeHelper())
    w.build, w.points, w.clock, w.timers, w.path = build, points, clock, timers, tmp_path
    return w


def begin(w, **kw):
    return w.hub.post("study/room/start", {"goal": "Itô's lemma", "minutes": 50, "strict": False, **kw})


def strict(w, **kw):
    code, body = begin(w, strict=True, blocklist=["social", "video"], **kw)
    assert code == 200, body
    return body["active"]


def sessions(w):
    return w.hub.gets["study/sessions"]()["sessions"]


# --- strict lock off ------------------------------------------------------------------------


def test_an_open_session_ends_early_and_leaves_a_record(world):
    w = world
    topic = {"curriculum_id": "quantitative-finance", "topic_id": "itos-lemma", "title": "Itô's lemma"}
    w.points.add(w.clock.now() - timedelta(minutes=1), question="before")
    code, body = begin(w, topic=topic)
    assert code == 200 and body["active"]["seconds_left"] == 3000 and body["active"]["until"] == "12:50"
    assert w.study.mode == "study" and not w.helper.started and w.lock.phase() == "idle"
    w.clock.advance(60)
    during = w.points.add(w.clock.now(), question="during")
    assert w.hub.post("study/room/cards", {"count": 2})[0] == 200
    w.clock.advance(minutes=11)
    assert w.hub.post("study/room/end", {})[0] == 200
    w.points.add(w.clock.now() + timedelta(seconds=1), question="after")
    [rec] = sessions(w)
    assert rec["goal"] == "Itô's lemma" and rec["topic"] == topic and rec["outcome"] == "ended"
    assert (rec["planned_minutes"], rec["actual_minutes"], rec["strict"]) == (50, 12.0, False)
    assert datetime.fromisoformat(rec["end"]) - datetime.fromisoformat(rec["start"]) == timedelta(minutes=12)
    assert rec["stuck_points"] == [during["id"]] and rec["cards_added"] == 2
    assert w.study.mode == "off" and not w.gk.state.focus_mode and w.hub.gets["study/room"]()["active"] is None
    assert w.hub.events == [("study.room", x) for x in ("started", "cards", "ended")]


def test_voice_and_text_end_an_open_session(world):
    for text in ("end the study session", "stop studying"):
        begin(world)
        assert send_intent(world.hub.post, match_intent(text))["ok"] is True
        assert world.study.mode == "off" and world.room.active() is None
    assert [s["outcome"] for s in sessions(world)] == ["ended", "ended"]


def test_natural_end_comes_from_the_timer_and_counts_only_the_planned_time(world):
    begin(world, minutes=25)
    world.clock.advance(minutes=40)  # the Mac slept past the end
    world.timers[-1][1]()
    [rec] = sessions(world)
    assert rec["outcome"] == "completed" and rec["actual_minutes"] == 25.0 and world.study.mode == "off"


@pytest.mark.parametrize("bad", [{"goal": " "}, {"minutes": 0}, {"minutes": True}, {"minutes": "50"}, {"minutes": 481}])
def test_bad_input_starts_nothing(world, bad):
    assert begin(world, **bad)[0] == 400 and world.study.mode == "off"


def test_only_one_session_at_a_time(world):
    begin(world)
    assert begin(world)[0] == 409


# --- strict lock on -------------------------------------------------------------------------


def test_strict_sends_the_chosen_categories_of_the_real_blocklist(world):
    info = world.hub.gets["study/room/setup"]()["strict"]
    assert info["available"] and info["max_minutes"] == 120
    assert [c["label"] for c in info["categories"]] == ["Social", "Video", "Time wasters"]  # an empty one is not offered
    active = strict(world)
    [(end, sites, apps)] = world.helper.started
    assert sites == ["reddit.com", "x.com", "youtube.com"] and apps == ["com.netflix.Netflix"]
    assert end == datetime.fromisoformat(active["end"]) == world.clock.now() + timedelta(minutes=50)
    gate = LockGate(world.lock, world.lock.blocklist_paths, app_names=lambda _b: [])
    assert gate.rules()[1] == sites  # screen control follows the same choice


EXITS = {
    "page": ("study/room/end", {}),
    "voice": ("study/exit", {"source": "speech"}),
    "cli": ("study/exit", {"source": "cli"}),
    "debug": ("study/exit", {"source": "debug"}),
    "sleep mode": ("study/sleep", {"source": "cli"}),
    "app report": ("lock/ended", {"kind": "study", "end": "2026-12-01T12:01:00Z"}),
}


@pytest.mark.parametrize("path", EXITS)
def test_strict_refuses_every_early_exit(world, path):
    strict(world)
    world.hub.post("lock/presence", {"helper": True, "phase": "idle", "lock": None})  # what the app says changes nothing
    world.clock.advance(minutes=49, seconds=59)
    code, body = world.hub.post(*EXITS[path])
    assert body.get("refused") is True and (code == 409 or path == "app report")
    assert world.study.mode == "study" and world.room.active()["strict"] and sessions(world) == []
    world.clock.advance(1)  # the end: it goes by itself
    assert world.room.active() is None and world.study.mode == "off" and world.lock.phase() == "idle"
    assert sessions(world)[0]["outcome"] == "completed" and sessions(world)[0]["strict"] is True


def test_strict_refuses_typed_text_and_direct_calls(world):
    strict(world)
    assert send_intent(world.hub.post, match_intent("stop studying"))["ok"] is False
    assert world.study.request("exit", source="anything")[0] == 409
    assert "Nobody can end it early" in world.lock.context({})["text"] and world.study.mode == "study"


def test_strict_survives_a_restart(world):
    strict(world)
    world.clock.advance(minutes=10)
    again = world.build(FakeHelper())
    assert again.room.active()["seconds_left"] == 2400 and again.lock.phase() == "locked"
    assert again.hub.post("study/room/end", {})[0] == 409
    world.clock.advance(minutes=41)
    third = world.build(FakeHelper())  # ended while the core was down
    assert third.room.active() is None and sessions(third)[0]["actual_minutes"] == 50.0 and third.study.mode == "off"


def test_the_app_started_study_lock_refuses_too(world):
    end = (world.clock.now() + timedelta(hours=2)).astimezone(timezone.utc).isoformat()
    world.hub.post("lock/presence", {"helper": True, "phase": "starting", "lock": None})
    world.hub.post("lock/started", {"kind": "study", "end": end})
    assert world.hub.post("study/exit", {"source": "cli"})[0] == 409
    assert world.hub.post("lock/ended", {"kind": "study", "end": end})[1]["study_exit"] is True


# --- no helper, no lock ---------------------------------------------------------------------


@pytest.mark.parametrize("helper", [None, LockHelperClient("/nonexistent/amadeus-lock.sock")])
def test_no_helper_disables_strict_and_never_pretends(world, helper):
    w = world.build(helper)
    info = w.hub.gets["study/room/setup"]()["strict"]
    assert info["available"] is False and "lock helper" in info["reason"]
    code, body = begin(w, strict=True, blocklist=["social"])
    assert code == 409 and body["strict_unavailable"] and w.room.active() is None and w.study.mode == "off"
    assert begin(w)[0] == 200  # an open session still works


def test_a_rejected_start_too_long_or_empty_lock_starts_nothing(world):
    world.helper.reply = {"ok": False, "error": "cap_exceeded"}
    assert "cap_exceeded" in begin(world, strict=True, blocklist=["social"])[1]["error"]
    world.helper.reply = {"ok": True}
    assert "120 minutes" in begin(world, strict=True, blocklist=["social"], minutes=121)[1]["error"]
    assert begin(world, strict=True, blocklist=[])[0] == begin(world, strict=True, blocklist=["nope"])[0] == 409
    assert world.study.mode == "off" and world.lock.phase() == "idle" and not world.helper.started


def test_the_client_speaks_the_helpers_protocol():
    folder = tempfile.mkdtemp(dir="/tmp")  # a socket path must be short
    path, got = f"{folder}/s", []
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen(1)

    def answer():
        conn, _ = server.accept()
        got.append(json.loads(conn.recv(4096)))
        conn.sendall(b'{"ok":true,"state":"locked"}\n')
        conn.close()

    t = threading.Thread(target=answer)
    t.start()
    try:
        end = datetime(2026, 12, 1, 12, 50, tzinfo=timezone.utc)
        assert LockHelperClient(path).start(end, ["x.com"], [])["ok"] is True
    finally:
        t.join(5)
        server.close()
        shutil.rmtree(folder)
    assert got == [{"cmd": "start", "kind": "study", "end": "2026-12-01T12:50:00Z", "sites": ["x.com"], "apps": []}]


# --- records and cards ----------------------------------------------------------------------


def test_cards_can_be_added_after_the_session(world):
    begin(world)
    sid = world.room.active()["id"]
    world.room.end()
    assert not world.room.add_cards(1) and not world.room.add_cards(0, sid) and not world.room.add_cards(1, "nope")
    assert world.room.add_cards(2, sid) and sessions(world)[0]["cards_added"] == 2


# --- the page -------------------------------------------------------------------------------


def node(code: str) -> str:
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not installed")
    src = "globalThis.window = globalThis;\n" + (UI / "study.js").read_text(encoding="utf-8") + "\nconst S = AnagnoStudy;\n" + code
    return subprocess.run([exe, "-e", src], capture_output=True, text=True, check=True, timeout=30).stdout


def test_the_words_on_the_page():
    out = json.loads(node("""console.log(JSON.stringify([
      S.blockedLine(['Social','Video','Games'],'15:40'), S.blockedLine(['News'],'15:40'), S.blockedLine(['Games'],'15:40'),
      S.blockedLine(['Social','Meta','Video','Games','Time wasters'],'15:40'),
      S.sessionLine({stuck_points:['a'],cards_added:2}), S.sessionLine({stuck_points:[],cards_added:0}),
      S.took({actual_minutes:49.6}), S.took({actual_minutes:0.3}), S.minutesLeft(60001,0), S.reviewHash('0123456789ab')]))"""))
    assert out == [
        "Social, video and games are blocked until 15:40.", "News is blocked until 15:40.", "Games are blocked until 15:40.",
        "Social, meta, video and 2 more are blocked until 15:40.",
        "1 stuck point, 2 cards added to review", "No stuck points", "50 min", "under 1 min", 2, "#review/session/0123456789ab"]  # fmt: skip


def test_the_page_has_its_parts():
    html, js, app = ((UI / n).read_text(encoding="utf-8") for n in ("index.html", "study.js", "app.js"))
    for part in ('id="stuHome"', 'id="stuBtn"', 'id="study"', 'id="orbCap"'):
        assert html.count(part) == 1
    assert html.index("study.js") < html.index('"app.js"')
    for words in ("Start studying", "Nothing is blocked. End anytime.", "Lock in for ${n}m", "End session", "Locked until ${", "Pick a topic", "m left"):
        assert words in js
    assert "stop.hidden = a.strict" in js and "strict: false" in js
    assert "#review" in app and "RV.session" in app


def test_no_cjk_in_what_was_written():
    cjk = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in ((0x3000, 0x30FF), (0x3400, 0x9FFF), (0xF900, 0xFAFF), (0xFF00, 0xFFEF))) + "]")
    for name in ("core/study_room.py", "core/study.py", "core/lock.py", "core/cli.py", "core/screen.py", "core/dialogue/speech_intents.py",
                 "ui/study.js", "ui/app.js", "ui/app.css", "ui/index.html", "tests/test_study_room.py"):  # fmt: skip
        assert not cjk.search((REPO_ROOT / Path(name)).read_text(encoding="utf-8")), name
