"""AMA-138: a missing key of the voice is found, and a tutorial is spoken by default."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.keys as keys
from core.config import AmadeusConfig
from core.voice import edge
from core.voice.edge_token import sec_ms_gec
from core.voice.router import VoiceRouter
from core.voice.stream import SpeechStreamer
from core.voice.tts import SystemTTS, TTSError, pcm_to_wav

NAME = "AMA138_TEST_KEY"


@pytest.fixture
def rc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "rc"
    path.write_text(f"echo noise\nexport {NAME}=secret-value\n")
    monkeypatch.setattr(keys, "ZSHRC", path)
    monkeypatch.setattr(keys, "_asked", set())
    monkeypatch.setenv(NAME, "")          # restored after the test
    return path


def router(path: Path | None = None, *, fish: bool = False, env: dict | None = None, told: list | None = None) -> VoiceRouter:
    cfg = AmadeusConfig()
    cfg.tts.api.api_key_env = NAME
    voice = SimpleNamespace(provider="fish", voice_id="voice-1")
    plugins = SimpleNamespace(active=SimpleNamespace(voice=voice), allowed=lambda _c: True) if fish else None
    return VoiceRouter(cfg, plugins, env=env, path=path, log=(told if told is not None else []).append)


def names(chain: list) -> list[str]:
    return [t.name for t in chain]


@pytest.mark.skipif(not Path("/bin/zsh").exists(), reason="no zsh")
def test_the_plugin_voice_finds_a_key_the_launcher_did_not_pass(rc: Path) -> None:
    told: list[str] = []
    chain = router(fish=True, told=told).chain()
    assert names(chain) == ["fish"] and chain[0].describe()["key"] and os.environ[NAME] == "secret-value"
    assert told == [f"keys: {NAME} loaded from ~/.zshrc"]


def test_a_key_that_is_nowhere_is_asked_for_once(rc: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list = []
    monkeypatch.setattr(keys.subprocess, "run", lambda *a, **k: runs.append(a) or SimpleNamespace(stdout=""))
    voice = router(fish=True)
    assert voice.chain() == voice.chain() == [] and len(runs) == 1
    assert not keys.ensure_key("X; echo y") and len(runs) == 1
    assert router(fish=True, env={}).chain() == [] and len(runs) == 1       # a given environment is taken as it is


def test_a_tutorial_is_spoken_until_the_user_says_off(tmp_path: Path) -> None:
    path = tmp_path / "voice.json"
    voice = router(path)
    assert voice.chain() == [] and names(voice.chain(tutorial=True)) == ["edge", "system"]
    assert voice.chain(tutorial=True)[1].by_language == SystemTTS.GENTLE
    assert voice.get()["speaking"] == [] and voice.get()["tutorial"] == ["edge", "system"]
    assert names(router(fish=True, env={NAME: "k"}).chain(tutorial=True)) == ["fish", "edge", "system"]    # the plugin's own first
    assert voice.set({"provider": "off"})[0] == 200
    assert voice.chain(tutorial=True) == [] == router(path).chain(tutorial=True)


def test_the_gentle_voice_follows_the_language() -> None:
    asked: list = []

    def run(args: list, **_k: object) -> SimpleNamespace:
        asked.append(args[args.index("-v") + 1])
        Path(args[args.index("-o") + 1]).write_bytes(pcm_to_wav(b"\1\0" * 100, 22050))
        return SimpleNamespace(returncode=0)

    tts = SystemTTS(by_language=SystemTTS.GENTLE, run=run)
    for lang in ("zh", "en", "ja"):
        tts.synth("x", lang)
    assert asked == ["Tingting", "Samantha", "Kyoko"]


def test_only_a_tutorial_uses_its_voices() -> None:
    class Tone:
        name = "tone"

        def synth(self, _text: str) -> SimpleNamespace:
            return SimpleNamespace(wav=pcm_to_wav(b"\1\0" * 400, 22050))

    out: list = []
    s = SpeechStreamer(None, lambda n, p: out.append((n, p)), log=lambda _m: None)
    s.voices, s.tutorial_voices = (lambda: []), (lambda: [Tone()])

    def status(n: int) -> str:
        end = time.monotonic() + 5
        while time.monotonic() < end:
            done = [p for name, p in out if name == "voice.done"]
            if len(done) == n:
                return done[-1]["status"]
            time.sleep(0.01)
        raise AssertionError("no voice.done")

    s.say("One.")
    assert status(1) == "no_audio"
    s.say("Two.", tutorial=True)
    assert status(2) == "ok"
    s.feed("reply.speech", {"turn_id": "t", "text": "Three.", "task_kind": "tutorial"})
    s.feed("reply.done", {"turn_id": "t", "status": "done"})
    assert status(3) == "ok"


# --- the neural voice of a tutorial ---------------------------------------------------------------

ZH = "\u6211\u4eec\u4e00\u8d77\u6765\u770b\u8fd9\u9053\u9898"
WAV = pcm_to_wav(b"\1\0" * 400, 24000)


def test_the_token_is_that_of_the_reference() -> None:
    want = "99E54519B490BE5C-E162DB0977FBDCB9B86DD8148BF1BCDC3C0303176CE39852A42B415935C20654"    # edge-tts 7.4.2
    assert sec_ms_gec(1_800_000_000) == sec_ms_gec(1_800_000_299.9) == want != sec_ms_gec(1_800_000_300)


@pytest.mark.parametrize(("text", "language", "want"), [
    (ZH, "zh", "zh"), (ZH, "en", "zh"), (ZH, "ja", "zh"), ("\u6b21\u306e\u554f\u984c", "zh", "ja"), ("\u554f\u984c", "ja", "ja"),
    ("Look at the next line.", "zh", "en"), ("Cauchy-Schwarz", "zh", "zh"), (f"{ZH} with the chain rule", "zh", "zh"),
    ("42", "ja", "ja"), ("Hello", None, "en"), ("42", None, "en"),
])  # fmt: skip
def test_the_neural_voice_follows_the_text(text: str, language: str | None, want: str) -> None:
    asked: list = []
    tts = edge.EdgeTTS(fetch=lambda _t, voice, **_k: asked.append(voice) or b"mp3", decode=lambda _m: WAV)
    assert tts.synth(text, language).sample_rate == 24000 and asked == [edge.VOICES[want]]


def test_a_wrong_clock_is_corrected_once() -> None:
    skews: list = []

    def fetch(_text: str, _voice: str, *, skew_s: float) -> bytes:
        skews.append(skew_s)
        if len(skews) == 1:
            raise edge.Refused(403, time.time() + 3600)
        return b"mp3"

    tts = edge.EdgeTTS(fetch=fetch, decode=lambda _m: WAV)
    tts.synth("One.")
    tts.synth("Two.")
    assert skews[0] == 0 and skews[1] == skews[2] == pytest.approx(3600, abs=5)


def test_a_silent_service_is_given_up_and_left_alone_for_a_while() -> None:
    clock, calls = [0.0], []

    def hang(*_a: object, **_k: object) -> bytes:
        calls.append(1)
        time.sleep(1)
        return b""

    tts = edge.EdgeTTS(fetch=hang, timeout_s=0.05, now=lambda: clock[0])
    began = time.monotonic()
    with pytest.raises(TTSError, match="timeout"):
        tts.synth("One.")
    assert time.monotonic() - began < 0.9 and not tts.ready() and calls == [1]
    clock[0] = 61.0
    assert tts.ready()


def test_the_next_voice_speaks_when_the_neural_one_fails() -> None:
    def offline(*_a: object, **_k: object) -> bytes:
        calls.append(1)
        raise OSError("offline")

    calls: list = []
    out: list = []
    said = SimpleNamespace(name="system", synth=lambda _t: SimpleNamespace(wav=WAV))
    s = SpeechStreamer(None, lambda n, p: out.append((n, p)), log=lambda _m: None)
    tts = edge.EdgeTTS(fetch=offline)
    s.voices, s.tutorial_voices = (lambda: []), (lambda: [tts, said])
    s.say("One. Two. Three.", tutorial=True)
    end = time.monotonic() + 5
    while time.monotonic() < end and not any(n == "voice.done" for n, _ in out):
        time.sleep(0.01)
    audio = [p for n, p in out if n == "voice.audio"]
    assert out[-1][1]["status"] == "ok" and audio and all(p["audio"] and p["provider"] == "system" for p in audio)
    assert calls == [1]        # not asked again for the later sentences


def frame(opcode: int, data: bytes, fin: bool = True) -> bytes:
    n = len(data)
    return bytes([opcode | 0x80 * fin]) + (bytes([n]) if n < 126 else b"\x7e" + n.to_bytes(2, "big")) + data


def test_the_messages_of_the_service_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    def audio(data: bytes, kind: bytes = b"\r\nContent-Type:audio/mpeg") -> bytes:
        head = b"X-RequestId:1" + kind + b"\r\nPath:audio\r\n"
        return len(head).to_bytes(2, "big") + head + data

    first = audio(b"A" * 300)
    whole = (frame(1, b"Path:turn.start\r\n\r\n{}") + frame(2, first[:50], fin=False) + frame(9, b"hi") + frame(0, first[50:])
             + frame(2, audio(b"B")) + frame(2, audio(b"", b"")))  # fmt: skip
    sent: list = []

    def serve(data: bytes) -> None:
        def opened(self: edge._Socket, *_a: object) -> None:
            self.read = io.BytesIO(data).read
        monkeypatch.setattr(edge._Socket, "__init__", opened)

    monkeypatch.setattr(edge._Socket, "send", lambda _s, data, opcode=1: sent.append((opcode, data)))
    monkeypatch.setattr(edge._Socket, "close", lambda _s: None)
    serve(whole + frame(1, b"X-RequestId:1\r\nPath:turn.end\r\n\r\n{}"))
    assert edge.fetch_mp3("a < b & c\x00", edge.VOICES["en"]) == b"A" * 300 + b"B"
    assert sent[-1] == (10, b"hi") and b"a &lt; b &amp; c </voice>" in sent[1][1]
    for cut in (whole, whole + frame(8, b"\x03\xef")):       # audio without its end is not taken for the whole
        serve(cut)
        with pytest.raises(TTSError, match="closed"):
            edge.fetch_mp3("x", edge.VOICES["en"])
