"""The HTTP API of the user's own study materials (sources.py); a part of CurriculumService. Each material is first uploaded and
read, then attached by its id; what is never attached is deleted.

    POST   /api/curriculum/uploads                         {"kind": "file", "name", "data": base64} | {"kind": "url", "url"} |
                                                           {"kind": "text", "title"?, "text"}  -> {"source"}; its `error` says why
                                                           it was kept without readable text
    DELETE /api/curriculum/uploads/<source_id>
    POST   /api/curriculum/<id>/sources                    {"uploads": [source_id]}
    POST   /api/curriculum/<id>/sources/match              202 at once: finds the topics for the sources; only ever adds entries
    GET    /api/curriculum/<id>/sources/<source_id>/file   the file itself
    DELETE /api/curriculum/<id>/sources/<source_id>        with the entries it has in the topics
    POST   /api/curriculum/<id>/topics/<topic_id>/resources          {"upload": source_id}
    POST   /api/curriculum/<id>/topics/<topic_id>/resources/<res>    {"core": bool}  only for what the user added
    DELETE /api/curriculum/<id>/topics/<topic_id>/resources/<res>    likewise; a source added at this topic goes with its last entry

While the materials are matched, and after it, the curriculum has `matching`: {"status": "running" | "done" | "error", "added"}.
It is kept in memory only. SSE `curriculum_topic` {"id", "matching"} says that it has changed.
"""

from __future__ import annotations

import base64
import binascii
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.curriculum.extract import SourceError
from core.curriculum.match import match
from core.curriculum.schema import CurriculumError
from core.curriculum.sources import CONTENT_TYPES, MAX_SOURCES, PENDING, SourceFiles, attach, entry
from core.curriculum.store import CurriculumStore
from core.llm.base import LLMError

Reply = tuple[int, dict[str, Any]]
NOT_FOUND: Reply = (404, {"ok": False, "error": "not found"})


def _bad(error: str, code: int = 400) -> Reply:
    return code, {"ok": False, "error": error}


def shown(source: dict[str, Any]) -> dict[str, Any]:
    """A source as the page gets it."""
    return {k: v for k, v in source.items() if k not in ("sha", "added_to", "removed_from", "restricted")}


def _topic(doc: dict[str, Any], tid: Any) -> dict[str, Any] | None:
    return next((t for t in doc["topics"] if t["id"] == tid), None)


