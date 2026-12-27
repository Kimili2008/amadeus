"""Hub routes for core-owned voice (V85S1). Registered with the dialogue hub;
nothing here is built and every voice route behaves exactly as before.

    POST /voice/tts   {"text", "speech_only"?: bool}           -> {"speech", "lines", "audio" (base64 WAV),
                                                                   "sample_rate", "duration_s"}
    POST /voice/asr   {"audio" (base64), "format"?: wav|pcm16|f32, "sample_rate"?}  -> {"text"} + SSE voice.asr
                      without "audio": the UI84S2 transcript relay ({"text", "final"}), unchanged
    POST /voice/turn  {"audio", "format"?, "sample_rate"?} or {"text"} -> ASR -> dialogue (POST /chat twin)
                      -> TTS of the speech part; SSE voice.asr, voice.state thinking -> speaking (source core)
                      -> {"text", "reply", "lines", "speech", "audio", "sample_rate", "duration_s", "turn_id"}
                      The player posts /voice/state idle when playback ends (the core cannot hear it end).
    GET  /voice/engine -> {"engine", "asr", "tts", "busy", "streaming", "state", "echo_guard_ms" (V85S4)}

V85S3 (mic in /ui, barge-in), still only with `voice.engine: core`:

    POST /voice/asr       {"audio", ..., "source": "ui"} -> {"text", "dropped"?: short|quiet|empty}. Audio that is
                          too short or too quiet never reaches the model, and an empty / punctuation-only /
                          single-filler result comes back as "" (the page then starts no turn). With source "ui"
                          no SSE voice.asr is sent: the page shows the words itself and posts them to /turn, the
                          same path as a typed message. Text-only bodies (transcription events) are ignored once
                          the core speaks the replies (a core dialogue is attached): the /ui mic owns the voice.
    POST /voice/interrupt {"turn_id"?, "listening"?: bool} barge-in: cancels the running dialogue turn (status
                          cancelled = the turn is marked interrupted), the Fish stream in flight and every queued
                          sentence; SSE voice.interrupted, then voice.state listening (or idle).
                          -> {"ok", "turn_id", "tts_cut", "dialogue_cut", "state"}
    POST /voice/say       V85S4 {"text": "[emotion] JP ||EN|| sub"}: a fixed line said by the core voice without a
                          model turn (waits for the line being spoken) -> {"ok", "turn_id"}. The core's own
                          proactive / phone / study / lock / memory lines take the same path (core/voice/say.py).
    POST /voice/idle      V85S5 {"enabled"?, "seconds"?, "away"?}: the idle opener (core/voice/idle.py), set by the app.
    POST /voice/state     {"state": idle|listening|thinking|speaking, "source"?} the core-mode twin of the UI84S2
                          route: adds `listening`, tracks the state (GET /voice/engine) and, once the core speaks
                          the replies, publishes playback state for the page.

V85S2: with a core dialogue, every reply the loop streams (typed /ui turns included) is also spoken by the core:
the dialogue's SSE sink is teed into `stream.SpeechStreamer`, which publishes SSE `voice.audio` / `voice.done`
for the /ui player (see core/voice/stream.py). The active plugin's voice first, then the core voice (GET / POST
/settings/voice, off by default), else text only: core/voice/router.py.

Audio travels base64 inside JSON (the hub speaks JSON only); these routes get a larger body limit.
"""

from __future__ import annotations

import base64
import binascii
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.voice.asr import ASRError, clean_transcript, decode_audio, silence_reason
from core.voice.text import DEFAULT_MARKER, split_reply
from core.voice.tts import TTSError

Reply = tuple[int, dict[str, Any]]
MAX_TTS_TEXT = 2000
AUDIO_ROUTES = ("voice/asr", "voice/turn")
STATES = ("idle", "listening", "thinking", "speaking")
SOURCES = ("core", "app", "ui")


def body_limit(max_audio_s: float) -> int:
    """Request body cap for audio routes: max_audio_s of 48 kHz 16-bit stereo, base64, plus room for JSON."""
    return int(max_audio_s * 48000 * 4 * 4 / 3) + 64 * 1024


