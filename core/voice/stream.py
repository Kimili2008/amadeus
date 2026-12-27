"""V85S2: the core speaks its own replies (only with `voice.engine: core`).

The voice service tees the dialogue's SSE sink: every `reply.delta` is split into sentence units
(`text.speech_units`: the speech part is synthesised, the subtitle part only rides along), and one worker thread
synthesises them in order and publishes:

    voice.audio  {"turn_id", "seq", "sentence", "part", "last", "format": "pcm16", "sample_rate", "channels": 1,
                  "audio" (base64 16-bit LE mono PCM | null), "volumes" (RMS per 20 ms, 0..1), "slice_length": 20,
                  "peak" (0..1 of full scale), "subtitle" (part 0 only), "speech" (part 0 only), "provider"}
    voice.done   {"turn_id", "sentences", "chunks", "seconds", "status": ok | partial | no_audio | cancelled}

`seq` counts every voice.audio event of a turn from 0, so the player can keep order. A sentence is streamed
from Fish as it is generated (part 0 is short so the player can start early); the worker does not wait for
playback, so sentence N+1 is synthesised while N plays. When Fish fails before any audio of a sentence, the
local OpenAI-compatible server (Style-Bert-VITS2 on :8880) is tried if a quick health check says it answers
(cached a few seconds); otherwise the sentence goes out with `audio: null` (subtitle only). Nothing here
raises into the dialogue loop. A new turn cancels what is left of the previous one.

`volumes` use the RMS of each 20 ms slice divided by the
loudest slice so far in the sentence, so the mouth keeps one scale across a sentence.
"""

from __future__ import annotations

import array
import base64
import math
import queue
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from core.voice.text import DEFAULT_MARKER, open_block, speech_units
from core.voice.tts import TTSError, wav_to_pcm

SLICE_MS = 20
HEALTH_TTL_S = 10.0
HEALTH_TIMEOUT_S = 0.4
_END = object()


