"""V85S4: proactive, call and fixed lines through the core voice; old engine silent in core mode; echo guard; the /ui mic
for the mute hotkey; the Swift engine gate.

No literal CJK here (repo hygiene): Japanese text uses \\u escapes.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.config import REPO_ROOT, AmadeusConfig
from core.debounce import EventBatch
from core.dialogue.service import AfterTurn, DialogueService
from core.voice.say import VoiceSink, split_line
from core.voice.service import build_voice_service
from core.voice.stream import SpeechStreamer
from core.voice_bridge import VoiceBridge



ROOT = Path(__file__).resolve().parents[1]
APP_DIR = Path(os.environ.get("AMADEUS_APP_DIR", str(Path.home() / "Developer" / "amadeus-app")))
JA = "\u4eca\u65e5\u306f\u3044\u3044\u5929\u6c17\u3067\u3059\u306d\u3002"   # kyou wa ii tenki desu ne.
JB = "\u304a\u306f\u3088\u3046\u3002"                                     # ohayou.
MK = "||EN||"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
BATCH = EventBatch((), NOW, NOW)


def pcm(n: int, value: int = 8000) -> bytes:
    return b"".join(int(value if i % 2 else -value).to_bytes(2, "little", signed=True) for i in range(n))


class SlowTTS:
    name = "fish"
    sample_rate = 1000

    def __init__(self, delay: float = 0.0) -> None:
        self.delay, self.said = delay, []

    def stream(self, text):
        self.said.append(text)
        if self.delay:
            time.sleep(self.delay)
        yield pcm(40)


class Sink:
    def __init__(self) -> None:
        self.events: list = []
        self.lock = threading.Lock()

    def __call__(self, name, data):
        with self.lock:
            self.events.append((name, data))

    def names(self, tid=None):
        return [n for n, d in list(self.events) if tid is None or d.get("turn_id") == tid]

    def wait_done(self, tid, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            if any(n == "voice.done" and d.get("turn_id") == tid for n, d in list(self.events)):
                return True
            time.sleep(0.01)
        return False


def streamer(tts=None):
    voice, shown = Sink(), Sink()
    s = SpeechStreamer(tts or SlowTTS(), voice, log=lambda _m: None)
    s.display = shown
    return s, voice, shown


# --- core: SpeechStreamer.say ------------------------------------------------------------------------------


def test_say_shows_and_speaks_a_fixed_line_japanese_only():
    s, voice, shown = streamer()
    tid = s.say(f"{JA} {MK} Nice weather.", emotion="joy")
    assert voice.wait_done(tid)
    assert shown.names(tid) == ["emotion", "reply.delta", "reply.done"]       # /ui shows it like a reply
    done = dict(shown.events)["reply.done"]
    assert done["text"] == f"{JA} {MK} Nice weather." and done["emotion"] == "joy" and done["say"] is True
    assert s.tts.said == [JA]                                                  # JP spoken, EN subtitle only
    audio = [d for n, d in voice.events if n == "voice.audio"]
    assert audio and audio[0]["subtitle"] == "Nice weather." and audio[0]["audio"]
    assert dict(voice.events)["voice.done"]["status"] == "ok"


def test_say_waits_for_the_reply_being_spoken_and_never_cuts_it():
    s, voice, _ = streamer(SlowTTS(delay=0.15))
    s.feed("reply.delta", {"turn_id": "r1", "text": f"{JA} {MK} Hi."})
    tid = s.say(f"[neutral] {JB} {MK} Morning.")
    s.feed("reply.done", {"turn_id": "r1", "text": "", "status": "done"})
    assert voice.wait_done(tid)
    done = [d for n, d in voice.events if n == "voice.done"]
    assert [d["turn_id"] for d in done] == ["r1", tid]
    assert done[0]["status"] == "ok"                                           # the reply was not cancelled
    assert s.tts.said == [JA, JB]


def test_a_reply_starting_during_a_said_line_waits_for_it():
    s, voice, _ = streamer(SlowTTS(delay=0.15))
    tid = s.say(JB)
    time.sleep(0.03)
    s.feed("reply.delta", {"turn_id": "r2", "text": JA})
    s.feed("reply.done", {"turn_id": "r2", "text": JA, "status": "done"})
    assert voice.wait_done("r2")
    done = [(d["turn_id"], d["status"]) for n, d in voice.events if n == "voice.done"]
    assert done == [(tid, "ok"), ("r2", "ok")] and s.tts.said == [JB, JA]


def test_barge_in_drops_lines_still_waiting():
    s, voice, _ = streamer(SlowTTS(delay=0.15))
    s.feed("reply.delta", {"turn_id": "r1", "text": JA})
    tid = s.say(JB)
    s.cancel("r1")
    time.sleep(0.5)
    assert tid not in {d.get("turn_id") for _, d in voice.events}
    assert JB not in s.tts.said


def test_first_audio_ms_is_recorded_per_turn():
    s, voice, _ = streamer()
    tid = s.say(JA)
    assert voice.wait_done(tid)
    assert isinstance(s.first_audio_ms(tid), int) and s.first_audio_ms(tid) >= 0
    assert s.first_audio_ms("other") is None


# --- core: VoiceSink (pipeline proactive lines, phone calls, study / lock / memory fixed lines) --------------


class Inner:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def emit(self, message, *, batch):
        self.lines.append(message)


class FakeStreamer:
    def __init__(self) -> None:
        self.said: list = []

    def say(self, text, turn_id=None, *, emotion=None):
        self.said.append((text, emotion))
        return "say-1"


def test_voice_sink_uses_fallback_until_bound_then_the_core_voice():
    inner, fake = Inner(), FakeStreamer()
    sink = VoiceSink(inner, log=lambda _m: None)
    sink.emit(f"[joy] {JA} {MK} Hi.", batch=BATCH)
    assert inner.lines == [f"[joy] {JA} {MK} Hi."] and fake.said == []
    sink.bind(fake, lambda: MK)
    assert sink.emit(f"[joy] {JA} ||EN| Hi.", batch=BATCH) is None
    assert fake.said == [(f"{JA} {MK} Hi.", "joy")] and len(inner.lines) == 1   # old engine not used once bound


def test_split_line_tags_and_marker():
    assert split_line(f"[sad] {JA}", None) == ("sad", JA)
    assert split_line(f"{JA} ||EN| Hi", MK) == (None, f"{JA} {MK} Hi")


def test_answered_phone_call_line_goes_through_the_core_voice():
    from core.phone import Call, PhoneCallCoordinator

    fake = FakeStreamer()
    sink = VoiceSink(Inner(), log=lambda _m: None).bind(fake)
    log = SimpleNamespace(records=[], append=lambda r: log.records.append(r))
    clock = SimpleNamespace(now=lambda: NOW)
    dispatcher = SimpleNamespace(policy=lambda *a, **k: None, audit=SimpleNamespace(record=lambda **k: None))
    phone = PhoneCallCoordinator(sink, None, dispatcher, log, clock, UTC, spawn=lambda fn: fn() or SimpleNamespace())
    phone._speak(Call("c1", "Meeting", f"[neutral] {JA} {MK} Meeting now.", BATCH, NOW, NOW))
    assert fake.said == [(f"{JA} {MK} Meeting now.", "neutral")]
    assert log.records and log.records[0].kind.value == "spoke"


class FakeHub:
    def __init__(self) -> None:
        self.routes, self.gets, self.limits, self.events = {}, {}, {}, []

    def on(self, route, fn):
        self.routes[route] = fn

    def on_get(self, route, fn):
        self.gets[route] = fn

    def allow_body(self, route, n):
        self.limits[route] = n

    def publish(self, name, data):
        self.events.append((name, data))


class FakeDialogue:
    enabled = True
    plugins = None

    def __init__(self, publish) -> None:
        self.publish = publish
        self.loop = SimpleNamespace(after_turn=AfterTurn(post=lambda *_a: None))


def core_cfg():
    cfg = AmadeusConfig()
    cfg.voice.engine = "core"
    return cfg


def test_core_engine_binds_the_sink_and_after_turn_and_says_via_route():
    hub, inner = FakeHub(), Inner()
    dlg = FakeDialogue(hub.publish)
    sink = VoiceSink(inner, log=lambda _m: None)
    svc = build_voice_service(core_cfg(), hub, relay=VoiceBridge().register(hub), dialogue=dlg, env={},
                              log=lambda _m: None, sink=sink)  # fmt: skip
    assert sink.streamer is svc.streamer and svc.streamer.display == hub.publish
    assert dlg.loop.after_turn.first_audio == svc.streamer.first_audio_ms
    assert hub.gets["voice/engine"]()["echo_guard_ms"] == 400
    svc.streamer.tts, svc.streamer.fallback, svc.streamer.voices = SlowTTS(), None, None
    assert hub.routes["voice/say"]({"text": " "})[0] == 400
    code, res = hub.routes["voice/say"]({"text": f"[joy] {JA} {MK} Hi."})
    assert code == 200 and res["ok"]
    end = time.time() + 5
    while time.time() < end and not any(n == "voice.done" for n, _ in hub.events):
        time.sleep(0.01)
    names = [n for n, _ in hub.events]
    assert names[:3] == ["emotion", "reply.delta", "reply.done"] and "voice.audio" in names and names[-1] == "voice.done"
    assert inner.lines == []


def test_say_route_without_core_dialogue_is_503():
    hub = FakeHub()
    build_voice_service(core_cfg(), hub, relay=VoiceBridge().register(hub), dialogue=None, env={}, log=lambda _m: None)
    assert hub.routes["voice/say"]({"text": JA})[0] == 503




def test_cli_wraps_the_sink_only_with_core_voice():
    src = (ROOT / "core" / "cli.py").read_text()
    i = src.index("if not args.console:")
    assert "VoiceSink(sink)" in src[i : i + 300] and "sink=voice_sink" in src


def test_echo_guard_config_and_default_engine(tmp_path):
    from core.config import load_config

    assert AmadeusConfig().voice.echo_guard_ms == 400
    p = tmp_path / "amadeus.yaml"   # V85S5: not the live config (it may run voice.engine core)
    p.write_text("timezone: UTC\n", encoding="utf-8")
    assert load_config(p, base_dir=REPO_ROOT).voice.engine == "core"


# --- call opening through /turn (the app posts it in core mode) -----------------------------------------------


def test_call_opening_meta_and_report_with_real_audio_latency():
    meta = DialogueService._meta({"proactive": True, "call": {"reason": "lock_end", "answered_at": 1765800000000}})
    assert meta["proactive"] is True and meta["call"]["reason"] == "lock_end"
    posts = []
    after = AfterTurn(post=lambda r, b: posts.append((r, b)), spawn=lambda fn: fn())
    seen = iter([None, None, 350])
    after.first_audio = lambda tid: next(seen, 350)
    after.audio_poll_s = 0.001
    t0 = NOW
    res = SimpleNamespace(turn_id="t1", reply=f"{JA} {MK} Done.", status="done", started_at=t0,
                          first_delta_at=t0.replace(microsecond=200000))  # fmt: skip
    after._call(res, meta)
    assert posts and posts[0][0] == "lock/opening"
    body = posts[0][1]
    assert body["reason"] == "lock_end" and body["first_token_ms"] == 200 and body["first_audio_ms"] == 550
    assert body["from"] == "answer"


def test_call_opening_without_core_voice_reports_at_once():
    posts = []
    after = AfterTurn(post=lambda r, b: posts.append((r, b)), spawn=lambda fn: (_ for _ in ()).throw(AssertionError))
    res = SimpleNamespace(turn_id="t1", reply="x", status="done", started_at=None, first_delta_at=None)
    after._call(res, {"proactive": True, "call": {"reason": "idle", "answered_at": None}})
    assert posts[0][1]["first_audio_ms"] is None and posts[0][1]["from"] == "signal"


# --- /ui: echo guard, chained lines, mute hotkey hook ------------------------------------------------------------

MIC_HARNESS = r"""
const posts = [], logs = [], barge = [];
let speaking = false, onset = Infinity, proc = null;
global.window = global; global.addEventListener = () => {};
global.btoa = s => Buffer.from(s, 'binary').toString('base64');
Object.defineProperty(global, 'navigator', { configurable: true, value: { mediaDevices: { getUserMedia: async c => ({
  getAudioTracks: () => [{ getSettings: () => ({ echoCancellation: true }) }], getTracks: () => [{ stop() {} }] }) } } });
