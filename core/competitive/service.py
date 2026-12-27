"""Routes and life of the matches (ui/competitive.js). Everything runs on this Mac: "people" are the pages that carry a player id of their own,
so a second browser profile can join; another machine can come later behind the same routes.

    GET  api/competitive/lobby?player&topic&mode     topics, the record the system would assign, the arena, the stakes, how many matches were played
    GET  api/competitive/home?player                 the one line for Home
    GET  api/competitive/invite?code&player          who is in, and who wants it rated
    GET  api/competitive/match?id&player&others=1    a running match; without `others` only how many there are, never their hand-ins
    GET  api/competitive/replay?id&player            a closed one, with source, answers and marks
    GET  api/competitive/matches?player              for Footprints
    GET  api/competitive/file/<match>/<player>/<name>   an upload (or <id>-p<n>.png, a page of a PDF) or a drawn page
    POST api/competitive/start       {player, topic, mode, problem_id?}           against the past record the system assigns
    POST api/competitive/invite      {player, topic, mode, problem_id?, name?}    -> code
    POST api/competitive/join        {player, code, name?}
    POST api/competitive/rated       {player, code, on}     a match with friends is rated only when everyone has said yes before it starts
    POST api/competitive/begin       {player, code}
    POST api/competitive/seat        {player, topic, mode, on, name?}
    POST api/competitive/handin      {player, match, part, lines, picture?}       the last one of a part counts, with its time
    POST api/competitive/upload      {player, match, name, type, data}
    POST api/competitive/upload-delete {player, match, file}
    POST api/competitive/finish      {player, match}        the match closes early when everyone here has finished
    POST api/competitive/remark      {player, match}        marks what could not be marked
    POST api/competitive/dispute     {player, match, part, note}
    POST api/competitive/record      {player, match, on}    offer the own attempt as a past record, or take it back
    POST api/competitive/next        {player, match}        another problem on the slip

SSE `compete` {"match" | "invite" | "arena", "what"} says that something is to be read again; it has nothing about the work of anyone.
"""

from __future__ import annotations

import base64
import binascii
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from core.competitive import algebra, papers, scoring, uploads
from core.competitive.guard import OFF, Guard
from core.competitive.marking import compare, mark
from core.competitive.store import ID, PLAYER, Store, new_code, new_id
from core.curriculum.schema import CurriculumError
from core.llm.base import LLMError

Reply = tuple[int, dict[str, Any]]
Task = Callable[[Callable[[], None]], Any]
MODES = ("sprint", "deep")
MAX_PICTURE = 6_000_000
MAX_LINES, MAX_LINE = 200, 1000
SWEEP_S = 2.0
LATE_MIN = 10          # an arena that could not open on time opens this much later at most
POSTS = ("start", "invite", "join", "rated", "begin", "seat", "handin", "upload", "finish", "remark", "dispute", "record", "next")


def _bad(why: str, code: int = 400) -> Reply:
    return code, {"ok": False, "error": why}


def _thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="amadeus-competitive", daemon=True).start()


