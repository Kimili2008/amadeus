"""macOS activity sources with injected probes (run on any OS)."""

from __future__ import annotations

from core.events import EventKind
from core.mac_sources import (
    FrontAppSource,
    IdleSource,
    front_app_name,
    front_window_title,
    idle_seconds,
)


class Seq:
    def __init__(self, *values):
        self.values = list(values)

    def __call__(self):
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]


def run_for(source, clock, seconds, step=10):
    events = []
    for _ in range(int(seconds // step)):
        events += source.tick()
        clock.advance(step)
    return events


def test_front_app_needs_dwell_and_fires_once(clock):
    src = FrontAppSource(clock, interval_s=10, dwell_s=60, app_probe=lambda: "Safari", title_probe=lambda: "YouTube")
    events = run_for(src, clock, 300)
    assert len(events) == 1
    e = events[0]
    assert e.kind is EventKind.ACTIVITY and e.source == "front_app"
    assert e.payload["app"] == "Safari" and e.payload["window_title"] == "YouTube"
    assert e.payload["in_front_for_min"] >= 1


def test_quick_switching_produces_nothing(clock):
    apps = Seq(*(["Safari", "Notes"] * 30))
    src = FrontAppSource(clock, interval_s=10, dwell_s=60, app_probe=apps, title_probe=lambda: None)
    assert run_for(src, clock, 300) == []


def test_switch_reports_previous_app_and_ignores(clock):
    apps = Seq(*(["Notes"] * 10 + ["loginwindow"] * 10 + ["Safari"] * 10))
    src = FrontAppSource(
        clock, interval_s=10, dwell_s=30, include_window_titles=False,
        ignore_apps=["loginwindow"], app_probe=apps, title_probe=lambda: "never",
    )  # fmt: skip
    events = run_for(src, clock, 300)
    assert [e.payload["app"] for e in events] == ["Notes", "Safari"]
    assert events[1].payload["previous_app"] == "loginwindow"
    assert "window_title" not in events[0].payload


def test_title_change_counts_unless_disabled(clock):
    titles = Seq(*(["Homework.pdf"] * 10 + ["YouTube"] * 10))
    src = FrontAppSource(clock, interval_s=10, dwell_s=30, app_probe=lambda: "Chrome", title_probe=titles)
    assert [e.payload["window_title"] for e in run_for(src, clock, 200)] == ["Homework.pdf", "YouTube"]
    titles = Seq(*(["Homework.pdf"] * 10 + ["YouTube"] * 10))
    src = FrontAppSource(
        clock, interval_s=10, dwell_s=30, emit_on_title_change=False, app_probe=lambda: "Chrome", title_probe=titles
    )
    assert len(run_for(src, clock, 200)) == 1


def test_title_probe_disabled_after_failures(clock):
    calls = []

    def title():
        calls.append(1)
        return None

    src = FrontAppSource(clock, interval_s=10, dwell_s=30, app_probe=lambda: "Chrome", title_probe=title)
    run_for(src, clock, 200)
    assert len(calls) == 3


def test_long_title_truncated_and_missing_app(clock):
    src = FrontAppSource(clock, interval_s=1, dwell_s=0, app_probe=Seq(None, "A"), title_probe=lambda: "x" * 500)
    assert src.tick() == []
    clock.advance(1)
    src.tick()
    clock.advance(1)
    (event,) = src.tick()
    assert len(event.payload["window_title"]) == 120


def test_idle_fires_once_on_return(clock):
    idle = Seq(5, 700, 710, 720, None, 2, 3)
    src = IdleSource(clock, interval_s=10, threshold_s=600, probe=idle)
    events = run_for(src, clock, 80)
    assert len(events) == 1
    assert events[0].payload["type"] == "returned_after_away" and events[0].payload["away_min"] >= 11
    assert not src.away


def test_probes_parse_tool_output():
    outputs = {
        "front": 'ASN:0x0-0x1d01d:\n',
        "info": '"LSDisplayName"="Google Chrome"\n',
        "osascript": "Homework - Google Docs\n",
        "ioreg": '  |   "HIDIdleTime" = 12500000000\n',
    }

    def run(cmd):
        if cmd[:2] == ["lsappinfo", "front"]:
            return outputs["front"]
        if cmd[:2] == ["lsappinfo", "info"]:
            return outputs["info"]
        return outputs[cmd[0]]

    assert front_app_name(run) == "Google Chrome"
    assert front_window_title(run) == "Homework - Google Docs"
    assert idle_seconds(run) == 12.5
    assert front_app_name(lambda cmd: None) is None
    assert front_window_title(lambda cmd: "") is None
    assert idle_seconds(lambda cmd: None) is None