class VoiceService:
    def __init__(self, *, asr: Any, tts: Any, publish: Callable[[str, dict[str, Any]], Any] | None = None,
                 dialogue: Any = None, relay_asr: Callable[[dict[str, Any]], Reply] | None = None,
                 marker: Callable[[], str | None] | None = None, max_audio_s: float = 60.0,
                 turn_timeout_s: float = 45.0, streamer: Any = None, echo_guard_ms: int = 400) -> None:  # fmt: skip
        self.asr, self.tts, self.publish, self.dialogue = asr, tts, publish, dialogue
        self.streamer = streamer
        self.relay_asr = relay_asr
        self.on_transcript: Callable[[str, bool], Any] | None = None  # NATIVE2: speculative screen pre-check
        self.marker = marker or (lambda: DEFAULT_MARKER)
        self.max_audio_s = max_audio_s
        self.turn_timeout_s = turn_timeout_s
        self.echo_guard_ms = echo_guard_ms
        self._turn = threading.Lock()
        self.state = "idle"
        self.interrupts = 0
        self.idle: Any = None  # V85S5: IdleOpener (core/voice/idle.py), with a core dialogue only

    def register(self, hub: Any) -> VoiceService:
        if self.publish is None:
            self.publish = hub.publish
        hub.on("voice/tts", self.synth)
        hub.on("voice/asr", self.recognize)  # replaces the relay; text-only bodies still go to it
        hub.on("voice/turn", self.turn)
        hub.on_get("voice/engine", self.status)
        hub.on("voice/interrupt", self.interrupt)  # V85S3
        hub.on("voice/state", self.set_state)      # V85S3: replaces the UI84S2 relay route (core mode only)
        hub.on("voice/say", self.say)              # V85S4
        hub.on("voice/idle", self.idle_config)     # V85S5
        if hasattr(hub, "allow_body"):
            for route in AUDIO_ROUTES:
                hub.allow_body(route, body_limit(self.max_audio_s))
        return self

    def _emit(self, name: str, payload: dict[str, Any]) -> None:
        if self.publish is not None:
            try:
                self.publish(name, payload)
            except Exception:  # noqa: BLE001 - SSE is a hint, never fails a route
                pass

    def _state(self, state: str) -> None:
        self.state = state
        self._emit("voice.state", {"state": state, "source": "core"})
        self._idle_state(state)

    def _idle_state(self, state: str) -> None:
        if self.idle is not None:
            try:
                self.idle.on_state(state)
            except Exception:  # noqa: BLE001 - the opener never fails a route
                pass

    def idle_config(self, body: dict[str, Any]) -> Reply:
        """V85S5: POST /voice/idle: the app's proactive-speech setting, idle interval and presence."""
        if self.idle is None:
            return 503, {"ok": False, "error": "no idle opener (the core does not run the dialogue)"}
        return self.idle.configure(body)

    def _marker(self) -> str | None:
        try:
            return self.marker()
        except Exception:  # noqa: BLE001
            return DEFAULT_MARKER

    # --- pieces ---------------------------------------------------------------------------------------

    def _audio(self, body: dict[str, Any]) -> tuple[list[float], int] | Reply:
        raw = body.get("audio")
        if not isinstance(raw, str) or not raw:
            return 400, {"ok": False, "error": "audio must be a base64 string"}
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return 400, {"ok": False, "error": "audio is not valid base64"}
        fmt = body.get("format", "wav")
        rate = body.get("sample_rate")
        try:
            samples, sr = decode_audio(data, fmt if isinstance(fmt, str) else "", rate if isinstance(rate, int) else None)
        except ASRError as exc:
            return 400, {"ok": False, "error": str(exc)}
        if len(samples) / sr > self.max_audio_s:
            return 413, {"ok": False, "error": f"audio longer than {self.max_audio_s:g} s"}
        return samples, sr

    def _transcribe(self, body: dict[str, Any]) -> str | Reply:
        got = self._heard(body)
        return got if isinstance(got[0], int) else got[0]  # type: ignore[return-value]

    def _heard(self, body: dict[str, Any]) -> tuple[str, str | None] | Reply:
        """(text, why dropped). Too short / too quiet audio skips the model; noise-only results become ''."""
        got = self._audio(body)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        samples, sr = got  # type: ignore[misc]
        why = silence_reason(samples, sr)
        if why is not None:
            return "", why
        try:
            raw = self.asr.transcribe(samples, sr)
        except ASRError as exc:
            return 503, {"ok": False, "error": f"asr: {exc}"}
        text = clean_transcript(raw)
        return text, (None if text else "empty")

    def _speak(self, reply: str, speech_only: bool = False) -> dict[str, Any] | Reply:
        lines = [{"speech": reply.strip(), "subtitle": ""}] if speech_only else split_reply(reply, self._marker())
        speech = " ".join(p["speech"] for p in lines if p["speech"])
        out: dict[str, Any] = {"speech": speech, "lines": lines, "audio": None, "sample_rate": None,
                               "duration_s": 0.0}  # fmt: skip
        chain = getattr(self.tts, "chain", None)
        if not speech or (callable(chain) and not chain()):   # text only: no audio is no error
            return out
        try:
            from core.voice.stream import voice_language, with_language

            audio = with_language(self.tts.synth, speech, voice_language())  # LANG
        except TTSError as exc:
            return 502, {"ok": False, "error": f"tts: {exc}", "speech": speech, "lines": lines}
        out.update(audio=base64.b64encode(audio.wav).decode("ascii"), sample_rate=audio.sample_rate,
                   duration_s=round(audio.duration_s, 3))  # fmt: skip
        return out

    # --- routes ---------------------------------------------------------------------------------------

    def synth(self, body: dict[str, Any]) -> Reply:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return 400, {"ok": False, "error": "text must be a non-empty string"}
        if len(text) > MAX_TTS_TEXT:
            return 413, {"ok": False, "error": f"text longer than {MAX_TTS_TEXT} characters"}
        out = self._speak(text, body.get("speech_only") is True)
        if isinstance(out, tuple):
            return out
        return 200, {"ok": True, "format": "wav", **out}

    def recognize(self, body: dict[str, Any]) -> Reply:
        if "audio" not in body:
            # V85S3: Text-only transcription events never initiate a second turn,
            # so its words would show in /ui with no turn behind them.
            if self.streamer is not None:
                text = body.get("text")
                if self.on_transcript is not None and isinstance(text, str) and text.strip():
                    try:  # NATIVE2: partials still warm the screen Decider (never blocks, never raises)
                        self.on_transcript(text.strip()[:2000], body.get("final", True) is True)
                    except Exception:  # noqa: BLE001
                        pass
                return 200, {"ok": True, "ignored": "voice.engine is core"}
            if self.relay_asr is not None:
                return self.relay_asr(body)
            return 400, {"ok": False, "error": "audio must be a base64 string"}
        got = self._heard(body)
        if isinstance(got, tuple) and isinstance(got[0], int):
            return got  # type: ignore[return-value]
        text, why = got  # type: ignore[misc]
        if text and body.get("source") != "ui":
            self._emit("voice.asr", {"text": text[:2000], "final": True})
        return 200, {"ok": True, "text": text, **({"dropped": why} if why else {})}

    def set_state(self, body: dict[str, Any]) -> Reply:
        st, src = body.get("state"), body.get("source", "app")
        if st not in STATES:
            return 400, {"ok": False, "error": f"state must be one of {', '.join(STATES)}"}
        if src not in SOURCES:
            return 400, {"ok": False, "error": "unknown source"}
        self.state = st
        self._emit("voice.state", {"state": st, "source": src})
        self._idle_state(st)
        return 200, {"ok": True, "state": st}

    def interrupt(self, body: dict[str, Any]) -> Reply:
        """Barge-in from the page: the user spoke over the voice."""
        want = body.get("turn_id") if isinstance(body.get("turn_id"), str) else None
        dialogue_cut = None
        loop = getattr(self.dialogue, "loop", None)
        cur = getattr(loop, "current", None)
        if cur is not None and (want is None or getattr(cur, "id", None) == want):
            try:
                cur.cancel()
                dialogue_cut = cur.id
            except Exception:  # noqa: BLE001
                pass
        tts_cut = None
        if self.streamer is not None:
            try:
                tts_cut = self.streamer.cancel(want or dialogue_cut)
            except Exception:  # noqa: BLE001
                pass
        self.interrupts += 1
        tid = tts_cut or dialogue_cut or want
        self._emit("voice.interrupted", {"turn_id": tid, "tts_cut": tts_cut is not None,
                                         "dialogue_cut": dialogue_cut is not None})  # fmt: skip
        self._state("listening" if body.get("listening", True) is not False else "idle")
        return 200, {"ok": True, "turn_id": tid, "tts_cut": tts_cut is not None,
                     "dialogue_cut": dialogue_cut is not None, "state": self.state}  # fmt: skip

    def say(self, body: dict[str, Any]) -> Reply:
        """V85S4: POST /voice/say {"text", "task_kind"?}: a fixed line, said without a model turn (same path as VoiceSink)."""
        from core.voice.say import split_line

        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return 400, {"ok": False, "error": "text must be a non-empty string"}
        if len(text) > MAX_TTS_TEXT:
            return 413, {"ok": False, "error": f"text longer than {MAX_TTS_TEXT} characters"}
        if self.streamer is None:
            return 503, {"ok": False, "error": "the core does not speak replies (no core dialogue)"}
        emotion, line = split_line(text, self._marker())
        if not line:
            return 400, {"ok": False, "error": "nothing to say"}
        return 200, {"ok": True, "turn_id": self.streamer.say(line, emotion=emotion, tutorial=body.get("task_kind") == "tutorial")}

    def turn(self, body: dict[str, Any]) -> Reply:
        if not self._turn.acquire(blocking=False):
            return 409, {"ok": False, "error": "a voice turn is already running"}
        try:
            return self._run_turn(body)
        finally:
            self._turn.release()

    def _run_turn(self, body: dict[str, Any]) -> Reply:
        if "audio" in body:
            self._state("thinking")
            text = self._transcribe(body)
            if isinstance(text, tuple):
                self._state("idle")
                return text
            text = text.strip()
        else:
            text = body.get("text")
            if not isinstance(text, str) or not text.strip():
                return 400, {"ok": False, "error": "give audio or text"}
            text = text.strip()
            self._state("thinking")
        if not text:
            self._state("idle")
            return 200, {"ok": True, "text": "", "reply": "", "heard": False}
        self._emit("voice.asr", {"text": text[:2000], "final": True})
        if self.dialogue is None:
            self._state("idle")
            return 503, {"ok": False, "error": "dialogue engine is not core", "text": text}
        code, res = self.dialogue.chat({"text": text, "timeout_s": self.turn_timeout_s, "source": "voice"})
        reply = res.get("reply") if isinstance(res, dict) else None
        base = {"text": text, "turn_id": res.get("turn_id"), "status": res.get("status")}
        if code != 200 or not isinstance(reply, str) or not reply.strip():
            self._state("idle")
            ok = code == 200
            return (200 if ok else code), {"ok": ok, **base, "reply": reply or "", "audio": None,
                                           **({} if ok else {"error": res.get("error")})}  # fmt: skip
        said = res.get("spoken")   # a Markdown answer: the page shows it, only this is said
        out = self._speak(said, True) if isinstance(said, str) else self._speak(reply)
        if isinstance(out, tuple):
            self._state("idle")
            return out[0], {**base, "reply": reply, **out[1]}
        self._state("speaking" if out["audio"] else "idle")
        return 200, {"ok": True, **base, "reply": reply, "format": "wav", **out}

    def status(self) -> dict[str, Any]:
        def safe(obj: Any) -> Any:
            try:
                return obj.describe()
            except Exception as exc:  # noqa: BLE001
                return {"error": type(exc).__name__}

        return {"engine": "core", "asr": safe(self.asr), "tts": safe(self.tts), "busy": self._turn.locked(),
                "dialogue": self.dialogue is not None, "streaming": self.streamer is not None,
                "state": self.state, "interrupts": self.interrupts,
                "echo_guard_ms": self.echo_guard_ms,
                "idle": self.idle.status() if self.idle is not None else None}  # fmt: skip


