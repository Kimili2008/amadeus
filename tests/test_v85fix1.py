"""V85FIX1: barge-in in the live app. Speech onset over the voice (after the echo guard) stops the player within
~300 ms, cancels the core stream, and the utterance is still sent to ASR as a normal turn.

No literal CJK here (repo hygiene): Japanese text uses \\u escapes.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests.test_v85s3 import JA_SENTS, SlowTTS, core_svc, wait_for

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = Path(os.environ.get("AMADEUS_APP_DIR", str(Path.home() / "Developer" / "amadeus-app")))

MIC_HARNESS = r"""
const posts = [], logs = [], barge = [], said = [];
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
const m = AmadeusMic.create({
  post: (p, b) => { posts.push([p, b]); return Promise.resolve({ status: 200, body: { text: p === '/voice/asr' ? 'stop' : '' } }); },
  isSpeaking: () => speaking, sinceOnset: () => onset, onUtterance: t => said.push(t),
  onBargeIn: info => { barge.push(info); speaking = false; }, log: l => logs.push(l) });
let ms = 0;   // audio clock of the fed frames
function feed(dur, amp) { const n = Math.round(48 * dur); let i = 0;
  while (i < n) { const k = Math.min(2048, n - i), d = new Float32Array(k);
    for (let j = 0; j < k; j++) d[j] = amp * Math.sin(2 * Math.PI * 220 * (i + j) / 48000);
    proc.onaudioprocess({ inputBuffer: { getChannelData: () => d } }); i += k; } ms += dur; }
function syllables(total, amp) { for (let t = 0; t < total; t += 100) { feed(60, amp); feed(40, 0.001); } }  // gappy speech
const asr = () => posts.filter(p => p[0] === '/voice/asr');
(async () => {
  const out = {};
  await m.start(); feed(600, 0.002);
  const floor0 = m.stats().floor;
  // the voice starts: its onset burst inside the guard window -> no hearing, no barge
  speaking = true; onset = 0; feed(380, 0.3); out.guard = { state: m.state, barge: barge.length };
  // echo residue under the bar for 2 s while she speaks: no barge and the floor does not climb
  onset = 1000; feed(2000, 0.02); out.echo = { barge: barge.length, floorSame: m.stats().floor === floor0 };
  // a 150 ms blip over the voice: no barge
  feed(150, 0.3); feed(1600, 0.001); out.blip = { barge: barge.length, uploads: asr().length };
  // gappy speech over the voice (60 ms on / 40 ms off): barge-in from the sliding window
  speaking = true; m.resume(false); const t0 = ms; syllables(1500, 0.2); feed(1600, 0.001);
  await new Promise(r => setTimeout(r, 20));
  out.speech = { barge: barge.length, onsetMs: barge[0] && barge[0].onsetMs, uploads: asr().length, said: said.slice(),
    samples: asr()[0] ? Buffer.from(asr()[0][1].audio, 'base64').length / 2 : 0 };
  out.logs = logs.filter(l => l.startsWith('v85fix1'));
  console.log(JSON.stringify(out)); process.exit(0);
})();
"""


def run_node(tmp_path, harness: str, target: str) -> dict:
    h = tmp_path / "h.js"
    h.write_text(harness)
    r = subprocess.run(["node", str(h), str(ROOT / "ui" / target)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(next(ln for ln in r.stdout.splitlines() if ln.startswith("{")))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_barge_in_on_gappy_speech_after_the_guard_and_utterance_still_goes_to_asr(tmp_path):
    out = run_node(tmp_path, MIC_HARNESS, "mic.js")
    assert out["guard"] == {"state": "listening", "barge": 0}  # the voice's own onset never barges in
    assert out["echo"] == {"barge": 0, "floorSame": True}  # echo residue does not raise the bar
    assert out["blip"] == {"barge": 0, "uploads": 0}
    sp = out["speech"]
    assert sp["barge"] == 1 and sp["onsetMs"] <= 300  # stop decision within 300 ms of the speech onset
    assert sp["uploads"] == 1 and sp["said"] == ["stop"]  # the barge-in utterance is transcribed and sent as a turn
    assert sp["samples"] >= 16000 * 1.5  # the audio from the onset (pre-roll) is kept, not dropped
    start = [ln for ln in out["logs"] if ln.startswith("v85fix1: vad speech start")]
    assert start and "rms=" in start[-1] and "bar=" in start[-1] and "speaking=true" in start[-1]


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
for (let i = 0; i < 4; i++) p.audio(ev('say-1', i));
const out = { speakingBefore: p.speaking };
out.cut = p.stop('barge');
out.allStopped = started.every(s => s.stopped);
out.after = { speaking: p.speaking, queued: p.stats().queued, posts: posts.slice() };
const n = started.length; p.audio(ev('say-1', 4)); out.lateIgnored = started.length === n;   // chunk in flight
p.audio(ev('r2', 0)); out.nextPlays = started.length === n + 1;
process.stdout.write(JSON.stringify(out) + '\n');
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_barge_stop_silences_every_queued_chunk_and_drops_the_rest_of_the_turn(tmp_path):
    out = run_node(tmp_path, PLAYER_HARNESS, "voice.js")
    assert out["speakingBefore"] is True and out["cut"] == "say-1"
    assert out["allStopped"] is True and out["after"]["speaking"] is False and out["after"]["queued"] == 0
    assert out["after"]["posts"] == ["speaking"]  # 'barge': the page posts /voice/interrupt, no idle post here
    assert out["lateIgnored"] is True and out["nextPlays"] is True


def test_interrupt_cancels_a_said_line_in_flight_and_the_queued_sentences():
    svc, hub, _ = core_svc()
    svc.streamer.tts = SlowTTS()
    code, said = hub.routes["voice/say"]({"text": " ".join(JA_SENTS)})
    assert code == 200
    tid = said["turn_id"]
    assert wait_for(lambda: sum(1 for n, _ in hub.events if n == "voice.audio") >= 3)
    code, out = hub.routes["voice/interrupt"]({"turn_id": tid, "listening": True})
    assert code == 200 and out["tts_cut"] is True and out["state"] == "listening"
    assert wait_for(lambda: any(n == "voice.done" and d.get("turn_id") == tid for n, d in hub.events))
    assert [d["status"] for n, d in hub.events if n == "voice.done" and d.get("turn_id") == tid] == ["cancelled"]
    time.sleep(0.3)
    assert len(svc.streamer.tts.said) == 1  # the later sentences were never synthesised


def test_page_logs_barge_latency_interrupt_and_stops_before_posting():
    app = (ROOT / "ui" / "app.js").read_text()
    fn = app[app.index("  function bargeIn(info)") : app.index("  function micClick()")]
    assert fn.index("VOICE.stop('barge')") < fn.index("v85fix1: player stopped") < fn.index("'/voice/interrupt'")
    assert "latency=" in fn and "v85fix1: interrupt sent" in fn
    mic = (ROOT / "ui" / "mic.js").read_text()
    assert "v85fix1: vad speech start" in mic and "BARGE_LOUD_MS" in mic


@pytest.mark.skipif(not (APP_DIR / "Sources" / "Companion.swift").exists(), reason="private app folder not available")
def test_swift_forwards_v85fix_page_logs():
    s = (APP_DIR / "Sources" / "Companion.swift").read_text()
    fn = s[s.index("static func pageLogAllowed") :][:400]
    assert 'ev.hasPrefix("v85s")' in fn and 'ev.hasPrefix("v85fix")' in fn
