"""Feature #4, summon HUD, plus the Live2D test motions: hub routes only (demo/trigger only).

Nothing here runs on its own: no timer, no pipeline hook, no LLM. The two routes are
called by the Hammerspoon hotkey (integrations/hammerspoon/amadeus_summon.lua), by
`amadeus trigger summon|motion`, or by curl.

* POST /hud/toggle {state?}: `state` "on"|"off" sets it, no body (or no state) flips it.
  Broadcasts `summon {state}` to the browser (policy action, audited) and answers
  {"ok": true, "state": ..., "clients": N}. N = browsers on /events; Hammerspoon opens
  the page only when N == 0, so it never opens duplicate tabs.
* POST /debug/motion {name}: name in dismiss|lean|perch|stop -> broadcast `motion {name}`.

The hub keeps `hud` in its state; a browser that connects while it is "off" gets
`summon {state: "off", replay: true}` and goes straight to black (no animation).
"""

from __future__ import annotations

import threading
from typing import Any

from core.actions import HUD_STATES, MOTIONS, ActionDispatcher, Dropped, parse_action

WINDOW_DEBUG_OPS = ("grow", "shrink", "reset", "restore", "dismiss")


class HudController:
    def __init__(self, hub: Any, dispatcher: ActionDispatcher) -> None:
        self.hub = hub
        self.dispatcher = dispatcher
        self._lock = threading.Lock()  # two quick hotkey presses must flip twice, not once

    def toggle(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        raw = body.get("state")
        with self._lock:
            if raw is None:
                state = "off" if self.hub.snapshot().get("hud", "on") == "on" else "on"
            else:
                state = raw.strip().lower() if isinstance(raw, str) else raw
                if state not in HUD_STATES:
                    return 400, {"error": "state must be \"on\" or \"off\""}
            action = self.dispatcher.policy("summon", state=state)
        if action is None:  # cannot happen with a valid state; keep the hub reply honest anyway
            return 500, {"error": "summon rejected"}
        return 200, {"ok": True, "state": state, "clients": self.hub.client_count()}

    def debug_motion(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        parsed = parse_action({"type": "motion", "name": body.get("name")}, "policy")
        if isinstance(parsed, Dropped):
            return 400, {"error": f"name must be one of {', '.join(MOTIONS)}"}
        self.dispatcher.dispatch(parsed)
        return 200, {"ok": True, "name": parsed.params["name"], "clients": self.hub.client_count()}

    def debug_window(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """POST /debug/window {op}: grow|shrink|reset -> window_self, restore -> window_restore,
        dismiss -> dismiss_window. Policy actions, audited."""
        op = body.get("op")
        op = op.strip().lower() if isinstance(op, str) else op
        if op not in WINDOW_DEBUG_OPS:
            return 400, {"error": f"op must be one of {', '.join(WINDOW_DEBUG_OPS)}"}
        raw = {"restore": {"type": "window_restore"}, "dismiss": {"type": "dismiss_window"}}.get(
            op, {"type": "window_self", "op": op})
        parsed = parse_action(raw, "policy")
        if isinstance(parsed, Dropped):  # cannot happen with the ops above
            return 500, {"error": parsed.note}
        results = self.dispatcher.dispatch(parsed)
        return 200, {"ok": True, "op": op, "type": parsed.type, "targets": results}

    def register(self, hub: Any) -> None:
        hub.on("debug/window", self.debug_window)
        hub.on("hud/toggle", self.toggle)
        hub.on("debug/motion", self.debug_motion)
