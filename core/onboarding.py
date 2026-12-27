"""First-run checklist and replay state in the configured state directory."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from core.curriculum.starter import GUIDE_VERSION, ensure_guide, upgrade_guide
from core.curriculum.store import CurriculumStore

STEPS = ("curriculum", "study", "practice", "plugins")
# what only a user's own action leaves behind; settings that the app sends at each start (language) do not count
USED_DATA = ("curricula/*.json", "board/*.json", "competitive/*/match.json", "dialogue/window.json")
USED_STATE = ("study_sessions.json", "study_room.json", "review_cards.json", "stuck_points.json", "task_records.json",
              "teaching_model.json", "voice.json", "tone.json", "plugin.json")  # fmt: skip
Reply = tuple[int, dict[str, Any]]


def used_before(data_dir: Path, state_dir: Path, more: Iterable[Path] = ()) -> bool:
    return (any(next(data_dir.glob(p), None) is not None for p in USED_DATA)
            or any((state_dir / n).exists() for n in USED_STATE) or any(p.exists() for p in more))  # fmt: skip


class Onboarding:
    def __init__(self, state_dir: str | Path, *, store: CurriculumStore, used: bool, log: Callable[[str], Any] = print) -> None:
        self.path, self.log, self._lock = Path(state_dir) / "onboarding.json", log, threading.Lock()
        self.store = store
        kept = self.path.exists()
        new = not used and not kept
        self._s: dict[str, Any] = {"card": False, "list": new, "folded": None, "done": []}
        if kept:
            self._load()
        elif new:
            self._s["guide_pending"] = True
        if used and not self._s.get("guide_pending"):
            for doc in store.all():
                if doc.get("starter_guide") is True and doc.get("guide_version", 0) < GUIDE_VERSION:
                    store.update(doc["id"], upgrade_guide)
        self._finish_seed()

    @classmethod
    def from_config(cls, cfg: Any) -> Onboarding:
        state = cfg.resolve(cfg.paths.state_dir)
        more = [cfg.resolve(cfg.select_ask.stuck_points_path)]
        data = cfg.resolve(cfg.paths.data_dir)
        return cls(state, store=CurriculumStore(data / "curricula"), used=used_before(data, state, more))

    def _load(self) -> None:   # a file that cannot be read shows nothing: this is not a first run
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._s = {"card": False, "guide": raw.get("guide"), "list": raw.get("list") is True,
                       "folded": raw["folded"] if isinstance(raw.get("folded"), bool) else None,
                       "done": [s for s in STEPS if s in raw.get("done", [])]}  # fmt: skip
            if raw.get("guide_pending") is True:
                self._s["guide_pending"] = True
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            self.log(f"onboarding: {self.path.name} not read ({type(exc).__name__})")

    def _save(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(self.path)
        self._s = state

    def _finish_seed(self) -> None:
        if not self._s.get("guide_pending"):
            return
        try:
            # Persist first-run eligibility before creating anything that counts as prior use.
            if not self.path.exists():
                self._save(self._s)
            ready = {**self._s, "guide": ensure_guide(self.store)}
            ready.pop("guide_pending")
            self._save(ready)
        except OSError as exc:
            self.log(f"onboarding: guide deferred ({type(exc).__name__})")

    def _view(self) -> dict[str, Any]:
        return {"ok": True, **self._s, "done": list(self._s["done"]), "steps": list(STEPS)}

    def get(self) -> dict[str, Any]:
        """GET /settings/onboarding -> {"card", "list": shown or not, "folded": true | false | null (not chosen), "done", "steps"}."""
        with self._lock:
            self._finish_seed()
            return self._view()

    def set(self, body: dict[str, Any]) -> Reply:
        """POST /settings/onboarding, one of {"close": "card" | "list"}, {"done": a step}, {"folded": bool}, {"replay": true}."""
        with self._lock:
            try:
                new = self._next(body)
            except OSError as exc:
                return 500, {"ok": False, "error": f"guide not saved ({type(exc).__name__})"}
            if new is None:
                return 400, {"ok": False, "error": 'one of {"close": "card" | "list"}, {"done": step}, {"folded": bool}, {"replay": true}'}
            if new != self._s:
                try:
                    self._save(new)
                except OSError as exc:
                    return 500, {"ok": False, "error": f"not saved ({type(exc).__name__})"}
            return 200, self._view()

    def _next(self, body: dict[str, Any]) -> dict[str, Any] | None:
        s = {**self._s, "done": list(self._s["done"])}
        if len(body) != 1:
            return None
        key, value = next(iter(body.items()))
        if key == "replay" and value is True:
            return {"guide": ensure_guide(self.store), "card": False, "list": True, "folded": None, "done": []}
        if key == "close" and value in ("card", "list"):
            s[value] = False
        elif key == "folded" and isinstance(value, bool):
            s["folded"] = value
        elif key == "done" and value in STEPS:
            if s["list"] and value not in s["done"]:   # without a list there is nothing to check off
                s["done"] = [x for x in STEPS if x == value or x in s["done"]]
                if len(s["done"]) == len(STEPS):
                    s["card"] = s["list"] = False
        else:
            return None
        return s

    def register(self, hub: Any) -> Onboarding:
        hub.on_get("settings/onboarding", self.get)
        hub.on("settings/onboarding", self.set)
        return self
