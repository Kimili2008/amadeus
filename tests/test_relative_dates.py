"""Relative-dates line in the memory block, and the injected / not-injected log lines."""

from __future__ import annotations

import logging
import sys
from datetime import date, datetime, timezone

from core.actions import ActionAudit
from core.clock import FakeClock
from core.config import REPO_ROOT
from core.memory import MemoryFlow, MemoryStore
from core.memory.engine import BLOCK_CHARS, RELATIVE_DATES_HINT, relative_dates_line

OLV_DIR = REPO_ROOT / "integrations" / "olv"
if str(OLV_DIR) not in sys.path:
    sys.path.insert(0, str(OLV_DIR))

import memory_context  # noqa: E402


def make(tmp_path, when, tz="Europe/London", log=None):
    store = MemoryStore(tmp_path / "memory", max_bytes=65536)
    store.ensure()
    clock = FakeClock(when)
    return store, clock, MemoryFlow(store, ActionAudit(tmp_path / "audit.jsonl"), clock, tz, log=log)


def test_wednesday():
    line = relative_dates_line(date(2026, 12, 9))
    assert line.startswith(
        "Relative dates: today = Wednesday 2026-12-09; tomorrow = Thursday 2026-12-10; "
        "the day after tomorrow = Friday 2026-12-11; rest of this week: Saturday 2026-12-12, Sunday 2026-12-13"
    )
    assert line.endswith("next Monday = Monday 2026-12-14")


def test_sunday_boundary():
    line = relative_dates_line(date(2026, 12, 13))
    assert "tomorrow = Monday 2026-12-14" in line
    assert "the day after tomorrow = Tuesday 2026-12-15" in line
    assert "rest of this week: none" in line
    assert "next Monday = Monday 2026-12-14" in line


def test_saturday_and_friday():
    sat = relative_dates_line(date(2026, 12, 12))
    assert "tomorrow = Sunday 2026-12-13" in sat and "the day after tomorrow = Monday 2026-12-14" in sat
    assert "rest of this week: none" in sat
    fri = relative_dates_line(date(2026, 12, 11))
    assert "tomorrow = Saturday 2026-12-12" in fri and "the day after tomorrow = Sunday 2026-12-13" in fri
    assert "rest of this week: none" in fri


def test_block_has_line_and_follows_clock(tmp_path):
    london = timezone.utc
    store, clock, f = make(tmp_path, datetime(2026, 12, 9, 12, 0, tzinfo=london))
    b = f.block("")
    assert relative_dates_line(date(2026, 12, 9)) in b and RELATIVE_DATES_HINT in b
    clock.set(datetime(2026, 12, 10, 12, 0, tzinfo=london))
    b2 = f.block("")
    assert "today = Thursday 2026-12-10" in b2 and "today = Wednesday" not in b2
    assert not list((tmp_path / "memory").rglob("*Relative*"))   # nothing stored


def test_local_date_near_midnight(tmp_path):
    _, _, f = make(tmp_path, datetime(2026, 12, 9, 23, 30, tzinfo=timezone.utc), tz="Asia/Shanghai")
    assert "today = Thursday 2026-12-10" in f.block("")


def test_line_survives_truncation(tmp_path):
    store, _, f = make(tmp_path, datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc))
    for i in range(200):
        store.add_line("courses/big.md", f"line {i} " + "y" * 60, description="Big course", aliases=["big"])
    for i in range(40):
        store.add_line("profile.md", f"profile fact {i} " + "z" * 150)
    b = f.block("big", status="x")
    assert len(b) <= BLOCK_CHARS + 100
    assert relative_dates_line(date(2026, 12, 9)) in b and RELATIVE_DATES_HINT in b


def test_core_logs_size_only(tmp_path):
    logs: list[str] = []
    store, _, f = make(tmp_path, datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc), log=logs.append)
    store.add_line("profile.md", "SECRET-MARKER-TEXT")
    res = f.context({"text": "hello", "turn_id": "t1"})
    assert any(m.startswith("memory: block built (") and m.endswith(" chars)") for m in logs)
    assert not any("SECRET-MARKER-TEXT" in m for m in logs)
    assert "SECRET-MARKER-TEXT" in res["text"]


def test_bridge_logs_injected_and_not_injected(caplog):
    caplog.set_level(logging.INFO, logger="amadeus.memory")
    ctx = memory_context.MemoryContext(post=lambda u, b, t: {"text": "PRIVATE-NOTE"})
    out = memory_context.augment_system("sys", "hi", "t1", False, ctx)
    assert "PRIVATE-NOTE" in out
    assert "Amadeus memory: block injected (12 chars)" in caplog.text
    assert "PRIVATE-NOTE" not in caplog.text
    caplog.clear()
    ctx2 = memory_context.MemoryContext(post=lambda u, b, t: {"text": ""})
    assert memory_context.augment_system("sys", "hi", "t2", False, ctx2) == "sys"
    assert "Amadeus memory: block not injected" in caplog.text
