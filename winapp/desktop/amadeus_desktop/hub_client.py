"""SSE + HTTP client for the Amadeus Core Hub (127.0.0.1:12394)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

import httpx


def parse_sse_lines(lines: Iterable[str]) -> Iterable[tuple[str, dict[str, Any]]]:
    """Yield `(event_name, parsed_json)` tuples from raw SSE lines."""
    event_name = "message"
    data_buf: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if data_buf:
                payload_text = "\n".join(data_buf)
                try:
                    parsed = json.loads(payload_text)
                    if isinstance(parsed, dict):
                        yield event_name, parsed
                except ValueError:
                    pass
            event_name = "message"
            data_buf.clear()
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip() or "message"
        elif line.startswith("data:"):
            data_buf.append(line[5:].lstrip())
    if data_buf:
        try:
            parsed = json.loads("\n".join(data_buf))
            if isinstance(parsed, dict):
                yield event_name, parsed
        except ValueError:
            pass


class HubClient:
    """Subscribes to `/events` SSE and exposes GET/POST helpers against Core Hub."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:12394",
        *,
        on_state: Callable[[dict[str, Any]], None] | None = None,
        on_action: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.on_state = on_state
        self.on_action = on_action
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected = False

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="amadeus-hub-sse", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def get(self, route: str, *, timeout: float = 3.0) -> tuple[int, dict[str, Any]]:
        url = f"{self.base_url}/{route.lstrip('/')}"
        try:
            r = httpx.get(url, timeout=timeout)
            data = r.json() if r.content else {}
            return r.status_code, data if isinstance(data, dict) else {"data": data}
        except Exception as exc:  # noqa: BLE001
            return 0, {"error": str(exc)}

    def post(self, route: str, body: dict[str, Any] | None = None, *, timeout: float = 3.0) -> tuple[int, dict[str, Any]]:
        url = f"{self.base_url}/{route.lstrip('/')}"
        try:
            r = httpx.post(url, json=body or {}, timeout=timeout)
            data = r.json() if r.content else {}
            return r.status_code, data if isinstance(data, dict) else {"data": data}
        except Exception as exc:  # noqa: BLE001
            return 0, {"error": str(exc)}

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                with httpx.stream("GET", f"{self.base_url}/events", timeout=httpx.Timeout(connect=3.0, read=60.0, write=3.0, pool=3.0)) as resp:
                    if resp.status_code == 200:
                        self.connected = True
                        for ev_name, payload in parse_sse_lines(resp.iter_lines()):
                            if self._stop.is_set():
                                break
                            if ev_name == "state" and self.on_state:
                                self.on_state(payload)
                            elif ev_name == "action" and self.on_action:
                                self.on_action(payload)
            except Exception:  # noqa: BLE001
                pass
            self.connected = False
            if self._stop.wait(2.0):
                break
