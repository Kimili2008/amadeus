"""AMA-130: the learning loop, Scope, the adaptive tutorial on its board, board_render, marking on the board, bundled fonts."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.board import render as rd
from core.board import tutor as tt
from core.board.course import Course
from core.curriculum import schema, tasks
from core.curriculum.enrich import _about
from core.curriculum.generate import skeleton
from core.curriculum.service import CurriculumService
from core.tools.registry import Tier, ToolRegistry
from tests.test_board import JPEG, Model, service, turn
from tests.test_board_ui import node
from tests.test_curriculum import Model as Planner
from tests.test_curriculum import raw
from tests.test_ui84fix3 import _between, node_only

UI = Path(__file__).resolve().parents[1] / "ui"
FIG = {"math": r"\int_0^t \theta\,ds", "code": {"lang": "python", "text": "def f(x):\n    return x"},
       "plot": {"x": [0, 1], "series": [{"expr": "x^2", "label": "x^2"}]},
       "circuit": [{"el": "SourceV", "dir": "up", "label": "V", "id": "V"}, {"el": "Resistor", "dir": "right"}, {"el": "Line", "to": "V.start"}]}  # fmt: skip


def js(name: str) -> str:
    return (UI / name).read_text(encoding="utf-8")


def lists(tmp_path: Path, *planned: Any) -> tuple[CurriculumService, Planner]:
    model = Planner(*planned)
    return CurriculumService(tmp_path / "curricula", lambda: [model], log=lambda _m: None), model


def course(tmp_path: Path, *script: str, key: str = "tutorial") -> tuple[Any, list[Any], Any, str, CurriculumService]:
    """A board of topic 1 of a list, with a model that writes `script`."""
    cur, _ = lists(tmp_path)
    cid = cur.generate({"subject": "Maths", "goal": "exam", "level": "2nd year", "scope": "deep"})[1]["id"]
    cur._change(cid, "topic-1", {"practice_prompts": ["Derive $df$ for $f(B_t)$."]})
    model = Model(*script)
    s, sent = service(tmp_path, model)
    s.course = Course(cur)
    code, body = s.open({"key": f"{cid}/topic-1/{key}", "statement": "Topic 1"})
    assert code == 200
    return s, sent, model, body["board"]["id"], cur


def reviewed(cur: CurriculumService, kind: str, result: str, note: str, pid: str = "") -> None:
    cur.judged(tasks.ActiveTask("maths", "topic-1", kind, "", problem_id=pid), tasks.Verdict(result, note))


# --- 1. the order of the loop, and what the tutorial knows ------------------------------------------------------------------------

def test_the_loop_is_teach_back_then_problems_then_tutorial() -> None:
    assert schema.TASKS == tuple(tasks.NAMES) == ("feynman", "problem_set", "tutorial")
    assert re.findall(r"^    \['(feynman|problem_set|tutorial)', '", _between(js("curriculum.js"), "const TASKS = [", "const launch ="), re.M) == list(schema.TASKS)


def test_the_tutorial_reads_the_last_verdict_on_each_piece_of_work(tmp_path: Path) -> None:
    cur, _ = lists(tmp_path)
    cur.generate({"subject": "Maths"})
    assert "earlier_work" not in cur.task_info("maths", "topic-1", "tutorial")
    reviewed(cur, "feynman", "pass", "clear on the idea")
    reviewed(cur, "problem_set", "retry", "old")
    reviewed(cur, "problem_set", "retry", "lost the second-order term")
    reviewed(cur, "tutorial", "retry", "its own")
    got = cur.task_info("maths", "topic-1", "tutorial")["earlier_work"]
    assert [(x["task"], x["result"], x["what_it_showed"]) for x in got] == [("Teach back", "pass", "clear on the idea"), ("Problem set", "retry", "lost the second-order term")]
    assert "earlier_work" not in cur.task_info("maths", "topic-1", "feynman")
    for n in range(30):
        reviewed(cur, "problem_set", "retry", str(n))
    topic = cur.store.get("maths")["topics"][0]
    assert len(topic["reviews"]) == schema.MAX_REVIEWS and topic["tasks"]["problem_set"]["status"] == "todo"        # a retry earns nothing


# --- 2, 3. the tutorial's turns ----------------------------------------------------------------------------------------------------

ANSWER = "LINE: @1\nPEN: cross @1\nNOTE: You dropped $dt$.\nNOTE: Which term is of order $dt$, and why?\nSAY: Which term survives, and why?"


def test_a_tutorial_begins_with_a_question_from_earlier_work(tmp_path: Path) -> None:
    s, sent, model, sid, cur = course(tmp_path, "NOTE: Why does the square survive?\nSAY: Why does the square survive?")
    reviewed(cur, "problem_set", "retry", "lost the second-order term")
    code, out = s.tutor({"id": sid, "rid": "r", "kind": "turn", "phase": "begin", "lines": []})
    assert code == 200 and out["shown"] and out["notes"] == [{"part": "note", "rows": ["Why does the square survive?"]}] and out["lane"] == "ask"
    asked = model.seen[-1][0][-1].content
    assert "lost the second-order term" in asked and "deep:" in asked and "2nd year" in asked and "exam" in asked      # level, goal, scope
    assert tasks.HOW["tutorial"] in asked and tasks.QUALITY in asked and "mental arithmetic" in asked
    assert ("board", "say", "Why does the square survive?") in sent


def test_an_answer_is_answered_and_an_unfinished_one_is_left_alone(tmp_path: Path) -> None:
    s, _, _, sid, cur = course(tmp_path, ANSWER, "NONE", ANSWER + "\nVERDICT: pass | argued it from the scaling")
    out = s.tutor(turn(sid, "turn", phase="answer"))[1]
    assert out["shown"] and out["pens"] == [{"shape": "cross", "line": "@1"}] and len(out["notes"][0]["rows"]) == 2
    assert not s.tutor(turn(sid, "turn", phase="answer"))[1]["shown"]
    assert s.tutor(turn(sid, "turn", phase="said"))[0] == 400                      # nothing was said
    assert s.tutor(turn(sid, "turn", phase="said", question="It scales like dt"))[1]["verdict"]["result"] == "pass"
    assert cur.store.get("maths")["topics"][0]["tasks"]["tutorial"]["status"] == "passed"


def test_only_a_tutorial_has_turns(tmp_path: Path) -> None:
    s, _, model, sid, _ = course(tmp_path, key="problem_set")
    before = len(model.seen)
    assert s.tutor(turn(sid, "turn", phase="begin"))[0] == 400 and len(model.seen) == before


@node_only
def test_a_tutorial_speaks_by_itself_and_the_switch_for_replies_mutes_it() -> None:
    said = [["pause", "tutorial"], ["ask", "tutorial"], ["grade", "tutorial"], ["grade", "problem_set"], ["ask", ""], ["pause", "problem_set"], ["tool", ""]]
    assert node(f"return {json.dumps(said)}.map(a => C.speaks(...a))") == [True] * 5 + [False] * 2       # a hint nobody asked for is silent
    assert "C.speaks(r.kind, taskKind()) && o.say(value, taskKind())" in js("board.js")
    say = re.search(r"say: (\(t, task\) => \{.*?return true; \})", js("app.js"))
    assert say
    code = ("const run = speak => { const posts = [], CORE_VOICE = true, PREF = {speak}, OB = {say: 0}, micBack = () => {}, postJSON = (p, b) => { posts.push([p, b]); return Promise.resolve({status: 200}); };"
            f"const say = {say[1]}; return [say('Why?', 'tutorial'), posts]; }}; return [run(true), run(false)];")
    assert node(code) == [[True, [["/voice/say", {"text": "Why?", "task_kind": "tutorial"}]]], [False, []]]


# --- 4. marking on the board ---------------------------------------------------------------------------------------------------------

GRADE = """VERDICT: retry | The second-order term is missing.
PEN: tick @1
PEN: cross @2
NOTE: The first line is right.
NOTE: The second drops $\\frac{1}{2}f_{xx}dt$.
SOLUTION: Expand to second order: $df = f_x dB + \\frac{1}{2} f_{xx} dB^2$.
SOLUTION: Then $dB^2 = dt$.
BOARD_RENDER: {"kind":"math","source":"df = f_x\\\\,dB + \\\\frac{1}{2} f_{xx}\\\\,dt"}
SAY: One term is missing."""


def test_a_solution_is_marked_on_its_board_and_kept_for_the_tutorial(tmp_path: Path) -> None:
    s, sent, model, sid, cur = course(tmp_path, GRADE, key="problem_set")
    items = {"mine": {"id": "mine", "type": "typed", "raw": "x"}}
    s.store.save(sid, {"items": items, "now": ["mine"]})
    code, out = s.grade({**turn(sid), "pages": [{"lines": ["x^2 = 1"], "picture": JPEG}]})
    assert code == 200 and out["verdict"] == {"result": "retry", "reason": "The second-order term is missing."}
    assert [n["part"] for n in out["notes"]] == ["note", "solution"] and [p["shape"] for p in out["pens"]] == ["tick", "cross"] and out["renders"][0]["kind"] == "math"
    assert {n for n, *_ in sent} == {"board"} and [k for _, k, _ in sent].count("note") == 2         # nothing goes to the chat
    doc = s.store.load(sid)
    assert doc["items"] == items and doc["now"] == ["mine"]                                           # the core writes nothing into the work
    message = model.seen[-1][0][-1]
    assert message.images == (JPEG,) and "x^2 = 1" in message.content
    topic = cur.store.get("maths")["topics"][0]
    assert topic["tasks"]["problem_set"]["status"] == "in_progress" and "second drops" in topic["reviews"][0]["note"] and "One term is missing." in topic["reviews"][0]["note"]


@pytest.mark.parametrize(("body", "code"), [({"pages": [{"lines": []}]}, 422), ({"rid": ""}, 400), ({"id": "0123456789ab"}, 404)])
def test_what_cannot_be_marked_is_said_and_no_model_is_asked(tmp_path: Path, body: dict[str, Any], code: int) -> None:
    s, _, model, sid, _ = course(tmp_path, key="problem_set")
    before = len(model.seen)
    assert s.grade({**turn(sid), "pages": [{"lines": ["x"]}], **body})[0] == code and len(model.seen) == before


def test_a_held_problem_is_not_marked(tmp_path: Path) -> None:
    s, _, _, sid, cur = course(tmp_path, key="problem_set")
    cur.guard = SimpleNamespace(problem=lambda *_a: True, sources=lambda _c: ())
    assert s.grade({**turn(sid), "pages": [{"lines": ["x"]}]})[0] == 403


@node_only
def test_submit_on_the_board_stays_there_and_a_file_from_the_list_still_goes_to_the_chat() -> None:
    send = _between(js("app.js"), "      send: async work => {", "      board: async send =>").strip().rstrip(",").removeprefix("send: ")
    code = f"""const run = async page => {{ const log = [], OB = {{b: {{grade: async w => {{ log.push('grade'); return ''; }}}}}}, what = {{task: {{}}, board: null}}, boardBtn = {{}};
      const showPage = p => log.push('page ' + p), sendTurn = () => log.push('chat'), postJSON = async p => {{ log.push(p); return {{status: 200, body: {{ok: true, text: 't'}}}}; }};
      const send = {send}; await send({{pages: []}}); return log; }}; Promise.all([run('board'), run('curriculum')]).then(r => console.log(JSON.stringify(r)));"""
    r = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-500:]
    assert json.loads(r.stdout) == [["grade"], ["/api/curriculum-task/submit", "page home", "chat"]]


@node_only
def test_the_marking_never_covers_the_work() -> None:
    got = node("""const out = []; for (const W of [700, 1100, 1500]) for (const right of [300, 700, 1050]) { const work = [44, 120, right, 420], taken = [[44, 120, right, 200], [44, 300, Math.min(right, 260), 420], [W - 280, 0, W, 210]];
      const a = C.besidePlace(work, 380, 220, taken, {w: W}, null), A = [a.x, a.y, a.x + 380, a.y + 220], b = C.besidePlace(work, 380, 300, [...taken, A], {w: W}, A), B = [b.x, b.y, b.x + 380, b.y + 300];
      out.push([A, B].some(q => taken.some(t => C.meets(q, t))) || C.meets(A, B)); } return out;""")
    assert got == [False] * 9


@node_only
def test_a_formula_in_a_note_is_left_as_it_was_written() -> None:
    text = r"So $df = f_x\,dB_t + \frac{1}{2} f_{xx}\,(dB_t)^2$, and f_xx is 2."
    assert node(f"return C.typeset({json.dumps(text)})") == text.replace("and f_xx", "and $f_{xx}$")


@node_only
@pytest.mark.parametrize(("row", "whole"), [("(dB_t)^2 = dt", True), ("x = 2", True), ("the f_x term is missing", False), ("size of $h$?", False), ("which rule?", False)])
def test_a_row_that_is_one_formula_is_set_as_one(row: str, whole: bool) -> None:
    got = node(f"return C.rowText({json.dumps(row)})")
    assert (got[0] == got[-1] == "$" and got.count("$") == 2) if whole else got == node(f"return C.typeset({json.dumps(row)})")


def test_a_note_does_not_wear_the_class_of_the_app_notices() -> None:
    assert "'bd-c-' + c" in js("board.js") and ".bd-render .b{" not in js("board.css")                         # .b is a button
    assert re.search(r"^\.note\{", js("app.css"), re.M) and "'bd-note ' + it.part" not in js("board.js")      # .note is a notice, seen only while it is on


# --- round 2: written in key points, explained aloud, marked with the pen ---------------------------------------------------------------

def test_the_board_gets_key_points_and_the_voice_the_explanation() -> None:
    assert "You explain by voice and write only what is worth keeping in view" in tt.SYSTEM and "Never a paragraph" in tt.SYSTEM and "whole sentences" not in tt.SYSTEM
    assert "at most 130 words" in tt.GRADE and "only its key equations" in tt.GRADE and "at most 110 words" in tt.TURN and "at most 80 words" in tt.ASK
    assert all("PEN:" in job for job in (tt.SYSTEM, tt.ASK, tt.TURN, tt.GRADE)) and "your first means" in tt.SYSTEM


def test_a_bar_between_a_formula_and_its_cue_is_not_written() -> None:
    r = tt.Reader(lambda *_: None, rich=True)
    r.feed("NOTE: $x = 2$ | check\nNOTE: $P(A | B)$ grows\n")
    assert r.end()["notes"][0]["rows"] == ["$x = 2$ check", "$P(A | B)$ grows"]


def test_a_wall_of_writing_is_cut_and_a_long_explanation_is_not() -> None:
    said = "The first line holds, and the second one leaves out a term. " * 12
    r = tt.Reader(lambda *_: None, lines=("@1",), rich=True)
    r.feed("VERDICT: retry | x\n" + "NOTE: a\n" * 20 + "SOLUTION: b\n" * 20 + f"SAY: {said}\n")
    parts = r.end()
    assert [(n["part"], len(n["rows"])) for n in parts["notes"]] == [("note", 5), ("solution", 6)] and parts["say"] == said.strip()
    quiet = tt.Reader(lambda *_: None, lines=("@1",), pause=True)
    quiet.feed(f"LINE: @1 | 1 1 1\nMARK: a\nSAY: {said}\n")
    assert len(quiet.end()["say"]) <= tt.MAX_SAY


@pytest.mark.parametrize(("sent", "pen"), [
    ("tick @1", {"shape": "tick", "line": "@1"}), ("circle @2 0.55-0.8", {"shape": "circle", "line": "@2", "span": [0.55, 0.8]}),
    ("underline @1 0 - 0.4", {"shape": "underline", "line": "@1", "span": [0.0, 0.4]}), ("circle @2 0.8-0.2", {"shape": "circle", "line": "@2"}),
    ("arrow @2 1 | + \\frac{1}{2} f_{xx}", {"shape": "arrow", "line": "@2", "span": [1.0, 1.0], "text": "+ 1/2 f_{xx}"}),
    ("arrow @2 | circle the sign", {"shape": "arrow", "line": "@2", "text": "circle the sign"}), ("cross @2 0.1-0.4", {"shape": "cross", "line": "@2"}),
    ("circle @9", None), ("wave @1", None),
])  # fmt: skip
def test_a_pen_mark_can_be_for_one_term(sent: str, pen: dict[str, Any] | None) -> None:
    assert tt.pen_of(sent, ("@1", "@2")) == pen


@node_only
def test_a_pen_mark_takes_the_size_of_the_term_and_stands_clear_of_others() -> None:
    signs = "[[100, 10, 120, 40], [130, 20, 150, 30], [160, 5, 190, 45], [200, 10, 220, 40]]"
    assert node(f"return C.termBox([100, 0, 220, 50], {signs}, [.45, .8])") == [160, 5, 190, 45]
    assert node(f"return C.termBox([100, 0, 220, 50], {signs}, [.9, 1])") == [200, 10, 220, 40]
    assert node("return C.termBox([100, 0, 200, 50], [], [.5, .75])") == [150, 0, 175, 50]
    first, second = node("const a = C.penPlace([0, 0, 100, 40], 22, 22, []); return [a, C.penPlace([0, 0, 100, 40], 34, 22, [a])]")
    assert first == [116, 9, 138, 31] and second[0] > first[2]


def test_the_words_under_the_orb_keep_their_place_until_they_have_faded() -> None:
    css = js("board.css")
    gone = re.search(r"\.bd-sub\{(opacity[^}]*)\}", css)
    assert gone and "max-height:0" in gone[1] and "opacity 1s linear" in gone[1] and "max-height 0s linear 1s" in gone[1]
    assert not re.search(r"\.bd-sub[^{]*\{[^}]*position:absolute", css)


# --- 5. Scope -----------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("sent", "kept", "asked"), [
    ({"scope": "deep"}, ("deep", ""), "Scope: deep: "), ({"scope": "Fast", "scope_detail": "x"}, ("fast", ""), "Scope: fast: "),
    ({"scope": "custom", "scope_detail": " only proofs "}, ("custom", "only proofs"), "Scope: custom: only proofs"),
    ({"scope": "custom"}, ("custom", ""), "Scope: you decide"), ({}, ("", ""), ""), ({"scope": "huge"}, ("", ""), ""),
])  # fmt: skip
def test_scope_is_kept_and_reaches_the_planner(tmp_path: Path, sent: dict[str, str], kept: tuple[str, str], asked: str) -> None:
    svc, model = lists(tmp_path)
    assert svc.generate({"subject": "Maths", **sent})[0] == 200
    doc = json.loads((tmp_path / "curricula/maths.json").read_text(encoding="utf-8"))
    assert (doc["scope"], doc["scope_detail"]) == kept and (svc.overview()["curricula"][0]["scope"]) == kept[0]
    assert (asked in model.asked[0]) if asked else ("Scope:" not in model.asked[0])
    assert ("Scope:" in _about(doc, doc["topics"][0])) == bool(asked) and ("scope" in svc.task_info("maths", "topic-1", "tutorial")) == bool(asked)


def test_a_list_from_before_has_no_scope() -> None:
    doc, _ = skeleton([Planner(raw())], "Maths")
    assert schema.scope_text({k: v for k, v in doc.items() if not k.startswith("scope")}) == ""


def test_the_scope_row_stands_right_below_the_goal() -> None:
    form = _between(js("curriculum.js"), "function form(first)", "f.addEventListener('submit'")
    goal, scope, level = (form.index(x) for x in ("mk('span', '', 'Goal')", "mk('span', '', 'Scope')", "field('Level', level)"))
    assert goal < scope < level and "f.append(" not in form[form.index("subject), goals);") + 18 : form.index("f.append(scopes)")]
    assert "SCOPES = [['broad', 'Broad'], ['deep', 'Deep'], ['fast', 'Fast'], ['custom', 'Custom']]" in js("curriculum.js")


# --- 6. board_render ------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", FIG)
def test_each_kind_is_drawn_here_and_the_page_accepts_it(kind: str) -> None:
    out = rd.render({"kind": kind, "source": FIG[kind]})
    assert out["kind"] == kind and rd.ack(out) == f"{kind}: on the board"
    if "svg" in out:
        assert out["svg"].startswith("<svg") and "<script" not in out["svg"] and not re.search(r"(?:href|src)=\"https?:", out["svg"]) and 100 < out["w"] < 900
    if node_only.args[0] is False:
        assert node(f"return C.checkRender({json.dumps(out)}) !== null") is True


def test_another_kind_can_be_added(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rd, "KINDS", dict(rd.KINDS))
    rd.register(rd.Kind("tree", lambda source: {"svg": f"<svg>{len(source)}</svg>", "w": 10, "h": 10}))
    assert rd.render({"kind": "tree", "source": "ab"})["svg"] == "<svg>2</svg>"


def test_a_latex_backslash_left_single_is_still_the_formula() -> None:
    assert rd.render(r'{"kind":"math","source":"\int \theta \frac{a}{b} \nabla f"}')["tex"] == r"\int \theta \frac{a}{b} \nabla f"
    assert rd.render(r'{"kind":"math","source":"\\int \\theta"}')["tex"] == r"\int \theta"


@pytest.mark.parametrize("expr", ["x**2", "np.exp(-x**2/2)", r"\sin(x)", "2*x - 1"])
def test_a_formula_may_be_written_as_code_or_latex(expr: str) -> None:
    assert rd.render({"kind": "plot", "source": {"x": [0, 1], "series": [{"expr": expr}]}})["svg"]


@pytest.mark.parametrize("bad", [
    {"kind": "math", "source": r"\frac{1}{2"}, {"kind": "math", "source": r"\href{x}{y}"}, {"kind": "code", "source": ""}, {"kind": "html", "source": "x"}, "{", [], {"kind": "plot"},
    {"kind": "plot", "source": {"x": [0, 1], "series": [{"expr": "__import__('os')"}]}}, {"kind": "plot", "source": {"x": [-2, -1], "series": [{"expr": "sqrt(x)"}]}},
    {"kind": "circuit", "source": [{"el": "ElementImage"}]}, {"kind": "circuit", "source": [{"el": "Line", "to": "V.start"}]},
])  # fmt: skip
def test_a_bad_figure_has_a_short_reason(bad: Any) -> None:
    with pytest.raises(rd.RenderError) as e:
        rd.render(bad)
    assert 0 < len(str(e.value)) < 700


def test_the_tool_is_short_and_answers_with_a_line(tmp_path: Path) -> None:
    s, sent, _, sid, _ = course(tmp_path)
    reg = ToolRegistry()
    spec = reg.register("board_render", description=rd.TOOL, schema=rd.SCHEMA, tier=Tier.READ_ONLY, handler=s.tool)
    assert len(json.dumps(spec.model_schema())) / 4 < 110 and len(rd.LINE) / 4 < 140
    assert s.tool({"kind": "math", "source": "x^2"}) == {"ok": True, "ack": "math: on the board"} and sent[-1][1] == "render"
    first, second = (s.tool({"kind": "plot", "source": "{}"}) for _ in range(2))
    assert "series" in first["error"] and "without the figure" in second["error"] and sent[-1][1] == "render" and len(sent) == 1
    s.close({"id": sid})
    assert s.tool({"kind": "math", "source": "x"})["ok"] is False


BAD, GOOD = 'BOARD_RENDER: {"kind":"plot","source":{"x":[1,0],"series":[{"expr":"x"}]}}', 'BOARD_RENDER: {"kind":"plot","source":{"x":[0,1],"series":[{"expr":"x"}]}}'


@pytest.mark.parametrize(("second", "drawn"), [(GOOD, 1), (BAD, 0), ("NONE", 0)])
def test_a_figure_that_fails_is_asked_for_once_more_and_no_more(tmp_path: Path, second: str, drawn: int) -> None:
    s, sent, model, sid, _ = course(tmp_path, f"MARK: a\n{BAD}\nSAY: b", second, "MARK: c\nSAY: d")
    before = len(model.seen)
    out = s.tutor(turn(sid, "ask", question="show me"))[1]
    assert out["shown"] and len(out["renders"]) == drawn and len(model.seen) == before + 2 and "from, to" in model.seen[-1][0][-1].content
    assert [k for _, k, _ in sent].count("render") == drawn
    s.tutor(turn(sid, "ask", question="and now?"))
    heard = model.seen[-1][0][-1].content
    assert ("plot: on the board" in heard) == bool(drawn) and "<svg" not in heard and heard.count("BOARD_RENDER") < 4


def test_json_over_several_rows_is_one_figure() -> None:
    got: list[Any] = []
    r = tt.Reader(lambda k, v: got.append((k, v)), lines=("@1",))
    r.feed('MARK: a\nBOARD_RENDER: {"kind": "plot",\n "source": {"x": [0, 1],\n "series": [{"expr": "x"}]}}\nSAY: b\n')
    r.end()
    assert [k for k, _ in got] == ["mark", "render", "say"] and not r.failed


def test_figures_are_for_board_render_and_the_pen_for_light_marks() -> None:
    assert "BOARD_RENDER" in tt.SYSTEM and "PEN is only for a light mark" in tt.SYSTEM and '"kind":"graph"' not in tt.ASK


# --- 7. fonts --------------------------------------------------------------------------------------------------------------------------

def test_the_fonts_are_here_with_their_licence_and_in_the_stacks() -> None:
    app, board = js("app.css"), js("board.css")
    for css in (app, board):
        files = re.findall(r"url\((fonts/[^)]+)\)", css)
        assert files and all((UI / f).is_file() and (UI / f).stat().st_size < 5 * 1024 * 1024 for f in files)      # core/hub.py UI_MAX_FILE
    assert '"Plex UI","IBM Plex Sans","Noto Sans SC UI"' in app and '"Newsreader UI","Newsreader","Noto Serif SC UI"' in app and "PingFang" not in app
    assert '.bd-other{font-family:"Kalam UI","WenKai UI",cursive' in board and "Kaiti" not in board
    notice = js("fonts/LICENSES-OFL.txt")
    assert notice.count("SIL OPEN FONT LICENSE Version 1.1") == 4 and "LXGW" in notice and rd.FONT.is_file()


@node_only
def test_the_tutors_hand_is_kalam_with_wenkai_in_slate() -> None:
    parts = node(r"return H.create(1).write.call(null, 'x', 0, 0, H.T()) && (() => { const p = H.create(1); p.write('Ab \u4e2d α', 0, 0, H.T()); return p.out; })()")
    assert [p.get("t") for p in parts[:3]] == ["A", "b", "\u4e2d"] and {p["c"] for p in parts} == {"#3F6283"} and "d" in parts[-1]      # Greek stays a stroke
    assert node("return H.FAMILY") == '"Kalam UI","WenKai UI",cursive'
