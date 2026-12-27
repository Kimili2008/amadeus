"""V85S2: the core speaks its own replies through /ui (SSE voice.audio / voice.done), only with voice.engine core."""

from __future__ import annotations

import array
import base64
import io
import json
import math
import shutil
import subprocess
import threading
import time
import urllib.error
from pathlib import Path

import pytest

from core.config import AmadeusConfig
from core.voice.service import build_voice_service
from core.voice.stream import LocalHealth, SpeechStreamer, peak_of, volumes_of
from core.voice.text import sentences_of, speech_units
from core.voice.tts import Audio, FishTTS, TTSError, pcm_to_wav, wav_to_pcm
from core.voice_bridge import VoiceBridge

ROOT = Path(__file__).resolve().parents[1]
JA = "\u3053\u3093\u306b\u3061\u306f\u3002"            # konnichiwa.
JB = "\u5143\u6c17\uff1f"                                # genki? (fullwidth ?)
JC = "\u305d\u3046\u306d\u3002"                          # sou ne.
MK = "||EN||"


def pcm(n: int, value: int = 8000) -> bytes:
    return array.array("h", [value if i % 2 else -value for i in range(n)]).tobytes()


# --- sentence split ------------------------------------------------------------------------------------


def test_sentences_of_japanese_and_ascii():
    assert sentences_of(JA + JB + JC) == [JA, JB, JC]
    assert sentences_of("Pi is 3.14 today. Right? Yes!") == ["Pi is 3.14 today.", "Right?", "Yes!"]
    assert sentences_of(JA + "\uff01") == [JA + "\uff01"]   # a lone "!" joins the sentence before
    assert sentences_of("") == []


def test_speech_units_speak_japanese_only_subtitle_rides_first_sentence():
    delta = f"[happy] {JA}{JB} {MK} Hello. How are you?\n{JC} |EN| Right.\nJust English here."
    units = speech_units(delta, MK)
    assert units == [{"speech": JA, "subtitle": "Hello. How are you?"},
                     {"speech": JB, "subtitle": ""},
                     {"speech": JC, "subtitle": "Right."},
                     {"speech": "", "subtitle": "Just English here."}]  # fmt: skip
    assert all(u["speech"].isascii() is False for u in units if u["speech"])


# --- volumes / peak (volume scheme) ------------------------------------------------------------------------


def test_volumes_match_rms_per_20ms_with_reference():
    rate = 1000                                # 20 samples per 20 ms slice
    data = array.array("h", [100] * 20 + [400] * 20 + [200] * 5).tobytes()
    vols, ref = volumes_of(data, rate)
    assert ref == pytest.approx(400.0)
    assert vols == [0.25, 1.0, 0.5]           # rms / max(rms); a short last slice counts
    vols2, ref2 = volumes_of(array.array("h", [200] * 20).tobytes(), rate, ref)
    assert vols2 == [0.5] and ref2 == ref      # the sentence keeps one scale (volume_ref)
    assert volumes_of(b"\x00\x00" * 10, rate)[0] == [0.0]
    assert peak_of(array.array("h", [0, -16384, 100]).tobytes()) == 0.5


# --- Fish streaming -------------------------------------------------------------------------------------


class StreamOpener:
    def __init__(self, data: bytes, fail_after: int | None = None) -> None:
        self.data, self.fail_after, self.reqs = data, fail_after, []

    def open(self, req, timeout=None):
        self.reqs.append(req)
        outer = self

        class R(io.BytesIO):
            got = 0

            def read(self, n=-1):
                if outer.fail_after is not None and self.got >= outer.fail_after:
                    raise ConnectionResetError("cut")
                out = super().read(n)
                self.got += len(out)
                return out

        return R(self.data)


