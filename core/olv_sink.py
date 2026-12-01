"""Output sink that makes the character speak through a running Open-LLM-VTuber.

It talks to the Amadeus bridge (integrations/olv/amadeus_bridge.py), which must be
loaded into OLV by starting it with integrations/olv/run_server_amadeus.py. The
message is sent as-is, emotion tag included; OLV maps the tag to a Live2D
expression with the model's emotionMap and voices the rest with its TTS.
Standard library only (urllib), so the core keeps no extra dependency.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core.debounce import EventBatch


class SinkError(RuntimeError):
    """The utterance could not be delivered; the pipeline logs it and stays silent."""


class SinkBusy(SinkError):
    """OLV is in the middle of a conversation turn."""


Opener = Callable[..., Any]


@dataclass
class OLVStatus:
    reachable: bool
    clients: int = 0
    busy: bool = False
    error: str | None = None


class OLVSink:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:12393",
        *,
        timeout_s: float = 30.0,
        busy_wait_s: float = 20.0,
        opener: Opener | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.busy_wait_s = busy_wait_s
        self._open = opener or urllib.request.urlopen

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            self.base_url + path, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        try:
            with self._open(req, timeout=self.timeout_s) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8") or "{}")
            except ValueError:
                payload = {}
            return exc.code, payload

    def status(self) -> OLVStatus:
        try:
            code, payload = self._request("GET", "/amadeus/status")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return OLVStatus(False, error=f"{type(exc).__name__}: {exc}")
        if code == 404:
            return OLVStatus(False, error="bridge not loaded: start OLV with integrations/olv/run_server_amadeus.py")
        if code != 200:
            return OLVStatus(False, error=f"HTTP {code}")
        return OLVStatus(True, int(payload.get("clients", 0)), bool(payload.get("busy", False)))

    def emit(self, message: str, *, batch: EventBatch) -> None:
        try:
            code, payload = self._request("POST", "/amadeus/speak", {"text": message, "wait_s": self.busy_wait_s})
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise SinkError(f"OLV unreachable at {self.base_url}: {type(exc).__name__}") from exc
        if code == 200 and payload.get("ok"):
            return
        if code == 409:
            raise SinkBusy("OLV busy (conversation in progress)")
        if code == 503:
            raise SinkError("no browser connected to OLV (open the web UI)")
        if code == 404:
            raise SinkError("bridge not loaded: start OLV with integrations/olv/run_server_amadeus.py")
        raise SinkError(f"OLV speak failed: HTTP {code} {payload.get('error', '')}".strip())
