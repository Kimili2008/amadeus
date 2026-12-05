"""Client for amadeus-hands (Hammerspoon hs.httpserver on 127.0.0.1:12396).

POST /action with one action JSON -> 200 {"ok": true}; GET /ping -> {"ok": true, "version": 1}.
If Hammerspoon is not running, `send` returns "hands_unavailable" and the core carries on.
Standard library only.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from core.actions import DELIVERED, Action

HANDS_UNAVAILABLE = "hands_unavailable"

# Loopback traffic must never go through an HTTP proxy from the environment.
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class HandsClient:
    name = "hands"

    def __init__(
        self,
        url: str = "http://127.0.0.1:12396",
        *,
        timeout_s: float = 1.0,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.timeout_s = timeout_s
        self._open = opener or _LOCAL_OPENER.open

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            self.url + path, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        try:
            with self._open(req, timeout=self.timeout_s) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            return exc.code, {}

    def send(self, action: Action) -> str:
        """Deliver one action. Never raises."""
        try:
            code, payload = self._request("POST", "/action", action.to_dict())
        except (urllib.error.URLError, OSError, ValueError):
            return HANDS_UNAVAILABLE
        if code == 200 and payload.get("ok"):
            return DELIVERED
        return f"failed: HTTP {code}"

    def ping(self) -> dict[str, Any] | None:
        """{"ok": true, "version": N} if hands is up, else None."""
        try:
            code, payload = self._request("GET", "/ping")
        except (urllib.error.URLError, OSError, ValueError):
            return None
        return payload if code == 200 and payload.get("ok") else None
