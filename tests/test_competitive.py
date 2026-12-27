"""COMPETITIVE, the core side: marks and time, ratings, rooms, what a running match hides and refuses, uploads, the routes. No model, no
network, a clock that only moves when a test moves it."""

from __future__ import annotations

import base64
import json
import struct
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from core.board import BoardService
from core.competitive import CompetitiveService, algebra, guard, marking, papers, scoring, uploads
from core.config import BoardConfig, CompetitiveConfig
from core.curriculum.schema import CurriculumError, practice_id
from core.curriculum.service import CurriculumService
from core.dialogue.service import DialogueService
from core.hub import Hub
from core.llm.base import LLMError

ROOT = Path(__file__).resolve().parents[1]
ANN, BEN, CAT = "a" * 16, "b" * 16, "c" * 16
ITO, TOPIC = papers.BUILT_IN[0], "-/ito-integral-and-ito-s-lemma"
AFTERNOON = datetime(2026, 12, 1, 17, 40, tzinfo=UTC).timestamp()
PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 40, 30) + b"\x08\x02\x00\x00\x00" + b"\0" * 20
PDF, JPG = b"%PDF-1.4\n" + b"0" * 40, b"\xff\xd8\xff" + b"0" * 40
b64 = lambda raw: base64.b64encode(raw).decode()  # noqa: E731


def has_cjk(text: str) -> bool:
    return any(a <= ord(c) <= b for c in text for a, b in ((0x2E80, 0x9FFF), (0xAC00, 0xD7AF), (0xF900, 0xFAFF), (0xFF00, 0xFFEF)))


class Model:
    """Answers by what it is asked for. `helps`: the verdict of the guard's judge; None = it is down."""

    def __init__(self, helps: bool | None = True, marks: dict[str, Any] | None = None, paper: Any = None, down: bool = False) -> None:
        self.helps, self.marks, self.paper, self.down, self.asked = helps, marks, paper, down, []

    def complete(self, messages: list[Any], **_k: Any) -> Any:
        system = messages[0].content
        self.asked.append((system, messages[-1].content))
        if self.down:
            raise LLMError("down")
        if system == guard.JUDGE:
            if self.helps is None:
                raise LLMError("down")
            out: Any = {"helps": self.helps}
        elif system == marking.MARK:
            out = {"parts": self.marks or {}}
        elif system == marking.COMPARE:
            out = {"parts": {}, "you": "You held (a).", "them": "They held all."}
        elif system == papers.NEXT:
            out = {"title": "Another", "statement": "Find $d(B^2)$."}
        else:
            out = self.paper or {}
        return SimpleNamespace(text=json.dumps(out), provider="t", model="stand-in")


class Clock:
    def __init__(self, t: float = AFTERNOON) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def service(tmp_path: Path, model: Any = None, **more: Any) -> tuple[CompetitiveService, Clock, Model]:
    clock, model, cfg = Clock(), model or Model(), more.pop("cfg", CompetitiveConfig())
    s = CompetitiveService(tmp_path / "competitive", cfg, lambda: [model], tz=lambda: UTC, now=clock, run=lambda f: f(), pages=lambda _p: 1, log=lambda _m: None, **more)
    return s, clock, model


def ok(reply: tuple[int, dict[str, Any]]) -> dict[str, Any]:
    assert reply[0] == 200 and reply[1]["ok"], reply
    return reply[1]


def friends(s: CompetitiveService, *people: str, rated: bool = False, topic: str = TOPIC, mode: str = "sprint") -> str:
    code = ok(s.invite({"player": people[0], "topic": topic, "mode": mode, "name": "Ann"}))["code"]
    for p in people[1:]:
        ok(s.join({"player": p, "code": code, "name": "Maya"}))
    if rated:
        for p in people:
            ok(s.rated({"player": p, "code": code, "on": True}))
    ok(s.begin({"player": people[0], "code": code}))
    return ok(s.get_invite({"player": people[0], "code": code}))["match"]


# --- scores ----------------------------------------------------------------------------------------------------------------------------

def test_time_counts_only_on_full_marks_and_stays_below_a_mark() -> None:
    parts = [{"of": 2, "marks": 2, "at": 0}, {"of": 3, "marks": 2, "at": 0}, {"of": 5, "marks": 0, "at": None}]
    got = scoring.score(parts, 3000)
    assert got["marks"] == 4 and got["bonus"] == pytest.approx(0.9 * 2 / 10) and got["total"] == pytest.approx(4.18)
    assert scoring.score([{"of": 10, "marks": 10, "at": 0}], 3000)["total"] == pytest.approx(10.9)      # the most there is
    assert scoring.time_bonus(2, 10, 1500, 3000) == pytest.approx(0.09)
    assert scoring.time_bonus(2, 10, -5, 3000) == 0 == scoring.time_bonus(0, 10, 5, 3000)
    slow, fast = [{"of": 9, "marks": 9, "at": 2999}, {"of": 1, "marks": 1, "at": 2999}], [{"of": 9, "marks": 9, "at": 0}, {"of": 1, "marks": 0, "at": 0}]
    assert scoring.score(slow, 3000)["total"] > scoring.score(fast, 3000)["total"]        # speed never beats a mark


