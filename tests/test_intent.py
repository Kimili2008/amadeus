"""Speech intent bridge: keyword matcher, sender fallback, /intent/action and /lights/snooze."""

from __future__ import annotations

import importlib.util
import json
from datetime import timedelta

import pytest

from core.config import REPO_ROOT
from core.gatekeeper import LightsOutLedger
from core.lights_out import speech_action_route

from core.clock import FakeClock

from tests.test_lights_out import Rig, at

spec = importlib.util.spec_from_file_location("amadeus_intent", REPO_ROOT / "integrations" / "olv" / "intent.py")
intent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(intent)


def z(codes: str) -> str:
    """CJK text from hex code points (the repo bans CJK literals)."""
    return intent._k(codes)[0]


def kind(text):
    m = intent.match_intent(text)
    return m and m["intent"]


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("Make it bigger", "grow"),
        ("bigger please!", "grow"),
        ("could you make your window a bit bigger for me now", "grow"),
        ("SMALLER", "shrink"),
        ("reset your size", "reset"),
        ("push this window away", "dismiss"),
        ("dismiss this window", "dismiss"),
        ("bring it back", "restore"),
        ("turn the lights back on", "lights"),
        ("undim", "lights"),
        (z("5927 4e00 70b9"), "grow"),  # bigger
        (z("653e 5927 4e00 4e0b 7a97 53e3"), "grow"),  # enlarge the window
        (z("5c0f 4e00 70b9 5427"), "shrink"),  # a bit smaller
        (z("7f29 5c0f"), "shrink"),
        (z("6062 590d 5927 5c0f"), "reset"),
        (z("628a 5b83 63a8 5f00"), "dismiss"),  # push it away
        (z("6325 8d70"), "dismiss"),
        (z("62ff 56de 6765"), "restore"),
        (z("4eae 56de 6765"), "lights"),
        (z("8c03 4eae 4e00 70b9"), "lights"),
        (z("5927 304d 304f 3057 3066"), "grow"),  # JA: make it bigger
        (z("5c0f 3055 304f 3057 3066"), "shrink"),
        (z("660e 308b 304f 3057 3066"), "lights"),
    ],
)
def test_matches(text, want):
    assert kind(text) == want


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hello there",
        "my problem keeps getting bigger every single day honestly",  # long, no window context
        "push the code to github",
        "make the volume bigger",
        "don't make it bigger",
        z("58f0 97f3 5927 4e00 70b9"),  # sound louder
        z("4eca 5929 7684 4f5c 4e1a 91cf 6bd4 6628 5929 5927 4e00 70b9 70b9 554a"),  # long sentence about homework
        z("4e0d 8981 653e 5927"),  # don't enlarge
    ],
)
def test_negatives(text):
    assert intent.match_intent(text) is None


def test_action_shapes():
    assert intent.match_intent("bigger") == {"type": "window_self", "op": "grow", "intent": "grow"}
    assert intent.match_intent(z("62ff 56de"))["type"] == "window_restore"
    assert intent.note_for(intent.match_intent("smaller")) == "[system: window shrunk]"


# --- sender -----------------------------------------------------------------------------


class FakePoster:
    def __init__(self, hub_up=True, hub_code=200):
        self.hub_up, self.hub_code, self.calls = hub_up, hub_code, []

    def __call__(self, url, body, timeout_s):
        self.calls.append((url, body, timeout_s))
        if ":12394" in url:
            if not self.hub_up:
                raise ConnectionRefusedError("down")
            return self.hub_code
        return 200


def test_sender_uses_hub_and_snoozes_for_lights():
    p = FakePoster()
    assert intent.send_intent(intent.match_intent("turn the lights back on"), poster=p) == "hub"
    assert [c[0] for c in p.calls] == ["http://127.0.0.1:12394/intent/action", "http://127.0.0.1:12394/lights/snooze"]
    assert p.calls[0][1] == {"type": "clear_overlay"} and p.calls[1][1] == {"minutes": 60}
    assert all(c[2] == 1.0 for c in p.calls)


@pytest.mark.parametrize("poster", [FakePoster(hub_up=False), FakePoster(hub_code=404)])
def test_sender_falls_back_to_hands(poster):
    assert intent.send_intent(intent.match_intent("smaller"), poster=poster) == "hands"
    assert poster.calls[-1][:2] == ("http://127.0.0.1:12396/action", {"type": "window_self", "op": "shrink"})


def test_sender_never_raises():
    def boom(url, body, timeout_s):
        raise ValueError("x")

    assert intent.send_intent(intent.match_intent("bigger"), poster=boom) == "failed"


def test_handle_user_text_sends_in_background():
    import threading

    got, done = [], threading.Event()
    assert intent.handle_user_text("hi", send=lambda i: got.append(i)) is None
    assert intent.handle_user_text("bigger", send=lambda i: (got.append(i), done.set()))["intent"] == "grow"
    assert done.wait(2) and got[0]["op"] == "grow"


# --- core routes ------------------------------------------------------------------------


def test_snooze_route_clears_and_suppresses_nudges(tmp_path):
    night_clock = FakeClock(at(2, 1, 0))
    assert Rig(tmp_path / "control", night_clock).policy.tick()  # a nudge is due at this time
    rig = Rig(tmp_path, night_clock)
    code, reply = rig.policy.snooze({"minutes": 60})
    assert code == 200 and reply["ok"]
    assert rig.target.kinds == ["clear_overlay"]
    assert rig.policy.tick() == []
    # persisted with the lights-out state
    assert LightsOutLedger(rig.state_file).snoozed(night_clock.now())
    assert json.loads(rig.state_file.read_text())["snooze_until"]
    assert not rig.ledger.snoozed(night_clock.now() + timedelta(minutes=61))
    assert rig.policy.snooze({"minutes": "x"})[0] == 400


def test_intent_action_route_whitelists_and_audits(tmp_path):
    rig = Rig(tmp_path, FakeClock(at(2, 1, 0)))
    route = speech_action_route(rig.dispatcher)
    code, reply = route({"type": "window_self", "op": "shrink"})
    assert code == 200 and reply["action"]["type"] == "window_self"
    assert route({"type": "crt_off"})[0] == 403
    assert route({"type": "window_self", "op": "explode"})[0] == 400
    rows = [json.loads(line) for line in (tmp_path / "actions.jsonl").read_text().splitlines()]
    assert {r["source"] for r in rows} == {"speech"}
    assert any(r["type"] == "crt_off" and r["status"] != "delivered" for r in rows)
