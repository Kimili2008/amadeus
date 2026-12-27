"""ASR adapter for core-owned voice (V85S1): sherpa-onnx SenseVoice.

Audio in: a PCM WAV (any rate, mono or stereo, 16-bit) or raw 16-bit / float32 mono PCM with its rate. It is
decoded to float32 mono and resampled to the model rate (16 kHz) here, with the standard library only.

sherpa-onnx is not a core dependency. When it imports in this interpreter the model runs in process; otherwise
`voice.asr.python` runs core/voice/asr_worker.py as one long-lived worker, fed over stdin/stdout.
The model loads on first use (about 1 s) and stays loaded.
"""

from __future__ import annotations

import array
import base64
import io
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any

WORKER = Path(__file__).with_name("asr_worker.py")


class ASRError(RuntimeError):
    """Transcription failed or the audio is unusable."""


def decode_audio(data: bytes, fmt: str = "wav", sample_rate: int | None = None) -> tuple[list[float], int]:
    """(mono float samples in -1..1, rate). fmt: wav | pcm16 | f32 (raw formats need sample_rate)."""
    if fmt == "wav":
        try:
            with wave.open(io.BytesIO(data), "rb") as w:
                ch, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.readframes(w.getnframes())
        except (wave.Error, EOFError) as exc:
            raise ASRError(f"not a PCM WAV ({exc})") from None
        if width != 2:
            raise ASRError("WAV must be 16-bit PCM")
    elif fmt in ("pcm16", "f32"):
        if not isinstance(sample_rate, int) or not 8000 <= sample_rate <= 96000:
            raise ASRError("sample_rate (8000..96000) is required for raw audio")
        ch, rate, frames = 1, sample_rate, data
    else:
        raise ASRError("format must be wav, pcm16 or f32")
    if fmt == "f32":
        a = array.array("f")
        a.frombytes(frames[: len(frames) // 4 * 4])
        samples = list(a)
    else:
        a16 = array.array("h")
        a16.frombytes(frames[: len(frames) // 2 * 2])
        if sys.byteorder == "big":
            a16.byteswap()
        samples = [s / 32768.0 for s in a16]
    if ch > 1:
        samples = [sum(samples[i:i + ch]) / ch for i in range(0, len(samples) - ch + 1, ch)]
    return samples, rate


def resample(samples: list[float], rate: int, target: int) -> list[float]:
    """Linear resampling (enough for speech recognition)."""
    if rate == target or not samples:
        return samples
    n = max(1, int(len(samples) * target / rate))
    step = rate / target
    last = len(samples) - 1
    out = []
    for i in range(n):
        x = i * step
        j = int(x)
        if j >= last:
            out.append(samples[last])
        else:
            f = x - j
            out.append(samples[j] * (1 - f) + samples[j + 1] * f)
    return out


def _f32_bytes(samples: list[float]) -> bytes:
    a = array.array("f", (max(-1.0, min(1.0, s)) if not math.isnan(s) else 0.0 for s in samples))
    return a.tobytes()


class SenseVoiceASR:
    name = "sherpa_sense_voice"

    def __init__(self, model_dir: str | Path, *, model_file: str = "model.int8.onnx", num_threads: int = 4,
                 use_itn: bool = True, sample_rate: int = 16000, python: str | None = None,
                 load_timeout_s: float = 60.0) -> None:  # fmt: skip
        d = Path(model_dir).expanduser()
        self.model = d / model_file
        self.tokens = d / "tokens.txt"
        self.num_threads, self.use_itn, self.sample_rate = num_threads, use_itn, sample_rate
        self.python = str(Path(python).expanduser()) if python else None
        self.load_timeout_s = load_timeout_s
        self._lock = threading.Lock()
        self._rec: Any = None
        self._proc: subprocess.Popen[bytes] | None = None
        self.mode: str | None = None  # "inproc" | "worker" once loaded

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "model": self.model.parent.name, "mode": self.mode,
                "model_found": self.model.is_file()}  # fmt: skip

    def _settings(self) -> dict[str, Any]:
        return {"model": str(self.model), "tokens": str(self.tokens), "num_threads": self.num_threads,
                "use_itn": self.use_itn}  # fmt: skip

    def _load(self) -> None:
        if self.mode is not None:
            return
        if not self.model.is_file() or not self.tokens.is_file():
            raise ASRError(f"SenseVoice model not found in {self.model.parent}")
        try:
            import sherpa_onnx  # type: ignore[import-not-found]
        except ImportError:
            sherpa_onnx = None
        if sherpa_onnx is not None:
            self._rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(self.model), tokens=str(self.tokens), num_threads=self.num_threads,
                use_itn=self.use_itn, provider="cpu")  # fmt: skip
            self.mode = "inproc"
            return
        if not self.python or not Path(self.python).is_file():
            raise ASRError("sherpa-onnx is not installed here and voice.asr.python is not a file")
        self._proc = subprocess.Popen([self.python, "-I", str(WORKER), json.dumps(self._settings())],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)  # fmt: skip
        reply = self._read(self.load_timeout_s)
        if not reply.get("ready"):
            self.close()
            raise ASRError(f"ASR worker did not start ({reply.get('error', 'no reply')})")
        self.mode = "worker"

    def _read(self, timeout_s: float) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        box: list[bytes] = []
        t = threading.Thread(target=lambda: box.append(self._proc.stdout.readline()), daemon=True)  # type: ignore[union-attr]
        t.start()
        t.join(timeout_s)
        if not box or not box[0]:
            self.close()
            raise ASRError("ASR worker timed out or exited")
        try:
            out = json.loads(box[0])
        except ValueError:
            self.close()
            raise ASRError("ASR worker sent garbage") from None
        return out if isinstance(out, dict) else {}

    def transcribe(self, samples: list[float], rate: int) -> str:
        audio = resample(samples, rate, self.sample_rate)
        if len(audio) < self.sample_rate // 10:
            return ""
        with self._lock:
            self._load()
            if self.mode == "inproc":
                import numpy as np  # sherpa-onnx brings numpy

                stream = self._rec.create_stream()
                stream.accept_waveform(self.sample_rate, np.asarray(audio, dtype=np.float32))
                self._rec.decode_streams([stream])
                return str(stream.result.text).strip()
            assert self._proc is not None and self._proc.stdin is not None
            msg = {"rate": self.sample_rate, "audio": base64.b64encode(_f32_bytes(audio)).decode("ascii")}
            try:
                self._proc.stdin.write(json.dumps(msg).encode("ascii") + b"\n")
                self._proc.stdin.flush()
            except OSError:
                self.close()
                raise ASRError("ASR worker is gone") from None
            reply = self._read(max(10.0, len(audio) / self.sample_rate))
            if "error" in reply:
                raise ASRError(str(reply["error"])[:200])
            return str(reply.get("text", "")).strip()

    def warm(self) -> bool:
        """V85S3: load the model now (called once in a background thread at startup), so the first utterance
        does not pay the load. False when it cannot load (the error repeats on the first real request)."""
        try:
            with self._lock:
                self._load()
            return True
        except Exception:  # noqa: BLE001
            return False

    def transcribe_bytes(self, data: bytes, fmt: str = "wav", sample_rate: int | None = None) -> str:
        samples, rate = decode_audio(data, fmt, sample_rate)
        return self.transcribe(samples, rate)

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if self.mode == "worker":
            self.mode = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                proc.terminate()


# V85S3: what an utterance must have to be worth a dialogue turn.
MIN_SPEECH_S = 0.25          # shorter = a click or a blip
MIN_RMS = 0.004              # quieter overall (after AGC in the browser) = room noise
# Single fillers SenseVoice emits for breath / noise (ja, zh, en). Escaped: the public repo has no literal CJK.
FILLERS = frozenset({"\u3093", "\u3046", "\u3048", "\u3042", "\u3042\u3042", "\u3048\u3048\u3068",
                     "\u55ef", "\u5443", "\u554a", "\u54e6", "\u55ef\u55ef",
                     "uh", "um", "umm", "hmm", "hm", "mm", "mhm", "ah", "eh", "oh", "the", "a", "i"})  # fmt: skip
_PUNCT = re.compile(r"[\s\W_]+", re.UNICODE)


def rms_of(samples: list[float]) -> float:
    if not samples:
        return 0.0
    return math.sqrt(sum(x * x for x in samples) / len(samples))


def silence_reason(samples: list[float], rate: int) -> str | None:
    """'short' / 'quiet' when the audio is not worth running ASR on, else None."""
    if not samples or len(samples) / max(1, rate) < MIN_SPEECH_S:
        return "short"
    if rms_of(samples) < MIN_RMS:
        return "quiet"
    return None


def clean_transcript(text: str) -> str:
    """'' for an empty, punctuation-only or single-filler result (noise); else the text, stripped."""
    t = (text or "").strip()
    core = _PUNCT.sub("", t).lower()
    if not core or core in FILLERS:
        return ""
    return t


def encode_wav16k(samples: list[float], rate: int, target: int = 16000) -> bytes:
    """16-bit mono PCM WAV at the target rate, built in memory."""
    audio = resample(samples, rate, target)
    pcm = array.array("h", (int(round(max(-1.0, min(1.0, x)) * 32767)) if not math.isnan(x) else 0 for x in audio))
    if sys.byteorder == "big":
        pcm.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(target)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class OpenRouterASR:
    """Cloud ASR on OpenRouter's speech-to-text endpoint: POST /api/v1/audio/transcriptions with
    {"model", "input_audio": {"data": <base64 WAV>, "format": "wav"}} -> {"text": ..., "usage": {...}}.
    The key is read from the environment on every call and never logged.

    ASR-V2: the timeout is timeout_s plus per_audio_s per second of audio (a 20 s utterance gets more time than
    a 2 s one), and warm() sends one short clip at startup so the first real utterance does not pay a cold
    provider start (on 2026-12-19, qwen3-asr cold calls ran past 10 s and fell back to SenseVoice)."""

    def __init__(self, model: str = "mistralai/voxtral-small-transcribe-3-0", *, timeout_s: float = 6.0,
                 base_url: str = "https://openrouter.ai/api/v1", api_key_env: str = "OPENROUTER_API_KEY",
                 language: str | None = None, sample_rate: int = 16000, per_audio_s: float = 0.15) -> None:  # fmt: skip
        self.model, self.timeout_s, self.sample_rate = model, timeout_s, sample_rate
        self.base_url, self.api_key_env, self.language = base_url.rstrip("/"), api_key_env, language
        self.per_audio_s = per_audio_s
        self.name = f"openrouter:{model}"

    def warm(self) -> int | None:
        """One short request (0.5 s of a quiet tone) to open the connection and wake the provider.
        Latency in ms, or None when there is no key or the call fails (the real request then falls back)."""
        rate = self.sample_rate
        tone = [0.02 * math.sin(2 * math.pi * 220 * i / rate) for i in range(rate // 2)]
        t0 = time.monotonic()
        try:
            self.transcribe(tone, rate)
        except Exception:  # noqa: BLE001 - warming is best effort
            return None
        return int((time.monotonic() - t0) * 1000)

    def transcribe(self, samples: list[float], rate: int) -> str:
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise ASRError(f"{self.api_key_env} is not set")
        body: dict[str, Any] = {"model": self.model, "input_audio": {
            "data": base64.b64encode(encode_wav16k(samples, rate, self.sample_rate)).decode("ascii"),
            "format": "wav"}}  # fmt: skip
        if self.language:
            body["language"] = self.language
        req = urllib.request.Request(self.base_url + "/audio/transcriptions", data=json.dumps(body).encode("ascii"),
                                     method="POST", headers={"Authorization": f"Bearer {key}",
                                                             "Content-Type": "application/json"})  # fmt: skip
        try:
            timeout = self.timeout_s + self.per_audio_s * len(samples) / max(1, rate)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = resp.status
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise ASRError(f"HTTP {exc.code}" + _http_error_note(exc, key)) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ASRError(f"network error ({type(reason).__name__}: {str(reason)[:80]})") from None
        if status != 200:
            raise ASRError(f"HTTP {status}")
        try:
            out = json.loads(raw)
        except ValueError:
            raise ASRError("non-JSON reply") from None
        if not isinstance(out, dict) or "text" not in out:
            raise ASRError("reply has no text field")
        return str(out.get("text") or "").strip()


_NOTED_HTTP: set[int] = set()  # BRIEF-A 1.5: the provider's error message is logged once per run per status


def _http_error_note(exc: Any, key: str = "") -> str:
    """': <message>' from an OpenRouter error body ({"error": {"message": ...}}) the first time a status is seen
    this run; '' afterwards. Never contains the key (removed if a body echoes it)."""
    code = int(getattr(exc, "code", 0) or 0)
    if code in _NOTED_HTTP:
        return ""
    _NOTED_HTTP.add(code)
    try:
        body = json.loads(exc.read() or b"{}")
        err = body.get("error") if isinstance(body, dict) else None
        msg = err.get("message") if isinstance(err, dict) else (err or body.get("message"))
    except Exception:  # noqa: BLE001 - a log hint only
        return ""
    msg = " ".join(str(msg or "").split())
    if key:
        msg = msg.replace(key, "[key]")
    msg = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}", "[key]", msg)
    return f": {msg[:200]}" if msg else ""


def _script(ch: str) -> str | None:
    o = ord(ch)
    if 0x3040 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF or 0xFF66 <= o <= 0xFF9F:
        return "kana"
    if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0xF900 <= o <= 0xFAFF:
        return "han"
    if not ch.isalpha():
        return None
    if o < 0x250 or 0x1E00 <= o <= 0x1EFF or 0xFF21 <= o <= 0xFF5A:
        return "latin"
    return "other"


_LANG_SCRIPTS = {"en": {"latin"}, "zh": {"han"}, "ja": {"han", "kana"}}


def foreign_script(text: str, languages: Any = ("zh", "en", "ja"), share: float = 0.5) -> bool:
    """BRIEF-A 1.5: True when most letters of `text` are in a script none of the configured languages use
    (e.g. a Korean, Thai or Cyrillic transcript of Chinese speech). Script ranges, not word lists."""
    ok: set[str] = set()
    for lang in languages or ():
        ok |= _LANG_SCRIPTS.get(lang, set())
    letters = [sc for sc in (_script(c) for c in str(text or "")) if sc is not None]
    if not letters or not ok:
        return False
    return sum(1 for sc in letters if sc not in ok) / len(letters) > share


class FallbackASR:
    """Cloud ASR first; on a missing key, HTTP/network error, timeout or empty reply, the local model
    transcribes the same audio instead, so voice keeps working offline. Logs backend + latency."""

    def __init__(self, primary: Any, local: SenseVoiceASR, *, log: Any = print, script_check: bool = True,
                 languages: Any = ("zh", "en", "ja")) -> None:  # fmt: skip
        self.primary, self.local, self._log = primary, local, log
        self.script_check, self.languages = script_check, tuple(languages or ())
        self.name = primary.name if primary is not None else local.name
        self.last_backend: str | None = None
        self.cloud_warm_ms: int | None = None

    @property
    def mode(self) -> str:
        """For the startup 'asr warm' log line: local mode + cloud warm-up result."""
        if self.primary is None:
            return str(self.local.mode)
        cloud = f"{self.cloud_warm_ms} ms" if self.cloud_warm_ms is not None else "failed"
        return f"local {self.local.mode}, cloud {self.primary.name} warm {cloud}"

    def describe(self) -> dict[str, Any]:
        d: dict[str, Any] = {"provider": self.name, "last_backend": self.last_backend}
        if self.primary is not None:
            d["fallback"] = self.local.describe()
            d["timeout_s"] = self.primary.timeout_s
        else:
            d.update(self.local.describe())
        return d

    def transcribe(self, samples: list[float], rate: int) -> str:
        if self.primary is not None:
            t0 = time.monotonic()
            why = None
            try:
                text = self.primary.transcribe(samples, rate)
                if text and self.script_check and foreign_script(text, self.languages):
                    why = f"transcript script outside {'/'.join(self.languages)}"  # BRIEF-A 1.5 (text not logged)
                    text = ""
                if text:
                    self.last_backend = self.primary.name
                    self._log(f"asr: backend={self.primary.name} latency_ms={int((time.monotonic() - t0) * 1000)} "
                              f"audio_s={len(samples) / max(1, rate):.1f}")  # fmt: skip
                    return text
                why = why or "empty transcript"
            except ASRError as exc:
                why = str(exc)
            except Exception as exc:  # noqa: BLE001 - never let the cloud path break voice
                why = f"{type(exc).__name__}: {str(exc)[:80]}"
            self._log(f"asr: {self.primary.name} failed ({why}) after {int((time.monotonic() - t0) * 1000)} ms; "
                      f"falling back to local sensevoice")  # fmt: skip
        t1 = time.monotonic()
        text = self.local.transcribe(samples, rate)
        self.last_backend = "fallback:sensevoice" if self.primary is not None else self.local.name
        self._log(f"asr: backend={self.last_backend} latency_ms={int((time.monotonic() - t1) * 1000)}")
        return text

    def transcribe_bytes(self, data: bytes, fmt: str = "wav", sample_rate: int | None = None) -> str:
        samples, rate = decode_audio(data, fmt, sample_rate)
        return self.transcribe(samples, rate)

    def warm(self) -> bool:
        """Loads the local fallback model and wakes the cloud model (best effort); True when local loaded."""
        ok = self.local.warm()
        if self.primary is not None and hasattr(self.primary, "warm"):
            self.cloud_warm_ms = self.primary.warm()
        return ok

    def close(self) -> None:
        self.local.close()


def build_asr(cfg: Any) -> Any:
    a = cfg.voice.asr
    local = SenseVoiceASR(a.model_dir, model_file=a.model_file, num_threads=a.num_threads, use_itn=a.use_itn,
                          sample_rate=a.sample_rate, python=a.python, load_timeout_s=a.load_timeout_s)  # fmt: skip
    if a.provider != "openrouter":
        return local
    cloud = OpenRouterASR(a.model, timeout_s=a.timeout_s, base_url=a.base_url, api_key_env=a.api_key_env,
                          language=a.language, sample_rate=a.sample_rate, per_audio_s=a.per_audio_s)  # fmt: skip
    if a.fallback == "none":
        return cloud
    return FallbackASR(cloud, local, script_check=getattr(a, "script_check", True),
                       languages=getattr(a, "languages", ("zh", "en", "ja")))  # fmt: skip