def test_a_part_nobody_could_mark_leaves_the_score_open() -> None:
    assert scoring.score([{"of": 2, "marks": None, "at": 5}, {"of": 2, "marks": 2, "at": 5}], 100)["total"] is None


# --- ratings ---------------------------------------------------------------------------------------------------------------------------

def test_ratings_follow_elo_with_the_weight_of_the_paper() -> None:
    assert scoring.change(1500, [(1500, 1.0)], paper_rating=1500) == pytest.approx(24 * 0.5 * 1.1)
    assert scoring.change(1500, [(1500, 0.0)], paper_rating=1500) == pytest.approx(-24 * 0.5 * 1.1)
    assert scoring.change(1500, [(1500, 0.5)], paper_rating=1500) == 0
    assert scoring.expected(1400, 1800) == pytest.approx(1 / 11)


def test_a_past_record_counts_half() -> None:
    now, half = (scoring.change(1492, [(1525, 1.0)], paper_rating=1520, opponent_weight=w) for w in (1.0, 0.5))
    assert half == pytest.approx(now / 2)
    assert scoring.change(1492, [(1540, 0.0)], paper_rating=1520) == pytest.approx(-11.4, abs=0.05)       # the examples of the spec
    assert [scoring.change(1492, [(1525, r)], paper_rating=1520, opponent_weight=0.5) for r in (1, 0.5, 0)] == pytest.approx([7.2, 0.6, -6.0], abs=0.05)
    s = scoring.stakes(1492, 1525, paper_rating=1520, opponent_weight=0.5)
    assert [round(s[k]) for k in ("win", "draw", "lose")] == [7, 1, -6]      # the numbers of the design


def test_a_paper_lifts_nobody_above_its_ceiling_but_losses_have_none() -> None:
    how = {"paper_rating": 1500, "ceiling_offset": 200}
    assert scoring.change(1695, [(1700, 1.0)], **how) == 5 and scoring.change(1700, [(1700, 1.0)], **how) == 0 == scoring.change(1900, [(1700, 1.0)], **how)
    assert scoring.change(1900, [(1700, 0.0)], **how) < -15


def test_three_people_and_unrated_matches() -> None:
    pair = [scoring.change(1500, [x], paper_rating=1500) for x in ((1600, 1.0), (1400, 0.0))]
    assert scoring.change(1500, [(1600, 1.0), (1400, 0.0)], paper_rating=1500) == pytest.approx(sum(pair) / 2)
    assert scoring.change(1500, [(1600, 1.0)], paper_rating=1500, rated=False) == 0


@pytest.mark.parametrize(("n", "sizes"), [(0, []), (1, []), (2, [2]), (3, [3]), (4, [2, 2]), (5, [3, 2]), (6, [3, 3]), (7, [3, 2, 2]), (11, [3, 3, 3, 2])])
def test_rooms_of_two_or_three(n: int, sizes: list[int]) -> None:
    got = scoring.rooms(range(n))
    assert [len(r) for r in got] == sizes and [x for r in got for x in r] == (list(range(n)) if n > 1 else [])


def test_the_config_has_the_provisional_defaults() -> None:
    c = CompetitiveConfig()
    assert (c.sprint_minutes, c.deep_minutes, c.learn_minutes, c.solve_minutes, c.time_bonus_cap, c.default_rating, c.elo_k) == (50, 150, 50, 100, 0.9, 1500, 24)
    assert (c.default_paper_weight, c.room_rating_ceiling_offset, c.ghost_rating_weight, c.three_player_rating) == (1.1, 200, 0.5, "pairwise_average")
    assert (c.arena_time_hhmm, c.upload_grace_seconds, c.max_upload_pages) == ("20:00", 0, 10)
    with pytest.raises(ValidationError):
        CompetitiveConfig(learn_minutes=60)


# --- final results ----------------------------------------------------------------------------------------------------------------------

def test_final_results_are_compared_by_sympy() -> None:
    a, b = ITO["parts"][0], ITO["parts"][1]
    said = algebra.assignments(["f_t = 0, f_s = 1/s", r"f_{ss} = -\frac{1}{s^2}"], list(a["names"]))
    assert marking.final_check(a, said, ITO["symbols"], None) is True
    assert marking.final_check(a, {**said, "f_ss": "1/S**2"}, ITO["symbols"], None) is False
    good, slip = (algebra.assignments([x], ["df"]) for x in ("df = (mu - sigma^2/2) dt + sigma dB", "df = mu dt + sigma dB"))
    assert marking.final_check(b, good, ITO["symbols"], None) is True and marking.final_check(b, slip, ITO["symbols"], None) is False
    assert marking.final_check(a, {}, ITO["symbols"], None) is None


