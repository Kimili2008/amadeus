"""Topic lists: schema and graph repair, storage, link checks, search, enrichment, the HTTP API. No network, no model."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.curriculum import claude_search as cs
from core.curriculum import enrich as en
from core.curriculum import links, schema
from core.curriculum.generate import parse_json, skeleton
from core.curriculum.service import CurriculumService
from core.curriculum.store import CurriculumStore
from core.dialogue.service import DialogueService
from core.hub import Hub
from core.llm.base import LLMError


def raw(n: int = 9, **needs: list[int]) -> dict[str, Any]:
    """n topics in two categories, each needing the one before; needs={"t3": [...]} overrides."""
    rows = [[i, f"Topic {i}", f"What {i} covers", 3, 2, needs.get(f"t{i}", [i - 1] if i > 1 else [])] for i in range(1, n + 1)]
    return {"categories": [{"title": "Foundations", "topics": rows[:4]}, {"title": "Core", "topics": rows[4:]}]}


class Model:
    """Answers by what it is asked for; an exception in the script is raised."""

    def __init__(self, *skeletons: Any, picks: Any = None, gate: threading.Event | None = None) -> None:
        self.skeletons, self.picks, self.gate, self.asked = list(skeletons), picks, gate, []

    def complete(self, messages: list[Any], **_k: Any) -> Any:
        system, user = messages[0].content, messages[-1].content
        self.asked.append(user)
        if system == en.PLAN:
            if self.gate is not None:
                assert self.gate.wait(5)
            out: Any = {"books": [["Good Book", "Author"]], "searches": ["course", "video"], "practice": ["Do one", "Do two", "Do three"]}
        elif system == en.CHOOSE:
            out = {"picks": self.picks or [{"n": 1, "kind": "course", "title": "Course notes", "by": "Uni", "note": "Read it"}]}
        else:
            out = self.skeletons.pop(0) if self.skeletons else raw()
        if isinstance(out, Exception):
            raise out
        return SimpleNamespace(text=out if isinstance(out, str) else json.dumps(out))


HITS = [{"title": "Course notes - Uni", "url": "https://uni.test/course", "snippet": "notes"},
        {"title": "Dead page", "url": "https://uni.test/dead", "snippet": ""}]  # fmt: skip


def searcher(**k: Any) -> en.Searcher:
    return en.Searcher(**{"web": lambda q, t: [], "get_json": lambda url: {}, "gap_s": 0, "batch": lambda qs: [HITS], **k})


def fake_check(url: str) -> str:
    return "dropped" if "dead" in url else "ok"


# --- schema and graph -----------------------------------------------------------------------------------------------------------

def test_build_gives_the_whole_schema() -> None:
    doc, repairs = schema.build(raw(), "Signals and Systems", "exam", "strong maths")
    assert doc["id"] == "signals-and-systems" and doc["stage"] == "skeleton" and repairs == {"invalid": 0, "cycles": 0}
    assert [c["title"] for c in doc["categories"]] == ["Foundations", "Core"]
    t = doc["topics"][1]
    assert t == {"id": "topic-2", "category_id": "foundations", "title": "Topic 2", "summary": "What 2 covers", "importance": 3,
                 "difficulty": 2, "prereqs": ["topic-1"], "mastery": "todo", "resources_status": "pending", "resources": [],
                 "practice_prompts": [], "teach_prompt": t["teach_prompt"],
                 "tasks": dict.fromkeys(schema.TASKS, {"status": "todo", "credits": 0, "passed_at": None, "note": ""}),
                 "starred": False, "star_reason": ""}  # fmt: skip
    assert "Teach me Topic 2 (part of Signals and Systems)" in t["teach_prompt"]
    assert "builds on Topic 1" in t["teach_prompt"] and "exam" in t["teach_prompt"]


def test_bad_values_are_repaired() -> None:
    data = raw(t2=[99, 2, 1, 1], t3="none")
    data["categories"][0]["topics"][3][3:5] = [9, "hard"]
    data["categories"][1]["topics"] += [[10, "topic 1", "again", 1, 1, []], [11, "Uses the copy", "", 1, 1, [10]], "junk", [12, ""]]
    data["categories"].append({"title": "Empty", "topics": []})
    doc, repairs = schema.build(data, "X")
    by_id = {t["id"]: t for t in doc["topics"]}
    assert by_id["topic-2"]["prereqs"] == ["topic-1"] and by_id["topic-3"]["prereqs"] == [] and repairs["invalid"] == 3
    assert (by_id["topic-4"]["importance"], by_id["topic-4"]["difficulty"]) == (3, 2)
    assert by_id["uses-the-copy"]["prereqs"] == ["topic-1"] and len(doc["topics"]) == 10 and len(doc["categories"]) == 2
    assert schema.graph_errors(doc["topics"]) == []


def test_stars_are_read_from_whatever_the_model_wrote() -> None:
    tails = [[True, " Asked in most\ninterviews "], ["yes", "x" * 99], [1, 7], [True], [False, "dropped"], ["no", "dropped"], [None], [[], {}], []]
    data = raw()
    for row, tail in zip([r for c in data["categories"] for r in c["topics"]], tails, strict=True):
        row += tail
    got = [(t["starred"], t["star_reason"]) for t in schema.build(data, "X")[0]["topics"]]
    assert got == [(True, "Asked in most interviews"), (True, "x" * 79 + "…"), (True, ""), (True, "")] + [(False, "")] * 5


def test_goals_old_and_new() -> None:
    assert schema.goal_of("Interview", "dropped") == ("interview", "") and schema.goal_of(None, 3) == ("", "")
    assert schema.goal_of("custom", " Build\n a\x00bot ") == ("custom", "Build a bot") and len(schema.goal_of("custom", "x" * 300)[1]) == 120
    assert schema.goal_text({"goal": "pass the actuarial exams"}) == "pass the actuarial exams" and schema.goal_text({}) == ""
    m = Model()
    doc = skeleton([m], "X", "custom", "", "Build a trading bot")[0]
    assert "Goal: custom: Build a trading bot\n" in m.asked[0] and (doc["goal"], doc["goal_detail"]) == ("custom", "Build a trading bot")
    assert "My goal: Build a trading bot." in doc["topics"][0]["teach_prompt"] and "custom" not in doc["topics"][0]["teach_prompt"]
    assert "Goal: custom: Build a trading bot\n" in en._about(doc, doc["topics"][0])
    skeleton([m], "X", "interview")
    assert "Goal: interview\n" in m.asked[1]


def test_cycles_are_cut_and_the_rest_is_kept() -> None:
    doc, repairs = schema.build(raw(t1=[3], t5=[4, 7], t7=[6]), "X")
    assert repairs["cycles"] == 2 and schema.graph_errors(doc["topics"]) == []
    assert sum(len(t["prereqs"]) for t in doc["topics"]) == 8     # 10 edges given, one cut from each circle


def test_graph_errors_sees_what_is_wrong() -> None:
    def t(i: str, *p: str) -> dict[str, Any]:
        return {"id": i, "prereqs": list(p)}

    assert schema.graph_errors([t("a", "b"), t("b", "a"), t("c")]) == ["cycle: a, b"]
    assert schema.graph_errors([t("a", "z")]) == ["a: unknown prerequisite z"]
    assert schema.graph_errors([t("a"), t("a")]) == ["duplicate topic id"]
    chain = [t(str(i), *([str(i + 1)] if i < 2999 else [])) for i in range(3000)]      # no recursion limit
    assert schema.repair_graph(chain) == {"invalid": 0, "cycles": 0}


@pytest.mark.parametrize("bad", [None, [], {}, {"categories": "x"}, raw(3)])
def test_no_usable_list_is_an_error(bad: Any) -> None:
    with pytest.raises(schema.CurriculumError):
        schema.build(bad, "X")


def test_slugs_are_safe_names() -> None:
    assert schema.slug("../../etc/passwd") == "etc-passwd" and schema.slug("It\u00f4's Lemma") == "ito-s-lemma"
    assert schema.ID.fullmatch(schema.slug("\u91cf\u5316")) and schema.slug("\u91cf\u5316") != schema.slug("\u91d1\u878d")
    long = schema.slug("Multivariable Calculus and Constrained Optimisation Methods")
    assert long == "multivariable-calculus-and-constrained" and len(schema.slug("x" * 99)) == 48


def test_skeleton_tries_again_then_uses_the_next_model() -> None:
    assert parse_json('Here:\n```json\n{"a": 1}\n```') == {"a": 1}
    m = Model("no json", raw())
    assert len(skeleton([m], "X")[0]["topics"]) == 9 and len(m.asked) == 2
    down, backup = Model(LLMError("down")), Model()
    assert skeleton([down, backup], "X")[0]["topics"] and len(down.asked) == 1
    with pytest.raises(schema.CurriculumError):
        skeleton([Model("{", "{")], "X")


# --- storage --------------------------------------------------------------------------------------------------------------------

def test_store_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = CurriculumStore(tmp_path / "c")
    doc = store.add(schema.build(raw(), "Maths")[0])
    second = store.add(schema.build(raw(), "Maths")[0])
    assert (doc["id"], second["id"]) == ("maths", "maths-2") and len(store.all()) == 2
    before = (tmp_path / "c/maths.json").read_bytes()

    def broken(*_a: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError, match="disk full"):
        store.update("maths", lambda d: d.update(goal="new"))
    assert (tmp_path / "c/maths.json").read_bytes() == before
    assert sorted(p.name for p in (tmp_path / "c").iterdir()) == ["maths-2.json", "maths.json"]     # no temp file left


@pytest.mark.parametrize("cid", ["../secret", "..", ".", "", "a/b", "/etc/passwd", "%2e%2e%2fsecret", "A", "a\x00", "secret.json", None])
def test_no_id_leaves_the_folder(tmp_path: Path, cid: Any) -> None:
    (tmp_path / "secret.json").write_text('{"id": "../secret", "topics": []}')
    store = CurriculumStore(tmp_path / "c")
    store.add(schema.build(raw(), "Maths")[0])
    assert store.get(cid) is None and store.delete(cid) is False and store.update(cid, lambda d: None) is None
    assert (tmp_path / "secret.json").exists()


def test_a_symlink_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / "out.json").write_text('{"id": "link", "topics": []}')
    (tmp_path / "c").mkdir()
    (tmp_path / "c/link.json").symlink_to(tmp_path / "out.json")
    store = CurriculumStore(tmp_path / "c")
    assert store.get("link") is None and not store.delete("link") and (tmp_path / "out.json").exists()


# --- links ---------------------------------------------------------------------------------------------------------------------

def answers(head: Any, get: Any = None) -> tuple[Any, list[str]]:
    asked: list[str] = []

    def fetch(method: str, url: str, _t: float) -> tuple[int, str]:
        asked.append(method)
        out = head if method == "HEAD" else get
        if isinstance(out, Exception):
            raise out
        return out if isinstance(out, tuple) else (out, url)

    return fetch, asked


@pytest.mark.parametrize(("head", "get", "want", "calls"), [
    (200, None, "ok", 1),
    ((200, "https://new.test/moved"), None, "ok", 1),           # a 301 that was followed
    (301, None, "ok", 1),
    (404, 404, "dropped", 2),
    (410, 410, "dropped", 2),
    (404, 200, "ok", 2),                                        # only HEAD is refused
    (405, 200, "ok", 2),
    (403, 403, "restricted", 2),
    (429, 429, "restricted", 2),
    (TimeoutError(), TimeoutError(), "restricted", 2),
    (urllib.error.URLError(TimeoutError()), 200, "ok", 2),
    (403, TimeoutError(), "restricted", 2),
    (503, 503, "unverified", 2),
    (ConnectionResetError(), ConnectionResetError(), "unverified", 2),
    (urllib.error.URLError(socket.gaierror(8, "unknown host")), None, "dropped", 1),
    ((200, "https://a.test/"), None, "dropped", 1),             # the page is gone: only the front page answers
])  # fmt: skip
def test_link_verdicts(head: Any, get: Any, want: str, calls: int) -> None:
    fetch, asked = answers(head, get)
    assert links.check("https://a.test/page", get=fetch) == want and len(asked) == calls


def test_a_removed_video_is_dropped() -> None:
    seen: list[str] = []

    def fetch(_m: str, url: str, _t: float) -> tuple[int, str]:
        seen.append(url)
        return (404 if "gone" in url else 200), url

    assert links.check("https://www.youtube.com/watch?v=gone", get=fetch) == "dropped"
    assert links.check("https://youtu.be/here", get=fetch) == "ok" and all("/oembed?" in u for u in seen)


@pytest.mark.parametrize("url", ["http://127.0.0.1:12394/health", "http://localhost/x", "http://192.168.1.1/", "http://[::1]/",
                                 "http://169.254.169.254/latest", "file:///etc/passwd", "http://user@example.com/"])  # fmt: skip
def test_a_result_cannot_point_at_this_mac(url: str) -> None:
    with pytest.raises(links.LocalAddress):
        links.guard(url)
    assert links.check(url) == "dropped"


def test_a_redirect_cannot_point_at_this_mac_either() -> None:
    req = urllib.request.Request("https://a.test/x", method="HEAD")
    with pytest.raises(links.LocalAddress):
        links._Redirects().redirect_request(req, None, 302, "", {}, "http://127.0.0.1:12394/state")


# --- search --------------------------------------------------------------------------------------------------------------------

def event(kind: str, *content: Any) -> str:
    return json.dumps({"type": kind, "message": {"content": list(content)}})


def test_only_the_search_tool_itself_supplies_links() -> None:
    result = 'Web search results for query: "x"\n\nLinks: [{"title":"A [1]","url":"https://a.test/1"},{"title":"B","url":"javascript:x"}]\n\nSummary, https://summary.test'
    out = "\n".join([
        event("assistant", {"type": "text", "text": 'Links: [{"title":"Made up","url":"https://fake.test"}]'}),
        event("user", {"type": "tool_result", "content": result}),
        event("user", {"type": "tool_result", "content": [{"type": "text", "text": result.replace("a.test/1", "a.test/2")}]}),
        event("user", {"type": "tool_result", "content": "Links: [broken"}),
        event("user", {"type": "tool_result", "is_error": True, "content": result}), "not json", '{"type":"result"}'])  # fmt: skip
    found = cs.parse(out)
    assert [[r["url"] for r in one] for one in found] == [["https://a.test/1"], ["https://a.test/2"]]
    assert found[0][0]["about"].startswith("Summary")


def test_claude_search_runs_with_no_other_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = tmp_path / "claude"
    line = event("user", {"type": "tool_result", "content": 'Links: [{"title":"A","url":"https://a.test/1"}]'})
    exe.write_text(f"#!/bin/sh\necho \"$@\" > '{tmp_path}/args'\ncat > '{tmp_path}/stdin'\ncat <<'END'\n{line}\nEND\n")
    exe.chmod(0o755)
    monkeypatch.setattr(cs, "cli_status", lambda *_a: cs.READY)
    assert cs.claude_search(["one", "two"], lambda: str(exe))[0][0]["url"] == "https://a.test/1"
    args = (tmp_path / "args").read_text()
    assert "--tools WebSearch --allowedTools WebSearch" in args and "--safe-mode" in args and "one" not in args.split()
    assert (tmp_path / "stdin").read_text().endswith("- one\n- two")
    monkeypatch.setattr(cs, "cli_status", lambda *_a: "not signed in")
    assert cs.claude_search(["one"], lambda: str(exe)) == []


def test_the_search_falls_back() -> None:
    api = {"openalex": {"results": [{"title": "Paper", "doi": "https://doi.org/1", "authorships": [{"author": {"display_name": "Ann"}}]}]},
           "wikipedia": {"query": {"search": [{"title": "Some page", "snippet": "<b>x</b>"}]}}}  # fmt: skip

    def refused(_q: str, _t: float) -> list[dict[str, str]]:
        raise OSError("HTTP 202")

    s = searcher(batch=lambda _q: [], web=refused, get_json=lambda url: next(v for k, v in api.items() if k in url))
    assert [r["url"] for r in s.many(["q"])[0]] == ["https://doi.org/1", "https://en.wikipedia.org/wiki/Some_page"]
    s = searcher(batch=lambda _q: [], web=lambda q, _t: [{"title": q, "url": "https://web.test", "snippet": ""}])
    assert [r[0]["title"] for r in s.many(["a", "b"])] == ["a", "b"]


# --- enrichment ----------------------------------------------------------------------------------------------------------------

def test_enrich_uses_only_links_that_were_found_and_checked() -> None:
    doc = schema.build(raw(), "X")[0]
    picks = [{"n": 1, "kind": "nonsense", "title": "Another thing entirely", "url": "https://fake.test"}, {"n": 1}, {"n": 2}, {"n": 0},
             {"n": True}, {"n": "1"}, "x"]  # fmt: skip
    m = Model(picks=picks)
    out = en.enrich(doc, doc["topics"][1], [m], searcher(), fake_check)
    assert out["resources"] == [{"title": "Course notes - Uni", "url": "https://uni.test/course", "kind": "article", "core": True,
                                 "author_or_source": "uni.test", "note": "", "link_status": "ok"}]  # fmt: skip
    assert out["practice_prompts"] == ["Do one", "Do two", "Do three"]
    counts = {k: out["metrics"][k] for k in ("candidates", "ok", "restricted", "unverified", "dropped", "chosen")}
    assert counts == {"candidates": 2, "ok": 1, "restricted": 0, "unverified": 0, "dropped": 1, "chosen": 1}
    assert "uni.test/course" in m.asked[-1] and "dead" not in m.asked[-1]


def pick(n: int, kind: str = "course", core: Any = False, note: str = "") -> dict[str, Any]:
    return {"n": n, "kind": kind, "core": core, "title": f"Page {n}", "by": "", "note": note}


def pages(n: int) -> tuple[list[dict[str, str]], dict[str, str]]:
    hits = [{"title": f"Page {i}", "url": f"https://uni.test/{i}", "snippet": ""} for i in range(1, n + 1)]
    return hits, {h["url"]: "ok" for h in hits}


def chosen(*rows: dict[str, Any]) -> list[dict[str, Any]]:
    return en._picks({"picks": list(rows)}, *pages(12))


def test_a_topic_gets_a_short_path_with_practice_last() -> None:
    out = chosen(pick(4, "problem_set"), pick(1), pick(2, "paper"), pick(3, "video"), pick(5), pick(6), pick(7, "textbook", True), pick(8))
    assert [r["title"] for r in out] == ["Page 1", "Page 2", "Page 3", "Page 7", "Page 4"]      # the cap never cuts a core item
    assert [r["kind"] for r in out] == ["course", "paper", "video", "textbook", "problem_set"]
    assert [r["core"] for r in out] == [False, False, False, True, False]


def test_one_or_two_are_core() -> None:
    assert [r["core"] for r in chosen(*(pick(i, core=True) for i in range(1, 8)))] == [True, True, False, False, False]
    assert [r["core"] for r in chosen(pick(1), pick(2, core="yes"), pick(3))] == [True, False, False]


@pytest.mark.parametrize(("given", "want"), [
    ("Ch. 8", "Ch. 8"), ("", ""), (None, ""), ("Use after ISLP.", "Use after ISLP"),
    ("Classic text. Read it slowly and twice.", "Classic text"), ("Vol. II, Ch. 3", "Vol. II, Ch. 3"),
    ("Accessible slides on martingales, stopping times and optional stopping, with worked examples", "Accessible slides on martingales"),
    ("Worked solutions to check your own attempts on the many book exercises", "Worked solutions to check your own attempts"),
])  # fmt: skip
def test_notes_are_a_few_words(given: Any, want: str) -> None:
    assert en._note(given) == want


def test_sources_are_short_and_not_made_up() -> None:
    url = "https://www.statlearning.com/x"
    assert en._source("Joseph K. Blitzstein, Jessica Hwang", "Blitzstein & Hwang", url) == "Blitzstein & Hwang"
    assert en._source("David Williams", "Someone Else", url) == "David Williams"
    assert en._source("", "Harvard", url) == "Harvard" and en._source("", "", url) == "statlearning.com"
    assert en._source("Trevor Hastie, Robert Tibshirani, Jerome Friedman", "", url) == "Trevor Hastie, Robert Tibshirani"


def test_too_few_picks_are_asked_for_again_then_kept() -> None:
    hits, status = pages(6)
    m = Model(picks=[pick(1), pick(2)])
    assert len(en._choose([m], "p", hits, status)) == 2 and len(m.asked) == 2
    m = Model(picks=[pick(1), pick(2), pick(3)])
    assert len(en._choose([m], "p", hits, status)) == 3 and len(m.asked) == 1


def test_kinds_old_and_new() -> None:
    for kind in ("textbook", "course", "article", "video", "problem_set", "paper"):
        assert schema.kind_of(kind) == kind
    assert [schema.kind_of(k) for k in ("Problem set", "problem-set", "lecture notes", "website", "", None, 3)] == [
        "problem_set", "problem_set", "course", "article", "article", "article", "article"]  # fmt: skip


def test_nothing_found_is_an_error_not_an_invention() -> None:
    doc = schema.build(raw(), "X")[0]
    with pytest.raises(schema.CurriculumError, match="no working links"):
        en.enrich(doc, doc["topics"][0], [Model()], searcher(batch=lambda _q: []), fake_check)


def test_the_same_page_counts_once() -> None:
    a = {"title": "a", "url": "https://www.a.test/x/"}
    assert en.collect([lambda: [[a], [{"title": "b", "url": "http://a.test/x"}, {"title": "c", "url": "https://a.test/y z"}]]]) == [a]


# --- the HTTP API --------------------------------------------------------------------------------------------------------------

@pytest.fixture
def api(tmp_path: Path) -> Any:
    hub = Hub(port=0)
    state = SimpleNamespace(model=Model(), events=[], hub=hub)
    state.service = CurriculumService(tmp_path / "curricula", lambda: [state.model] if state.model else [], searcher=searcher(),
                                      check=fake_check, publish=lambda n, d: state.events.append((n, d)), log=lambda _m: None)  # fmt: skip
    dialogue = DialogueService("core")
    dialogue.curriculum = state.service
    dialogue.register(hub)
    hub.start()

    def call(method: str, path: str, body: Any = None, headers: dict[str, str] | None = None) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{hub.port}/api/{path}", method=method, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def settled(cid: str) -> dict[str, Any]:
        for _ in range(500):
            doc = call("GET", f"curriculum/{cid}")[1]
            if doc["stage"] != "enriching":
                return doc
            time.sleep(0.01)
        raise AssertionError("still enriching")

    state.call, state.settled = call, settled
    yield state
    hub.stop()


def test_generate_list_get_progress_delete(api: Any) -> None:
    code, doc = api.call("POST", "curriculum/generate", {"subject": " Maths ", "goal": "exam", "level": "first year"})
    assert code == 200 and doc["id"] == "maths" and doc["subject"] == "Maths" and doc["stage"] == "skeleton" and len(doc["topics"]) == 9
    assert api.call("GET", "curriculum/maths") == (200, doc)
    code, out = api.call("POST", "curriculum/maths/progress", {"topic_id": "topic-1", "mastery": "done"})
    assert code == 200 and out["topic"]["mastery"] == "done" and out["stats"] == {
        "total": 9, "done": 1, "learning": 0, "enriched": 0, "credits_earned": 0}  # fmt: skip
    code, out = api.call("GET", "curricula")
    assert code == 200 and [(c["id"], c["stage"], c["stats"]["done"]) for c in out["curricula"]] == [("maths", "skeleton", 1)]
    assert "topics" not in out["curricula"][0]
    assert api.call("DELETE", "curriculum/maths") == (200, {"ok": True, "id": "maths"})
    assert api.call("DELETE", "curriculum/maths")[0] == 404 and api.call("GET", "curricula")[1]["curricula"] == []


def test_bad_requests(api: Any) -> None:
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    assert api.call("POST", "curriculum/generate", {"subject": " "})[0] == 400
    assert api.call("POST", "curriculum/generate", {"subject": 5})[0] == 400
    assert api.call("POST", "curriculum/maths/progress", {"topic_id": "topic-1", "mastery": "expert"})[0] == 400
    assert api.call("POST", "curriculum/maths/progress", {"topic_id": "nope", "mastery": "done"})[0] == 404
    for method, path in (("GET", "curriculum/nope"), ("POST", "curriculum/nope/enrich"), ("POST", "curriculum/maths/topics/nope/enrich"),
                         ("POST", "curriculum/maths"), ("DELETE", "curriculum/maths/topics"), ("DELETE", "other")):  # fmt: skip
        assert api.call(method, path, {} if method == "POST" else None)[0] == 404
    api.model = Model("junk", "junk")
    assert api.call("POST", "curriculum/generate", {"subject": "Y"}) == (502, {"ok": False, "error": "the list could not be written"})
    api.model = None
    assert api.call("POST", "curriculum/generate", {"subject": "Y"})[0] == 503


@pytest.mark.parametrize("cid", ["..%2f..%2fsecret", "%2e%2e", "../../secret", "..", "maths.json"])
def test_http_path_traversal(api: Any, tmp_path: Path, cid: str) -> None:
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    (tmp_path / "secret.json").write_text('{"id": "secret", "topics": []}')
    assert api.call("GET", f"curriculum/{cid}")[0] == 404 and api.call("DELETE", f"curriculum/{cid}")[0] == 404
    assert (tmp_path / "secret.json").exists() and (tmp_path / "curricula/maths.json").exists()


def test_another_site_cannot_delete(api: Any) -> None:
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    assert api.call("DELETE", "curriculum/maths", headers={"Origin": "https://evil.test"})[0] == 403
    assert api.call("GET", "curriculum/maths")[0] == 200


def test_enrich_one_topic(api: Any, tmp_path: Path) -> None:
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    gate = threading.Event()
    api.model = Model(gate=gate)
    code, out = api.call("POST", "curriculum/maths/topics/topic-2/enrich", {})
    assert code == 202 and out["topic"]["resources_status"] == "loading" and out["stage"] == "enriching"
    assert "loading" not in (tmp_path / "curricula/maths.json").read_text()     # a restart now leaves it pending
    api.call("POST", "curriculum/maths/progress", {"topic_id": "topic-2", "mastery": "learning"})
    gate.set()
    topic = api.settled("maths")["topics"][1]
    assert topic["resources_status"] == "done" and topic["mastery"] == "learning"      # neither change lost the other
    assert [r["url"] for r in topic["resources"]] == ["https://uni.test/course"] and len(topic["practice_prompts"]) == 3
    assert api.events[-1] == ("curriculum_topic", {"id": "maths", "topic_id": "topic-2", "resources_status": "done"})
    asked = len(api.model.asked)
    assert api.call("POST", "curriculum/maths/topics/topic-2/enrich", {})[0] == 200 and len(api.model.asked) == asked     # cached
    assert api.call("POST", "curriculum/maths/topics/topic-2/enrich", {"force": True})[0] == 202
    api.settled("maths")
    assert len(api.model.asked) > asked


def test_enrich_everything_in_the_background(api: Any) -> None:
    code, doc = api.call("POST", "curriculum/generate", {"subject": "Maths", "enrich": True})
    assert code == 200 and len(doc["topics"]) == 9
    doc = api.settled("maths")
    assert doc["stage"] == "ready" and {t["resources_status"] for t in doc["topics"]} == {"done"}
    assert api.call("POST", "curriculum/maths/enrich", {}) == (202, {"ok": True, "queued": 0})


def test_a_list_saved_before_core_and_paper_still_works(api: Any, tmp_path: Path) -> None:
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    path = tmp_path / "curricula/maths.json"
    doc = json.loads(path.read_text())
    old = [{"title": f"Old {i}", "url": f"https://uni.test/{i}", "kind": "textbook", "author_or_source": "Uni",
            "note": "A long note from before. With two sentences.", "link_status": "ok"} for i in range(7)]  # fmt: skip
    doc["topics"][0].update(resources=old, resources_status="done")
    path.write_text(json.dumps(doc))
    code, out = api.call("POST", "curriculum/maths/progress", {"topic_id": "topic-1", "mastery": "done"})
    assert code == 200 and out["topic"]["resources"] == old       # all seven, unchanged
    assert api.call("GET", "curriculum/maths")[1]["topics"][0]["resources"] == old


def test_a_custom_goal_needs_its_words(api: Any) -> None:
    for detail in ({}, {"goal_detail": " \n"}, {"goal_detail": 5}):
        assert api.call("POST", "curriculum/generate", {"subject": "Maths", "goal": "custom", **detail})[0] == 400
    assert api.model.asked == []
    code, doc = api.call("POST", "curriculum/generate", {"subject": "Maths", "goal": "custom", "goal_detail": "Build a bot"})
    assert code == 200 and (doc["goal"], doc["goal_detail"]) == ("custom", "Build a bot")
    assert api.call("GET", "curricula")[1]["curricula"][0]["goal_detail"] == "Build a bot"


def test_a_star_is_toggled_and_keeps_its_reason(api: Any, tmp_path: Path) -> None:
    data = raw()
    data["categories"][0]["topics"][0] += [True, "Asked often"]
    api.model = Model(data)
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    path, saved = tmp_path / "curricula/maths.json", "curriculum/maths/topics/topic-1/star"
    for on in (False, True):
        code, out = api.call("POST", saved, {"starred": on})
        assert code == 200 and (out["topic"]["starred"], out["topic"]["star_reason"]) == (on, "Asked often")
        assert json.loads(path.read_text())["topics"][0]["starred"] is on
    before = path.read_bytes()
    for bad in ({}, {"starred": 1}, {"starred": "true"}, {"starred": None}):
        assert api.call("POST", saved, bad)[0] == 400
    assert api.call("POST", "curriculum/maths/topics/nope/star", {"starred": True})[0] == 404
    assert api.call("POST", "curriculum/nope/topics/topic-1/star", {"starred": True})[0] == 404 and path.read_bytes() == before


def test_a_list_saved_before_the_stars_still_works(api: Any, tmp_path: Path) -> None:
    api.call("POST", "curriculum/generate", {"subject": "Maths", "goal": "interest"})
    path = tmp_path / "curricula/maths.json"
    doc = json.loads(path.read_text())
    del doc["goal_detail"]
    for t in doc["topics"]:
        del t["starred"], t["star_reason"]
    path.write_text(json.dumps(doc))
    topics = api.call("GET", "curriculum/maths")[1]["topics"]
    assert {(t["starred"], t["star_reason"]) for t in topics} == {(False, "")}
    assert api.call("POST", "curriculum/maths/topics/topic-2/star", {"starred": True})[1]["topic"]["starred"] is True


def test_a_topic_the_user_opens_goes_first(api: Any) -> None:
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    api.service.workers = 1
    gate = threading.Event()
    api.model = Model(gate=gate)
    api.call("POST", "curriculum/maths/enrich", {})
    api.call("POST", "curriculum/maths/topics/topic-9/enrich", {})
    for _ in range(200):
        if len(api.model.asked) == 2:
            break
        time.sleep(0.01)
    assert "Topic: Topic 9" in api.model.asked[1]      # beside the one that was running, before the seven that wait
    assert api.call("DELETE", "curriculum/maths")[0] == 200 and not api.service._queue
    gate.set()
    for _ in range(200):
        if not api.service._active:
            break
        time.sleep(0.01)
    assert api.call("GET", "curriculum/maths")[0] == 404      # work that finishes late does not bring it back


def test_a_failed_topic_says_so_and_can_be_tried_again(api: Any) -> None:
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    good = api.service.searcher
    api.service.searcher = searcher(batch=lambda _q: [])
    api.call("POST", "curriculum/maths/topics/topic-1/enrich", {})
    topic = api.settled("maths")["topics"][0]
    assert topic["resources_status"] == "error" and topic["resources"] == []
    api.service.searcher = good
    assert api.call("POST", "curriculum/maths/topics/topic-1/enrich", {})[0] == 202
    assert api.settled("maths")["topics"][0]["resources_status"] == "done"
