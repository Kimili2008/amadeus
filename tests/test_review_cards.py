"""REVIEW CARDS: the FSRS arithmetic, the stuck points that become cards, one-click intake from three sources, the Review page."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import fsrs
from core.board.store import BoardStore
from core.config import REPO_ROOT
from core.curriculum.schema import practice_id
from core.review_cards import ReviewCards, from_board, from_problem
from core.stuck_points import StuckPointStore

UI = REPO_ROOT / "ui"


# --- FSRS -------------------------------------------------------------------------------------------------------------------


def test_the_fsrs5_equations_written_out():
    """The published equations with their numbers put in by hand, for D = 5, S = 10 after 10 days (R = 0.9)."""
    e = math.exp
    grown = e(1.54575) * 6 * 10**-0.1192 * (e(1.01925 * 0.1) - 1)
    assert [fsrs.next_stability(5, 10, 10, r) for r in (2, 3, 4)] == pytest.approx([10 * (1 + grown * k) for k in (0.2315, 1, 2.9898)])
    assert fsrs.next_stability(5, 10, 10, 1) == pytest.approx(1.9395 * 5**-0.11 * (11**0.29605 - 1) * e(2.2698 * 0.1))
    assert [fsrs.next_stability(5, 10, 0, r) for r in (1, 3)] == pytest.approx([10 * e(0.51655 * (-2 + 0.6621)), 10 * e(0.51655 * 0.6621)])
    easiest = 7.1949 - e(0.5345 * 3) + 1
    assert [fsrs.next_difficulty(5, r) for r in (1, 3, 4)] == pytest.approx([0.0046 * easiest + 0.9954 * (5 + x) for x in (2 * 1.4604 * 5 / 9, 0, -1.4604 * 5 / 9)])


def test_recall_is_ninety_percent_after_the_stability():
    assert fsrs.retrievability(12.0, 12.0) == pytest.approx(0.9)
    assert [fsrs.interval(s) for s in (0.1, 3.173, 15.69, 1e9)] == [1, 3, 16, 36500]


def waits(card, now):
    return [fsrs.words(datetime.fromisoformat(x["due"]) - now) for x in fsrs.schedule(card, now).values()]


def test_a_new_card(clock):
    now = clock.now()
    card = fsrs.new_card(now)
    assert waits(card, now) == ["<10m", "1d", "3d", "16d"]
    after = fsrs.schedule(card, now)
    assert [x["state"] for x in after.values()] == ["learning", "review", "review", "review"]
    assert [x["stability"] for x in after.values()] == [round(w, 4) for w in fsrs.W[:4]]
    difficulty = [x["difficulty"] for x in after.values()]
    assert difficulty == sorted(difficulty, reverse=True) and all(1 <= d <= 10 for d in difficulty)
    assert card == fsrs.new_card(now)      # looking changes nothing


def test_stability_and_difficulty_move_the_right_way(clock):
    now = clock.now()
    card = {**fsrs.new_card(now), **fsrs.schedule(fsrs.new_card(now), now)[fsrs.GOOD]}
    seen = [3]
    for _ in range(4):
        now = datetime.fromisoformat(card["due"])
        after = fsrs.schedule(card, now)
        days = [(datetime.fromisoformat(after[r]["due"]) - now).days for r in fsrs.RATINGS]
        assert days[0] == 0 and days[1] < days[2] < days[3]
        assert after[1]["stability"] < card["stability"] < after[2]["stability"] < after[3]["stability"] < after[4]["stability"]
        assert after[1]["difficulty"] > after[2]["difficulty"] > after[3]["difficulty"] > after[4]["difficulty"]
        card.update(after[fsrs.GOOD])
        seen.append(days[2])
    assert seen == sorted(seen) and seen[-1] > 60 and card["reps"] == 5 and card["lapses"] == 0


def test_a_lapse_goes_through_relearning(clock):
    now = clock.now()
    card = {**fsrs.new_card(now), **fsrs.schedule(fsrs.new_card(now), now)[fsrs.EASY]}
    now = datetime.fromisoformat(card["due"])
    card.update(fsrs.schedule(card, now)[fsrs.AGAIN])
    assert (card["state"], card["lapses"]) == ("relearning", 1)
    card.update(fsrs.schedule(card, now + fsrs.STEP)[fsrs.AGAIN])      # forgotten again on the way back: still one lapse
    assert (card["state"], card["lapses"]) == ("relearning", 1)
    card.update(fsrs.schedule(card, now + 2 * fsrs.STEP)[fsrs.GOOD])
    assert card["state"] == "review"


def test_the_words_of_an_interval():
    day = timedelta(days=1)
    assert [fsrs.words(x) for x in (fsrs.STEP, day, 30 * day, 73 * day, 365 * day, 480 * day)] == ["<10m", "1d", "30d", "2.4mo", "1y", "1.3y"]


# --- the list ------------------------------------------------------------------------------------------------------------------


class Room:
    """What ReviewCards uses of core.study_room.StudyRoom."""

    def __init__(self):
        self.now, self.added = None, []

    def active(self):
        return self.now

    def add_cards(self, count, session):
        self.added.append((count, session))
        return True


PRACTICE = "Compute E[X^2]."
DOC = {"id": "maths", "topics": [{"id": "ito", "title": "Ito's lemma", "practice_prompts": [PRACTICE], "problems": [
    {"id": "p1", "title": "GBM", "source_title": "MIT 18.S096", "problem_no": "3", "page": 2, "kind": "pdf", "statement_md": "Solve $dS$.", "answer_id": "a1"},
    {"id": "p2", "title": "Scan", "source_title": "Notes", "page": 4, "kind": "pdf", "excerpt": "Find x2", "regions": [{}, {}], "solution_page": 9, "solution_regions": None},
    {"id": "p3", "title": "Web", "source_title": "Blog", "kind": "web", "statement": "Show\nthat\n(a) x_1 = 0"},
]}], "answers": [{"id": "a1", "problem_id": "p1", "topic_id": "ito", "note": "$S_t$", "origin": "ai", "image": ""}]}  # fmt: skip


@pytest.fixture
def world(tmp_path, clock):
    points, room, held, events = StuckPointStore(tmp_path / "stuck_points.json"), Room(), set(), []
    curriculum = SimpleNamespace(store=SimpleNamespace(get=lambda cid: json.loads(json.dumps(w.doc)) if cid == w.doc["id"] else None),
                                 held=lambda cid, tid, pid: pid in held)  # fmt: skip
    w = SimpleNamespace(points=points, room=room, held=held, clock=clock, events=events, doc=json.loads(json.dumps(DOC)), path=tmp_path, boards=BoardStore(tmp_path / "board"))
    w.build = lambda: ReviewCards(tmp_path, points, clock, room=room, curriculum=curriculum, boards=w.boards, publish=lambda n, d: events.append((n, d["what"])))
    w.cards = w.build()
    return w


def problem(pid):
    return {"source": "problem", "curriculum_id": "maths", "topic_id": "ito", "problem_id": pid}


def saved(w):
    return json.loads((w.path / "review_cards.json").read_text(encoding="utf-8"))


def test_stuck_points_from_before_become_cards_and_their_file_is_not_touched(world):
    now = world.clock.now()
    old = world.points.add(now - timedelta(days=1), question="Why?", answer="So.", image_path="/x/captures/a.png")
    done = world.points.add(now - timedelta(days=9), window_title="Notes", answer="Then.")
    world.points.set_status(done["id"], "reviewed")
    recent = world.points.add(now - timedelta(days=1), question="Recent", answer="Yes.")
    world.points.set_status(recent["id"], "reviewed")
    before = world.points.path.read_bytes()
    out = world.cards.cards()
    assert out["counts"]["all"] == 2 and world.points.path.read_bytes() == before
    a, b, c = saved(world)
    assert (a["ref"], a["state"], a["reps"], a["question"], a["shot"]) == (f"stuck:{old['id']}", "new", 0, "Why?", "a.png")
    assert (b["state"], b["reps"], b["question"], b["answer"]) == ("review", 1, "Notes", "Then.")
    assert datetime.fromisoformat(b["due"]) == now - timedelta(days=6) and datetime.fromisoformat(c["due"]) > now
    # only once: what is asked later is added with a click, and a new start keeps the list
    world.points.add(now, question="Later")
    assert world.build().cards()["counts"]["all"] == 2 and len(saved(world)) == 3


def test_a_broken_list_is_kept_aside_and_made_again(world):
    world.points.add(world.clock.now(), question="Why?")
    world.cards.cards()
    (world.path / "review_cards.json").write_text("{", encoding="utf-8")
    assert world.cards.cards()["counts"]["all"] == 1 and list(world.path.glob("review_cards.json.corrupt-*"))


def test_a_screenshot_is_added_once(world):
    world.cards.cards()
    p = world.points.add(world.clock.now(), question="Why?", answer="So.")
    first = world.cards.add({"source": "screenshot", "id": p["id"]})
    again = world.cards.add({"source": "screenshot", "id": p["id"]})
    assert first == (200, {"ok": True, "added": True, "id": first[1]["id"], "ref": f"stuck:{p['id']}"})
    assert again[1]["added"] is False and again[1]["id"] == first[1]["id"] and len(saved(world)) == 1
    assert world.cards.refs()["refs"] == [f"stuck:{p['id']}"] and world.events == [("review.cards", "added")]
    assert world.cards.add({"source": "last"})[1]["added"] is False
    assert world.cards.add({"source": "screenshot", "id": "nope"})[0] == 404 and world.cards.add({})[0] == 400


def test_a_problem_brings_its_statement_and_its_answer(world):
    assert world.cards.add(problem("p1"))[1]["added"] and not world.cards.add(problem("p1"))[1]["added"]
    card = world.cards.cards({"source": "problem"})["card"]
    assert (card["label"], card["question"], card["answer"], card["answer_by"]) == ("MIT 18.S096, problem 3, p. 2", "Solve $dS$.", "$S_t$", "AI-written answer")
    assert card["images"] == [] and card["plain"] is False and card["intervals"] == {1: "<10m", 2: "1d", 3: "3d", 4: "16d"}
    assert world.cards.add(problem("nope"))[0] == 404 and world.cards.add({**problem("p1"), "topic_id": ["x"]})[0] == 404


def test_a_printed_problem_shows_the_page_and_the_official_solution():
    card = from_problem(DOC, "ito", "p2")
    here = "/api/curriculum/maths/topics/ito/problems/p2"
    assert card["images"] == [f"{here}/image/0", f"{here}/image/1"] and card["answer_images"] == [f"{here}/solution/0"]
    assert card["answer_by"] == "Official solution, p. 9"
    web = from_problem(DOC, "ito", "p3")
    assert web["question"] == "Show that\n(a) x_1 = 0" and web["plain"] and web["images"] == [] and web["answer"] == ""


def test_an_exercise_and_an_answer_that_comes_later(world):
    pid = practice_id(PRACTICE)
    world.cards.add(problem(pid))
    card = world.cards.cards()["card"]
    assert (card["question"], card["plain"], card["answer"], card["label"]) == (PRACTICE, True, "", "Ito's lemma, practice")
    world.doc["answers"].append({"id": "a2", "problem_id": pid, "topic_id": "ito", "note": "One.", "origin": "ai"})
    assert world.cards.cards()["card"]["answer"] == "One."
    world.doc["topics"] = []          # another list replaced it: the words of the card stay
    assert world.cards.cards()["card"]["question"] == PRACTICE


def test_nothing_of_a_problem_is_shown_while_a_match_runs_on_it(world):
    world.cards.add(problem("p1"))
    world.held.add("p1")
    assert world.cards.cards()["card"] is None and world.cards.cards()["counts"]["all"] == 0
    world.held.add("p3")
    assert world.cards.add(problem("p3"))[0] == 403


def board(w, key="maths/ito/p1", t=1_800_000_000_000):
    doc = w.boards.create(key, "Solve $dS$.", "Ito's lemma")
    mark = lambda i, *rows: {"id": i, "type": "mark", "rows": list(rows)}  # noqa: E731
    return w.boards.save(doc["id"], {
        "items": {"i1": {"id": "i1", "type": "typed", "raw": "dS = mu S dt"}, "i2": mark("i2", "Where is", "the noise?"), "i3": mark("i3", "Use f_xx")},
        "steps": [{"t": t, "kind": "work", "add": ["i1"], "del": []}, {"t": t + 1, "kind": "hint", "add": ["i2"], "del": []},
                  {"t": t + 2, "kind": "ask", "text": "Why the half?", "say": "From Taylor.", "add": [], "del": []},
                  {"t": t + 3, "kind": "reply", "add": ["i3"], "del": []}, {"t": t + 4, "kind": "work", "add": [], "del": ["i1"]}]})  # fmt: skip


def test_a_board_step_is_a_question_or_a_hint(world):
    doc = board(world)
    ask = from_board(doc, 1_800_000_000_002)
    assert (ask["question"], ask["context"], ask["answer"]) == ("Why the half?", "Solve $dS$.", "From Taylor.\n\nUse f_xx")
    hint = from_board(doc, 1_800_000_000_001)
    assert (hint["question"], hint["line"], hint["answer"], hint["context"]) == ("Solve $dS$.", "dS = mu S dt", "Where is the noise?", "")
    assert from_board(doc, 1_800_000_000_000) is None and from_board(doc, True) is None
    body = {"source": "board", "board_id": doc["id"], "t": 1_800_000_000_002}
    assert world.cards.add(body)[1]["ref"] == f"board:{doc['id']}:1800000000002" and world.cards.add(body)[1]["added"] is False
    assert world.cards.add({**body, "board_id": "../x"})[0] == 404


def test_the_last_stuck_point_is_the_latest_of_both(world):
    assert world.cards.add({"source": "last"}) == (404, {"ok": False, "error": "No stuck points yet"})
    p = world.points.add(world.clock.now(), question="Shot")
    board(world, key="match/1/x", t=2_000_000_000_000)      # a board of a match is not one
    assert world.cards.add({"source": "last"})[1]["ref"] == f"stuck:{p['id']}"
    doc = board(world)
    out = world.cards.add({"source": "last"})[1]
    assert out["added"] and out["ref"] == f"board:{doc['id']}:1800000000002"


def test_a_running_session_counts_its_cards_and_finds_them_again(world):
    world.cards.add(problem("p3"))
    world.room.now = {"id": "0123456789ab"}
    world.cards.add(problem("p1"))
    world.cards.add(problem("p1"))
    world.cards.add(problem("p3"))
    assert world.room.added == [(1, "0123456789ab")]
    out = world.cards.cards({"session": "0123456789ab"})
    assert out["counts"] == {"all": 2, "screenshot": 0, "problem": 2, "board": 0, "anki": 0, "session": 1} and out["card"]["ref"] == "problem:maths/ito/p1"


def test_rating_moves_the_card_on_and_counts_a_double_click_once(world):
    world.cards.add(problem("p1"))
    world.clock.advance(1)
    world.cards.add(problem("p3"))
    card = world.cards.cards()["card"]
    code, body = world.cards.rate({"id": card["id"], "rating": 3, "reps": 0})
    assert code == 200 and datetime.fromisoformat(body["due"]) - world.clock.now() == timedelta(days=3)
    assert world.cards.rate({"id": card["id"], "rating": 3, "reps": 0})[0] == 409 == world.cards.rate({"id": card["id"], "rating": 3, "reps": 1})[0]
    second = world.cards.cards()
    assert second["card"]["ref"].endswith("p3") and second["counts"]["all"] == 1 and "log" not in second["card"]
    assert world.cards.rate({"id": second["card"]["id"], "rating": 1, "reps": 0})[0] == 200
    rest = world.cards.cards()
    assert rest["card"] is None and datetime.fromisoformat(rest["next"]) - world.clock.now() == fsrs.STEP and rest["total"] == 2
    assert world.cards.cards({"source": "board"})["total"] == 0
    world.clock.advance(minutes=10)
    assert world.cards.cards()["card"]["state"] == "learning"
    for bad in (0, 5, True, "3", None):
        assert world.cards.rate({"id": card["id"], "rating": bad, "reps": 1})[0] == 400
    assert world.cards.rate({"id": "nope", "rating": 3, "reps": 0})[0] == 404 and [x[1] for x in saved(world)[0]["log"]] == [3]


# --- the page ------------------------------------------------------------------------------------------------------------------


def node(code):
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not installed")
    return json.loads(subprocess.run([exe, "-e", f"const R=require({json.dumps(str(UI / 'review.js'))});{code}"], capture_output=True, text=True, check=True, timeout=30).stdout)


def test_the_words_and_keys_of_review():
    out = node("""const k=(key,open,x)=>R.keyOf({key,...x},open),now=new Date(2026,11,25,12);
      console.log(JSON.stringify([[k(' ',false),k('Enter',false),k('3',false),k('1',true),k('4',true),k('5',true),k(' ',true),k('2',true,{metaKey:true}),k('2',true,{repeat:true})],
      R.sourceLine({source:'screenshot',label:'Screenshot',ts:'x'},()=>'21 Dec'),R.sourceLine({source:'problem',label:'MIT, p. 2'},()=>'no'),
      R.restLine({total:0},now),R.restLine({total:2,next:null},now),R.restLine({total:2,next:new Date(2026,11,25,14,5)},now),R.restLine({total:2,next:new Date(2026,11,28)},now),
      R.problemRef('a','b','c'),R.boardRef('d',5),R.notation('x^2 = $1$',()=>0),R.notation('So x^2',t=>['So ',{tex:'x^{2}'}])]))""")
    assert out == [["show", "show", None, 1, 4, None, None, None, None], "Screenshot, 21 Dec", "MIT, p. 2", "No cards here yet.", "Nothing to review now.",
                   "Nothing to review now. The next card is due at 14:05.", "Nothing to review now. The next card is due on 28 Dec.",
                   "problem:a/b/c", "board:d:5", "x^2 = $1$", "So $x^{2}$"]  # fmt: skip


def test_the_page_has_its_parts():
    html, js, app, sheet, tutor = ((UI / n).read_text(encoding="utf-8") for n in ("index.html", "review.js", "app.js", "curriculum_problems.js", "board.js"))
    assert html.index("review.js") < html.index('"app.js"') and html.count('id="rvBody"') == 1
    for words in ("'All'", "'Screenshots'", "'Problems'", "'Board steps'", "Add last stuck point", "Show answer", "'Again'], [2, 'Hard'], [3, 'Good'], [4, 'Easy'"):
        assert words in js
    assert "review.cards" in app and "function rvCard" not in app and "'/api/review/cards'" in app
    assert "source: 'problem'" in sheet and "source: 'board'" in tutor and "source: 'screenshot'" in app


@pytest.mark.parametrize("name", ["review.js", "app.js", "board.js", "curriculum.js", "curriculum_problems.js"])
def test_the_scripts_parse(name):
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not installed")
    subprocess.run([exe, "--check", str(UI / name)], check=True, capture_output=True, timeout=30)


def test_no_cjk_in_what_was_written():
    cjk = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in ((0x3000, 0x30FF), (0x3400, 0x9FFF), (0xF900, 0xFAFF), (0xFF00, 0xFFEF))) + "]")
    for name in ("core/fsrs.py", "core/review_cards.py", "core/cli.py", "ui/review.js", "ui/app.js", "ui/app.css", "ui/index.html", "ui/board.js", "ui/board.css",
                 "ui/curriculum.js", "ui/curriculum.css", "ui/curriculum_problems.js", "tests/test_review_cards.py"):  # fmt: skip
        assert not cjk.search((REPO_ROOT / Path(name)).read_text(encoding="utf-8")), name
