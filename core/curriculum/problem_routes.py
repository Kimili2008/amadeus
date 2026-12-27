"""The HTTP API of the real problems (problems.py), their pages and crops (assets.py) and the Answer library; a part of
CurriculumService.

    POST   /api/curriculum/<id>/topics/<topic_id>/problems/search      202 at once: searches for problems in the background
    POST   /api/curriculum/<id>/topics/<topic_id>/problems             {"url" | "source_id", "page"?, "problem_no"?, "title"?}
    DELETE /api/curriculum/<id>/topics/<topic_id>/problems/<problem>   its answer stays in the library
    DELETE /api/curriculum/<id>/topics/<topic_id>/problems/<problem>/crop
    POST   /api/curriculum/<id>/topics/<topic_id>/problems/<problem>/view      finds where it stands in its PDF, once ->
                                                    {"shown": crop | page | text, "regions", "official": is there an official solution}
    GET    /api/curriculum/<id>/topics/<topic_id>/problems/<problem>/<image | solution>/<n>     piece n of either, as a PNG
    POST   /api/curriculum/<id>/topics/<topic_id>/problems/<problem>/text      {"statement_md"}; the first time a model reads the picture
    POST   /api/curriculum/<id>/topics/<topic_id>/problems/<problem>/answer    {"answer": the user's own} | {"official": {url, source_id,
                                                    page, regions}} | {"answer": one found online, else one a model wrote, both now and only now}
                                                    While that takes, the problem has `answer_phase`: searching | writing
    POST   /api/curriculum/<id>/pdf                 {"url" | "source_id", "page"?} -> {"key", "pages"}; the PDF is then on this Mac
    GET    /api/curriculum/<id>/pdf/<key>/file      the PDF itself
    GET    /api/curriculum/<id>/pdf/<key>/<page>/<1 | 2>     one page as a PNG, normal or enlarged
    GET    /api/curriculum/<id>/assets/<name>.png
    POST   /api/curriculum/crops                    {"curriculum_id", "for": "problem" | "answer", "data": base64 PNG, "topic_id"?,
                                                     "problem_id"?, "url"? | "source_id"?, "page"?, "title"?}
    POST   /api/curriculum/<id>/answers             {"title"?, "note", "topic_id"?, "problem_id"?}
    GET    /api/curriculum/<id>/answers/<answer>    with its note and image: only on "Reveal"
    POST   /api/curriculum/<id>/answers/<answer>    {"note"?, "title"?}
    DELETE /api/curriculum/<id>/answers/<answer>

    POST   /api/curriculum/<id>/topics/<topic_id>/practice/<exercise>/answer     the answer of an exercise the model wrote; the
                                                    first time a model writes it, and the request waits for that

An answer: {id, problem_id, topic_id, title, note, image, url, source_id, page, created_at, origin?: "ai" | "web", online?: "none", md?: true}.
"web": the text of a solution on the web page `url` (one in a PDF is the problem's `solution_url` instead); `online` "none": a model wrote
it after a search of the web (solutions.py) had found no solution. A problem has at most one (`answer_id`); saving again changes that one, and makes it the user's. `md`: the user's, but still Markdown. GET of the curriculum lists the answers without what is in them, and the exercises of a
topic as `practice` [{id, text, answer_id}]. While problems are searched for, the topic has `problems_status` "loading"; after a search
that found none, "none". `problems_search` says what the last search did: {outcome: found | none_suitable | failed_verification |
no_sources | error, sources_read, candidates_proposed, verified, rejected}. These two are kept in memory only.
"""

from __future__ import annotations

import base64
import binascii
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.curriculum import problems as pr
from core.curriculum import regions as rg
from core.curriculum import solutions
from core.curriculum.assets import WIDTHS, Assets, PdfCache, jpeg, key_of
from core.curriculum.enrich import Searcher, _about
from core.curriculum.extract import SourceError, Unreadable
from core.curriculum.generate import transcribe, write_answer
from core.curriculum.schema import CurriculumError, line, now, practice_id
from core.curriculum.source_routes import NOT_FOUND, Reply, _bad, _topic
from core.curriculum.sources import SourceFiles
from core.curriculum.store import CurriculumStore
from core.llm.base import LLMError

MAX_OWN = 30                 # problems the user added, in one topic
MAX_ANSWERS = 500
MAX_NOTE = 20_000
REFERENCE = 2_500            # characters of a solution's page for the grader
MADE = ("ai", "web")          # the `origin` of an answer that is not the user's own
Reader = Callable[[str], pr.Doc]


def _find(rows: list[dict[str, Any]] | None, rid: Any) -> dict[str, Any] | None:
    return next((r for r in rows or [] if r.get("id") == rid), None)


def _practice_answer(doc: dict[str, Any], tid: str, xid: str) -> dict[str, Any] | None:
    return next((a for a in doc.get("answers") or [] if a["problem_id"] == xid and a["topic_id"] == tid), None)


def _text(value: Any, limit: int) -> str:
    return "".join(c for c in value if c.isprintable() or c in "\n\t").strip()[:limit] if isinstance(value, str) else ""