def test_fish_stream_chunks_and_request():
    op = StreamOpener(pcm(1001))               # 2002 bytes
    fish = FishTTS("k", reference_id="test-voice-id-0000", opener=op)
    chunks = list(fish.stream(JA, first_bytes=400, chunk_bytes=1000))
    assert [len(c) for c in chunks] == [400, 1000, 602]
    assert all(len(c) % 2 == 0 for c in chunks)
    body = json.loads(op.reqs[0].data)
    assert body["format"] == "pcm" and body["reference_id"].startswith("test-voice") and body["text"] == JA
    assert op.reqs[0].get_header("Authorization") == "Bearer k"


def test_fish_stream_errors():
    with pytest.raises(TTSError):
        list(FishTTS("", opener=StreamOpener(b"")).stream(JA))

    class HTTP:
        def open(self, req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 402, "pay", {}, io.BytesIO(b"no credit"))

    with pytest.raises(TTSError, match="402"):
        list(FishTTS("k", opener=HTTP()).stream(JA))
    gen = FishTTS("k", opener=StreamOpener(pcm(2000), fail_after=400)).stream(JA, first_bytes=400, chunk_bytes=400)
    assert len(next(gen)) == 400
    with pytest.raises(TTSError, match="stream broke"):
        next(gen)


def test_wav_to_pcm_mono_and_stereo():
    mono = pcm(100)
    assert wav_to_pcm(pcm_to_wav(mono, 22050)) == (mono, 22050)
    st = array.array("h", [100, 300] * 10).tobytes()
    out, rate = wav_to_pcm(pcm_to_wav(st, 16000, 2))
    assert rate == 16000 and array.array("h", out).tolist() == [200] * 10


# --- streamer -------------------------------------------------------------------------------------------