class CompetitiveService:
    def __init__(self, root: Path, cfg: Any, clients: Callable[[], list[Any]], *, curricula: Any = None, tz: Callable[[], tzinfo | None] = lambda: None,
                 now: Callable[[], float] = time.time, run: Task = _thread, solve: algebra.Solve | None = None, pages: Callable[[Path], int] = uploads.pdf_pages,
                 judges: Callable[[], list[Any]] | None = None, log: Callable[[str], Any] = print) -> None:  # fmt: skip
        """`clients()`: the models that prepare and mark, the best first; `judges()`: the quick ones for the guard. `curricula`: the
        CurriculumService the topics and real problems are read from. `run` does a long piece of work beside the request."""
        self.store, self.cfg, self.clients, self.curricula, self.tz, self.now = Store(root), cfg, clients, curricula, tz, now
        self.run, self.solve, self.pages, self.log = run, solve, pages, log
        self.publish: Callable[[str, dict[str, Any]], Any] | None = None
        self.guard = Guard(self._running, judges or clients, log)
        self._lock = threading.RLock()
        self._live: dict[str, dict[str, Any]] = {}          # the matches that are not closed
        self._stop = threading.Event()
        self._opening: set[str] = set()                     # arenas whose rooms are being made
        for doc in self.store.matches():
            if doc["state"] == "live":
                self._live[doc["id"]] = doc
            elif doc["state"] == "marking":                 # the core was stopped meanwhile
                self.run(lambda mid=doc["id"]: self._mark(mid))

    def register(self, hub: Any) -> CompetitiveService:
        for name in POSTS:
            hub.on(f"api/competitive/{name}", self._safe(getattr(self, name)))
        hub.on("api/competitive/upload-delete", self._safe(self.upload_delete))
        for name in ("lobby", "home", "match", "replay", "matches"):
            hub.on_get_query(f"api/competitive/{name}", self._read(getattr(self, f"get_{name}")))
        hub.on_get_query("api/competitive/invite", self._read(self.get_invite))
        hub.on_files("api/competitive/file", self.file)
        hub.allow_body("api/competitive/upload", self.cfg.max_upload_bytes * 4 // 3 + 64 * 1024)
        hub.allow_body("api/competitive/handin", MAX_PICTURE + 512 * 1024)
        self.publish = hub.publish
        threading.Thread(target=self._sweeper, name="amadeus-competitive-clock", daemon=True).start()
        return self

    def close(self) -> None:
        self._stop.set()

    def _sweeper(self) -> None:
        while not self._stop.wait(SWEEP_S):
            try:
                self.sweep()
            except Exception as exc:  # noqa: BLE001 - the next round tries again
                self.log(f"competitive: clock ({type(exc).__name__})")

    def _safe(self, fn: Callable[[dict[str, Any]], Reply]) -> Callable[[dict[str, Any]], Reply]:
        def call(body: dict[str, Any]) -> Reply:
            if not isinstance(body.get("player"), str) or not PLAYER.fullmatch(body["player"]):
                return _bad("player required")
            self.sweep()
            return fn(body)

        return call

    def _read(self, fn: Callable[[dict[str, str]], Reply]) -> Callable[[dict[str, str]], dict[str, Any]]:
        def call(query: dict[str, str]) -> dict[str, Any]:
            if not PLAYER.fullmatch(query.get("player", "")):
                return _bad("player required")[1]
            self.sweep()
            return fn(query)[1]

        return call

    def _say(self, what: str, **where: Any) -> None:
        if self.publish is not None:
            self.publish("compete", {"what": what, **where})

    # --- what runs now, for the guard ----------------------------------------------------------------------------------------------
    def _phase(self, doc: dict[str, Any]) -> str:
        return "learn" if self.now() < doc["started"] + doc["learn_s"] else "solve"

    def _running(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{"id": d["id"], "phase": self._phase(d), "paper": d["paper"], "board": f"match/{d['id']}"} for d in self._live.values()]

    def sweep(self) -> None:
        """Closes what has run out, and opens the arena when it is time."""
        now = self.now()
        with self._lock:
            over = [d["id"] for d in self._live.values() if now >= d["started"] + d["length_s"] + self.cfg.upload_grace_seconds]
        for mid in over:
            self._close(mid)
        self._arena_opens()

    # --- people ----------------------------------------------------------------------------------------------------------------------
    def _rating(self, player: str) -> float:
        return float((self.store.file("players").get(player) or {}).get("rating", self.cfg.default_rating))

    def _name(self, body: dict[str, Any]) -> str:
        """The name others see: asked for only where others are."""
        given = uploads.clean_name(body.get("name"))[:40]
        if given:
            self.store.change("players", lambda d: d.setdefault(body["player"], {}).update(name=given))
        return given or (self.store.file("players").get(body["player"]) or {}).get("name", "")

    # --- topics and papers ------------------------------------------------------------------------------------------------------------
    def _topics(self) -> list[dict[str, str]]:
        """Every topic of the user's curricula, and those of the papers that come with the app when they are not among them."""
        out: list[dict[str, str]] = []
        if self.curricula is not None:
            for doc in self.curricula.store.all():
                out += [{"id": f"{doc['id']}/{t['id']}", "title": t["title"], "of": doc["subject"]} for t in doc["topics"]]
        have = {t["id"].split("/")[1] for t in out}
        return [{"id": f"-/{p['topic']}", "title": p["title"], "of": ""} for p in papers.BUILT_IN if p["topic"] not in have] + out

    def _topic(self, raw: Any) -> dict[str, str] | None:
        return next((t for t in self._topics() if t["id"] == raw), None)

    def _known(self, tid: str, mode: str) -> list[dict[str, Any]]:
        """The papers of a topic that are ready: those that come with the app, then those made before."""
        own = [{**p, "rating": p["rating"] or self.cfg.default_rating} for p in papers.BUILT_IN]
        return [p for p in [*own, *self.store.all("papers")] if p["topic"] == tid and p["mode"] == mode]

    def _seen(self, player: str) -> set[str]:
        return {d["paper"]["id"] for d in self.store.matches() if any(p["id"] == player for p in d["players"])}

    def _source(self, topic: str, pid: str) -> tuple[dict[str, Any], str, str] | None:
        """(where it is from, its text, its answer) of a real problem of the topic, else of an exercise a model wrote."""
        cid, tid = topic.split("/", 1)
        doc = self.curricula.store.get(cid) if self.curricula is not None and cid != "-" else None
        t = next((x for x in doc["topics"] if x["id"] == tid), None) if doc else None
        if doc is None or t is None:
            return None
        from core.curriculum.schema import practice_id

        ids = {"curriculum_id": cid, "topic_id": tid}
        rows = [p for p in t.get("problems") or [] if pid in ("", p["id"])]
        for raw, p in zip(rows, self.curricula.grading(cid, doc, {**t, "problems": rows}) if rows else [], strict=False):
            ref = p.get("reference_answer") or {}
            if len(p["statement"] or "") > 20:
                return ({"kind": "problem", "title": f"{p['title']}, {p['source']}", "note": "", "url": p["url"], "page": p["page"], "problem_id": raw["id"], **ids}, p["statement"],
                        "\n".join(str(ref[k]) for k in ("note", "text_of_that_page") if ref.get(k)))  # fmt: skip
        text = next((x for x in t["practice_prompts"] if pid in ("", practice_id(x))), None)
        return ({"kind": "practice", "title": "A practice exercise of this topic", "note": "An AI wrote this exercise; it has no published source.", "url": "", "page": None,
                 "problem_id": practice_id(text), **ids}, text, "") if text else None  # fmt: skip

    def _paper(self, topic: dict[str, str], mode: str, players: list[str], pid: str = "") -> dict[str, Any]:
        """A problem none of these people has had in a match: one that is ready, else a new one. CurriculumError when there is none."""
        tid = topic["id"].split("/", 1)[1]
        seen = set().union(*(self._seen(p) for p in players))
        known = [p for p in self._known(tid, mode) if not pid or p["source"]["problem_id"] == pid]
        fresh = next((p for p in known if p["id"] not in seen), None)
        if fresh is not None:
            return fresh
        found = self._source(topic["id"], pid)
        if found is not None:
            source, text, answer = found
            says = "Adapted from a source problem." if source["kind"] == "problem" else "Adapted from a practice exercise an AI wrote."
            try:
                return self.store.put("papers", papers.adapt(self.clients(), topic["title"], text, answer, topic=tid, mode=mode, rating=self.cfg.default_rating, source=source,
                                                             adapted=says, solve=self.solve))  # fmt: skip
            except (LLMError, CurriculumError) as exc:
                self.log(f"competitive: no paper for {tid} ({exc if isinstance(exc, CurriculumError) else type(exc).__name__})")
        if known:                  # better one they have had than none
            return known[0]
        raise CurriculumError("no problem could be prepared for this topic")

    # --- past records -------------------------------------------------------------------------------------------------------------------
    def _records(self, tid: str, mode: str, player: str) -> list[dict[str, Any]]:
        """What the system may assign to this person, the nearest rating first: attempts of other people, offered by them. The samples only
        as long as nobody has offered one."""
        real = [r for r in self.store.all("records") if r["topic"] == tid and r["mode"] == mode and r["owner"] != player]
        met = {d["record"]["id"] for d in self.store.matches() if d["record"] and any(p["id"] == player for p in d["players"])}
        mine = self._rating(player)
        new = sorted((r for r in real if r["id"] not in met), key=lambda r: abs(r["rating"] - mine))
        return new or [r for r in papers.samples() if r["topic"] == tid and r["mode"] == mode and not real]

    def _paper_by(self, pid: str) -> dict[str, Any] | None:
        for p in papers.BUILT_IN:
            if p["id"] == pid:
                return {**p, "rating": p["rating"] or self.cfg.default_rating}
        return self.store.get("papers", pid)

    def _how(self, paper: dict[str, Any], ghost: bool) -> dict[str, Any]:
        c = self.cfg
        return {"paper_rating": paper["rating"], "k": c.elo_k, "paper_weight": c.default_paper_weight, "opponent_weight": c.ghost_rating_weight if ghost else 1.0,
                "ceiling_offset": c.room_rating_ceiling_offset}  # fmt: skip

    # --- the lobby ------------------------------------------------------------------------------------------------------------------------
    def _length(self, mode: str) -> tuple[int, int]:
        """(the whole match, the learning at its start) in seconds."""
        c = self.cfg
        return (c.sprint_minutes * 60, 0) if mode == "sprint" else (c.deep_minutes * 60, c.learn_minutes * 60)

    def get_lobby(self, q: dict[str, str]) -> Reply:
        topics, player = self._topics(), q["player"]
        first = f"/{papers.BUILT_IN[0]['topic']}"
        topic = self._topic(q.get("topic")) or next((t for t in topics if t["id"].endswith(first)), topics[0])
        mode = q.get("mode") if q.get("mode") in MODES else "sprint"
        tid, rating = topic["id"].split("/", 1)[1], self._rating(player)
        record, paper = next(iter(self._records(tid, mode, player)), None), None
        out: dict[str, Any] = {"ok": True, "topics": topics, "topic": topic, "mode": mode, "now": self.now(), "rating": round(rating), "arena": self._arena(topic["id"], mode, player),
                               "minutes": {m: [x // 60 for x in self._length(m)] for m in MODES}, "record": None, "live": self._mine(player),
                               "played": sum(d["state"] != "live" and any(p["id"] == player for p in d["players"]) for d in self.store.matches())}  # fmt: skip
        if record is not None:
            paper = self._paper_by(record["paper"])
        if record is not None and paper is not None:
            out["record"] = {"date": record["date"], "rating": round(record["rating"]), "sample": bool(record.get("sample")),
                             "stakes": scoring.stakes(rating, record["rating"], **self._how(paper, True))}  # fmt: skip
        paper = paper or next(iter(self._known(tid, mode)), None)
        out["paper"] = {"rating": round(paper["rating"]), "ceiling": round(paper["rating"] + self.cfg.room_rating_ceiling_offset)} if paper else None
        return 200, out

    def _mine(self, player: str) -> str:
        with self._lock:
            return next((d["id"] for d in self._live.values() if any(p["id"] == player and not p["finished"] for p in d["players"])), "")

    def get_home(self, q: dict[str, str]) -> Reply:
        """The topic of the seat this person holds, else the one most people have a seat for, else that of the lobby."""
        seats = self.store.file("arena").get("seats") or []
        own = next((s for s in seats if s["player"] == q["player"] and s["day"] == self._day()), None)
        count: dict[str, int] = {}
        for s in seats:
            if s["day"] == self._day():
                count[s["topic"]] = count.get(s["topic"], 0) + 1
        topic = self._topic(own["topic"] if own else max(count, key=count.__getitem__, default=None)) or self.get_lobby(q)[1]["topic"]
        title = papers.BUILT_IN[0]["title"] if topic["id"].endswith("/" + papers.BUILT_IN[0]["topic"]) else topic["title"]
        at, today = self._opens(), self._local().date()
        return 200, {"ok": True, "topic": topic["id"], "live": self._mine(q["player"]),
                     "line": f"{title}, open arena {'' if at.date() == today else 'tomorrow '}at {self.cfg.arena_time_hhmm}"}  # fmt: skip

    def _asked(self, body: dict[str, Any]) -> tuple[dict[str, str], str, str] | Reply:
        topic, mode, pid = self._topic(body.get("topic")), body.get("mode"), body.get("problem_id") or ""
        if topic is None:
            return _bad("no such topic", 404)
        if mode not in MODES or not isinstance(pid, str) or len(pid) > 80:
            return _bad("mode must be sprint or deep")
        if self._mine(body["player"]):
            return _bad("You are in a match already.", 409)
        return topic, mode, pid

    def start(self, body: dict[str, Any]) -> Reply:
        """Against a past record. Its paper is the one of the record: the same problem, or it would be no match."""
        got = self._asked(body)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        topic, mode, _pid = got  # type: ignore[misc]
        record = next(iter(self._records(topic["id"].split("/", 1)[1], mode, body["player"])), None)
        paper = self._paper_by(record["paper"]) if record else None
        if record is None or paper is None:
            return _bad("There is no past record for this topic yet.", 409)
        doc = self._begin("record", topic, mode, paper, [{"id": body["player"], "name": ""}], rated=not record.get("sample"), record=record)
        return 200, {"ok": True, "match": doc["id"]}

    def _begin(self, kind: str, topic: dict[str, str], mode: str, paper: dict[str, Any], people: list[dict[str, str]], *, rated: bool, record: dict[str, Any] | None = None) -> dict[str, Any]:
        length, learn = self._length(mode)
        doc = {"id": new_id(), "kind": kind, "mode": mode, "topic": topic, "paper": paper, "rated": rated, "state": "live", "started": self.now(), "length_s": length, "learn_s": learn,
               "record": record, "closed": None, "disputes": [], "pages": {},
               "players": [{"id": p["id"], "name": p.get("name") or "", "rating": self._rating(p["id"]), "handins": {}, "log": [], "files": [], "finished": False, "parts": None,
                            "score": None, "after": None} for p in people]}  # fmt: skip
        with self._lock:
            self.store.save_match(doc)
            self._live[doc["id"]] = doc
        self._say("started", match=doc["id"])
        self._refresh(doc)
        self.log(f"competitive: {kind} match, {mode}, {len(people)} here, {'rated' if rated else 'not rated'}")
        return doc

    def _refresh(self, doc: dict[str, Any]) -> None:
        """The curriculum page shows View answer and Get marked as they are now."""
        s = doc["paper"]["source"]
        if s.get("problem_id") and self.publish is not None:
            self.publish("curriculum_topic", {"id": s["curriculum_id"], "topic_id": s["topic_id"]})

    # --- with classmates --------------------------------------------------------------------------------------------------------------------
    def invite(self, body: dict[str, Any]) -> Reply:
        got = self._asked(body)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        topic, mode, pid = got  # type: ignore[misc]
        doc = {"id": new_code(), "topic": topic, "mode": mode, "problem_id": pid, "made": self.now(), "state": "open", "match": "", "error": "",
               "players": [{"id": body["player"], "name": self._name(body), "rated": False}]}  # fmt: skip
        self.store.put("invites", doc)
        return 200, {"ok": True, "code": doc["id"], "link": f"#compete/invite/{doc['id']}"}

    def _invite(self, doc: dict[str, Any], player: str) -> dict[str, Any]:
        mine = any(p["id"] == player for p in doc["players"])
        return {"ok": True, "code": doc["id"], "topic": doc["topic"], "mode": doc["mode"], "state": doc["state"], "error": doc["error"], "match": doc["match"] if mine else "",
                "joined": mine, "full": len(doc["players"]) >= 3, "rated": all(p["rated"] for p in doc["players"]) and len(doc["players"]) > 1,
                "players": [{"name": p["name"] or f"Player {i}", "you": p["id"] == player, "rated": p["rated"]} for i, p in enumerate(doc["players"], 1)]}  # fmt: skip

    def get_invite(self, q: dict[str, str]) -> Reply:
        doc = self.store.get("invites", q.get("code"))
        return (200, self._invite(doc, q["player"])) if doc else _bad("This invitation does not exist.", 404)

    def _on_invite(self, body: dict[str, Any], change: Callable[[dict[str, Any], dict[str, Any] | None], Reply | None]) -> Reply:
        with self._lock:
            doc = self.store.get("invites", body.get("code"))
            if doc is None:
                return _bad("This invitation does not exist.", 404)
            if doc["state"] != "open":
                return _bad("This match has started already.", 409)
            me = next((p for p in doc["players"] if p["id"] == body["player"]), None)
            if (no := change(doc, me)) is not None:
                return no
            self.store.put("invites", doc)
        self._say("changed", invite=doc["id"])
        return 200, self._invite(doc, body["player"])

    def join(self, body: dict[str, Any]) -> Reply:
        def change(doc: dict[str, Any], me: dict[str, Any] | None) -> Reply | None:
            if me is not None:
                me["name"] = self._name(body)
            elif len(doc["players"]) >= 3:
                return _bad("Three people are in this match already.", 409)
            else:
                doc["players"].append({"id": body["player"], "name": self._name(body), "rated": False})
            return None

        return self._on_invite(body, change)

    def rated(self, body: dict[str, Any]) -> Reply:
        def change(_doc: dict[str, Any], me: dict[str, Any] | None) -> Reply | None:
            if me is None or not isinstance(body.get("on"), bool):
                return _bad("join first, then on: true or false")
            me["rated"] = body["on"]
            return None

        return self._on_invite(body, change)

    def begin(self, body: dict[str, Any]) -> Reply:
        """Starts for everyone who has joined. Rated only if each of them has said so by now."""
        def change(doc: dict[str, Any], me: dict[str, Any] | None) -> Reply | None:
            if me is None or len(doc["players"]) < 2:
                return _bad("Somebody has to open the link first.", 409)
            if any(self._mine(p["id"]) for p in doc["players"]):
                return _bad("Somebody is in another match.", 409)
            doc |= {"state": "preparing", "error": ""}
            return None

        code, out = self._on_invite(body, change)
        if code == 200:
            self.run(lambda: self._start_invite(body["code"]))
        doc = self.store.get("invites", body.get("code"))
        return (code, self._invite(doc, body["player"])) if code == 200 and doc else (code, out)

    def _start_invite(self, code: str) -> None:
        doc = self.store.get("invites", code)
        if doc is None:
            return
        try:
            paper = self._paper(doc["topic"], doc["mode"], [p["id"] for p in doc["players"]], doc["problem_id"])
            m = self._begin("friend", doc["topic"], doc["mode"], paper, doc["players"], rated=all(p["rated"] for p in doc["players"]))
            doc |= {"state": "started", "match": m["id"]}
        except Exception as exc:  # noqa: BLE001 - the page says it, and they can try again
            self.log(f"competitive: match not started ({type(exc).__name__})")
            doc |= {"state": "open", "error": "No problem could be prepared for this topic. Try again, or choose another topic."}
        self.store.put("invites", doc)
        self._say("changed", invite=code)

    # --- the open arena --------------------------------------------------------------------------------------------------------------------------
    def _local(self) -> datetime:
        return datetime.fromtimestamp(self.now(), self.tz())

    def _opens(self) -> datetime:
        """The next opening, today or tomorrow."""
        now = self._local()
        h, m = map(int, self.cfg.arena_time_hhmm.split(":"))
        at = now.replace(hour=h, minute=m, second=0, microsecond=0)
        return at if now < at else at + timedelta(days=1)

    def _day(self) -> str:
        return self._opens().date().isoformat()

    def _arena(self, topic: str, mode: str, player: str) -> dict[str, Any]:
        doc, at = self.store.file("arena"), self._opens()
        here = [s for s in doc.get("seats") or [] if (s["day"], s["topic"], s["mode"]) == (self._day(), topic, mode)]
        last = (doc.get("last") or {}).get(player) or {}
        return {"at": at.timestamp(), "time": self.cfg.arena_time_hhmm, "today": at.date() == self._local().date(), "seats": len(here), "held": any(s["player"] == player for s in here),
                "last": last if self.now() - last.get("t", 0) < 3600 else None}  # fmt: skip

    def seat(self, body: dict[str, Any]) -> Reply:
        topic, mode, on, name = self._topic(body.get("topic")), body.get("mode"), body.get("on"), self._name(body)
        if topic is None or mode not in MODES or not isinstance(on, bool):
            return _bad("topic, mode and on required")

        def change(doc: dict[str, Any]) -> None:       # one seat for each person and evening
            day = self._day()
            seats = [s for s in doc.get("seats") or [] if s["day"] >= self._local().date().isoformat() and not (s["player"] == body["player"] and s["day"] == day)]
            doc["seats"] = [*seats, {"player": body["player"], "name": name, "day": day, "topic": topic["id"], "mode": mode}] if on else seats

        self.store.change("arena", change)
        self._say("changed", arena=True)
        return 200, {"ok": True, "arena": self._arena(topic["id"], mode, body["player"])}

    def _arena_opens(self) -> None:
        """Everyone with a seat whose time has come goes into a room. Who is alone is told so; nobody and nothing takes the empty places."""
        doc, day = self.store.file("arena"), self._day()
        if not any(s["day"] < day for s in doc.get("seats") or []):
            return
        with self._lock:
            due: dict[tuple[str, str, str], list[dict[str, Any]]] = {}

            def take(d: dict[str, Any]) -> None:
                last = self._opens() - timedelta(days=1)
                for s in [s for s in d.get("seats") or [] if s["day"] < day]:
                    if s["day"] == last.date().isoformat() and self._local() - last < timedelta(minutes=LATE_MIN):     # else this Mac was off at the time
                        due.setdefault((s["day"], s["topic"], s["mode"]), []).append(s)
                d["seats"] = [s for s in d.get("seats") or [] if s["day"] >= day]

            self.store.change("arena", take)
        for (_day, topic, mode), seats in due.items():
            self.run(lambda topic=topic, mode=mode, seats=seats: self._open_rooms(topic, mode, seats))

    def _open_rooms(self, tid: str, mode: str, seats: list[dict[str, Any]]) -> None:
        topic = self._topic(tid)
        free = [s for s in seats if not self._mine(s["player"])]
        told: dict[str, dict[str, Any]] = {s["player"]: {"t": self.now(), "what": "empty", "topic": tid, "mode": mode} for s in seats}
        for room in scoring.rooms(free) if topic else []:
            try:
                paper = self._paper(topic, mode, [s["player"] for s in room])
                m = self._begin("arena", topic, mode, paper, [{"id": s["player"], "name": s["name"]} for s in room], rated=True)
                for s in room:
                    told[s["player"]] |= {"what": "match", "match": m["id"]}
            except Exception as exc:  # noqa: BLE001
                self.log(f"competitive: a room was not opened ({type(exc).__name__})")
                for s in room:
                    told[s["player"]]["what"] = "failed"
        self.store.change("arena", lambda d: d.setdefault("last", {}).update(told))
        self._say("opened", arena=True)

    # --- a running match -------------------------------------------------------------------------------------------------------------------------
    def _me(self, mid: Any, player: Any) -> tuple[dict[str, Any], dict[str, Any]] | None:
        with self._lock:
            doc = self._live.get(mid) if isinstance(mid, str) else None
        doc = doc or self.store.match(mid)
        me = next((p for p in doc["players"] if p["id"] == player), None) if doc else None
        return (doc, me) if doc is not None and me is not None else None

    def get_match(self, q: dict[str, str]) -> Reply:
        got = self._me(q.get("id"), q["player"])
        if got is None:
            return _bad("no such match", 404)
        doc, me = got
        if doc["state"] != "live":
            return 200, {"ok": True, "id": doc["id"], "mode": doc["mode"], "state": doc["state"], "topic": doc["topic"]}
        t, learning, record = self.now() - doc["started"], self._phase(doc) == "learn", doc["record"]
        others = [p for p in doc["players"] if p is not me]
        out = {"ok": True, "id": doc["id"], "mode": doc["mode"], "state": "live", "topic": doc["topic"], "kind": doc["kind"], "rated": doc["rated"], "elapsed_s": round(t, 1),
               "length_s": doc["length_s"], "learn_s": doc["learn_s"], "phase": "learn" if learning else "solve", "paper": papers.public(doc["paper"], closed=False, hidden=learning),
               "off": OFF, "board": f"match/{doc['id']}/{doc['players'].index(me)}", "finished": me["finished"],
               "me": {"log": [x["at"] for x in me["log"]], "handed": {k: h["at"] for k, h in me["handins"].items()},
                      "files": [{k: f[k] for k in ("id", "name", "kind", "pages", "part")} for f in me["files"]]},
               "others": len(others) + bool(record), "past_record": bool(record), "sample": bool(record and record.get("sample"))}  # fmt: skip
        if q.get("others") == "1":            # only after "Show ...": when, never which part, and of a record nothing beyond this minute
            out["rows"] = [{"name": p["name"] or "Classmate", "live": True, "log": [x["at"] for x in p["log"]]} for p in others]
            if record:
                out["rows"].append({"name": "Past record", "live": False, "log": sorted(p["at"] for p in record["parts"] if p["at"] <= t)})
        return 200, out

    def _playing(self, body: dict[str, Any], grace: bool = False) -> tuple[dict[str, Any], dict[str, Any]] | Reply:
        got = self._me(body.get("match"), body["player"])
        if got is None:
            return _bad("no such match", 404)
        end = got[0]["started"] + got[0]["length_s"] + (self.cfg.upload_grace_seconds if grace else 0)
        return got if got[0]["state"] == "live" and self.now() < end else _bad("The match has ended.", 409)

    def handin(self, body: dict[str, Any]) -> Reply:
        got = self._playing(body)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        doc, me = got
        part = next((p for p in doc["paper"]["parts"] if p["label"] == body.get("part")), None)
        if part is None or self._phase(doc) == "learn":
            return _bad("no such part" if part is None else "The problem has not opened yet.", 409)
        if me["finished"]:
            return _bad("You have finished this match.", 409)
        lines = [x.strip()[:MAX_LINE] for x in body["lines"] if isinstance(x, str) and x.strip()][:MAX_LINES] if isinstance(body.get("lines"), list) else []
        picture, raw = body.get("picture"), b""
        if picture:
            try:
                raw = base64.b64decode(picture, validate=True) if isinstance(picture, str) and len(picture) <= MAX_PICTURE else b""
            except (binascii.Error, ValueError):
                raw = b""
            if not raw.startswith(b"\xff\xd8\xff"):
                return _bad("picture must be a JPEG")
        files = [f for f in me["files"] if f["part"] in ("", part["label"])]
        if not lines and not raw and not files:
            return _bad("There is nothing on the page yet.")
        with self._lock:
            if doc["state"] != "live":
                return _bad("The match has ended.", 409)
            at, name = round(self.now() - doc["started"], 1), ""
            if raw:
                name = f"{new_id()}.jpg"
                folder = self.store.root / doc["id"] / "hand"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / name).write_bytes(raw)
                if old := (me["handins"].get(part["label"]) or {}).get("picture"):
                    (folder / old).unlink(missing_ok=True)
            for f in files:
                f["part"] = part["label"]
            me["handins"][part["label"]] = {"at": at, "lines": lines, "picture": name}
            me["log"].append({"at": at, "part": part["label"]})
            self.store.save_match(doc)
        self._say("handin", match=doc["id"])
        return 200, {"ok": True, "part": part["label"], "at": at}        # nothing about right or wrong, to anyone

    def upload(self, body: dict[str, Any]) -> Reply:
        got = self._playing(body, grace=True)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        doc, me = got
        if len(me["files"]) >= uploads.MAX_FILES:
            return _bad(f"At most {uploads.MAX_FILES} files can be handed in.", 409)
        folder = self.store.root / doc["id"] / "uploads"
        try:
            up = uploads.add(folder, body.get("name"), body.get("type"), body.get("data"), max_bytes=self.cfg.max_upload_bytes, max_pages=self.cfg.max_upload_pages, pages=self.pages)
        except uploads.UploadError as exc:
            return _bad(str(exc), 422)
        with self._lock:
            if doc["state"] != "live":
                uploads.remove(folder, up)
                return _bad("The match has ended.", 409)
            me["files"].append(up)
            self.store.save_match(doc)
        return 200, {"ok": True, "file": {k: up[k] for k in ("id", "name", "kind", "pages", "part")}}

    def upload_delete(self, body: dict[str, Any]) -> Reply:
        got = self._playing(body, grace=True)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        doc, me = got
        with self._lock:
            up = next((f for f in me["files"] if f["id"] == body.get("file")), None)
            if up is None or doc["state"] != "live":
                return _bad("no such file", 404)
            me["files"].remove(up)
            uploads.remove(self.store.root / doc["id"] / "uploads", up)
            self.store.save_match(doc)
        return 200, {"ok": True}

    def file(self, parts: list[str]) -> tuple[Path, str, str | None] | None:
        """The own files while the match runs, everyone's after it. Only names this core has given reach the disk."""
        if len(parts) != 3 or not ID.fullmatch(parts[0]) or not PLAYER.fullmatch(parts[1]):
            return None
        got = self._me(parts[0], parts[1])
        if got is None:
            return None
        doc, me = got
        folder, name = self.store.root / doc["id"], parts[2]
        for p in [me] if doc["state"] == "live" else doc["players"]:
            for h in p["handins"].values():
                if name == h["picture"] and name:
                    return folder / "hand" / name, "image/jpeg", None
            for f in p["files"]:
                if name == f"{f['id']}.{f['kind']}":
                    return uploads.path_of(folder / "uploads", f), uploads.TYPES[f["kind"]], None
                for n in range(1, f["pages"] + 1):
                    if f["kind"] == "pdf" and name == f"{f['id']}-p{n}.png":
                        path = uploads.page_png(folder / "uploads", f, n)
                        return (path, "image/png", None) if path else None
        return None

    # --- the end ------------------------------------------------------------------------------------------------------------------------------------
    def finish(self, body: dict[str, Any]) -> Reply:
        got = self._playing(body)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        doc, me = got
        with self._lock:
            me["finished"] = True
            self.store.save_match(doc)
            all_done = all(p["finished"] for p in doc["players"])
        if all_done:
            self._close(doc["id"])
        return 200, {"ok": True, "closed": all_done}

    def _close(self, mid: str) -> None:
        with self._lock:
            doc = self._live.pop(mid, None)
            if doc is None:
                return
            doc |= {"state": "marking", "closed": self.now()}
            self.store.save_match(doc)
        self._say("closed", match=mid)
        self._refresh(doc)
        self.run(lambda: self._mark(mid))

    def _mark(self, mid: str) -> None:
        """Marks, scores, ratings and the notes between the solutions. Safe to run again: marks that are there stay."""
        doc = self.store.match(mid)
        if doc is None:
            return
        clients, paper, record, folder = self.clients(), doc["paper"], doc["record"], self.store.root / mid
        how = {"length_s": doc["length_s"], "cap": self.cfg.time_bonus_cap}
        for p in doc["players"]:
            if p["parts"] is None or any(x["marks"] is None for x in p["parts"]):
                had = {x["label"]: x for x in p["parts"] or [] if x["marks"] is not None}
                todo = {**paper, "parts": [x for x in paper["parts"] if x["label"] not in had]}
                new = {x["label"]: x for x in mark(clients, todo, p["handins"], p["files"], folder, solve=self.solve, log=self.log)}
                p["parts"] = [{**had, **new}[x["label"]] for x in paper["parts"]]
                p["score"] = scoring.score(p["parts"], **how)
        others: list[dict[str, Any]] = []
        if record is not None:
            by = {x["part"]: x for x in record["parts"]}
            rows = [{"label": x["label"], "of": x["marks"], "marks": by[x["label"]]["marks"] if x["label"] in by else 0, "at": by[x["label"]]["at"] if x["label"] in by else None,
                     "steps": by[x["label"]]["steps"] if x["label"] in by else [], "note": by[x["label"]]["note"] if x["label"] in by else "Not handed in.", "slip": ""} for x in paper["parts"]]  # fmt: skip
            others = [{"id": "", "name": "Past record", "rating": record["rating"], "parts": rows, "score": scoring.score(rows, **how)}]
            doc["record_result"] = {k: others[0][k] for k in ("parts", "score")}
        everyone = [*doc["players"], *others]
        for i, p in enumerate(doc["players"]):
            for j, x in enumerate(everyone):
                if x is not p and not (doc["pages"].get(f"{i}-{j}") or {}).get("written"):
                    doc["pages"][f"{i}-{j}"] = compare(clients, paper, p["parts"], x["parts"], self.log)
        if all(p["score"]["total"] is not None for p in everyone) and not doc.get("settled"):
            doc["settled"] = True
            for p in doc["players"]:
                against = [(x["rating"], scoring.result(p["score"]["total"], x["score"]["total"])) for x in everyone if x is not p]
                move = scoring.change(p["rating"], against, rated=doc["rated"], **self._how(paper, record is not None))
                p["after"] = p["rating"] + move
                if doc["rated"]:       # added to the rating of now: another match may have ended meanwhile
                    base = self._rating(p["id"])
                    self.store.change("players", lambda d, p=p, base=base, move=move: d.setdefault(p["id"], {}).update(rating=round(base + move, 2)))
        doc["state"] = "done"
        self.store.save_match(doc)
        self._say("marked", match=mid)

    def remark(self, body: dict[str, Any]) -> Reply:
        got = self._me(body.get("match"), body["player"])
        if got is None or got[0]["state"] == "live":
            return _bad("no such match", 404)
        doc, _me = got
        with self._lock:
            doc = self.store.match(doc["id"]) or doc
            if doc["state"] == "marking":
                return 200, {"ok": True}
            doc["state"] = "marking"
            self.store.save_match(doc)
        self.run(lambda: self._mark(doc["id"]))
        return 200, {"ok": True}

    # --- the replay -------------------------------------------------------------------------------------------------------------------------------------
    def _why(self, doc: dict[str, Any], me: dict[str, Any], others: list[dict[str, Any]]) -> list[str]:
        c, out = self.cfg, []
        if me["after"] is None:
            return ["Your rating stays as it is until every part has been marked."]
        if not doc["rated"]:
            why = "A sample record changes no rating." if (doc["record"] or {}).get("sample") else "This match was not rated."
            return [why, f"Time counts only on parts with full marks, and adds at most {c.time_bonus_cap:g}."]
        who = " and ".join(f"{'The past record' if doc['record'] else x['name']} was rated {round(x['rating']):,}" for x in others)
        out.append(f"{who}, and this paper counts {c.default_paper_weight:g} times." + (" A past record counts half." if doc["record"] and c.ghost_rating_weight == 0.5 else ""))
        if len(others) > 1:
            out.append("With three people the change is the average over the two pairs.")
        top = doc["paper"]["rating"] + c.room_rating_ceiling_offset
        if me["after"] > me["rating"] and me["after"] >= top or me["after"] == me["rating"] >= top:
            out.append(f"This paper cannot lift anyone above {round(top):,}.")
        return [*out, f"Time counts only on parts with full marks, and adds at most {c.time_bonus_cap:g}."]

    def get_replay(self, q: dict[str, str]) -> Reply:
        got = self._me(q.get("id"), q["player"])
        if got is None:
            return _bad("no such match", 404)
        doc, me = got
        if doc["state"] == "live":
            return _bad("The match has not ended.", 409)
        out = {"ok": True, "id": doc["id"], "state": doc["state"], "mode": doc["mode"], "topic": doc["topic"], "closed": doc["closed"], "paper": papers.public(doc["paper"], closed=True)}
        if doc["state"] != "done":
            return 200, out

        def side(p: dict[str, Any], name: str) -> dict[str, Any]:
            hand = p.get("handins") or {}
            return {"name": name, "score": p["score"], "parts": [{**{k: x.get(k) for k in ("label", "of", "marks", "at", "steps", "note")}, "picture": (hand.get(x["label"]) or {}).get("picture", ""),
                                                                  "files": [{k: f[k] for k in ("id", "name", "kind", "pages")} for f in p.get("files") or [] if f["part"] == x["label"]]} for x in p["parts"]]}  # fmt: skip

        at = doc["players"].index(me)
        others = [(i, {**p, "name": p["name"] or "Classmate"}) for i, p in enumerate(doc["players"]) if p is not me]
        if doc["record"]:
            others.append((len(doc["players"]), {"name": "Past record", "rating": doc["record"]["rating"], **doc["record_result"]}))
        slip = next((p["slip"] for p in me["parts"] if p.get("slip")), "")
        mine = self._record_of(doc["id"], me["id"])
        return 200, {**out, "you": side(me, "You"), "others": [{**side(p, p["name"]), "page": doc["pages"].get(f"{at}-{i}")} for i, p in others], "rated": doc["rated"],
                     "rating": {"from": round(me["rating"]), "to": round(me["after"] if me["after"] is not None else me["rating"]), "why": self._why(doc, me, [p for _, p in others])},
                     "record": {"date": doc["record"]["date"], "sample": bool(doc["record"].get("sample"))} if doc["record"] else None, "slip": slip,
                     "loose": [f["name"] for f in me["files"] if not f["part"]], "offered": mine is not None, "can_offer": all(p["marks"] is not None for p in me["parts"]),
                     "disputes": [{"part": d["part"], "note": d["note"]} for d in doc["disputes"] if d["player"] == at]}  # fmt: skip

    def get_matches(self, q: dict[str, str]) -> Reply:
        rows = [(d, next(p for p in d["players"] if p["id"] == q["player"])) for d in self.store.matches() if d["state"] != "live" and any(p["id"] == q["player"] for p in d["players"])]
        return 200, {"ok": True, "live": self._mine(q["player"]), "matches": [
            {"id": d["id"], "topic": d["topic"]["title"], "mode": d["mode"], "closed": d["closed"], "state": d["state"],
             "against": ["a past record"] if d["record"] else [p["name"] or "a classmate" for p in d["players"] if p is not me]} for d, me in rows[:100]]}  # fmt: skip

    def _closed(self, body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | Reply:
        got = self._me(body.get("match"), body["player"])
        return got if got is not None and got[0]["state"] == "done" else _bad("no such finished match", 404)

    def dispute(self, body: dict[str, Any]) -> Reply:
        """Keeps the note. What it does to marks or a rating is not decided, so it changes neither."""
        got = self._closed(body)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        doc, me = got
        note = body["note"].strip()[:2000] if isinstance(body.get("note"), str) else ""
        if not note or body.get("part") not in [p["label"] for p in doc["paper"]["parts"]]:
            return _bad("part and note required")
        with self._lock:
            doc["disputes"].append({"player": doc["players"].index(me), "part": body["part"], "note": note, "t": self.now()})
            self.store.save_match(doc)
        return 200, {"ok": True}

    def _record_of(self, mid: str, player: str) -> dict[str, Any] | None:
        return next((r for r in self.store.all("records") if r["match"] == mid and r["owner"] == player), None)

    def record(self, body: dict[str, Any]) -> Reply:
        """Offers the own finished attempt as a past record, or takes it back. Without a name; the owner is kept only for taking it back."""
        got = self._closed(body)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        doc, me = got
        if not isinstance(body.get("on"), bool):
            return _bad("on must be true or false")
        with self._lock:
            have = self._record_of(doc["id"], me["id"])
            if not body["on"]:
                if have:
                    self.store.drop("records", have["id"])
                return 200, {"ok": True, "offered": False}
            if any(p["marks"] is None for p in me["parts"]):
                return _bad("An attempt with parts that were not marked cannot become a record.", 409)
            if have is None:
                if self._paper_by(doc["paper"]["id"]) is None:
                    self.store.put("papers", doc["paper"])
                self.store.put("records", {
                    "id": new_id(), "sample": False, "owner": me["id"], "match": doc["id"], "mode": doc["mode"], "topic": doc["paper"]["topic"], "paper": doc["paper"]["id"],
                    "rating": me["rating"], "date": datetime.fromtimestamp(doc["started"], self.tz()).date().isoformat(),
                    "parts": [{"part": p["label"], "at": p["at"], "marks": p["marks"], "steps": p["steps"], "note": p["note"]} for p in me["parts"] if p["at"] is not None]})  # fmt: skip
        return 200, {"ok": True, "offered": True}

    def next(self, body: dict[str, Any]) -> Reply:
        got = self._closed(body)
        if isinstance(got[0], int):
            return got  # type: ignore[return-value]
        doc, me = got
        slip = next((p["slip"] for p in me["parts"] if p.get("slip")), "") or doc["topic"]["title"]
        try:
            found = papers.next_problem(self.clients(), doc["paper"], slip)
        except (LLMError, CurriculumError):
            return _bad("No problem could be written. Try again.", 502)
        return 200, {"ok": True, "key": f"match-next/{doc['id']}/{new_id()}", "title": found["title"], "statement": found["statement"]}
