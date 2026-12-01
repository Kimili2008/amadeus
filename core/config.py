"""Configuration models for config/amadeus.yaml (pydantic, with defaults)."""

from __future__ import annotations

import re
from datetime import time
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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
        start, end = time.fromisoformat(self.start), time.fromisoformat(self.end)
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


class EdgeTTSBackend(_Strict):
    voice: str = "ja-JP-NanamiNeural"


class TTSConfig(_Strict):
    backend: Literal["local", "api", "edge"] = "local"
    olv_dir: str = "~/Developer/Open-LLM-VTuber"
    local: OpenAITTSBackend = Field(
        default_factory=lambda: OpenAITTSBackend(base_url="http://127.0.0.1:8880/v1", voice="Neutral")
    )
    api: OpenAITTSBackend = Field(default_factory=OpenAITTSBackend)
    edge: EdgeTTSBackend = Field(default_factory=EdgeTTSBackend)


class RunConfig(_Strict):
    tick_s: float = Field(2.0, gt=0)


class PathsConfig(_Strict):
    data_dir: str = "data"
    today_file: str = "data/today.json"
    log_dir: str = "data/logs"
    audit_file: str = "data/audit/llm_usage.jsonl"
    persona_dir: str = "persona/kurisu"


class AmadeusConfig(_Strict):
    timezone: str = "Europe/London"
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
    base_dir: Path = Field(default=REPO_ROOT, exclude=True)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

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
    return AmadeusConfig(**data, base_dir=base_dir)
