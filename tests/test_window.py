"""window_self / dismiss_window / window_restore: clamps, whitelist, llm permissions, hub route, CLI."""

from __future__ import annotations

import pytest

from core.actions import Action, ActionAudit, ActionDispatcher, Dropped, parse_action, parse_actions
from core.cli import build_parser, main
from core.hub import Hub
from core.hud import HudController

from tests.test_hub import request


@pytest.fixture
def rig(tmp_path, clock):
    hub = Hub(0, heartbeat_s=0.2).start()
    audit = ActionAudit(tmp_path / "actions.jsonl")
    HudController(hub, ActionDispatcher([hub], audit, clock)).register(hub)
    yield hub, audit
    hub.stop()


def test_window_self_defaults_and_clamps():
    assert parse_action({"type": "window_self", "op": "grow"}, "llm") == Action(
        "window_self", {"op": "grow", "scale": 1.25, "anchor": "center"}, "llm")
    assert parse_action({"type": "window_self", "op": "shrink"}, "policy").params["scale"] == 0.8
    a = parse_action({"type": "window_self", "op": "grow", "scale": 9, "anchor": "Left"}, "policy")
    assert a.params == {"op": "grow", "scale": 2.0, "anchor": "left"} and "scale clamped" in a.note
    a = parse_action({"type": "window_self", "op": "set", "w": 0.1, "h": 2}, "policy")
    assert a.params == {"op": "set", "w": 0.3, "h": 1.0, "anchor": "center"}
    assert parse_action({"type": "window_self", "op": "reset", "scale": 1}, "policy").params == {"op": "reset"}
    assert parse_action({"type": "window_self", "op": "grow"}, "policy").consumers == ("hands", "browser")


@pytest.mark.parametrize("raw", [
    {"type": "window_self"}, {"type": "window_self", "op": "explode"},
    {"type": "window_self", "op": "set"}, {"type": "window_self", "op": "grow", "scale": "big"},
    {"type": "window_self", "op": "grow", "anchor": "top"},
])  # fmt: skip
def test_window_self_bad_params_dropped(raw):
    assert isinstance(parse_action(raw, "policy"), Dropped)


def test_llm_permissions():
    assert parse_action({"type": "dismiss_window"}, "llm").consumers == ("hands", "browser")
    d = parse_action({"type": "window_restore"}, "llm")
    assert isinstance(d, Dropped) and "not allowed from llm" in d.note
    assert parse_action({"type": "window_restore"}, "policy").consumers == ("hands",)
    accepted, dropped = parse_actions(
        [{"type": "window_self", "op": "shrink"}, {"type": "dismiss_window"}, {"type": "window_restore"}], "llm")
    assert [a.type for a in accepted] == ["window_self", "dismiss_window"] and len(dropped) == 1


def test_debug_window_route(rig):
    hub, audit = rig
    for op, kind in (("grow", "window_self"), ("restore", "window_restore"), ("dismiss", "dismiss_window")):
        code, body, _ = request(hub, "POST", "/debug/window", {"op": op})
        assert code == 200 and body["type"] == kind
    code, _, _ = request(hub, "POST", "/debug/window", {"op": "nope"})
    assert code == 400
    assert [e["type"] for e in audit.read()] == ["window_self", "window_restore", "dismiss_window"]


def test_trigger_cli(rig, capsys):
    hub, audit = rig
    assert main(["trigger", "--hub-url", hub.url, "window", "shrink"]) == 0
    assert main(["trigger", "--hub-url", hub.url, "dismiss"]) == 0
    assert [e["type"] for e in audit.read()] == ["window_self", "dismiss_window"]
    with pytest.raises(SystemExit):
        build_parser().parse_args(["trigger", "window", "explode"])