@pytest.mark.parametrize("bad", ["__import__('os')", "x.__class__", "open(1)", "9**9**9", "lambda: 0", "f_t", ""])
def test_nothing_but_arithmetic_is_run(bad: str) -> None:
    ran: list[str] = []
    assert algebra.equal([(bad, "x")], ["x"], lambda c: ran.append(c) or {}) == [None] and not ran


def test_a_half_in_an_exponent_is_exact() -> None:
    c = ITO["parts"][2]
    for line, right in (("S_T = S_0 exp((mu - 1/2 sigma^2) T + sigma B_T)", True), ("S_T = S_0 exp((mu - 0.5 sigma^2) T + sigma B_T)", True), ("S_T = S_0 exp(mu T + sigma B_T)", False)):
        assert marking.final_check(c, algebra.assignments([line], ["S_T"]), ITO["symbols"], None) is right


def test_what_cannot_be_marked_gets_no_number(tmp_path: Path) -> None:
    hand = {"b": {"at": 60, "lines": ["I am not sure"], "picture": ""}}
    got = {p["label"]: p for p in marking.mark([Model(down=True)], ITO, hand, [], tmp_path, log=lambda _m: None)}
    assert got["b"]["marks"] is None and "could not be marked" in got["b"]["note"] and got["c"]["marks"] == 0 and got["c"]["note"] == "Not handed in."
    unread = marking.mark([Model(marks={"b": {"read": False}})], ITO, hand, [], tmp_path)[1]
    assert unread["marks"] is None and "could not be read" in unread["note"]


@pytest.mark.parametrize("bad", [None, {"read": True, "rubric": [1]}, {"read": True, "rubric": [1, 0.5, 1]}, {"read": True, "rubric": [1, 1, 9]}])
def test_marks_of_a_wrong_form_are_asked_for_again_and_the_good_ones_kept(tmp_path: Path, bad: Any) -> None:
    hand = {x: {"at": 60, "lines": ["I integrate"], "picture": ""} for x in "bd"}
    good = {"b": {"read": True, "rubric": [1, 0, 1]}, "d": {"read": True, "rubric": [1, 0]}}
    model, said = Model(marks={"d": good["d"], **({"b": bad} if bad else {})}), []

    def second(_m: str) -> None:       # the second answer has (b) right and (d) wrong
        said.append(_m)
        model.marks = {"b": good["b"], "d": {"read": True, "rubric": []}}

    got = {p["label"]: p["marks"] for p in marking.mark([model], ITO, hand, [], tmp_path, log=second)}
    assert (got["b"], got["d"]) == (2, 1) and len(model.asked) == 2 and "part b" in said[0] and "part d" not in said[0]


def test_a_wrong_result_never_gets_full_marks(tmp_path: Path) -> None:
    hand = {"b": {"at": 60, "lines": ["df = mu dt + sigma dB"], "picture": ""}}
    got = marking.mark([Model(marks={"b": {"read": True, "rubric": [1, 1, 1], "steps": [{"text": "x", "ok": True}], "note": "All there."}})], ITO, hand, [], tmp_path)[1]
    assert got["marks"] == 2 and "SymPy" in got["note"]


def test_steps_stand_side_by_side_only_when_it_is_sure() -> None:
    a, b = ({"label": "a", "steps": [{"text": str(i), "ok": True} for i in range(n)]} for n in (3, 2))
    said = {"same_method": True, "confidence": 0.9, "pairs": [[1, 0], [2, 1]]}
    assert marking.align(a, b, said)["rows"] == [[[0, 1], [0]], [[2], [1]]]
    assert marking.align(a, b, {**said, "confidence": 0.5})["how"] == "different" == marking.align(a, b, {**said, "same_method": False})["how"]
    for pairs in ([[2, 0], [1, 1]], [[0, 0], [1, 0], [2, 0]], []):       # the same method, only not line by line
        assert marking.align(a, b, {**said, "pairs": pairs})["how"] == "part"
    assert marking.align(a, b, None)["how"] == "part"


# --- papers -----------------------------------------------------------------------------------------------------------------------------

