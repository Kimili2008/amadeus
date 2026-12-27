"""Files of the matches, all below <data_dir>/competitive:

    <match_id>/match.json   the match; <match_id>/uploads/ the files handed in; <match_id>/hand/ the drawn pages
    papers/<id>.json        problems prepared for a match, with their answers: only ever sent by a closed match
    records/<id>.json       finished attempts whose owner has offered them as a past record
    invites/<code>.json     open invitations
    players.json, arena.json
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

ID = re.compile(r"[0-9a-f]{12}")
CODE = re.compile(r"[a-z2-9]{8}")
PLAYER = re.compile(r"[0-9a-f]{16}")
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"       # none that look alike


def new_id() -> str:
    return secrets.token_hex(6)


def new_code() -> str:
    return "".join(secrets.choice(LETTERS) for _ in range(8))


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.lock = threading.RLock()

    def folder(self, mid: Any) -> Path | None:
        return self.root / mid if isinstance(mid, str) and ID.fullmatch(mid) else None

    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return doc if isinstance(doc, dict) else None

    def _write(self, path: Path, doc: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with self.lock:
            tmp.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, path)

    # --- matches
    def match(self, mid: Any) -> dict[str, Any] | None:
        folder = self.folder(mid)
        return self._read(folder / "match.json") if folder else None

    def save_match(self, doc: dict[str, Any]) -> None:
        self._write(self.root / doc["id"] / "match.json", doc)

    def matches(self) -> list[dict[str, Any]]:
        found = [d for p in self.root.glob("*/match.json") if ID.fullmatch(p.parent.name) and (d := self._read(p))]
        return sorted(found, key=lambda d: d["started"], reverse=True)

    # --- papers, records, invitations: small documents by their name
    def get(self, kind: str, name: Any) -> dict[str, Any] | None:
        ok = CODE if kind == "invites" else ID
        return self._read(self.root / kind / f"{name}.json") if isinstance(name, str) and ok.fullmatch(name) else None

    def put(self, kind: str, doc: dict[str, Any]) -> dict[str, Any]:
        self._write(self.root / kind / f"{doc['id']}.json", doc)
        return doc

    def drop(self, kind: str, name: str) -> None:
        if (CODE if kind == "invites" else ID).fullmatch(name):
            (self.root / kind / f"{name}.json").unlink(missing_ok=True)

    def all(self, kind: str) -> list[dict[str, Any]]:
        return [d for p in sorted((self.root / kind).glob("*.json")) if (d := self._read(p))]

    # --- people and the arena: one file each
    def file(self, name: str) -> dict[str, Any]:
        return self._read(self.root / f"{name}.json") or {}

    def change(self, name: str, fn: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
        with self.lock:
            doc = self.file(name)
            fn(doc)
            self._write(self.root / f"{name}.json", doc)
            return doc
