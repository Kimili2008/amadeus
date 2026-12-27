"""Deliver validated macOS notifications and reversible window actions with System Events."""

import json
import subprocess
from pathlib import Path
from threading import Lock

from core.actions import DELIVERED, Action


class DesktopActions:
    name = "desktop"

    def __init__(self) -> None:
        self._lock = Lock()
        self._dismissed: list[str] = []

    def send(self, action: Action) -> str:
        with self._lock:
            if action.type == "window_restore" and not self._dismissed:
                return "nothing_to_restore"
            payload = self._dismissed[-1] if action.type == "window_restore" else json.dumps(action.params)
            script = Path(__file__).with_name("desktop_actions.js")
            try:
                result = subprocess.run(
                    ["/usr/bin/osascript", "-l", "JavaScript", str(script), action.type, payload],
                    capture_output=True, text=True, timeout=5, check=True,
                )
            except (OSError, subprocess.SubprocessError):
                return "desktop_unavailable"
            reply = result.stdout.strip()
            if action.type == "dismiss_window" and reply.startswith("{"):
                self._dismissed.append(reply)
            elif reply != "ok":
                return reply or "desktop_unavailable"
            elif action.type == "window_restore":
                self._dismissed.pop()
            return DELIVERED
