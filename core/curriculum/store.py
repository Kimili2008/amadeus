"""`<data_dir>/curricula/<id>.json`: atomic writes, and no id can lead outside the folder."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.curriculum.schema import ID, now


class CurriculumStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.RLock()

    def _path(self, cid: Any) -> Path | None:
        """None for anything that is not a plain id, and for a symlink."""
        if not isinstance(cid, str) or not ID.fullmatch(cid):
            return None
        path = self.root / f"{cid}.json"
        return None if path.is_symlink() else path

    def _write(self, path: Path, doc: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def add(self, doc: dict[str, Any]) -> dict[str, Any]:
        """Save a new curriculum; a taken id gets a number, so an older list on the subject is never overwritten."""
        with self._lock:
            base, n = doc["id"], 2
            while (path := self.root / f"{doc['id']}.json").exists() or path.is_symlink():
                doc["id"], n = f"{base}-{n}", n + 1
            self._write(path, doc)
        return doc

    def get(self, cid: Any) -> dict[str, Any] | None:
        path = self._path(cid)
        if path is None:
            return None
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return doc if isinstance(doc, dict) and doc.get("id") == cid and isinstance(doc.get("topics"), list) else None

    def update(self, cid: Any, change: Callable[[dict[str, Any]], Any]) -> dict[str, Any] | None:
        """Load, change, save, as one step. None when it is not there (any more); `change` returning False saves nothing."""
        with self._lock:
            doc = self.get(cid)
            path = self._path(cid)
            if doc is None or path is None:
                return None
            if change(doc) is not False:
                doc["updated_at"] = now()
                self._write(path, doc)
            return doc

    def delete(self, cid: Any) -> bool:
        with self._lock:
            path = self._path(cid)
            if path is None or not path.is_file():
                return False
            path.unlink()
            return True

    def all(self) -> list[dict[str, Any]]:
        """Starter guide first, then newest change; a broken file is left out."""
        found = [self.get(p.stem) for p in self.root.glob("*.json")] if self.root.is_dir() else []
        return sorted((d for d in found if d), key=lambda d: (d.get("starter_guide") is True, str(d.get("updated_at"))), reverse=True)
