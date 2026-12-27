"""#4 summon HUD + test motions: hub routes, state replay, whitelist, CLI. Ephemeral 127.0.0.1 ports only."""

from __future__ import annotations

import pytest

import core.cli as cli
from core.actions import Action, ActionAudit, ActionDispatcher, Dropped, parse_action, parse_actions
from core.cli import build_parser, cmd_run, main
from core.config import HubConfig
from core.hub import Hub
from core.hud import HudController
from core.llm.fake import FakeLLM
from core.pipeline import ListSink

from tests.test_hub import SSE, request, wait_clients
from tests.test_run_cli import REPLY, _args


@pytest.fixture
def rig(tmp_path, clock):
    hub = Hub(0, heartbeat_s=0.2).start()
    audit = ActionAudit(tmp_path / "actions.jsonl")
    HudController(hub, ActionDispatcher([hub], audit, clock)).register(hub)
    yield hub, audit
    hub.stop()


# --- whitelist ------------------------------------------------------------------------


def test_summon_and_motion_are_policy_only():
    assert parse_action({"type": "summon", "state": "on"}, "policy") == Action("summon", {"state": "on"})
    assert parse_action({"type": "motion", "name": "Lean "}, "policy").params == {"name": "lean"}
    assert parse_action({"type": "summon", "state": "on"}, "policy").consumers == ("browser",)
    assert parse_action({"type": "motion", "name": "stop"}, "policy").consumers == ("browser",)
    for raw in ({"type": "summon", "state": "on"}, {"type": "motion", "name": "perch"}):
        dropped = parse_action(raw, "llm")
        assert isinstance(dropped, Dropped) and "not allowed from llm" in dropped.note
    accepted, dropped = parse_actions([{"type": "summon", "state": "off"}, {"type": "dim", "level": 0.2}], "llm")
    assert [a.type for a in accepted] == ["dim"] and len(dropped) == 1


@pytest.mark.parametrize("raw", [
    {"type": "summon"}, {"type": "summon", "state": "maybe"}, {"type": "summon", "state": 1},
    {"type": "motion"}, {"type": "motion", "name": "dance"}, {"type": "motion", "name": None},
])  # fmt: skip
def test_bad_params_are_dropped(raw):
    assert isinstance(parse_action(raw, "policy"), Dropped)


def test_extra_keys_noted():
    a = parse_action({"type": "summon", "state": "off", "x": 1}, "policy")
    assert a.params == {"state": "off"} and "ignored keys: x" in a.note


# --- /hud/toggle ----------------------------------------------------------------------


def test_toggle_flips_sets_and_audits(rig):
    hub, audit = rig
    assert hub.snapshot()["hud"] == "on"
    assert request(hub, "POST", "/hud/toggle", {})[:2] == (200, {"ok": True, "state": "off", "clients": 0})
    assert request(hub, "POST", "/hud/toggle")[1]["state"] == "on"
    assert request(hub, "POST", "/hud/toggle", {"state": "on"})[1]["state"] == "on"  # set, not flip
    assert request(hub, "POST", "/hud/toggle", {"state": "OFF"})[1]["state"] == "off"
    assert hub.snapshot()["hud"] == "off"
    assert request(hub, "POST", "/hud/toggle", {"state": "dim"})[0] == 400
    assert hub.snapshot()["hud"] == "off"
    rows = audit.read()
    assert [(r["type"], r["params"], r["source"], r["status"]) for r in rows] == [
        ("summon", {"state": s}, "policy", "no_client") for s in ("off", "on", "on", "off")
    ]


def test_toggle_broadcasts_and_counts_clients(rig):
    hub, audit = rig
    s = SSE(hub)
    try:
        assert s.next_event()[1]["hud"] == "on"
        wait_clients(hub, 1)
        code, body, _ = request(hub, "POST", "/hud/toggle", {})
        assert code == 200 and body == {"ok": True, "state": "off", "clients": 1}
        assert s.next_event() == ("action", {"type": "summon", "state": "off"})
        assert audit.read()[-1]["status"] == "delivered"
    finally:
        s.close()