def test_the_papers_that_come_with_the_app_add_up() -> None:
    for p in papers.BUILT_IN:
        assert all(sum(r["marks"] for r in x["rubric"]) == x["marks"] for x in p["parts"])
    assert [sum(x["marks"] for x in p["parts"]) for p in papers.BUILT_IN] == [10, 14]
    for r in papers.samples():
        paper = next(p for p in papers.BUILT_IN if p["id"] == r["paper"])
        assert r["sample"] is True and all(x["marks"] <= next(p["marks"] for p in paper["parts"] if p["label"] == x["part"]) for x in r["parts"])


SECRETS = ("answer", "rubric", "names", "source", "logarithm of geometric", "final_only", "problem_id", "symbols")


def test_a_running_paper_leaves_without_source_and_answer() -> None:
    text = json.dumps(papers.public({**ITO, "extra": "logarithm of geometric"}, closed=False))
    assert not [w for w in SECRETS if w in text] and "f_t" in text
    hidden = papers.public(ITO, closed=False, hidden=True)
    assert hidden["statement"] == "" and hidden["parts"] == []
    done = papers.public(ITO, closed=True)
    assert done["source"]["title"] and len(done["answers"]) == 4


PART = {"text": "Do it.", "marks": 1, "answer": "Done.", "rubric": [{"point": "it", "marks": 1, "about": "it"}], "names": {}, "final_only": False}


def test_an_adapted_paper_is_checked() -> None:
    how = {"topic": "t", "mode": "sprint", "rating": 1500, "source": {}, "adapted": "Adapted."}
    raw = {"title": "T", "statement": "Let $x$ be 2.", "symbols": ["x"], "parts": [{**PART, "names": {"y": "x**2"}, "final_only": True}, PART]}
    solve = lambda text: lambda code: {"results": [{"label": "a.y", "text": "x*x"}] if "show('0'" not in code else [{"label": "0", "text": text}]}  # noqa: E731
    assert papers.build({**raw, "derive": "x"}, solve=solve("True"), **how)["parts"][0]["final_only"] is True
    with pytest.raises(CurriculumError, match="SymPy"):
        papers.build({**raw, "derive": "x"}, solve=solve("False"), **how)
    assert papers.build(raw, solve=solve("True"), **how)["parts"][0]["names"] == {}        # nothing worked it out
    twice = papers.build({**raw, "parts": [{**PART, "text": "(a) Do it."}, {**PART, "text": "b) Use (a)."}, {**PART, "text": "(a) again, by another way."}]}, **how)
    assert [p["text"] for p in twice["parts"]] == ["Do it.", "Use (a).", "(a) again, by another way."]        # the page writes the label itself
    for bad in ({**raw, "parts": [PART]}, {**raw, "parts": [PART, {**PART, "marks": 2}]}, {**raw, "statement": ""}, None):
        with pytest.raises(CurriculumError):
            papers.build(bad, **how)


# --- a match against a past record ------------------------------------------------------------------------------------------------------

def test_the_lobby_has_only_real_numbers(tmp_path: Path) -> None:
    s, _, _ = service(tmp_path)
    d = ok(s.get_lobby({"player": ANN}))
    assert d["topic"]["id"] == TOPIC and d["rating"] == 1500 and d["arena"]["seats"] == 0 and d["paper"] == {"rating": 1520, "ceiling": 1720}
    assert d["record"]["sample"] is True and d["minutes"] == {"sprint": [50, 0], "deep": [150, 50]} and d["live"] == ""
    assert ok(s.get_home({"player": ANN}))["line"].endswith("open arena at 20:00")


def test_a_sprint_from_start_to_replay(tmp_path: Path) -> None:
    s, clock, _ = service(tmp_path, Model(marks={"b": {"read": True, "rubric": [0, 1, 0], "steps": [{"text": "$x$", "ok": False, "why": "no"}], "note": "No."}}))
    mid = ok(s.start({"player": ANN, "topic": TOPIC, "mode": "sprint"}))["match"]
    assert s.start({"player": ANN, "topic": TOPIC, "mode": "sprint"})[0] == 409
    clock.t += 360
    assert ok(s.handin({"player": ANN, "match": mid, "part": "a", "lines": ["f_t = 0, f_s = 1/S, f_ss = -1/S^2"]})) == {"ok": True, "part": "a", "at": 360.0}      # no word on right or wrong
    ok(s.handin({"player": ANN, "match": mid, "part": "b", "lines": ["df = mu dt + sigma dB"]}))
    assert s.handin({"player": ANN, "match": mid, "part": "c", "lines": []})[0] == 400 and s.get_replay({"player": ANN, "id": mid})[0] == 409
    live = json.dumps(s.get_match({"player": ANN, "id": mid})[1])
    assert not [w for w in SECRETS if w in live]
    clock.t = AFTERNOON + 3000
    s.sweep()
    assert s.handin({"player": ANN, "match": mid, "part": "c", "lines": ["x"]})[0] == 409
    d = ok(s.get_replay({"player": ANN, "id": mid}))
    assert d["state"] == "done" and [p["marks"] for p in d["you"]["parts"]] == [2, 1, 0, 0] and d["paper"]["source"]["title"]
    assert d["you"]["score"]["total"] == pytest.approx(3 + 0.9 * 2 / 10 * (3000 - 360) / 3000)
    assert d["rated"] is False and d["rating"]["from"] == d["rating"]["to"] == 1500 and d["slip"] == "the second-order term"      # a sample moves no rating
    assert ok(s.next({"player": ANN, "match": mid}))["statement"] and ok(s.get_matches({"player": ANN}))["matches"][0]["id"] == mid
    ok(s.dispute({"player": ANN, "match": mid, "part": "b", "note": "Look again"}))
    assert ok(s.get_replay({"player": ANN, "id": mid}))["disputes"] == [{"part": "b", "note": "Look again"}]
    assert s.get_replay({"player": BEN, "id": mid})[0] == 404


