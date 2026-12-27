"""CALLFIX4: an answered call's first turn: greeting at once, the generated text only for the check, latency."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types

from core.config import REPO_ROOT
from core.lock import LATENCY_KEYS
from tests.test_lock1 import make

# --- core: audit -------------------------------------------------------------------------------


def audit(tmp_path):
    return [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines() if x.strip()]


LAT = {"greeting": True, "greeting_ms": 480, "first_token_ms": 3100, "first_audio_ms": 4200, "from": "answer",
       "interrupted": False}


def test_handover_opening_check_uses_the_generated_text_and_logs_latency(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "lock_end", "handover_end": "2026-12-01T18:00:00Z"})
    flow.context({"proactive": True})
    r = flow.opening({"reason": "lock_end", "text": "[joy] a ||EN|| Study is over. The sleep lock has started.", **LAT})
    assert r["checked"] is True and r["contradicts"] is False
    last = audit(tmp_path)[-1]
    assert last["type"] == "lockcall" and last["status"] == "opening ok"
    assert last["params"]["first_token_ms"] == 3100 and last["params"]["greeting_ms"] == 480


def test_interrupted_handover_turn_is_no_opening_not_ok(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.call({"event": "answered", "reason": "lock_end", "handover_end": "2026-12-01T18:00:00Z"})
    flow.context({"proactive": True})
    flow.opening({"reason": "lock_end", "text": "", **{**LAT, "first_token_ms": None, "interrupted": True}})
    assert audit(tmp_path)[-1]["status"] == "no opening"


def test_every_call_turn_logs_latency(tmp_path, log, clock):
    flow, *_ = make(tmp_path, log, clock)
    flow.opening({"reason": "night_1", "text": "[joy] a ||EN|| Go to bed.", **LAT})
    flow.opening({"reason": "sleep_soon", "text": "x", **LAT})
    flow.opening({"reason": "idle", "text": "y", **LAT})
    rows = audit(tmp_path)
    assert [(r["type"], r["status"], r["params"]["reason"]) for r in rows] == [
        ("night_call", "turn", "night_1"), ("lockcall", "turn", "sleep_soon"), ("lockcall", "turn", "idle")]
    assert all(r["params"]["first_audio_ms"] == 4200 for r in rows)
    assert flow.opening({"text": "old bridge, no latency"}) == {"ok": True, "checked": False}


