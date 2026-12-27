"""Beats that go out while the lesson is still being written, and the CLI processes that live as long as a lesson. The CLIs
are small stand-in scripts, never the real ones. No network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.dialogue import teaching
from core.dialogue.service import DialogueService
from core.dialogue.teaching import BeatStream, parse
from core.llm.base import ChatMessage, LLMError, LLMResponse
from core.llm.fake import FakeLLM
from core.llm.providers import local_worker
from core.llm.providers.local_cli import LocalCliError, LocalCliProvider
from core.llm.providers.local_worker import Cancelled, Session
from core.screen_decider import FastDecider
from tests.test_dialogue_core import Env
from tests.test_teaching_beats import LESSON

pytestmark = pytest.mark.usefixtures("beats_on")   # Teaching Beats; Markdown, the default: test_markdown_teaching.py

ROOT = Path(__file__).resolve().parents[1]
SHORT = "BEAT\nSPOKEN: The exponential wins there."


def wait(check: Callable[[], Any], limit: float = 5.0) -> Any:
    end = time.monotonic() + limit
    while not (got := check()) and time.monotonic() < end:
        time.sleep(0.01)
    return got


# --- the parser --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("size", [1, 7, 60, 5000])
def test_pieces_of_any_size_give_the_same_beats(size: int) -> None:
    s, got = BeatStream(), []
    for i in range(0, len(LESSON), size):
        got += s.feed(LESSON[i : i + size])
    assert got + s.finish() == parse(LESSON)


def test_a_beat_comes_only_when_it_is_whole() -> None:
    s = BeatStream()
    first, second = LESSON.index("BEAT", 5), LESSON.index("BEAT", LESSON.index("BEAT", 5) + 5)
    assert s.feed(LESSON[:first]) == []                       # all of it is there, but it could still go on
    assert s.feed("BEAT\n") == parse(LESSON)[:1]
    assert s.feed(LESSON[first + 5 : second - 9]) == []       # an equation cut in the middle never gets out
    assert BeatStream().feed(SHORT + "\n") == []


SAID = ("SPOKEN: Bonjour a tous et a toutes.\nOn commence ici.", "SPOKEN: On derive les deux membres.")
READ = ("SUBTITLE: Take \\(f(t)\\) first.\nIt is given.", "SUBTITLE: Differentiate both sides.")


@pytest.mark.parametrize("sep", ["BEAT\n", ""], ids=["beat", "no-beat-line"])
@pytest.mark.parametrize("size", [1, 9, 5000])
def test_subtitle_and_speech_come_in_either_order(size: int, sep: str) -> None:
    """Both orders give the same beats, with lines that go on, in pieces of any size, and just as early."""
    want = [teaching.Beat("Bonjour a tous et a toutes. On commence ici.", "Take \\(f(t)\\) first. It is given.", "a = b\nc = d"),
            teaching.Beat("On derive les deux membres.", "Differentiate both sides.", "x")]  # fmt: skip
    for first, then in ((READ, SAID), (SAID, READ)):
        one = f"{sep}{first[0]}\n{then[0]}\nTEX: a = b\nc = d\n"
        text = f"{one}{sep}{first[1]}\n{then[1]}\nTEX: x"
        assert parse(text, "||EN||") == want
        s, got = BeatStream("||EN||"), []
        for i in range(0, len(text), size):
            got += s.feed(text[i : i + size])
        assert got == want[:1] and got + s.finish() == want
        s = BeatStream("||EN||")
        assert s.feed(one) == [] and s.feed(sep or first[1] + "\n") == want[:1]      # whole as soon as the next one begins


def test_a_beat_that_broke_off_after_its_subtitle_is_still_shown() -> None:
    [_, b] = parse(f"BEAT\n{READ[0]}\n{SAID[0]}\nBEAT\n{READ[1]}")
    assert b.line("||EN||") == "Differentiate both sides."                    # no marker with nothing in front of it
    assert (b.spoken, b.payload()) == ("", {"spoken": "Differentiate both sides."})


def test_the_next_model_goes_on_in_the_order_of_the_format() -> None:
    said = teaching.go_on([], [teaching.Beat("Un.", "One.", "x")])[0].content
    assert said == "BEAT\nSUBTITLE: One.\nSPOKEN: Un.\nTEX: x"


# --- the turn ------------------------------------------------------------------------------------------------------------

class Streamer:
    """A client that streams the given pieces; a callable piece runs in between (it may wait or raise)."""

    provider, model = "x", "streamer"

    def __init__(self, *pieces: Any, local: bool = False) -> None:
        self.pieces, self.local_cli, self.timeout_s = pieces, local, 30.0
        self.prompts: list[list[ChatMessage]] = []
        self.sessions: list[Session] = []
        self.names: list[str] = []

    def stream(self, messages: Any, push: Any, *, session: Any = None, cancelled: Any = None, **_k: Any) -> LLMResponse:
        self.prompts.append(messages)
        self.sessions.append(session)
        got = ""
        for p in self.pieces:
            if callable(p):
                p(cancelled)
            else:
                got += p
                push(p)
        return LLMResponse(got, "x", "streamer")

    def renamed(self, topic: str) -> None:
        self.names.append(topic)


def fail(_c: Any) -> None:
    raise LLMError("gone")


def _loop(tmp_path: Path, teacher: Any, behind: Any = None) -> tuple[Env, Any]:
    env = Env(tmp_path)
    loop = env.loop(FakeLLM(default="no"), state_reader=dict)
    loop.teach_llm, loop.teach_fallback = teacher, behind
    return env, loop


def _cut(n: int) -> int:
    """Where beat n (from 0) begins in LESSON."""
    at = 0
    for _ in range(n):
        at = LESSON.index("BEAT", at + 1)
    return at


def test_the_first_beat_is_out_while_the_rest_is_written(tmp_path: Path) -> None:
    go = threading.Event()
    t = Streamer("[warm] " + LESSON[: _cut(1) + 5], lambda _c: go.wait(5), LESSON[_cut(1) + 5 :])
    env, loop = _loop(tmp_path, t)
    handle = loop.submit("Derive it", {"teach": True})
    assert wait(lambda: "reply.delta" in env.names())
    assert env.names() == ["emotion", "formula", "reply.delta"] and len(env.events[1][1]["beats"]) == 1
    assert env.events[2][1]["beat"] == 0 and env.events[2][1]["text"].endswith("that weight.")
    go.set()
    res = handle.join(5)
    assert [len(p["beats"]) for n, p in env.events if n == "formula"] == [1, 2, 3]
    assert [p["beat"] for n, p in env.events if n == "reply.delta"] == [0, 1, 2]
    assert res.status == "done" and res.model_calls == 1 and env.events[-1][1]["beats"] == 3
    assert t.names == ["Derive it"] and t.sessions == [Session("Derive it", None)]


def test_a_question_belongs_to_its_lesson_and_a_short_answer_waits_for_its_end(tmp_path: Path) -> None:
    t = Streamer(SHORT)
    env, loop = _loop(tmp_path, t)
    step = teaching.lesson_step({"beat_index": 1, "latex": "x_2", "topic": "Derive  it"})
    res = loop.run_turn("why?", meta={"teach": True, "lesson": step})
    assert res.reply == "The exponential wins there." and "formula" not in env.names()
    assert t.sessions == [Session("why?", "Derive it")] and t.names == []


def test_a_model_that_dies_in_the_middle_is_carried_on_not_repeated(tmp_path: Path, capsys: Any) -> None:
    a, b = Streamer(LESSON[: _cut(2) - 12], fail, local=True), Streamer(LESSON[_cut(1) :])
    env, loop = _loop(tmp_path, a, b)
    res = loop.run_turn("Derive it", meta={"teach": True})
    assert res.status == "done" and [p["beat"] for n, p in env.events if n == "reply.delta"] == [0, 1, 2]
    assert [x["latex"] for x in env.events[-3][1]["beats"]] == [x.latex for x in parse(LESSON)]
    said, ask = b.prompts[0][-2:]
    assert said.role == "assistant" and "decaying exponential" in said.content and "whole trick" not in said.content
    assert "broke off" in ask.content and "after 1 beats" in capsys.readouterr().out


@pytest.mark.parametrize("pieces", [("Sure, here it is.",), (LESSON[: _cut(1) - 5], fail), (fail,)])
def test_nothing_is_said_before_a_clean_fallback(tmp_path: Path, pieces: Any) -> None:
    b = Streamer(LESSON)
    env, loop = _loop(tmp_path, Streamer(*pieces, local=True), b)
    res = loop.run_turn("Derive it", meta={"teach": True})
    assert res.status == "done" and [p["beat"] for n, p in env.events if n == "reply.delta"] == [0, 1, 2]
    assert b.prompts[0][-1].content == "Derive it"            # the plain prompt: nobody has heard anything yet


def test_a_lesson_nobody_can_finish_says_so(tmp_path: Path) -> None:
    env, loop = _loop(tmp_path, Streamer(LESSON[: _cut(1) + 5], fail))
    loop.llm = Streamer(fail)
    res = loop.run_turn("Derive it", meta={"teach": True})
    assert res.status == "model_error" and env.events[-1][1]["beats"] == 1
    assert "beat" not in env.events[-2][1] and "decaying exponential" in env.window.turns[-1].reply


def test_speaking_over_it_stops_the_stream_at_once(tmp_path: Path) -> None:
    seen: list[bool] = []
    t = Streamer(LESSON[: _cut(1) + 5], lambda c: seen.append(bool(wait(c))), LESSON[_cut(1) + 5 :])
    env, loop = _loop(tmp_path, t)
    handle = loop.submit("Derive it", {"teach": True})
    assert wait(lambda: "reply.delta" in env.names())
    handle.cancel()
    assert handle.join(2).status == "cancelled" and wait(lambda: seen) == [True]
    time.sleep(0.05)
    assert env.names().count("reply.delta") == 1 and "reply.done" not in env.names() and not env.window.turns


# --- the API stream --------------------------------------------------------------------------------------------------------

def test_the_api_stream_tells_a_whole_answer_from_a_broken_one() -> None:
    from core.llm.providers.openai_compat import OpenAICompatClient

    def run(finish: str | None) -> Any:
        def chunk(text: str, end: str | None = None) -> Any:
            return SimpleNamespace(usage=None, choices=[SimpleNamespace(finish_reason=end, delta=SimpleNamespace(content=text))])

        c = OpenAICompatClient.__new__(OpenAICompatClient)
        c.provider, c.model, c.extra_body = "openrouter", "m", None
        api = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_k: iter([chunk("a"), chunk("b", finish)]))))
        c.client = lambda: api  # type: ignore[method-assign]
        got: list[str] = []
        return c.stream([ChatMessage("user", "x")], got.append).text, got

    assert run("stop") == ("ab", ["a", "b"])
    for bad in ("length", None):
        with pytest.raises(LLMError, match="broke off"):
            run(bad)


# --- long-lived processes ---------------------------------------------------------------------------------------------------

FAKE_CLAUDE = """#!PY
import json, os, sys, time
log = open(LOG, "a")
print("start", os.getpid(), sum(k.endswith("_API_KEY") for k in os.environ), file=log, flush=True)
for line in sys.stdin:
    text = json.loads(line)["message"]["content"][0]["text"]
    print("turn", os.getpid(), json.dumps(text), file=log, flush=True)
    if "die" in text: sys.exit(3)
    if "hang" in text: time.sleep(60)
    for piece in ("BEAT\\nSPOKEN: ", "Fine then."):
        print(json.dumps({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": piece}}}), flush=True)
    print(json.dumps({"type": "result", "is_error": False, "result": "BEAT\\nSPOKEN: Fine then.", "usage": {"input_tokens": 1, "output_tokens": 2}}), flush=True)
"""
FAKE_CODEX = """#!PY
import json, os, sys, time
log = open(LOG, "a")
if sys.argv[1] == "exec":
    print("exec", file=log, flush=True)
    open(sys.argv[sys.argv.index("--output-last-message") + 1], "w").write("single run")
    sys.exit(0)
print("start", os.getpid(), 0, file=log, flush=True)
if BROKEN: sys.exit(1)
n = 0
def out(**kw): print(json.dumps(kw), flush=True)
for line in sys.stdin:
    m = json.loads(line); method, p = m.get("method"), m.get("params") or {}
    if method == "initialize": out(id=m["id"], result={})
    elif method == "config/read": out(id=m["id"], result={"config": {"mcp_servers": {"mine": {}}}})
    elif method == "thread/start":
        n += 1; print("thread", os.getpid(), json.dumps(p["config"]), file=log, flush=True)
        out(id=m["id"], result={"thread": {"id": f"thread-{n}"}, "model": "gpt-t"})
    elif method == "turn/start":
        t, text = p["threadId"], p["input"][0]["text"]
        print("turn", t, json.dumps(text), file=log, flush=True); print("effort", p["effort"], file=log, flush=True)
        out(id=m["id"], result={"turn": {"id": "u"}})
        if "hang" in text: continue
        out(method="item/agentMessage/delta", params={"threadId": "other", "itemId": "i", "delta": "NOT MINE"})
        out(method="item/agentMessage/delta", params={"threadId": t, "itemId": "i", "delta": "Fine then."})
        out(method="turn/completed", params={"threadId": t, "turn": {"id": "u", "status": "completed"}})
    elif method: print("call", method, json.dumps(p), file=log, flush=True)
"""


class Cli:
    def __init__(self, tmp_path: Path, kind: str, body: str, **kw: Any) -> None:
        self.log, exe = tmp_path / "log", tmp_path / kind
        exe.write_text(body.replace("PY", sys.executable, 1).replace("LOG", repr(str(self.log))), encoding="utf-8")
        exe.chmod(0o755)
        self.notes: list[str] = []
        self.p = LocalCliProvider(f"local-cli:{kind}", executable=str(exe), persistent=True, log=self.notes.append, **kw)

    def lines(self, word: str) -> list[list[str]]:
        text = self.log.read_text(encoding="utf-8") if self.log.exists() else ""
        return [x.split(" ", 2) for x in text.splitlines() if x.startswith(word + " ") or x == word]

    def ask(self, text: str, about: str | None = None, history: tuple[str, ...] = (), cancelled: Any = lambda: False) -> str:
        old = [ChatMessage("user" if i % 2 == 0 else "assistant", h) for i, h in enumerate(history)]
        msgs = [ChatMessage("system", "PERSONA"), ChatMessage("system", "RULES"), *old, ChatMessage("user", text)]
        return self.p.stream(msgs, lambda _s: None, session=Session(text, about), cancelled=cancelled).text


def gone(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    return False


@pytest.fixture
def cli(tmp_path: Path) -> Iterator[Callable[..., Cli]]:
    made: list[Cli] = []

    def make(kind: str, body: str, **kw: Any) -> Cli:
        made.append(Cli(tmp_path, kind, body, **kw))
        return made[-1]

    yield make
    for c in made:
        c.p.close()
    local_worker.shutdown_all()


def test_claude_keeps_its_process_for_a_lesson_and_has_the_next_one_ready(cli: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    c = cli("claude", FAKE_CLAUDE)
    c.p.warm("PERSONA\n\nRULES")
    assert wait(lambda: len(c.lines("start")) == 1)
    assert c.ask("lesson one") == "BEAT\nSPOKEN: Fine then."
    assert c.ask("why?", "lesson one", ("lesson one", "LESSON ONE TEXT")) and wait(lambda: len(c.lines("start")) == 2)
    assert c.ask("lesson two", history=("lesson one", "LESSON ONE TEXT", "why?", "Because."))
    turns = c.lines("turn")
    first, second = c.lines("start")[0], c.lines("start")[1]
    assert [t[1] for t in turns] == [first[1], first[1], second[1]] and first[2] == "0"       # no key in there
    assert "LESSON ONE" not in turns[1][2] and "LESSON ONE" in turns[2][2]     # it knows its own words; a new one is told
    assert "(warm)" in c.notes[1] and wait(lambda: gone(first[1])) and wait(lambda: len(c.lines("start")) == 3)
    folder = c.p.pool.live.proc.folder                                          # type: ignore[union-attr]
    assert folder.exists()
    local_worker.shutdown_all()
    assert all(gone(s[1]) for s in c.lines("start")) and not folder.exists()


def test_a_cancelled_or_dead_claude_is_never_used_again(cli: Any) -> None:
    c = cli("claude", FAKE_CLAUDE)
    c.ask("lesson")
    t0 = time.monotonic()
    with pytest.raises(Cancelled):
        c.ask("hang", "lesson", cancelled=lambda: time.monotonic() - t0 > 0.3)
    assert time.monotonic() - t0 < 2
    assert c.ask("and now?", "lesson") and c.lines("turn")[-1][1] != c.lines("turn")[0][1]
    with pytest.raises(LocalCliError, match="exit code 3"):
        c.ask("die")
    assert c.ask("again") and wait(lambda: gone(c.lines("turn")[0][1]))


def test_closing_the_lesson_or_a_long_pause_ends_the_conversation(cli: Any) -> None:
    c = cli("claude", FAKE_CLAUDE, idle_s=0.6)
    c.ask("lesson")
    pid = c.lines("turn")[0][1]
    assert not c.p.end_topic("another one") and not gone(pid)
    assert c.p.end_topic(" lesson ") and wait(lambda: gone(pid))
    c.ask("lesson two")
    assert wait(lambda: gone(c.lines("turn")[1][1])) and "(idle)" in " ".join(c.notes)


def test_a_time_limit_is_an_error_the_loop_can_fall_back_on(cli: Any) -> None:
    c = cli("claude", FAKE_CLAUDE, timeout_s=1.5)
    with pytest.raises(LocalCliError, match="no answer in"):
        c.ask("hang")
    assert wait(lambda: gone(c.lines("turn")[0][1]))


def test_codex_keeps_its_server_and_takes_a_thread_per_lesson(cli: Any) -> None:
    c = cli("codex", FAKE_CODEX.replace("BROKEN", "False"))
    c.p.warm("x")
    assert c.ask("lesson one") == "Fine then." and c.ask("why?", "lesson one") and c.ask("lesson two")
    assert [t[1] for t in c.lines("turn")] == ["thread-1", "thread-1", "thread-2"] and len(c.lines("start")) == 1
    assert json.loads(c.lines("thread")[0][2]) == {"model_reasoning_effort": "medium", "mcp_servers": {"mine": {"enabled": False}}}
    assert {x[1] for x in c.lines("effort")} == {"medium"}
    t0 = time.monotonic()
    with pytest.raises(Cancelled):
        c.ask("hang", "lesson two", cancelled=lambda: time.monotonic() - t0 > 0.3)
    assert c.ask("go on", "lesson two") and c.lines("turn")[-1][1] == "thread-3" and len(c.lines("start")) == 1
    assert "turn/interrupt" in [x[1] for x in c.lines("call")]
    local_worker.shutdown_all()
    assert gone(c.lines("start")[0][1])


def test_a_codex_server_that_does_not_work_gives_way_to_single_runs(cli: Any) -> None:
    c = cli("codex", FAKE_CODEX.replace("BROKEN", "True"))
    assert c.ask("lesson one") == "single run" and len(c.lines("exec")) == 1


def test_workers_end_when_the_core_is_killed(tmp_path: Path) -> None:
    Cli(tmp_path, "claude", FAKE_CLAUDE)
    code = (f"import os, sys, time; sys.path.insert(0, {str(ROOT)!r})\n"
            "from core.llm.providers.local_cli import LocalCliProvider\n"
            f"p = LocalCliProvider('local-cli:claude', executable={str(tmp_path / 'claude')!r}, persistent=True)\n"
            f"p.warm('x')\nwhile not os.path.exists({str(tmp_path / 'log')!r}) or not os.path.getsize({str(tmp_path / 'log')!r}): time.sleep(0.02)\n"
            "os._exit(9)")  # fmt: skip
    subprocess.run([sys.executable, "-c", code], check=False, timeout=20, stdout=subprocess.DEVNULL)
    pid = (tmp_path / "log").read_text(encoding="utf-8").split()[1]
    assert wait(lambda: gone(pid))


# --- a new subject while a lesson is open -----------------------------------------------------------------------------------

def test_another_subject_leaves_the_open_lesson() -> None:
    sent: list[Any] = []
    ended: list[str] = []
    loop = SimpleNamespace(gate=SimpleNamespace(pending=None, record=lambda *a: None), current=None,
                           teach_llm=SimpleNamespace(end_topic=lambda t: not ended.append(t)),
                           submit=lambda text, meta=None: (sent.append(meta), SimpleNamespace(id="t1"))[1])  # fmt: skip
    svc = DialogueService("core").attach(loop)
    beat = {"beat_index": 1, "latex": "a = b", "topic": "Entropy"}
    for letter in "EN":
        svc.judge = FastDecider(FakeLLM(default=letter))
        svc.turn({"text": f"words {letter}", "beat": beat})
    assert sent == [{"teach": True, "lesson": {"step": 2, "equation": "a = b", "lesson": "Entropy"}}, {"teach": True}]
    assert svc.close_lesson({"topic": "Entropy"}) == (200, {"ok": True, "closed": True}) and ended == ["Entropy"]
    assert svc.close_lesson({})[0] == 400