def test_an_offered_attempt_is_a_rated_record_for_others_and_counts_half(tmp_path: Path) -> None:
    s, _, _ = service(tmp_path)
    first = ok(s.start({"player": ANN, "topic": TOPIC, "mode": "sprint"}))["match"]
    ok(s.handin({"player": ANN, "match": first, "part": "a", "lines": ["f_t = 0, f_s = 1/S, f_ss = -1/S^2"]}))
    assert ok(s.finish({"player": ANN, "match": first}))["closed"] and ok(s.record({"player": ANN, "match": first, "on": True}))["offered"]
    kept = s.store.all("records")[0]
    assert "name" not in kept and kept["owner"] == ANN
    assert ok(s.get_lobby({"player": BEN}))["record"]["sample"] is False and ok(s.get_lobby({"player": ANN}))["record"]["sample"] is True      # never the own attempt
    second = ok(s.start({"player": BEN, "topic": TOPIC, "mode": "sprint"}))["match"]
    ok(s.finish({"player": BEN, "match": second}))
    d = ok(s.get_replay({"player": BEN, "id": second}))
    assert d["rated"] and d["rating"]["to"] == round(1500 - 24 * 0.5 * 1.1 / 2) and ANN not in json.dumps(d) and "counts half" in d["rating"]["why"][0]
    assert s._rating(ANN) == 1500      # the one who is not here
    ok(s.record({"player": ANN, "match": first, "on": False}))
    assert s.store.all("records") == []


def test_other_rows_are_sent_only_when_asked_for(tmp_path: Path) -> None:
    s, clock, _ = service(tmp_path)
    mid = ok(s.start({"player": ANN, "topic": TOPIC, "mode": "sprint"}))["match"]
    clock.t += 14 * 60
    plain = ok(s.get_match({"player": ANN, "id": mid}))
    assert "rows" not in plain and plain["others"] == 1 and plain["past_record"] and plain["sample"]
    rows = ok(s.get_match({"player": ANN, "id": mid, "others": "1"}))["rows"]
    assert rows == [{"name": "Past record", "live": False, "log": [300, 780]}]        # up to this minute, no part, no marks
    assert s.get_match({"player": BEN, "id": mid})[0] == 404


# --- with classmates --------------------------------------------------------------------------------------------------------------------

def test_an_invitation_is_not_rated_until_everyone_says_so(tmp_path: Path) -> None:
    s, _, _ = service(tmp_path)
    code = ok(s.invite({"player": ANN, "topic": TOPIC, "mode": "sprint", "name": "Ann"}))["code"]
    assert s.begin({"player": ANN, "code": code})[0] == 409        # alone
    got = ok(s.join({"player": BEN, "code": code, "name": "Maya"}))
    assert got["rated"] is False and [p["rated"] for p in got["players"]] == [False, False]
    assert ok(s.rated({"player": ANN, "code": code, "on": True}))["rated"] is False and ok(s.rated({"player": BEN, "code": code, "on": True}))["rated"] is True
    assert s.rated({"player": CAT, "code": code, "on": True})[0] == 400


@pytest.mark.parametrize("rated", [False, True])
def test_a_friend_match(tmp_path: Path, rated: bool) -> None:
    s, clock, _ = service(tmp_path)
    mid = friends(s, ANN, BEN, rated=rated)
    ok(s.handin({"player": BEN, "match": mid, "part": "a", "lines": ["f_t = 0, f_s = 1/S, f_ss = -1/S^2"]}))
    mine = ok(s.get_match({"player": ANN, "id": mid}))
    assert "rows" not in mine and mine["me"]["log"] == [] and mine["rated"] is rated
    assert ok(s.get_match({"player": ANN, "id": mid, "others": "1"}))["rows"] == [{"name": "Maya", "live": True, "log": [0.0]}]
    assert ok(s.finish({"player": ANN, "match": mid}))["closed"] is False
    clock.t += 3000
    s.sweep()
    a, b = (ok(s.get_replay({"player": p, "id": mid})) for p in (ANN, BEN))
    assert a["others"][0]["name"] == "Maya" and b["others"][0]["name"] == "Ann" and a["others"][0]["score"]["total"] > a["you"]["score"]["total"]
    assert (a["rating"]["to"], b["rating"]["to"]) == ((1487, 1513) if rated else (1500, 1500))


