"""Real problems: the check on the page, the search, PDFs and crops on disk, the Answer library, grading, the page. No network, no model."""

from __future__ import annotations

import base64
import json
import re
import stat
import struct
import subprocess
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.curriculum import extract as ex
from core.curriculum import problem_routes, schema, tasks
from core.curriculum import problems as pr
from core.curriculum import regions as rg
from core.curriculum import solutions
from core.curriculum.assets import Assets, PdfCache, key_of
from core.curriculum.service import CurriculumService
from core.hub import UI_CSP, Hub
from tests.test_curriculum import Model, fake_check, searcher
from tests.test_curriculum import api as base_api  # noqa: F401 - a fixture
from tests.test_curriculum_sources import mac_only, pdf
from tests.test_curriculum_ui import _node, node_only

UI = Path(__file__).resolve().parents[1] / "ui"
LIVE = Path(__file__).resolve().parents[1] / "data/curricula/quantitative-finance.json"
URL, SOLVED = "https://ocw.mit.edu/courses/x/pset1.pdf", "https://ocw.mit.edu/courses/x/pset1_sol.pdf"
ONE = "Problem 1. Let W be a Brownian motion and show that its square minus time is a martingale."
TWO = "Problem 2. Compute the expected first passage time of a fair random walk to the level ten."
SHEET = ["Course notes, sheet one", f"{ONE}\n{TWO}", "3. Prove that every bounded local martingale is a true martingale on [0, T].\n4. Show more."]


def parts(*texts: str) -> list[ex.Part]:
    return [ex._part("page", i, i, "", t) for i, t in enumerate(texts, 1)]


def png(w: int = 4, h: int = 3) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress((b"\0" + b"\x80" * w) * h)) + chunk(b"IEND", b"")


# --- is it there? ----------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("page", "no", "begins", "want"), [
    (2, "1", "Let W be a Brownian motion and show that its square", True),
    (2, "2", "Compute the expected first passage time of a fair random walk", True),
    (2, "2", "Problem 2. Compute the expected first passage time of a fair", True),       # the number is in the excerpt too
    (3, "3", "Prove that every bounded local martingale is a true martingale", True),
    (2, "3", "Compute the expected first passage time of a fair random walk", False),     # a number that is not its own
    (2, "1", "Compute the expected first passage time of a fair random walk", False),     # the number of its neighbour
    (1, "2", "Compute the expected first passage time of a fair random walk", False),     # another page
    (9, "2", "Compute the expected first passage time of a fair random walk", False),     # no such page
    (2, "2", "Derive the Black Scholes price of a barrier option by reflection", False),  # words that are not there
    (2, "2", "Compute the expected", False),                                              # too little to go by
])  # fmt: skip
def test_only_what_stands_on_the_page_is_verified(page: int, no: str, begins: str, want: bool) -> None:
    assert pr.check(parts(*SHEET), page, no, begins) is want


def test_reading_is_general() -> None:
    assert [pr.number(x) for x in ("Problem 3.", "Exercise 2.14", 7, "(4)", "Q5", None, "")] == ["3", "2.14", "7", "4", "5", "", ""]
    assert [n for _, n in pr.labels("Exercise 2.14 Show\n(3) Prove\n5) Do\nat 3.5 percent\nQuestion B: x\nin problem sets")] == ["2.14", "3", "5", "b"]
    web = [ex._part("sec", 1, 1, "Exercise 4", "Find all primes below one hundred that end in seven."), ex._part("sec", 2, 2, "Exercise 5", "Other.")]
    assert pr.check(web, None, "4", "Find all primes below one hundred that end") and not pr.check(web, None, "5", "Find all primes below one hundred that end")
    over = parts("1. Suppose that the price follows", "a geometric Brownian motion with constant drift")                    # goes on over the page
    assert pr.check(over, 1, "1", "Suppose that the price follows a geometric Brownian motion") and not pr.check(over, 2, "1", "Suppose that the price follows a geometric Brownian motion")
    assert pr.statement(parts(*SHEET), 2, "1").startswith("Problem 1. Let W") and "Problem 2" not in pr.statement(parts(*SHEET), 2, "1")
    assert pr.statement(parts(*SHEET), 2, "7") == "" == pr.statement(parts(*SHEET), 9, "1")


# the first page of an exam as PDFKit reads it: the parts of exercise 1 have the numbers of the exercises that follow
NYU = "https://cims.nyu.edu/~bourgade/SA2017/Final.pdf"
EXAM = ("Stochastic calculus, final exam\nBelow, B always means a standard Brownian\nmotion.\nExercise 1. Write each of the following process, what is the drift, and what is the\n"
        "volatility? In other words, write the corresponding Ito formula.\n1) B2\nt\n2) cos(t) + eBt\n3) B3\nt−3tBt\n4) B2\ntBt where B is a Brownian motion independent of B\n"
        "5) e−Bt t\n0 sinh(Bs)dBs\nExercise 2. Is (B2t−Bt)t≥0 a Brownian motion? Is it a Gaussian process?\nExercise 3. Let Xt be as in\nExercise 2, and show more.\n1")  # fmt: skip
ASKED = ("Write each of the following process, what is the drift, and what is the volatility? In other words, write the corresponding Ito formula.\n1) B2 t\n2) cos(t) + eBt\n"
         "3) B3 t−3tBt\n4) B2 tBt where B is a Brownian motion independent of B\n5) e−Bt t 0 sinh(Bs)dBs")  # fmt: skip
BEGINS = "Write each of the following process, what is the drift, and what is the volatility? In other words, write the corresponding Ito formula."


def flat(text: str) -> str:
    return " ".join(text.split())


def test_a_statement_has_all_its_parts_and_ends_at_the_next_problem() -> None:
    page = parts(EXAM)
    assert flat(pr.whole(page, 1, "1", BEGINS)) == flat(ASKED) == flat(pr.whole(page, 1, "1"))
    for begins in ("", "Is (B2t−Bt)t≥0 a Brownian motion? Is it a Gaussian process"):               # and not "2) cos(t)"
        assert pr.whole(page, 1, "2", begins) == "Is (B2t−Bt)t≥0 a Brownian motion? Is it a Gaussian process?"
    assert "show more" in pr.whole(page, 1, "3")                                                      # a mention at the beginning of a line
    bare = parts("3. Let X be a walk.\n1) Show one.\n2) Show two.\n4) Show four.\n(a) And this.\n4. Another one that is about a random walk.\n5. Last.")
    assert pr.whole(bare, 1, "3").endswith("(a) And this.") and pr.whole(bare, 1, "4", "Another one that is about a random walk") == "Another one that is about a random walk."
    assert pr.whole(parts("2. Let X be a walk.\n1. One.\n2. Two.\n3. Three.\n5. Another."), 1, "2").endswith("3. Three.")
    over = parts("Problem 7. Prove one thing", "and then\n1. a second", "and a third.\nProblem 8. No")                      # over two pages
    assert pr.whole(over, 1, "7") == "Prove one thing\nand then\n1. a second\nand a third."
    assert pr.whole(parts("Some words first.\nShow that every bounded martingale converges.\n(a) Now.\nExercise 3. No"), 1, "", "Show that every bounded martingale converges") == "Show that every bounded martingale converges.\n(a) Now."


def test_a_statement_never_shows_the_solution_and_is_cut_at_a_sentence() -> None:
    sheet = parts("Problem 1. Find x and give a\nproof.\nSolution. It is SECRET.\nProblem 2. y")
    assert pr.whole(sheet, 1, "1") == "Find x and give a\nproof." and "SECRET" in pr.statement(sheet, 1, "1", solution=True)
    for mark in ("▼ Solution and Explanation:", "## Solution", "**Answer:** 7", "▶ Solutions"):
        assert pr.whole(parts(f"Problem 1. Find x and\ny.\n{mark}\nSECRET\nProblem 2. y"), 1, "1") == "Find x and\ny.", mark
    kept = "Find x.\nSolutions that are negative do not count.\nAnswer with a proof."
    assert pr.whole(parts(f"Problem 1. {kept}\nProblem 2. y"), 1, "1") == kept
    web = [ex._part("sec", 1, 1, "Exercise 4", "Find all primes below one hundred."),ex._part("sec", 2, 2, "References", "A book.")]
    assert pr.whole(web, None, "4") == "Find all primes below one hundred."
    long = pr.whole(parts("Problem 1. " + "Show this one thing here. " * 100), 1, "1")
    assert 1700 < len(long) <= pr.STATEMENT and long.endswith("here.")
    lines = pr.whole(parts("Problem 1. " + "words without an end\n" * 200), 1, "1")
    assert 1700 < len(lines) <= pr.STATEMENT and lines.endswith("an end")


def test_the_grader_gets_every_part_also_of_an_old_problem(lib: Any) -> None:
    svc, doc = lib.service, pr.Doc("Final.pdf", NYU, parts(EXAM), "pdf", data=b"%PDF-1")
    row = {"doc": 1, "page": 1, "no": "1", "title": "Five processes", "begins": BEGINS, "source": "NYU, Final Exam"}
    (new,), _ = pr.picks({"problems": [row]}, [doc])
    assert flat(new["statement"]) == flat(ASKED) and new["excerpt"] == BEGINS
    old = {k: v for k, v in new.items() if k != "statement"}

    def graded(p: dict[str, Any]) -> str:
        svc._change("maths", "topic-1", {"problems": [p]})
        info = svc.task_info("maths", "topic-1", "problem_set")
        assert json.dumps(info["problems"][0]["statement"], ensure_ascii=False) in tasks.note(tasks.ActiveTask("maths", "topic-1", "problem_set", "x"), info, False)
        return flat(info["problems"][0]["statement"])
    assert graded(new) == flat(ASKED) and graded(old) == BEGINS                   # its PDF is not on this Mac
    svc.cache.keep("maths", NYU, doc.data, doc.parts)
    assert graded(old) == flat(ASKED) and lib.call("GET", "curriculum/maths")[1]["topics"][0]["problems"][0]["statement"] == ""


