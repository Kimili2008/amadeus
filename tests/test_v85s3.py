"""V85S3: mic in /ui, core ASR endpoint, barge-in, voice state, and the old relay staying silent.

No literal CJK here (repo hygiene): Japanese / Chinese text uses \\u escapes.
"""

from __future__ import annotations

import array
import asyncio
import base64
import json
import math
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from core.config import REPO_ROOT, AmadeusConfig
from core.dialogue.loop import TurnHandle
from core.dialogue.service import DialogueService
from core.voice.asr import clean_transcript, silence_reason
from core.voice.service import VoiceService, build_voice_service
from core.voice.stream import SpeechStreamer
from core.voice.tts import TTSError
from core.voice_bridge import VoiceBridge



ROOT = Path(__file__).resolve().parents[1]
JA = "\u4eca\u65e5\u306f\u3044\u3044\u5929\u6c17\u3067\u3059\u306d\u3002"   # kyou wa ii tenki desu ne.
ZH = "\u4f60\u597d\uff0c\u4eca\u5929\u600e\u4e48\u6837\uff1f"              # ni hao, jintian zenmeyang?
JA_SENTS = ["\u3042\u3002", "\u3044\u3002", "\u3046\u3002", "\u3048\u3002", "\u304a\u3002"]


def tone(seconds: float, rate: int = 16000, amp: float = 0.3) -> bytes:
    n = int(seconds * rate)
    return array.array("h", [int(amp * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(n)]).tobytes()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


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

    def names(self):
        return [n for n, _ in self.events]


class FakeASR:
    name = "fake"

    def __init__(self, text: str = JA) -> None:
        self.text, self.calls = text, 0

    def transcribe(self, samples, rate):
        self.calls += 1
        return self.text

    def describe(self):
        return {"provider": "fake"}


class SlowTTS:
    """Streams many small chunks slowly, so an interrupt lands mid-sentence."""

    name = "fish"
    sample_rate = 1000

    def __init__(self, chunks: int = 40, delay: float = 0.02) -> None:
        self.chunks, self.delay, self.said = chunks, delay, []

    def stream(self, text):
        self.said.append(text)
        for _ in range(self.chunks):
            time.sleep(self.delay)
            yield tone(0.02, 1000)

    def describe(self):
        return {"provider": "fake"}


class FakeLoop:
    def __init__(self) -> None:
        self.current: TurnHandle | None = None


class FakeDialogue:
    enabled = True
    plugins = None

    def __init__(self, publish) -> None:
        self.publish = publish
        self.loop = FakeLoop()

    def chat(self, body):
        return 200, {"reply": ""}


def core_svc(asr=None):
    cfg = AmadeusConfig()
    cfg.voice.engine = "core"
    hub = FakeHub()
    dlg = FakeDialogue(hub.publish)
    svc = build_voice_service(cfg, hub, relay=VoiceBridge().register(hub), dialogue=dlg, env={}, log=lambda _m: None)
    svc.asr = asr or FakeASR()
    svc.streamer.fallback = svc.streamer.voices = None  # the test's own `streamer.tts` speaks
    return svc, hub, dlg


def wait_for(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


# --- ASR endpoint: text, empty and noise ------------------------------------------------------------------


def test_asr_endpoint_from_ui_returns_text_without_sse_echo():
    svc, hub, _ = core_svc()
    code, out = hub.routes["voice/asr"]({"audio": b64(tone(1.0)), "format": "pcm16", "sample_rate": 16000,
                                         "source": "ui"})  # fmt: skip
    assert code == 200 and out == {"ok": True, "text": JA}
    assert "voice.asr" not in hub.names()  # the page shows the words itself and posts /turn (typed path)
    code, out = hub.routes["voice/asr"]({"audio": b64(tone(1.0)), "format": "pcm16", "sample_rate": 16000})
    assert out["text"] == JA and hub.events[-1] == ("voice.asr", {"text": JA, "final": True})
    assert hub.limits["voice/asr"] > 1_000_000  # 30 s of 16 kHz PCM16 in base64 fits


def test_short_and_quiet_audio_never_reach_the_model():
    asr = FakeASR()
    svc, hub, _ = core_svc(asr)
    short = hub.routes["voice/asr"]({"audio": b64(tone(0.1)), "format": "pcm16", "sample_rate": 16000})
    quiet = hub.routes["voice/asr"]({"audio": b64(tone(1.0, amp=0.001)), "format": "pcm16", "sample_rate": 16000})
    assert short == (200, {"ok": True, "text": "", "dropped": "short"})
    assert quiet == (200, {"ok": True, "text": "", "dropped": "quiet"})
    assert asr.calls == 0 and "voice.asr" not in hub.names()


@pytest.mark.parametrize("noise", ["", "  ", "\u3002", "...", "\u3093\u3002", "\u55ef\u3002", "Um.", "Hmm?", "the"])
def test_noise_only_results_are_dropped(noise):
    svc, hub, _ = core_svc(FakeASR(noise))
    code, out = hub.routes["voice/asr"]({"audio": b64(tone(1.0)), "format": "pcm16", "sample_rate": 16000})
    assert code == 200 and out["text"] == "" and out["dropped"] == "empty"
    assert "voice.asr" not in hub.names()


def test_japanese_chinese_english_are_kept():
    for text in (JA, ZH, "What time is it?", "Yes.", "\u306f\u3044\u3002"):
        assert clean_transcript(text) == text
    assert silence_reason([], 16000) == "short"
    assert silence_reason([0.2, -0.2] * 8000, 16000) is None


def test_asr_errors_answer_503_and_bad_audio_400():
    class Broken(FakeASR):
        def transcribe(self, samples, rate):
            from core.voice.asr import ASRError

            raise ASRError("worker gone")

    svc, hub, _ = core_svc(Broken())
    assert hub.routes["voice/asr"]({"audio": b64(tone(1.0)), "format": "pcm16", "sample_rate": 16000})[0] == 503
    assert hub.routes["voice/asr"]({"audio": "%%%"})[0] == 400


def test_warm_loads_once_in_background():
    from core.voice.asr import SenseVoiceASR

    a = SenseVoiceASR("/nonexistent-model-dir", python=None)
    assert a.warm() is False and a.mode is None  # cannot load: False, no raise


# --- barge-in --------------------------------------------------------------------------------------------


def test_interrupt_cancels_tts_stream_queue_and_turn():
    svc, hub, dlg = core_svc()
    svc.streamer.tts = SlowTTS()
    handle = TurnHandle()
    dlg.loop.current = handle
    tid = handle.id
    dlg.publish("reply.delta", {"text": " ".join(JA_SENTS), "turn_id": tid})  # 5 sentences queued
    assert wait_for(lambda: sum(1 for n, d in hub.events if n == "voice.audio") >= 3)
    code, out = hub.routes["voice/interrupt"]({"turn_id": tid})
    assert code == 200 and out["tts_cut"] is True and out["dialogue_cut"] is True and out["state"] == "listening"
    assert handle.cancelled  # the dialogue turn ends as `cancelled` = interrupted
    assert wait_for(lambda: "voice.done" in hub.names())
    done = [d for n, d in hub.events if n == "voice.done"][-1]
    assert done["status"] == "cancelled" and done["turn_id"] == tid
    n_audio = sum(1 for n, _ in hub.events if n == "voice.audio")
    # a late delta of the cut turn (the model was still streaming) is never spoken
    dlg.publish("reply.delta", {"text": JA, "turn_id": tid})
    dlg.publish("reply.done", {"text": "", "turn_id": tid, "status": "cancelled"})
    time.sleep(0.3)
    assert sum(1 for n, _ in hub.events if n == "voice.audio") <= n_audio + 1  # at most the chunk in flight
    assert len(svc.streamer.tts.said) == 1  # sentences 2..5 were never synthesised
    assert ("voice.state", {"state": "listening", "source": "core"}) in hub.events
    assert any(n == "voice.interrupted" and d["turn_id"] == tid for n, d in hub.events)
    # the next turn speaks normally
    svc.streamer.tts = SlowTTS(chunks=2, delay=0)
    dlg.publish("reply.delta", {"text": JA, "turn_id": "next"})
    dlg.publish("reply.done", {"text": JA, "turn_id": "next", "status": "done"})
    assert wait_for(lambda: any(n == "voice.done" and d["turn_id"] == "next" for n, d in hub.events))
    assert [d for n, d in hub.events if n == "voice.done"][-1]["status"] == "ok"


def test_interrupt_after_reply_done_still_reports_cancelled():
    """The model finished (reply.done queued behind the sentences) before the user barged in."""
    svc, hub, dlg = core_svc()
    svc.streamer.tts = SlowTTS()
    dlg.publish("reply.delta", {"text": " ".join(JA_SENTS), "turn_id": "late"})
    dlg.publish("reply.done", {"text": "", "turn_id": "late", "status": "done"})
    assert wait_for(lambda: sum(1 for n, d in hub.events if n == "voice.audio") >= 2)
    code, out = hub.routes["voice/interrupt"]({"turn_id": "late"})
    assert code == 200 and out["tts_cut"] is True and out["dialogue_cut"] is False
    assert wait_for(lambda: "voice.done" in hub.names())
    assert [d["status"] for n, d in hub.events if n == "voice.done"] == ["cancelled"]
    assert len(svc.streamer.tts.said) == 1


def test_interrupt_with_nothing_running_is_harmless():
    svc, hub, _ = core_svc()
    code, out = hub.routes["voice/interrupt"]({"listening": False})
    assert code == 200 and out["tts_cut"] is False and out["dialogue_cut"] is False and out["state"] == "idle"
    assert hub.gets["voice/engine"]()["interrupts"] == 1


def test_streamer_cancel_marks_a_turn_that_has_not_spoken_yet():
    sink: list = []
    st = SpeechStreamer(SlowTTS(chunks=1, delay=0), lambda n, d: sink.append((n, d)), log=lambda _m: None)
    assert st.cancel("t-early") is None
    st.feed("reply.delta", {"text": JA, "turn_id": "t-early"})
    time.sleep(0.1)
    assert not any(n == "voice.audio" for n, _ in sink)


# --- /voice/state transitions --------------------------------------------------------------------------------


def test_state_transitions_idle_listening_thinking_speaking_idle():
    svc, hub, _ = core_svc()
    route = hub.routes["voice/state"]
    seen = []
    for st in ("listening", "thinking", "speaking", "idle", "listening"):
        assert route({"state": st, "source": "ui"}) == (200, {"ok": True, "state": st})
        seen.append(hub.gets["voice/engine"]()["state"])
    assert seen == ["listening", "thinking", "speaking", "idle", "listening"]
    assert route({"state": "dancing", "source": "ui"})[0] == 400
    assert route({"state": "idle", "source": "martian"})[0] == 400
    assert hub.routes["voice/asr"]({"text": "hi"})[1]["ignored"]


def test_turn_states_and_error_returns_to_idle():
    class Dlg:
        enabled = True

        def chat(self, body):
            return 500, {"error": "model down"}

    hub = FakeHub()
    s = VoiceService(asr=FakeASR(), tts=None, dialogue=Dlg()).register(hub)
    code, _ = s.turn({"audio": b64(tone(1.0)), "format": "pcm16", "sample_rate": 16000})
    states = [d["state"] for n, d in hub.events if n == "voice.state"]
    assert code == 500 and states == ["thinking", "idle"] and s.state == "idle"
    hub.events.clear()
    s.asr = FakeASR("\u3093")  # noise only: no turn, back to idle
    code, out = s.turn({"audio": b64(tone(1.0)), "format": "pcm16", "sample_rate": 16000})
    assert code == 200 and out["heard"] is False
    assert [d["state"] for n, d in hub.events if n == "voice.state"] == ["thinking", "idle"]


# --- legacy mode unchanged ----------------------------------------------------------------------------------




def test_dialogue_status_says_voice_only_under_core():
    d = DialogueService("core")
    assert "voice" not in d.status()
    d.voice_engine = "core"
    assert d.status()["voice"] == "core"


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


# --- /ui -----------------------------------------------------------------------------------------------------


def test_ui_loads_mic_after_player_before_app_and_asks_for_aec():
    html = (ROOT / "ui" / "index.html").read_text()
    assert html.index('src="voice.js"') < html.index('src="mic.js"') < html.index('src="app.js"')
    mic = (ROOT / "ui" / "mic.js").read_text()
    for k in ("echoCancellation: true", "noiseSuppression: true", "autoGainControl: true", "'/voice/asr'"):
        assert k in mic
    app = (ROOT / "ui" / "app.js").read_text()
    assert app.count("MIC.start()") == 1 and "function micClick()" in app  # opened only from the click handler
    assert "'/voice/interrupt'" in app and "VOICE.stop('barge')" in app


NODE_HARNESS = r"""
const posts = [], logs = [], barge = [], said = [];
let speaking = false, proc = null;
global.window = global; global.addEventListener = () => {};
global.btoa = s => Buffer.from(s, 'binary').toString('base64');
Object.defineProperty(global, 'navigator', { configurable: true, value: { mediaDevices: { getUserMedia: async c => { global.constraints = c; return {
  getAudioTracks: () => [{ getSettings: () => ({ echoCancellation: true, noiseSuppression: true, autoGainControl: true }) }],
  getTracks: () => [{ stop() {} }] }; } } } });
class N { connect() {} disconnect() {} }
global.AudioContext = class { constructor() { this.sampleRate = 48000; this.state = 'running'; this.destination = new N(); }
  createMediaStreamSource() { return new N(); } createGain() { const g = new N(); g.gain = { value: 1 }; return g; }
  createScriptProcessor() { proc = new N(); return proc; } close() { return Promise.resolve(); } };
require(process.argv[2]);
const m = AmadeusMic.create({ post: (p, b) => { posts.push([p, b]); return Promise.resolve({ status: 200, body: { ok: true, text: p === '/voice/asr' ? 'hello' : '' } }); },
  isSpeaking: () => speaking, onUtterance: t => said.push(t), onBargeIn: () => barge.push(1), log: l => logs.push(l) });
function feed(ms, amp) {   // 48 kHz blocks of 2048 samples
  const n = Math.round(48 * ms); let i = 0;
  while (i < n) { const k = Math.min(2048, n - i), d = new Float32Array(k);
    for (let j = 0; j < k; j++) d[j] = amp * Math.sin(2 * Math.PI * 220 * (i + j) / 48000);
    proc.onaudioprocess({ inputBuffer: { getChannelData: () => d } }); i += k; }
}
(async () => {
  const before = posts.length;
  const ok = await m.start();
  if (!ok) { console.error(logs.join('\n')); process.exit(3); }
  const out = { ok, constraints: global.constraints, states: [] };
  feed(600, 0.001);                               // room tone
  out.states.push(m.state);
  feed(600, 0.3); out.states.push(m.state);       // speech -> hearing
  feed(1600, 0.001);                              // hangover (HANG_MS 1500 since qwen3-asr) ends the utterance
  await new Promise(r => setTimeout(r, 20));
  const up = posts.filter(p => p[0] === '/voice/asr');
  out.uploads = up.length; out.fmt = up[0] && up[0][1].format; out.rate = up[0] && up[0][1].sample_rate; out.src = up[0] && up[0][1].source;
  out.samples = up[0] ? Buffer.from(up[0][1].audio, 'base64').length / 2 : 0;
  out.said = said.slice();
  // blip while the voice plays: no barge, no upload
  m.resume(false); speaking = true;
  feed(150, 0.3); feed(1600, 0.001);
  out.blipBarge = barge.length; out.blipUploads = posts.filter(p => p[0] === '/voice/asr').length;
  // quiet echo residue while she speaks (under the barge bar): nothing
  feed(1500, 0.02); out.echoBarge = barge.length;
  // real speech over the voice: barge-in after BARGE_MS
  feed(500, 0.3); out.barge = barge.length; speaking = false; feed(1600, 0.001);
  await new Promise(r => setTimeout(r, 20));
  out.bargeUploads = posts.filter(p => p[0] === '/voice/asr').length;
  m.stop(); out.end = m.state; out.lastPost = posts[posts.length - 1];
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_mic_vad_upload_and_barge_in_in_node(tmp_path):
    h = tmp_path / "h.js"
    h.write_text(NODE_HARNESS)
    r = subprocess.run(["node", str(h), str(ROOT / "ui" / "mic.js")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["ok"] is True
    assert out["constraints"]["audio"]["echoCancellation"] is True
    assert out["states"] == ["listening", "hearing"]
    assert out["uploads"] == 1 and out["fmt"] == "pcm16" and out["rate"] == 16000 and out["src"] == "ui"
    assert 16000 * 2.1 < out["samples"] < 16000 * 2.7  # pre-roll 0.3 + speech 0.6 + hangover 1.5 s, at 16 kHz
    assert out["said"] == ["hello"]
    assert out["blipBarge"] == 0 and out["blipUploads"] == 1
    assert out["echoBarge"] == 0
    assert out["barge"] == 1 and out["bargeUploads"] == 2  # the barge-in utterance is transcribed as a turn
    assert out["end"] == "off" and out["lastPost"] == ["/voice/state", {"state": "idle", "source": "ui"}]


def test_no_tts_error_leaks_into_interrupt():
    svc, hub, dlg = core_svc()

    class Bad:
        name = "fish"
        sample_rate = 1000

        def stream(self, text):
            raise TTSError("down")

    svc.streamer.tts = Bad()
    assert hub.routes["voice/interrupt"]({})[0] == 200
