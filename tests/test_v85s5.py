"""V85S5: the old voice frontend fully out of the way with `voice.engine: core`: the core idle opener (the old proactive-speak timer),
the call opening via the core, and the Swift engine gate (no :12393 launch, probe or page).

No literal CJK here (repo hygiene).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.voice.idle import IdleOpener
from core.voice.service import VoiceService, attach_idle_opener

APP_DIR = Path(os.environ.get("AMADEUS_APP_DIR", str(Path.home() / "Developer" / "amadeus-app")))
SRC = APP_DIR / "Sources"


class FakeTimer:
    made: list[FakeTimer] = []

    def __init__(self, secs, fn, args=()):
        self.secs, self.fn, self.args = secs, fn, args
        self.started = self.cancelled = False
        FakeTimer.made.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        self.cancelled = True   # a fired timer is spent
        self.fn(*self.args)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def opener(busy=False, turn_code=200):
    FakeTimer.made = []
    clock, turns, actions, events, logs = Clock(), [], [], [], []

    def start_turn(body):
        turns.append(body)
        return turn_code, {"turn_id": f"t{len(turns)}"} if turn_code == 200 else {"error": "busy"}

    o = IdleOpener(start_turn=start_turn, busy=lambda: busy, broadcast=actions.append,
                   publish=lambda n, p: events.append((n, p)), log=logs.append, clock=clock, timer=FakeTimer)  # fmt: skip
    return o, SimpleNamespace(clock=clock, turns=turns, actions=actions, events=events, logs=logs)


def live(o):
    return [t for t in FakeTimer.made if t.started and not t.cancelled]


# --- idle opener timing -----------------------------------------------------------------------------------


def test_off_by_default():
    o, _ = opener()
    o.on_state("idle")
    assert not FakeTimer.made and o.status()["armed"] is False


def test_quiet_state_arms_the_interval_and_any_other_state_cancels():
    o, _ = opener()
    assert o.configure({"enabled": True, "seconds": 5})[0] == 200
    o.on_state("idle")
    assert len(live(o)) == 1 and live(o)[0].secs == 5.0
    o.on_state("listening")                                   # restarts, still one live timer
    assert len(live(o)) == 1
    o.on_state("thinking")
    assert live(o) == [] and o.status()["armed"] is False
    o.on_state("speaking")
    assert live(o) == []


def test_expiry_starts_one_proactive_turn_with_the_idle_time():
    o, s = opener()
    o.configure({"enabled": True, "seconds": 5})
    o.on_state("idle")
    s.clock.t += 5
    live(o)[0].fire()
    assert s.turns == [{"proactive": True}]
    assert s.events[-1] == ("voice.idle", {"action": "turn", "idle": 5, "code": 200, "turn_id": "t1"})
    assert any("v85s5: idle opener: proactive turn after 5 s -> 200 t1" in m for m in s.logs)
    assert live(o) == []                                       # once per idle entry: the reply re-arms it later


def test_a_stale_timer_never_fires():
    o, s = opener()
    o.configure({"enabled": True, "seconds": 5})
    o.on_state("idle")
    old = live(o)[0]
    o.on_state("speaking")
    old.fire()
    assert s.turns == []


def test_busy_defers_and_never_cuts_speech():
    o, s = opener(busy=True)
    o.configure({"enabled": True, "seconds": 5})
    o.on_state("idle")
    s.clock.t += 5
    live(o)[0].fire()
    assert s.turns == [] and o.deferred == 1 and len(live(o)) == 1   # re-armed, keeps the idle start
    o.busy = lambda: False
    s.clock.t += 5
    live(o)[0].fire()
    assert s.turns == [{"proactive": True}] and s.events[-1][1]["idle"] == 10


def test_away_holds_the_line_asks_the_app_and_keeps_the_cadence():
    o, s = opener()
    o.configure({"enabled": True, "seconds": 5, "away": True})
    o.on_state("idle")
    s.clock.t += 5
    live(o)[0].fire()
    s.clock.t += 5
    live(o)[0].fire()
    assert s.turns == []
    assert s.actions == [{"type": "idle_held", "idle": 5, "rearmed": False},
                         {"type": "idle_held", "idle": 10, "rearmed": True}]  # fmt: skip
    o.configure({"away": False})                               # back: the next expiry speaks
    s.clock.t += 5
    live(o)[0].fire()
    assert s.turns == [{"proactive": True}]


def test_failed_turn_rearms():
    o, s = opener(turn_code=409)
    o.configure({"enabled": True, "seconds": 5})
    o.on_state("idle")
    live(o)[0].fire()
    assert len(live(o)) == 1


def test_configure_validates_and_rearms_on_change():
    o, _ = opener()
    for bad in ({"enabled": "yes"}, {"away": 1}, {"seconds": 0}, {"seconds": True}, {"seconds": "5"}):
        assert o.configure(bad)[0] == 400
    o.configure({"enabled": True, "seconds": 5})
    o.on_state("idle")
    o.configure({"seconds": 9})
    assert [t.secs for t in live(o)] == [9.0]
    o.configure({"enabled": False})
    assert live(o) == []


# --- wiring into the core voice ---------------------------------------------------------------------------


class Dlg:
    def __init__(self):
        self.idle, self.got = True, []

    def turn(self, body):
        return 200, {"turn_id": "x"}

    def publish(self, name, payload):
        self.got.append(name)

    def is_idle(self):
        return self.idle


def test_attach_busy_and_activity_disarm():
    sent = []
    st = SimpleNamespace(speaking_turn=None, publish=lambda n, p: sent.append(n))
    svc = VoiceService(asr=None, tts=None, publish=lambda n, p: None, streamer=st)
    d = Dlg()
    o = attach_idle_opener(svc, d, SimpleNamespace(broadcast=lambda a: None), log=lambda m: None)
    assert o is not None and o._busy() is False
    st.speaking_turn = "r1"
    assert o._busy() is True                                    # a line is still spoken
    st.speaking_turn, d.idle = None, False
    assert o._busy() is True                                    # a turn / call / card runs
    svc.idle = o
    o.timer = FakeTimer
    o.configure({"enabled": True, "seconds": 3})
    svc.set_state({"state": "idle", "source": "ui"})            # /ui reports playback ended
    assert o.status()["armed"]
    st.publish("voice.audio", {})
    assert not o.status()["armed"] and sent == ["voice.audio"]
    svc.set_state({"state": "idle", "source": "ui"})
    d.publish("reply.delta", {})
    assert not o.status()["armed"] and d.got == ["reply.delta"]


def test_idle_route_and_no_opener_without_a_dialogue():
    svc = VoiceService(asr=None, tts=None, publish=lambda n, p: None)
    assert svc.idle_config({"enabled": True})[0] == 503
    assert attach_idle_opener(svc, SimpleNamespace(), None, log=lambda m: None) is None
    routes = {}
    svc.register(SimpleNamespace(on=routes.__setitem__, on_get=routes.__setitem__))
    assert routes["voice/idle"] == svc.idle_config


# --- Swift: engine gate, supervisor, companion ------------------------------------------------------------

