"""SELECT-ASK: the learning stuck points, one local JSON list (oldest first). Never sent anywhere.

Each record: id, ts, app, window_title, rect, image_path, ocr_text, question, answer, formulas, tags, review_status.
Writes are atomic (temp file + os.replace). A file that is not a JSON list is moved aside, never overwritten.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

FIELDS = ("app", "window_title", "rect", "image_path", "ocr_text", "question", "answer", "formulas", "tags")
STATUSES = ("new", "reviewed")
_EMPTY:dict[str, Any] = {"rect": None, "formulas": [], "tags": []}


class StuckPointStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except ValueError:  # includes UnicodeDecodeError
            data = None
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        os.replace(self.path, self.path.with_name(f"{self.path.name}.corrupt-{uuid.uuid4().hex[:8]}"))
        return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def add(self, ts: datetime, **fields: Any) -> dict[str, Any]:
        unknown = set(fields) - set(FIELDS)
        if unknown:
            raise ValueError(f"unknown fields: {sorted(unknown)}")
        rec: dict[str, Any] = {"id": uuid.uuid4().hex[:12], "ts": ts.isoformat()}
        rec.update({k: fields.get(k, _EMPTY.get(k, "")) for k in FIELDS})
        rec["review_status"] = "new"
        with self._lock:
            self._save([*self._load(), rec])
        return rec

    def list(self, *, limit: int | None = None, status: str | None = None) -> list[dict[str, Any]]:
        """Newest first."""
        with self._lock:
            items = self._load()
        items = [x for x in reversed(items) if status is None or x.get("review_status") == status]
        return items if limit is None else items[: max(0, limit)]

    def get(self, point_id: str) -> dict[str, Any] | None:
        return next((x for x in self.list() if x.get("id") == point_id), None)

    def set_status(self, point_id: str, status: str) -> bool:
        """`new` (waiting for review) or `reviewed`. False when there is no such id."""
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        with self._lock:
            items = self._load()
            rec = next((x for x in items if x.get("id") == point_id), None)
            if rec is None:
                return False
            if rec.get("review_status") != status:
                rec["review_status"] = status
                self._save(items)
            return True

    def delete(self, point_id: str) -> bool:
        """Removes the record (its picture stays in the captures folder). False when there is no such id."""
        with self._lock:
            items = self._load()
            kept = [x for x in items if x.get("id") != point_id]
            if len(kept) == len(items):
                return False
            self._save(kept)
            return True