def build_voice_service(cfg: Any, hub: Any, *, relay: Any = None, dialogue: Any = None, env: Any = None,
                        log: Callable[[str], Any] = print, warm: bool = False,
                        sink: Any = None) -> VoiceService | None:  # fmt: skip
    """Register the core voice routes."""
    from core.voice.asr import build_asr
    from core.voice.router import VoiceRouter

    tts = VoiceRouter(cfg, getattr(dialogue, "plugins", None), env=env, log=log,
                      path=Path(cfg.resolve(cfg.paths.state_dir)) / "voice.json").register(hub)  # fmt: skip
    if dialogue is not None and not getattr(dialogue, "enabled", False):
        dialogue = None  # dialogue unavailable: /voice/turn transcribes but answers 503
    plugins = getattr(dialogue, "plugins", None)
    marker_fn = getattr(plugins, "subtitle_marker", None)
    fallback = cfg.dialogue.subtitle_marker or DEFAULT_MARKER
    svc = VoiceService(asr=build_asr(cfg), tts=tts, dialogue=dialogue,
                       relay_asr=getattr(relay, "asr", None),
                       marker=(lambda: marker_fn() or fallback) if callable(marker_fn) else (lambda: fallback),
                       max_audio_s=cfg.voice.max_audio_s, turn_timeout_s=cfg.voice.turn_timeout_s,
                       echo_guard_ms=cfg.voice.echo_guard_ms).register(hub)  # fmt: skip
    if dialogue is not None:
        svc.streamer = attach_streamer(cfg, dialogue, tts, svc.publish, svc.marker, log=log)
        dialogue.voice_engine = "core"  # V85S3: GET /dialogue/status says so
        if sink is not None and hasattr(sink, "bind"):  # V85S4: proactive, call and fixed lines speak here too
            sink.bind(svc.streamer, svc.marker)
        svc.idle = attach_idle_opener(svc, dialogue, hub, log=log)  # V85S5: attach the idle timer
    if warm and hasattr(svc.asr, "warm"):  # V85S3: load SenseVoice now, keep it loaded between utterances
        threading.Thread(target=lambda: log(f"v85s3: asr warm: {'ok' if svc.asr.warm() else 'failed'} "
                                            f"({getattr(svc.asr, 'mode', None)})"),
                         daemon=True, name="voice-asr-warm").start()  # fmt: skip
    log(f"voice: engine core (asr {svc.asr.name}, tts {', '.join(t.name for t in tts.chain()) or 'off'}, "
        f"speaks replies: {'yes' if svc.streamer is not None else 'no'})")
    return svc


