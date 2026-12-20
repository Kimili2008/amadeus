"""HTTP client for the local Win11 study/sleep lock daemon (127.0.0.1:12397)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from amadeus_desktop.config import resolve_winlock_data_dir


class LockDaemonClient:
    """Talks to `winlock/daemon.py` on loopback with shared token authentication."""

    def __init__(self, root: Path, base_url: str = "http://127.0.0.1:12397") -> None:
        self.root = root
        self.base_url = base_url.rstrip("/")
        self.token_path = resolve_winlock_data_dir(root) / "token"

    def _headers(self) -> dict[str, str]:
        try:
            tok = self.token_path.read_text(encoding="utf-8").strip()
            if tok:
                return {"X-Amadeus-Token": tok}
        except OSError:
            pass
        return {}

    def status(self) -> dict[str, Any] | None:
        try:
            r = httpx.get(f"{self.base_url}/status", timeout=1.5)
            if r.status_code == 200:
                data = r.json()
                return data if isinstance(data, dict) else None
        except Exception:  # noqa: BLE001
            pass
        return None

    def start_lock(self, *, kind: str = "study", duration_min: int = 120, extra_categories: list[str] | None = None) -> tuple[bool, dict[str, Any]]:
        body: dict[str, Any] = {"kind": kind, "duration_min": duration_min}
        if extra_categories:
            body["extra_categories"] = extra_categories
        try:
            r = httpx.post(f"{self.base_url}/lock/start", json=body, headers=self._headers(), timeout=5.0)
            data = r.json() if r.content else {}
            return r.status_code == 200 and bool(data.get("ok")), data if isinstance(data, dict) else {}
        except Exception as exc:  # noqa: BLE001
            return False, {"error": "unreachable", "detail": str(exc)}

    def set_sleep_rule(self, enabled: bool) -> tuple[bool, dict[str, Any]]:
        try:
            r = httpx.post(f"{self.base_url}/sleep_rule", json={"enabled": bool(enabled)}, headers=self._headers(), timeout=3.0)
            data = r.json() if r.content else {}
            return r.status_code == 200 and bool(data.get("ok")), data if isinstance(data, dict) else {}
        except Exception as exc:  # noqa: BLE001
            return False, {"error": "unreachable", "detail": str(exc)}
