"""TTS adapters for core-owned voice (V85S1). Standard library only.

Speech providers:
- FishTTS      Fish Audio cloud, POST {base_url}/v1/tts, 16-bit mono PCM
- OpenAITTS    OpenAI-compatible server, POST {base_url}/audio/speech (e.g. the local
               Style-Bert-VITS2 server on :8880)

- SystemTTS    the voice of macOS (`say`)
- EdgeTTS      the neural voices of Microsoft Edge (core/voice/edge.py), for a tutorial only

`build_tts(cfg)` picks one from `voice.tts.provider` (auto = `tts.backend`: api -> fish, local -> openai);
core/voice/router.py puts the active plugin's voice in front of it. The Fish model and speed left null in `tts.api` fall
back to provider defaults. The API key comes from the environment
variable named in `tts.api.api_key_env`; it is never logged or returned.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_TEXT = 2000


# LANG: every backend takes the voice language as a plain `language` code (zh / en / ja) on synth / stream. The two
# current backends read the language from the text itself, so they only record it; a future backend that needs it
# (a per-language voice or model) uses it there. Nothing here is tied to one voice.


class TTSError(RuntimeError):
    """Synthesis failed (the message never contains the API key)."""


@dataclass
class Audio:
    wav: bytes
    sample_rate: int
    duration_s: float


def pcm_to_wav(pcm: bytes, sample_rate: int, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm[: len(pcm) // (2 * channels) * 2 * channels])
    return buf.getvalue()


def wav_info(data: bytes) -> tuple[int, float]:
    """(sample_rate, duration_s) of a PCM WAV. Raises TTSError for anything else."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            rate, frames = w.getframerate(), w.getnframes()
    except (wave.Error, EOFError) as exc:
        raise TTSError(f"not a PCM WAV ({exc})") from None
    return rate, (frames / rate if rate else 0.0)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener()


def _post(opener: Any, url: str, body: dict[str, Any], headers: dict[str, str], timeout_s: float) -> bytes:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", **headers})  # fmt: skip
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:200].decode("utf-8", "replace")
        raise TTSError(f"HTTP {exc.code}: {detail}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise TTSError(f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}") from None


