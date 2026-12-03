#!/usr/bin/env python3
"""Latency baseline from the companion (OLV) log.

OLV writes one line per voice turn, e.g.

    2026-12-03 23:09:35 | INFO | ...latency:report:36 | LATENCY asr=2 llm_ttft=980 clause1=1064
        pcm1=1805 tts1=1806 sent1=1811 (ms from mic-audio-end)

All values are milliseconds from the end of the user's speech. The headline metric
"end of speech -> first audio" is sent1 (first audio chunk sent to the client); tts1 is used when
sent1 is missing.

The log line does not say which client (browser tab or Amadeus.app) was talking, so compare the two
by time window: run one session with only the browser, one with only the app, then

    latency_baseline.py --window browser="2026-12-04 10:00,2026-12-04 10:15" \\
                        --window app="2026-12-04 10:20,2026-12-04 10:35" --threshold 300

Stdlib only. Read-only: it never touches OLV.
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_LOG = Path.home() / "Developer/kurisu-tts/logs/olv.log"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
FIELD = re.compile(r"(\w+)=(-?\d+(?:\.\d+)?)")
ORDER = ["filler", "asr", "llm_ttft", "clause1", "pcm1", "tts1", "sent1"]
HEADLINE = "sent1"


def parse_time(s: str) -> datetime:
    s = s.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    raise argparse.ArgumentTypeError(f"bad time {s!r}; use 'YYYY-MM-DD HH:MM[:SS]'")


def read_turns(path: Path) -> list[tuple[datetime | None, dict[str, float]]]:
    turns = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            if "LATENCY " not in raw:
                continue
            line = ANSI.sub("", raw)
            body = line.split("LATENCY ", 1)[1].split("(", 1)[0]
            fields = {k: float(v) for k, v in FIELD.findall(body)}
            if not fields:
                continue
            if HEADLINE not in fields and "tts1" in fields:
                fields[HEADLINE] = fields["tts1"]
            m = TS.match(line)
            turns.append((datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S") if m else None, fields))
    return turns


def pct(values: list[float], p: float) -> float:
    """Nearest-rank percentile (p in 0..100)."""
    s = sorted(values)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]


def median(values: list[float]) -> float:
    s, n = sorted(values), len(values)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def select(turns, since: datetime | None, until: datetime | None):
    return [f for t, f in turns if (since is None or (t and t >= since)) and (until is None or (t and t <= until))]


def summarize(label: str, rows: list[dict[str, float]]) -> dict[str, float]:
    keys = [k for k in ORDER if any(k in r for r in rows)] + sorted({k for r in rows for k in r} - set(ORDER))
    print(f"\n== {label}: {len(rows)} turns")
    if not rows:
        return {}
    print(f"{'field':<10}{'count':>7}{'median':>9}{'p90':>8}{'min':>8}{'max':>8}")
    meds = {}
    for k in keys:
        v = [r[k] for r in rows if k in r]
        meds[k] = median(v)
        print(f"{k:<10}{len(v):>7}{meds[k]:>9.0f}{pct(v, 90):>8.0f}{min(v):>8.0f}{max(v):>8.0f}")
    h = [r[HEADLINE] for r in rows if HEADLINE in r]
    if h:
        print(f"end of speech -> first audio ({HEADLINE}): median {median(h):.0f} ms, p90 {pct(h, 90):.0f} ms")
    return meds


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, default=DEFAULT_LOG, help=f"OLV log (default {DEFAULT_LOG})")
    ap.add_argument("--since", type=parse_time, help="only turns at/after this local time")
    ap.add_argument("--until", type=parse_time, help="only turns at/before this local time")
    ap.add_argument("--label", default="all", help="name printed for the --since/--until selection")
    ap.add_argument("--last", type=int, help="only the last N turns of the selection")
    ap.add_argument("--window", action="append", default=[], metavar='LABEL="SINCE[,UNTIL]"',
                    help="named time window; repeat (e.g. browser=..., app=...) to compare")
    ap.add_argument("--threshold", type=float, default=300, help="max allowed median difference in ms (default 300)")
    a = ap.parse_args(argv)

    if not a.log.exists():
        print(f"log not found: {a.log}", file=sys.stderr)
        return 2
    turns = read_turns(a.log)

    if not a.window:
        rows = select(turns, a.since, a.until)
        if a.last:
            rows = rows[-a.last:]
        summarize(a.label, rows)
        return 0

    meds = {}
    for w in a.window:
        label, _, span = w.partition("=")
        since, _, until = span.partition(",")
        rows = select(turns, parse_time(since) if since else None, parse_time(until) if until else None)
        meds[label] = summarize(label, rows[-a.last:] if a.last else rows)
    labels = [k for k in meds if HEADLINE in meds[k]]
    if len(labels) >= 2:
        x, y = labels[0], labels[1]
        d = meds[y][HEADLINE] - meds[x][HEADLINE]
        ok = abs(d) <= a.threshold
        print(f"\n{y} - {x} median {HEADLINE}: {d:+.0f} ms  (threshold {a.threshold:.0f} ms) -> {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