def volumes_of(pcm: bytes, sample_rate: int, volume_ref: float = 0.0, slice_ms: int = SLICE_MS) -> tuple[list[float], float]:
    """(volumes 0..1 per slice, the reference used). Reference = max(this chunk's loudest slice, volume_ref)."""
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    n = max(1, sample_rate * slice_ms // 1000)
    rms = [math.sqrt(sum(x * x for x in a[i : i + n]) / len(a[i : i + n])) for i in range(0, len(a), n)] or [0.0]
    ref = max(max(rms), volume_ref)
    return ([round(r / ref, 4) for r in rms] if ref > 0 else [0.0] * len(rms)), ref


def peak_of(pcm: bytes) -> float:
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return round(max((abs(x) for x in a), default=0) / 32768.0, 4)


class LocalHealth:
    """Does the local OpenAI-compatible TTS server answer? Any HTTP reply counts; cached for `ttl_s`."""

    def __init__(self, base_url: str, *, ttl_s: float = HEALTH_TTL_S, timeout_s: float = HEALTH_TIMEOUT_S,
                 now: Callable[[], float] = time.monotonic, opener: Any = None) -> None:  # fmt: skip
        self.url = base_url.rstrip("/") + "/models"
        self.ttl_s, self.timeout_s, self.now = ttl_s, timeout_s, now
        self.opener = opener or urllib.request.build_opener()
        self._at: float | None = None
        self._ok = False

    def ok(self) -> bool:
        t = self.now()
        if self._at is not None and t - self._at < self.ttl_s:
            return self._ok
        try:
            with self.opener.open(urllib.request.Request(self.url, method="GET"), timeout=self.timeout_s):
                self._ok = True
        except urllib.error.HTTPError:
            self._ok = True  # it answered (404 etc.): the server is up
        except Exception:  # noqa: BLE001 - refused, timeout, ...
            self._ok = False
        self._at = t
        return self._ok


def voice_language() -> str | None:
    """LANG: the current voice language code (zh / en / ja)."""
    try:
        from core.language import current

        return current().voice
    except Exception:  # noqa: BLE001
        return None


def with_language(fn: Callable[..., Any], text: str, language: str | None) -> Any:
    """Call a TTS method with `language=` when it takes one (any backend may ignore it), else without."""
    import inspect

    try:
        params = inspect.signature(fn).parameters
        takes = "language" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        takes = False
    return fn(text, language=language) if takes and language else fn(text)


class SpeechStreamer:
    def __init__(self, tts: Any, publish: Callable[[str, dict[str, Any]], Any], *, fallback: Any = None,
                 fallback_ok: Callable[[], bool] | None = None, marker: Callable[[], str | None] | None = None,
                 log: Callable[[str], Any] = print, now: Callable[[], float] = time.monotonic) -> None:  # fmt: skip
        self.tts, self.publish = tts, publish
        # core/voice/router.py: the voices of a turn, best first ([] = text only). None = `tts`, then `fallback`.
        self.voices: Callable[[], list[Any]] | None = None
        self.tutorial_voices: Callable[[], list[Any]] | None = None   # those of a tutorial. None = the same
        self.fallback, self.fallback_ok = fallback, fallback_ok or (lambda: fallback is not None)
        self.marker = marker or (lambda: DEFAULT_MARKER)
        self.log, self.now = log, now
        self._q: queue.Queue[Any] = queue.Queue()
        self._lock = threading.Lock()
        self._turn: str | None = None     # the turn being spoken (older ones are dropped)
        self._cancelled: list[str] = []   # V85S3: barged-in turns; late deltas of these are never spoken
        self._stats: dict[str, dict[str, Any]] = {}
        self._worker: threading.Thread | None = None
        self._after: list[tuple[str, str, str | None]] = []  # V85S4: lines waiting for the current turn to end
        self.display: Callable[[str, dict[str, Any]], Any] | None = None  # V85S4: SSE for said lines
        self._first_audio: dict[str, int] = {}    # V85S4: turn -> ms from its first delta to its first audio
        self._says = 0
        self._say_ids: list[str] = []             # V85S4: turns that are said lines
        self._tutorial: list[str] = []            # those of them that belong to a tutorial
        self._held: list[tuple[str, dict[str, Any]]] = []  # V85S4: a reply that arrived while a line was said

    # --- V85S4: lines the core says without a model turn (proactive, call, fixed lines) ---------------

    def say(self, text: str, turn_id: str | None = None, *, emotion: str | None = None, tutorial: bool = False) -> str:
        """Speak `text` as its own turn. It waits for the turn being spoken (never cuts it), is shown in /ui
        (`display`: the dialogue's SSE sink before the tee: emotion, reply.delta, reply.done) and spoken through
        the same path as a reply (`feed`). Returns the turn id."""
        text = self._localize(text)  # LANG: a fixed line in the current voice / subtitle language
        self._says += 1
        tid = turn_id or f"say-{int(self.now() * 1000) % 10**9:09d}-{self._says}"
        with self._lock:
            self._say_ids.append(tid)
            del self._say_ids[:-32]
            if tutorial:
                self._tutorial.append(tid)
                del self._tutorial[:-32]
            busy = self._turn is not None
            if busy:
                self._after.append((tid, text, emotion))
                del self._after[:-8]
        if not busy:
            self._start_say(tid, text, emotion)
        return tid

    def _localize(self, text: str) -> str:
        try:
            from core.language import localize_line

            return localize_line(text, self.marker())
        except Exception as exc:  # noqa: BLE001 - the line as written
            self.log(f"lang: fixed line not localized ({type(exc).__name__})")
            return text

    def _fix_languages(self, speech: str, subtitle: str) -> tuple[str, str]:
        try:
            from core.language import fix_unit

            fixed = fix_unit(speech, subtitle)
            if fixed != (speech.strip(), subtitle.strip()):
                self.log("lang: model sentence in the wrong language, translated")
            return fixed
        except Exception as exc:  # noqa: BLE001 - the sentence as written
            self.log(f"lang: sentence not checked ({type(exc).__name__})")
            return speech, subtitle

    def _start_say(self, tid: str, text: str, emotion: str | None = None) -> None:
        events = [("reply.delta", {"turn_id": tid, "text": text}),
                  ("reply.done", {"turn_id": tid, "text": text, "emotion": emotion, "status": "done", "say": True})]
        if emotion:
            events.insert(0, ("emotion", {"turn_id": tid, "emotion": emotion}))
        for name, payload in events:  # shown first (the text reaches /ui before its audio), then spoken
            if self.display is not None:
                try:
                    self.display(name, payload)
                except Exception:  # noqa: BLE001 - SSE is a hint
                    pass
        for name, payload in events:
            self.feed(name, payload)

    def _hold(self, name: str, payload: dict[str, Any]) -> bool:
        """A model reply that starts while a said line is spoken waits for it (it would cut the line)."""
        if name not in ("reply.delta", "reply.done"):
            return False
        tid = payload.get("turn_id")
        with self._lock:
            cur = self._turn
            if cur is None or tid == cur or cur not in self._say_ids or tid in self._say_ids:
                return False
            if tid in self._cancelled:
                return True
            self._held.append((name, dict(payload)))
            return True

    def _next_say(self) -> None:
        with self._lock:
            if self._turn is not None:
                return
            held, self._held = self._held, []
            nxt = self._after.pop(0) if not held and self._after else None
        if held:  # the reply that waited goes first; lines still queued follow it
            for name, payload in held:
                self.feed(name, payload)
            return
        if nxt is not None:
            self._start_say(*nxt)

    def first_audio_ms(self, turn_id: str) -> int | None:
        return self._first_audio.get(turn_id)

    # --- the dialogue sink tee ----------------------------------------------------------------------

    def feed(self, name: str, payload: dict[str, Any]) -> None:
        """Called with every dialogue event. Never raises."""
        try:
            if name == "reply.delta" and payload.get("md"):   # a Markdown answer is only shown ...
                return
            if name == "reply.speech":                        # ... and this is what is said about it
                name = "reply.delta"
            if self._hold(name, payload):
                return
            if name == "reply.delta":
                self._delta(payload)
            elif name == "reply.done":
                tid = payload.get("turn_id")
                if isinstance(tid, str) and tid == self._turn:
                    self._put((tid, _END, payload.get("status")))
        except Exception as exc:  # noqa: BLE001
            self.log(f"v85s2: voice feed error {type(exc).__name__}")

    def _delta(self, payload: dict[str, Any]) -> None:
        tid, text = payload.get("turn_id"), payload.get("text")
        if not isinstance(tid, str) or not isinstance(text, str) or not text.strip():
            return
        if tid in self._cancelled:
            return
        try:
            mk = self.marker()
        except Exception:  # noqa: BLE001
            mk = DEFAULT_MARKER
        with self._lock:
            if tid != self._turn:
                old = self._turn
                self._turn, self._block = tid, ""
                self._stats[tid] = {"sentences": 0, "chunks": 0, "seconds": 0.0, "audio": 0, "failed": 0,
                                    "seq": 0, "t0": self.now(), "voices": self._turn_voices(tid in self._tutorial or payload.get("task_kind") == "tutorial")}  # fmt: skip
                if old is not None and old in self._stats:
                    self._put((old, _END, "cancelled"))
        if self._block:             # this piece begins inside a code block, drawing or widget: still nothing to say
            text = f"{self._block}\n{text}"
        self._block = open_block(text)
        beat = payload.get("beat")  # Teaching Beats: the page follows the step being said
        for unit in speech_units(text, mk):
            self._put((tid, {**unit, "beat": beat} if isinstance(beat, int) else unit, None))

    def _turn_voices(self, tutorial: bool = False) -> list[tuple[Any, Callable[[], bool]]]:
        """The voices of the turn that begins now, each with "can it be tried?"."""
        if self.voices is None:
            return [(self.tts, lambda: True), *([(self.fallback, self._safe_ok)] if self.fallback is not None else [])]
        try:
            return [(t, getattr(t, "ready", None) or (lambda: True)) for t in ((tutorial and self.tutorial_voices) or self.voices)()]
        except Exception as exc:  # noqa: BLE001 - text only
            self.log(f"voice: no voice for this turn ({type(exc).__name__})")
            return []

    def _put(self, item: Any) -> None:
        self._q.put(item)
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run, daemon=True, name="voice-speech")
            self._worker.start()

    def cancel(self, turn_id: str | None = None) -> str | None:
        """V85S3 barge-in: drop what is left of the current turn (the Fish stream in flight stops at its next
        chunk, queued sentences are skipped) and ignore any later delta of it. `turn_id` also marks a turn that
        has not spoken yet. Returns the turn that was cut (None = nothing was speaking)."""
        with self._lock:
            old, self._turn = self._turn, None
            for t in (old, turn_id):
                if isinstance(t, str) and t not in self._cancelled:
                    self._cancelled.append(t)
            del self._cancelled[:-32]
            self._after.clear()  # V85S4: the user spoke over her: lines and replies still waiting are dropped too
            self._held.clear()
        if old is not None:
            self._put((old, _END, "cancelled"))
        return old

    @property
    def speaking_turn(self) -> str | None:
        return self._turn

    # --- worker -------------------------------------------------------------------------------------

    def _run(self) -> None:
        while True:
            try:
                tid, unit, status = self._q.get(timeout=30.0)
            except queue.Empty:
                return
            try:
                if unit is _END:
                    self._done(tid, status)
                elif tid == self._turn:
                    self._sentence(tid, unit)
            except Exception as exc:  # noqa: BLE001 - never kill the worker
                self.log(f"v85s2: voice worker error {type(exc).__name__}")

    def _emit(self, name: str, payload: dict[str, Any]) -> None:
        try:
            self.publish(name, payload)
        except Exception:  # noqa: BLE001
            pass

    def _sentence(self, tid: str, unit: dict[str, Any]) -> None:
        st = self._stats[tid]
        idx = st["sentences"]
        st["sentences"] += 1
        speech, subtitle = unit.get("speech", ""), unit.get("subtitle", "")
        speech, subtitle = self._fix_languages(speech, subtitle)
        sent = {"n": 0, "ref": 0.0}

        def out(pcm: bytes | None, rate: int | None, provider: str | None, last: bool, error: str | None = None) -> None:
            ev: dict[str, Any] = {"turn_id": tid, "seq": st["seq"], "sentence": idx, "part": sent["n"], "last": last,
                                  "format": "pcm16", "sample_rate": rate, "channels": 1, "audio": None,
                                  "volumes": [], "slice_length": SLICE_MS, "peak": 0.0,
                                  "subtitle": subtitle if sent["n"] == 0 else "",
                                  "speech": speech if sent["n"] == 0 else "", "provider": provider}  # fmt: skip
            if "beat" in unit:
                ev["beat"] = unit["beat"]
            if pcm:
                if tid not in self._first_audio:  # V85S4: call opening latency (POST /lock/opening first_audio_ms)
                    self._first_audio[tid] = int((self.now() - st["t0"]) * 1000)
                    while len(self._first_audio) > 32:
                        self._first_audio.pop(next(iter(self._first_audio)))
                vols, sent["ref"] = volumes_of(pcm, rate or 1, sent["ref"])
                ev.update(audio=base64.b64encode(pcm).decode("ascii"), volumes=vols, peak=peak_of(pcm))
                st["seconds"] += len(pcm) / 2 / (rate or 1)
                st["chunks"] += 1
            if error:
                ev["error"] = error
            st["seq"] += 1
            sent["n"] += 1
            self._emit("voice.audio", ev)

        if not speech or not st["voices"]:   # nothing to say, or text only
            out(None, None, None, True)
            return
        why = ""
        for tts, usable in st["voices"]:
            name = getattr(tts, "name", "?")
            if not usable():
                continue
            pending: tuple[bytes, int] | None = None
            err: str | None = None
            try:
                rate = int(getattr(tts, "sample_rate", 44100) or 44100)
                lang = voice_language()  # LANG: the voice language goes to the TTS layer as a plain parameter
                if hasattr(tts, "stream"):
                    for chunk in with_language(tts.stream, speech, lang):
                        if tid != self._turn:
                            break
                        if pending is not None:
                            out(pending[0], pending[1], name, False)
                        pending = (chunk, rate)
                else:
                    pcm, rate = wav_to_pcm(with_language(tts.synth, speech, lang).wav)
                    pending = (pcm, rate) if pcm else None
            except TTSError as exc:
                err = str(exc)[:200]
            except Exception as exc:  # noqa: BLE001
                err = type(exc).__name__
            if pending is not None:  # at least some audio: never mix in a second voice mid-sentence
                out(pending[0], pending[1], name, True)
                st["audio"] += 1
                if err:
                    self.log(f"v85s2: {name} broke mid-sentence ({err}); kept the part already sent")
                return
            if sent["n"] > 0 or tid != self._turn:  # stream cut short after chunks went out (the turn moved on)
                return
            why = "; ".join(x for x in (why, f"{name}: {err or 'no audio'}") if x)
            self.log(f"v85s2: {name} failed ({err or 'no audio'}); trying the next voice")
        st["failed"] += 1
        self.log("v85s2: no voice for this sentence; subtitle only")
        out(None, None, None, True, error=why or "no voice")

    def _safe_ok(self) -> bool:
        try:
            return bool(self.fallback_ok())
        except Exception:  # noqa: BLE001
            return False

    def _done(self, tid: str, status: Any) -> None:
        st = self._stats.pop(tid, None)
        if st is None:
            return
        if status == "cancelled" or tid in self._cancelled:  # V85S3: barged in after its reply.done was queued
            res = "cancelled"
        elif st["audio"] == 0:
            res = "no_audio"
        elif st["failed"]:
            res = "partial"
        else:
            res = "ok"
        self._emit("voice.done", {"turn_id": tid, "sentences": st["sentences"], "chunks": st["chunks"],
                                  "seconds": round(st["seconds"], 3), "status": res})  # fmt: skip
        self.log(f"v85s2: turn {tid[:8]} voice {res}: {st['sentences']} sentences, {st['chunks']} chunks, "
                 f"{st['seconds']:.2f} s, {self.now() - st['t0']:.2f} s wall")  # fmt: skip
        with self._lock:
            if self._turn == tid:
                self._turn = None
        self._next_say()