class FishTTS:
    name = "fish"

    def __init__(self, api_key: str, *, reference_id: str | None = None, model: str = "s2.1-pro-free",
                 latency: str = "balanced", base_url: str = "https://api.fish.audio", sample_rate: int = 44100,
                 speed: float = 1.0, timeout_s: float = 20.0, opener: Any = None) -> None:  # fmt: skip
        self._key = api_key or ""
        self.reference_id = reference_id or None
        self.model = model
        self.latency = latency
        self.base_url = base_url.rstrip("/")
        self.sample_rate = int(sample_rate)
        self.speed = float(speed)
        self.timeout_s = timeout_s
        self.opener = opener or _opener()

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "model": self.model, "reference_id": self.reference_id,
                "sample_rate": self.sample_rate, "key": bool(self._key)}  # fmt: skip

    def synth(self, text: str, language: str | None = None) -> Audio:
        if not self._key:
            raise TTSError("no Fish API key in the environment")
        body: dict[str, Any] = {"text": text[:MAX_TEXT], "format": "pcm", "sample_rate": self.sample_rate,
                                "latency": self.latency, "normalize": True}  # fmt: skip
        if self.reference_id:
            body["reference_id"] = self.reference_id
        if self.speed != 1.0:
            body["prosody"] = {"speed": self.speed, "volume": 0}
        headers = {"Authorization": f"Bearer {self._key}", "model": self.model}
        pcm = _post(self.opener, f"{self.base_url}/v1/tts", body, headers, self.timeout_s)
        if len(pcm) < 2:
            raise TTSError("empty audio")
        return Audio(pcm_to_wav(pcm, self.sample_rate), self.sample_rate, (len(pcm) // 2) / self.sample_rate)


    def stream(self, text: str, *, first_bytes: int = 17640, chunk_bytes: int = 44100,
               language: str | None = None) -> Any:
        """V85S2: the same request, read as it arrives -> raw 16-bit mono PCM chunks (bytes). The first chunk
        is small (default 0.2 s at 44.1 kHz) so playback starts early; later ones are about 0.5 s. Errors
        before the first byte raise TTSError; errors mid-stream raise TTSError too (the caller keeps what it got)."""
        if not self._key:
            raise TTSError("no Fish API key in the environment")
        body: dict[str, Any] = {"text": text[:MAX_TEXT], "format": "pcm", "sample_rate": self.sample_rate,
                                "latency": self.latency, "normalize": True}  # fmt: skip
        if self.reference_id:
            body["reference_id"] = self.reference_id
        if self.speed != 1.0:
            body["prosody"] = {"speed": self.speed, "volume": 0}
        headers = {"Authorization": f"Bearer {self._key}", "model": self.model, "Content-Type": "application/json"}
        req = urllib.request.Request(f"{self.base_url}/v1/tts", data=json.dumps(body).encode("utf-8"),
                                     method="POST", headers=headers)  # fmt: skip
        try:
            resp = self.opener.open(req, timeout=self.timeout_s)
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:200].decode("utf-8", "replace")
            raise TTSError(f"HTTP {exc.code}: {detail}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise TTSError(f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}") from None
        try:
            want, buf = max(2, first_bytes), b""
            while True:
                try:
                    data = resp.read(want - len(buf))
                except (OSError, ValueError) as exc:
                    raise TTSError(f"stream broke: {type(exc).__name__}") from None
                if not data:
                    break
                buf += data
                if len(buf) >= want:
                    cut = len(buf) // 2 * 2
                    yield buf[:cut]
                    buf, want = buf[cut:], max(2, chunk_bytes)
            if len(buf) >= 2:
                yield buf[: len(buf) // 2 * 2]
        finally:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass


def wav_to_pcm(data: bytes) -> tuple[bytes, int]:
    """(16-bit mono PCM, sample_rate) of a WAV; stereo is mixed down. Raises TTSError for anything else."""
    import array

    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            ch, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as exc:
        raise TTSError(f"not a PCM WAV ({exc})") from None
    if width != 2:
        raise TTSError(f"unsupported WAV sample width {width}")
    if ch == 1:
        return frames, rate
    a = array.array("h")
    a.frombytes(frames[: len(frames) // (2 * ch) * 2 * ch])
    mono = array.array("h", (sum(a[i : i + ch]) // ch for i in range(0, len(a), ch)))
    return mono.tobytes(), rate


class OpenAITTS:
    name = "openai"

    def __init__(self, *, base_url: str, model: str, voice: str, api_key: str = "not-needed",
                 timeout_s: float = 20.0, opener: Any = None) -> None:  # fmt: skip
        self.base_url = base_url.rstrip("/")
        self.model, self.voice = model, voice
        self._key = api_key
        self.timeout_s = timeout_s
        self.opener = opener or _opener()

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "model": self.model, "voice": self.voice, "base_url": self.base_url}

    def synth(self, text: str, language: str | None = None) -> Audio:
        body = {"model": self.model, "input": text[:MAX_TEXT], "voice": self.voice, "response_format": "wav"}
        data = _post(self.opener, f"{self.base_url}/audio/speech", body,
                     {"Authorization": f"Bearer {self._key}"}, self.timeout_s)  # fmt: skip
        rate, dur = wav_info(data)
        return Audio(data, rate, dur)


class SystemTTS:
    """The voice of macOS (`/usr/bin/say`): free, offline, no character. The text goes in on stdin, never as an argument."""

    name = "system"
    sample_rate = 22050
    VOICE = re.compile(r"^[^\W\d_][\w ().'-]{0,59}$")
    # a voice that can read the language, when the user named none; None = the one chosen in System Settings
    BY_LANGUAGE = {"ja": "Kyoko", "zh": "Tingting"}
    # a calm female voice for each language: the tutorial's when the neural one (core/voice/edge.py) fails
    GENTLE = {"ja": "Kyoko", "zh": "Tingting", "en": "Samantha"}

    def __init__(self, voice: str | None = None, *, by_language: dict[str, str] | None = None, timeout_s: float = 30.0,
                 run: Any = subprocess.run) -> None:  # fmt: skip
        if voice is not None and not self.VOICE.match(voice):
            raise TTSError("not a voice name")
        self.voice, self.timeout_s, self.run = voice, timeout_s, run
        self.by_language = self.BY_LANGUAGE if by_language is None else by_language

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "voice": self.voice, "sample_rate": self.sample_rate}

    def synth(self, text: str, language: str | None = None) -> Audio:
        voice = self.voice or self.by_language.get(language or "")
        with tempfile.TemporaryDirectory(prefix="say-") as d:
            out = Path(d) / "a.wav"
            for v in dict.fromkeys((voice, None)):   # a voice that is not installed: the system's own
                args = ["/usr/bin/say", *(("-v", v) if v else ()), "-o", str(out), "--file-format=WAVE",
                        f"--data-format=LEI16@{self.sample_rate}", "-f", "-"]  # fmt: skip
                try:
                    done = self.run(args, input=text[:MAX_TEXT].encode("utf-8"), capture_output=True, timeout=self.timeout_s)
                except (OSError, subprocess.SubprocessError) as exc:
                    raise TTSError(f"say: {type(exc).__name__}") from None
                if done.returncode == 0 and out.is_file():
                    data = out.read_bytes()
                    rate, dur = wav_info(data)
                    return Audio(data, rate, dur)
        raise TTSError(f"say failed (exit {done.returncode})")


def fish_tts(cfg: Any, env: Any = None, *, reference_id: str | None = None) -> FishTTS:
    """Fish Audio. The voice is the given one (a plugin's) or `tts.api.reference_id`, else the service's own default: a
    plugin may supply its own voice."""
    env = os.environ if env is None else env
    v, t = cfg.voice.tts, cfg.tts
    return FishTTS(env.get(t.api.api_key_env, ""), reference_id=reference_id or t.api.reference_id,
                   model=t.api.model or "s2.1-pro-free", latency=t.api.latency,
                   base_url=t.api.base_url, sample_rate=v.sample_rate,
                   timeout_s=v.timeout_s)  # fmt: skip


def local_tts(cfg: Any, *, voice: str | None = None) -> OpenAITTS:
    """The OpenAI-compatible server on this Mac."""
    t = cfg.tts
    return OpenAITTS(base_url=t.local.base_url, model=t.local.model or "tts-1",
                     voice=voice or t.local.voice or "Neutral", timeout_s=cfg.voice.tts.timeout_s)  # fmt: skip


def build_tts(cfg: Any, env: Any = None) -> FishTTS | OpenAITTS | SystemTTS:
    """The adapter for `voice.tts.provider`. Raises TTSError for a backend the core cannot speak with."""
    provider = cfg.voice.tts.provider
    if provider == "auto":
        provider = {"api": "fish", "local": "openai"}.get(cfg.tts.backend, cfg.tts.backend)
    if provider == "fish":
        return fish_tts(cfg, env)
    if provider == "openai":
        return local_tts(cfg)
    if provider == "system":
        return SystemTTS(cfg.voice.tts.system_voice)
    raise TTSError(f"tts backend {provider!r} is not available in the core (use api or local)")
