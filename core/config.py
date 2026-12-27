"""Configuration models for config/amadeus.yaml (pydantic, with defaults)."""

from __future__ import annotations

import json
import re
from datetime import time
from pathlib import Path
from typing import Any, Callable, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from core.tz import ConfigTimezoneSource, LiveZone, is_system, resolve_timezone

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "amadeus.yaml"

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DebounceConfig(_Strict):
    window_s: float = Field(45.0, ge=0)
    max_wait_s: float = Field(120.0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> DebounceConfig:
        if self.max_wait_s < self.window_s:
            raise ValueError("debounce.max_wait_s must be >= debounce.window_s")
        return self


class CalendarConfig(_Strict):
    poll_interval_s: float = Field(60.0, gt=0)
    lead_times_min: list[int] = Field(default_factory=lambda: [10])
    stub_file: str | None = None
    # AMA-20: "auto" = stub if stub_file is set, else the Amadeus.app snapshot if snapshot_file is set,
    # else no calendar. "file" without snapshot_file uses DEFAULT_SNAPSHOT_FILE.
    source: Literal["auto", "stub", "file"] = "auto"
    snapshot_file: str | None = None
    snapshot_max_age_s: float = Field(900.0, gt=0)  # older snapshot (app not running) = no events


DEFAULT_SNAPSHOT_FILE = "~/Library/Application Support/Amadeus/calendar.json"


class QuietHours(_Strict):
    enabled: bool = True
    start: str = "23:30"
    end: str = "07:30"

    @field_validator("start", "end")
    @classmethod
    def _hhmm(cls, value: str) -> str:
        if not _HHMM.match(value):
            raise ValueError(f"expected HH:MM, got {value!r}")
        return value

    def contains(self, t: time) -> bool:
        """True if local wall time `t` is inside the window (may cross midnight)."""
        if not self.enabled:
            return False
        return in_window(self.start, self.end, t)


def in_window(start_hhmm: str, end_hhmm: str, t: time) -> bool:
    """True if wall time `t` is in [start, end); the window may cross midnight; start == end is empty."""
    start, end = time.fromisoformat(start_hhmm), time.fromisoformat(end_hhmm)
    t = t.replace(tzinfo=None)
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end


class GatekeeperConfig(_Strict):
    manual_dnd: bool = False
    focus_mode: bool = False
    quiet_hours: QuietHours = Field(default_factory=QuietHours)
    daily_proactive_cap: int = Field(6, ge=0)
    min_interval_min: float = Field(30.0, ge=0)
    user_speech_bypasses_rules: bool = True
    user_speech_counts_toward_cap: bool = False


class ContextConfig(_Strict):
    reply_language: str = "zh-CN"
    log_tail: int = Field(20, ge=0)
    few_shot_limit: int | None = Field(None, ge=0)


class ValidationConfig(_Strict):
    max_sentences: int = Field(3, ge=1)
    require_emotion_tag: bool = True
    raw_log_chars: int = Field(500, ge=0)


class LLMCallConfig(_Strict):
    config_file: str = "config/llm.yaml"
    max_tokens: int = Field(400, gt=0)
    temperature: float | None = None
    json_mode: bool = True


class FrontAppConfig(_Strict):
    enabled: bool = True
    poll_interval_s: float = Field(10.0, gt=0)
    dwell_s: float = Field(180.0, ge=0)
    include_window_titles: bool = True
    emit_on_title_change: bool = True
    ignore_apps: list[str] = Field(default_factory=lambda: ["loginwindow", "ScreenSaverEngine"])


class IdleConfig(_Strict):
    enabled: bool = True
    poll_interval_s: float = Field(15.0, gt=0)
    threshold_s: float = Field(600.0, gt=0)


class SourcesConfig(_Strict):
    front_app: FrontAppConfig = Field(default_factory=FrontAppConfig)
    idle: IdleConfig = Field(default_factory=IdleConfig)


class OpenAITTSBackend(_Strict):
    """An OpenAI-compatible /v1/audio/speech endpoint."""

    base_url: str | None = None
    model: str | None = None        # null = use the provider default
    voice: str | None = None
    file_extension: str | None = None
    api_key_env: str = "TTS_API_KEY"  # api backend only; the key stays in the environment


class FishTTSBackend(_Strict):
    """Fish Audio cloud TTS, streamed for low latency."""

    reference_id: str | None = None  # fish.audio voice model ID; null = use the provider default (no IDs in this repo)
    model: str | None = None         # e.g. s2.1-pro-free; null = use the provider default
    latency: Literal["normal", "balanced", "low"] = "balanced"
    streaming: bool = True
    base_url: str = "https://api.fish.audio"
    api_key_env: str = "FISH_API_KEY"  # the key stays in the environment


class EdgeTTSBackend(_Strict):
    voice: str = "ja-JP-NanamiNeural"


class TTSConfig(_Strict):
    backend: Literal["local", "api", "edge"] = "local"
    local: OpenAITTSBackend = Field(
        default_factory=lambda: OpenAITTSBackend(base_url="http://127.0.0.1:8880/v1", voice="Neutral")
    )
    api: FishTTSBackend = Field(default_factory=FishTTSBackend)
    edge: EdgeTTSBackend = Field(default_factory=EdgeTTSBackend)


class HubConfig(_Strict):
    """Amadeus hub: SSE + small JSON API for the browser overlay (127.0.0.1 only)."""

    enabled: bool = True
    port: int = Field(12394, ge=0, le=65535)  # 0 = ephemeral (tests)
    heartbeat_s: float = Field(15.0, gt=0)
    # Who may call it without the session secret (core/hub_auth.py). strict = nobody; compat = the few calls of a
    # shell that does not know the secret yet.
    client_auth: Literal["strict", "compat"] = "strict"
    token_file: str | None = None   # null = <state_dir>/hub-token (0600, rewritten at each start)


class LightsOutConfig(_Strict):
    """Feature #11: late-night "go to bed" nudges (dim, dim more, CRT off), max 3 per night."""

    enabled: bool = True
    start: str = "01:00"
    end: str = "07:00"  # quiet-for-the-night ends here and the overlay is cleared
    interval_min: float = Field(20.0, gt=0)
    levels: list[float] = Field(default_factory=lambda: [0.3, 0.55])  # dim after nudge 1 and 2
    require_active: bool = True  # only nudge while the Mac is in use (IdleSource not "away")

    @field_validator("start", "end")
    @classmethod
    def _hhmm(cls, value: str) -> str:
        if not _HHMM.match(value):
            raise ValueError(f"expected HH:MM, got {value!r}")
        return value

    @field_validator("levels")
    @classmethod
    def _levels(cls, value: list[float]) -> list[float]:
        if len(value) != 2 or any(not 0.0 <= v <= 0.85 for v in value):
            raise ValueError("lights_out.levels must be two numbers in 0..0.85")
        return value

    def contains(self, t: time) -> bool:
        return in_window(self.start, self.end, t)


class PhoneConfig(_Strict):
    """Feature #8: calendar reminders ring in the browser; answering speaks the line."""

    enabled: bool = True
    ring_timeout_s: int = Field(45, ge=10, le=120)


class StudyShortcuts(_Strict):
    """Shortcut names the core may run. `bundled` is the one-click import shipped in the app
    (input: study / sleep / off). The three legacy names are used only if bundled is empty
    or that shortcut is not installed."""

    bundled: str = "Amadeus Focus"
    study: str = "Study Mode"
    exit: str = "Exit Study Mode"
    sleep: str = "Sleep Mode"


class StudyConfig(_Strict):
    """AMA-22 M1: study / sleep mode (bundled Shortcut + Gatekeeper Focus + window shrink)."""

    enabled: bool = True
    shortcuts: StudyShortcuts = Field(default_factory=StudyShortcuts)
    shortcuts_bin: str = "/usr/bin/shortcuts"
    timeout_s: float = Field(20.0, gt=0, le=120)       # then the whole process group is killed
    kill_grace_s: float = Field(2.0, ge=0, le=10)       # SIGTERM -> SIGKILL delay
    shrink_scale: float = Field(0.6, ge=0.5, le=1.0)    # window_self shrink when study mode starts
    quiet_min: float = Field(10.0, ge=0)                # informational: Focus blocks proactive speech until exit
    speak_failures: bool = True                         # say it aloud when a shortcut fails or times out


class SearchConfig(_Strict):
    """AMA-22 M1: web search prefetch for the conversation (GET /search?q= on the hub)."""

    enabled: bool = True
    timeout_s: float = Field(2.5, gt=0, le=10)   # DuckDuckGo request
    max_results: int = Field(4, ge=1, le=8)
    cache_ttl_s: float = Field(300.0, ge=0)


class RunConfig(_Strict):
    tick_s: float = Field(2.0, gt=0)


class PathsConfig(_Strict):
    data_dir: str = "data"
    today_file: str = "data/today.json"
    log_dir: str = "data/logs"
    audit_file: str = "data/audit/llm_usage.jsonl"
    actions_audit_file: str = "data/audit/actions.jsonl"
    state_dir: str = "data/state"  # small persisted runtime state (lights_out.json)
    persona_dir: str | None = None   # an old-style persona folder to use while no plugin is active; null = the neutral tutor


class MemoryConfig(_Strict):
    """MEM phase A: long-term memory under <data_dir>/memory (gitignored)."""

    enabled: bool = True
    quiet_seconds: float = Field(600.0, ge=10, le=86400)   # hidden test knob: quiet time before the write pass
    summary_hour: int = Field(4, ge=0, le=23)              # daily summary at the first quiet moment after this hour
    max_file_bytes: int = Field(4096, ge=512, le=65536)


class DialogueConfig(_Strict):
    """v0.8.3: the in-house dialogue loop (core/dialogue)."""

    engine: Literal["core"] = "core"
    model: str | None = None        # null = the model of the active provider in config/llm.yaml
    tool_model: str | None = None   # null = same as `model`; used for the rounds after a tool ran
    # false = a lesson is one Markdown answer (core/dialogue/markdown.py). true = Teaching Beats, step by step with the
    # formula tray and the derivation column (core/dialogue/teaching.py; kept for a tutorial mode).
    teaching_beats: bool = False
    # Derivations, explanations and Screenshot-to-Ask. "provider:model" (a provider of llm.yaml) or a model
    # of the active provider; null, or no key for that provider = `model`. "local-cli:claude[/model]" and
    # "local-cli:codex[/model]" run the CLI on this Mac; when it fails, teaching_fallback_model answers.
    teaching_model: str | None = "openrouter:openai/gpt-6.1-terra"
    teaching_effort: Literal["low", "medium", "high"] = "medium"   # how long a local CLI thinks before a lesson
    # A choice made in the app is kept in <state_dir>/teaching_model.json and wins over the two values above.
    teaching_reasoning: Literal["", "minimal", "low", "medium", "high"] = "low"  # OpenRouter reasoning effort; "" = model default
    teaching_max_tokens: int = Field(8000, ge=500, le=16000)   # includes the model's reasoning tokens; two languages
    teaching_timeout_s: float = Field(100.0, gt=0, le=120)     # a whole lesson; loop.TEACH_SILENCE_S catches a dead model
    teaching_fallback_model: str = "openrouter:openai/gpt-6.1-terra"   # also the OpenRouter choice in Settings
    teaching_cli_timeout_s: float = Field(100.0, gt=0, le=120)
    teaching_cli_paths: dict[Literal["claude", "codex"], str] = Field(default_factory=dict)   # tried before the usual places
    teaching_cli_persistent: bool = True    # keep the CLI running between the turns of a lesson; false = one run per turn
    teaching_cli_idle_s: float = Field(1200.0, ge=10, le=86400)   # then an unused lesson's conversation is closed
    max_tool_rounds: int = Field(4, ge=1, le=4)
    confirm_timeout_s: float = Field(30.0, gt=0, le=120)
    model_timeout_s: float = Field(15.0, gt=0, le=120)
    window_turns: int = Field(5, ge=0, le=20)            # turns kept on disk and reloaded after a restart
    window_retention_days: float = Field(7.0, gt=0)       # older persisted turns are dropped and deleted
    # v0.8.3 slice 2: data-only plugins (spec B.7). null = the default persona (paths.persona_dir).
    plugin: str | None = None
    plugins_dir: str = "~/Library/Application Support/Amadeus/plugins"
    # UI84S2: a second, git-ignored plugins folder (relative to the repo root; null = none). Searched after
    # plugins_dir; a plugin id found in both comes from plugins_dir.
    local_plugins_dir: str | None = "data/plugins"
    # CORE83FINAL: the default persona (no plugin) has no languages / marker / lines of its own. These fill
    # them in; a plugin always brings its own. reply_language null = `context.reply_language` when the file sets it.
    reply_language: str | None = None
    subtitle_marker: str | None = Field(None, min_length=1, max_length=16)
    subtitle_language: str | None = None
    lines: dict[str, list[str]] = Field(default_factory=dict)   # fixed lines (lines.yaml keys) for the default


class PluginModulesConfig(_Strict):
    """Core modules a plugin can ask for. All off: a capability needs the plugin's request, the user's grant and this
    switch. A choice made in the app is kept in <state_dir>/plugin.json and wins over these."""

    calls: bool = False
    idle_opener: bool = False
    fish_tts: bool = False


class PluginsConfig(_Strict):
    """Plugin packages (core/plugins/packages.py): the catalog, downloads and the switches above."""

    catalog_url: str | None = None   # HTTPS JSON; null = no catalog
    max_zip_mb: int = Field(100, ge=1, le=200)
    timeout_s: float = Field(30.0, gt=0, le=300)   # a whole download
    modules: PluginModulesConfig = Field(default_factory=PluginModulesConfig)

    @field_validator("catalog_url")
    @classmethod
    def _https(cls, v: str | None) -> str | None:
        if v is not None and not v.startswith("https://"):
            raise ValueError("plugins.catalog_url must be https")
        return v


class UiConfig(_Strict):
    """Serve the companion UI bundle."""

    renderer: Literal["app"] = "app"
    bundle_dir: str = "ui"   # relative to the repo root


class VoiceAsrConfig(_Strict):
    """V85S1: core-owned ASR. Supported languages (sherpa-onnx SenseVoice, zh/en/ja/ko/yue)."""

    # "openrouter" (default) = cloud speech-to-text on OPENROUTER_API_KEY, falling back to the local SenseVoice
    # model when the key is missing or the call fails / times out / returns nothing. ASR-V2: Voxtral Small
    # Transcribe 3 won the live zh / en / zh-en benchmark (best accuracy, ~0.5 s warm, no cold spikes).
    provider: Literal["sherpa_sense_voice", "openrouter"] = "openrouter"
    model: str = "mistralai/voxtral-small-transcribe-3-0"
    fallback: Literal["sensevoice", "none"] = "sensevoice"
    timeout_s: float = Field(6.0, gt=0, le=60)       # base cloud timeout before falling back to local ...
    per_audio_s: float = Field(0.15, ge=0, le=5)     # ... plus this many seconds per second of audio
    base_url: str = "https://openrouter.ai/api/v1"
    api_key_env: str = "OPENROUTER_API_KEY"   # key read from this environment variable, never stored here
    language: str | None = None               # null = automatic language detection (needed for zh/en mixed speech)
    model_dir: str = "~/Developer/amadeus/data/models/sensevoice"
    model_file: str = "model.int8.onnx"
    num_threads: int = Field(4, ge=1, le=16)
    use_itn: bool = True
    sample_rate: int = 16000
    # sherpa-onnx is not a core dependency: when it cannot be imported here, ASR runs in a worker process on
    # this interpreter. null = in-process only.
    python: str | None = None
    load_timeout_s: float = Field(60.0, gt=0, le=600)
    # BRIEF-A: a cloud transcript mostly in a script outside these languages falls back to the local SenseVoice
    # result for that turn (logged). Off = the cloud transcript is always kept.
    script_check: bool = True
    languages: list[Literal["zh", "en", "ja"]] = Field(default_factory=lambda: ["zh", "en", "ja"])


class VoiceTtsConfig(_Strict):
    """The core voice: what speaks when the active plugin brings no voice of its own, or that voice fails. Settings can
    change it (POST /settings/voice, kept in <state_dir>/voice.json, which wins over this file).
    `off` = text only; `system` = the voice of macOS; `openai` = the OpenAI-compatible server of `tts.local`; `fish` =
    Fish Audio with `tts.api`; `auto` = the backend named in `tts.backend`."""

    provider: Literal["off", "system", "auto", "fish", "openai"] = "off"
    system_voice: str | None = None   # a name of `say -v '?'`; null = the voice chosen in System Settings
    timeout_s: float = Field(20.0, gt=0, le=120)
    sample_rate: int = 44100


class VoiceConfig(_Strict):
    """Core speech recognition and synthesis."""

    engine: Literal["core"] = "core"
    asr: VoiceAsrConfig = Field(default_factory=VoiceAsrConfig)
    tts: VoiceTtsConfig = Field(default_factory=VoiceTtsConfig)
    max_audio_s: float = Field(60.0, gt=0, le=300)
    turn_timeout_s: float = Field(45.0, gt=0, le=180)
    # V85S4: the /ui mic ignores barge-in (and does not start an utterance) for this long after the voice's
    # playback starts after a pause (its onset, where echo cancellation is weakest). 0 = no guard.
    echo_guard_ms: int = Field(400, ge=0, le=2000)


class ScreenPorts(_Strict):
    brain: int = Field(12481, ge=1024, le=65535)   # freefall serve (loopback)
    mcp: int = Field(12482, ge=1024, le=65535)     # freefall mcp --http (bearer token, random per start)
    hook: int = Field(12483, ge=1024, le=65535)    # core hook server the patched brain calls

    @model_validator(mode="after")
    def _distinct(self) -> ScreenPorts:
        ports = (self.brain, self.mcp, self.hook)
        if len(set(ports)) != 3 or set(ports) & {12393, 12394, 12396, 12495, 7769, 8880}:
            raise ValueError("screen ports must be distinct and not clash with 12393/12394/12396/12495/7769/8880")
        return self


class ScreenFastDeciderConfig(_Strict):
    """NATIVE1: the stateless, persona-free routing Decider (core/screen_decider.py). It sees only the current
    utterance. cloud = a provider from config/llm.yaml ("" = the active one) with `model` ("" = its model);
    ollama / mlx = an OpenAI-compatible server on loopback; off = keyword routing only."""

    enabled: bool = True
    backend: Literal["cloud", "ollama", "mlx", "off"] = "cloud"
    provider: str = ""
    model: str = ""
    base_url: str = ""            # ollama / mlx only ("" = 127.0.0.1:11434 / :8080); loopback only
    timeout_s: float = Field(1.5, gt=0, le=10)
    max_tokens: int = Field(4, ge=1, le=32)
    speculative: bool = True      # pre-check partial transcripts when the voice pipeline offers them
    debounce_ms: int = Field(200, ge=0, le=2000)   # NATIVE2: newest partial wins; then precheck(partial)
    min_chars: int = Field(3, ge=1, le=40)


class ScreenPrivacyConfig(_Strict):
    """NATIVE1: redact = emails, long numbers, key-like tokens and passwords are scrubbed from the screen audit,
    the state events and the session history sent to the planner."""

    redact: bool = True


class ScreenLiveConfig(_Strict):
    """NATIVE2: Freefall live mode (a realtime voice + screen model) through the client (`connect --live`).
    `providers` maps short names to Freefall live specs; `fake` is Freefall's scripted backend (tests, probes)."""

    enabled: bool = True
    provider: str = "gemini"      # default short name from `providers`
    providers: dict[str, str] = Field(default_factory=lambda: {
        "gemini": "gemini-live:gemini-4-live", "openai": "openai-realtime:gpt-realtime",
        "qwen": "qwen-omni:qwen-omni-turbo-realtime", "fake": "fake:fixture"})  # fmt: skip
    speak: bool = False           # the live model speaks through the client (Amadeus keeps its own voice off)
    wait_s: float = Field(15.0, gt=0, le=60)

    @model_validator(mode="after")
    def _known(self) -> ScreenLiveConfig:
        if self.provider not in self.providers:
            raise ValueError("screen.live.provider must be a key of screen.live.providers")
        return self


class ScreenMcpConfig(_Strict):
    """NATIVE2: the Freefall MCP server (`freefall mcp --http`). Loopback only; the bearer token never leaves
    the core. enabled false = it is not started with the sidecars (screen tasks then need POST /screen/mcp)."""

    enabled: bool = True
    host: str = "127.0.0.1"

    @field_validator("host")
    @classmethod
    def _loopback(cls, v: str) -> str:
        if v != "127.0.0.1":  # Freefall's MCP HTTP refuses anything else too
            raise ValueError("screen.mcp.host must be 127.0.0.1 (loopback only)")
        return v


class ScreenGuardsConfig(_Strict):
    """BRIEF-A (AMA-66): cost guards and cheaper tiers. Every mechanism has its own switch (default on), so any one
    can be turned off without a rollback; a cheaper path that fails or is unsure escalates to the next tier."""

    look_only: bool = True            # see-only questions: one screenshot + a normal dialogue turn (no screen task)
    local_followup: bool = True       # a follow-up naming a file from a recent local job stays on the local tools
    loop_guard: bool = True           # the same step sequence N times with no new screen: pause and ask once
    loop_repeat: int = Field(3, ge=2, le=10)
    budget: bool = True               # per-task step / token budget: pause and ask once; "continue" resumes
    budget_steps: int = Field(15, ge=1, le=500)
    budget_tokens: int = Field(50_000, ge=1000, le=2_000_000)   # BRIEF-D: was 30_000
    pause_ttl_s: float = Field(600.0, ge=10, le=7200)   # a paused task can be resumed this long
    wait_throttle: bool = True        # a task waiting for the user's answer polls slowly, then gives up once
    wait_poll_s: float = Field(3.0, ge=0.5, le=30)
    wait_timeout_s: float = Field(60.0, ge=5, le=1800)
    task_record: bool = True          # recent local jobs (verified paths) persisted under data/state
    trash_delete: bool = True         # a known-path delete moves it to the Trash by command (after one card)
    escalation: bool = True           # cost-tiered tool ladder (general -> shell -> AX / OCR -> look -> screen)
    delete_once: bool = True          # one card covers the same named delete target for the rest of a task
    utterance_language: bool = True   # cards and questions follow the language the user spoke
    # BRIEF-B (core/screen_read.py): local readers, 0 image tokens; off = that reader is skipped, the next tier answers
    ax_tree_enabled: bool = True      # accessibility tree of the front window
    local_ocr_enabled: bool = True    # macOS Vision OCR when the tree is empty or sparse
    cursor_element_enabled: bool = True   # the element under the mouse (local tool element_under_cursor)
    ocr_level: Literal["fast", "accurate"] = "accurate"   # fast reads no Chinese on some macOS versions
    ax_min_chars: int = Field(80, ge=1, le=2000)   # less text than this counts as sparse
    local_prompt_trim: bool = True    # local-tool turns: only the tools they use, no extra "am I done?" model call


class ScreenOptimizationConfig(_Strict):
    """BRIEF-D: fewer input tokens per vision step (vendor src/freefall/amadeus_opt.py). Each switch works alone; all off =
    Freefall's own behaviour (a full screenshot every turn, no cache markers)."""

    delta_screenshot: bool = True       # only a region changed: send that crop + a small overview, not the full frame
    delta_max_area: float = Field(0.45, gt=0, le=1)     # a padded crop larger than this share = full frame
    delta_pad_px: int = Field(48, ge=0, le=400)         # frame pixels around the changed region
    delta_overview_px: int = Field(512, ge=0, le=1280)  # long edge of the overview sent with a crop (0 = none)
    delta_refresh_turns: int = Field(6, ge=1, le=100)   # a full frame at least this often
    multi_step_batch: bool = True       # the planner writes 2..max_batch_steps predictable steps per turn
    max_batch_steps: int = Field(4, ge=1, le=6)
    batch_settle_ms: int = Field(300, ge=0, le=3000)    # longest pause between two steps (ends when the screen reacts)
    prompt_caching: bool = True         # cache_control on the static system prompt (OpenRouter)

    def brain_env(self) -> str:
        """The switches as FREEFALL_AMADEUS_OPT for the patched brain."""
        return json.dumps({"delta": self.delta_screenshot, "max_area": self.delta_max_area, "pad_px": self.delta_pad_px,
                           "overview_px": self.delta_overview_px, "refresh_turns": self.delta_refresh_turns,
                           "batch": self.multi_step_batch, "max_steps": self.max_batch_steps,
                           "settle_ms": self.batch_settle_ms, "caching": self.prompt_caching})  # fmt: skip


class ScreenUiConfig(_Strict):
    """BRIEF-C: screen tasks show their progress, questions, results and formulas in Amadeus's own UI
    (core/screen_ui.py), so Freefall's overlay windows (companion, bubble, pill, drawings) stay off."""

    hide_freefall_overlay: bool = True   # false = guide and live mode show it again (screen.overlay)


class ScreenConfig(_Strict):
    """SCREEN: screen control through a Freefall sidecar (core/screen.py)."""

    guards: ScreenGuardsConfig = Field(default_factory=ScreenGuardsConfig)  # BRIEF-A
    ui: ScreenUiConfig = Field(default_factory=ScreenUiConfig)  # BRIEF-C
    optimization: ScreenOptimizationConfig = Field(default_factory=ScreenOptimizationConfig)  # BRIEF-D

    # NATIVE2: live mode, the MCP server, guide overlay, speculative pre-check on partial transcripts
    live: ScreenLiveConfig = Field(default_factory=ScreenLiveConfig)
    mcp: ScreenMcpConfig = Field(default_factory=ScreenMcpConfig)
    overlay: bool = True            # guide mode and live mode show the client's overlay (drawings, pointer)

    # NATIVE1: routing Decider, task queue (Freefall TaskStore semantics), 30-min session history, privacy, stream
    fast_decider: ScreenFastDeciderConfig = Field(default_factory=ScreenFastDeciderConfig)
    privacy: ScreenPrivacyConfig = Field(default_factory=ScreenPrivacyConfig)
    queue: bool = True              # a new request while busy is queued; "stop / cancel / instead" interrupts
    queue_max: int = Field(5, ge=1, le=20)
    history_ttl_s: float = Field(1800.0, ge=0, le=7200)   # earlier screen tasks as follow-up context (0 = off)
    fps: float = Field(4.0, ge=0.5, le=10)   # continuous change-gated capture rate of the client (--fps)

    enabled: bool = False   # off until the user turns it on here; no plugin can ask for it
    vendor_dir: str = "data/vendor/freefall"    # scripts/screen_setup.sh installs it here
    provider: str = "openrouter:google/gemini-3.8-flash"
    decider: str = "structured:openrouter:google/gemini-3.8-flash"
    # LIVE-ROUTE (AMA-53): mode auto + GEMINI_API_KEY = model-planned screen tasks run on this native Gemini planner
    # (direct generateContent on GEMINI_API_KEY, no OpenRouter); "" = always use `provider`. Without GEMINI_API_KEY
    # `provider` runs exactly as before. A planner chosen in Settings (other than `provider`) always wins.
    gemini_provider: str = Field("gemini-computer-use:gemini-3.5-flash", pattern=r"^(?:|gemini(?:-computer-use)?:[\w./-]{1,80})$")
    # Freefall live-mode pixel grounder (FREEFALL_GROUNDER): "" = Freefall's own default, "off" = AX table only,
    # or a provider spec; openrouter:<model> runs on OPENROUTER_API_KEY (gemini-computer-use:* needs GEMINI_API_KEY)
    grounder: str = Field("", pattern=r"^(?:|off|[a-z][a-z0-9_-]*:[\w./:@-]{1,120})$")
    # OpenRouter reasoning effort for the sidecar ("" = reasoning off, Freefall's default; gemini-3.8-flash refuses that)
    reasoning: Literal["", "minimal", "low", "medium", "high"] = "minimal"
    confirm_policy: Literal["off", "risky", "every"] = "risky"   # default; Settings overrides (data/state/screen.json)
    # drive = moves the real cursor and brings the target app to the front; background = event posting, cursor stays
    # NATIVE2: dry-run = print, inject nothing; guide = show (point / draw), never act
    # NATIVE-SKYDIVE: auto = drive on OPENROUTER_API_KEY alone, plus Freefall live mode when GEMINI_API_KEY is set
    mode: Literal["auto", "drive", "background", "dry-run", "guide"] = "auto"   # the Settings row overrides it (data/state/screen.json)
    # CONTINUOUS-TASK: an ongoing task ("keep playing until the game ends") needs room; a one-shot task still ends at
    # the planner's done. The hard stops stay: a spoken stop, Esc twice, the lock watchdog, the daily token cap.
    task_timeout_s: float = Field(1800.0, gt=0, le=7200)
    max_turns: int = Field(120, ge=1, le=1000)   # Freefall planner turns per task (upstream default 6)
    # SPEEDFIX: the chat tool waits this long (was 20 s), then says "started"; the result line comes when it ends
    reply_wait_s: float = Field(2.0, ge=0, le=60)
    watchdog_s: float = Field(1.0, gt=0, le=10)
    blocklist_file: str = "~/Library/Application Support/Amadeus/blocklist.yaml"
    ports: ScreenPorts = Field(default_factory=ScreenPorts)
    # token saving (core/screen_fast.py)
    free_path: bool = True          # open app / URL, web search, key presses: system commands, no model call
    replay: bool = True             # replay cached successful line sequences without the model
    ax_first: bool = True           # the first turn sends only the accessibility table; a screenshot only if needed
    search_url: str = "https://www.google.com/search?q={q}"
    # REAL-BUGS: bundle id of the email app that "mail" / "email" means (used when installed); "" = system default
    email_app: str = Field("", pattern=r"^(?:|[A-Za-z0-9][A-Za-z0-9.-]{1,120})$")
    # after `escalate_after` failed steps in a row the task reruns once on this OpenRouter model ("" = never);
    # default; the Settings row overrides it (data/state/screen.json)
    strong_model: str = "anthropic/claude-sonnet-5.5"
    escalate_after: int = Field(2, ge=1, le=10)
    max_steps: int = Field(15, ge=1, le=100)        # mutating steps per task, then stop and ask
    daily_token_cap: int = Field(300_000, ge=0)     # model tokens per day (0 = no cap); Settings overrides it


class SelectAskConfig(_Strict):
    """SELECT-ASK: drag a box on the screen and ask about it (core/select_ask.py). `enabled: false` = no routes, no
    button, no shortcut; the other switches work alone."""

    enabled: bool = True
    auto_save_stuck_points: bool = True   # every answered question is kept in stuck_points_path
    hotkey_enabled: bool = True
    hotkey: str = Field("Cmd+Shift+A", pattern=r"^(?:(?:Cmd|Ctrl|Alt|Shift)\+){1,4}[A-Z0-9]$")
    stuck_points_path: str = "data/state/stuck_points.json"
    captures_dir: str = "data/state/captures"
    voice_confirm: bool = True            # V2: the next spoken turn after a capture is about it
    pending_ttl_s: float = Field(100.0, ge=10, le=600)   # ... for this long

    @field_validator("hotkey")
    @classmethod
    def _real_modifier(cls, v: str) -> str:
        if not {"Cmd", "Ctrl", "Alt"} & set(v.split("+")[:-1]):   # Shift+A alone would swallow a typed capital
            raise ValueError("select_ask.hotkey needs Cmd, Ctrl or Alt")
        return v


class BoardConfig(_Strict):
    """OPEN-BOARD: the shared whiteboard (core/board). Sessions are kept in <data_dir>/board. All values are starting points."""

    enabled: bool = True
    # provider:model or local-cli:..., like dialogue.teaching_model. It must read pictures. A local CLI is kept warm while a
    # board is open; an API model has nothing to start. null = the teaching model. The teaching models stand behind it.
    # Sonnet found every planted mistake and left correct work alone, in about 1 s; Haiku missed some (briefs/open-board-verify).
    model: str | None = "local-cli:claude/sonnet"
    effort: Literal["low", "medium", "high"] = "low"       # local CLIs only
    pause_s: float = Field(12.0, ge=1, le=600)             # no input for this long: a hint may be shown
    prepare_s: float = Field(6.0, ge=0, le=60)             # it is asked for this long before the pause is over
    hint_confidence: float = Field(0.9, ge=0, le=1)        # of the reading, the mathematics and the hint: each at least this
    idle_s: float = Field(900.0, ge=10, le=86400)          # a board nobody touches lets its workers go
    timeout_s: float = Field(45.0, gt=0, le=120)


class CompetitiveConfig(_Strict):
    """COMPETITIVE: matches of two or three people, or against a past record (core/competitive). Everything is kept in
    <data_dir>/competitive. "provisional" = accepted for now, not decided (COMPETITIVE-SPEC.md, "Still TBD")."""

    enabled: bool = True
    sprint_minutes: int = Field(50, ge=1, le=240)
    deep_minutes: int = Field(150, ge=2, le=600)            # learning and solving together
    learn_minutes: int = Field(50, ge=0, le=300)
    solve_minutes: int = Field(100, ge=1, le=300)
    time_bonus_cap: float = Field(0.9, ge=0, lt=1)          # below one mark: speed only separates equal marks
    default_rating: float = Field(1500, ge=0, le=4000)      # provisional: also the rating of a paper without one of its own
    elo_k: float = Field(24, gt=0, le=100)
    default_paper_weight: float = Field(1.1, gt=0, le=5)    # provisional: no formula from a paper's rating to its weight yet
    room_rating_ceiling_offset: float = Field(200, ge=0, le=2000)   # provisional: a paper lifts nobody further above its own rating
    ghost_rating_weight: float = Field(0.5, ge=0, le=1)     # provisional: a past record counts half
    three_player_rating: Literal["pairwise_average"] = "pairwise_average"     # provisional
    arena_time_hhmm: str = Field("20:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    upload_grace_seconds: int = Field(0, ge=0, le=3600)     # provisional: no uploads after time ends
    max_upload_bytes: int = Field(15_000_000, ge=1000, le=100_000_000)     # provisional
    max_upload_pages: int = Field(10, ge=1, le=200)         # provisional: of one PDF

    @model_validator(mode="after")
    def _deep_adds_up(self) -> CompetitiveConfig:
        if self.learn_minutes + self.solve_minutes != self.deep_minutes:
            raise ValueError("competitive.deep_minutes must be learn_minutes + solve_minutes")
        return self


class AmadeusConfig(_Strict):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    # `timezone:` in the YAML. "system" / "auto" = follow this Mac; or an explicit IANA name.
    # Read it resolved via `.timezone`, and as a tzinfo via `.tz` (see core/tz.py).
    tz_setting: str = Field("system", alias="timezone")
    paths: PathsConfig = Field(default_factory=PathsConfig)
    debounce: DebounceConfig = Field(default_factory=DebounceConfig)
    calendar: CalendarConfig = Field(default_factory=CalendarConfig)
    gatekeeper: GatekeeperConfig = Field(default_factory=GatekeeperConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    validation: ValidationConfig = Field(default_factory=ValidationConfig)
    llm: LLMCallConfig = Field(default_factory=LLMCallConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)
    run: RunConfig = Field(default_factory=RunConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)
    hub: HubConfig = Field(default_factory=HubConfig)
    lights_out: LightsOutConfig = Field(default_factory=LightsOutConfig)
    phone: PhoneConfig = Field(default_factory=PhoneConfig)
    study: StudyConfig = Field(default_factory=StudyConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    dialogue: DialogueConfig = Field(default_factory=DialogueConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    screen: ScreenConfig = Field(default_factory=ScreenConfig)
    select_ask: SelectAskConfig = Field(default_factory=SelectAskConfig)
    board: BoardConfig = Field(default_factory=BoardConfig)
    competitive: CompetitiveConfig = Field(default_factory=CompetitiveConfig)
    base_dir: Path = Field(default=REPO_ROOT, exclude=True)
    _source: Callable[[], str] | None = PrivateAttr(default=None)
    _live: LiveZone | None = PrivateAttr(default=None)
    _path: Path | None = PrivateAttr(default=None)   # the file this was loaded from (Settings writes to it)

    @model_validator(mode="before")
    @classmethod
    def _retired_settings(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        for key in ("olv", "hands"):
            data.pop(key, None)
        if isinstance(data.get("tts"), dict):
            data["tts"] = dict(data["tts"])
            data["tts"].pop("olv_dir", None)
        for section, key, current in (("dialogue", "engine", "core"), ("voice", "engine", "core"), ("ui", "renderer", "app")):
            block = data.get(section)
            if isinstance(block, dict) and block.get(key) == "olv":
                data[section] = {**block, key: current}
        return data

    @field_validator("tz_setting")
    @classmethod
    def _tz(cls, value: str) -> str:
        if is_system(value):
            return "system"
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @property
    def timezone(self) -> str:
        """The IANA zone in effect right now (follows the system zone / a changed config file)."""
        return resolve_timezone(self._live_setting())

    @property
    def tz(self) -> ZoneInfo:
        """tzinfo for local time. Explicit zone and no config file: a plain ZoneInfo. Otherwise a live
        zone that follows the system zone and edits to the config file's `timezone:` (no restart)."""
        if self._live is None:
            if self._source is None and not is_system(self.tz_setting):
                return ZoneInfo(self.tz_setting)
            self._live = LiveZone(self._live_setting)
        return self._live

    def _live_setting(self) -> str:
        return self._source() if self._source is not None else self.tz_setting

    def resolve(self, path: str) -> Path:
        """Resolve a configured path relative to the project base directory."""
        p = Path(path).expanduser()
        return p if p.is_absolute() else self.base_dir / p


def load_config(path: str | Path | None = None, *, base_dir: Path | None = None) -> AmadeusConfig:
    """Load amadeus.yaml. Relative paths resolve against `base_dir` (default: repo root)."""
    cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
    data: dict[str, Any] = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{cfg_path}: top level must be a mapping")
    if base_dir is None:
        base_dir = cfg_path.resolve().parent.parent
    cfg = AmadeusConfig(**data, base_dir=base_dir)
    # watch the file so a changed `timezone:` (Settings, or a hand edit) applies without a restart
    cfg._source = ConfigTimezoneSource(cfg_path, cfg.tz_setting)
    cfg._path = cfg_path
    return cfg


def save_value(path: Path, section: str, key: str, value: str) -> None:
    """Set `section: key:` in a config file and leave every other byte as it is (comments too). ValueError when the
    result would not read back as exactly that one change; the file is then untouched."""
    path = path.resolve()
    text = path.read_text(encoding="utf-8")
    line = f"  {key}: {json.dumps(value)}"
    head = re.search(rf"^{re.escape(section)}:[ \t]*(?:#.*)?\n", text, re.MULTILINE)
    if head is None:
        raise ValueError(f"no {section}: section")
    after = re.compile(r"^[^\s#]", re.MULTILINE).search(text, head.end())
    end = after.start() if after else len(text)
    old = re.compile(rf"^  {re.escape(key)}:[^\n#]*?(?=[ \t]*(?:#|$))", re.MULTILINE).search(text, head.end(), end)
    new = text[: old.start()] + line + text[old.end():] if old else text[: head.end()] + line + "\n" + text[head.end():]
    want = yaml.safe_load(text)
    want[section] = {**(want[section] or {}), key: value}
    if yaml.safe_load(new) != want:
        raise ValueError(f"{section}.{key} cannot be changed safely")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(new, encoding="utf-8")
    tmp.chmod(path.stat().st_mode & 0o777)
    tmp.replace(path)
