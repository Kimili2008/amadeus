"""Routes of the Open Board (ui/board.js).

    POST api/board/open    {"id"} or {"key", "statement", "title", "fresh"?}  -> the session, the timings; the tutor gets ready
    POST api/board/save    {"id", items, now, steps, ...}                      -> kept in <data_dir>/board
    POST api/board/tutor   {"id", "rid", "kind": "pause" | "ask", "image", "lines", ...}
    POST api/board/tutor   {"id", "rid", "kind": "turn", "phase": "begin" | "answer" | "said", ...}: the next turn of a Tutorial, on its board
    POST api/board/grade   {"id", "rid", "pages" | "file", "lines"}: Submit solution; the marking and the worked solution as parts
    POST api/board/render  {"id", "rid", "source", "error"}: the page could not set a formula; one corrected figure, or none
    POST api/board/cancel  {"id", "rid"}: that answer is not wanted any more; nothing of it is sent
    POST api/board/briefs  {"id", "stages": [{"n", "steps"}]}
    POST api/board/close   {"id"}: the workers end, the session stays
    GET  api/board/status  open boards and how long their workers took to get ready

The parts of an answer go out as SSE `board` events {"id", "rid", "kind", "value"} while it is written; the reply has all of them.
"""

from __future__ import annotations

import base64
import binascii
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.board import render as rd
from core.board import tutor as tt
from core.board.store import BoardStore
from core.board.warm import Lane, Tutor
from core.curriculum import submission, tasks

Reply = tuple[int, dict[str, Any]]
SAVE_BODY, TUTOR_BODY, MAX_IMAGE = 9 * 1024 * 1024, 2 * 1024 * 1024, 1_200_000
MAX_OPEN = 3            # boards with workers at the same time; the oldest one's end first


EMPTY: dict[str, Any] = {"line": None, "marks": [], "say": "", "plot": None, "notes": [], "renders": [], "pens": [], "verdict": None}


def _bad(why: str, code: int = 400) -> Reply:
    return code, {"ok": False, "error": why}