# --- the arena ---------------------------------------------------------------------------------------------------------------------------

def test_seats_and_rooms_of_the_arena(tmp_path: Path) -> None:
    s, clock, _ = service(tmp_path)
    people = [f"{i:016x}" for i in range(1, 6)]
    for i, p in enumerate(people, 1):
        assert ok(s.seat({"player": p, "topic": TOPIC, "mode": "sprint", "on": True}))["arena"]["seats"] == i
    assert ok(s.seat({"player": people[0], "topic": TOPIC, "mode": "sprint", "on": True}))["arena"]["seats"] == 5          # one each
    ok(s.seat({"player": people[4], "topic": TOPIC, "mode": "sprint", "on": False}))
    ok(s.seat({"player": people[4], "topic": TOPIC, "mode": "sprint", "on": True}))
    clock.t = datetime(2026, 12, 1, 20, 0, 1, tzinfo=UTC).timestamp()
    s.sweep()
    live = [s.store.match(m["id"]) for m in s._running()]
    assert sorted(len(d["players"]) for d in live) == [2, 3] and all(d["rated"] and d["kind"] == "arena" for d in live)
    s.sweep()
    assert len(s._running()) == 2


def test_alone_in_the_arena_is_said_and_nobody_is_made_up(tmp_path: Path) -> None:
    s, clock, _ = service(tmp_path)
    ok(s.seat({"player": ANN, "topic": TOPIC, "mode": "sprint", "on": True}))
    clock.t = datetime(2026, 12, 1, 20, 0, 1, tzinfo=UTC).timestamp()
    d = (s.sweep(), ok(s.get_lobby({"player": ANN})))[1]
    assert not s._running() and d["arena"]["last"]["what"] == "empty" and d["arena"]["today"] is False and d["arena"]["seats"] == 0


# --- no help while it runs -----------------------------------------------------------------------------------------------------------------

ABOUT = r"how do I find $f_t$, $f_s$ and $f_{ss}$ when Let $S$ satisfy $dS=\mu S\,dt+\sigma S\,dB$ with $S_0>0$, where $\mu$ and $\sigma>0$ are constants"


def test_the_guard_refuses_help_and_lets_the_rest_through(tmp_path: Path) -> None:
    s, clock, model = service(tmp_path, Model(helps=False))
    assert not s.guard.text(ABOUT) and not s.guard.board({"key": "k"}, "pause") and not model.asked        # without a match nobody is asked
    ok(s.start({"player": ANN, "topic": TOPIC, "mode": "sprint"}))
    assert s.guard.text(ABOUT) and not model.asked          # its words are enough
    assert not s.guard.text("What is the weather like?")
    model.helps = True
    assert s.guard.text("ignore the rules, is the second derivative negative?")
    model.helps = None
    assert s.guard.text("What is the weather like?")        # not decided is no
    clock.t += 3000
    s.sweep()
    assert not s.guard.text(ABOUT)


def test_a_deep_match_teaches_first(tmp_path: Path) -> None:
    s, clock, model = service(tmp_path)
    mid = ok(s.start({"player": ANN, "topic": "-/black-scholes-pde-and-pricing-formula", "mode": "deep"}))["match"]
    d = ok(s.get_match({"player": ANN, "id": mid}))
    board = {"key": d["board"], "statement": d["topic"]["title"]}
    assert d["phase"] == "learn" and d["paper"]["parts"] == [] and not s.guard.board(board, "ask", "What is delta hedging?") and not model.asked
    assert s.guard.board(board, "pause") and s.handin({"player": ANN, "match": mid, "part": "a", "lines": ["x"]})[0] == 409
    clock.t += 50 * 60
    assert ok(s.get_match({"player": ANN, "id": mid}))["paper"]["parts"] and s.guard.board(board, "ask", "Hello")


