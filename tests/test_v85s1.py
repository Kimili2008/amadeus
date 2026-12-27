"""V85S1: core-owned ASR / TTS behind `voice.engine` (core by default)."""

from __future__ import annotations

import array
import base64
import io
import urllib.error
import json
import socket
import urllib.request
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.config import AmadeusConfig, VoiceConfig
from core.hub import MAX_BODY, Hub
from core.voice.asr import ASRError, SenseVoiceASR, build_asr, decode_audio, resample
from core.voice.service import VoiceService, body_limit, build_voice_service
from core.voice.text import speech_text, split_reply
from core.voice.tts import Audio, FishTTS, OpenAITTS, TTSError, build_tts, pcm_to_wav, wav_info
from core.voice_bridge import VoiceBridge

JP1 = "\u3053\u3093\u306b\u3061\u306f\u3002"          # konnichiwa.
JP2 = "\u305d\u3046\u306d"                                # sou ne


def wav_bytes(n: int = 1600, rate: int = 16000, channels: int = 1, value: int = 1000) -> bytes:
    return pcm_to_wav(array.array("h", [value] * (n * channels)).tobytes(), rate, channels)


# --- gate -------------------------------------------------------------------------------------------


class FakeHub:
    def __init__(self) -> None:
        self.routes: dict = {}
        self.gets: dict = {}
        self.limits: dict = {}
        self.events: list = []

    def on(self, route, fn):
        self.routes[route] = fn

    def on_get(self, route, fn):
        self.gets[route] = fn

    def allow_body(self, route, n):
        self.limits[route] = n

    def publish(self, name, data):
        self.events.append((name, data))


def test_default_engine_is_core():
    assert VoiceConfig().engine == "core"
    assert AmadeusConfig().voice.engine == "core"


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




def test_core_engine_registers_routes_and_body_limit():
    cfg = AmadeusConfig()
    cfg.voice.engine = "core"
    cfg.tts.backend = "api"
    hub = FakeHub()
    # the default voice is off: text only, and no key is asked for
    bridge = VoiceBridge().register(hub)
    svc = build_voice_service(cfg, hub, relay=bridge, env={}, log=lambda _m: None)
    assert svc is not None
    assert {"voice/tts", "voice/asr", "voice/turn"} <= set(hub.routes)
    assert hub.limits["voice/turn"] == body_limit(cfg.voice.max_audio_s) > MAX_BODY
    assert hub.gets["voice/engine"]()["tts"] == {"provider": None, "setting": "off", "chain": []}
    # text-only /voice/asr bodies still reach the UI84S2 relay
    assert hub.routes["voice/asr"]({"text": "hi"}) == (200, {"ok": True})
    assert hub.events[-1] == ("voice.asr", {"text": "hi", "final": True})


# --- text split -------------------------------------------------------------------------------------


def test_split_bilingual_loose_marker_and_math():
    reply = f"[smile] {JP1}$x^2$ ||EN|| Hello. $x^2$\n[neutral] {JP2} |EN| Right.\nPlain English line."
    lines = split_reply(reply)
    assert lines[0] == {"speech": JP1, "subtitle": "Hello. $x^2$"}
    assert lines[1] == {"speech": JP2, "subtitle": "Right."}
    assert lines[2] == {"speech": "", "subtitle": "Plain English line."}
    assert speech_text(reply) == f"{JP1} {JP2}"


def test_split_monolingual_and_parentheses():
    assert speech_text("[happy] Hello there (aside).") == "Hello there ."
    assert speech_text("") == "" and split_reply(None) == []
    assert speech_text(f"{JP1}\uff08\u7b11\uff09") == JP1  # fullwidth parenthesised text is not spoken


# --- audio decoding ---------------------------------------------------------------------------------


def test_decode_wav_stereo_and_raw():
    s, r = decode_audio(wav_bytes(100, 44100, channels=2))
    assert r == 44100 and len(s) == 100 and abs(s[0] - 1000 / 32768) < 1e-6
    s, r = decode_audio(array.array("h", [0, 16384]).tobytes(), "pcm16", 16000)
    assert s == [0.0, 0.5] and r == 16000
    s, r = decode_audio(array.array("f", [0.25]).tobytes(), "f32", 16000)
    assert s == [0.25]
    with pytest.raises(ASRError):
        decode_audio(b"nope")
    with pytest.raises(ASRError):
        decode_audio(b"\0\0", "pcm16")