class StreamTTS:
    name = "fish"
    sample_rate = 1000

    def __init__(self, parts: int = 2, fail: set | None = None, broke_after: set | None = None, delay: float = 0.0):
        self.parts, self.fail, self.broke_after, self.delay = parts, fail or set(), broke_after or set(), delay
        self.said: list[str] = []

    def stream(self, text):
        self.said.append(text)
        if self.delay:
            time.sleep(self.delay)
        if text in self.fail:
            raise TTSError("HTTP 500: down")
        for i in range(self.parts):
            if i == 1 and text in self.broke_after:
                raise TTSError("stream broke: ConnectionResetError")
            yield pcm(50, 8000 // (i + 1))


class LocalTTS:
    name = "openai"

    def __init__(self) -> None:
        self.said: list[str] = []

    def synth(self, text):
        self.said.append(text)
        return Audio(pcm_to_wav(pcm(40), 2000), 2000, 0.02)


class Sink:
    def __init__(self) -> None:
        self.events: list = []
        self.done = threading.Event()

    def __call__(self, name, data):
        self.events.append((name, data))
        if name == "voice.done":
            self.done.set()

    def audio(self, tid=None):
        return [d for n, d in self.events if n == "voice.audio" and (tid is None or d["turn_id"] == tid)]


def run_turn(streamer, sink, tid, deltas, status="ok"):
    for d in deltas:
        streamer.feed("reply.delta", {"text": d, "turn_id": tid})
    streamer.feed("reply.done", {"text": " ".join(deltas), "turn_id": tid, "status": status})
    assert sink.done.wait(5)


def test_streamer_events_in_order_with_volumes_and_subtitles():
    tts, sink = StreamTTS(parts=2), Sink()
    s = SpeechStreamer(tts, sink, log=lambda _m: None)
    run_turn(s, sink, "t1", [f"[neutral] {JA}{JB} {MK} Hello. Fine?", f"{JC} {MK} Right."])
    ev = sink.audio("t1")
    assert tts.said == [JA, JB, JC]                                     # Japanese only, sentence by sentence
    assert [e["seq"] for e in ev] == list(range(6))
    assert [(e["sentence"], e["part"], e["last"]) for e in ev] == [(0, 0, False), (0, 1, True), (1, 0, False),
                                                                   (1, 1, True), (2, 0, False), (2, 1, True)]  # fmt: skip
    assert [e["subtitle"] for e in ev] == ["Hello. Fine?", "", "", "", "Right.", ""]
    first = ev[0]
    assert first["format"] == "pcm16" and first["sample_rate"] == 1000 and first["channels"] == 1
    assert base64.b64decode(first["audio"]) == pcm(50, 8000)
    assert first["slice_length"] == 20 and len(first["volumes"]) == math.ceil(50 / 20)
    assert ev[0]["volumes"][0] == 1.0 and ev[1]["volumes"][0] == 0.5   # quieter part 1: one scale per sentence
    assert first["peak"] == pytest.approx(8000 / 32768, abs=1e-3) and first["provider"] == "fish"
    done = [d for n, d in sink.events if n == "voice.done"]
    assert done == [{"turn_id": "t1", "sentences": 3, "chunks": 6, "seconds": 0.3, "status": "ok"}]
    assert sink.events[-1][0] == "voice.done"


def test_streamer_pipelines_ahead_of_playback():
    # The worker publishes every sentence as soon as it is synthesised; nothing waits for the player.
    tts, sink = StreamTTS(parts=1, delay=0.01), Sink()
    s = SpeechStreamer(tts, sink, log=lambda _m: None)
    run_turn(s, sink, "t1", [JA + JB + JC + JA + JB])
    assert len(sink.audio()) == 5 and [e["sentence"] for e in sink.audio()] == [0, 1, 2, 3, 4]


def test_fallback_to_local_when_fish_fails_and_local_answers():
    tts, local, sink = StreamTTS(fail={JB}), LocalTTS(), Sink()
    s = SpeechStreamer(tts, sink, fallback=local, fallback_ok=lambda: True, log=lambda _m: None)
    run_turn(s, sink, "t1", [f"{JA}{JB} {MK} Hi. Ok?"])
    ev = sink.audio()
    assert local.said == [JB]
    assert [(e["sentence"], e["provider"]) for e in ev] == [(0, "fish"), (0, "fish"), (1, "openai")]
    assert ev[2]["sample_rate"] == 2000 and ev[2]["audio"] and ev[2]["last"] is True
    assert [d for n, d in sink.events if n == "voice.done"][0]["status"] == "ok"


def test_subtitle_only_when_fish_fails_and_local_is_down():
    tts, local, sink = StreamTTS(fail={JA}), LocalTTS(), Sink()
    logs: list[str] = []
    s = SpeechStreamer(tts, sink, fallback=local, fallback_ok=lambda: False, log=logs.append)
    run_turn(s, sink, "t1", [f"{JA} {MK} Hello."])
    (ev,) = sink.audio()
    assert ev["audio"] is None and ev["volumes"] == [] and ev["subtitle"] == "Hello." and "500" in ev["error"]
    assert local.said == []
    assert [d for n, d in sink.events if n == "voice.done"][0]["status"] == "no_audio"
    assert any(m.startswith("v85s2:") for m in logs)


def test_fish_breaking_mid_sentence_keeps_what_was_sent_no_second_voice():
    tts, local, sink = StreamTTS(parts=3, broke_after={JA}), LocalTTS(), Sink()
    s = SpeechStreamer(tts, sink, fallback=local, fallback_ok=lambda: True, log=lambda _m: None)
    run_turn(s, sink, "t1", [JA])
    ev = sink.audio()
    assert len(ev) == 1 and ev[0]["last"] is True and ev[0]["audio"] and local.said == []


def test_broken_tts_or_garbage_never_raises():
    class Boom:
        name = "fish"

        def stream(self, text):
            raise RuntimeError("bug")

    sink = Sink()
    s = SpeechStreamer(Boom(), sink, log=lambda _m: None)
    s.feed("reply.delta", {"text": None, "turn_id": "x"})
    s.feed("reply.delta", "not a dict")  # type: ignore[arg-type]
    s.feed("emotion", {"emotion": "happy"})
    run_turn(s, sink, "t1", [JA])
    assert sink.audio()[0]["audio"] is None


def test_new_turn_cancels_the_old_one():
    tts, sink = StreamTTS(parts=1, delay=0.15), Sink()
    s = SpeechStreamer(tts, sink, log=lambda _m: None)
    s.feed("reply.delta", {"text": JA + JB + JC, "turn_id": "old"})
    time.sleep(0.05)
    run_turn(s, sink, "new", [JC])
    deadline = time.time() + 5
    while time.time() < deadline and len([1 for n, _ in sink.events if n == "voice.done"]) < 2:
        time.sleep(0.02)
    done = {d["turn_id"]: d["status"] for n, d in sink.events if n == "voice.done"}
    assert done["old"] == "cancelled" and done["new"] == "ok"
    assert len(sink.audio("old")) < 3


def test_local_health_is_cached_and_any_http_answer_counts():
    clock = [0.0]

    class Op:
        calls = 0
        mode = "up"

        def open(self, req, timeout=None):
            Op.calls += 1
            if Op.mode == "down":
                raise urllib.error.URLError("refused")
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b""))

    h = LocalHealth("http://127.0.0.1:8880/v1", ttl_s=10, now=lambda: clock[0], opener=Op())
    assert h.url == "http://127.0.0.1:8880/v1/models"
    assert h.ok() is True and h.ok() is True and Op.calls == 1
    Op.mode, clock[0] = "down", 11.0
    assert h.ok() is False and Op.calls == 2


