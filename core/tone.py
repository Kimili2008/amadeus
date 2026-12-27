"""The companion's tone: one setting on top of any persona (Settings > Persona > Tone in /ui).

`natural` (default) adds nothing: the persona speaks as written. The others add one line after the persona block.
The value is kept in `<state_dir>/tone.json`. Generic: no persona names, no language.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

DEFAULT = "natural"
TONES = {
    "natural": "",
    "warm": "Tone for every reply: warm and encouraging, patient with mistakes. The facts stay just as exact.",
    "direct": "Tone for every reply: brief and direct. Give the answer first, with no small talk or praise.",
}


class TonePref:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self.value = DEFAULT
        if self.path is not None and self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict) and data.get("tone") in TONES:
                self.value = data["tone"]

    def set(self, value: Any) -> bool:
        """Returns whether it changed. An unknown value raises ValueError."""
        if not isinstance(value, str) or value not in TONES:
            raise ValueError(f"tone must be one of {', '.join(TONES)}")
        with self._lock:
            changed, self.value = value != self.value, value
            if changed and self.path is not None:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = self.path.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"tone": value}), encoding="utf-8")
                    tmp.replace(self.path)
                except OSError:
                    pass
        return changed

    def line(self) -> str:
        return TONES[self.value]


_PREF = TonePref()


def current() -> TonePref:
    return _PREF


def configure(path: str | Path | None) -> TonePref:
    """The process-wide setting, stored at `path` (the core calls this once at start)."""
    global _PREF
    _PREF = TonePref(path)
    return _PREF
