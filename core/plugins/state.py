"""The user's plugin choices, kept in `<state_dir>/plugin.json` so that a restart keeps them.

    {"active": "<plugin id>" | null, "grants": {"<plugin id>": ["calls", ...]}, "modules": {"calls": false, ...},
     "receipts": {"<plugin id>": {"sha256": "<of the .zip>", "verified": bool, "files": "<digest of the unpacked files>"}}}

A capability is in use only when the active plugin requests it, the user has granted it to that plugin, and its module is
switched on in the core. `active` is absent until the user chooses once; until then the config decides.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

CAPABILITIES = ("calls", "idle_opener", "fish_tts")
PART_OF = {"calls": "calls", "idle_opener": "calls", "fish_tts": "voice"}      # the switch of an interface (shell.py) for each


class PluginStore:
    def __init__(self, path: str | Path | None = None, *, modules: dict[str, bool] | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self._lock = threading.RLock()
        self._defaults = {c: bool((modules or {}).get(c, False)) for c in CAPABILITIES}
        self.chosen = False
        self.active: str | None = None
        self._grants: dict[str, tuple[str, ...]] = {}
        self._modules: dict[str, bool] = {}
        self._receipts: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8")) if self.path is not None else {}
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        if "active" in raw and (raw["active"] is None or isinstance(raw["active"], str)):
            self.chosen, self.active = True, raw["active"]
        grants = raw.get("grants") if isinstance(raw.get("grants"), dict) else {}
        self._grants = {str(k): tuple(c for c in CAPABILITIES if c in v) for k, v in grants.items() if isinstance(v, list)}
        modules = raw.get("modules") if isinstance(raw.get("modules"), dict) else {}
        self._modules = {c: modules[c] for c in CAPABILITIES if isinstance(modules.get(c), bool)}
        receipts = raw.get("receipts") if isinstance(raw.get("receipts"), dict) else {}
        self._receipts = {str(k): {"sha256": v["sha256"], "verified": v.get("verified") is True, "files": v["files"]}
                          for k, v in receipts.items()
                          if isinstance(v, dict) and isinstance(v.get("sha256"), str) and isinstance(v.get("files"), str)}  # fmt: skip

    def _save(self) -> None:
        """Raises OSError: the caller then says that the choice was not kept."""
        if self.path is None:
            return
        data: dict[str, Any] = {"grants": {k: list(v) for k, v in self._grants.items() if v}, "modules": self._modules}
        if self._receipts:
            data["receipts"] = self._receipts
        if self.chosen:
            data["active"] = self.active
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def set_active(self, plugin_id: str | None) -> None:
        with self._lock:
            if self.chosen and self.active == plugin_id:
                return
            self.chosen, self.active = True, plugin_id
            self._save()

    def grants(self, plugin_id: str) -> tuple[str, ...]:
        with self._lock:
            return self._grants.get(plugin_id, ())

    def set_grants(self, plugin_id: str, capabilities: list[str]) -> None:
        with self._lock:
            self._grants[plugin_id] = tuple(c for c in CAPABILITIES if c in capabilities)
            self._save()

    def modules(self) -> dict[str, bool]:
        with self._lock:
            return {**self._defaults, **self._modules}

    def set_modules(self, changes: dict[str, bool]) -> None:
        with self._lock:
            self._modules.update({c: v for c, v in changes.items() if c in CAPABILITIES})
            self._save()

    def receipt(self, plugin_id: str) -> dict[str, Any] | None:
        """What was installed under this id. None = put there by hand, or before receipts were kept."""
        with self._lock:
            r = self._receipts.get(plugin_id)
            return dict(r) if r is not None else None

    def set_receipt(self, plugin_id: str, *, sha256: str, verified: bool, files: str) -> None:
        """`verified` = the .zip matched a hash that the user or the catalog gave."""
        with self._lock:
            self._receipts[plugin_id] = {"sha256": sha256, "verified": verified, "files": files}
            self._save()

    def forget(self, plugin_id: str) -> None:
        """Uninstalled: a package that comes later under the same id starts without grants."""
        with self._lock:
            self._receipts.pop(plugin_id, None)
            self._grants.pop(plugin_id, None)
            if self.active == plugin_id:
                self.active = None
            self._save()