def attach_idle_opener(svc: VoiceService, dialogue: Any, hub: Any, *, log: Callable[[str], Any] = print) -> Any:
    """V85S5: the proactive idle opener. Busy = a dialogue turn, card, call or lock card (dialogue.is_idle)
    or a line still being spoken. New audio and reply text disarm it; the next quiet state re-arms it."""
    from core.voice.idle import IdleOpener

    if not callable(getattr(dialogue, "turn", None)) or not callable(getattr(dialogue, "publish", None)):
        return None  # not a dialogue service (test doubles): no opener
    streamer = svc.streamer

    def busy() -> bool:
        if streamer is not None and streamer.speaking_turn is not None:
            return True
        is_idle = getattr(dialogue, "is_idle", None)
        return not is_idle() if callable(is_idle) else False

    may = getattr(dialogue, "allowed", None)   # PluginManager.allowed
    opener = IdleOpener(start_turn=dialogue.turn, busy=busy, broadcast=getattr(hub, "broadcast", None),
                        publish=svc._emit, log=log,
                        allowed=(lambda: may("idle_opener")) if callable(may) else None)  # fmt: skip
    if streamer is not None:
        inner_pub = streamer.publish

        def tap(name: str, payload: dict[str, Any]) -> Any:
            if name == "voice.audio":
                opener.activity()
            return inner_pub(name, payload)

        streamer.publish = tap
    inner = dialogue.publish

    def tee(name: str, payload: dict[str, Any]) -> Any:
        if name == "reply.delta":
            opener.activity()
        return inner(name, payload)

    dialogue.publish = tee
    return opener


def attach_streamer(cfg: Any, dialogue: Any, tts: Any, publish: Any, marker: Callable[[], str | None], *,
                    log: Callable[[str], Any] = print) -> Any:  # fmt: skip
    """V85S2: tee the dialogue's SSE sink into a SpeechStreamer (only called with voice.engine core)."""
    from core.voice.stream import SpeechStreamer

    streamer = SpeechStreamer(tts, publish, marker=marker, log=log)
    streamer.voices = tts.chain  # the active plugin's voice, the core voice, or none: asked for each turn
    streamer.tutorial_voices = lambda: tts.chain(tutorial=True)
    sink = dialogue.publish
    streamer.display = sink  # V85S4: said lines (VoiceSink) show in /ui like a reply, without a second tee
    after = getattr(getattr(dialogue, "loop", None), "after_turn", None)
    if after is not None and hasattr(after, "first_audio"):  # V85S4: call opening latency with real audio
        after.first_audio = streamer.first_audio_ms

    def tee(name: str, payload: dict[str, Any]) -> Any:
        res = sink(name, payload) if sink is not None else 0
        streamer.feed(name, payload)
        return res

    dialogue.publish = tee
    return streamer
