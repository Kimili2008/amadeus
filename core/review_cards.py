"""REVIEW CARDS: questions the user got stuck on, asked again when FSRS (core/fsrs.py) says so.

One local JSON list, data/state/review_cards.json. The stuck points that exist when it is first made become its first cards;
stuck_points.json itself is only read. After that a card is made with one click, or imported from Anki. Each has a `ref` that is in
the list at most once:
    screenshot   stuck:<stuck point id>                       a question about a screenshot (core/stuck_points.py)
    problem      problem:<curriculum>/<topic>/<problem>       a real problem, or an exercise a model wrote (core/curriculum)
    board        board:<board id>:<time of the step>          a question to the tutor, or a hint, on the Open Board (core/board)
    anki         anki:<note guid>, with :c<n> for a cloze      a card of an Anki deck (core/anki_import.py)

Hub routes (127.0.0.1 only):
    GET  /api/review/cards   ?source=screenshot|problem|board|anki &session=<id>   {"ok", "counts", "card": first due | null, "next": ISO | null}
                             ?id=<card id>   that card, due or not, with "due": bool (only a due one can be rated)
    GET  /api/review/list    {"ok", "cards": [{id, ref, source, label, question, due, is_due, topic}]}: every card, the next one due first
    GET  /api/review/topics  ?curriculum_id=   {"ok", "topics": {topic id: {"count", "cards", "questions", "items"}}}: the cards of each topic, and the
                             saved questions that are not a card yet
    POST /api/review/topic   {"ref", "topic": {"curriculum_id", "topic_id"} | null}: the user's own choice (core/topic_links.py)
    GET  /api/review/refs    {"ok", "refs"}: what is in the list already
    POST /api/review/add     {"source": "screenshot", "id"} | {"source": "problem", "curriculum_id", "topic_id", "problem_id"}
                             | {"source": "board", "board_id", "t"} | {"source": "last"}   -> {"ok", "added", "id", "ref"}
    POST /api/review/rate    {"id", "rating": 1..4, "reps"}; `reps` as shown, so a second click never counts twice (409)
A card carries its "topic": {curriculum_id, topic_id, title, subject} | null.
SSE: review.cards {"what": "added" | "rated"}, or {"what": "topic", "ref", "topic"}.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from core import fsrs
from core.curriculum.problem_routes import MADE
from core.curriculum.schema import practice_id
from core.stuck_points import StuckPointStore
from core.topic_links import source_topic

Reply = tuple[int, dict[str, Any]]
SOURCES = ("screenshot", "problem", "board", "anki")
NOT_FOUND: Reply = (404, {"ok": False, "error": "It is not there any more."})
HELD = "Off for this problem until the match ends."
PART = re.compile(r"(?:\(?(?:\d{1,2}|[a-z]|[ivx]{2,4})\)|\d{1,2}\.|[•–])\s")     # as in ui/curriculum_problems.js


def _time(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _find(rows: Any, rid: Any) -> dict[str, Any] | None:
    return next((r for r in rows or [] if r.get("id") == rid), None)


def _joined(text: str) -> str:
    """The words of a printed problem: the line breaks of the page go, those before a part stay."""
    out = ""
    for x in filter(None, (x.strip() for x in text.split("\n"))):
        out += ("\n" if PART.match(x) else " ") * bool(out) + x
    return out


# --- what is on a card ----------------------------------------------------------------------------------------------------


def from_point(p: dict[str, Any]) -> dict[str, Any]:
    question = str(p.get("question") or p.get("window_title") or str(p.get("answer") or "").split("\n")[0])
    return {"source": "screenshot", "ref": f"stuck:{p['id']}", "label": "Screenshot", "ts": p.get("ts") or "", "link": {"point_id": p["id"]},
            "question": question, "answer": str(p.get("answer") or ""), "shot": str(p.get("image_path") or "").rsplit("/", 1)[-1]}  # fmt: skip


def from_problem(doc: dict[str, Any], tid: str, pid: str) -> dict[str, Any] | None:
    """A problem of a topic as it is shown there, with the answer that is saved now. Nothing is looked up and no model is asked."""
    topic = _find(doc.get("topics"), tid)
    if topic is None:
        return None
    base = f"/api/curriculum/{quote(doc['id'], safe='')}"
    out: dict[str, Any] = {"source": "problem", "ref": f"problem:{doc['id']}/{tid}/{pid}", "link": {"curriculum_id": doc["id"], "topic_id": tid, "problem_id": pid},
                           "question": "", "plain": False, "images": [], "answer": "", "answer_plain": False, "answer_images": [], "answer_by": ""}  # fmt: skip
    p = _find(topic.get("problems"), pid)
    if p is None:
        text = next((x for x in topic.get("practice_prompts") or [] if practice_id(x) == pid), None)
        if text is None:
            return None
        out.update(label=f"{topic['title']}, practice", question=text, plain=True)
        answer = next((a for a in doc.get("answers") or [] if a.get("problem_id") == pid and a.get("topic_id") == tid), None)
    else:
        at = [p.get("source_title"), p.get("problem_no") and f"problem {p['problem_no']}", p.get("page") and f"p. {p['page']}"]
        out["label"] = ", ".join(filter(None, at)) or topic["title"]
        here = f"{base}/topics/{quote(tid, safe='')}/problems/{quote(pid, safe='')}"
        out["question"] = p.get("statement_md") or _joined(p.get("statement") or "") or p.get("excerpt") or p.get("title") or ""
        out["plain"] = not p.get("statement_md")
        if not p.get("statement_md"):        # text taken out of a PDF is broken in formulas: the picture stands for it
            if p.get("crop_path"):
                out["images"] = [f"{base}/assets/{quote(p['crop_path'])}"]
            elif p.get("kind") != "web" and p.get("page"):
                out["images"] = [f"{here}/image/{n}" for n in range(len(p.get("regions") or []) or 1)]
        answer = _find(doc.get("answers"), p.get("answer_id"))
        if p.get("solution_page") and (answer is None or answer.get("origin") in MADE):
            out["answer_images"] = [f"{here}/solution/{n}" for n in range(len(p.get("solution_regions") or []) or 1)]
            out["answer_by"] = f"Official solution, p. {p['solution_page']}"
            return out
    if answer is not None:
        made = answer.get("origin") in MADE
        out.update(answer=answer.get("note") or "", answer_plain=not made and not answer.get("md"),
                   answer_images=[f"{base}/assets/{quote(answer['image'])}"] if answer.get("image") else [],
                   answer_by={"ai": "AI-written answer", "web": "Answer found online"}.get(answer.get("origin", ""), ""))  # fmt: skip
    return out


def from_board(doc: dict[str, Any], t: Any) -> dict[str, Any] | None:
    """A question to the tutor with its answer, or a hint with the line it was given for."""
    steps, items = doc.get("steps") or [], doc.get("items") or {}
    at = next((i for i, s in enumerate(steps) if s.get("t") == t and s.get("kind") in ("ask", "hint")), None)
    if at is None or isinstance(t, bool) or not isinstance(t, int | float):
        return None

    def written(step: dict[str, Any], kind: str) -> list[dict[str, Any]]:
        return [x for i in step.get("add") or [] if (x := items.get(i)) and x.get("type") == kind]

    step, statement, line = steps[at], str(doc.get("statement") or ""), ""
    replies = [step] if step["kind"] == "hint" else []
    for s in steps[at + 1 :] if step["kind"] == "ask" else []:
        if s.get("kind") == "ask":
            break
        replies += [s] if s.get("kind") == "reply" else []
    marks = [" ".join(m.get("rows") or []) for s in replies for m in written(s, "mark")]
    if step["kind"] == "hint":
        for s in reversed(steps[:at]):
            if (s.get("p") or 0) == (step.get("p") or 0) and (typed := written(s, "typed")):
                line = str(typed[-1].get("raw") or "")
                break
    title = str(doc.get("title") or "")
    asked = str(step.get("text") or "") if step["kind"] == "ask" else ""
    return {"source": "board", "ref": f"board:{doc['id']}:{int(t)}", "label": f"Board step, {title}" if title else "Board step",
            "ts": datetime.fromtimestamp(t / 1000, UTC).isoformat(timespec="seconds"),
            "link": {"board_id": doc["id"], "key": str(doc.get("key") or ""), "title": title},
            "question": asked or statement or title or "What was the hint here?", "context": statement if asked else "", "line": line,
            "answer": "\n\n".join(filter(None, [str(step.get("say") or ""), *marks]))}  # fmt: skip


# --- the list ---------------------------------------------------------------------------------------------------------------


class CardStore(StuckPointStore):
    """The same atomic JSON list as the stuck points, with records of its own."""

    def __init__(self, path: Path, points: StuckPointStore, now: Callable[[], datetime],
                 on_save: Callable[[], None] | None = None) -> None:
        super().__init__(path)
        self.points, self.now = points, now
        self.on_save = on_save

    def _save(self, items: list[dict[str, Any]]) -> None:
        super()._save(items)
        if self.on_save:
            try:
                self.on_save()
            except Exception:  # The local save has already succeeded.
                pass

    def make(self, content: dict[str, Any], session: str | None = None) -> dict[str, Any]:
        now = self.now()
        return {"id": uuid.uuid4().hex[:12], "created": now.isoformat(), "session": session, **content, **fsrs.new_card(now), "log": []}

    def _first(self, p: dict[str, Any]) -> dict[str, Any]:
        """A stuck point from before the cards. One that was marked as reviewed counts as answered "Good" once, on the day it was saved."""
        card, ts = self.make(from_point(p)), _time(p.get("ts"))
        if ts is not None and p.get("review_status") == "reviewed":
            card.update(fsrs.schedule(card, ts)[fsrs.GOOD])
        return card

    def _load(self) -> list[dict[str, Any]]:
        items = super()._load()
        if not self.path.exists():
            items = [self._first(p) for p in reversed(self.points.list()) if p.get("id")]
            self._save(items)
        return items

    def change(self, fn: Callable[[list[dict[str, Any]]], Any]) -> Any:
        """fn(items) -> (result, whether to save)"""
        with self._lock:
            items = self._load()
            result, save = fn(items)
            if save:
                self._save(items)
            return result


class ReviewCards:
    def __init__(self, state_dir: str | Path, points: StuckPointStore, clock: Any, *, room: Any = None, curriculum: Any = None, boards: Any = None,
                 on_save: Callable[[], None] | None = None, publish: Callable[[str, dict[str, Any]], Any] | None = None,
                 links: Any = None) -> None:  # fmt: skip
        """room: core.study_room.StudyRoom; curriculum: CurriculumService; boards: core.board.store.BoardStore; links:
        core.topic_links.TopicLinks. Each may be missing."""
        self.links = links
        self.points, self.clock, self.room, self.curriculum, self.boards, self._publish = points, clock, room, curriculum, boards, publish
        self.store = CardStore(Path(state_dir) / "review_cards.json", points, clock.now, on_save)

    # --- adding -----------------------------------------------------------------------------------------------------------------

    def _last_board(self) -> tuple[datetime, dict[str, Any]] | None:
        """The latest question or hint on any board that is not one of a match."""
        best: tuple[float, dict[str, Any]] | None = None
        try:
            files = sorted(((p.stat().st_mtime, p) for p in self.boards.root.glob("*.json")), reverse=True) if self.boards else []
        except OSError:
            files = []
        for saved, path in files:
            if best and saved * 1000 < best[0]:      # nothing in it can be later
                break
            doc = self.boards.load(path.stem)
            if doc is None or str(doc.get("key")).startswith("match"):
                continue
            times = [s["t"] for s in doc.get("steps") or [] if s.get("kind") in ("ask", "hint") and isinstance(s.get("t"), int | float)]
            if times and (best is None or max(times) > best[0]):
                best = max(times), doc
        if best is None or (content := from_board(best[1], best[0])) is None:
            return None
        return datetime.fromtimestamp(best[0] / 1000, UTC), content

    def _last(self) -> dict[str, Any] | None:
        point, board = next(iter(self.points.list(limit=1)), None), self._last_board()
        if point is None:
            return board[1] if board else None
        ts = _time(point.get("ts"))
        return board[1] if board and (ts is None or board[0] > ts) else from_point(point)

    def _content(self, body: dict[str, Any]) -> dict[str, Any] | Reply:
        match body.get("source"):
            case "last":
                return self._last() or (404, {"ok": False, "error": "No stuck points yet"})
            case "screenshot":
                p = self.points.get(body.get("id") or "")
                return from_point(p) if p else NOT_FOUND
            case "problem":
                cid, tid, pid = (body.get(k) for k in ("curriculum_id", "topic_id", "problem_id"))
                if self.curriculum is None or not all(isinstance(x, str) and x for x in (cid, tid, pid)):
                    return NOT_FOUND
                if self.curriculum.held(cid, tid, pid):
                    return 403, {"ok": False, "error": HELD}
                doc = self.curriculum.store.get(cid)
                return (doc and from_problem(doc, tid, pid)) or NOT_FOUND
            case "board":
                doc = self.boards.load(body.get("board_id")) if self.boards else None
                return (doc and from_board(doc, body.get("t"))) or NOT_FOUND
        return 400, {"ok": False, "error": "source must be screenshot, problem, board or last"}

    def add(self, body: dict[str, Any]) -> Reply:
        content = self._content(body)
        if isinstance(content, tuple):
            return content
        active = self.room.active() if self.room is not None else None
        session = active["id"] if active else None

        def put(items: list[dict[str, Any]]) -> tuple[tuple[dict[str, Any], bool], bool]:
            if old := next((x for x in items if x.get("ref") == content["ref"]), None):
                return (old, False), False
            items.append(self.store.make(content, session))
            return (items[-1], True), True

        card, added = self.store.change(put)
        if added:
            if session:
                self.room.add_cards(1, session)
            if self.links is not None:
                self.links.saved(card["ref"], source_topic(card))
            self._tell("added")
        return 200, {"ok": True, "added": added, "id": card["id"], "ref": card["ref"]}

    def import_anki(self, contents: list[dict[str, Any]]) -> int:
        """Adds the cards of core/anki_import.cards_of that are not in the list yet, in one save; returns how many. A card without a
        guid is the same as one with its note id. They were not made in the running study session, so they do not count for it."""

        def put(items: list[dict[str, Any]]) -> tuple[int, bool]:
            refs = {x.get("ref") for x in items}
            guids: dict[tuple[Any, Any], set[str]] = {}
            for x in items:
                if x.get("source") == "anki":
                    guids.setdefault((x["link"]["note_id"], x["link"]["cloze"]), set()).add(x["link"]["guid"])
            added = 0
            for content in contents:
                link = content["link"]
                known = guids.setdefault((link["note_id"], link["cloze"]), set())
                if content["ref"] in refs or "" in known or known and not link["guid"]:
                    continue
                items.append(self.store.make(content))
                refs.add(content["ref"])
                known.add(link["guid"])
                added += 1
            return added, added > 0

        added = self.store.change(put)
        if added:
            if self.links is not None:
                self.links.wake()
            self._tell("added")
        return added

    # --- reviewing --------------------------------------------------------------------------------------------------------------

    def _held(self, card: dict[str, Any]) -> bool:
        """While a match runs on a problem, its card and answer wait."""
        link = card.get("link") or {}
        return card["source"] == "problem" and self.curriculum is not None and self.curriculum.held(link["curriculum_id"], link["topic_id"], link["problem_id"])

    def _view(self, card: dict[str, Any], now: datetime) -> dict[str, Any]:
        link, live = card.get("link") or {}, None
        if card["source"] == "problem" and self.curriculum is not None:     # an answer that was saved after the card was made is on it too
            doc = self.curriculum.store.get(link["curriculum_id"])
            live = from_problem(doc, link["topic_id"], link["problem_id"]) if doc else None
            live = live or {"images": [], "answer_images": []}              # the problem is gone, and its pictures with it: the words stay
        after = fsrs.schedule(card, now)
        shown = {k: v for k, v in {**card, **(live or {})}.items() if k != "log"}
        return {**shown, "topic": self._topics()(card["ref"]), "intervals": {r: fsrs.words(datetime.fromisoformat(after[r]["due"]) - now) for r in fsrs.RATINGS}}

    def cards(self, query: dict[str, str] | None = None) -> dict[str, Any]:
        query, now = query or {}, self.clock.now()
        source, session = query.get("source") or "", query.get("session") or ""
        items = sorted((x for x in self.store.change(lambda all_: (list(all_), False)) if x.get("source") in SOURCES and _time(x.get("due"))),
                       key=lambda x: _time(x["due"]))  # fmt: skip
        due = [x for x in items if _time(x["due"]) <= now and not self._held(x)]
        counts = {"all": len(due), **{s: sum(x["source"] == s for x in due) for s in SOURCES}, "session": sum(x.get("session") == session for x in due) if session else 0}

        def wanted(x: dict[str, Any]) -> bool:
            return (not source or x["source"] == source) and (not session or x.get("session") == session)

        if query.get("id"):
            card = _find(items, query["id"])
            if card is None or self._held(card):
                return {"ok": False, "error": NOT_FOUND[1]["error"] if card is None else HELD, "counts": counts}
            return {"ok": True, "counts": counts, "card": self._view(card, now), "due": card in due, "next": None, "total": len(items)}
        first = next((x for x in due if wanted(x)), None)
        later = next((x["due"] for x in items if _time(x["due"]) > now and wanted(x)), None)
        return {"ok": True, "counts": counts, "card": self._view(first, now) if first else None, "next": later, "total": sum(map(wanted, items))}

    # --- by topic ---------------------------------------------------------------------------------------------------------------

    def _topics(self) -> Callable[[str], dict[str, str] | None]:
        return self.links.resolver() if self.links is not None else lambda _ref: None

    def _rows(self) -> list[dict[str, Any]]:
        """Every card in one line, the next one due first."""
        now, topic = self.clock.now(), self._topics()
        items = [x for x in self.store.list() if x.get("source") in SOURCES and _time(x.get("due"))]
        return [{"kind": "card", **{k: x.get(k) or "" for k in ("id", "ref", "source", "label", "question", "due")}, "is_due": _time(x["due"]) <= now,
                 "topic": topic(x["ref"])} for x in sorted(items, key=lambda x: _time(x["due"]))]  # fmt: skip

    def all_cards(self) -> dict[str, Any]:
        return {"ok": True, "cards": self._rows()}

    def topics(self, query: dict[str, str]) -> dict[str, Any]:
        """A question that became a card has the same ref, so it is there once, as the card."""
        rows, topic, out = self._rows(), self._topics(), {}
        there = {x["ref"] for x in rows}
        for p in self.points.list():
            if p.get("id") and (ref := f"stuck:{p['id']}") not in there:
                rows.append({"kind": "question", "id": p["id"], "ref": ref, "question": from_point(p)["question"], "ts": p.get("ts") or "", "topic": topic(ref)})
        for row in rows:
            at = row.pop("topic")
            if at is None or at["curriculum_id"] != query.get("curriculum_id"):
                continue
            own = out.setdefault(at["topic_id"], {"count": 0, "cards": 0, "questions": 0, "items": []})
            own["count"] += 1
            own[row["kind"] + "s"] += 1
            own["items"].append(row)
        return {"ok": True, "topics": out}

    def set_topic(self, body: dict[str, Any]) -> Reply:
        if "topic" not in body:
            return 400, {"ok": False, "error": "topic is missing; null clears it"}
        return self.links.assign(body.get("ref"), body["topic"])

    def refs(self) -> dict[str, Any]:
        return {"ok": True, "refs": self.store.change(lambda items: ([x.get("ref") for x in items], False))}

    def rate(self, body: dict[str, Any]) -> Reply:
        rating, now = body.get("rating"), self.clock.now()
        if isinstance(rating, bool) or rating not in fsrs.RATINGS:
            return 400, {"ok": False, "error": "rating must be 1, 2, 3 or 4"}

        def answer(items: list[dict[str, Any]]) -> tuple[Reply, bool]:
            card = _find(items, body.get("id"))
            if card is None:
                return NOT_FOUND, False
            if card["reps"] != body.get("reps") or _time(card["due"]) > now:
                return (409, {"ok": False, "error": "This card was answered already."}), False
            card.update(fsrs.schedule(card, now)[rating])
            card.setdefault("log", []).append([now.isoformat(), rating])
            return (200, {"ok": True, "due": card["due"], "state": card["state"]}), True

        out: Reply = self.store.change(answer)
        if out[0] == 200:
            self._tell("rated")
        return out

    # --- routes -----------------------------------------------------------------------------------------------------------------

    def _tell(self, what: str) -> None:
        if self._publish is not None:
            self._publish("review.cards", {"what": what})

    def register(self, hub: Any) -> ReviewCards:
        hub.on_get_query("api/review/cards", self.cards)
        hub.on_get("api/review/refs", self.refs)
        hub.on_get("api/review/list", self.all_cards)
        hub.on_get_query("api/review/topics", self.topics)
        if self.links is not None:
            hub.on("api/review/topic", self.set_topic)
        hub.on("api/review/add", self.add)
        hub.on("api/review/rate", self.rate)
        self._publish = self._publish or hub.publish
        return self