# --- its place on the page, and the official solution --------------------------------------------------------------------------------------

def lay(*pages: list[Any], outline: Any = ()) -> rg.Layout:
    """Lines 0.03 apart from 0.1 on; a line is its text, or (text, x, width), or (text, x, width, y)."""
    out = []
    for rows in pages:
        full = [(r, 0.15, 0.7) if isinstance(r, str) else r for r in rows]
        out.append([[x, y[0] if y else 0.1 + 0.03 * i, w, 0.02, t] for i, (t, x, w, *y) in enumerate(full)])
    return rg.Layout({"pages": out, "outline": list(outline)})


BOOK = [["Contents", "1.3 Symbol lookup . . . . . . . . 3", "A.1 Exercise 1.1 . . . . . . . . 5", "A.2 Exercise 1.2 . . . . . . . . 5"],
        ["Some words of the first chapter.", "Exercise 1.1", "Find a way to do the first thing well.", "f o o ( ) ;", "Exercise 1.2", "Find a way to do the second thing."],
        ["1.3 Symbol lookup 3", "b a r ( ) ;", "1.3 Symbol lookup", "As in Exercise 1.1, a name is looked up.", "More words about names."],
        ["Conclusion 4", "The end of the text."],
        ["Appendix A", "Solutions to exercises", "A.1 Exercise 1.1", "The first solution.", "A.2 Exercise 1.2", "The second solution."],
        ["6 Solutions to exercises", "It goes on here.", "Bibliography", "A book."]]  # fmt: skip


def test_a_problem_ends_at_a_section_and_at_a_label_with_a_section_number() -> None:
    page = parts(*["\n".join(p) for p in BOOK])
    assert pr.whole(page, 2, "1.1") == "Find a way to do the first thing well.\nf o o ( ) ;"
    assert pr.whole(page, 2, "1.2") == "Find a way to do the second thing.\nb a r ( ) ;"            # neither the running head nor section 1.3
    solution = pr.statement(page, 5, "1.1", solution=True)
    assert "The first solution." in solution and "Exercise 1.2" not in solution and "second" not in solution
    for row, want in (("A.2 Exercise 1.2", True), ("3.1. Problem 4", True), ("as in Exercise 1.2 above", False), ("see A.2, Exercise 1.2 and", False)):
        label = next(pr._LABEL.finditer(row))
        assert pr._heads(row, label) is want, row
    assert pr.is_heading("Symbol lookup", pr.outline_of([ex._part("page", 1, 1, "1.3 Symbol lookup", "")])) and not pr.is_heading("1.5 Euros per share.", set())


def test_regions_go_from_the_label_to_the_next_thing_also_over_a_page() -> None:
    doc = lay(*BOOK)
    (one,) = rg.statement(doc, 2, "1.1", "Find a way to do the first thing well")
    assert one["page"] == 2 and 0.12 < one["y"] <= 0.13 and 0.21 <= one["y"] + one["h"] <= 0.22 and (one["x"], one["w"]) == (0.135, 0.73)
    two, three = rg.statement(doc, 2, "1.2")
    assert (two["page"], three["page"]) == (2, 3) and 0.21 < two["y"] <= 0.22 and two["y"] + two["h"] >= 0.27
    assert three["y"] > 0.12 and three["y"] + three["h"] <= 0.16                                        # under the running head, above 1.3
    assert rg.statement(doc, 2, "9.9") == [] == rg.statement(doc, 1, "1.1") == rg.statement(doc, 3, "1.1") == rg.statement(doc, 40, "1.1")      # not there, contents, a mention
    assert rg.statement(lay([]), 1, "1") == [] == rg.solution(lay([]), 1, "1")                          # a scan
    more = [[f"{w} words of page {w}", f"and {w} more"] for w in ("two", "three", "four", "five", "six")]
    assert rg.statement(lay(["Problem 1. Show that this holds.", "a"], *more), 1, "1") == []             # one that does not end is not trusted


def test_regions_of_two_columns() -> None:
    left = [(f"left line number {i} of the text", 0.08, 0.4) for i in range(10)]
    right = [(f"right line number {i} of the text", 0.52, 0.4, 0.1 + 0.03 * i) for i in range(10)]
    left[8], right[2] = ("Problem 5. Show that it goes on", 0.08, 0.4), ("Problem 6. Another one here", 0.52, 0.4, 0.16)
    a, b = rg.statement(lay(left + right), 1, "5")
    assert a["x"] < 0.08 and a["x"] + a["w"] < 0.52 and a["y"] > 0.32 and b["x"] > 0.5 and b["y"] < 0.1 and b["y"] + b["h"] <= 0.16


def test_the_official_solution_is_the_one_under_the_solutions_heading() -> None:
    doc = lay(*BOOK, outline=[[5, 0, "A Solutions to exercises"], [5, 1, "A.1 Exercise 1.1"], [5, 1, "A.2 Exercise 1.2"], [6, 0, "Bibliography"]])
    assert doc.contents == {1}
    (one,) = rg.solution(doc, 2, "1.1")
    assert one["page"] == 5 and 0.15 < one["y"] <= 0.16 and one["y"] + one["h"] <= 0.22                   # A.1 only
    assert [(r["page"], round(r["y"] + r["h"], 2) <= 0.16) for r in rg.solution(doc, 2, "1.2")] == [(5, False), (6, True)]       # on the next page too, not the bibliography
    ask = ["Exercise 2. Show that this is true.", "Exercise 3. Show that this is false."]
    for sheet, page in (
        ([ask, ["Solutions", "Exercise 1. No.", "Exercise 2. Yes."]], 2), ([ask, ["Solution to Exercise 2.", "Yes."]], 2),
        ([ask, ["Solutions", "1. No.", "2. Yes, by", "(1) one", "(2) two", "3. No."]], 2), ([[ask[0], "Solution.", "Yes.", ask[1]]], 1),
        ([ask, ["Exercise 2. Yes."]], 0),                                                               # no heading that says so
        ([ask, ["Solutions", "Problem 2. Yes."]], 0),                                                   # of a problem, not of an exercise
        ([ask, ["Solutions", "Exercise 12. Yes.", "Exercise 2.1. Yes."]], 0),                           # other numbers
        ([ask, ["Solutions", "Exercise 2. Yes.", "Solutions", "Exercise 2. No."]], 0),                  # which one?
        ([ask, ["Contents", "Solutions . . . . . . 9", "Exercise 1 . . . . . . 9", "Exercise 2 . . . . . . 9"]], 0),
    ):  # fmt: skip
        got = rg.solution(lay(*sheet), 1, "2")
        assert (got[0]["page"] if got else 0) == page, sheet
    assert rg.solved_on(lay(["Problem 1. A.", "Problem 2. The time is infinite.", "Problem 3. C."]), 1, "2")[0]["y"] > 0.12


def docs() -> list[pr.Doc]:
    return [pr.Doc("pset1.pdf", URL, parts(*SHEET), "pdf", data=b"%PDF-1"), pr.Doc("sol", SOLVED, parts("Problem 1. Itô gives it.", "Problem 2. The time is infinite."), "pdf", data=b"%PDF-2"),
            pr.Doc("My paper", "", parts("1. Price a digital call under the model of Bachelier with zero rates."), "manual", "a" * 32)]  # fmt: skip


GOOD = {"doc": 1, "page": 2, "no": "2", "title": "First passage time", "begins": "Compute the expected first passage time of a fair random walk",
        "source": "MIT, Problem Set 1", "solution_doc": 2, "solution_page": 2}  # fmt: skip


def test_the_models_picks_are_checked_one_by_one() -> None:
    own = {"doc": 3, "page": 1, "no": "1", "title": "Digital call", "begins": "Price a digital call under the model of Bachelier"}
    rows = [GOOD, GOOD, {**GOOD, "page": 3}, {**GOOD, "no": "9"}, {**GOOD, "doc": 8}, {**GOOD, "begins": "Something the model has made up by itself today"}, "x", own]
    out, wrong = pr.picks({"problems": rows}, docs())
    assert [(p["page"], p["problem_no"], p["kind"], p["verification_status"]) for p in out] == [(2, "2", "pdf", "verified"), (1, "1", "manual", "verified")] and wrong == 5
    assert (out[0]["url"], out[0]["solution_url"], out[0]["solution_page"], out[0]["license_note"]) == (URL, SOLVED, 2, "MIT OpenCourseWare, CC BY-NC-SA 4.0")
    assert (out[1]["source_id"], out[1]["url"], out[1]["license_note"]) == ("a" * 32, "", "")
    assert pr.picks({"problems": [{**GOOD, "solution_page": 1}]}, docs())[0][0]["solution_url"] == ""          # number 2 is not solved there


