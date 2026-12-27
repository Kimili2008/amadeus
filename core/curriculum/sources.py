"""The user's own study materials: files on disk, and the resource entries they become.

    <curricula>/.sources/<curriculum id>/<source id>-<safe name>.pdf     the file as it was given (or pasted, as .txt)
                                        /<source id>.text                its text in parts (extract.py), JSON
    <curricula>/.sources/_pending/      the same for what is not in a curriculum yet, with <source id>.meta

Folders are 0700, files 0600. A path is only ever built from a checked curriculum id and a source id we made (32 hex digits); no
name the user gave leads anywhere. Everything is first pending (that is where it is read), then `adopt` moves it to a curriculum;
what nobody adopts is deleted after PENDING_S.

In the curriculum, `sources` is a list of {id, name, kind: file | url | text, filename, url, size, added_at, status: ready | error,
error, chars, sha, restricted}, with `added_to` (the topic it was added at) and `removed_from` (topics the user took it out of, so
that a new matching does not bring it back). A resource made from one has origin "user", source_id, locator and its own id.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from core.curriculum import extract
from core.curriculum.enrich import keep_user
from core.curriculum.extract import Part, SourceError, Unreadable
from core.curriculum.schema import ID, line, now, slug
from core.search import domain

MAX_SOURCES = 40                 # in one curriculum
MAX_PENDING = 80
MAX_TEXT = 400_000               # characters that can be pasted
PENDING_S = 12 * 3600.0
BODY_LIMIT = extract.MAX_FILE * 4 // 3 + 64 * 1024      # a file as base64 in JSON
PENDING = "_pending"             # no curriculum id has an underscore
SID = re.compile(r"[0-9a-f]{32}")
CONTENT_TYPES = {".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
                 ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}  # fmt: skip


def _base_name(name: Any) -> str:
    text = "".join(c for c in name if c.isprintable()) if isinstance(name, str) else ""
    return line(re.split(r"[/\\]", text)[-1], 160)


class SourceFiles:
    def __init__(self, root: Path) -> None:
        self.root = Path(root) / ".sources"

    # --- paths ----------------------------------------------------------------------------------------------------------

    def folder(self, cid: Any, make: bool = False) -> Path | None:
        """None for anything that is not a curriculum id, for a symlink, and for a folder that is not there."""
        if not isinstance(cid, str) or not (cid == PENDING or ID.fullmatch(cid)):
            return None
        path = self.root / cid
        if make:
            self.root.parent.mkdir(parents=True, exist_ok=True)
            for p in (self.root, path):
                if not p.is_symlink():
                    p.mkdir(mode=0o700, exist_ok=True)
        if self.root.is_symlink() or path.is_symlink() or not path.is_dir() or path.resolve().parent != self.root.resolve():
            return None
        return path

    def _own(self, cid: Any, sid: Any) -> list[Path]:
        """Every file of one source."""
        folder = self.folder(cid)
        if folder is None or not isinstance(sid, str) or not SID.fullmatch(sid):
            return []
        return [p for p in folder.iterdir() if p.name[:32] == sid and p.name[32:33] in ("-", ".") and p.is_file() and not p.is_symlink()]

    def file(self, cid: Any, sid: Any) -> Path | None:
        """The file as it was given."""
        return next((p for p in self._own(cid, sid) if p.name[32] == "-" and p.suffix in CONTENT_TYPES), None)

    def parts(self, cid: Any, sid: Any) -> list[Part]:
        path = next((p for p in self._own(cid, sid) if p.name[32:] == ".text"), None)
        try:
            out = json.loads(path.read_text(encoding="utf-8")) if path else []
        except (OSError, ValueError):
            return []
        return out if isinstance(out, list) else []

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)

    # --- pending --------------------------------------------------------------------------------------------------------

    def add_file(self, name: Any, data: bytes) -> dict[str, Any]:
        """Raises SourceError when this can be no source. A scanned PDF can: it is kept with status "error"."""
        shown = _base_name(name)
        ext = Path(shown).suffix.lower()
        if ext not in extract.TYPES:
            raise SourceError("Only PDF, Word (.docx), .txt and .md files can be added.")
        if len(data) > extract.MAX_FILE:
            raise SourceError("The file is larger than 20 MB.")
        if not data:
            raise SourceError("The file is empty.")
        return self._keep({"name": line(Path(shown).stem, 160) or "File", "kind": "file", "filename": shown, "size": len(data)},
                          hashlib.sha256(data).hexdigest(), lambda: ("", extract.file_parts(ext, data)), (ext, data))  # fmt: skip

    def add_text(self, title: Any, text: Any) -> dict[str, Any]:
        text = text.strip() if isinstance(text, str) else ""
        if not text:
            raise SourceError("There is no text yet.")
        if len(text) > MAX_TEXT:
            raise SourceError("The text is too long. Save it as a file and add that.")
        name = line(title, 160) or line(text.split("\n")[0].lstrip("# "), 60) or "Note"
        data = text.encode("utf-8", "replace")
        return self._keep({"name": name, "kind": "text", "size": len(data)}, hashlib.sha256(data + b"\0" + name.encode("utf-8", "replace")).hexdigest(),
                          lambda: ("", extract.text_parts(text, True)), (".txt", data))  # fmt: skip

    def add_url(self, url: Any) -> dict[str, Any]:
        url = url.strip() if isinstance(url, str) else ""
        if not url or len(url) > 2000:
            raise SourceError("This is not a web address.")
        if not re.match(r"[a-z][a-z0-9+.-]*:", url, re.IGNORECASE) or re.match(r"[\w.-]+:\d+(?:/|$)", url):
            url = "https://" + url
        return self._keep({"name": line(re.sub(r"^https?://(?:www\.)?", "", url), 90), "kind": "url", "url": url, "size": 0},
                          hashlib.sha256(url.split("#")[0].encode()).hexdigest(), lambda: extract.url_parts(url), None)  # fmt: skip

    def _keep(self, meta: dict[str, Any], sha: str, read: Any, original: tuple[str, bytes] | None) -> dict[str, Any]:
        self.sweep()
        folder = self.folder(PENDING, make=True)
        if folder is None:
            raise SourceError("The file could not be saved.")
        if sum(p.suffix == ".meta" for p in folder.iterdir()) >= MAX_PENDING:
            raise SourceError("Too many files are waiting. Try again later.")
        sid = uuid.uuid4().hex
        meta = {"id": sid, **meta, "added_at": now(), "status": "ready", "error": "", "chars": 0, "sha": sha}
        parts: list[Part] = []
        try:
            name, parts = read()
            meta["name"] = name or meta["name"]
            meta["chars"] = sum(len(p["text"]) for p in parts)
        except Unreadable as exc:
            meta.update(status="error", error=str(exc))
            if exc.restricted:
                meta["restricted"] = True
        try:
            if original is not None:
                self._write(folder / f"{sid}-{slug(Path(meta.get('filename') or meta['name']).stem)}{original[0]}", original[1])
            self._write(folder / f"{sid}.text", json.dumps(parts, ensure_ascii=False).encode("utf-8", "replace"))
            self._write(folder / f"{sid}.meta", json.dumps(meta, ensure_ascii=False).encode("utf-8", "replace"))
        except OSError:
            self.remove(PENDING, sid)
            raise SourceError("The file could not be saved.") from None
        return meta

    def pending(self, sid: Any) -> dict[str, Any] | None:
        path = next((p for p in self._own(PENDING, sid) if p.name[32:] == ".meta"), None)
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path else None
        except (OSError, ValueError):
            return None

    def sweep(self, older_s: float = PENDING_S) -> None:
        """Deletes what was uploaded and never used."""
        folder = self.folder(PENDING)
        for p in folder.iterdir() if folder else ():
            try:
                if p.lstat().st_mtime < time.time() - older_s:
                    p.unlink()
            except OSError:
                pass

    # --- of a curriculum --------------------------------------------------------------------------------------------------

    def adopt(self, cid: str, sid: str) -> None:
        """From pending to a curriculum. Raises OSError."""
        folder = self.folder(cid, make=True)
        if folder is None:
            raise OSError("no folder for the sources")
        for p in self._own(PENDING, sid):
            if p.name[32:] == ".meta":
                p.unlink()
            else:
                os.replace(p, folder / p.name)

    def remove(self, cid: Any, sid: Any) -> bool:
        own = self._own(cid, sid)
        for p in own:
            p.unlink(missing_ok=True)
        return bool(own)

    def clear(self, cid: Any) -> None:
        """Every file of a curriculum."""
        folder = self.folder(cid)
        if folder is not None and cid != PENDING:
            shutil.rmtree(folder, ignore_errors=True)


# --- the entries in the topics ------------------------------------------------------------------------------------------------------

def entry(source: dict[str, Any], locator: str = "", note: str = "") -> dict[str, Any]:
    kind = source["kind"]
    by = domain(source["url"]) if kind == "url" else "Note" if kind == "text" else extract.TYPES.get(Path(source.get("filename") or "").suffix.lower(), "File")
    return {"id": uuid.uuid4().hex[:12], "title": source["name"], "url": source.get("url") or "",
            "kind": {"url": "article", "text": "note"}.get(kind, "file"), "core": False, "author_or_source": by, "note": note,
            "link_status": "restricted" if source.get("restricted") else "ok", "origin": "user", "source_id": source["id"], "locator": locator}  # fmt: skip


def attach(topic: dict[str, Any], new: dict[str, Any]) -> bool:
    """After the user's other entries, before the ones that were searched for. False: this source is there already."""
    rows = topic["resources"]
    if any(r.get("source_id") == new["source_id"] for r in rows):
        return False
    rows.insert(max((i + 1 for i, r in enumerate(rows) if r.get("origin") == "user"), default=0), new)
    rows[:] = keep_user(rows, rows)          # a search that was faster than the matching may have found the same page
    return True