class BoardService:
    def __init__(self, root: Path, cfg: Any, make: Callable[[], Any], behind: Callable[[], list[Any]], *,
                 language: Callable[[], str] = lambda: "English", log: Callable[[str], Any] = print) -> None:  # fmt: skip
        self.store, self.cfg, self.make, self.behind, self.language, self.log = BoardStore(root), cfg, make, behind, language, log
        self.publish: Callable[[str, dict[str, Any]], Any] | None = None
        self.guard: Any = None      # COMPETITIVE: core.competitive.guard.Guard; while a match runs it holds hints and refuses its problem
        self.course: Any = None     # core.board.course.Course: the curriculum task a board belongs to
        self.make_marker: Callable[[], Any] | None = None       # a client with more time, for a whole solution; None = as for a question
        self._acks: dict[str, list[str]] = {}       # board -> what its tutor has not heard yet about its figures
        self._refused = 0           # figures of the chat's tool in a row that failed
        self._marking: set[str] = set()
        self._open: dict[str, Tutor] = {}
        self._lock = threading.Lock()

    def register(self, hub: Any) -> BoardService:
        for name in ("open", "save", "tutor", "grade", "render", "cancel", "briefs", "close"):
            hub.on(f"api/board/{name}", getattr(self, name))
        hub.on_get("api/board/status", self.status)
        hub.allow_body("api/board/save", SAVE_BODY)
        hub.allow_body("api/board/tutor", TUTOR_BODY)
        hub.allow_body("api/board/grade", submission.MAX_BODY)
        self.publish = hub.publish
        return self

    # --- sessions ------------------------------------------------------------------------------------------------------------
    def open(self, body: dict[str, Any]) -> Reply:
        sid, key = body.get("id"), body.get("key")
        doc = self.store.load(sid) if sid else None
        if sid and doc is None and not key:
            return _bad("no such board", 404)
        statement = body["statement"].strip()[:20000] if isinstance(body.get("statement"), str) else ""
        if doc is None:
            if not isinstance(key, str) or not key.strip() or len(key) > 300:
                return _bad("key required")
            doc = self.store.find(key) if body.get("fresh") is not True else None
            if doc is None:
                doc = self.store.create(key, statement, str(body.get("title") or "")[:200])
            elif statement and not doc.get("statement"):
                doc = self.store.save(doc["id"], {"statement": statement}) or doc
        if not (str(doc.get("key")).startswith("match/") and self._held(doc, "ask")):      # a board the tutor is off for needs no worker
            self._tutor(doc["id"])
            rd.warm()
        return 200, {"ok": True, "board": doc, "pause_s": self.cfg.pause_s, "prepare_s": self.cfg.prepare_s}

    def save(self, body: dict[str, Any]) -> Reply:
        try:
            doc = self.store.save(body.get("id"), body)
        except ValueError as exc:
            return _bad(f"not saved: {exc}")
        if doc is None:
            return _bad("no such board", 404)
        with self._lock:
            t = self._open.get(doc["id"])
        if t is not None:
            t.touch()
        return 200, {"ok": True, "updated": doc["updated"]}

    def close(self, body: dict[str, Any]) -> Reply:
        return 200, {"ok": True, "closed": self._end(body.get("id"))}

    def _end(self, sid: Any) -> bool:
        with self._lock:
            t = self._open.pop(sid, None) if isinstance(sid, str) else None
        if t is not None:
            t.close()
        return t is not None

    def close_all(self) -> None:
        for sid in list(self._open):
            self._end(sid)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"ok": True, "model": self.cfg.model, "open": {sid: t.status() for sid, t in self._open.items()}}

    def _tutor(self, sid: str) -> Tutor:
        """The workers of this board; they start now when there are none (first use, another language, or after a long rest)."""
        system = tt.SYSTEM.replace("LANGUAGE", self.language())
        with self._lock:
            old = self._open.get(sid)
            if old is not None and old.system == system:
                old.touch()
                return old
            t = Tutor(sid, system, self.make, self.behind, self.cfg.idle_s, self.log, self._end)
            self._open.pop(sid, None)
            self._open[sid] = t
            extra = [self._open.pop(k) for k in list(self._open)[: max(0, len(self._open) - MAX_OPEN)]]
        for x in [*extra, *([old] if old is not None else [])]:
            x.close()
        return t

    # --- the tutor -------------------------------------------------------------------------------------------------------------
    def _held(self, doc: dict[str, Any], kind: str, words: str = "", hand: bool = False) -> bool:
        return self.guard is not None and self.guard.board(doc, kind, words, hand)

    def tutor(self, body: dict[str, Any]) -> Reply:
        doc, rid, kind = self.store.load(body.get("id")), body.get("rid"), body.get("kind")
        if doc is None:
            return _bad("no such board", 404)
        if not isinstance(rid, str) or not 0 < len(rid) <= 40 or kind not in ("pause", "ask", "turn"):
            return _bad("rid and kind required")
        task = self.course.task(doc.get("key")) if self.course is not None else None
        info = self.course.info(task) if task is not None and (kind == "turn" or kind == "ask") else None
        phase = body.get("phase")
        if kind == "turn" and (info is None or task.kind != "tutorial" or phase not in tt.TURN_WHAT):
            return _bad("this board is no tutorial")
        said = body.get("statement")
        board = tt.read_board(body, said if isinstance(said, str) else doc.get("statement") or "")
        if (kind == "ask" or phase == "said") and not board["question"]:
            return _bad("question required")
        if kind == "pause" and not [x for x in board["lines"] if x["id"] not in board["blocked"]]:
            return 200, {"ok": True, "rid": rid, "line": None, "marks": [], "say": "", "plot": None, "shown": False}
        if self.guard is not None and self._held({**doc, "statement": board["statement"]}, "ask" if kind == "turn" else kind, "\n".join([board["question"], *(x["raw"] for x in board["lines"])]), any(not x["raw"] for x in board["lines"])):
            from core.competitive.guard import REFUSAL

            ask = kind != "pause"
            return 200, {"ok": True, "rid": rid, "line": None, "marks": [], "say": REFUSAL if ask else "", "plot": None, "shown": ask, "held": True}
        image = body.get("image")
        pictures: tuple[str, ...] = ()
        if image:
            try:
                raw = base64.b64decode(image, validate=True) if isinstance(image, str) and len(image) <= MAX_IMAGE else b""
            except (binascii.Error, ValueError):
                raw = b""
            if not raw.startswith(b"\xff\xd8\xff"):
                return _bad("image must be a small JPEG")
            pictures = (image,)
            try:
                self.store.picture(doc["id"], raw)
            except OSError as exc:
                self.log(f"board: picture not kept ({type(exc).__name__})")
        t0, first = time.monotonic(), []
        t, lane = self._tutor(doc["id"]), "hint" if kind == "pause" else "ask"
        t.current[lane] = rid

        def emit(name: str, value: Any) -> None:
            if t.current.get(lane) != rid:
                return
            if name in ("mark", "plot", "note", "render") and not first:
                first.append(round(time.monotonic() - t0, 2))
            self._send(doc["id"], rid, name, value)

        reader = tt.Reader(emit, pause=kind == "pause", need=self.cfg.hint_confidence, lines=tuple(x["id"] for x in board["lines"]),
                           blocked=tuple(board["blocked"]), log=self.log, rich=kind == "turn")  # fmt: skip
        if kind == "turn":
            text = tt.turn_text(board, phase, info, f"{tasks.HOW['tutorial']}\n{tasks.QUALITY}")
        elif kind == "ask":
            about = {k: info[k] for k in ("topic", "part_of", "goal", "level", "scope") if info.get(k)} if info else {}
            text = (tt.wrap_data("curriculum", about) + "\n" if about else "") + tt.ask_text(board)
        else:
            text = tt.pause_text(board)
        text = self._heard(doc["id"]) + text + f"\nWrite MARK, NOTE and SAY in {self.language()}."
        try:
            used = t.run(lane, text, pictures, reader.feed)
        except Exception as exc:  # noqa: BLE001 - what was already drawn stays; the page says so when there is nothing
            self.log(f"board: no answer ({type(exc).__name__})")
            if not (reader.ok and (reader.parts["marks"] or reader.parts["notes"])):
                return _bad("no answer", 502)
            used = {}
        parts = reader.end()
        wanted = t.current.get(lane) == rid
        if wanted and reader.ok:
            self._again(reader, lambda *a: t.run(lane, *a), emit)
        self._acks.setdefault(doc["id"], []).extend(reader.acks)
        shown = wanted and reader.ok and any(parts[k] for k in ("marks", "say", "plot", "notes", "renders"))
        if shown and kind == "turn" and parts["verdict"] and phase != "begin":
            self._judged(task, parts)
        why = "" if shown else f" ({'not wanted any more' if not wanted else reader.why or 'an empty answer'})"
        took = {"first_s": first[0] if first else None, "total_s": round(time.monotonic() - t0, 2)}
        self.log(f"board: {kind} {'shown' if shown else 'nothing shown'}{why}, first mark {took['first_s']} s, whole {took['total_s']} s, "
                 f"{'warm' if used.get('warm') else 'cold'} {used.get('model')}")  # fmt: skip
        if not shown:
            parts = dict(EMPTY)
        return 200, {"ok": True, "rid": rid, **parts, "shown": shown, "cancelled": not wanted, **took, **used}

    # --- figures (render.py) -----------------------------------------------------------------------------------------------------
    def _heard(self, sid: str) -> str:
        acks = self._acks.pop(sid, [])
        return tt.wrap_data("board_render", "\n".join(acks[-6:])) + "\n" if acks else ""

    def _again(self, reader: tt.Reader, run: Callable[..., Any], emit: Callable[[str, Any], Any]) -> None:
        """A figure that could not be drawn is asked for once more, with the reason; after that it is left out. The page is not told."""
        if not reader.failed:
            return
        second = tt.Reader(lambda *_: None, lines=reader.lines, log=self.log)
        try:
            run(tt.retry_text(*reader.failed[0]), (), second.feed)
        except Exception as exc:  # noqa: BLE001 - the rest of the answer stands
            self.log(f"board: no second figure ({type(exc).__name__})")
            return
        for out in second.end()["renders"][:1]:
            out["again"] = True         # the page does not ask for a third one
            reader.parts["renders"].append(out)
            reader.acks.append(rd.ack(out))
            emit("render", out)

    def render(self, body: dict[str, Any]) -> Reply:
        """The page checks a formula by setting it. One that KaTeX refuses comes back here once."""
        doc, source, error = self.store.load(body.get("id")), body.get("source"), body.get("error")
        if doc is None:
            return _bad("no such board", 404)
        if not isinstance(source, str) or not source.strip() or len(source) > rd.MAX_SOURCE:
            return _bad("source required")
        if self._held(doc, "ask"):
            return 200, {"ok": True, "render": None, "held": True}
        reader = tt.Reader(lambda *_: None, log=self.log)
        reader.failed.append((source, " ".join(str(error or "it could not be set").split())[:300]))
        t = self._tutor(doc["id"])
        self._again(reader, lambda *a: t.run("ask", *a), lambda *_: None)
        return 200, {"ok": True, "render": next(iter(reader.parts["renders"]), None)}

    def tool(self, args: dict[str, Any]) -> dict[str, Any]:
        """The chat model's `board_render`: the figure goes to the board that was used last. The answer is one short line, never the picture."""
        with self._lock:
            sid = next(reversed(self._open), None)
        doc = self.store.load(sid)
        if doc is None or self._held(doc, "ask") or str(doc.get("key")).startswith("match"):
            return {"ok": False, "error": "no board is open"}
        try:
            out = rd.render({"kind": args.get("kind"), "source": args.get("source")})
        except rd.RenderError as exc:
            self._refused += 1
            return {"ok": False, "error": str(exc) if self._refused % 2 else "it failed again; go on without the figure"}
        self._refused = 0
        self._send(sid, "tool", "render", {**out, "again": True})
        return {"ok": True, "ack": rd.ack(out)}

    # --- Submit solution ---------------------------------------------------------------------------------------------------------
    def _judged(self, task: tasks.ActiveTask, parts: dict[str, Any]) -> None:
        v = parts["verdict"]
        # the board has only key points; what was explained is in the spoken part
        marking = " ".join([*(row for n in parts["notes"] if n["part"] == "note" for row in n["rows"]), parts["say"]]).strip()
        try:
            self.course.judged(task, tasks.Verdict(v["result"], v["reason"]), marking)
        except Exception as exc:  # noqa: BLE001 - what stands on the board stays
            self.log(f"board: verdict not kept ({type(exc).__name__})")

    def grade(self, body: dict[str, Any]) -> Reply:
        """The work on a task is marked on its own board: nothing goes to the chat, and nothing of the student's is touched."""
        doc, rid = self.store.load(body.get("id")), body.get("rid")
        if doc is None:
            return _bad("no such board", 404)
        if not isinstance(rid, str) or not 0 < len(rid) <= 40:
            return _bad("rid required")
        task = self.course.task(doc.get("key")) if self.course is not None else None
        if task is None:
            return _bad("this board belongs to no task")
        if self.course.held(task) or self._held(doc, "ask"):
            return _bad("Off for this problem until the match ends.", 403)
        try:
            words, pictures = submission.read(body)
        except submission.UploadError as exc:
            return _bad(str(exc), 422)
        with self._lock:
            if doc["id"] in self._marking:
                return _bad("This work is being marked already.", 409)
            self._marking.add(doc["id"])
        lane = None
        try:
            code, out = self.course.open(task)
            if code != 200:
                return code, out
            info = self.course.info(task)
            if info is None:
                return _bad("not found", 404)
            said = body.get("statement")
            board = tt.read_board(body, said if isinstance(said, str) else doc.get("statement") or "")
            how = "\n".join([tasks.HOW[task.kind], *([tasks.ONE] if task.problem_id else []), tasks.QUALITY])
            reader = tt.Reader(lambda name, value: self._send(doc["id"], rid, name, value), lines=tuple(x["id"] for x in board["lines"]), log=self.log, rich=True)
            text = tt.grade_text(board, words, info, how) + f"\nWrite VERDICT, NOTE, SOLUTION and SAY in {self.language()}."
            t0 = time.monotonic()
            system = tt.SYSTEM.replace("LANGUAGE", self.language())
            # a lane of its own: the student can ask something meanwhile
            lane = Lane("marking", (self.make_marker or self.make)(), f"board {doc['id']} marking {rid}", system, self.behind, self.log)
            try:
                used = lane.run(text, tuple(pictures), reader.feed, 4000)
            except Exception as exc:  # noqa: BLE001
                self.log(f"board: not marked ({type(exc).__name__})")
                return _bad("no answer", 502)
            parts = reader.end()
            self._again(reader, lambda *a: lane.run(*a), lambda name, value: self._send(doc["id"], rid, name, value))
            if parts["verdict"] and parts["verdict"]["result"] != "off":
                self._judged(task, parts)
            took = round(time.monotonic() - t0, 2)
            self.log(f"board: marked in {took} s, {(parts['verdict'] or {}).get('result')}, {used.get('model')}")
            return 200, {"ok": True, "rid": rid, **parts, "shown": bool(parts["notes"] or parts["verdict"]), "total_s": took, "model": used.get("model")}
        finally:
            with self._lock:
                self._marking.discard(doc["id"])
            if lane is not None:
                lane.close()

    def cancel(self, body: dict[str, Any]) -> Reply:
        """The worker finishes on its own and stays warm; only its answer is dropped."""
        with self._lock:
            t = self._open.get(body.get("id")) if isinstance(body.get("id"), str) else None
        gone = [n for n, r in list(t.current.items()) if r == body.get("rid")] if t is not None else []
        for n in gone:
            t.current.pop(n, None)  # type: ignore[union-attr]
        return 200, {"ok": True, "cancelled": bool(gone)}

    def _send(self, sid: str, rid: str, kind: str, value: Any) -> None:
        if self.publish is not None:
            self.publish("board", {"id": sid, "rid": rid, "kind": kind, "value": value})

    def briefs(self, body: dict[str, Any]) -> Reply:
        doc = self.store.load(body.get("id"))
        if doc is None:
            return _bad("no such board", 404)
        stages = []
        for s in (body.get("stages") if isinstance(body.get("stages"), list) else [])[:12]:
            steps = [x.strip()[:300] for x in s.get("steps") or [] if isinstance(x, str) and x.strip()][:30] if isinstance(s, dict) else []
            if steps and isinstance(s.get("n"), int) and 0 < s["n"] < 1000:
                stages.append({"n": s["n"], "steps": steps})
        if not stages:
            return _bad("stages required")
        if self._held(doc, "brief", "\n".join(x for s in stages for x in s["steps"])):
            return 200, {"ok": True, "briefs": {}, "held": True}
        image = body.get("image")
        pictures = (image,) if isinstance(image, str) and image.startswith("/9j/") and len(image) <= MAX_IMAGE else ()
        t0, first = time.monotonic(), []

        def emit(n: int, text: str) -> None:
            if not first:
                first.append(round(time.monotonic() - t0, 2))
            self._send(doc["id"], "briefs", "brief", {"n": n, "text": text})

        reader = tt.BriefReader(emit, {s["n"] for s in stages})
        text = tt.brief_text(str(doc.get("statement") or "")[: tt.MAX_STATEMENT], stages) + f"\nWrite in {self.language()}."
        try:
            used = self._tutor(doc["id"]).run("hint", text, pictures, reader.feed)
        except Exception as exc:  # noqa: BLE001
            self.log(f"board: no brief ({type(exc).__name__})")
            return _bad("no brief", 502)
        found = reader.end()
        took = {"first_s": first[0] if first else None, "total_s": round(time.monotonic() - t0, 2)}
        self.log(f"board: {len(found)} briefs, first {took['first_s']} s, whole {took['total_s']} s, {'warm' if used.get('warm') else 'cold'}")
        return 200, {"ok": True, "briefs": {str(n): x for n, x in found.items()}, **took, **used}


def board_client(cfg: Any, env: Any, primary: Any, log: Callable[[str], Any], timeout_s: float | None = None) -> Callable[[], Any]:
    """A new client for each lane, from board.model (local CLI or API, as for dialogue.teaching_model)."""
    from core.dialogue.teaching import _api_client
    from core.llm.providers import local_cli

    def make() -> Any:
        b = cfg.board
        spec = b.model or cfg.dialogue.teaching_model or ""
        if not local_cli.is_local(spec):
            return _api_client(cfg, env, spec, primary, log)
        kind = local_cli.parse_spec(spec)[0]
        return local_cli.LocalCliProvider(spec, timeout_s=timeout_s or b.timeout_s, path=cfg.dialogue.teaching_cli_paths.get(kind, ""), persistent=True,
                                          idle_s=b.idle_s, effort=b.effort, spare=False, log=log)  # fmt: skip

    return make
