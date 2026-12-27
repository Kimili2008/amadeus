"""Which voice speaks now: the active plugin's own, then the core voice, then none (text only).

`VoiceRouter.chain()` is asked at the start of each turn, so a plugin switch or a new setting is heard from the next turn
on and never in the middle of a sentence. An adapter is built once for each choice and kept.

The core voice is `voice.tts.provider`, or what the user chose in Settings: GET / POST /settings/voice, kept in
`<state_dir>/voice.json`. `off` is the default: replies are text only.

A tutorial is spoken by default (`chain(tutorial=True)`): while the user has chosen no core voice, a gentle neural voice
(core/voice/edge.py, online) stands behind the plugin's own, and a voice of macOS behind that one. `off` chosen in Settings
counts as a choice, and then a tutorial has no voice of the core.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.keys import ensure_key
from core.voice.tts import Audio, SystemTTS, TTSError, build_tts, fish_tts, local_tts

PROVIDERS = ("off", "system", "openai", "fish")
Reply = tuple[int, dict[str, Any]]


class VoiceRouter:
    name = "router"

    def __init__(self, cfg: Any, plugins: Any = None, *, env: Any = None, path: str | Path | None = None,
                 log: Callable[[str], Any] = print) -> None:  # fmt: skip
        self.cfg, self.plugins, self.env, self.log = cfg, plugins, env, log
        self.path = Path(path) if path is not None else None
        self._lock = threading.RLock()
        self._built: dict[tuple[str, str], Any] = {}
        self._told: set[str] = set()
        self.provider, self.voice = str(cfg.voice.tts.provider), cfg.voice.tts.system_voice
        self.chosen = False      # by the user, in Settings
        self._load()

    # --- the setting --------------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8")) if self.path is not None else {}
            if raw.get("provider") in PROVIDERS:
                self.chosen = True
                self.provider, self.voice = raw["provider"], raw.get("voice") if isinstance(raw.get("voice"), str) else None
        except (OSError, ValueError, AttributeError):
            pass

    def get(self) -> dict[str, Any]:
        """GET /settings/voice."""
        return {"ok": True, "provider": self.provider, "voice": self.voice, "providers": list(PROVIDERS),
                "speaking": [getattr(t, "name", "?") for t in self.chain()],
                "tutorial": [getattr(t, "name", "?") for t in self.chain(tutorial=True)]}  # fmt: skip

    def set(self, body: dict[str, Any]) -> Reply:
        """POST /settings/voice {"provider": "off" | "system" | "openai" | "fish", "voice"?: a macOS voice name | null}."""
        provider, voice = body.get("provider", self.provider), body.get("voice", self.voice)
        if set(body) - {"provider", "voice"} or provider not in PROVIDERS:
            return 400, {"ok": False, "error": "provider must be one of " + ", ".join(PROVIDERS)}
        if voice is not None and not (isinstance(voice, str) and SystemTTS.VOICE.match(voice)):
            return 400, {"ok": False, "error": "voice must be the name of a macOS voice, or null"}
        with self._lock:
            old, had = (self.provider, self.voice), self.chosen
            self.provider, self.voice, self.chosen = provider, voice, True
            try:
                if self.path is not None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = self.path.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"provider": provider, "voice": voice}), encoding="utf-8")
                    tmp.replace(self.path)
            except OSError as exc:
                (self.provider, self.voice), self.chosen = old, had
                return 500, {"ok": False, "error": f"not saved ({type(exc).__name__})"}
        return 200, {**self.get(), "changed": old != (provider, voice)}

    # --- the voices ---------------------------------------------------------------------------------

    def chain(self, tutorial: bool = False) -> list[Any]:
        """The adapters to try for a turn, best first. Empty = text only."""
        out = [self._get("plugin", *v) for v in self._plugin_voice()] + [self._get("core", self.provider, self.voice or "")]
        if self.provider == "auto" and out[-1] is not None and out[-1].name == "fish":
            out.append(self._get("core", "openai", ""))   # as before: the local server when Fish fails
        if tutorial and self.provider == "off" and not self.chosen:
            out += [self._get("core", "edge", ""), self._get("core", "gentle", "")]
        return [t for t in out if t is not None]

    def _plugin_voice(self) -> list[tuple[str, str]]:
        p = getattr(self.plugins, "active", None)
        v = getattr(p, "voice", None)
        if v is None or (v.provider == "fish" and not self.plugins.allowed("fish_tts")):
            return []
        return [(v.provider, v.voice_id)]

    def _get(self, owner: str, provider: str, voice: str) -> Any:
        key = (provider if owner == "core" else f"plugin:{provider}", voice)
        with self._lock:
            if key not in self._built:
                try:
                    self._built[key] = self._build(owner, provider, voice)
                except Exception as exc:  # noqa: BLE001 - no such voice here: the next one of the chain speaks
                    if str(key) not in self._told:
                        self._told.add(str(key))
                        self.log(f"voice: {owner} voice {provider!r} not available ({exc if isinstance(exc, TTSError) else type(exc).__name__})")
                    return None
            return self._built[key]

    def _build(self, owner: str, provider: str, voice: str) -> Any:
        if provider == "off":
            return None
        if provider == "system":
            return SystemTTS(voice or None)
        if provider == "edge":
            from core.voice.edge import EdgeTTS

            return EdgeTTS()
        if provider == "gentle":
            return SystemTTS(by_language=SystemTTS.GENTLE)
        if provider == "fish":
            if self.env is None:     # the real environment: the app may have started the core without this key
                ensure_key(self.cfg.tts.api.api_key_env, self.log)
            tts = fish_tts(self.cfg, self.env, reference_id=voice or None)
            if not tts.describe()["key"]:
                raise TTSError("no Fish API key in the environment")
            return tts
        if provider == "openai":
            from core.voice.stream import LocalHealth

            tts = local_tts(self.cfg, voice=(voice or None) if owner == "plugin" else None)
            tts.ready = LocalHealth(tts.base_url).ok  # type: ignore[attr-defined]  # a server that is down is skipped at once
            return tts
        if provider == "auto" and owner == "core":
            return build_tts(self.cfg, self.env)
        raise TTSError("unknown provider")

    # --- the TTS interface of one adapter (POST /voice/tts and /voice/turn) --------------------------

    def describe(self) -> dict[str, Any]:
        chain = self.chain()
        return {**(chain[0].describe() if chain else {"provider": None}), "setting": self.provider,
                "chain": [getattr(t, "name", "?") for t in chain]}  # fmt: skip

    def synth(self, text: str, language: str | None = None) -> Audio:
        from core.voice.stream import with_language

        why = "the voice is off (text only)"
        for tts in self.chain():
            try:
                return with_language(tts.synth, text, language)
            except TTSError as exc:
                why = str(exc)
        raise TTSError(why)

    def register(self, hub: Any) -> VoiceRouter:
        hub.on_get("settings/voice", self.get)
        hub.on("settings/voice", self.set)
        return self
