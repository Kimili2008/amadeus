"""Configuration models for config/amadeus.yaml (pydantic, with defaults)."""

from __future__ import annotations

import re
import sys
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


MAC_SNAPSHOT_FILE = "~/Library/Application Support/Amadeus/calendar.json"
WIN_SNAPSHOT_FILE = "~/AppData/Local/Amadeus/calendar.json"
DEFAULT_SNAPSHOT_FILE = WIN_SNAPSHOT_FILE if sys.platform == "win32" else MAC_SNAPSHOT_FILE


def platform_snapshot_file(configured: str | None) -> str:
    """The shared amadeus.yaml names the macOS path; on Windows that means the Windows default."""
    if not configured or configured == MAC_SNAPSHOT_FILE:
        return DEFAULT_SNAPSHOT_FILE
    return configured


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


class OLVConfig(_Strict):
    url: str = "http://127.0.0.1:12393"
    timeout_s: float = Field(30.0, gt=0)
    busy_wait_s: float = Field(20.0, ge=0)


class OpenAITTSBackend(_Strict):
    """An OpenAI-compatible /v1/audio/speech endpoint (OLV engine `openai_tts`)."""

    base_url: str | None = None
    model: str | None = None        # null = keep what OLV's conf.yaml already has
    voice: str | None = None
    file_extension: str | None = None
    api_key_env: str = "TTS_API_KEY"  # api backend only; the key stays in the environment


class FishTTSBackend(_Strict):
    """Fish Audio cloud TTS (OLV engine `fish_api_tts`), streamed for low latency."""

    reference_id: str | None = None  # fish.audio voice model ID; null = keep OLV's value (no IDs in this repo)
    model: str | None = None         # e.g. s2.1-pro-free; null = keep OLV's value
    latency: Literal["normal", "balanced", "low"] = "balanced"
    streaming: bool = True
    base_url: str = "https://api.fish.audio"
    api_key_env: str = "FISH_API_KEY"  # the key stays in the environment


class EdgeTTSBackend(_Strict):
    voice: str = "ja-JP-NanamiNeural"


class TTSConfig(_Strict):
    backend: Literal["local", "api", "edge"] = "local"
    olv_dir: str = "~/Developer/Open-LLM-VTuber"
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


class HandsConfig(_Strict):
    """amadeus-hands (Hammerspoon hs.httpserver) on this Mac."""

    enabled: bool = True
    url: str = "http://127.0.0.1:12396"
    timeout_s: float = Field(1.0, gt=0)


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
    timeout_s: float = Field(2.5, gt=0, le=10)   # DuckDuckGo request; the OLV bridge waits <= 3 s in total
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
    persona_dir: str = "persona/kurisu"


class MemoryConfig(_Strict):
    """MEM phase A: long-term memory under <data_dir>/memory (gitignored)."""

    enabled: bool = True
    quiet_seconds: float = Field(600.0, ge=10, le=86400)   # hidden test knob: quiet time before the write pass
    summary_hour: int = Field(4, ge=0, le=23)              # daily summary at the first quiet moment after this hour
    max_file_bytes: int = Field(4096, ge=512, le=65536)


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
    olv: OLVConfig = Field(default_factory=OLVConfig)
    run: RunConfig = Field(default_factory=RunConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)
    hub: HubConfig = Field(default_factory=HubConfig)
    hands: HandsConfig = Field(default_factory=HandsConfig)
    lights_out: LightsOutConfig = Field(default_factory=LightsOutConfig)
    phone: PhoneConfig = Field(default_factory=PhoneConfig)
    study: StudyConfig = Field(default_factory=StudyConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    base_dir: Path = Field(default=REPO_ROOT, exclude=True)
    _source: Callable[[], str] | None = PrivateAttr(default=None)
    _live: LiveZone | None = PrivateAttr(default=None)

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
    return cfg