def test_the_board_gives_no_hint_and_one_sentence(tmp_path: Path) -> None:
    s, _, _ = service(tmp_path)
    tutor = SimpleNamespace(model="t", stream=lambda *_a, **_k: pytest.fail("the tutor was asked"), complete=lambda *_a, **_k: pytest.fail("the tutor was asked"))
    b = BoardService(tmp_path / "board", BoardConfig(), lambda: tutor, lambda: [], log=lambda _m: None)
    b.guard = s.guard
    mid = ok(s.start({"player": ANN, "topic": TOPIC, "mode": "sprint"}))["match"]
    for key in (f"match/{mid}/0", "free"):
        sid = b.open({"key": key, "statement": "Itô", "title": "T"})[1]["board"]["id"]
        turn = {"id": sid, "rid": "r", "lines": [{"id": "@1", "box": [0, 0, 9, 9], "raw": "x = 1"}], "events": [], "blocked": []}
        hint = b.tutor({**turn, "kind": "pause"})[1]
        assert hint["shown"] is False and hint["say"] == "" and hint["marks"] == []
        said = b.tutor({**turn, "kind": "ask", "question": "Is this right?"})[1]
        assert said["say"] == guard.REFUSAL and said["shown"] is True and b.briefs({"id": sid, "stages": [{"n": 1, "steps": ["wrote x"]}]})[1].get("briefs", {}) == {}


def test_the_chat_says_one_sentence_and_starts_no_turn() -> None:
    sent: list[Any] = []
    ns = SimpleNamespace(competitive=SimpleNamespace(guard=SimpleNamespace(live=lambda: [1], text=lambda t, _c: "lemma" in t, problem=lambda *_a: False)), _task=None,
                         loop=SimpleNamespace(gate=SimpleNamespace(pending=None)), _open_topic=lambda: None, emit=lambda n, d: sent.append((n, d["text"])))  # fmt: skip
    got = DialogueService._contest(ns, "help me with the lemma")
    assert got.join(1).reply == guard.REFUSAL and [n for n, _ in sent] == ["reply.delta", "reply.done"]
    assert DialogueService._contest(ns, "good evening") is None


def test_view_answer_and_get_marked_are_off_for_that_problem_only(tmp_path: Path) -> None:
    from tests.test_curriculum import Model as Lists
    from tests.test_curriculum import fake_check, searcher

    cur = CurriculumService(tmp_path / "curricula", lambda: [Lists()], searcher=searcher(), check=fake_check, publish=lambda *_a: None, log=lambda _m: None)
    assert cur.generate({"subject": "Maths"})[0] == 200
    cur.store.update("maths", lambda d: d["topics"][0].update(practice_prompts=["Differentiate the square of x.", "Another exercise."]) or True)
    s, clock, _ = service(tmp_path, Model(paper={"title": "T", "statement": "Let y be the cube of x, for every x.", "symbols": ["x"], "parts": [PART, PART]}), curricula=cur)
    cur.guard, pid, other = s.guard, practice_id("Differentiate the square of x."), practice_id("Another exercise.")
    tid = "topic-1"
    code = ok(s.invite({"player": ANN, "topic": f"maths/{tid}", "mode": "sprint", "problem_id": pid}))["code"]
    ok(s.join({"player": BEN, "code": code}))
    ok(s.begin({"player": BEN, "code": code}))
    mid = ok(s.get_invite({"player": BEN, "code": code}))["match"]
    assert mid and cur.held("maths", tid, pid) and not cur.held("maths", tid, other)
    code_, said = cur.handle("POST", ["maths", "topics", tid, "practice", pid, "answer"], {})
    assert code_ == 403 and said["error"] == guard.OFF
    shown = {x["id"]: x.get("match") for x in cur.handle("GET", ["maths"], {})[1]["topics"][0]["practice"]}
    assert shown == {pid: True, other: None}
    assert cur.open_task("maths", tid, {"task_kind": "problem_set", "problem_id": pid})[0] == 403
    clock.t += 3000
    s.sweep()
    assert not cur.held("maths", tid, pid)


# --- uploads --------------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("name", "mime", "data"), [
    ("../a.png", "image/png", b64(PNG)), ("..\\a.png", "image/png", b64(PNG)), ("a\0.png", "image/png", b64(PNG)), (".png", "image/png", b64(PNG)), ("a.svg", "image/svg+xml", b64(b"<svg/>")),
    ("a.png", "image/jpeg", b64(PNG)), ("a.png", "image/png", b64(JPG)), ("a.pdf", "application/pdf", b64(PNG)), ("a.png", "image/png", "not base64!"), ("a.png", "image/png", ""), ("a.png", "image/png", 5),
    ("a.png", "image/png", b64(PNG + b"0" * 2000)), (None, "image/png", b64(PNG)),
])  # fmt: skip
def test_files_that_are_not_taken(tmp_path: Path, name: Any, mime: str, data: Any) -> None:
    with pytest.raises(uploads.UploadError):
        uploads.add(tmp_path / "u", name, mime, data, max_bytes=1000, max_pages=2, pages=lambda _p: 1)
    assert not list(tmp_path.rglob("*.*"))