def test_resample_length():
    assert len(resample([0.0] * 44100, 44100, 16000)) == 16000
    assert resample([1.0, 2.0], 16000, 16000) == [1.0, 2.0]


def test_asr_missing_model_is_an_error(tmp_path):
    asr = SenseVoiceASR(tmp_path, python=None)
    with pytest.raises(ASRError):
        asr.transcribe([0.1] * 16000, 16000)
    assert asr.transcribe([0.1] * 10, 16000) == ""  # too short: not even loaded


# --- TTS adapters -----------------------------------------------------------------------------------


class CtxOpener:
    def __init__(self, data: bytes) -> None:
        self.data, self.reqs = data, []

    def open(self, req, timeout=None):
        self.reqs.append(req)
        data = self.data

        class R(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return R(data)


def test_fish_request_and_wav():
    op = CtxOpener(b"\x01\x00" * 4410)
    tts = FishTTS("SECRET-KEY", reference_id="ref1", model="m1", sample_rate=44100, opener=op)
    audio = tts.synth(JP1)
    req = op.reqs[0]
    body = json.loads(req.data)
    assert req.full_url == "https://api.fish.audio/v1/tts"
    assert body["text"] == JP1 and body["reference_id"] == "ref1" and body["format"] == "pcm"
    assert req.get_header("Model") == "m1" and req.get_header("Authorization") == "Bearer SECRET-KEY"
    assert wav_info(audio.wav) == (44100, pytest.approx(0.1))
    assert "SECRET" not in json.dumps(tts.describe())


def test_fish_without_key():
    with pytest.raises(TTSError) as exc:
        FishTTS("", opener=CtxOpener(b"")).synth("x")
    assert "key" in str(exc.value)


def test_openai_compatible_tts():
    op = CtxOpener(wav_bytes(2205, 22050))
    audio = OpenAITTS(base_url="http://127.0.0.1:8880/v1", model="kurisu", voice="Neutral", opener=op).synth("x")
    assert op.reqs[0].full_url == "http://127.0.0.1:8880/v1/audio/speech"
    assert json.loads(op.reqs[0].data)["response_format"] == "wav"
    assert audio.sample_rate == 22050 and audio.duration_s == pytest.approx(0.1)


def test_build_tts_picks_configured_backend():
    cfg = AmadeusConfig()
    cfg.tts.api.model = "s9"
    cfg.tts.local.model = "kurisu"
    cfg.voice.tts.provider = "auto"
    cfg.tts.backend = "api"
    fish = build_tts(cfg, {"FISH_API_KEY": "k"})
    assert isinstance(fish, FishTTS) and not fish.reference_id and fish.model == "s9"  # that voice is a character's
    cfg.tts.backend = "local"
    local = build_tts(cfg, {})
    assert isinstance(local, OpenAITTS) and local.model == "kurisu"
    cfg.tts.backend = "edge"
    with pytest.raises(TTSError):
        build_tts(cfg, {})


# --- service ----------------------------------------------------------------------------------------


class FakeASR:
    name = "fake"

    def __init__(self, text: str = JP2) -> None:
        self.text, self.calls = text, []

    def transcribe(self, samples, rate):
        self.calls.append((len(samples), rate))
        return self.text

    def describe(self):
        return {"provider": "fake"}


class FakeTTS:
    name = "fake"

    def __init__(self) -> None:
        self.said: list = []

    def synth(self, text):
        self.said.append(text)
        return Audio(wav_bytes(), 16000, 0.1)

    def describe(self):
        return {"provider": "fake"}


class FakeDialogue:
    enabled = True

    def __init__(self, reply: str) -> None:
        self.reply, self.got = reply, []

    def chat(self, body):
        self.got.append(body)
        return 200, {"ok": True, "turn_id": "t1", "status": "done", "reply": self.reply}


def svc(reply: str = f"[smile] {JP1} ||EN|| Hello.", **kw):
    hub = FakeHub()
    s = VoiceService(asr=kw.get("asr") or FakeASR(), tts=kw.get("tts") or FakeTTS(),
                     dialogue=kw.get("dialogue", FakeDialogue(reply))).register(hub)  # fmt: skip
    return s, hub


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def test_tts_route_speaks_only_japanese():
    s, _ = svc()
    code, out = s.synth({"text": f"[smile] {JP1} ||EN|| Hello."})
    assert code == 200 and out["speech"] == JP1 and s.tts.said == [JP1]
    assert wav_info(base64.b64decode(out["audio"]))[0] == 16000
    assert s.synth({"text": ""})[0] == 400
    code, out = s.synth({"text": "Only English"})
    assert code == 200 and out["speech"] == "Only English"


def test_tts_route_nothing_to_say():
    s, _ = svc()
    code, out = s.synth({"text": "$x^2$"})
    assert code == 200 and out["audio"] is None and s.tts.said == []


def test_asr_route_audio():
    s, hub = svc()
    code, out = s.recognize({"audio": b64(wav_bytes(16000, 16000))})
    assert code == 200 and out["text"] == JP2
    assert hub.events[-1] == ("voice.asr", {"text": JP2, "final": True})
    assert s.recognize({"audio": "!!"})[0] == 400
    assert s.recognize({"audio": b64(b"\0\0"), "format": "pcm16"})[0] == 400  # no sample_rate


def test_asr_route_too_long():
    s, _ = svc()
    s.max_audio_s = 0.5
    assert s.recognize({"audio": b64(wav_bytes(16000, 16000))})[0] == 413


def test_turn_full_audio_path():
    s, hub = svc()
    code, out = s.turn({"audio": b64(wav_bytes(16000, 16000))})
    assert code == 200 and out["text"] == JP2 and out["speech"] == JP1 and out["audio"]
    assert out["lines"] == [{"speech": JP1, "subtitle": "Hello."}] and out["turn_id"] == "t1"
    assert s.dialogue.got[0]["text"] == JP2
    states = [d["state"] for n, d in hub.events if n == "voice.state"]
    assert states == ["thinking", "speaking"]
    assert all(d.get("source") == "core" for n, d in hub.events if n == "voice.state")


def test_turn_text_and_silence_and_no_dialogue():
    s, hub = svc()
    assert s.turn({"text": "hi"})[0] == 200
    s2, hub2 = svc(asr=FakeASR(""))
    code, out = s2.turn({"audio": b64(wav_bytes(16000, 16000))})
    assert code == 200 and out["heard"] is False and s2.dialogue.got == []
    assert [d["state"] for n, d in hub2.events if n == "voice.state"] == ["thinking", "idle"]
    s3, _ = svc(dialogue=None)
    assert s3.turn({"text": "hi"})[0] == 503
    assert s3.turn({})[0] == 400


def test_turn_busy():
    s, _ = svc()
    s._turn.acquire()
    try:
        assert s.turn({"text": "hi"})[0] == 409
    finally:
        s._turn.release()


def test_turn_tts_failure_goes_idle():
    class BadTTS(FakeTTS):
        def synth(self, text):
            raise TTSError("down")

    s, hub = svc(tts=BadTTS())
    code, out = s.turn({"text": "hi"})
    assert code == 502 and out["reply"] and "tts" in out["error"]
    assert [d["state"] for n, d in hub.events if n == "voice.state"][-1] == "idle"


# --- real hub: body limit only for audio routes ------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _post(url: str, body: dict) -> int:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})  # fmt: skip
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


def test_hub_body_limit_per_route():
    hub = Hub(_free_port()).start()
    try:
        VoiceService(asr=FakeASR(), tts=FakeTTS(), dialogue=None).register(hub)
        big = b64(wav_bytes(48000, 16000))  # 3 s, ~128 KB base64: over MAX_BODY
        assert len(big) > MAX_BODY
        assert _post(f"{hub.url}/voice/asr", {"audio": big}) == 200
        assert _post(f"{hub.url}/voice/state", {"state": "idle", "pad": "x" * MAX_BODY}) == 413
    finally:
        hub.stop()


# --- real SenseVoice in its own worker venv (skipped when it is not on this machine) ---------------------


def test_real_worker_loads_and_hears_silence():
    cfg = AmadeusConfig()
    built = build_asr(cfg)
    asr = getattr(built, "local", built)  # ASR-V2: FallbackASR(cloud, local); the SenseVoice worker is .local
    if not asr.model.is_file():
        pytest.skip("local SenseVoice model unavailable")
    pytest.importorskip("sherpa_onnx")
    try:
        text = asr.transcribe([0.0] * 16000, 16000)
        assert isinstance(text, str) and asr.mode in ("inproc", "worker")
    finally:
        asr.close()