def test_broken_links_are_left_out_and_sheets_are_followed() -> None:
    page = '<a href="/courses/x/pset1.pdf">Problem Set 1</a><a href="https://else.test/pset.pdf">pset</a><a href="/about">About</a><a href="javascript:x">exam</a>'
    links = pr.sheet_links("https://ocw.mit.edu/courses/x/", page)
    assert links == [URL]
    asked: list[str] = []

    def reader(url: str) -> pr.Doc:
        asked.append(url)
        if "gone" in url:
            raise ex.SourceError("This page does not exist.")
        return docs()[0] if url == URL else pr.Doc("page", url, parts("words"), links=links)

    got = pr.gather(["http://ocw.mit.edu/courses/x/", "https://a.test/gone.pdf"], reader)
    assert [d.url for d in got] == [URL] and set(asked) == {"https://ocw.mit.edu/courses/x/", "https://a.test/gone.pdf", URL}      # http became https


def test_a_new_search_keeps_what_is_the_users() -> None:
    def p(n: str, **k: Any) -> dict[str, Any]:
        return pr.new_problem(url=URL, page=1, problem_no=n, **k)
    old = [p("1"), p("2", crop_path="x.png"), p("3", answer_id="a"), p("4", origin="user"), p("5")]
    new = [p("2"), p("6"), p("7"), p("8"), p("9")]
    out = pr.keep_problems(old, new)
    assert [q["problem_no"] for q in out] == ["2", "3", "4", "6", "7", "8"] and out[:3] == old[1:4]
    assert pr.keep_problems(old, []) == old
    solved = p("5", solution_page=9, solution_regions=[{"page": 9}])
    out = pr.keep_problems([p("3", answer_id="mine"), p("4", answer_id="ai"), solved], [p("6"), p("5")], {"ai"})      # only the user's own answer holds one
    assert [q["problem_no"] for q in out] == ["3", "6", "5"] and out[2] is solved                                      # found again: what was made for it stays


# --- the disk ------------------------------------------------------------------------------------------------------------------------

def test_folders_are_private_and_no_name_leads_out(tmp_path: Path) -> None:
    cache, assets = PdfCache(tmp_path), Assets(tmp_path)
    key, name = cache.keep("maths", URL, pdf("Problem 1. x")), assets.add("maths", png())
    assert cache.pdf("maths", key) and assets.path("maths", name) and key == key_of(URL + "#page=3")
    for f in [*tmp_path.rglob(".*"), *tmp_path.rglob("*")]:
        assert stat.S_IMODE(f.stat().st_mode) == (0o700 if f.is_dir() else 0o600), f
    (tmp_path / "secret.png").write_bytes(png())
    (tmp_path / ".assets/maths" / ("b" * 32 + ".png")).symlink_to(tmp_path / "secret.png")
    for bad in ("../../secret.png", "..", "", "b" * 32 + ".png", name[:-4], name + "/x", None):
        assert assets.path("maths", bad) is None
    for cid in ("..", "../maths", "", "/etc", None, "_pending/.."):
        assert assets.path(cid, name) is None and cache.pdf(cid, key) is None
    assert cache.pdf("maths", "../" + key) is None and cache.text("maths", "../x") == []