def _page(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 5000 else None


class ProblemRoutes:
    store: CurriculumStore
    files: SourceFiles
    cache: PdfCache
    assets: Assets
    searcher: Searcher
    reader: Reader
    publish: Callable[[str, dict[str, Any]], Any] | None
    log: Callable[[str], Any]
    _lock: threading.Lock
    _finding: dict[tuple[str, str], str]
    _searched: dict[tuple[str, str], dict[str, Any]]
    _writing: dict[tuple[str, str], threading.Lock]
    _phase: dict[tuple[str, str], str]
    _looked: dict[tuple[str, str], str]
    _copied: set[tuple[str, str]]
    _change: Callable[..., Reply]
    _clients_of: Callable[[dict[str, Any]], list[Any]]

    def handle_problems(self, method: str, parts: list[str], body: dict[str, Any]) -> Reply | None:
        try:
            match method, parts:
                case "POST", [cid, "topics", tid, "problems", "search"]:
                    return self.search_problems(cid, tid)
                case "POST", [cid, "topics", tid, "problems"]:
                    return self.add_problem(cid, tid, body)
                case "DELETE", [cid, "topics", tid, "problems", pid]:
                    return self.delete_problem(cid, tid, pid)
                case "DELETE", [cid, "topics", tid, "problems", pid, "crop"]:
                    return self.delete_crop(cid, tid, pid)
                case "POST", [cid, "topics", tid, "problems", pid, "view"]:
                    p, how = self.look(cid, tid, pid)
                    return (200, {"ok": True, "shown": how, "regions": p["regions"] or [], "official": bool(p["solution_page"])}) if p else NOT_FOUND
                case "POST", [cid, "topics", tid, "problems", pid, "text"]:
                    return self.copy_text(cid, tid, pid)
                case "POST", [cid, "topics", tid, "problems", pid, "answer"]:
                    return self.problem_answer(cid, tid, pid)
                case "POST", [cid, "topics", tid, "practice", xid, "answer"]:
                    return self.practice_answer(cid, tid, xid)
                case "POST", [cid, "pdf"]:
                    return self.open_pdf(cid, body)
                case "POST", ["crops"]:
                    return self.add_crop(body)
                case "POST", [cid, "answers"]:
                    return self.save_answer(cid, body)
                case "GET", [cid, "answers", aid]:
                    answer = _find((self.store.get(cid) or {}).get("answers"), aid)
                    return (200, {"ok": True, "answer": answer}) if answer else NOT_FOUND
                case "POST", [cid, "answers", aid]:
                    return self.edit_answer(cid, aid, body)
                case "DELETE", [cid, "answers", aid]:
                    return self.delete_answer(cid, aid)
        except (SourceError, Unreadable) as exc:
            return _bad(str(exc))
        return None

    def problem_file(self, parts: list[str]) -> tuple[Path, str, str | None] | None:
        """For Hub.on_files."""
        path: Path | None = None
        match parts:
            case [cid, "assets", name]:
                path = self.assets.path(cid, name)
            case [cid, "topics", tid, "problems", pid, ("image" | "solution") as which, n] if n.isascii() and n.isdigit() and len(n) < 3:
                pieces = self._pieces(cid, p, which == "solution") if (p := self._problem(cid, tid, pid)) else []
                path = pieces[int(n)]() if int(n) < len(pieces) else None
            case [cid, "pdf", key, "file"]:
                pdf = self._pdf(cid, key)
                return (pdf, "application/pdf", None) if pdf else None
            case [cid, "pdf", key, page, ("1" | "2") as size] if page.isascii() and page.isdigit() and len(page) < 5:
                if pdf := self._pdf(cid, key):
                    path, _ = self.cache.page(cid, key, pdf, int(page), WIDTHS[int(size) - 1])
        return (path, "image/png", None) if path else None

    # --- the PDFs ---------------------------------------------------------------------------------------------------------

    def _pdf(self, cid: str, key: str) -> Path | None:
        """A PDF that was fetched, or one of the user's own (its key is the source id)."""
        if path := self.cache.pdf(cid, key):
            return path
        source = _find((self.store.get(cid) or {}).get("sources"), key)
        path = self.files.file(cid, key) if source else None
        return path if path is not None and path.suffix == ".pdf" else None

    def _key(self, cid: str, body: dict[str, Any]) -> str:
        """The key of the PDF that a request means; a public one is fetched when it is not on the disk yet."""
        if sid := body.get("source_id"):
            if not isinstance(sid, str) or self._pdf(cid, sid) is None:
                raise SourceError("This source is not a PDF.")
            return sid
        url = body.get("url")
        if not isinstance(url, str) or not url.strip() or len(url) > 2000:
            raise SourceError("This is not a web address.")
        return self.cache.fetch(cid, pr.https(url.strip()))

    def open_pdf(self, cid: str, body: dict[str, Any]) -> Reply:
        if self.store.get(cid) is None:
            return NOT_FOUND
        key = self._key(cid, body)
        pdf = self._pdf(cid, key)
        if pdf is None:
            return NOT_FOUND
        _, pages = self.cache.page(cid, key, pdf, _page(body.get("page")) or 1)
        return 200, {"ok": True, "key": key, "pages": pages}

    # --- a problem as it is printed -------------------------------------------------------------------------------------------

    def _once(self, cid: str, what: str) -> threading.Lock:
        """One lock for each thing that is made once."""
        with self._lock:
            return self._writing.setdefault((cid, what), threading.Lock())

    def _problem(self, cid: str, tid: str, pid: str) -> dict[str, Any] | None:
        topic = _topic(self.store.get(cid) or {"topics": []}, tid)
        own = _find(topic.get("problems"), pid) if topic else None
        return {**pr.new_problem(), **own} if own else None

    def _pdf_of(self, cid: str, p: dict[str, Any], solution: bool = False, fetch: bool = False) -> tuple[str, Path | None]:
        """(the key of the PDF with the statement or the solution, the file). Only with `fetch` a public one is loaded again."""
        url = p["solution_url"] if solution and p["solution_url"] else p["url"]
        if p["source_id"] and url == p["url"] and (pdf := self._pdf(cid, p["source_id"])):
            return p["source_id"], pdf
        if not url:
            return "", None
        key = self.cache.fetch(cid, pr.https(url)) if fetch else key_of(url)
        return key, self._pdf(cid, key)

    def _layout(self, cid: str, key: str, pdf: Path) -> rg.Layout:
        with self._once(cid, key):
            return rg.Layout(self.cache.lines(cid, key, pdf))

    def look(self, cid: str, tid: str, pid: str) -> tuple[dict[str, Any] | None, str]:
        """(the problem, how it can be shown). The first time, finds its place in the PDF and its official solution there, and keeps both.
        crop: `regions` are cut out; page: the place is not sure, so all of the page; text: there is no PDF."""
        with self._once(cid, f"look {pid}"):
            p = self._problem(cid, tid, pid)
            if p is None or p["kind"] == "web" or not p["page"]:
                return p, "text"
            try:
                key, pdf = self._pdf_of(cid, p, fetch=True)
            except (SourceError, Unreadable):
                pdf = None
            if pdf is None:
                return p, "text"
            if p["regions"] is None:
                try:
                    layout = self._layout(cid, key, pdf)
                    new: dict[str, Any] = {"regions": rg.statement(layout, p["page"], p["problem_no"], p["excerpt"])}
                    if solved := rg.solution(layout, p["page"], p["problem_no"], p["excerpt"]):
                        new |= {"solution_url": p["url"], "solution_page": solved[0]["page"], "solution_regions": solved}
                except Exception as exc:  # noqa: BLE001 - a PDF nobody has seen before must not hide the problem
                    self.log(f"curriculum: {tid}: the place of a problem was not found ({type(exc).__name__})")
                    return {**p, "regions": []}, "page"
                self._on_problem(cid, tid, pid, lambda _t, own: own.update(new))
                p |= new
        return p, "crop" if p["regions"] else "page"

    def _official(self, cid: str, tid: str, p: dict[str, Any]) -> dict[str, Any] | None:
        """Where the official solution is, when its PDF can be opened."""
        if not p["solution_page"]:
            return None
        try:
            key, pdf = self._pdf_of(cid, p, solution=True, fetch=True)
            if pdf is None:
                return None
            if p["solution_regions"] is None:        # the search found it in another file
                found = rg.solved_on(self._layout(cid, key, pdf), p["solution_page"], p["problem_no"])
                self._on_problem(cid, tid, p["id"], lambda _t, own: own.update(solution_regions=found))
                p["solution_regions"] = found
        except (SourceError, Unreadable):
            return None
        return {"url": p["solution_url"], "source_id": "" if p["solution_url"] else p["source_id"], "page": p["solution_page"], "regions": p["solution_regions"]}

    def _pieces(self, cid: str, p: dict[str, Any], solution: bool = False) -> list[Callable[[], Path | None]]:
        """The images of the statement or the solution, each drawn when it is called; without regions one, the whole page."""
        page, boxes = (p["solution_page"], p["solution_regions"]) if solution else (p["page"], p["regions"])
        key, pdf = self._pdf_of(cid, p, solution) if page else ("", None)
        if pdf is None:
            return []
        if not boxes:
            return [lambda: self.cache.page(cid, key, pdf, page)[0]]
        return [lambda box=box: self.cache.piece(cid, key, pdf, box) for box in boxes]

    def _pictures(self, cid: str, p: dict[str, Any]) -> tuple[str, ...]:
        """The statement for a model: the user's own crop, or what is cut from the PDF. () when there is none."""
        try:
            if crop := self.assets.path(cid, p["crop_path"]):
                return (jpeg(crop),)
            return tuple(jpeg(path) for piece in self._pieces(cid, p)[: rg.SPAN] if (path := piece())) if p["kind"] != "web" else ()
        except (SourceError, Unreadable):
            return ()

    def copy_text(self, cid: str, tid: str, pid: str) -> Reply:
        """`statement_md`: the kept one, or else a model reads it from the picture now, once."""
        with self._once(cid, f"text {pid}"):
            p, how = self.look(cid, tid, pid)
            doc = self.store.get(cid)
            if doc is None or p is None:
                return NOT_FOUND
            if not p["statement_md"]:
                images = self._pictures(cid, p)
                if not images:
                    return _bad("There is no picture of this problem.", 409)
                only = "" if p["crop_path"] or how == "crop" else f"the problem with the number {p['problem_no']}" if p["problem_no"] else f"the problem that begins with: {p['excerpt'][:120]}"
                try:
                    text = _text(transcribe(self._clients_of(doc), images, p["statement"], only), MAX_NOTE)
                except (LLMError, CurriculumError) as exc:
                    self.log(f"curriculum: {tid}: no text of a problem ({exc if isinstance(exc, CurriculumError) else type(exc).__name__})")
                    return _bad("The text could not be read.", 502)
                # a crop that was changed meanwhile shows something else
                self._on_problem(cid, tid, pid, lambda _t, own: own.get("crop_path", "") == p["crop_path"] and own.update(statement_md=text))
                p["statement_md"] = text
            return 200, {"ok": True, "statement_md": p["statement_md"]}

    def copy_later(self, cid: str, tid: str, found: list[dict[str, Any]]) -> None:
        """For marking: the text of problems that were looked at but not copied yet, in the background; tried once."""
        with self._lock:
            todo = [p["id"] for p in found if not p.get("statement_md") and (p.get("crop_path") or p.get("regions") is not None) and (cid, p["id"]) not in self._copied]
            self._copied.update((cid, pid) for pid in todo)
        if todo:
            threading.Thread(target=lambda: [self.copy_text(cid, tid, pid) for pid in todo], daemon=True, name="curriculum-copy").start()

    # --- finding ------------------------------------------------------------------------------------------------------------

    def search_problems(self, cid: str, tid: str) -> Reply:
        doc = self.store.get(cid)
        topic = _topic(doc, tid) if doc else None
        if doc is None or topic is None:
            return NOT_FOUND
        with self._lock:
            if self._finding.get((cid, tid)) == "loading":
                return 202, {"ok": True}
            self._finding[(cid, tid)] = "loading"
        threading.Thread(target=self.find_problems, args=(cid, tid), daemon=True, name="curriculum-find").start()
        return 202, {"ok": True}

    def find_problems(self, cid: str, tid: str) -> None:
        """Runs in the background, also after the resources of a topic are there. Never raises; what is there already stays."""
        def say(what: str) -> None:
            self.log(f"{datetime.now(UTC).astimezone().isoformat(timespec='seconds')} curriculum: {tid}: problems: {what}")

        with self._lock:
            self._finding[(cid, tid)] = "loading"
        result, why, start, keys = pr.Found(), "", time.monotonic(), {}
        try:
            doc = self.store.get(cid)
            topic = _topic(doc, tid) if doc else None
            if doc is not None and topic is not None:
                clients = self._clients_of(doc)
                searches = self._searches(cid, doc, topic, clients)
                result = pr.find(doc, topic, searches, self._own_docs(cid, doc, topic), clients, self.searcher, self.reader, say)
                found = result.problems
                keys = {d.url: self.cache.keep(cid, d.url, d.data, d.parts) for d in result.docs if d.kind == "pdf"}
                if found:
                    self._replace(cid, tid, found)
        except Exception as exc:  # noqa: BLE001 - the state must not stay "loading"
            result, why = pr.Found(), f" ({exc if isinstance(exc, CurriculumError) else type(exc).__name__})"
        status = result.status()
        say(f"{' '.join(f'{k}={v}' for k, v in status.items())} seconds={time.monotonic() - start:.0f}{why}")
        with self._lock:
            self._finding[(cid, tid)] = "" if result.problems else "none"
            self._searched[(cid, tid)] = status
        if self.store.get(cid) is None:          # deleted meanwhile
            self.clear_problems(cid)
        elif self.publish is not None:
            self.publish("curriculum_topic", {"id": cid, "topic_id": tid, "problems": len(result.problems), "problems_search": status})
        # only now: until the page is told, it shows the old problems, and a request for one that was replaced is a 404
        try:
            self._warm(cid, result.problems, keys)
        except Exception as exc:  # noqa: BLE001 - then the first look draws them
            say(f"the pages were not drawn ({type(exc).__name__})")
        if self.store.get(cid) is None:          # deleted while they were drawn
            self.clear_problems(cid)

    def _replace(self, cid: str, tid: str, found: list[dict[str, Any]]) -> None:
        """The new problems instead of the old ones. An answer whose problem is gone stays in the library."""
        def change(doc: dict[str, Any]) -> bool:
            topic, answers = _topic(doc, tid), doc.get("answers") or []
            if topic is None:
                return False
            old = topic.get("problems") or []
            topic["problems"] = pr.keep_problems(old, found, {a["id"] for a in answers if a.get("origin") in MADE})
            gone = {p["id"] for p in old} - {p["id"] for p in topic["problems"]}
            for a in answers:
                if a["problem_id"] in gone:
                    a["problem_id"] = ""
            return True

        self.store.update(cid, change)

    def _searches(self, cid: str, doc: dict[str, Any], topic: dict[str, Any], clients: list[Any]) -> list[str]:
        """Those that are saved with the topic; an older one gets its own now, and keeps them."""
        saved = topic.get("problem_searches")
        if out := [s for s in (line(q, 160) for q in saved) if s] if isinstance(saved, list) else []:
            return out
        if planned := pr.plan_searches(clients, doc, topic):
            self._change(cid, topic["id"], {"problem_searches": planned})
        return planned or pr.queries(doc, topic)

    def _own_docs(self, cid: str, doc: dict[str, Any], topic: dict[str, Any]) -> list[pr.Doc]:
        """The user's materials that belong to this topic."""
        ids = {r.get("source_id") for r in topic["resources"] if r.get("origin") == "user"}
        out = []
        for s in doc.get("sources") or []:
            if s["id"] in ids and s["status"] == "ready" and (parts := self.files.parts(cid, s["id"])):
                out.append(pr.Doc(s["name"], s.get("url") or "", parts, "manual", s["id"]))
        return out

    def _warm(self, cid: str, found: list[dict[str, Any]], keys: dict[str, str]) -> None:
        """Draws the pages of the new problems, so that the first look at one does not wait."""
        for p in found:
            for key, page in ((keys.get(p["url"]) or p["source_id"], p["page"]), (keys.get(p["solution_url"]), p["solution_page"])):
                pdf = self._pdf(cid, key) if key and page else None
                if key and pdf and page:
                    try:
                        self.cache.page(cid, key, pdf, page)
                    except (CurriculumError, OSError) as exc:
                        self.log(f"curriculum: a page was not drawn ({exc})")

    # --- the user's own problems ----------------------------------------------------------------------------------------------

    def add_problem(self, cid: str, tid: str, body: dict[str, Any]) -> Reply:
        """Read at once, and kept in any case: `verification_status` says whether the problem was found where the user says."""
        doc = self.store.get(cid)
        if doc is None or _topic(doc, tid) is None:
            return NOT_FOUND
        page, no = _page(body.get("page")), pr.number(body.get("problem_no"))
        source = _find(doc.get("sources"), body.get("source_id")) if body.get("source_id") else None
        status, parts, url, kind = "unverified", [], "", "manual"
        if body.get("source_id"):
            if source is None:
                return _bad("There is no such source.")
            name, url, parts = source["name"], source.get("url") or "", self.files.parts(cid, source["id"])
        else:
            url = pr.https(line(body.get("url"), 2000))
            if not url.startswith("https://"):
                return _bad("Paste an https link, or choose one of your sources.")
            name, kind = url.split("/")[2].removeprefix("www."), "web"
            try:
                got = self.reader(url)
                name, parts, kind = got.name or name, got.parts, got.kind
                if got.kind == "pdf":
                    self.cache.keep(cid, url, got.data, got.parts)
            except Unreadable:
                status = "unavailable"
        paged = bool(parts) and parts[0]["kind"] == "page"
        if paged and page is None:
            page = next((i for i in range(1, len(parts) + 1) if no and pr.statement(parts, i, no)), 1)
        if paged and page is not None and page > len(parts):
            return _bad(f"This PDF has {len(parts)} pages.")
        text = pr.statement(parts, page if paged else None, no)
        new = pr.new_problem(
            title=line(body.get("title"), 100) or (f"Problem {no}" if no else line(name, 100)), source_title=line(name, 100), url=url, page=page if paged else None,
            problem_no=no, excerpt=line(pr.unlabelled(text), 240), statement=pr.whole(parts, page if paged else None, no), kind=kind, source_id=source["id"] if source else "", origin="user", verified=bool(text),
            license_note=pr.license_of(url, parts) if url else "", verification_status="verified" if text else status)  # fmt: skip

        def change(topic: dict[str, Any]) -> bool:
            rows = topic.setdefault("problems", [])
            if sum(p.get("origin") == "user" for p in rows) >= MAX_OWN:
                raise SourceError(f"A topic can have {MAX_OWN} of your own problems.")
            rows.append(new)
            return True

        return self._change(cid, tid, change)

    def _on_problem(self, cid: str, tid: Any, pid: Any, change: Callable[[dict[str, Any], dict[str, Any]], Any]) -> Reply:
        """change(topic, problem)"""
        found = False

        def one(topic: dict[str, Any]) -> bool:
            nonlocal found
            own = _find(topic.get("problems"), pid)
            if own is not None:
                change(topic, own)
                found = True
            return found

        out = self._change(cid, tid, one)
        return out if found else NOT_FOUND

    def delete_problem(self, cid: str, tid: str, pid: str) -> Reply:
        gone: list[str] = []

        def change(topic: dict[str, Any], own: dict[str, Any]) -> None:
            topic["problems"].remove(own)
            gone.append(own.get("crop_path") or "")

        out = self._on_problem(cid, tid, pid, change)
        if gone:
            self.assets.drop(cid, gone[0])
            self.store.update(cid, lambda d: any([a.update(problem_id="") or True for a in d.get("answers") or [] if a["problem_id"] == pid]))
        return out

    def delete_crop(self, cid: str, tid: str, pid: str) -> Reply:
        gone: list[str] = []
        out = self._on_problem(cid, tid, pid, lambda _t, own: (gone.append(own.get("crop_path") or ""), own.update(crop_path="", statement_md="")))
        self._copied.discard((cid, pid))
        for name in gone:
            self.assets.drop(cid, name)
        return out

    def add_crop(self, body: dict[str, Any]) -> Reply:
        cid, to, data = body.get("curriculum_id"), body.get("for"), body.get("data")
        if to not in ("problem", "answer") or not isinstance(cid, str) or not isinstance(data, str):
            return _bad("curriculum_id, for and data required")
        if self.store.get(cid) is None:
            return NOT_FOUND
        try:
            name = self.assets.add(cid, base64.b64decode(data, validate=True))
        except binascii.Error:
            return _bad("data must be base64")
        if to == "answer":
            out = self.save_answer(cid, body, name)
        else:
            old: list[str] = []
            out = self._on_problem(cid, body.get("topic_id"), body.get("problem_id"), lambda _t, own: (old.append(own.get("crop_path") or ""), own.update(crop_path=name, statement_md="")))
            self._copied.discard((cid, str(body.get("problem_id"))))
            for was in old:
                self.assets.drop(cid, was)
        if out[0] != 200:
            self.assets.drop(cid, name)
        return out

    # --- the Answer library -------------------------------------------------------------------------------------------------

    def save_answer(self, cid: str, body: dict[str, Any], image: str = "") -> Reply:
        """A new answer, or the changed one of a problem that has one already."""
        note, tid, pid = _text(body.get("note"), MAX_NOTE), body.get("topic_id") or "", body.get("problem_id") or ""
        if not note and not image:
            return _bad("There is nothing to save yet.")
        place: dict[str, Any] = {}
        if image:
            place = {"image": image, "url": "" if body.get("source_id") else pr.https(line(body.get("url"), 2000)),
                     "source_id": line(body.get("source_id"), 32), "page": _page(body.get("page"))}  # fmt: skip
        saved: dict[str, Any] = {}
        old: list[str] = []

        def change(doc: dict[str, Any]) -> bool:
            topic = _topic(doc, tid) if tid else None
            problem = _find(topic.get("problems"), pid) if topic and pid else None
            if tid and topic is None or pid and problem is None:
                return False
            rows = doc.setdefault("answers", [])
            answer = _find(rows, problem.get("answer_id")) if problem else None
            if answer is None:
                if len(rows) >= MAX_ANSWERS:
                    raise SourceError("The Answer library is full.")
                title = line(body.get("title"), 100) or (problem or {}).get("title") or "Untitled answer"      # never its first words: titles are not masked
                answer = {"id": uuid.uuid4().hex[:12], "problem_id": pid, "topic_id": tid, "title": title, "note": "", "image": "", "url": "",
                          "source_id": "", "page": None, "created_at": now()}  # fmt: skip
                rows.append(answer)
            if answer.pop("origin", "") in MADE:        # what the user saves takes its place, also a picture alone
                answer["note"] = answer["url"] = ""
            answer.pop("md", None)
            answer.pop("online", None)
            if image:
                old.append(answer["image"])
            answer.update({**place, **({"note": note} if note else {})})
            if problem is not None:
                problem["answer_id"] = answer["id"]
            saved.update(answer)
            return True

        if self.store.update(cid, change) is None or not saved:
            return NOT_FOUND
        for name in old:
            self.assets.drop(cid, name)
        if place:        # the page's text is what the grader reads instead of the image; made now, so that no answer waits for it
            key = place["source_id"] or (key_of(place["url"]) if place["url"] else "")
            if key and (pdf := self._pdf(cid, key)) and not place["source_id"]:
                self.cache.text(cid, key, pdf)
        return 200, {"ok": True, "id": saved["id"]}

    def problem_answer(self, cid: str, tid: str, pid: str) -> Reply:
        """The answer to a real problem: the user's own, else the official one (in its PDF, or linked), else one that is found on the web, and
        only then one a model writes, once. An answer a model wrote before anybody looked online is kept, and shown if nothing is found."""
        with self._once(cid, f"answer {pid}"):
            try:
                return self._answer(cid, tid, pid)
            finally:
                with self._lock:
                    self._phase.pop((cid, pid), None)

    def _enter(self, cid: str, tid: str, pid: str, phase: str) -> None:
        """What is being done for an answer now, for the page."""
        with self._lock:
            self._phase[(cid, pid)] = phase
        if self.publish is not None:
            self.publish("curriculum_topic", {"id": cid, "topic_id": tid, "problem_id": pid, "answer_phase": phase})

    def _keep_answer(self, cid: str, tid: str, p: dict[str, Any], **values: Any) -> dict[str, Any] | None:
        """Saves an answer that is not the user's; when the user saved one meanwhile, that one. None: the problem is gone."""
        new = {"id": uuid.uuid4().hex[:12], "problem_id": p["id"], "topic_id": tid, "title": p["title"], "note": "", "image": "", "url": "",
               "source_id": "", "page": None, "created_at": now(), **values}  # fmt: skip
        out: dict[str, Any] = {}

        def change(d: dict[str, Any]) -> bool:
            own = _find((_topic(d, tid) or {}).get("problems"), p["id"])
            if own is None:
                return False
            rows = d.setdefault("answers", [])
            if old := _find(rows, own.get("answer_id")):
                if old.get("origin") not in MADE:
                    out.update(old)
                    return False
                old["problem_id"] = ""           # it stays in the library
            rows.append(new)
            own["answer_id"] = new["id"]
            out.update(new)
            return True

        self.store.update(cid, change)
        return out or None

    def _online(self, cid: str, tid: str, p: dict[str, Any], doc: dict[str, Any], topic: dict[str, Any]) -> Reply | None:
        """Looks for a published solution on the web, once for each start of the core. What is found is kept with the problem."""
        if (cid, p["id"]) in self._looked or not (p["statement"] or p["excerpt"]):
            return None
        self._enter(cid, tid, p["id"], "searching")

        def say(what: str) -> None:
            self.log(f"{datetime.now(UTC).astimezone().isoformat(timespec='seconds')} curriculum: {tid}: answer: {what}")

        start = time.monotonic()
        got = solutions.look(_about(doc, topic), p, self._clients_of(doc), self.searcher, self.reader, say)
        say(f"online={got.outcome} seconds={time.monotonic() - start:.0f}" + (f" {pr.shown_url(got.doc.url)}" if got.doc else ""))
        with self._lock:
            self._looked[(cid, p["id"])] = got.outcome
        if got.doc is None:
            return None
        if got.doc.kind != "pdf":
            answer = self._keep_answer(cid, tid, p, note=_text(got.text, MAX_NOTE), url=got.doc.url, origin="web")
            return (200, {"ok": True, "answer": answer}) if answer else NOT_FOUND
        self.cache.keep(cid, got.doc.url, got.doc.data, got.doc.parts)
        new = {"solution_url": got.doc.url, "solution_page": got.page, "solution_regions": None if got.numbered else []}
        self._on_problem(cid, tid, p["id"], lambda _t, own: own.update(new))
        mine = _find((self.store.get(cid) or {}).get("answers"), (self._problem(cid, tid, p["id"]) or p)["answer_id"])
        if mine and mine.get("origin") not in MADE:          # the user saved one meanwhile
            return 200, {"ok": True, "answer": mine}
        official = self._official(cid, tid, {**p, **new})
        return (200, {"ok": True, "official": official}) if official else None

    def _answer(self, cid: str, tid: str, pid: str) -> Reply:
        doc, p = self.store.get(cid), self._problem(cid, tid, pid)
        if doc is None or p is None:
            return NOT_FOUND
        old = _find(doc.get("answers"), p["answer_id"])
        if old and old.get("origin") not in MADE:
            return 200, {"ok": True, "answer": old}
        p, _ = self.look(cid, tid, pid)
        if p is None:
            return NOT_FOUND
        if official := self._official(cid, tid, p):
            return 200, {"ok": True, "official": official}
        full, topic = len(doc.get("answers") or []) >= MAX_ANSWERS, _topic(doc, tid)
        if old and (old["origin"] == "web" or old.get("online") == "none" or full):
            return 200, {"ok": True, "answer": old}
        if full:
            return _bad("The Answer library is full.")
        if topic is not None and (found := self._online(cid, tid, p, doc, topic)):
            return found
        absent = {"online": "none"} if self._looked.get((cid, pid)) == "none" else {}
        if old:
            def mark(d: dict[str, Any]) -> bool:
                own = _find(d.get("answers"), old["id"])
                return own is not None and own.get("origin") == "ai" and (own.update(absent) or True)

            if absent:
                self.store.update(cid, mark)
            now_there = self.store.get(cid) or {}
            own = _find((_topic(now_there, tid) or {}).get("problems"), pid) or {}
            answer = _find(now_there.get("answers"), own.get("answer_id"))          # the user may have changed or replaced it meanwhile
            return (200, {"ok": True, "answer": answer}) if answer else NOT_FOUND
        self._enter(cid, tid, pid, "writing")
        text = p["statement_md"] or p["statement"] or p["excerpt"]
        images = () if p["statement_md"] else self._pictures(cid, p)
        if topic is None or not text and not images:
            return _bad("The problem could not be read.", 409)
        head = f"Problem {p['problem_no']}: {p['title']}" if p["problem_no"] else p["title"]
        try:
            note = _text(write_answer(self._clients_of(doc), _about(doc, topic), f"{head}\n\n{text}", images), MAX_NOTE)
        except (LLMError, CurriculumError) as exc:
            self.log(f"curriculum: {tid}: no answer written ({exc if isinstance(exc, CurriculumError) else type(exc).__name__})")
            return _bad("The answer could not be written.", 502)
        answer = self._keep_answer(cid, tid, p, note=note, origin="ai", **absent)
        return (200, {"ok": True, "answer": answer}) if answer else NOT_FOUND

    def practice_answer(self, cid: str, tid: str, xid: str) -> Reply:
        """The answer to an exercise the model wrote: the saved one, or else a model writes it now, once. It is marked `origin` "ai"."""
        def exercise(doc: dict[str, Any] | None) -> tuple[dict[str, Any] | None, str | None]:
            topic = _topic(doc, tid) if doc else None
            return topic, next((x for x in topic["practice_prompts"] if practice_id(x) == xid), None) if topic else None

        with self._once(cid, xid):
            doc = self.store.get(cid)
            topic, text = exercise(doc)
            if doc is None or topic is None or text is None:
                return NOT_FOUND
            if old := _practice_answer(doc, tid, xid):
                return 200, {"ok": True, "id": old["id"], "answer": old}
            if len(doc.get("answers") or []) >= MAX_ANSWERS:
                return _bad("The Answer library is full.")
            try:
                note = _text(write_answer(self._clients_of(doc), _about(doc, topic), text), MAX_NOTE)
            except (LLMError, CurriculumError) as exc:
                self.log(f"curriculum: {tid}: no answer written ({exc if isinstance(exc, CurriculumError) else type(exc).__name__})")
                return _bad("The answer could not be written.", 502)
            new = {"id": uuid.uuid4().hex[:12], "problem_id": xid, "topic_id": tid, "title": line(text, 100), "note": note, "image": "", "url": "",
                   "source_id": "", "page": None, "created_at": now(), "origin": "ai"}  # fmt: skip
            saved = self.store.update(cid, lambda d: exercise(d)[1] is not None and (d.setdefault("answers", []).append(new) or True))
            if saved is None or _practice_answer(saved, tid, xid) is None:      # the list or the exercise is gone meanwhile
                return NOT_FOUND
            return 200, {"ok": True, "id": new["id"], "answer": new}

    def edit_answer(self, cid: str, aid: str, body: dict[str, Any]) -> Reply:
        found = False

        def change(doc: dict[str, Any]) -> bool:
            nonlocal found
            answer = _find(doc.get("answers"), aid)
            if answer is not None:
                found = True
                if "note" in body:
                    note = _text(body["note"], MAX_NOTE)
                    if note != answer["note"]:      # it is the user's now; what a model wrote is still in Markdown
                        answer.pop("online", None)
                        if answer.pop("origin", "") == "ai":
                            answer["md"] = True
                    answer["note"] = note
                if title := line(body.get("title"), 100):
                    answer["title"] = title
            return found

        self.store.update(cid, change)
        return (200, {"ok": True, "id": aid}) if found else NOT_FOUND

    def delete_answer(self, cid: str, aid: str) -> Reply:
        gone: list[str] = []

        def change(doc: dict[str, Any]) -> bool:
            answer = _find(doc.get("answers"), aid)
            if answer is None:
                return False
            doc["answers"].remove(answer)
            gone.append(answer["image"])
            for topic in doc["topics"]:
                for p in topic.get("problems") or []:
                    if p.get("answer_id") == aid:
                        p["answer_id"] = ""
            return True

        self.store.update(cid, change)
        if not gone:
            return NOT_FOUND
        self.assets.drop(cid, gone[0])
        return 200, {"ok": True, "id": aid}

    # --- for the rest of the service --------------------------------------------------------------------------------------------

    def clear_problems(self, cid: str) -> None:
        """Every cached PDF, page, crop and answer image of a curriculum."""
        self.cache.clear(cid)
        self.assets.clear(cid)
        with self._lock:
            for job in [j for j in self._finding if j[0] == cid and self._finding[j] != "loading"]:
                del self._finding[job]
                self._searched.pop(job, None)

    def view_problems(self, doc: dict[str, Any], finding: dict[str, str]) -> None:
        """What the page gets: old files without the new fields are complete, and no answer is in it, only that there is one."""
        with self._lock:
            searched = {tid: s for (cid, tid), s in self._searched.items() if cid == doc["id"]}
            phases = {pid: phase for (cid, pid), phase in self._phase.items() if cid == doc["id"]}
        for t in doc["topics"]:
            t["problems"] = [{**pr.new_problem(), **p, "official": bool(p.get("solution_page"))} for p in t.get("problems") or []]
            for p in t["problems"]:
                del p["solution_regions"]
                if p["id"] in phases:
                    p["answer_phase"] = phases[p["id"]]
            t["practice"] = [{"id": xid, "text": x, "answer_id": (_practice_answer(doc, t["id"], xid) or {}).get("id", "")}
                             for x in t["practice_prompts"] for xid in [practice_id(x)]]  # fmt: skip
            if finding.get(t["id"]):
                t["problems_status"] = finding[t["id"]]
            if t["id"] in searched and finding.get(t["id"]) != "loading":
                t["problems_search"] = searched[t["id"]]
        doc["answers"] = [{**{k: a.get(k) for k in ("id", "problem_id", "topic_id", "title", "url", "source_id", "page", "origin")},
                           "has_note": bool(a.get("note")), "has_image": bool(a.get("image"))} for a in doc.get("answers") or []]  # fmt: skip

    def grading(self, cid: str, doc: dict[str, Any], topic: dict[str, Any]) -> list[dict[str, Any]]:
        """The problems of a topic for the teaching model, each with its reference answer. Reads only what is on the disk."""
        out = []
        for p in topic.get("problems") or []:
            full = p.get("statement_md") or p.get("statement") or ""
            if not full and p["verified"]:       # saved before statements were kept: read once more, if its source is on this Mac
                key = key_of(p["url"]) if p.get("url") else ""
                parts = self.cache.text(cid, key, self.cache.pdf(cid, key)) if key else []
                parts = parts or (self.files.parts(cid, p["source_id"]) if p.get("source_id") else [])
                full = pr.whole(parts, p["page"], p["problem_no"], p["excerpt"])
            row = {"title": p["title"], "source": p["source_title"], "number": p["problem_no"], "page": p["page"], "url": p["url"], "verified": p["verified"],
                   "statement": full or p["excerpt"]}  # fmt: skip
            if p.get("statement_md"):
                row["statement_is"] = "transcription"
            answer = _find(doc.get("answers"), p.get("answer_id")) if p.get("answer_id") else None
            place = answer if answer and answer["image"] else {"url": p.get("solution_url"), "page": p.get("solution_page"), "source_id": p.get("source_id")}
            solved = self.cache.text(cid, key_of(place["url"])) if place.get("url") else self.files.parts(cid, place.get("source_id") or "")
            reference: dict[str, Any] = {"note": answer["note"]} if answer and answer["note"] else {}
            if reference and answer and answer.get("origin") == "ai":
                reference["written_by"] = "an AI, not checked by anyone: unverified reference material"
            elif reference and answer and answer.get("origin") == "web":
                reference["found_at"] = answer["url"]
            if place.get("page"):
                reference |= {"where": f"{place.get('url') or 'a file of the user'}, page {place['page']}",
                              "text_of_that_page": pr.statement(solved, place["page"], p["problem_no"], REFERENCE, solution=True) or self._page_text(solved, place["page"])}  # fmt: skip
            if answer and answer["image"]:
                reference["image"] = "The user saved an image of it, which you cannot see; use the text."
            out.append({**row, "reference_answer": reference} if reference else row)
        return out

    @staticmethod
    def _page_text(parts: list[Any], page: int) -> str:
        return parts[page - 1]["text"][:REFERENCE] if parts and parts[0]["kind"] == "page" and page <= len(parts) else ""