class N { connect() {} disconnect() {} }
global.AudioContext = class { constructor() { this.sampleRate = 48000; this.state = 'running'; this.destination = new N(); }
  createMediaStreamSource() { return new N(); } createGain() { const g = new N(); g.gain = { value: 1 }; return g; }
  createScriptProcessor() { proc = new N(); return proc; } close() { return Promise.resolve(); } };
require(process.argv[2]);
const m = AmadeusMic.create({ post: (p, b) => { posts.push([p, b]); return Promise.resolve({ status: 200, body: { text: '' } }); },
  isSpeaking: () => speaking, sinceOnset: () => onset, onBargeIn: () => barge.push(1), log: l => logs.push(l) });
function feed(ms, amp) { const n = Math.round(48 * ms); let i = 0;
  while (i < n) { const k = Math.min(2048, n - i), d = new Float32Array(k);
    for (let j = 0; j < k; j++) d[j] = amp * Math.sin(2 * Math.PI * 220 * (i + j) / 48000);
    proc.onaudioprocess({ inputBuffer: { getChannelData: () => d } }); i += k; } }
(async () => {
  await m.start(); feed(600, 0.001);
  const out = { guard: m.guardMs };
  // the voice starts: its loud onset (echo) inside the guard window -> no hearing, no barge
  speaking = true; onset = 0; feed(380, 0.3); out.inGuard = { state: m.state, barge: barge.length };
  // after the window, the user talks over her -> barge-in
  onset = 1000; feed(100, 0.001); feed(500, 0.3); out.after = { barge: barge.length };
  speaking = false; onset = Infinity; feed(1600, 0.001);   // AMA-65: past HANG_MS (1500 since qwen3-asr)
  // guard off (0): the same onset burst barges in as before V85S4
  m.setGuard(0); m.resume(false); speaking = true; onset = 0; feed(500, 0.3); out.off = barge.length;
  out.logs = logs.filter(l => l.startsWith('v85s4')); out.stats = m.stats();
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_echo_guard_ignores_the_voice_onset_in_node(tmp_path):
    h = tmp_path / "h.js"
    h.write_text(MIC_HARNESS)
    r = subprocess.run(["node", str(h), str(ROOT / "ui" / "mic.js")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(next(ln for ln in r.stdout.splitlines() if ln.startswith("{")))
    assert out["guard"] == 400
    assert out["inGuard"] == {"state": "listening", "barge": 0}
    assert out["after"]["barge"] == 1
    assert out["off"] == 2
    assert out["logs"] and out["logs"][0].startswith("v85s4: echo guard 400 ms") and out["stats"]["guarded"] > 0


PLAYER_HARNESS = r"""
const fs = require('fs');
const posts = [], started = [];
let now = 0;
class Node { connect() {} disconnect() {} }
class Gain extends Node { constructor() { super(); this.gain = { value: 1 }; } }
class Src extends Node { start(t) { this.t = t; this.stopped = false; started.push(this); } stop() { this.stopped = true; } }
class Ctx { constructor() { this.state = 'running'; this.destination = new Node(); } get currentTime() { return now; }
  resume() { return Promise.resolve(); } createGain() { return new Gain(); }
  createAnalyser() { const a = new Node(); a.getFloatTimeDomainData = () => {}; return a; }
  createBufferSource() { return new Src(); }
  createBuffer(c, n, rate) { const d = new Float32Array(n); return { duration: n / rate, getChannelData: () => d }; } }
global.window = { AudioContext: Ctx }; global.addEventListener = () => {};
global.atob = s => Buffer.from(s, 'base64').toString('binary'); console.log = () => {};
eval(fs.readFileSync(process.argv[2], 'utf8'));
const p = window.AmadeusVoice.create({ post: (path, b) => posts.push(b.state) });
const pcm = () => { const b = Buffer.alloc(1600); for (let i = 0; i < 800; i++) b.writeInt16LE(i % 2 ? 9000 : -9000, 2 * i); return b.toString('base64'); };
const ev = (tid, seq) => ({ turn_id: tid, seq, sentence: seq, part: 0, audio: pcm(), sample_rate: 8000, volumes: [1] });
const out = { none: p.sinceOnset() };
p.audio(ev('r1', 0)); p.audio(ev('r1', 1));
out.onset0 = p.sinceOnset();
now = 0.1; out.mid = Math.round(p.sinceOnset());
p.done({ turn_id: 'r1' });
p.audio(ev('say-1', 0));          // a queued fixed line while r1 still plays: chained, r1 not cut
out.cut = started.filter(s => s.stopped).length;
out.starts = started.map(s => +s.t.toFixed(3));
p.audio(ev('r2', 0));             // a new reply while say-1 is not done: reset (as before)
out.cutAfter = started.filter(s => s.stopped).length;
console.error(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_player_onset_and_chained_line_in_node(tmp_path):
    h = tmp_path / "h.js"
    h.write_text(PLAYER_HARNESS)
    r = subprocess.run(["node", str(h), str(ROOT / "ui" / "voice.js")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stderr.strip().splitlines()[-1])
    assert out["none"] is None  # Infinity -> JSON null
    assert out["onset0"] == pytest.approx(-40)        # scheduled 40 ms ahead: inside the guard
    assert out["mid"] == 60
    assert out["cut"] == 0 and out["starts"] == [0.04, 0.14, 0.24]   # chained right after r1's audio
    assert out["cutAfter"] == 3


def test_app_page_mic_hook_and_guard_wiring():
    app = (ROOT / "ui" / "app.js").read_text()
    assert "window.__amdMic = want =>" in app and "if (!CORE_VOICE || !MIC) return 'none';" in app
    assert "MIC.setGuard(d.echo_guard_ms)" in app and "sinceOnset: () =>" in app
    assert "bridge({ type: 'micState', on: MIC.on })" in app


# --- Swift (private app folder; skipped when absent) -------------------------------------------------------------

