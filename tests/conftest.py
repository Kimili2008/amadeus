"""Shared fixtures: a config with all runtime paths under tmp_path, a fake clock, the real persona."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from core.clock import FakeClock
from core.config import REPO_ROOT, AmadeusConfig, HandsConfig, HubConfig, PathsConfig
from core.debounce import EventBatch
from core.events import Event, EventKind
from core.persona import Persona, load_persona
from core.speech_log import SpeechLog

LONDON = ZoneInfo("Europe/London")
UTC = ZoneInfo("UTC")


def make_config(tmp_path: Path, **overrides) -> AmadeusConfig:
    paths = PathsConfig(
        data_dir=str(tmp_path / "data"),
        today_file=str(tmp_path / "data" / "today.json"),
        log_dir=str(tmp_path / "data" / "logs"),
        audit_file=str(tmp_path / "data" / "audit.jsonl"),
        persona_dir=str(REPO_ROOT / "persona" / "kurisu"),
    )
    # Never bind the real hub port or contact Hammerspoon from tests unless a test opts in.
    overrides.setdefault("hub", HubConfig(enabled=False, port=0))
    overrides.setdefault("hands", HandsConfig(enabled=False, url="http://127.0.0.1:9"))
    return AmadeusConfig(paths=paths, base_dir=tmp_path, **overrides)


def make_event(kind: EventKind, at: datetime, **payload) -> Event:
    return Event(kind=kind, source="test", created_at=at, payload=payload)


def make_batch(*events: Event) -> EventBatch:
    return EventBatch(tuple(events), events[0].created_at, events[-1].created_at)


@pytest.fixture
def config(tmp_path: Path) -> AmadeusConfig:
    return make_config(tmp_path)


@pytest.fixture
def clock() -> FakeClock:
    # 12:00 London time on a winter weekday (GMT == UTC).
    return FakeClock(datetime(2026, 12, 1, 12, 0, tzinfo=LONDON))


@pytest.fixture
def log(config: AmadeusConfig) -> SpeechLog:
    return SpeechLog(config.resolve(config.paths.log_dir), config.tz)


@pytest.fixture(scope="session")
def persona() -> Persona:
    return load_persona(REPO_ROOT / "persona" / "kurisu")
