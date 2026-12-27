"""Board sessions on disk: <data_dir>/board/<id>.json, and the pictures the tutor was shown in <data_dir>/board/<id>/<n>.jpg.
The page owns the content of a session; the core checks its shape and size and never runs any of it."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MAX_DOC = 8 * 1024 * 1024
MAX_ITEMS, MAX_STEPS, MAX_PICTURES = 20000, 2000, 200
ID = re.compile(r"[0-9a-f]{12}")
MAX_PAGES = 60
KEYS = ("items", "now", "steps", "briefs", "hinted", "seq", "pages", "page")     # what the page may change


def _check_pages(change: dict[str, Any]) -> None:
    """`pages`: the item ids on each page of the board, `page`: the one on show (`now` is its list). A board from before has neither."""
    pages, page = change.get("pages"), change.get("page")
    if "pages" in change:
        if not isinstance(pages, list) or not 0 < len(pages) <= MAX_PAGES or not all(isinstance(p, list) and all(isinstance(i, str) for i in p) for p in pages) or sum(map(len, pages)) > MAX_ITEMS:
            raise ValueError("pages")
    if "page" in change and (not isinstance(page, int) or isinstance(page, bool) or not 0 <= page < (len(pages) if isinstance(pages, list) else 1)):
        raise ValueError("page")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class BoardStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()

    def _path(self, sid: Any) -> Path | None:
        return self.root / f"{sid}.json" if isinstance(sid, str) and ID.fullmatch(sid) else None

    def load(self, sid: Any) -> dict[str, Any] | None:
        path = self._path(sid)
        try:
            doc = json.loads(path.read_text(encoding="utf-8")) if path else None
        except (OSError, ValueError):
            return None
        return doc if isinstance(doc, dict) and doc.get("id") == sid else None

    def find(self, key: str) -> dict[str, Any] | None:
        """The latest session of the same problem or task."""
        try:
            files = sorted(self.root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return None
        for path in files:
            doc = self.load(path.stem)
            if doc is not None and doc.get("key") == key:
                return doc
        return None

    def create(self, key: str, statement: str, title: str) -> dict[str, Any]:
        doc = {"id": uuid.uuid4().hex[:12], "key": key, "title": title, "statement": statement, "created": _now(), "updated": _now(),
               "items": {}, "now": [], "steps": [], "briefs": {}, "hinted": [], "seq": 0}  # fmt: skip
        self._write(doc)
        return doc

    def save(self, sid: Any, change: dict[str, Any]) -> dict[str, Any] | None:
        """The page's state of the session. ValueError when it has not the right shape."""
        for k, kind, most in (("items", dict, MAX_ITEMS), ("now", list, MAX_ITEMS), ("steps", list, MAX_STEPS), ("briefs", dict, MAX_STEPS),
                              ("hinted", list, MAX_ITEMS)):  # fmt: skip
            if k in change and (not isinstance(change[k], kind) or len(change[k]) > most):
                raise ValueError(k)
        _check_pages(change)
        with self._lock:
            doc = self.load(sid)
            if doc is None:
                return None
            doc.update({k: change[k] for k in KEYS if k in change})
            if isinstance(change.get("statement"), str):
                doc["statement"] = change["statement"].strip()[:20000]
            doc["updated"] = _now()
            self._write(doc)
            return doc

    def _write(self, doc: dict[str, Any]) -> None:
        text = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
        if len(text) > MAX_DOC:
            raise ValueError("size")
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{doc['id']}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def picture(self, sid: str, data: bytes) -> None:
        """What the tutor saw, in order; the oldest go first when there are too many."""
        if self._path(sid) is None:
            return
        folder = self.root / sid
        folder.mkdir(parents=True, exist_ok=True)
        have = sorted(folder.glob("*.jpg"))
        n = int(have[-1].stem) + 1 if have else 1
        (folder / f"{n:06d}.jpg").write_bytes(data)
        for old in have[: max(0, len(have) + 1 - MAX_PICTURES)]:
            old.unlink(missing_ok=True)