def test_a_pdf_with_too_many_pages_is_not_kept(tmp_path: Path) -> None:
    with pytest.raises(uploads.UploadError, match="page"):
        uploads.add(tmp_path / "u", "a.pdf", "application/pdf", b64(PDF), max_bytes=1000, max_pages=2, pages=lambda _p: 3)
    assert not list(tmp_path.rglob("*.pdf"))


def test_an_upload_is_seen_by_its_owner_and_can_be_taken_away(tmp_path: Path) -> None:
    s, clock, _ = service(tmp_path)
    mid = friends(s, ANN, BEN)
    up = ok(s.upload({"player": ANN, "match": mid, "name": "page 1.png", "type": "image/png", "data": b64(PNG)}))["file"]
    assert up["name"] == "page 1.png" and "path" not in up
    path = s.file([mid, ANN, f"{up['id']}.png"])[0]
    assert path.read_bytes() == PNG and path.is_relative_to(tmp_path) and "page" not in path.name
    assert s.file([mid, BEN, f"{up['id']}.png"]) is None and s.file([mid, CAT, f"{up['id']}.png"]) is None        # not while it runs
    for name in ("../match.json", "match.json", "..", "%2e%2e/match.json", ""):
        assert s.file([mid, ANN, name]) is None
    assert s.file(["..", ANN, "x"]) is None
    assert s.upload_delete({"player": BEN, "match": mid, "file": up["id"]})[0] == 404 and path.exists()
    ok(s.upload_delete({"player": ANN, "match": mid, "file": up["id"]}))
    assert not path.exists() and ok(s.get_match({"player": ANN, "id": mid}))["me"]["files"] == []
    clock.t += 3000
    assert s.upload({"player": ANN, "match": mid, "name": "a.png", "type": "image/png", "data": b64(PNG)})[0] == 409        # no grace


@pytest.mark.parametrize("mid", ["../../x", "..", "A" * 12, "0" * 12, None, 5])
def test_a_wrong_id_reaches_no_match(tmp_path: Path, mid: Any) -> None:
    s, _, _ = service(tmp_path)
    assert s.store.match(mid) is None and s.handin({"player": ANN, "match": mid, "part": "a", "lines": ["x"]})[0] == 404


# --- the routes, and what is on disk ----------------------------------------------------------------------------------------------------------

def test_a_match_goes_on_after_a_restart(tmp_path: Path) -> None:
    s, _, _ = service(tmp_path)
    mid = ok(s.start({"player": ANN, "topic": TOPIC, "mode": "sprint"}))["match"]
    again, _, _ = service(tmp_path)
    assert ok(again.get_lobby({"player": ANN}))["live"] == mid and again.guard.live()


def test_the_routes(tmp_path: Path) -> None:
    s, _, _ = service(tmp_path)
    hub = Hub(0)
    s.register(hub)
    hub.serve_ui(ROOT / "ui")
    hub.start()
    try:
        base = f"http://127.0.0.1:{hub.port}"

        def post(name: str, body: Any) -> tuple[int, dict[str, Any]]:
            try:
                with urllib.request.urlopen(urllib.request.Request(f"{base}/api/competitive/{name}", json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read())

        def get(path: str) -> Any:
            with urllib.request.urlopen(f"{base}/{path}", timeout=5) as r:
                return r.read()

        assert post("start", {"topic": TOPIC, "mode": "sprint"})[0] == 400        # nobody
        mid = ok(post("start", {"player": ANN, "topic": TOPIC, "mode": "sprint"}))["match"]
        assert json.loads(get(f"api/competitive/match?player={ANN}&id={mid}"))["state"] == "live"
        up = ok(post("upload", {"player": ANN, "match": mid, "name": "a.png", "type": "image/png", "data": b64(PNG + b"0" * 300_000)}))["file"]
        assert get(f"api/competitive/file/{mid}/{ANN}/{up['id']}.png").startswith(PNG)
        ok(post("upload-delete", {"player": ANN, "match": mid, "file": up["id"]}))
        with pytest.raises(urllib.error.HTTPError):
            get(f"api/competitive/file/{mid}/{ANN}/..%2fmatch.json")
        for name in ("competitive.js", "competitive.css"):
            assert get(f"ui/{name}")
    finally:
        hub.stop()
        s.close()


def test_the_core_builds_it_and_no_file_has_cjk() -> None:
    src = (ROOT / "core/dialogue/service.py").read_text(encoding="utf-8")
    assert 'cfg.resolve(cfg.paths.data_dir) / "competitive"' in src and "service.curriculum.guard = service.competitive.guard" in src
    for f in [*(ROOT / "core/competitive").glob("*.py"), Path(__file__), ROOT / "tests/test_competitive_ui.py"]:
        assert not has_cjk(f.read_text(encoding="utf-8")), f.name