# --- wiring / gate --------------------------------------------------------------------------------------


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

    def chat(self, body):
        return 200, {"reply": ""}


def test_core_engine_tees_the_dialogue_sink():
    cfg = AmadeusConfig()
    cfg.voice.engine = "core"
    hub = FakeHub()
    dlg = FakeDialogue(hub.publish)
    svc = build_voice_service(cfg, hub, relay=VoiceBridge().register(hub), dialogue=dlg, env={}, log=lambda _m: None)
    assert svc.streamer is not None and dlg.publish is not hub.publish
    assert hub.gets["voice/engine"]()["streaming"] is True
    svc.streamer.tts = StreamTTS(parts=1)
    svc.streamer.fallback = svc.streamer.voices = None
    dlg.publish("reply.delta", {"text": f"{JA} {MK} Hello.", "turn_id": "t9"})
    dlg.publish("reply.done", {"text": "", "turn_id": "t9", "status": "ok"})
    deadline = time.time() + 5
    while time.time() < deadline and not any(n == "voice.done" for n, _ in hub.events):
        time.sleep(0.02)
    names = [n for n, _ in hub.events]
    assert names[0] == "reply.delta" and "reply.done" in names  # the SSE reply is unchanged and goes out first
    assert "voice.audio" in names and names[-1] == "voice.done"




def test_config_without_voice_block_defaults_to_core(tmp_path):
    # V85S5: independent of the live config (it may run voice.engine core): no `voice:` meant the old engine, the rollback
    assert _tmp_config(tmp_path, "timezone: UTC\n").voice.engine == "core"
    assert _tmp_config(tmp_path, "voice:\n  engine: olv\n").voice.engine == "core"
    assert _tmp_config(tmp_path, "voice:\n  engine: core\n").voice.engine == "core"


def _tmp_config(tmp_path, text: str):
    """V85S5: a config file of its own, so the test never depends on the live config/amadeus.yaml."""
    from core.config import REPO_ROOT, load_config

    p = tmp_path / "amadeus.yaml"
    p.write_text(text, encoding="utf-8")
    return load_config(p, base_dir=REPO_ROOT)


# --- /ui player -----------------------------------------------------------------------------------------


def test_ui_loads_the_player_before_app():
    html = (ROOT / "ui" / "index.html").read_text()
    assert html.index('src="voice.js"') < html.index('src="app.js"')
    app = (ROOT / "ui" / "app.js").read_text()
    assert "on(es, 'voice.audio', VOICE.audio)" in app and "VOICE.stop(true)" in app