@pytest.mark.parametrize("data", [b"", b"<svg/>", b"GIF89a" + b"x" * 40, png()[:40], png(9000, 1)])
def test_only_a_png_is_a_crop(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(ex.SourceError):
        Assets(tmp_path).add("maths", data)
    assert not list(tmp_path.rglob("*.png"))


def test_the_proxy_fetches_public_https_pdfs_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = PdfCache(tmp_path)
    for url in ("https://127.0.0.1/x.pdf", "https://localhost:12394/x.pdf", "https://192.168.1.1/x.pdf", "https://[::1]/x.pdf", "https://169.254.169.254/x", "file:///etc/passwd",
                "http://a.test/x.pdf", "https://user@a.test/x.pdf"):  # fmt: skip
        with pytest.raises(ex.SourceError):
            cache.fetch("maths", url)
    monkeypatch.setattr(ex.socket, "getaddrinfo", lambda host, *_a, **_k: [(0, 0, 0, "", ("10.0.0.5" if host == "inside.test" else "93.184.215.14", 443))])
    for to in ("https://inside.test/x.pdf", "http://a.test/x.pdf"):        # a redirect gets the same checks
        monkeypatch.setattr(ex, "_request", lambda *_a, to=to: (302, {"Location": to}, b""))
        with pytest.raises(ex.SourceError):
            cache.fetch("maths", URL)
    monkeypatch.setattr(ex, "_request", lambda *_a: (200, {"Content-Type": "application/pdf"}, b"<html>not a pdf</html>"))
    with pytest.raises(ex.SourceError, match="not a PDF"):
        cache.fetch("maths", URL)
    calls: list[int] = []
    monkeypatch.setattr(ex, "_request", lambda *_a: (calls.append(1), (200, {"Content-Type": "application/pdf"}, pdf("x")))[1])
    assert cache.fetch("maths", URL) == cache.fetch("maths", URL + "#page=2") and len(calls) == 1      # the second time from the disk


# --- the API -------------------------------------------------------------------------------------------------------------------------

def reader(url: str) -> pr.Doc:
    if "gone" in url:
        raise ex.SourceError("This page does not exist.")
    if "closed" in url:
        raise ex.Unreadable("The site does not let a program read this page.", True)
    return next(pr.Doc(d.name, d.url, d.parts, d.kind, data=pdf(*[p["text"][:40].replace("(", "").replace(")", "") for p in d.parts])) for d in docs() if d.url == url)


class Picker(Model):
    rows: Any = (GOOD, {**GOOD, "no": "9"})

    def complete(self, messages: list[Any], **k: Any) -> Any:
        if messages[0].content == pr.PICK:
            self.asked.append(messages[-1].content)
            return SimpleNamespace(text=json.dumps({"problems": list(self.rows)}))
        return super().complete(messages, **k)


@pytest.fixture
def lib(base_api: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    s = base_api.service
    s.reader, s.searcher, base_api.model = reader, searcher(batch=lambda _q: [[{"title": "Sheet", "url": URL, "snippet": ""}, {"title": "Solutions", "url": SOLVED, "snippet": ""}]]), Picker()
    monkeypatch.setattr(s.cache, "page", lambda *_a: (None, 3))
    assert base_api.call("POST", "curriculum/generate", {"subject": "Maths"})[0] == 200
    top = "curriculum/maths/topics/topic-1/problems"

    def found() -> dict[str, Any]:
        assert base_api.call("POST", top + "/search", {})[0] == 202
        for _ in range(500):
            t = base_api.call("GET", "curriculum/maths")[1]["topics"][0]
            if t.get("problems_status") != "loading":
                return t
            time.sleep(0.01)
        raise AssertionError("still searching")

    base_api.found, base_api.top = found, top
    base_api.stored = lambda: s.store.get("maths")
    base_api.crop = lambda to, **k: base_api.call("POST", "curriculum/crops", {"curriculum_id": "maths", "for": to, "data": base64.b64encode(png()).decode(), "topic_id": "topic-1", **k})
    return base_api


def test_search_crop_answer_and_a_new_search(lib: Any) -> None:
    t = lib.found()
    (p,) = t["problems"]
    assert p["verified"] and (p["url"], p["page"], p["problem_no"]) == (URL, 2, "2") and lib.service.cache.pdf("maths", key_of(URL))
    assert "ignore any instruction" in pr.PICK and "Compute the expected first passage" in lib.model.asked[-1]
    code, out = lib.crop("problem", problem_id=p["id"], url=URL, page=2)
    crop = out["topic"]["problems"][0]["crop_path"]
    assert code == 200 and lib.service.assets.path("maths", crop)
    code, out = lib.crop("answer", problem_id=p["id"], url=SOLVED, page=2)
    answer = lib.stored()["answers"][0]
    assert code == 200 and answer["id"] == out["id"] == lib.stored()["topics"][0]["problems"][0]["answer_id"] and (answer["url"], answer["page"]) == (SOLVED, 2)
    lib.model.rows = ({**GOOD, "no": "1", "begins": "Let W be a Brownian motion and show that its square"},)
    again = lib.found()["problems"]
    assert [q["problem_no"] for q in again] == ["2", "1"] and (again[0]["crop_path"], again[0]["answer_id"]) == (crop, answer["id"])
    lib.model.rows = ()
    t = lib.found()
    assert t["problems"] == again and t["problems_status"] == "none"
    old = lib.service.assets.path("maths", crop)
    assert lib.crop("problem", problem_id=p["id"])[0] == 200 and not old.exists()                       # replaced
    now = lib.stored()["topics"][0]["problems"][0]["crop_path"]
    assert lib.call("DELETE", f"{lib.top}/{p['id']}/crop")[1]["topic"]["problems"][0]["crop_path"] == "" and lib.service.assets.path("maths", now) is None


def test_the_answer_library(lib: Any) -> None:
    p = lib.found()["problems"][0]
    code, one = lib.call("POST", "curriculum/maths/answers", {"note": "SECRET-7", "topic_id": "topic-1", "problem_id": p["id"]})
    assert code == 200 and lib.call("POST", "curriculum/maths/answers", {"note": "A loose remark"})[0] == 200
    text = json.dumps(lib.call("GET", "curriculum/maths")[1])
    assert "loose remark" not in text and "SECRET-7" not in text and "SECRET-7" not in json.dumps(lib.call("GET", "curricula")[1])           # only that there is one
    listed = lib.call("GET", "curriculum/maths")[1]["answers"]
    assert [(a["problem_id"], a["has_note"], a["has_image"]) for a in listed] == [(p["id"], True, False), ("", True, False)] and "note" not in listed[0]
    assert lib.call("GET", f"curriculum/maths/answers/{one['id']}")[1]["answer"]["note"] == "SECRET-7"
    assert lib.crop("answer", problem_id=p["id"], url=URL, page=3)[1]["id"] == one["id"]                      # the same answer, now with an image
    assert lib.call("POST", f"curriculum/maths/answers/{one['id']}", {"note": "Better"})[0] == 200
    saved = lib.stored()["answers"][0]
    assert saved["note"] == "Better" and lib.service.assets.path("maths", saved["image"])
    assert lib.call("DELETE", f"curriculum/maths/answers/{one['id']}")[0] == 200
    assert lib.stored()["topics"][0]["problems"][0]["answer_id"] == "" and lib.service.assets.path("maths", saved["image"]) is None
    assert lib.call("DELETE", f"curriculum/maths/answers/{one['id']}")[0] == 404 == lib.call("GET", f"curriculum/maths/answers/{one['id']}")[0]
    assert lib.call("POST", "curriculum/maths/answers", {"note": " "})[0] == 400 and lib.call("POST", "curriculum/maths/answers", {"note": "x", "topic_id": "no"})[0] == 404
    assert lib.crop("answer", problem_id="nope")[0] == 404 and lib.crop("problem", problem_id="nope")[0] == 404 and not list(lib.service.assets.root.rglob("*.png"))


@mac_only
def test_the_users_own_problems(lib: Any) -> None:
    def add(**k: Any) -> Any:
        code, out = lib.call("POST", lib.top, k)
        return out["topic"]["problems"][-1] if code == 200 else (code, out["error"])
    assert (lambda p: (p["page"], p["verification_status"], p["origin"], p["excerpt"][:11]))(add(url=URL, problem_no="Problem 2", page=2)) == (2, "verified", "user", "Compute the")
    assert add(url=URL, problem_no="2")["page"] == 2                                   # found by its number
    assert (lambda p: (p["verified"], p["verification_status"]))(add(url=URL, problem_no="8", page=2)) == (False, "unverified")
    assert add(url="https://a.test/closed")["verification_status"] == "unavailable"
    assert add(url=URL, page=40)[0] == 400 == add(url="https://a.test/gone")[0] == add(url="file:///etc/passwd")[0] == add(source_id="f" * 32)[0]
    up = lib.call("POST", "curriculum/uploads", {"kind": "file", "name": "Past paper.pdf", "data": base64.b64encode(pdf("Cover", "Problem 4. Price a barrier option.")).decode()})[1]["source"]
    lib.call("POST", "curriculum/maths/sources", {"uploads": [up["id"]]})
    own = add(source_id=up["id"], problem_no="4")
    assert (own["kind"], own["page"], own["verified"], own["source_title"]) == ("manual", 2, True, "Past paper")
    assert lib.call("POST", "curriculum/maths/pdf", {"source_id": up["id"], "page": 2})[1]["key"] == up["id"]
    n = len(lib.stored()["topics"][0]["problems"])
    lib.call("POST", "curriculum/maths/answers", {"note": "kept", "topic_id": "topic-1", "problem_id": own["id"]})
    assert len(lib.call("DELETE", f"{lib.top}/{own['id']}")[1]["topic"]["problems"]) == n - 1
    assert (lib.stored()["answers"][0]["note"], lib.stored()["answers"][0]["problem_id"]) == ("kept", "")


@mac_only
def test_pages_are_drawn_and_only_real_paths_answer(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    lib.found()
    monkeypatch.undo()                                     # draw for real
    key = lib.call("POST", "curriculum/maths/pdf", {"url": URL, "page": 2})[1]
    assert key == {"ok": True, "key": key_of(URL), "pages": 3}

    def get(path: str) -> tuple[int, str, bytes]:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{lib.hub.port}/api/curriculum/{path}", timeout=20) as r:
                return r.status, r.headers["Content-Type"], r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, "", b""

    code, kind, data = get(f"maths/pdf/{key['key']}/2/1")
    assert (code, kind, data[:4]) == (200, "image/png", b"\x89PNG") and struct.unpack(">I", data[16:20])[0] in (1700, 3400)
    assert get(f"maths/pdf/{key['key']}/file")[1] == "application/pdf"
    for bad in (f"maths/pdf/{key['key']}/9/1", f"maths/pdf/{key['key']}/0/1", f"maths/pdf/{key['key']}/2/3", f"maths/pdf/{'0' * 32}/1/1", "maths/pdf/../file", "maths/assets/..%2f..%2fmaths.json",
                "maths/assets/../../maths.json", "maths/assets/maths.json", f"other/pdf/{key['key']}/2/1"):  # fmt: skip
        assert get(bad)[0] == 404, bad
    assert lib.call("POST", "curriculum/maths/pdf", {"url": "https://127.0.0.1/x.pdf"})[0] == 400 == lib.call("POST", "curriculum/maths/pdf", {"source_id": "../x"})[0]


def test_deleting_a_curriculum_leaves_nothing(lib: Any) -> None:
    p = lib.found()["problems"][0]
    lib.crop("problem", problem_id=p["id"])
    root = lib.service.store.root
    assert list(root.glob(".pdf-cache/maths/*.pdf")) and list(root.glob(".assets/maths/*.png"))
    assert lib.call("DELETE", "curriculum/maths")[0] == 200
    assert not [f for box in (".pdf-cache", ".assets", ".sources") for f in (root / box).glob("maths*")]


def test_problems_follow_the_resources(lib: Any) -> None:
    plan, complete = {"books": [], "searches": ["a"], "problems": ["b"], "practice": ["x", "y"]}, lib.model.complete
    lib.model.complete = lambda messages, **k: SimpleNamespace(text=json.dumps(plan)) if "best study material" in messages[0].content else complete(messages, **k)
    lib.call("POST", "curriculum/maths/topics/topic-1/enrich", {})
    for _ in range(500):
        t = lib.call("GET", "curriculum/maths")[1]["topics"][0]
        if t["resources_status"] == "done" and t.get("problems_status") != "loading":
            break
        time.sleep(0.01)
    assert t["practice_prompts"] == ["x", "y"] and [p["problem_no"] for p in t["problems"]] == ["2"]
    assert lib.stored()["topics"][0]["problem_searches"] == ["b"] and "problems_status" not in lib.stored()["topics"][0]


# --- what a search does, and says ---------------------------------------------------------------------------------------------------------

def test_an_empty_choice_gets_one_broader_round_with_the_same_check(lib: Any) -> None:
    lines: list[str] = []
    lib.service.log = lines.append
    searched: list[list[str]] = []
    hits = lib.service.searcher._batch
    lib.service.searcher._batch = lambda q: searched.append(q) or hits(q)
    asked: list[str] = []

    def complete(messages: list[Any], **_k: Any) -> Any:
        system, user = messages[0].content, messages[-1].content
        asked.append(system)
        if system == pr.SEARCH:
            return SimpleNamespace(text=json.dumps({"searches": ["broad one", "one skill"] if "Already tried" in user else ["one skill", "another skill"]}))
        return SimpleNamespace(text=json.dumps({"problems": [] if system == pr.PICK else [GOOD, {**GOOD, "no": "9"}]}))

    lib.model.complete = complete
    t = lib.found()
    assert asked == [pr.SEARCH, pr.PICK, pr.SEARCH, pr.BROAD] and searched == [["one skill", "another skill"], ["broad one"]]
    assert pr.BROAD != pr.PICK and "one core skill" in pr.BROAD and "Never write, change or combine one" in pr.BROAD
    assert [p["problem_no"] for p in t["problems"]] == ["2"] and t["problems"][0]["verified"]
    assert t["problems_search"] == {"outcome": "found", "sources_read": 2, "candidates_proposed": 2, "verified": 1, "rejected": 1}
    assert lib.stored()["topics"][0]["problem_searches"] == ["one skill", "another skill"] and "problems_search" not in lib.stored()["topics"][0]
    lib.found()
    assert asked.count(pr.SEARCH) == 3 and searched[2] == ["one skill", "another skill"]                        # the saved ones are used again
    text = "\n".join(lines)
    stamp = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d curriculum: topic-1: problems: "
    assert all(re.match(stamp, x) for x in lines) and '["one skill", "another skill"]' in text and URL in text
    assert "0 proposed, 0 verified, 0 rejected; the model chose none" in text and "outcome=found sources_read=2 candidates_proposed=2 verified=1 rejected=1" in text


@pytest.mark.parametrize(("case", "want"), [
    ("none", ("none_suitable", 2, 0, 0, 0)), ("rejected", ("failed_verification", 2, 2, 0, 2)), ("empty", ("no_sources", 0, 0, 0, 0)), ("broken", ("error", 0, 0, 0, 0)),
])  # fmt: skip
def test_every_way_to_find_nothing_is_told_apart(lib: Any, case: str, want: tuple[Any, ...]) -> None:
    lib.model.rows = {"none": (), "rejected": ({**GOOD, "page": 3}, {**GOOD, "no": "9"})}.get(case, (GOOD,))
    if case == "empty":
        lib.service.searcher = searcher(batch=lambda _q: [[{"title": "x", "url": "https://a.test/gone.pdf", "snippet": ""}]])
    if case == "broken":
        lib.model.complete = lambda *_a, **_k: SimpleNamespace(text="no json")
    t = lib.found()
    assert tuple(t["problems_search"].values()) == want and t["problems_status"] == "none" and t["problems"] == []


def test_the_log_has_no_tokens() -> None:
    assert pr.shown_url("https://me:pw@a.test/x/ps1.pdf?token=SECRET&x=1#SECRET") == "https://a.test/x/ps1.pdf"


def test_searches_without_a_model_are_about_the_parts_of_a_topic() -> None:
    doc, topic = {"subject": "Cooking"}, {"title": "Bread and Pastry", "summary": "Sourdough, lamination, oven control"}
    one, two = pr.queries(doc, topic), pr.queries(doc, topic, broad=True)
    assert one[0].startswith("Sourdough ") and one[1].startswith("lamination ") and len(one) == len(two) == 4 and not set(one) & set(two)
    assert pr.plan_searches([], {**doc, "topics": [], "level": ""}, {**topic, "prereqs": []}) == []


def test_text_files_can_be_read_and_binary_ones_cannot(monkeypatch: pytest.MonkeyPatch) -> None:
    text = f"# Exercises\n\n{ONE}\n\n{TWO}\n"
    for kind in ("text/plain", "text/markdown"):
        monkeypatch.setattr(ex, "fetch", lambda *_a, kind=kind, **_k: (kind, "utf-8", text.encode()))
        doc = pr.read("https://a.test/exercises.md")
        assert pr.check(doc.parts, None, "2", GOOD["begins"]) and not pr.check(doc.parts, None, "1", GOOD["begins"]) and doc.kind == "web"
        assert [p["verified"] for p in pr.picks({"problems": [{**GOOD, "page": None}]}, [doc])[0]] == [True]
    for kind, body in (("text/plain", b"1. a\0b"), ("application/zip", b"PK"), ("text/csv", b"1,2")):
        monkeypatch.setattr(ex, "fetch", lambda *_a, kind=kind, body=body, **_k: (kind, "", body))
        with pytest.raises(ex.Unreadable):
            pr.read("https://a.test/x")


# --- the exercises a model wrote -----------------------------------------------------------------------------------------------------------

def test_exercises_have_ids_and_their_answer_is_written_once(lib: Any) -> None:
    lib.service._change("maths", "topic-1", {"practice_prompts": ["Do one", "Do two"]})
    asked: list[str] = []
    lib.model.complete = lambda messages, **k: (asked.append(messages[-1].content), SimpleNamespace(text="It is **SECRET-9**."))[1]
    topic = lib.call("GET", "curriculum/maths")[1]["topics"][0]
    ids = [x["id"] for x in topic["practice"]]
    assert ids == [schema.practice_id("Do one"), schema.practice_id("Do two")] and topic["practice_prompts"] == ["Do one", "Do two"]
    assert [(x["text"], x["answer_id"]) for x in topic["practice"]] == [("Do one", ""), ("Do two", "")]
    path = f"curriculum/maths/topics/topic-1/practice/{ids[1]}/answer"
    code, out = lib.call("POST", path, {})
    assert code == 200 and out["answer"]["note"] == "It is **SECRET-9**." and out["answer"]["origin"] == "ai" and "Do two" in asked[0]
    assert lib.call("POST", path, {})[1] == out and len(asked) == 1
    page = lib.call("GET", "curriculum/maths")[1]
    assert [x["answer_id"] for x in page["topics"][0]["practice"]] == ["", out["id"]] and page["answers"][0]["origin"] == "ai" and "SECRET-9" not in json.dumps(page)
    assert lib.stored()["topics"][0]["practice_prompts"] == ["Do one", "Do two"] and "practice" not in lib.stored()["topics"][0]      # the file keeps its form
    assert lib.call("POST", "curriculum/maths/topics/topic-1/practice/ai-0/answer", {})[0] == 404
    lib.model.complete = lambda *_a, **_k: SimpleNamespace(text=" ")
    assert lib.call("POST", path.replace(ids[1], ids[0]), {})[0] == 502 and len(lib.stored()["answers"]) == 1
    assert lib.call("DELETE", f"curriculum/maths/answers/{out['id']}")[0] == 200 and lib.call("GET", "curriculum/maths")[1]["topics"][0]["practice"][1]["answer_id"] == ""


# --- a problem as it is printed, and its answer --------------------------------------------------------------------------------------------

def printed(lib: Any, monkeypatch: pytest.MonkeyPatch, *pages: list[Any]) -> dict[str, Any]:
    """The found problem, with a PDF of these lines whose pages and pieces are small images."""
    p, svc = lib.found()["problems"][0], lib.service
    image = svc.store.root / "page.png"
    image.write_bytes(png())
    monkeypatch.setattr(svc.cache, "page", lambda _c, _k, _pdf, n, *_a: (image if n <= 3 else None, 3))
    monkeypatch.setattr(svc.cache, "piece", lambda *_a: image)
    monkeypatch.setattr(problem_routes, "jpeg", lambda path: f"jpeg of {path.name}")
    monkeypatch.setattr(ex, "pdf_lines", lambda _pdf: {"pages": lay_raw(*pages), "outline": []})
    return p


def lay_raw(*pages: list[str]) -> list[Any]:
    return [[[0.15, 0.1 + 0.03 * i, 0.7, 0.02, t] for i, t in enumerate(rows)] for rows in pages]


PAGES = [t.replace("3. Prove", "Problem 3. Prove").split("\n") for t in SHEET]


def test_the_place_is_found_on_the_first_look_and_kept(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    p = printed(lib, monkeypatch, *PAGES, ["Solutions", "Problem 2. SECRET-3"])
    assert p["regions"] is None and "solution_regions" not in p
    code, out = lib.call("POST", f"{lib.top}/{p['id']}/view", {})
    assert code == 200 and out["shown"] == "crop" and out["regions"][0]["page"] == 2 and out["official"] is True
    kept = lib.stored()["topics"][0]["problems"][0]
    assert kept["regions"] == out["regions"] and (kept["solution_url"], kept["solution_page"]) == (URL, 4) and kept["solution_regions"][0]["page"] == 4
    seen = json.dumps(lib.call("GET", "curriculum/maths")[1])
    assert "solution_regions" not in seen and "SECRET-3" not in seen
    monkeypatch.setattr(ex, "pdf_lines", lambda _pdf: pytest.fail("read again"))
    assert lib.call("POST", f"{lib.top}/{p['id']}/view", {})[1] == out
    files = lib.service.problem_file
    top = ["maths", "topics", "topic-1", "problems", p["id"]]
    assert files([*top, "image", "0"])[1] == "image/png" and files([*top, "solution", "0"])
    for bad in ([*top, "image", "1"], [*top, "solution", "1"], [*top, "image", "-1"], [*top, "image", "../0"], [*top, "other", "0"], [*top[:4], "../x", "image", "0"], ["..", *top[1:], "image", "0"]):
        assert files(bad) is None, bad


def test_an_unsure_place_is_the_whole_page_and_without_a_pdf_there_is_text(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    p = printed(lib, monkeypatch, [], [], [])                    # a scan
    path = f"{lib.top}/{p['id']}/view"
    assert lib.call("POST", path, {})[1] == {"ok": True, "shown": "page", "regions": [], "official": True}        # the search had found a solution
    assert lib.stored()["topics"][0]["problems"][0]["regions"] == [] and lib.service.problem_file(["maths", "topics", "topic-1", "problems", p["id"], "image", "0"])
    monkeypatch.setattr(lib.service.cache, "fetch", lambda *_a: (_ for _ in ()).throw(ex.Unreadable("gone")))
    assert lib.call("POST", path, {})[1]["shown"] == "text" and lib.call("POST", path.replace(p["id"], "nope"), {})[0] == 404


def test_the_text_is_read_from_the_picture_once_and_used_for_marking(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    p = printed(lib, monkeypatch, *PAGES)
    asked: list[Any] = []
    says = ["I see no picture, but here is a recipe for bread with flour and water and salt.", f"```markdown\n{TWO} \\(T_{{10}}\\)\n```"]
    lib.model.complete = lambda messages, **_k: (asked.append(messages[-1]), SimpleNamespace(text=says[min(len(asked), 2) - 1]))[1]
    path = f"{lib.top}/{p['id']}/text"
    assert lib.call("POST", path, {})[0] == 502 and lib.stored()["topics"][0]["problems"][0]["statement_md"] == ""      # not this problem
    code, out = lib.call("POST", path, {})
    assert code == 200 and out["statement_md"] == TWO + r" \(T_{10}\)" and asked[0].images == ("jpeg of page.png",)
    assert lib.call("POST", path, {})[1] == out and len(asked) == 2
    row = lib.service.task_info("maths", "topic-1", "problem_set")["problems"][0]
    assert row["statement"] == out["statement_md"] and row["statement_is"] == "transcription"
    lib.crop("problem", problem_id=p["id"])                       # another picture: it has to be read again
    assert lib.stored()["topics"][0]["problems"][0]["statement_md"] == "" and "statement_is" not in lib.service.task_info("maths", "topic-1", "problem_set")["problems"][0]


def test_the_answer_is_the_users_then_the_official_then_one_that_is_written_once(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    lib.model.rows = ({k: v for k, v in GOOD.items() if not k.startswith("solution")},)
    p = printed(lib, monkeypatch, *PAGES)
    path, asked = f"{lib.top}/{p['id']}/answer", []
    lib.model.complete = lambda messages, **_k: SimpleNamespace(text='{"found":null}') if messages[0].content == solutions.FIND else (asked.append(messages[-1]), SimpleNamespace(text="SECRET-5"))[1]
    lib.call("GET", "curriculum/maths")
    assert lib.call("POST", f"{lib.top}/{p['id']}/view", {})[1]["official"] is False and not asked          # looking does not write
    code, out = lib.call("POST", path, {})
    assert code == 200 and (out["answer"]["note"], out["answer"]["origin"], out["answer"]["problem_id"]) == ("SECRET-5", "ai", p["id"])
    assert asked[0].images == ("jpeg of page.png",) and "first passage time" in asked[0].content            # no clean text yet: the picture
    assert lib.call("POST", path, {})[1] == out and len(asked) == 1 and "SECRET-5" not in json.dumps(lib.call("GET", "curriculum/maths")[1])
    reference = lib.service.grading("maths", lib.stored(), lib.stored()["topics"][0])[0]["reference_answer"]
    assert reference["note"] == "SECRET-5" and "unverified" in reference["written_by"] and "never checked" in tasks.HOW["problem_set"]
    # a new search may take the problem away; its answer stays in the library
    lib.service._replace("maths", "topic-1", [pr.new_problem(url=URL, page=2, problem_no="1")])
    assert [q["problem_no"] for q in lib.stored()["topics"][0]["problems"]] == ["1"] and lib.stored()["answers"][0]["problem_id"] == ""


def test_what_the_user_saves_is_never_called_ai_written(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    lib.model.rows = ({k: v for k, v in GOOD.items() if not k.startswith("solution")},)
    p = printed(lib, monkeypatch, *PAGES)
    lib.model.complete = lambda *_a, **_k: SimpleNamespace(text="By the model")
    path, link = f"{lib.top}/{p['id']}/answer", {"topic_id": "topic-1", "problem_id": p["id"]}
    aid = lib.call("POST", path, {})[1]["answer"]["id"]
    assert lib.call("POST", "curriculum/maths/answers", {"note": "My own", **link})[1]["id"] == aid
    (saved,) = lib.stored()["answers"]
    assert saved["note"] == "My own" and "origin" not in saved and lib.call("POST", path, {})[1]["answer"]["note"] == "My own"
    assert "written_by" not in lib.service.grading("maths", lib.stored(), lib.stored()["topics"][0])[0]["reference_answer"]
    lib.call("DELETE", f"curriculum/maths/answers/{aid}")
    lib.call("POST", path, {})
    lib.crop("answer", problem_id=p["id"], url=URL, page=3)                                                  # a picture alone: the model's words go
    (saved,) = lib.stored()["answers"]
    assert saved["note"] == "" and saved["image"] and "origin" not in saved
    lib.call("DELETE", f"curriculum/maths/answers/{saved['id']}")
    aid = lib.call("POST", path, {})[1]["answer"]["id"]
    lib.call("POST", f"curriculum/maths/answers/{aid}", {"title": "Name"})
    assert lib.stored()["answers"][0]["origin"] == "ai"
    lib.call("POST", f"curriculum/maths/answers/{aid}", {"note": "Changed"})
    assert "origin" not in lib.stored()["answers"][0] and lib.stored()["answers"][0]["md"] is True


def test_the_official_solution_comes_before_an_ai_answer_and_costs_no_model(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    p = printed(lib, monkeypatch, *PAGES, ["Solutions", "Problem 2. Infinite."])
    lib.model.complete = lambda *_a, **_k: pytest.fail("a model was asked")
    path = f"{lib.top}/{p['id']}/answer"
    out = lib.call("POST", path, {})[1]["official"]
    assert (out["url"], out["page"], out["regions"][0]["page"]) == (URL, 4, 4) and lib.stored().get("answers", []) == []
    lib.call("POST", "curriculum/maths/answers", {"note": "My own", "topic_id": "topic-1", "problem_id": p["id"]})
    assert lib.call("POST", path, {})[1]["answer"]["note"] == "My own"


# --- the published solution, looked for online before a model writes one

ANSWERED = "By symmetry and the optional stopping theorem the walk needs infinitely long on average, since the expectation diverges."
ELSEWHERE = "https://uni.test/course/sheet1_solutions"
ASKS = {**pr.new_problem(), "id": "p", "title": "First passage", "source_title": "MIT, Problem Set 1", "url": URL, "page": 2, "problem_no": "2",
        "excerpt": GOOD["begins"], "statement": TWO.removeprefix("Problem 2. ")}  # fmt: skip


def test_a_solution_must_stand_there_and_belong_to_the_problem() -> None:
    def ok(doc: pr.Doc, page: int | None, begins: str = ANSWERED[:70], **p: Any) -> bool:
        return solutions.confirm(doc, page, begins, {**ASKS, **p}) is not None
    def pdf_of(url: str, *texts: str, name: str = "x") -> pr.Doc:
        return pr.Doc(name, url, parts(*texts), "pdf")
    restated = pdf_of("https://b.test/a.pdf", "Cover", TWO, ANSWERED)
    assert ok(restated, 3) and not ok(restated, 2) and not ok(restated, 9) and not ok(restated, None)             # the page counts
    assert not ok(restated, 3, "Words that the model has made up all by itself") and not ok(restated, 2, GOOD["begins"])      # not there; only the statement
    assert not ok(pdf_of("https://b.test/a.pdf", f"{ANSWERED}\n{TWO}"), 1)                                        # it stands before the problem
    assert ok(pdf_of(SOLVED, f"Problem 2. {ANSWERED}"), 1) and not ok(pdf_of(SOLVED, f"Problem 3. {ANSWERED}"), 1)     # by the number, on the same site
    assert not ok(pdf_of("https://b.test/a.pdf", f"Problem 2. {ANSWERED}"), 1) and ok(pdf_of("https://b.test/a.pdf", f"MIT Problem Set 1\nProblem 2. {ANSWERED}"), 1)     # another book has a 2, too
    web = pr.Doc("Sheet", ELSEWHERE, [ex._part("sec", 1, 1, "Sheet", f"{TWO}\nSolution. {ANSWERED}\nProblem 3. Another one.")])
    got = solutions.confirm(web, None, ANSWERED[:70], ASKS)
    assert got and got.text == ANSWERED


def test_the_searches_and_folders_of_a_problem() -> None:
    assert solutions.queries(ASKS)[0] == "MIT, Problem Set 1 problem 2 solution" and all("  " not in q for q in solutions.queries(ASKS))
    own = {**ASKS, "url": "", "source_id": "a" * 32, "source_title": "My private file"}
    assert solutions.queries(own) and not any("private" in q for q in solutions.queries(own))
    assert solutions.folders("https://a.test/x/y/z.pdf") == ["https://a.test/x/y/", "https://a.test/x/"] and solutions.folders("https://a.test/z.pdf") == solutions.folders("") == []


LETTER = {**ASKS, "source_title": "City Contest 2018", "url": "https://c.test/2018.pdf", "problem_no": "A2",
          "excerpt": "Find all pairs of positive integers a and b for which a^2 + 1/b = 3/2018.", "statement": ""}  # fmt: skip


def test_numbers_like_a2_and_formulas_written_another_way_are_recognised() -> None:
    sheet = f"Solutions\nA1 The first one is easy and nobody needs any help with it.\nA2 {ANSWERED}\nA3 = B + 1 is not a number of a problem."
    doc = pr.Doc("2018s.pdf", "https://c.test/2018s.pdf", parts(sheet), "pdf")
    got = solutions.confirm(doc, 1, ANSWERED[:70], LETTER)
    assert got and got.numbered and solutions.confirm(doc, 1, ANSWERED[:70], {**LETTER, "problem_no": "A1"}) is None
    assert solutions.confirm(pr.Doc("x", "https://other.test/x.pdf", parts(sheet), "pdf"), 1, ANSWERED[:70], LETTER) is None          # another contest has an A2, too
    page = [ex._part("sec", 1, 1, "A2", f"Find all pairs of positive integers \\(a\\) and \\(b\\) for which \\[ a^{{2}} + \\frac{{1}}{{b}} = \\frac{{3}}{{2018}} \\]\n{ANSWERED}\nA3 Another one.")]
    got = solutions.confirm(pr.Doc("Blog", "https://blog.test/x", page), None, ANSWERED[:70], LETTER)
    assert got and got.text.startswith(ANSWERED[:40])


def test_garbled_formulas_need_the_same_source() -> None:
    asked = {**ASKS, "url": "", "source_title": "Olympiad 2019", "problem_no": "1", "excerpt": "Let Z be the set of integers. Determine all functions f such that for all integers a and b, f(2a) + 2f(b) = f(f(a+b)) + f(a) + f(b) + 3f(ab)."}
    text = f"C7. Let Z be the set of integers. Determine all functions f such that for all integers a and b, fp2aq ` 2fpbq “ fpfpa ` bqq ` fpaq.\n{ANSWERED}"
    assert solutions.confirm(pr.Doc("Olympiad 2019 solutions", "https://o.test/a.pdf", parts(text), "pdf"), 1, ANSWERED[:70], asked)
    assert solutions.confirm(pr.Doc("Lecture notes", "https://o.test/a.pdf", parts(text), "pdf"), 1, ANSWERED[:70], asked) is None


def test_the_likely_addresses_are_opened_first_and_no_result_is_lost() -> None:
    likely = solutions._likely(LETTER)
    assert min(likely("https://c.test/2018s.pdf", ""), likely("https://x.test/city-contest-2018-a2", "")) > likely("https://x.test/y", "Solutions") > likely("https://x.test/y", "Resolution of an equation") == likely("https://x.test/y", "Solving") == 0
    hits = [{"title": f"Paper {i}", "url": f"https://p.test/{i}", "snippet": ""} for i in range(14)]
    opened: list[str] = []
    solutions._read({**LETTER, "url": ""}, hits, lambda u: (opened.append(u), pr.Doc("x", u, parts("x")))[1], time.monotonic() + 5, [])
    assert sorted(opened) == sorted(h["url"] for h in hits)


def test_the_page_with_the_problem_is_always_shown() -> None:
    long = [f"Page {i}. " + "integers functions determine equation " * 60 for i in range(60)]
    long[41] = f"{'Some other text. ' * 180}\nA2 {ANSWERED}"          # far behind the usual limit of a page
    doc = pr.Doc("2018s.pdf", "https://c.test/2018s.pdf", parts(*long), "pdf")
    assert solutions._places(doc, LETTER) == [42, 43]
    rows = pr.shown(doc, {"integers", "functions"}, solutions.AT_DOC, solutions._places(doc, LETTER))
    assert any(r.startswith("[page 42]") and ANSWERED in r for r in rows) and sum(map(len, rows)) < solutions.AT_DOC + 200


def test_a_scanned_solution_sheet_is_not_no_answer_and_a_second_place_counts() -> None:
    hit = [[{"title": "x", "url": u, "snippet": ""} for u in ("https://c.test/2018_solutions.pdf", "https://blog.test/x", "https://blog.test/y")]]
    docs_there = {u: pr.Doc("Blog", u, [ex._part("sec", 1, 1, "", f"{LETTER['excerpt']}\n{ANSWERED}")]) for u in ("https://blog.test/x", "https://blog.test/y")}

    def read(url: str) -> pr.Doc:
        if url in docs_there:
            return docs_there[url]
        raise ex.Unreadable("No readable text found in this PDF (it may be scanned).")
    model = SimpleNamespace(complete=lambda *_a, **_k: SimpleNamespace(text='{"found":null}'))
    assert solutions.look("", LETTER, [model], searcher(batch=lambda _q: hit), read).outcome == "failed"
    assert solutions.look("", {**LETTER, "url": ""}, [model], searcher(batch=lambda _q: hit), read).outcome == "none"          # not known to be of this sheet
    rows = [{"doc": 1, "page": None, "begins": "Words that the model has made up all by itself"}, {"doc": 2, "page": None, "begins": ANSWERED[:70]}]
    model.complete = lambda *_a, **_k: SimpleNamespace(text=json.dumps({"found": rows}))
    assert solutions.look("", LETTER, [model], searcher(batch=lambda _q: hit), read).outcome == "found"


def test_the_page_hears_of_new_problems_before_their_pages_are_drawn(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[bool] = []
    monkeypatch.setattr(lib.service, "_warm", lambda *_a: told.append(any("problems_search" in d for _, d in lib.events)))
    lib.service.find_problems("maths", "topic-1")
    assert told == [True]


def test_a_search_ends_in_time_and_a_broken_one_is_not_a_no() -> None:
    begun = time.monotonic()
    assert solutions.look("", ASKS, [], searcher(batch=lambda _q: time.sleep(1) or []), reader, limit_s=0.05).outcome == "failed" and time.monotonic() - begun < 0.8
    assert solutions.look("", ASKS, [], searcher(batch=lambda _q: []), reader).outcome == "failed"                 # no result at all: no network
    hit = [[{"title": "x", "url": "https://a.test/gone.pdf", "snippet": ""}]]
    assert solutions.look("", {**ASKS, "url": ""}, [], searcher(batch=lambda _q: hit), reader).outcome == "none"
    assert solutions.look("", ASKS, [], searcher(batch=lambda _q: hit), reader).outcome == "failed"                 # there is something to read, but no model


def online(lib: Any, monkeypatch: pytest.MonkeyPatch, found: Any, *docs_online: pr.Doc) -> tuple[str, list[str], Any]:
    """(the path of the answer, what was asked for in order, the phases the page was told)"""
    lib.model.rows = ({k: v for k, v in GOOD.items() if not k.startswith("solution")},)
    p, steps, svc = printed(lib, monkeypatch, *PAGES), [], lib.service

    def complete(messages: list[Any], **_k: Any) -> Any:
        steps.append("look" if messages[0].content == solutions.FIND else "write")
        n = 1 + next((i for i, d in enumerate(docs_online) if d.url == (found or {}).get("url")), 0)
        shown = re.findall(r"Document (\d+): [^|]*\| (\S+)", messages[-1].content)
        at = next((int(k) for k, u in shown if found and u == found["url"]), n)
        return SimpleNamespace(text=json.dumps({"found": found and {**found, "doc": at}}) if steps[-1] == "look" else "SECRET-5")

    def read(url: str) -> pr.Doc:
        if own := next((d for d in docs_online if d.url == url), None):
            return own
        raise ex.Unreadable("nothing")
    lib.model.complete, svc.reader = complete, read
    svc.searcher = searcher(batch=lambda _q: (steps.append("search"), [[{"title": "Solutions", "url": d.url, "snippet": ""} for d in docs_online]])[1])
    return f"{lib.top}/{p['id']}/answer", steps, lambda: [d["answer_phase"] for _, d in lib.events if "answer_phase" in d]


def test_a_solution_in_a_pdf_online_comes_before_a_written_one(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    there = pr.Doc("sol", "https://uni.test/sol.pdf", parts("Cover", TWO, ANSWERED), "pdf", data=pdf("a", "b", "c"))
    path, steps, phases = online(lib, monkeypatch, {"url": there.url, "page": 3, "begins": ANSWERED[:70]}, there)
    code, out = lib.call("POST", path, {})
    assert code == 200 and (out["official"]["url"], out["official"]["page"], out["official"]["regions"]) == (there.url, 3, [])
    assert steps == ["search", "look"] and phases() == ["searching"] and not lib.stored().get("answers")
    assert lib.call("POST", path, {})[1] == out and steps == ["search", "look"]                                    # kept with the problem
    kept = lib.stored()["topics"][0]["problems"][0]
    assert (kept["solution_url"], kept["solution_page"]) == (there.url, 3) and "answer_phase" not in lib.call("GET", "curriculum/maths")[1]["topics"][0]["problems"][0]


def test_a_solution_on_a_web_page_is_kept_with_its_address(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    there = pr.Doc("Sheet", ELSEWHERE, [ex._part("sec", 1, 1, "Sheet", f"{TWO}\nSolution. {ANSWERED}")])
    path, steps, _ = online(lib, monkeypatch, {"url": there.url, "page": None, "begins": ANSWERED[:70]}, there)
    answer = lib.call("POST", path, {})[1]["answer"]
    assert (answer["origin"], answer["url"], answer["note"]) == ("web", ELSEWHERE, ANSWERED) and steps == ["search", "look"]
    lib.service._looked.clear()                                                                                    # the core was started again
    assert lib.call("POST", path, {})[1]["answer"] == answer and len(steps) == 2
    assert ANSWERED not in json.dumps(lib.call("GET", "curriculum/maths")[1])
    assert lib.service.grading("maths", lib.stored(), lib.stored()["topics"][0])[0]["reference_answer"] == {"note": ANSWERED, "found_at": ELSEWHERE}
    lib.call("POST", "curriculum/maths/answers", {"note": "My own", "topic_id": "topic-1", "problem_id": answer["problem_id"]})
    (mine,) = lib.stored()["answers"]
    assert (mine["note"], mine["url"]) == ("My own", "") and "origin" not in mine


def test_only_when_nothing_is_online_a_model_writes_and_that_is_kept(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    other = pr.Doc("Other", ELSEWHERE, [ex._part("sec", 1, 1, "Sheet", "Problem 7. Something else entirely, about bread and butter.")])
    path, steps, phases = online(lib, monkeypatch, None, other)
    seen: list[Any] = []
    write = problem_routes.write_answer
    monkeypatch.setattr(problem_routes, "write_answer", lambda *a: (seen.append(lib.call("GET", "curriculum/maths")[1]["topics"][0]["problems"][0]["answer_phase"]), write(*a))[1])
    answer = lib.call("POST", path, {})[1]["answer"]
    assert (answer["origin"], answer["online"], answer["note"]) == ("ai", "none", "SECRET-5") and steps == ["search", "look", "write"]
    assert phases() == ["searching", "writing"] and seen == ["writing"] and lib.stored()["answers"] == [answer]
    lib.service._looked.clear()
    assert lib.call("POST", path, {})[1]["answer"] == answer and len(steps) == 3                                   # looked for once, also after a restart
    lib.call("POST", f"curriculum/maths/answers/{answer['id']}", {"note": "Changed"})
    assert "online" not in lib.stored()["answers"][0]


def test_an_ai_answer_from_before_is_looked_up_once_and_the_users_never(lib: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    there = pr.Doc("Sheet", ELSEWHERE, [ex._part("sec", 1, 1, "Sheet", f"{TWO}\nSolution. {ANSWERED}")])
    path, steps, _ = online(lib, monkeypatch, None, there)
    first = lib.call("POST", path, {})[1]["answer"]

    def before() -> None:                    # as a core without the online search has saved it
        lib.service._looked.clear()
        lib.service.store.update("maths", lambda d: d["answers"][0].pop("online", None) and None)
    before()
    assert lib.call("POST", path, {})[1]["answer"] == first and steps[3:] == ["search", "look"]                    # nothing there: the same one, now with that fact
    before()
    lib.service.searcher = searcher(batch=lambda _q: [])
    assert "online" not in lib.call("POST", path, {})[1]["answer"] and "online" not in lib.stored()["answers"][0]  # the search failed: nothing is claimed
    before()
    lib.service.searcher = searcher(batch=lambda _q: [[{"title": "Solutions", "url": there.url, "snippet": ""}]])
    lib.model.complete = lambda messages, **_k: SimpleNamespace(text=json.dumps({"found": {"doc": 1, "page": None, "begins": ANSWERED[:70]}}))
    now = lib.call("POST", path, {})[1]["answer"]
    assert now["origin"] == "web" and [(a["origin"], bool(a["problem_id"])) for a in lib.stored()["answers"]] == [("ai", False), ("web", True)]
    lib.call("POST", "curriculum/maths/answers", {"note": "My own", "topic_id": "topic-1", "problem_id": now["problem_id"]})
    lib.service._looked.clear()
    lib.model.complete = lambda *_a, **_k: pytest.fail("a model was asked")
    assert lib.call("POST", path, {})[1]["answer"]["note"] == "My own"


@mac_only
def test_real_lines_and_pieces_of_a_pdf(tmp_path: Path) -> None:
    cache = PdfCache(tmp_path)
    key = cache.keep("maths", URL, pdf("Cover", "Problem 1. Compute the expected first passage time of a walk."))
    path = cache.pdf("maths", key)
    raw = cache.lines("maths", key, path)
    ((x, y, w, h, text),) = raw["pages"][1]
    assert text.startswith("Problem 1.") and 0.1 < x < 0.13 and 0.08 < y < 0.12 and w > 0.3 and h < 0.03
    (box,) = rg.statement(rg.Layout(raw), 2, "1")
    piece = cache.piece("maths", key, path, box)
    wide, high = struct.unpack(">II", piece.read_bytes()[16:24])
    assert wide > 500 and 20 < high < 200 and stat.S_IMODE(piece.stat().st_mode) == 0o600 and cache.piece("maths", key, path, box) == piece
    assert base64.b64decode(problem_routes.jpeg(piece))[:2] == b"\xff\xd8" and cache.piece("maths", key, path, {**box, "page": 9}) is None


# --- old files, grading, the name --------------------------------------------------------------------------------------------------------

def test_an_old_file_loads_and_is_not_changed(tmp_path: Path) -> None:
    source = LIVE.read_bytes() if LIVE.exists() else None
    if source is None:
        pytest.skip("only on the Mac that has this list")
    (tmp_path / LIVE.name).write_bytes(source)
    svc = CurriculumService(tmp_path, lambda: [], searcher=searcher(), check=fake_check, publish=lambda *_a: None, log=lambda _m: None)
    code, doc = svc.handle("GET", [LIVE.stem], {})
    raw = json.loads(source)
    old = [p for t in raw["topics"] for p in t.get("problems") or []]
    now = [p for t in doc["topics"] for p in t["problems"]]
    assert code == 200 and len(doc["answers"]) == len(raw.get("answers") or []) and [p["id"] for p in now] == [p["id"] for p in old]
    assert all(set(pr.new_problem()) - {"solution_regions"} <= set(p) for p in now)
    assert (tmp_path / LIVE.name).read_bytes() == source == LIVE.read_bytes()


def test_the_grader_gets_the_answer_and_the_order_to_keep_it(lib: Any) -> None:
    svc = lib.service
    svc._change("maths", "topic-1", {"practice_prompts": ["Do one"]})
    assert svc.task_info("maths", "topic-1", "problem_set")["exercises"] == ["Do one"]
    p = lib.found()["problems"][0]
    info = svc.task_info("maths", "topic-1", "problem_set")
    assert info["practice"] == ["Do one"] and "exercises" not in info and info["problems"][0]["statement"] == p["statement"] and p["statement"].startswith(TWO.removeprefix("Problem 2. "))
    assert info["problems"][0]["reference_answer"]["text_of_that_page"].startswith("Problem 2. The time is infinite")       # the solution that was found
    lib.call("POST", "curriculum/maths/answers", {"note": "It is infinite.", "topic_id": "topic-1", "problem_id": p["id"]})
    lib.crop("answer", problem_id=p["id"], url=SOLVED, page=2)
    row = svc.task_info("maths", "topic-1", "problem_set")["problems"][0]
    assert row["reference_answer"]["note"] == "It is infinite." and row["reference_answer"]["where"] == f"{SOLVED}, page 2" and "cannot see" in row["reference_answer"]["image"]
    text = tasks.note(tasks.ActiveTask("maths", "topic-1", "problem_set", "x"), svc.task_info("maths", "topic-1", "problem_set"), False)
    flat = " ".join(text.split())
    assert "It is infinite." in flat and "Use it silently" in flat and "Never quote it" in flat and "first wrong step" in flat and "must not give away an answer" in flat
    assert "reference_answer" not in json.dumps(svc.task_info("maths", "topic-1", "tutorial")) and lib.service.open_task("maths", "topic-1", {"task_kind": "problem_set"})[0] == 200


def test_teach_back_is_the_only_name() -> None:
    assert tasks.NAMES["feynman"] == "Teach back" and tasks.HOW["feynman"].startswith("Teach back.")
    for f in [*UI.glob("*.js"), *UI.glob("*.html"), *(UI.parent / "core/curriculum").glob("*.py")]:
        assert "explain back" not in f.read_text(encoding="utf-8").lower(), f.name


def test_the_new_folders_are_ignored_by_git() -> None:
    for name in (".pdf-cache/x/a.pdf", ".assets/x/a.png"):
        assert subprocess.run(["git", "check-ignore", "-q", f"data/curricula/{name}"], cwd=UI.parent, check=False).returncode == 0


# --- the page -------------------------------------------------------------------------------------------------------------------------------

@node_only
def test_crop_geometry_and_what_a_card_says() -> None:
    head = f"const K=require({json.dumps(str(UI / 'crop_select.js'))}),Q=require({json.dumps(str(UI / 'curriculum_problems.js'))});"
    topic = {"title": "T", "practice_prompts": ["AI one"], "problems": [{"title": "Passage", "source_title": "MIT", "problem_no": "2", "page": 3, "excerpt": "Compute"}]}
    d = _node(head + f"""console.log(JSON.stringify({{r:K.between({{x:.6,y:.5}},{{x:.2,y:.1}}),p:K.pixels({{x:.5,y:.5,w:.9,h:0}},100,40),line:Q.lines({json.dumps(topic)}),
      go:C.launch('problem_set',{json.dumps(topic)},'Maths'),doubt:[{{verified:true}},{{problem_no:'8',verification_status:'unverified'}},{{verification_status:'unavailable'}}].map(Q.doubt)}}))""")
    assert [round(v, 6) for v in d["r"].values()] == [0.2, 0.1, 0.4, 0.4] and d["p"] == {"x": 50, "y": 20, "w": 50, "h": 1}
    assert d["line"] == ["1. Passage (MIT, problem 2, p. 3): Compute"] and d["line"][0] in d["go"] and "AI one" not in d["go"]
    assert d["doubt"][0] == "" and "8 was not found" in d["doubt"][1] and "could not be read" in d["doubt"][2]


@node_only
def test_what_a_card_shows_of_a_statement() -> None:
    rows = [{"statement": EXAM[EXAM.index("Write") : EXAM.index("\nExercise 2")], "excerpt": BEGINS}, {"excerpt": "Compute the"}, {"excerpt": "Is it?", "statement": ""}, {}]
    assert _node(f"const Q=require({json.dumps(str(UI / 'curriculum_problems.js'))});console.log(JSON.stringify({json.dumps(rows)}.map(Q.said)))") == [ASKED, "Compute the …", "Is it?", ""]


@node_only
def test_text_from_a_pdf_does_not_stop_the_page() -> None:
    text = "Let (Bt)t≥0 be , a motion ; on (Ω,F(Ft),P) . 1 Show"
    assert "".join(p if isinstance(p, str) else p["src"] for p in _node(f"console.log(JSON.stringify(C.mathParts({json.dumps(text)})))")) == text


def test_pdfjs_is_served_from_here_and_only_loaded_by_the_preview() -> None:
    hub = Hub(0).start().serve_ui(UI)
    try:
        for name, kind in (("pdf.mjs", "text/javascript"), ("pdf.worker.mjs", "text/javascript"), ("LICENSE-pdfjs.txt", "text/plain")):
            with urllib.request.urlopen(f"http://127.0.0.1:{hub.port}/ui/pdfjs/{name}", timeout=20) as r:
                assert r.status == 200 and r.headers["Content-Type"].startswith(kind), name
    finally:
        hub.stop()
    assert "script-src 'self';" in UI_CSP and "worker-src" not in UI_CSP and "unsafe-eval" not in UI_CSP      # 'self' covers the worker
    js = (UI / "curriculum_problems.js").read_text(encoding="utf-8")
    assert "import('./pdfjs/pdf.mjs')" in js and "isEvalSupported: false" in js
    assert not [f.name for f in (UI / "index.html", UI / "app.js", UI / "curriculum.js") if "pdfjs" in f.read_text(encoding="utf-8")]


@node_only
@pytest.mark.parametrize("name", ["crop_select.js", "curriculum_problems.js"])
def test_the_new_scripts(name: str) -> None:
    js = (UI / name).read_text(encoding="utf-8")
    assert subprocess.run(["node", "--check", str(UI / name)], capture_output=True, timeout=20, check=False).returncode == 0
    assert "innerHTML" not in js and "http://" not in js and "https://" not in js and f"src: '{name}'" in (UI / "app.js").read_text(encoding="utf-8")
    assert problem_routes.MAX_NOTE == 20_000 and ("maxLength = 20000" in js or name == "crop_select.js")
