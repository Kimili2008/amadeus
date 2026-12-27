"""The tasks of a topic: credit is given once, by a graded answer only; the verdict line never reaches the page; the task ends when
the user moves on; and which model writes a topic list. No network, no model."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import AmadeusConfig
from core.curriculum import schema, tasks
from core.curriculum import service as cs
from core.curriculum.service import CurriculumService
from core.dialogue.service import DialogueService, TeachingChoice
from core.llm.fake import FakeLLM
from core.llm.providers import local_cli
from core.screen_decider import Decision
from tests.test_curriculum import Model, api, raw, searcher  # noqa: F401 - api is a fixture
from tests.test_curriculum_ui import _node
from tests.test_dialogue_core import Env
from tests.test_stream_beats import Streamer
from tests.test_teaching_beats import LESSON
from tests.test_ui84fix3 import node_only

SONNET, OPUS = "local-cli:claude/sonnet", "local-cli:claude/opus"
TASK = "curriculum/maths/topics/topic-1/task"


def ctx(kind: str = "feynman", topic: str = "topic-1") -> dict[str, str]:
    return {"curriculum_id": "maths", "topic_id": topic, "task_kind": kind}


# --- schema and API ------------------------------------------------------------------------------------------------------------------

def test_a_file_without_tasks_loads_and_no_stored_number_adds_credit() -> None:
    assert schema.tasks_of({}) == schema.tasks_of({"tasks": "x"}) == schema.tasks_of({"tasks": {"tutorial": 3}})
    bad = {"tasks": {"tutorial": {"status": "todo", "credits": 10}, "feynman": {"status": "passed", "credits": 500, "note": "ok"},
                     "problem_set": {"status": "expert"}, "extra": {"status": "passed"}}}  # fmt: skip
    got = schema.tasks_of(bad)
    assert [(k, t["status"], t["credits"]) for k, t in got.items()] == [("feynman", "passed", 10), ("problem_set", "todo", 0), ("tutorial", "todo", 0)]
    assert schema.stats({"topics": [{"mastery": "todo", "resources_status": "done", **bad}]})["credits_earned"] == 10


def test_an_old_list_on_disk_gets_its_tasks(api: Any, tmp_path: Path) -> None:  # noqa: F811
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    path = tmp_path / "curricula/maths.json"
    doc = json.loads(path.read_text())
    for t in doc["topics"]:
        del t["tasks"]
    path.write_text(json.dumps(doc))
    got = api.call("GET", "curriculum/maths")[1]
    assert set(got["topics"][0]["tasks"]) == set(schema.TASKS) and "generation_model" not in got
    assert api.call("GET", "curricula")[1]["curricula"][0]["stats"]["credits_earned"] == 0
    assert api.call("POST", TASK, {"task_kind": "tutorial"})[1]["topic"]["tasks"]["tutorial"]["status"] == "in_progress"
    assert json.loads(path.read_text())["topics"][0]["tasks"]["tutorial"]["status"] == "in_progress"


def test_a_request_opens_a_task_and_can_never_earn(api: Any, tmp_path: Path) -> None:  # noqa: F811
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    for _ in range(2):
        code, out = api.call("POST", TASK, {"task_kind": "tutorial", "status": "in_progress"})
        assert code == 200 and out["stats"]["credits_earned"] == 0
    for body, want in (({}, 400), ({"task_kind": "exam"}, 400), ({"task_kind": "tutorial", "credits": 1000}, 400),
                       ({"task_kind": "tutorial", "passed_at": "now"}, 400), ({"task_kind": "tutorial", "status": "passed"}, 403),
                       ({"task_kind": "problem_set"}, 409)):  # fmt: skip
        assert api.call("POST", TASK, body)[0] == want, body
    assert api.call("POST", "curriculum/maths/topics/nope/task", {"task_kind": "tutorial"})[0] == 404
    assert '"credits": 10' not in (tmp_path / "curricula/maths.json").read_text()


def test_credit_is_given_once(api: Any, tmp_path: Path) -> None:  # noqa: F811
    api.call("POST", "curriculum/generate", {"subject": "Maths"})
    task = tasks.ActiveTask("maths", "topic-1", "feynman", "Topic 1")
    assert not api.service.judged(task, tasks.Verdict("retry", "no")) and not api.service.judged(task, tasks.Verdict("off"))
    for reason in ("first", "second"):
        assert api.service.judged(task, tasks.Verdict("pass", reason))
        doc = json.loads((tmp_path / "curricula/maths.json").read_text())
        own = doc["topics"][0]["tasks"]["feynman"]
        assert (own["status"], own["credits"], own["note"]) == ("passed", 10, "first") and own["passed_at"]
        assert schema.stats(doc)["credits_earned"] == 10
    name, event = api.events[-1]
    assert name == "curriculum_topic" and event["credits_earned"] == 10 and event["tasks"]["feynman"]["status"] == "passed"
    out = api.call("POST", TASK, {"task_kind": "feynman"})[1]      # opened again: nothing is lost
    assert out["topic"]["tasks"]["feynman"]["status"] == "passed" and out["stats"]["credits_earned"] == 10
    for kind in ("tutorial", "problem_set"):
        api.service.judged(tasks.ActiveTask("maths", "topic-1", kind, ""), tasks.Verdict("pass"))
    assert api.call("GET", "curricula")[1]["curricula"][0]["stats"]["credits_earned"] == 30
    out = api.call("POST", "curriculum/maths/progress", {"topic_id": "topic-1", "mastery": "done"})[1]
    assert out["stats"]["credits_earned"] == 30 and out["stats"]["done"] == 1
    api.call("DELETE", "curriculum/maths")
    assert not api.service.judged(task, tasks.Verdict("pass"))


# --- the verdict line -----------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "shown", "want"), [
    ("Good.\n<spoken>Yes.</spoken>\nTASK_EVAL: pass | clear and right", "Good.\n<spoken>Yes.</spoken>\n", ("pass", "clear and right")),
    ("Not yet.\n**TASK_EVAL: retry | no tower property**", "Not yet.\n", ("retry", "no tower property")),
    ("A\n`task_eval: Pass|ok`\nB", "A\n\nB", ("pass", "ok")),
    ("A <spoken>B TASK_EVAL: retry | x</spoken>", "A <spoken>B</spoken>", ("retry", "x")),
    ("TASK_EVAL: pass | quoted\nNo.\nTASK_EVAL: retry | real", "\nNo.\n", ("retry", "real")),
    ("Sunny.\nTASK_EVAL: off | weather", "Sunny.\n", ("off", "weather")),
    ("A\nTASK_EVAL: maybe | x", "A\n", None),
    ("A\nTASK_EV", "A\n", None),
    ("A * b_T and a TASK\n- x\n| a |---|\n", "A * b_T and a TASK\n- x\n| a |---|\n", None),
])  # fmt: skip
def test_the_line_is_taken_out_and_read(text: str, shown: str, want: Any) -> None:
    for size in (1, 2, 3, 7, 1000):
        f = tasks.EvalFilter()
        out = "".join(f.feed(text[i : i + size]) for i in range(0, len(text), size)) + f.finish()
        got = f.verdict and (f.verdict.result, f.verdict.reason)
        assert (out, got) == (shown, want), size
    assert tasks.split(text)[0] == shown


# --- one turn of the loop ---------------------------------------------------------------------------------------------------------------

def _turn(tmp_path: Path, teacher: Any, graded: bool, beats: bool = False, behind: Any = None) -> tuple[Env, Any, list[Any]]:
    env, got = Env(tmp_path), []
    loop = env.loop(FakeLLM(default="no"), state_reader=dict)
    loop.builder.beats = beats
    loop.teach_llm, loop.teach_fallback, loop.on_verdict = teacher, behind, lambda ref, v: got.append((ref, v.result, v.reason))
    res = loop.run_turn("my explanation " * 400, meta={"teach": True, "task": {"note": "GRADE IT", "graded": graded, "ref": "T"}})
    return env, res, got


ANSWER = "Well **done**.\n<spoken>Well done.</spoken>\nTASK_EVAL: pass | all there"


@pytest.mark.parametrize("graded", [True, False])
def test_the_page_never_sees_the_verdict_and_a_launch_cannot_earn(tmp_path: Path, graded: bool) -> None:
    teacher = Streamer(*[ANSWER[i : i + 5] for i in range(0, len(ANSWER), 5)])
    env, res, got = _turn(tmp_path, teacher, graded)
    assert res.reply == "Well **done**." and res.spoken == "Well done."
    assert "TASK" not in json.dumps(env.events) and "TASK" not in env.window.turns[-1].reply
    assert got == ([("T", "pass", "all there")] if graded else [])
    assert teacher.prompts[0][-2].content == "GRADE IT" and "trimmed" not in teacher.prompts[0][-1].content


def test_lessons_in_beats_and_a_teacher_without_a_stream(tmp_path: Path) -> None:
    for n, (text, teacher) in enumerate(((LESSON, FakeLLM), (LESSON, Streamer), ("BEAT\nSPOKEN: Right. That is it.", Streamer), (ANSWER, FakeLLM))):
        whole = text if "TASK_EVAL" in text else text + "\nTASK_EVAL: pass | all there"
        env, _, got = _turn(tmp_path / str(n), teacher(default=whole) if teacher is FakeLLM else teacher(whole), True, beats=n < 3)
        assert got == [("T", "pass", "all there")] and "TASK" not in json.dumps(env.events), n


def test_only_the_teacher_that_finished_is_heard(tmp_path: Path) -> None:
    def gone(_c: Any) -> None:
        raise local_cli.LocalCliError("gone")

    _, res, got = _turn(tmp_path, Streamer("Half\nTASK_EVAL: pass | x\n", gone), True, behind=Streamer(" more.\nTASK_EVAL: retry | y"))
    assert res.status == "done" and got == [("T", "retry", "y")]


def test_an_ordinary_lesson_is_not_filtered(tmp_path: Path) -> None:
    env = Env(tmp_path)
    loop = env.loop(FakeLLM(default="no"), state_reader=dict)
    loop.builder.beats, loop.teach_llm = False, Streamer("The word TASK_EVAL stays.")
    assert loop.run_turn("x", meta={"teach": True}).reply == "The word TASK_EVAL stays."


# --- the task in the conversation ---------------------------------------------------------------------------------------------------------

@pytest.fixture
def talk(tmp_path: Path) -> Any:
    sent: list[Any] = []
    loop = SimpleNamespace(gate=SimpleNamespace(pending=None, record=lambda *a: None), current=None,
                           submit=lambda text, meta=None: (sent.append(meta), SimpleNamespace(id="t"))[1])  # fmt: skip
    svc = DialogueService("core").attach(loop)
    svc.curriculum = CurriculumService(tmp_path / "c", lambda: [Model()], searcher=searcher(), publish=lambda *_a: None, log=lambda _m: None)
    svc.curriculum.generate({"subject": "Maths"})
    svc.curriculum._change("maths", "topic-1", {"practice_prompts": ["Prove <x>.", "Compute y."]})
    route = SimpleNamespace(now=Decision("teach", "model"))
    svc.judge = SimpleNamespace(decide=lambda _t: route.now)
    return SimpleNamespace(svc=svc, sent=sent, route=route, loop=loop, credits=lambda: svc.curriculum.overview()["curricula"][0]["stats"]["credits_earned"],
                           say=lambda text, **k: (svc.turn({"text": text, **k}), sent[-1] if sent else None))  # fmt: skip


def test_launch_then_answer_then_pass(talk: Any) -> None:
    talk.route.now = Decision("chat", "model")            # the page has said what this is: nobody is asked
    (code, _), meta = talk.say("open it", task_context=ctx("problem_set"))
    assert code == 200 and meta["teach"] and meta["task"]["graded"] is False and "Write no\nTASK_EVAL" in meta["task"]["note"]
    assert "Compute y." in meta["task"]["note"] and talk.credits() == 0
    assert talk.svc.curriculum.store.get("maths")["topics"][0]["tasks"]["problem_set"]["status"] == "in_progress"
    _, meta = talk.say("one half")                         # small talk for the Decider, an answer here
    assert meta["teach"] and meta["task"]["graded"] is True and "TASK_EVAL: pass |" in meta["task"]["note"]
    talk.loop.on_verdict(meta["task"]["ref"], tasks.Verdict("retry", "exercise 2 is open"))
    assert talk.credits() == 0 and "exercise 2 is open" in talk.say("and y = 3")[1]["task"]["note"]
    talk.loop.on_verdict(talk.sent[-1]["task"]["ref"], tasks.Verdict("pass", "right"))
    assert talk.credits() == 10 and talk.say("thanks")[1] is None                   # over: an ordinary turn again


JPEG = base64.b64encode(b"\xff\xd8\xff\xe0 a page").decode()
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + (40).to_bytes(4, "big") * 2 + b"\0" * 20).decode()


def test_a_submitted_board_is_one_graded_turn_with_its_pictures(talk: Any) -> None:
    pages = [{"lines": ["x = 1", " "], "picture": JPEG}, {"lines": [], "picture": ""}, {"lines": ["y = 3"]}]
    code, out = talk.svc.submit_work({**ctx("problem_set"), "pages": pages})
    task = talk.sent[-1]["task"]
    assert code == 200 and out["turn_id"] == "t" and task["graded"] is True and task["images"] == [JPEG] and "TASK_EVAL: pass |" in task["note"]
    assert out["text"].endswith("Page 1\nx = 1\n(handwriting: picture 1)\n\nPage 3\ny = 3")
    assert talk.svc.curriculum.store.get("maths")["topics"][0]["tasks"]["problem_set"]["status"] == "in_progress" and talk.credits() == 0
    talk.loop.on_verdict(task["ref"], tasks.Verdict("retry", "y is wrong"))
    assert "y is wrong" in talk.say("and y = 4")[1]["task"]["note"]                # the chat goes on with the same task
    talk.loop.on_verdict(talk.sent[-1]["task"]["ref"], tasks.Verdict("pass", "right"))
    assert talk.credits() == 10


def test_what_cannot_be_marked_is_refused_and_opens_nothing(talk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    where = ctx("problem_set")
    for work in ({}, {"pages": []}, {"pages": [{"lines": ["  "]}]}, {"pages": "x"}, {"pages": [{"picture": "bm8="}]}, {"file": {"name": "a.exe", "data": JPEG}}, {"file": {"name": "a.pdf", "type": "application/pdf", "data": JPEG}},
                 {"file": {"name": "../a.jpg", "type": "image/jpeg", "data": JPEG}}, {"pages": [{"picture": JPEG}] * 11}):
        code, out = talk.svc.submit_work({**where, **work})
        assert code == 422 and out["error"], work
    assert talk.svc.submit_work({"task_kind": "exam"})[0] == 400 and talk.svc.submit_work({**where, "topic_id": "nope", "pages": [{"lines": ["x"]}]})[0] == 404
    monkeypatch.setattr(talk.svc.curriculum, "held", lambda *_a: True)              # a match runs on it
    assert talk.svc.submit_work({**where, "pages": [{"lines": ["x"]}]})[0] == cs.OFF_NOW[0] and talk.sent == [] and talk.svc._task is None


def test_a_submitted_file_is_read_page_by_page(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.curriculum import submission

    words, pictures = submission.read({"file": {"name": "work.png", "type": "image/png", "data": PNG}}, picture=lambda _p: JPEG)
    assert words == "File: work.png (picture 1)" and pictures == [JPEG]
    monkeypatch.setattr(submission.uploads, "page_png", lambda _f, _u, n: Path(f"{n}.png"))
    pdf = base64.b64encode(b"%PDF-1.4 nothing").decode()
    words, pictures = submission.read({"file": {"name": "work.pdf", "type": "application/pdf", "data": pdf}}, pages=lambda _p: 3, picture=lambda _p: JPEG)
    assert words == "File: work.pdf (pictures 1 to 3)" and len(pictures) == 3
    with pytest.raises(submission.UploadError, match="11 pages"):
        submission.read({"file": {"name": "work.pdf", "type": "application/pdf", "data": pdf}}, pages=lambda _p: 11)


@pytest.mark.parametrize("beats", [False, True])
def test_the_teacher_gets_the_pictures_of_the_work(tmp_path: Path, beats: bool) -> None:
    env, teacher = Env(tmp_path), Streamer(ANSWER)
    loop = env.loop(FakeLLM(default="no"), state_reader=dict)
    loop.builder.beats, loop.teach_llm = beats, teacher
    loop.run_turn("my work", meta={"teach": True, "task": {"note": "GRADE IT", "graded": True, "ref": "T", "images": [JPEG, JPEG]}})
    assert teacher.prompts[0][-1].images == (JPEG, JPEG) and teacher.prompts[0][-1].content.endswith("my work")


@pytest.mark.parametrize("leave", ["new subject", "off", "other task", "closed", "deleted", "old"])
def test_the_task_ends_when_the_user_moves_on(talk: Any, leave: str, monkeypatch: pytest.MonkeyPatch) -> None:
    first = talk.say("open it", task_context=ctx())[1]["task"]["ref"]
    if leave == "new subject":
        talk.route.now = Decision("teach", "model", new_topic=True)
        assert talk.say("Explain Fourier series")[1] == {"teach": True}
    elif leave == "off":
        talk.loop.on_verdict(first, tasks.Verdict("off", "weather"))
    elif leave == "other task":
        second = talk.say("open it", task_context=ctx("tutorial", "topic-2"))[1]["task"]
        assert second["graded"] is False and talk.svc._task is second["ref"]
        talk.loop.on_verdict(first, tasks.Verdict("off"))  # late, about the task that was left
        assert talk.svc._task is second["ref"]
        return
    elif leave == "closed":
        talk.svc.close_lesson({"topic": first.title})
    elif leave == "deleted":
        talk.svc.curriculum.delete("maths")
    else:
        monkeypatch.setattr("core.dialogue.service.TASK_OPEN_S", -1.0)
    talk.route.now = Decision("chat", "model")
    assert talk.say("hello")[1] is None and talk.svc._task is None


def test_jobs_during_a_task_are_not_graded_and_the_task_goes_on(talk: Any) -> None:
    talk.say("open it", task_context=ctx())
    talk.route.now = Decision("local", "model")
    assert talk.say("make a folder")[1] is None
    talk.route.now = Decision("teach", "model")
    assert talk.say("It is the best guess given what is known.")[1]["task"]["graded"] is True


def test_a_task_goes_on_without_a_turn(talk: Any) -> None:
    whole = ctx("problem_set")
    assert talk.svc.resume_task(whole) == (200, {"ok": True, "resumed": False}) and talk.svc._task is None      # never opened: nothing happens
    talk.say("open it", task_context=whole)
    talk.loop.on_verdict(talk.say("one half")[1]["task"]["ref"], tasks.Verdict("retry", "exercise 2 is open"))
    turns = len(talk.sent)
    assert talk.svc.resume_task(whole)[1]["resumed"] and talk.svc._task.last == "exercise 2 is open"
    talk.svc._task = talk.svc._open = None                                                                     # the core was started again
    assert talk.svc.resume_task(whole)[1]["resumed"] and len(talk.sent) == turns
    talk.route.now = Decision("chat", "model")
    meta = talk.say("y = 3")[1]
    assert meta["task"]["graded"] is True and "Compute y." in meta["task"]["note"] and tasks.ONE not in meta["task"]["note"]
    for bad, code in (({}, 400), ({**whole, "problem_id": 3}, 400), ({**ctx(), "problem_id": "x"}, 400), (ctx("problem_set", "nope"), 404), ({**whole, "problem_id": "nope"}, 404)):
        assert talk.svc.resume_task(bad)[0] == code, bad


def test_one_problem_is_marked_alone_and_is_not_the_set(talk: Any) -> None:
    one = {**ctx("problem_set"), "problem_id": schema.practice_id("Compute y.")}
    talk.say("open it", task_context=ctx("problem_set"))
    assert talk.svc.resume_task(one)[1]["resumed"] is False                       # the set was opened, this one was not yet
    for text, graded in (("mark it", False), ("y = 3", True)):
        note = talk.say(text, **({} if graded else {"task_context": one}))[1]["task"]
        assert note["graded"] is graded and "Compute y." in note["note"] and "Prove <x>." not in note["note"] and tasks.ONE in note["note"]
    talk.loop.on_verdict(note["ref"], tasks.Verdict("pass", "right"))
    topic = talk.svc.curriculum.store.get("maths")["topics"][0]
    assert talk.credits() == 0 and topic["tasks"]["problem_set"]["status"] == "in_progress" and topic["marking"] == [one["problem_id"]]
    assert talk.svc.resume_task(one)[1]["resumed"] and talk.svc.resume_task(ctx("problem_set"))[1]["resumed"] and talk.svc._task.problem_id == ""


@pytest.mark.parametrize("bad", ["x", {},{**ctx(), "task_kind": "exam"}, {**ctx(), "topic_id": 3}])
def test_a_bad_context_starts_nothing(talk: Any, bad: Any) -> None:
    assert talk.say("open it", task_context=bad)[0][0] == 400 and not talk.sent
    assert talk.say("open it", task_context=ctx(topic="nope"))[0][0] == 404 and not talk.sent and talk.svc._task is None


# --- who writes the list -----------------------------------------------------------------------------------------------------------------

def _choice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claude: str = local_cli.READY, teach: str = SONNET) -> TeachingChoice:
    monkeypatch.setattr(local_cli, "known_status", lambda k, _path="": claude if k == "claude" else local_cli.READY)
    monkeypatch.setattr(TeachingChoice, "check", lambda _s: None)
    cfg = AmadeusConfig(base_dir=tmp_path, dialogue={"teaching_model": teach, "teaching_effort": "low"})
    return TeachingChoice(cfg, SimpleNamespace(teach_llm="teacher", teach_fallback="behind", llm="chat"), lambda: (None, None), log=lambda _m: None)


def test_opus_medium_writes_the_list_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    choice = _choice(tmp_path, monkeypatch)
    model, effort, clients = choice.generation()
    assert (model, effort, clients[1:]) == (OPUS, "medium", ["teacher", "behind", "chat"])
    args = local_cli.claude_args(clients[0].cli_model, tmp_path, clients[0].effort)
    assert args[1:5] == ["--model", "opus", "--effort", "medium"]
    got = choice.switcher()
    assert got["generation"] == {"model": OPUS, "effort": "medium"} and (got["model"], got["effort"]) == (SONNET, "low")
    assert OPUS in [m["id"] for m in got["models"]]
    model, effort, clients = choice.generation("local-cli:codex/gpt-6.2-astra", "high")
    assert (model, effort, clients[0].kind, clients[0].cli_model, clients[0].effort) == ("local-cli:codex/gpt-6.2-astra", "high", "codex", "gpt-6.2-astra", "high")
    for bad in (("gpt", None), (None, "huge"), (["x"], None), ("local-cli:claude/x", None)):
        with pytest.raises(ValueError, match="model|effort"):
            choice.generation(*bad)


def test_without_the_cli_the_teaching_model_writes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    choice = _choice(tmp_path, monkeypatch, local_cli.MISSING, "openrouter:some/model")
    assert choice.generation() == ("openrouter:some/model", "low", ["teacher", "behind", "chat"])
    assert choice.switcher()["generation"]["model"] == "openrouter:some/model"


def test_the_choice_reaches_both_stages_and_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    def models(model: Any, effort: Any) -> Any:
        if model == "bad":
            raise ValueError("unknown model")
        asked.append((model, effort))
        return model or OPUS, effort or "medium", [Model(raw())]

    svc = CurriculumService(tmp_path, lambda: ["teacher"], searcher=searcher(), publish=lambda *_a: None, log=lambda _m: None, models=models)
    assert svc.generate({"subject": "Maths", "model": "bad"})[0] == 400
    doc = svc.generate({"subject": "Maths"})[1]
    assert (doc["generation_model"], doc["generation_effort"]) == (OPUS, "medium")
    doc = svc.generate({"subject": "Physics", "model": SONNET, "effort": "high"})[1]
    assert svc.store.get("physics")["generation_model"] == SONNET and asked == [(None, None), (SONNET, "high")]
    used: list[Any] = []
    monkeypatch.setattr(cs, "enrich", lambda _d, _t, clients, *_a: used.append(clients) or {"metrics": {}, "resources": [], "practice_prompts": []})
    svc._enrich("physics", "topic-1")
    svc.store.update("physics", lambda d: d.pop("generation_model"))      # a list from before: the teaching model
    svc._enrich("physics", "topic-1")
    assert asked[-1] == (SONNET, "high") and isinstance(used[0][0], Model) and used[1] == ["teacher"]


# --- the page -----------------------------------------------------------------------------------------------------------------------------

@node_only
def test_the_page_opens_tasks_and_counts_what_the_core_says() -> None:
    topic = {"title": "Martingales", "teach_prompt": "Teach me Martingales.", "practice_prompts": ["Prove A.", "Compute B."],
             "tasks": {"feynman": {"status": "passed", "credits": 10}}}  # fmt: skip
    code = f"const t={json.dumps(topic)};console.log(JSON.stringify([['tutorial','feynman','problem_set'].map(k=>C.launch(k,t,'Maths')),C.credits([t,{{}},t])]))"
    (tutorial, feynman, problems), total = _node(code)
    assert tutorial.startswith("Teach me Martingales.") and "checkpoint" in tutorial and "Do not teach it first" in feynman
    assert "1. Prove A.\n2. Compute B." in problems and "Do not solve them" in problems and total == 20


def test_the_top_buttons_are_gone() -> None:
    js = (Path(__file__).resolve().parents[1] / "ui" / "curriculum.js").read_text(encoding="utf-8")
    assert "Start Lesson" not in js and "'Practice'" not in js and js.count("'Teach back'") == 1