class SourceRoutes:
    store: CurriculumStore
    files: SourceFiles
    publish: Callable[[str, dict[str, Any]], Any] | None
    log: Callable[[str], Any]
    _lock: threading.Lock
    _matching: dict[str, dict[str, Any]]                      # curriculum id -> `matching`
    _change: Callable[..., Reply]
    _clients_of: Callable[[dict[str, Any]], list[Any]]

    def handle_sources(self, method: str, parts: list[str], body: dict[str, Any]) -> Reply:
        match method, parts:
            case "POST", ["uploads"]:
                return self.upload(body)
            case "DELETE", ["uploads", sid]:
                return (200, {"ok": True}) if self.files.remove(PENDING, sid) else NOT_FOUND
            case "POST", [cid, "sources"]:
                return self.add_sources(cid, body.get("uploads"))
            case "POST", [cid, "sources", "match"]:
                return self.match_sources(cid)
            case "DELETE", [cid, "sources", sid]:
                return self.delete_source(cid, sid)
            case "POST", [cid, "topics", tid, "resources"]:
                return self.add_sources(cid, [body.get("upload")], tid)
            case "POST", [cid, "topics", tid, "resources", rid]:
                return self.set_core(cid, tid, rid, body)
            case "DELETE", [cid, "topics", tid, "resources", rid]:
                return self.delete_resource(cid, tid, rid)
        return NOT_FOUND

    def source_file(self, parts: list[str]) -> tuple[Path, str, str | None] | None:
        """For Hub.on_files. A Word file is downloaded, the others open in the browser."""
        match parts:
            case [cid, "sources", sid, "file"]:
                doc = self.store.get(cid)
                source = next((s for s in doc.get("sources") or [] if s["id"] == sid), None) if doc else None
                path = self.files.file(cid, sid) if source else None
                if source is not None and path is not None:
                    return path, CONTENT_TYPES[path.suffix], source.get("filename") if path.suffix == ".docx" else None
        return None

    # --- adding -----------------------------------------------------------------------------------------------------------

    def upload(self, body: dict[str, Any]) -> Reply:
        try:
            match body.get("kind"):
                case "file":
                    data = body.get("data")
                    source = self.files.add_file(body.get("name"), base64.b64decode(data, validate=True) if isinstance(data, str) else b"")
                case "url":
                    source = self.files.add_url(body.get("url"))
                case "text":
                    source = self.files.add_text(body.get("title"), body.get("text"))
                case _:
                    return _bad("kind must be file, url or text")
        except binascii.Error:
            return _bad("data must be base64")
        except SourceError as exc:
            return _bad(str(exc))
        return 200, {"ok": True, "source": shown(source)}

    def add_sources(self, cid: str, uploads: Any, tid: str | None = None) -> Reply:
        """Uploads become sources of the curriculum and, with `tid`, resources of that topic. The same material twice is one."""
        given = [self.files.pending(u) for u in uploads] if isinstance(uploads, list) and len(uploads) <= MAX_SOURCES else []
        metas = [m for m in given if m]
        if not metas:
            return _bad("There is nothing to add. Upload it again.")
        full, there = False, False

        def change(doc: dict[str, Any]) -> bool:
            nonlocal full, there
            topic = _topic(doc, tid)
            there = tid is None or topic is not None
            if not there:
                return False
            sources = doc.setdefault("sources", [])
            for meta in metas:
                source = next((s for s in sources if s.get("sha") == meta["sha"]), None)
                if source is None:
                    if len(sources) >= MAX_SOURCES:
                        full = True
                        continue
                    self.files.adopt(cid, meta["id"])
                    source = {**meta, "added_to": tid} if tid else meta
                    sources.append(source)
                if topic is not None:
                    source["removed_from"] = [i for i in source.get("removed_from") or [] if i != tid]
                    attach(topic, entry(source))
            return True

        doc = self.store.update(cid, change)
        if doc is None or not there:
            return NOT_FOUND
        for meta in metas:
            self.files.remove(PENDING, meta["id"])         # what was there already, or had no place
        if full:
            return _bad(f"A curriculum can have {MAX_SOURCES} sources.", 409)
        return 200, {"ok": True, "sources": [shown(s) for s in doc["sources"]]}

    # --- changing ---------------------------------------------------------------------------------------------------------

    def delete_source(self, cid: str, sid: str) -> Reply:
        found = False

        def change(doc: dict[str, Any]) -> bool:
            nonlocal found
            own = doc.get("sources") or []
            left = [s for s in own if s["id"] != sid]
            found = len(left) < len(own)
            if found:
                doc["sources"] = left
                for t in doc["topics"]:
                    t["resources"] = [r for r in t["resources"] if not (r.get("origin") == "user" and r.get("source_id") == sid)]
            return found

        if self.store.update(cid, change) is None or not found:
            return NOT_FOUND
        self.files.remove(cid, sid)
        return 200, {"ok": True, "id": sid}

    def _own(self, cid: str, tid: str, rid: str, change: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Any]) -> Reply:
        """change(doc, topic, resource) for a resource that the user added. The others cannot be changed."""
        found = False

        def one(doc: dict[str, Any]) -> bool:
            nonlocal found
            topic = _topic(doc, tid)
            own = next((r for r in topic["resources"] if r.get("origin") == "user" and r.get("id") == rid), None) if topic else None
            if topic is None or own is None:
                return False
            change(doc, topic, own)
            found = True
            return True

        self.store.update(cid, one)
        return self._change(cid, tid, lambda _t: False) if found else NOT_FOUND

    def set_core(self, cid: str, tid: str, rid: str, body: dict[str, Any]) -> Reply:
        core = body.get("core")
        if not isinstance(core, bool):
            return _bad("core must be true or false")
        return self._own(cid, tid, rid, lambda _d, _t, own: own.update(core=core))

    def delete_resource(self, cid: str, tid: str, rid: str) -> Reply:
        gone: list[str] = []

        def change(doc: dict[str, Any], topic: dict[str, Any], own: dict[str, Any]) -> None:
            topic["resources"].remove(own)
            source = next((s for s in doc.get("sources") or [] if s["id"] == own.get("source_id")), None)
            if source is None:
                return
            if source.get("added_to") == tid and not any(r.get("source_id") == source["id"] for t in doc["topics"] for r in t["resources"]):
                doc["sources"].remove(source)
                gone.append(source["id"])
            else:
                source["removed_from"] = sorted({*(source.get("removed_from") or []), tid})

        out = self._own(cid, tid, rid, change)
        for sid in gone:
            self.files.remove(cid, sid)
        return out

    # --- matching ---------------------------------------------------------------------------------------------------------

    def match_sources(self, cid: str) -> Reply:
        doc = self.store.get(cid)
        if doc is None:
            return NOT_FOUND
        if not any(s["status"] == "ready" for s in doc.get("sources") or []):
            return _bad("There is no source with readable text yet.", 409)
        with self._lock:
            if self._matching.get(cid, {}).get("status") == "running":
                return 202, {"ok": True}
            self._matching[cid] = {"status": "running", "added": 0}
        threading.Thread(target=self._match, args=(cid,), daemon=True, name="curriculum-match").start()
        return 202, {"ok": True}

    def _match(self, cid: str) -> None:
        state: dict[str, Any] = {"status": "error", "added": 0}
        try:
            if doc := self.store.get(cid):
                ready = [s for s in doc.get("sources") or [] if s["status"] == "ready"]
                sources = [(s, parts) for s in ready if (parts := self.files.parts(cid, s["id"]))]
                if not sources:
                    raise CurriculumError("the texts of the sources are gone")
                found, complete = match(doc, sources, self._clients_of(doc))
                state = {"status": "done" if complete else "error", "added": self._add_matches(cid, found)}
                self.log(f"curriculum: {cid}: {len(sources)} sources, {len(found)} matches, {state['added']} new")
        except (LLMError, CurriculumError) as exc:
            self.log(f"curriculum: {cid}: not matched ({exc if isinstance(exc, CurriculumError) else type(exc).__name__})")
        except Exception as exc:  # noqa: BLE001 - the state must not stay "running"
            self.log(f"curriculum: {cid}: not matched ({type(exc).__name__})")
        with self._lock:
            if cid not in self._matching:        # the list was deleted meanwhile
                return
            self._matching[cid] = state
        if self.publish is not None:
            self.publish("curriculum_topic", {"id": cid, "matching": state})

    def _add_matches(self, cid: str, found: list[dict[str, Any]]) -> int:
        """Only adds: an entry that is there keeps its place, star and locator, and one that the user removed stays away."""
        added = 0

        def change(doc: dict[str, Any]) -> bool:
            nonlocal added
            sources, topics = {s["id"]: s for s in doc.get("sources") or []}, {t["id"]: t for t in doc["topics"]}
            for m in found:
                source, topic = sources.get(m["source_id"]), topics.get(m["topic_id"])
                if source is not None and topic is not None and topic["id"] not in (source.get("removed_from") or []):
                    added += attach(topic, entry(source, m["locator"], m["note"]))
            return added > 0

        self.store.update(cid, change)
        return added