NODE_HARNESS = r"""
const fs = require('fs');
const posts = [], logs = [], started = [];
let now = 0;
class Param { constructor() { this.value = 1; } }
class Node { connect() {} disconnect() {} }
class Gain extends Node { constructor() { super(); this.gain = new Param(); } }
class Src extends Node { start(t) { this.t = t; started.push(this); } stop() {} }
class Ctx {
  constructor() { this.state = 'running'; this.destination = new Node(); }
  get currentTime() { return now; }
  resume() { return Promise.resolve(); }
  createGain() { return new Gain(); }
  createAnalyser() { const a = new Node(); a.fftSize = 1024; a.getFloatTimeDomainData = () => {}; return a; }
  createBufferSource() { return new Src(); }
  createBuffer(c, n, rate) { const d = new Float32Array(n); return { duration: n / rate, getChannelData: () => d }; }
}
global.window = { AudioContext: Ctx }; global.addEventListener = () => {};
global.atob = s => Buffer.from(s, 'base64').toString('binary');
console.log = m => logs.push(String(m));
eval(fs.readFileSync(process.argv[2], 'utf8'));
const p = window.AmadeusVoice.create({ post: (path, b) => posts.push(b.state) });
const pcm = v => { const b = Buffer.alloc(1600); for (let i = 0; i < 800; i++) b.writeInt16LE(i % 2 ? v : -v, 2 * i); return b.toString('base64'); };   // 0.1 s at 8 kHz
const ev = (seq, sentence, part, v) => ({ turn_id: 't1', seq, sentence, part, audio: pcm(v), sample_rate: 8000, volumes: [0.5, 1], slice_length: 20 });
p.audio(ev(1, 0, 1, 1000));            // out of order: waits for seq 0
const waited = started.length;
p.audio(ev(0, 0, 0, 1000));            // quiet (peak ~0.03): raised, capped at x4
p.audio({ turn_id: 't1', seq: 2, sentence: 1, part: 0, audio: null, volumes: [] });   // subtitle only
p.audio(ev(3, 2, 0, 30000));           // loud: gain 1.0, never below
now = 0.05; const lvl = p.level();
p.done({ turn_id: 't1' });
const beforeEnd = posts.slice();
for (const s of started) s.onended();
p.audio({ turn_id: 't2', seq: 0, sentence: 0, part: 0, audio: pcm(20000), sample_rate: 8000, volumes: [1] });
p.stop();
p.audio({ turn_id: 't2', seq: 1, sentence: 0, part: 1, audio: pcm(20000), sample_rate: 8000, volumes: [1] });
console.error(JSON.stringify({ waited, starts: started.map(s => +s.t.toFixed(3)), posts, beforeEnd, logs, lvl, stats: p.stats() }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_player_order_gain_and_idle_in_node(tmp_path):
    h = tmp_path / "h.js"
    h.write_text(NODE_HARNESS)
    r = subprocess.run(["node", str(h), str(ROOT / "ui" / "voice.js")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stderr.strip().splitlines()[-1])
    assert out["waited"] == 0
    s = out["starts"]
    assert len(s) == 4 and s[0] == pytest.approx(0.04) and s[1] == pytest.approx(0.14) and s[2] == pytest.approx(0.24)
    assert out["lvl"] == 0.5                                    # 10 ms into the first chunk: volumes[0]
    assert out["beforeEnd"] == ["speaking"]                    # idle only when the queue has drained
    assert out["posts"] == ["speaking", "idle", "speaking", "idle"]
    play = [m for m in out["logs"] if m.startswith("v85s2: play")]
    assert len(play) == 2 + 1 and "gain=4" in play[0] and "gain=1 " in play[1] and "master=1" in play[0]
    assert out["stats"]["gain"] >= 1
