"""The HTTP API of the topic lists, and the queue that finds resources in the background.

    GET    /api/curricula                                  {"curricula": [{id, subject, goal, stage, stats, ...}]}
    GET    /api/curriculum/<id>                            the whole curriculum
    POST   /api/curriculum/generate                        {"subject", "goal"?, "goal_detail"?, "scope"?, "scope_detail"?, "level"?, "enrich"?: bool, "model"?, "effort"?,
                                                            "uploads"?: [source_id]}  the user's own materials: source_routes.py
                                                           waits for stage 1; the models are those of GET /api/teaching-model
                                                           goal: job, exam, interview, interest or custom (needs goal_detail)
                                                           scope: broad, deep, fast or custom (without scope_detail the model decides)
    POST   /api/curriculum/<id>/progress                   {"topic_id", "mastery": "todo" | "learning" | "done"}
    POST   /api/curriculum/<id>/topics/<topic_id>/star     {"starred": bool}  the reason stays for when it is starred again
    POST   /api/curriculum/<id>/topics/<topic_id>/task     {"task_kind", "status"?: "in_progress", "problem_id"?}  opens a task, no credit
    POST   /api/curriculum/<id>/topics/<topic_id>/enrich   {"force"?: bool}  202 at once; the topic goes first in the queue
    POST   /api/curriculum/<id>/enrich                     every topic that has no resources yet, in the background
    DELETE /api/curriculum/<id>

Stage 2 answers at once: `resources_status` is `loading`, and SSE `curriculum_topic` {"id", "topic_id", "resources_status"}
says when a topic is finished. A topic that is done stays on disk and is not searched for again without "force".

After its resources a topic gets real problems, also in the background: problem_routes.py, with the previews, crops and answers.

Credit: a task is passed only by the teaching model's verdict on what the user wrote (tasks.py, `judged`), never by a request.
A passed task stays passed and counts once. SSE `curriculum_topic` with `tasks` and `credits_earned` says that one has changed.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.curriculum import importer, links, problems, tasks
from core.curriculum.assets import CROP_BODY, Assets, PdfCache
from core.curriculum.enrich import Searcher, enrich, keep_user
from core.curriculum.generate import skeleton
from core.curriculum.problem_routes import ProblemRoutes, Reader
from core.curriculum.schema import (
    MASTERY, MAX_REVIEWS, TASKS, CurriculumError, goal_of, goal_text, line, now, practice_id, scope_of, scope_text, star_of, stats, tasks_of,
)  # fmt: skip
from core.curriculum.source_routes import NOT_FOUND, Reply, SourceRoutes, _bad, _topic, shown
from core.curriculum.sources import BODY_LIMIT, SourceFiles
from core.curriculum.store import CurriculumStore
from core.llm.base import LLMError

WORKERS = 3
OFF_NOW: Reply = (403, {"ok": False, "error": "Off for this problem until the match ends."})      # COMPETITIVE
Job = tuple[str, str]
Models = Callable[[Any, Any], tuple[str, str, list[Any]]]


class CurriculumService(SourceRoutes, ProblemRoutes):
    def __init__(self, root: Path, clients: Callable[[], list[Any]], *, publish: Callable[[str, dict[str, Any]], Any] | None = None,
                 searcher: Searcher | None = None, check: Callable[[str], str] = links.check, workers: int = WORKERS,
                 log: Callable[[str], Any] = print, models: Models | None = None, reader: Reader = problems.read) -> None:  # fmt: skip
        """`clients()`: the teaching model in use now, then the ones behind it. `models(model, effort)`: the same for a model
        chosen for one list, with the names of what was chosen (None = the default); ValueError = there is no such model."""
        self.store = CurriculumStore(root)
        self.files = SourceFiles(root)
        self._matching: dict[str, dict[str, Any]] = {}
        self.cache, self.assets, self.reader = PdfCache(root), Assets(root), reader
        self._finding: dict[Job, str] = {}   # topic -> "loading", or "none" when the last search for problems found nothing
        self._searched: dict[Job, dict[str, Any]] = {}      # topic -> what that search did (problems.Found.status)
        self._writing: dict[Job, threading.Lock] = {}       # (curriculum, exercise, problem or PDF): what is made for it is made once
        self._phase: dict[Job, str] = {}     # (curriculum, problem) -> "searching" | "writing" while its answer is being made
        self._looked: dict[Job, str] = {}    # (curriculum, problem) -> how the online search for its solution ended (solutions.Online.outcome)
        self._copied: set[Job] = set()      # (curriculum, problem): its text was asked for in the background
        self.clients, self.publish, self.check, self.log = clients, publish, check, log
        self.models = models
        self.searcher = searcher or Searcher()
        self.workers = workers
        self.guard: Any = None      # COMPETITIVE: core.competitive.guard.Guard, while a match may run on one of these problems
        self._queue: deque[Job] = deque()
        self._active: set[Job] = set()       # waiting or running
        self._running = 0
        self._lock = threading.Lock()
        self._generating = threading.Lock()

    def register(self, hub: Any) -> CurriculumService:
        hub.on_get("api/curricula", self.overview)
        hub.on_tree("api/curriculum", self.handle)
        hub.on_files("api/curriculum", lambda parts: None if self._off("GET", parts) else self.source_file(parts) or self.problem_file(parts))
        hub.allow_body(importer.ROUTE, importer.LIMIT + importer.FORM_OVERHEAD)
        hub.allow_body("api/curriculum/uploads", BODY_LIMIT)      # these two routes take files; the others keep the small limit
        hub.allow_body("api/curriculum/crops", CROP_BODY)
        self.files.sweep()
        if self.publish is None:
            self.publish = hub.publish
        return self

    # --- routes ---------------------------------------------------------------------------------------------------------

    def held(self, cid: str, tid: str, pid: str = "") -> bool:
        """COMPETITIVE: a match runs on this problem (without `pid`: on one of the topic's), so its answer, source and marking are off."""
        return self.guard is not None and self.guard.problem(cid, tid, pid)

    def _off(self, method: str, parts: list[str]) -> bool:
        """Is this request for the answer or the printed source of a problem a match runs on?"""
        if self.guard is None:
            return False
        match parts:
            case [cid, "topics", tid, "problems", pid, ("answer" | "view" | "text" | "image" | "solution"), *_] | [cid, "topics", tid, "practice", pid, "answer"]:
                return self.held(cid, tid, pid)
            case [cid, "answers", aid] if method == "GET":
                answer = next((a for a in (self.store.get(cid) or {}).get("answers") or [] if a["id"] == aid), None)
                return answer is not None and self.held(cid, answer["topic_id"], answer["problem_id"] or "-")
        return False

    def handle(self, method: str, parts: list[str], body: dict[str, Any]) -> Reply:
        if self._off(method, parts):
            return OFF_NOW
        match method, parts:
            case "GET", [cid]:
                doc = self.store.get(cid)
                return (200, self._view(doc)) if doc else NOT_FOUND
            case "DELETE", [cid]:
                return self.delete(cid)
            case "POST", ["import"]:
                try:
                    doc = importer.normalize(body)
                except CurriculumError as exc:
                    return _bad(str(exc))
                self._set_stage(doc)
                self.store.add(doc)
                return 200, {"ok": True, "id": doc["id"], "title": doc["subject"], "topic_count": len(doc["topics"]), "curriculum": self._view(doc)}
            case "POST", ["generate"]:
                return self.generate(body)
            case "POST", [cid, "progress"]:
                return self.progress(cid, body)
            case "POST", [cid, "topics", tid, "star"]:
                return self.star(cid, tid, body)
            case "POST", [cid, "enrich"]:
                return self.enrich_all(cid)
            case "POST", [cid, "topics", tid, "task"]:
                return self.open_task(cid, tid, body)
            case "POST", [cid, "topics", tid, "enrich"]:
                return self.enrich_topic(cid, tid, body.get("force") is True)
        return self.handle_problems(method, parts, body) or self.handle_sources(method, parts, body)

    def overview(self) -> dict[str, Any]:
        keys = ("id", "subject", "goal", "goal_detail", "scope", "scope_detail", "level", "created_at", "updated_at", "stage")
        docs = [self._view(d) for d in self.store.all()]
        return {"ok": True, "curricula": [{**{k: d.get(k) for k in keys}, "stats": stats(d)} for d in docs]}

    def generate(self, body: dict[str, Any]) -> Reply:
        subject, level = line(body.get("subject"), 120), line(body.get("level"), 400)
        goal, detail = goal_of(body.get("goal"), body.get("goal_detail"))
        scope, scope_detail = scope_of(body.get("scope"), body.get("scope_detail"))
        if not subject:
            return _bad("subject required")
        if goal == "custom" and not detail:
            return _bad("goal_detail required")
        chosen: dict[str, Any] = {}
        if self.models is not None:
            try:
                model, effort, clients = self.models(body.get("model"), body.get("effort"))
            except ValueError as exc:
                return _bad(str(exc))
            chosen = {"generation_model": model, "generation_effort": effort}
        else:
            clients = self.clients()
        if not self._generating.acquire(blocking=False):
            return _bad("another list is being written", 409)
        try:
            if not clients:
                return _bad("no teaching model", 503)
            doc, repairs = skeleton(clients, subject, goal, level, detail, scope, scope_detail)
        except (LLMError, CurriculumError) as exc:
            self.log(f"curriculum: no list ({exc if isinstance(exc, CurriculumError) else type(exc).__name__})")
            return _bad("the list could not be written", 502)
        finally:
            self._generating.release()
        doc = self.store.add({**doc, **chosen})
        self.files.clear(doc["id"])        # left over when a list with this id was taken away by hand
        self.clear_problems(doc["id"])
        self.log(f"curriculum: {doc['id']}, {len(doc['topics'])} topics, repaired {repairs}"
                 + (f", asked {chosen['generation_model']} {chosen['generation_effort']}" if chosen else ""))
        if body.get("uploads"):
            self.add_sources(doc["id"], body["uploads"])
            self.match_sources(doc["id"])        # in the background: the list can be read meanwhile
        if body.get("enrich") is True:
            self.enrich_all(doc["id"])
        return 200, self._view(self.store.get(doc["id"]) or doc)

    def progress(self, cid: str, body: dict[str, Any]) -> Reply:
        tid, mastery = body.get("topic_id"), body.get("mastery")
        if mastery not in MASTERY:
            return _bad("mastery must be todo, learning or done")
        return self._change(cid, tid, {"mastery": mastery})

    def star(self, cid: str, tid: str, body: dict[str, Any]) -> Reply:
        starred = body.get("starred")
        if not isinstance(starred, bool):
            return _bad("starred must be true or false")
        return self._change(cid, tid, {"starred": starred})

    def delete(self, cid: str) -> Reply:
        if not self.store.delete(cid):
            return NOT_FOUND
        self.files.clear(cid)
        self.clear_problems(cid)
        with self._lock:
            self._matching.pop(cid, None)
            waiting = [j for j in self._queue if j[0] == cid]
            for job in waiting:
                self._queue.remove(job)
                self._active.discard(job)
        return 200, {"ok": True, "id": cid}

    # --- the tasks of a topic ---------------------------------------------------------------------------------------------

    def open_task(self, cid: str, tid: str, body: dict[str, Any]) -> Reply:
        """The user begins a task. A request can do no more than that: passing one takes a graded answer (`judged`)."""
        kind, pid, extra = body.get("task_kind"), body.get("problem_id") or "", set(body) - {"task_kind", "status", "problem_id"}
        if kind not in TASKS:
            return _bad("task_kind must be tutorial, feynman or problem_set")
        if extra:
            return _bad(f"not accepted: {', '.join(sorted(extra))}")
        if body.get("status", "in_progress") != "in_progress":
            return _bad("a task is passed only by a graded answer in the chat", 403)
        if kind == "problem_set" and self.held(cid, tid, pid):
            return OFF_NOW
        info = self.task_info(cid, tid, kind, pid)
        if info is None:
            return NOT_FOUND
        if kind == "problem_set" and not info.get("problems") and not info.get("exercises"):
            return _bad("this topic has no exercises yet", 409)
        if pid:
            self._change(cid, tid, lambda t: pid not in (t.get("marking") or []) and (t.update(marking=[*(t.get("marking") or []), pid]) or True))
        return self._set_task(cid, tid, kind, {"status": "in_progress"})

    def opened(self, cid: str, tid: str, kind: str, pid: str = "") -> bool:
        """The task, or this one problem of the set, was opened in the chat before and is not passed."""
        topic = _topic(self.store.get(cid) or {"topics": []}, tid)
        return topic is not None and (pid in (topic.get("marking") or []) if pid else tasks_of(topic)[kind]["status"] == "in_progress")

    def task_info(self, cid: str, tid: str, kind: str, pid: str = "") -> dict[str, Any] | None:
        """What the teaching model has to know about a task, or about one problem of the set; None when it is not there (any more)."""
        doc = self.store.get(cid)
        topic = next((t for t in doc["topics"] if t["id"] == tid), None) if doc else None
        if doc is None or topic is None or kind not in TASKS:
            return None
        info = {"task": tasks.NAMES[kind], "topic": topic["title"], "covers": topic["summary"], "part_of": doc["subject"],
                **{k: v for k, v in (("goal", goal_text(doc)), ("level", line(doc.get("level"), 400)), ("scope", scope_text(doc))) if v}}  # fmt: skip
        if kind == "tutorial" and (earlier := self.earlier(topic)):
            info["earlier_work"] = earlier
        if kind != "problem_set":
            return None if pid else info
        self.copy_later(cid, tid, [p for p in topic.get("problems") or [] if not pid or p["id"] == pid])
        if pid:
            one = [p for p in topic.get("problems") or [] if p["id"] == pid]
            text = next((x for x in topic["practice_prompts"] if practice_id(x) == pid), None)
            if one:
                return {**info, "problems": self.grading(cid, doc, {**topic, "problems": one})}
            return {**info, "exercises": [text]} if text else None
        real = self.grading(cid, doc, topic)
        return {**info, "problems": real, "practice": topic["practice_prompts"]} if real else {**info, "exercises": topic["practice_prompts"]}

    @staticmethod
    def earlier(topic: dict[str, Any]) -> list[dict[str, Any]]:
        """What the marked work on this topic showed, for the tutorial that comes after it: the last verdict on each piece, newest last."""
        words = {practice_id(x): x for x in topic["practice_prompts"]} | {p["id"]: p.get("title") or p.get("statement") or "" for p in topic.get("problems") or []}
        last: dict[tuple[str, str], dict[str, Any]] = {}
        for r in topic.get("reviews") or []:
            if isinstance(r, dict) and r.get("task") in TASKS and r.get("task") != "tutorial":
                last.pop((r["task"], r.get("problem_id") or ""), None)
                last[r["task"], r.get("problem_id") or ""] = r
        return [{"task": tasks.NAMES[kind], **({"problem": line(words[pid], 300)} if words.get(pid) else {}), "result": r.get("result"),
                 "what_it_showed": line(r.get("note"), 600)} for (kind, pid), r in last.items()]  # fmt: skip

    def judged(self, task: tasks.ActiveTask, verdict: tasks.Verdict, notes: str = "") -> bool:
        """The verdict on an answer of the user, from the dialogue loop or the board. Only "pass" gives credit, and one problem is not the
        set; every verdict on the work itself is kept for the tutorial. `notes`: the marking in more words than the verdict."""
        if verdict.result in ("pass", "retry"):
            entry = {"task": task.kind, "result": verdict.result, "note": line(" ".join(x for x in (verdict.reason, notes) if x), 600),
                     "problem_id": task.problem_id, "at": now()}  # fmt: skip
            self._change(task.curriculum_id, task.topic_id,
                         lambda t: t.update(reviews=[*(t.get("reviews") or []), entry][-MAX_REVIEWS:]) or True)  # fmt: skip
        if verdict.result != "pass" or task.problem_id:
            return False
        code, out = self._set_task(task.curriculum_id, task.topic_id, task.kind, {"status": "passed", "passed_at": now(), "note": verdict.reason})
        if code == 200:
            self.log(f"curriculum: {task.topic_id}: {task.kind} passed, {out['stats']['credits_earned']} cr in all")
        return code == 200

    def _set_task(self, cid: str, tid: str, kind: str, values: dict[str, Any]) -> Reply:
        """What is passed stays as it is: no second credit, and opening it again takes nothing away."""
        def change(topic: dict[str, Any]) -> bool:
            own = tasks_of(topic)
            if own[kind]["status"] in ("passed", values["status"]):
                return False
            topic["tasks"] = {**own, kind: values}
            topic["tasks"] = tasks_of(topic)
            return True

        code, out = self._change(cid, tid, change)
        if code == 200 and self.publish is not None:
            self.publish("curriculum_topic", {"id": cid, "topic_id": tid, "resources_status": out["topic"]["resources_status"],
                                              "tasks": out["topic"]["tasks"], "credits_earned": out["stats"]["credits_earned"]})  # fmt: skip
        return code, out

    def _change(self, cid: str, tid: Any, values: dict[str, Any] | Callable[[dict[str, Any]], bool]) -> Reply:
        """`values` for the topic, or a function that changes it and says whether there is something to save."""
        def change(doc: dict[str, Any]) -> bool:
            topic = next((t for t in doc["topics"] if t["id"] == tid), None)
            if topic is None:
                return False
            if callable(values):
                if not values(topic):
                    return False
            else:
                own = topic["resources"]       # as saved now: the user may have added something while a search ran
                topic.update(values)
                if "resources" in values:
                    topic["resources"] = keep_user(own, values["resources"])
            self._set_stage(doc)
            return True

        doc = self.store.update(cid, change)
        topic = next((t for t in doc["topics"] if t["id"] == tid), None) if doc else None
        if doc is None or topic is None:
            return NOT_FOUND
        view = self._view(doc)
        return 200, {"ok": True, "topic": next(t for t in view["topics"] if t["id"] == tid), "stage": view["stage"], "stats": stats(view)}

    # --- stage 2 --------------------------------------------------------------------------------------------------------

    def _view(self, doc: dict[str, Any]) -> dict[str, Any]:
        """As it is now. `loading` is never written to disk, so a core that stops leaves the topic `pending`."""
        with self._lock:
            active = {tid for cid, tid in self._active if cid == doc["id"]}
            matching = self._matching.get(doc["id"])
            finding = {tid: state for (cid, tid), state in self._finding.items() if cid == doc["id"]}
        self.view_problems(doc, finding)
        for tid, pid in self.guard.sources(doc["id"]) if self.guard is not None else ():
            for p in next((t["problems"] + t["practice"] for t in doc["topics"] if t["id"] == tid), []):
                if p["id"] == pid:      # the page shows it, but not where it is from or that it has an answer
                    p.update(match=True, answer_id="", **({"source_title": "The source opens after the match.", "url": "", "page": None, "problem_no": "", "source_id": "", "kind": "web",
                                                           "license_note": "", "solution_url": "", "solution_page": None, "official": False} if "url" in p else {}))  # fmt: skip
            doc["answers"] = [a for a in doc["answers"] if (a["topic_id"], a["problem_id"]) != (tid, pid)]
        if matching:
            doc["matching"] = matching
        if doc.get("sources"):
            doc["sources"] = [shown(s) for s in doc["sources"]]
        for t in doc["topics"]:
            t["tasks"] = tasks_of(t)
            t.update(star_of(t))
            if t["id"] in active:
                t["resources_status"] = "loading"
        self._set_stage(doc)
        return doc

    @staticmethod
    def _set_stage(doc: dict[str, Any]) -> None:
        states = {t["resources_status"] for t in doc["topics"]}
        doc["stage"] = "enriching" if "loading" in states else "ready" if states <= {"done", "error"} else "skeleton"

    def enrich_topic(self, cid: str, tid: str, force: bool = False) -> Reply:
        doc = self.store.get(cid)
        topic = next((t for t in doc["topics"] if t["id"] == tid), None) if doc else None
        if topic is None:
            return NOT_FOUND
        if topic["resources_status"] == "done" and not force:
            return self._change(cid, tid, {})
        self._enqueue([(cid, tid)], first=True)
        code, out = self._change(cid, tid, {})
        return (202, out) if code == 200 else (code, out)

    def enrich_all(self, cid: str) -> Reply:
        doc = self.store.get(cid)
        if doc is None:
            return NOT_FOUND
        jobs = [(cid, t["id"]) for t in doc["topics"] if t["resources_status"] != "done"]
        self._enqueue(jobs)
        return 202, {"ok": True, "queued": len(jobs)}

    def _enqueue(self, jobs: list[Job], first: bool = False) -> None:
        with self._lock:
            for job in jobs:
                if job not in self._active:
                    self._active.add(job)
                    (self._queue.appendleft if first else self._queue.append)(job)
                elif first and job in self._queue:      # already waiting: it moves to the front
                    self._queue.remove(job)
                    self._queue.appendleft(job)
            # a topic the user is waiting for may start one worker more than a batch gets
            start = min(self.workers + first - self._running, len(self._queue))
            for _ in range(max(0, start)):
                self._running += 1
                threading.Thread(target=self._work, daemon=True, name="curriculum").start()

    def _work(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._running -= 1
                    return
                job = self._queue.popleft()
            result: dict[str, Any] = {"resources_status": "error"}
            try:
                result = self._enrich(*job) or result
            except (LLMError, CurriculumError) as exc:
                self.log(f"curriculum: {job[1]}: {exc if isinstance(exc, CurriculumError) else type(exc).__name__}")
            except Exception as exc:  # noqa: BLE001 - the next topic still gets its turn
                self.log(f"curriculum: {job[1]}: {type(exc).__name__}")
            searches = result.get("problem_searches")
            if not searches:     # those of an earlier run stay
                result.pop("problem_searches", None)
            else:                # said before the topic is shown as finished
                with self._lock:
                    self._finding[job] = "loading"
            try:
                self._change(*job, result)       # nothing happens when the list was deleted meanwhile
            except OSError as exc:
                self.log(f"curriculum: {job[1]} not saved ({type(exc).__name__})")
            finally:
                with self._lock:
                    self._active.discard(job)
            if self.publish is not None:
                self.publish("curriculum_topic", {"id": job[0], "topic_id": job[1], "resources_status": result["resources_status"]})
            if searches:         # the resources can be read meanwhile
                self.find_problems(*job)

    def _clients_of(self, doc: dict[str, Any]) -> list[Any]:
        """The model this list was made with plans and picks; the web search itself has its own (claude_search.py)."""
        if self.models is not None and doc.get("generation_model"):
            try:
                return self.models(doc["generation_model"], doc.get("generation_effort"))[2]
            except ValueError:       # no longer offered
                pass
        return self.clients()

    def _enrich(self, cid: str, tid: str) -> dict[str, Any] | None:
        doc = self.store.get(cid)
        topic = next((t for t in doc["topics"] if t["id"] == tid), None) if doc else None
        if doc is None or topic is None:
            return None
        out = enrich(doc, topic, self._clients_of(doc), self.searcher, self.check)
        self.log(f"curriculum: {tid}: {out['metrics']}")
        return {"resources_status": "done", "resources": out["resources"], "practice_prompts": out["practice_prompts"],
                "problem_searches": out.get("problem_searches") or []}