def test_replay_off_on_connect_and_nothing_when_on(rig):
    hub, _ = rig
    assert hub.state.replay() == []  # "on" is the default look
    request(hub, "POST", "/hud/toggle", {"state": "off"})
    hub.broadcast({"type": "dim", "level": 0.3, "fade_ms": 0})
    s = SSE(hub)
    try:
        event, state = s.next_event()
        assert event == "state" and state["hud"] == "off"
        assert s.next_event() == ("action", {"type": "dim", "level": 0.3, "fade_ms": 0})
        assert s.next_event() == ("action", {"type": "summon", "state": "off", "replay": True})
    finally:
        s.close()
    request(hub, "POST", "/hud/toggle", {"state": "on"})
    assert hub.state.replay() == [{"type": "dim", "level": 0.3, "fade_ms": 0}]


def test_routes_not_wired_on_bare_hub():
    hub = Hub(0).start()
    try:
        assert request(hub, "POST", "/hud/toggle", {})[:2] == (404, {"error": "not wired"})
        assert request(hub, "POST", "/debug/motion", {"name": "lean"})[:2] == (404, {"error": "not wired"})
        assert hub.snapshot()["hud"] == "on"
    finally:
        hub.stop()


# --- /debug/motion --------------------------------------------------------------------


def test_debug_motion_validates_and_broadcasts(rig):
    hub, audit = rig
    s = SSE(hub)
    try:
        s.next_event()
        wait_clients(hub, 1)
        assert request(hub, "POST", "/debug/motion", {"name": "perch"})[:2] == (200, {"ok": True, "name": "perch", "clients": 1})
        assert s.next_event() == ("action", {"type": "motion", "name": "perch"})
        for bad in ({}, {"name": "dance"}, {"name": 3}):
            code, body, _ = request(hub, "POST", "/debug/motion", bad)
            assert code == 400 and "dismiss, lean, perch, stop" in body["error"]
        assert [r["params"] for r in audit.read()] == [{"name": "perch"}]
        assert hub.snapshot()["hud"] == "on" and hub.state.replay() == []  # motions are not state
    finally:
        s.close()


# --- CLI ------------------------------------------------------------------------------


def test_trigger_parser():
    p = build_parser()
    a = p.parse_args(["trigger", "summon"])
    assert a.trigger_command == "summon" and a.state is None
    assert p.parse_args(["trigger", "summon", "--state", "off"]).state == "off"
    assert p.parse_args(["trigger", "motion", "dismiss"]).name == "dismiss"
    for bad in (["trigger", "summon", "--state", "dim"], ["trigger", "motion", "dance"], ["trigger", "motion"]):
        with pytest.raises(SystemExit):
            p.parse_args(bad)


def test_trigger_cli_against_hub(rig, capsys):
    hub, _ = rig
    assert main(["trigger", "--hub-url", hub.url, "summon"]) == 0
    assert '"state": "off"' in capsys.readouterr().out
    assert main(["trigger", "--hub-url", hub.url, "summon", "--state", "off"]) == 0
    assert hub.snapshot()["hud"] == "off"
    assert main(["trigger", "--hub-url", hub.url, "summon"]) == 0
    assert hub.snapshot()["hud"] == "on"
    assert main(["trigger", "--hub-url", hub.url, "motion", "lean"]) == 0
    assert 'HTTP 200 {"ok": true, "name": "lean", "clients": 0}' in capsys.readouterr().out


def test_cmd_run_wires_hud_routes(tmp_path, config, clock, monkeypatch):
    cfg = config.model_copy(update={"hub": HubConfig(enabled=True, port=0)})
    seen: list[Hub] = []

    class Spy(HudController):
        def register(self, hub):
            seen.append(hub)
            super().register(hub)

    monkeypatch.setattr(cli, "HudController", Spy)
    replies = []

    def sleep(_):
        if seen and not replies:
            secret = {"X-Anagno-Token": seen[0].auth.token}
            replies.append(request(seen[0], "POST", "/hud/toggle", {}, secret)[:2])
            replies.append(request(seen[0], "POST", "/debug/motion", {"name": "stop"}, secret)[:2])

    rc = cmd_run(_args(tmp_path, cfg, max_ticks=1), sleep=sleep, clock=clock, sources=[],
                 sink=ListSink(), llm=FakeLLM(default=REPLY))  # fmt: skip
    assert rc == 0
    assert replies == [(200, {"ok": True, "state": "off", "clients": 0}), (200, {"ok": True, "name": "stop", "clients": 0})]
