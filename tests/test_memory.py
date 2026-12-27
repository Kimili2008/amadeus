"""MEM phase A: long-term memory (store, index, matching, cap, explicit commands, write pass, daily summary)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta

import pytest

from core.actions import ActionAudit
from core.config import REPO_ROOT
from core.llm.fake import FakeLLM
from core.memory import MemoryFlow, MemoryStore, StoreError, match_command, parse, route
from core.memory.rules import is_secret



# EN / JA / ZH samples (escapes: the repository is ASCII only)
JA_REMEMBER = "\u30c1\u30e5\u30fc\u30c8\u30ea\u30a2\u30eb\u306f\u6728\u66dc\u65e5\u3063\u3066\u899a\u3048\u3066\u304a\u3044\u3066"
JA_FORGET = "\u30c1\u30e5\u30fc\u30c8\u30ea\u30a2\u30eb\u306e\u3053\u3068\u306f\u5fd8\u308c\u3066"
JA_RECALL = "\u30c1\u30e5\u30fc\u30c8\u30ea\u30a2\u30eb\u306b\u3064\u3044\u3066\u4f55\u3092\u899a\u3048\u3066\u308b\uff1f"
ZH_REMEMBER = "\u8bb0\u4f4f\u6211\u7684\u8f85\u5bfc\u8bfe\u5728\u5468\u56db"
ZH_REMEMBER_TAIL = "\u6211\u7684\u8f85\u5bfc\u8bfe\u5728\u5468\u56db\uff0c\u8bb0\u4f4f"
ZH_FORGET = "\u5fd8\u6389\u8f85\u5bfc\u8bfe"
ZH_RECALL = "\u5173\u4e8e\u8f85\u5bfc\u8bfe\u4f60\u8bb0\u5f97\u4ec0\u4e48"
TUTORIAL_JA = "\u30c1\u30e5\u30fc\u30c8\u30ea\u30a2\u30eb"
TUTORIAL_ZH = "\u8f85\u5bfc\u8bfe"


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(tmp_path / "memory")
    s.ensure()
    return s


def flow(tmp_path, store, clock, llm=None, **kw):
    return MemoryFlow(store, ActionAudit(tmp_path / "audit.jsonl"), clock, "Europe/London", llm=llm, **kw)


def audit(tmp_path):
    p = tmp_path / "audit.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


# --- front matter, index ------------------------------------------------------------------------


def test_front_matter_parsing():
    f = parse("courses/la.md", "---\ndescription: Linear algebra course\naliases: [LA, matrices]\n---\n- [stated] exam in June\n* tutor is Dr A\n\n# heading\nplain line\n")
    assert f.description == "Linear algebra course" and f.aliases == ["LA", "matrices"]
    assert f.lines == ["[stated] exam in June", "tutor is Dr A", "plain line"]
    g = parse("x.md", "no front matter\n- a")
    assert g.description == "" and g.lines == ["no front matter", "a"]
    h = parse("x.md", "---\naliases: a, b\n---\n")
    assert h.aliases == ["a", "b"]


def test_seed_files_are_empty_and_index_uses_front_matter(store):
    assert store.read("profile.md").lines == [] and store.read("preferences.md").lines == []
    store.add_line("people/alice.md", "Alice is the user's lab partner", description="Alice, lab partner", aliases=["Ali"])
    idx = {e["path"]: e for e in store.index()}
    assert idx["people/alice.md"]["description"] == "Alice, lab partner" and idx["people/alice.md"]["aliases"] == ["Ali"]
    assert set(idx) == {"profile.md", "preferences.md", "plans.md", "people/alice.md"}


def test_paths_are_confined(store):
    for bad in ("../x.md", "/etc/passwd", "secrets/x.md", "people/../../x.md", "people/Alice.md", "days/2026-01-01.md",
                ".state.json", "people/a/b.md"):  # fmt: skip
        with pytest.raises(StoreError):
            store.add_line(bad, "x")


def test_size_cap(tmp_path):
    notes = []
    s = MemoryStore(tmp_path / "m", max_bytes=600, log=notes.append)
    s.ensure()
    for i in range(8):
        s.add_line("profile.md", f"fact number {i} " + "x" * 40)
    with pytest.raises(StoreError):
        for i in range(8, 30):
            s.add_line("profile.md", f"fact number {i} " + "x" * 40)
    assert len((tmp_path / "m" / "profile.md").read_bytes()) <= 600
    assert any("near its size cap" in n for n in notes)


def test_atomic_write_leaves_no_temp_files(store):
    store.add_line("profile.md", "a")
    assert not [p for p in store.root.rglob("*.tmp")]


# --- keyword / alias match and the block -------------------------------------------------------


def test_keyword_match_and_block(tmp_path, store, clock):
    store.add_line("profile.md", "[stated] the user studies electronics")
    store.add_line("courses/linear-algebra.md", "exam on 12 June", description="Linear algebra", aliases=["eigenvector", TUTORIAL_ZH])
    store.add_line("people/alice.md", "Alice is in the same lab", description="Alice", aliases=[])
    store.add_line("projects/robot.md", "robot arm project", description="Robot arm")
    f = flow(tmp_path, store, clock)
    names = [x.path for x in f.match("how does an eigenvector work, and is Alice coming?", store.files())]
    assert names == ["courses/linear-algebra.md", "people/alice.md"] or set(names) == {"courses/linear-algebra.md", "people/alice.md"}
    assert [x.path for x in f.match(f"{TUTORIAL_ZH}\u600e\u4e48\u6837", store.files())] == ["courses/linear-algebra.md"]
    b = f.block("tell me about linear algebra")
    assert b.startswith("## Memory") and "the user studies electronics" in b
    assert "- courses/linear-algebra.md: Linear algebra" in b       # index: descriptions only
    assert "exam on 12 June" in b                                      # matched file content
    assert "robot arm project" not in b                                # not matched: index line only
    assert "Never recite" in b and "persona" in b


def test_block_cap_truncates_matched_files_first(tmp_path, clock):
    s = MemoryStore(tmp_path / "m", max_bytes=65536)
    s.ensure()
    s.add_line("profile.md", "core fact stays")
    for i in range(200):
        s.add_line("courses/big.md", f"line {i} " + "y" * 60, description="Big course", aliases=["big"])
    b = flow(tmp_path, s, clock).block("big")
    assert len(b) <= 5000 and "core fact stays" in b and b.rstrip().endswith("...")


def test_empty_store_block_still_states_the_truth(tmp_path, store, clock):
    b = flow(tmp_path, store, clock).block("anything", status="Nothing was saved or deleted this turn.")
    assert "Nothing was saved or deleted this turn." in b and "These notes are your files" in b


# --- explicit commands: routing in EN / JA / ZH ---------------------------------------------------


@pytest.mark.parametrize("text,kind,arg", [
    ("remember that my tutorial is on Thursdays", "remember", "my tutorial is on Thursdays"),
    ("Please remember I prefer short answers", "remember", "I prefer short answers"),
    ("don't forget that my exam is in June", "remember", "my exam is in June"),
    ("forget my tutorial", "forget", "tutorial"),
    ("forget about the robot project", "forget", "robot project"),
    ("what do you remember about my tutorial?", "recall", "tutorial"),
    (JA_REMEMBER, "remember", TUTORIAL_JA + "\u306f\u6728\u66dc\u65e5"),
    (JA_FORGET, "forget", TUTORIAL_JA),
    (JA_RECALL, "recall", TUTORIAL_JA),
    (ZH_REMEMBER, "remember", "\u6211\u7684" + TUTORIAL_ZH + "\u5728\u5468\u56db"),
    (ZH_REMEMBER_TAIL, "remember", "\u6211\u7684" + TUTORIAL_ZH + "\u5728\u5468\u56db"),
    (ZH_FORGET, "forget", TUTORIAL_ZH),
    (ZH_RECALL, "recall", TUTORIAL_ZH),
])  # fmt: skip
def test_command_matching(text, kind, arg):
    c = match_command(text)
    assert c is not None and c.kind == kind and c.arg == arg


@pytest.mark.parametrize("text", ["forget it", "hello", "I remember the old days", "what is an op-amp", ""])
def test_no_command(text):
    assert match_command(text) is None


def test_route(store):
    store.add_line("people/alice.md", "x", description="Alice", aliases=["Ali"])
    idx = store.index()
    assert route("Alice moved to London", idx) == "people/alice.md"
    assert route("I prefer short answers", idx) == "preferences.md"
    assert route("call me by my nickname", idx) == "preferences.md"
    assert route("my tutorial is on Thursdays", idx) == "profile.md"


def test_remember_forget_recall_via_context(tmp_path, store, clock):
    f = flow(tmp_path, store, clock)
    r = f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "t1"})
    assert r["command"] == "remember" and "Saved to profile.md" in r["note"] and "Confirm in one short line" in r["text"]
    assert store.read("profile.md").lines == ["[stated] my tutorial is on Thursdays"]
    again = f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "t1"})  # same turn: once
    assert again["note"] == r["note"] and store.read("profile.md").lines == ["[stated] my tutorial is on Thursdays"]
    rec = f.context({"text": "what do you remember about my tutorial?", "turn_id": "t2"})
    assert "Answer from these notes only" not in rec["note"] and "my tutorial is on Thursdays" in rec["note"]
    fg = f.context({"text": "forget my tutorial", "turn_id": "t3"})
    assert "These notes were deleted" in fg["note"] and "my tutorial is on Thursdays" in fg["note"]
    assert store.read("profile.md").lines == []
    none = f.context({"text": "forget my tutorial", "turn_id": "t4"})
    assert "Nothing stored matched" in none["note"]
    types = [a["type"] for a in audit(tmp_path)]
    assert types == ["memory_write", "memory_forget"]


def test_recall_never_says_nothing_stored(tmp_path, store, clock):
    store.add_line("plans.md", "[stated] Thursday 2026-12-10 dentist at 9")
    store.add_line("plans.md", "[stated] Friday 2026-12-11 lab report due")
    f = flow(tmp_path, store, clock)
    for q in ("what I have to do tomorrow", "my week events"):
        r = f.context({"text": f"what do you remember about {q}?", "turn_id": q})
        assert r["command"] == "recall"
        assert "Nothing is stored" not in r["note"] and "Say so honestly" not in r["note"]
        assert "Answer from these notes only" not in r["note"]
        assert "Thursday 2026-12-10 dentist at 9" in r["text"] and "lab report due" in r["text"]


def test_recall_empty_memory_injects_no_hardcoded_nothing(tmp_path, store, clock):
    f = flow(tmp_path, store, clock)
    r = f.context({"text": "what do you remember about my week events?", "turn_id": "e"})
    assert "Nothing is stored" not in r["note"] and "Say so honestly" not in r["note"]


def test_explicit_remember_refuses_secrets(tmp_path, store, clock):
    f = flow(tmp_path, store, clock)
    r = f.context({"text": "remember that my card number is 4111 1111 1111 1111", "turn_id": "x"})
    assert "NOT stored" in r["note"] and store.read("profile.md").lines == []
    assert audit(tmp_path)[-1]["status"] == "refused"


def test_proactive_turns_never_run_commands(tmp_path, store, clock):
    f = flow(tmp_path, store, clock)
    r = f.context({"text": "remember that x is y", "proactive": True})
    assert r["command"] is None and store.read("profile.md").lines == []


# --- automatic write pass --------------------------------------------------------------------------


def test_write_pass_validation_and_updates(tmp_path, store, clock):
    store.add_line("profile.md", "the user's tutorial is on Thursdays")
    llm = FakeLLM(script=[json.dumps({"changes": [
        {"file": "people/alice.md", "line": "Alice is the user's lab partner", "description": "Alice", "aliases": ["Ali"]},
        {"file": "profile.md", "old": "the user's tutorial is on Thursdays", "new": "the user's tutorial moved to Fridays"},
        {"file": "../../etc/x.md", "line": "escape"},
        {"file": "/tmp/x.md", "line": "absolute"},
        {"file": "notes/x.md", "line": "not an allowed folder"},
        {"file": "profile.md", "line": "card 4111-1111-1111-1111"},
        {"file": "profile.md", "line": "card 4111111111111111"},
        {"file": "profile.md", "line": "password is hunter2"},
        {"file": "profile.md", "line": "the user takes medication for anxiety"},
        {"file": "days/2026-12-01.md", "line": "days are for the summary only"},
    ]})])  # fmt: skip
    f = flow(tmp_path, store, clock, llm=llm)
    f.turn({"user": "Alice is my lab partner. Oh and the tutorial moved to Fridays.", "reply": "Noted."})
    applied = f.write_pass()
    assert [a["kind"] for a in applied] == ["add", "update"]
    assert store.read("people/alice.md").lines == ["[auto] Alice is the user's lab partner"]
    assert store.read("people/alice.md").aliases == ["Ali"]
    assert store.read("profile.md").lines == ["[auto] the user's tutorial moved to Fridays"]
    assert not (store.root.parent.parent / "etc").exists()
    rows = audit(tmp_path)
    assert [r["status"] for r in rows if r["type"] == "memory_write" and r["status"] == "rejected"].__len__() == 8
    assert any(r["type"] == "memory_update" and r["status"] == "ok" for r in rows)
    assert "Alice is my lab partner" in llm.calls[0].messages[1].content            # the transcript went in
    assert "Never passwords" in llm.calls[0].messages[0].content


def test_write_pass_runs_only_after_quiet_time(tmp_path, store, clock):
    llm = FakeLLM(default=json.dumps({"changes": []}))
    f = flow(tmp_path, store, clock, llm=llm, quiet_s=600, summary_hour=4)
    f._state["summarized"] = [(clock.now().date() - timedelta(days=1)).isoformat()]   # no summary in this test
    f.turn({"user": "my exam is on Friday", "reply": "hi"})
    assert f.tick() is None and not llm.calls                 # just talked
    clock.advance(601)
    assert f.tick() == "pass" and len(llm.calls) == 1
    assert f.tick() is None and len(llm.calls) == 1           # nothing new since the pass
    f.turn({"user": "I also have a lab on Monday", "reply": "ok"})
    clock.advance(601)
    assert f.tick() == "pass" and "lab on Monday" in llm.calls[1].messages[1].content
    assert "exam is on Friday" not in llm.calls[1].messages[1].content


CH = {"file": "profile.md", "line": "the user studies physics"}


def _ch(i):
    return {"file": "profile.md", "line": f"the user likes topic number {i}"}


def test_json_fenced_prose_list_and_truncated():
    from core.memory.engine import _json

    assert _json("```json\n" + json.dumps({"changes": [CH]}) + "\n```") == {"changes": [CH]}
    prose = 'Sure! {"note": 1} here: ' + json.dumps({"changes": [CH]}) + ' and {"other": 2} bye'
    assert _json(prose) == {"changes": [CH]}
    assert _json("Result: " + json.dumps([CH])) == [CH]
    full = json.dumps({"changes": [_ch(1), _ch(2), _ch(3)]})
    cut = full[: full.rindex('"line"') + 10]          # third element cut off
    assert _json(cut) == {"changes": [_ch(1), _ch(2)]}
    assert _json('{"lines": ["a", "b", "c') == {"lines": ["a", "b"]}
    with pytest.raises(ValueError):
        _json("no json at all")


def test_slim_reply_removes_formula_and_en_half():
    from core.memory.engine import _slim_reply

    r = "Hello <formula>E=mc^2</formula> there ||EN|| English subtitle here"
    assert _slim_reply(r) == "Hello there"
    assert len(_slim_reply("x" * 500)) == 150


def _backoff_flow(tmp_path, store, clock, llm):
    f = flow(tmp_path, store, clock, llm=llm, quiet_s=600, summary_hour=4)
    f._state["summarized"] = [(clock.now().date() - timedelta(days=1)).isoformat()]
    f.turn({"user": "I study physics", "reply": "ok"})
    clock.advance(601)
    return f


def test_write_pass_garbage_backs_off_then_skips_batch(tmp_path, store, clock):
    llm = FakeLLM(default="garbage")
    f = _backoff_flow(tmp_path, store, clock, llm)
    assert f.tick() == "pass" and len(llm.calls) == 1
    assert f.status()["failures"] == 1 and f.status()["retry_in_s"] == 120
    clock.advance(119)
    assert f.tick() is None and len(llm.calls) == 1            # inside the 2 min window
    clock.advance(2)
    assert f.tick() == "pass" and len(llm.calls) == 2           # allowed again
    assert f.status()["retry_in_s"] == 600
    clock.advance(601)
    assert f.tick() == "pass" and len(llm.calls) == 3           # third parse failure: skipped
    assert f._state["pass_upto"] is not None and f.status()["failures"] == 0
    clock.advance(7200)
    assert f.tick() is None and len(llm.calls) == 3


def test_write_pass_provider_error_never_skips_and_caps_at_60_min(tmp_path, store, clock):
    llm = FakeLLM(default=ConnectionError("down"))
    f = _backoff_flow(tmp_path, store, clock, llm)
    delays = []
    for _ in range(6):
        assert f.tick() == "pass"
        delays.append(f.status()["retry_in_s"])
        clock.advance(delays[-1] + 1)
    assert delays == [120, 600, 1800, 3600, 3600, 3600]
    assert f._state["pass_upto"] is None and len(llm.calls) == 6


def test_write_pass_success_clears_failure_state(tmp_path, store, clock):
    llm = FakeLLM(script=["garbage", json.dumps({"changes": [CH]})])
    f = _backoff_flow(tmp_path, store, clock, llm)
    f.tick()
    assert f.status()["failures"] == 1
    clock.advance(121)
    assert f.tick() == "pass"
    assert f.status()["failures"] == 0 and f.status()["retry_in_s"] == 0
    assert f._state["last_pass"] and store.read("profile.md").lines == ["[auto] " + CH["line"]]
    assert llm.calls[0].max_tokens == 2000


# --- daily summary -----------------------------------------------------------------------------------


def test_daily_summary_from_audit_and_transcript(tmp_path, store, clock):
    day = clock.now().date()
    a = ActionAudit(tmp_path / "audit.jsonl")
    t0 = datetime(day.year, day.month, day.day, 9, 0, tzinfo=clock.now().tzinfo)
    a.record(ts=t0, source="speech", type="study", params={"op": "enter", "mode": "study"}, status="accepted")
    a.record(ts=t0 + timedelta(minutes=95), source="speech", type="study", params={"op": "exit", "mode": "off"}, status="accepted")
    a.record(ts=t0 + timedelta(minutes=1), source="app", type="lock_started", params={}, status="locked")
    a.record(ts=t0 + timedelta(hours=14), source="app", type="night_call", params={"reason": "night_1"}, status="answered")
    a.record(ts=t0 - timedelta(days=1), source="app", type="lock_started", params={}, status="locked")   # other day
    llm = FakeLLM(script=[json.dumps({"lines": ["Worked on the op-amp problem sheet.", "password is abc", "Planned to revise on Sunday."]})])
    f = MemoryFlow(store, a, clock, "Europe/London", llm=llm)
    f.turn({"user": "I'm doing the op-amp sheet today", "reply": "Good."})
    lines = f.daily_summary(day)
    assert lines[:3] == ["Study mode: 1 session(s), about 95 min.", "Study locks started: 1.",
                         "Calls from the companion: 1 answered, 0 missed."]  # fmt: skip
    assert "Worked on the op-amp problem sheet." in lines and "password is abc" not in lines
    assert 3 <= len(lines) <= 8
    saved = store.read(f"days/{day.isoformat()}.md")
    assert saved.lines == lines and saved.description == f"Summary of {day.isoformat()}"


def test_daily_summary_runs_once_after_4am_when_quiet(tmp_path, store, clock):
    llm = FakeLLM(default=json.dumps({"lines": []}))
    f = flow(tmp_path, store, clock, llm=llm, quiet_s=600, summary_hour=4)   # clock: 12:00 local
    yesterday = (clock.now().date() - timedelta(days=1)).isoformat()
    a = ActionAudit(tmp_path / "audit.jsonl")
    a.record(ts=clock.now() - timedelta(days=1), source="app", type="lock_started", params={}, status="locked")
    assert f.tick() == "summary" and store.read(f"days/{yesterday}.md") is not None
    assert f.tick() is None   # once


# --- bridge: memory_context --------------------------------------------------------------------------






def test_is_secret():
    assert is_secret("my PIN code is 1234") and is_secret("IBAN GB33BUKB20201555555555") and is_secret("AB 12 34 56 C")
    assert not is_secret("the user's tutorial is on Thursdays at 14:00")


# --- MEMFIX4 ---------------------------------------------------------------------------------------------
# fake secrets are assembled at run time so the repository holds no key-shaped strings


@pytest.mark.parametrize("text", [
    "my card is 4111 1111 1111 1111", "card 4111-1111-1111-1111", "card 4111111111111111",
    "amex 3782 822463 10005",                                                 # 4-6-5, Luhn valid
    "my password is hunter2", "the passcode is 9911",
    "my api key is " + "sk-" + "proj-" + "a1B2c3D4e5F6g7H8i9J0k1L2",
    "token: " + "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4",
    "aws " + "AKIA" + "ABCDEFGHIJKLMNOP",
    "jwt " + "eyJ" + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghij",
    "my access token is 9f8e7d6c5b4a39281706f5e4d3c2b1a0",
])  # fmt: skip
def test_is_secret_blocks_real_secrets(text):
    assert is_secret(text), text


@pytest.mark.parametrize("text", [
    "The user's student ID is 20235512.", "student number 1234567890", "The exam is on 20261215.",
    "The user's course code is 12345678.", "The user moved on 2026-12-09 2026-12-10.", "call 07700 900123",
    "The user scored 12345678 points.", "card-like but not Luhn 4111 1111 1111 1112", "order number 1234567812345678",
    "the token economy lecture is on Friday", "The user works on API design.",
])  # fmt: skip
def test_is_secret_allows_plain_numbers(text):
    assert not is_secret(text), text


@pytest.mark.parametrize("text", [
    "remember that my tutorial is on Thursdays", "Remember: exam on Friday", "hey, please remember I like tea",
    "can you remember my lab partner is Alice", "I want you to remember that I hate mornings",
    "don't forget that my exam is on the 15th", "my tutor is Bob, remember that", "note this down for me: x",
    "remind me at 5 and note down that I have a meeting", "write that down", "forget my tutorial",
    "please forget about the dentist", "what do you remember about my tutorial?", "do you remember my exam date",
    "what have you saved about me", "delete that from your memory", "what's in your notes",
    "keep this in mind: I am vegetarian", "memorize that my locker is 42",
    "\u8bb0\u4f4f\u6211\u7684\u8f85\u5bfc\u8bfe\u5728\u5468\u56db", "\u5e2e\u6211\u8bb0\u4e00\u4e0b",
    "\u5fd8\u6389\u8f85\u5bfc\u8bfe", "\u4f60\u8bb0\u5f97\u6211\u7684\u751f\u65e5\u5417", "\u522b\u5fd8\u4e86\u6211\u7684\u8003\u8bd5",
    "\u899a\u3048\u3066\u304a\u3044\u3066", "\u5fd8\u308c\u3066", "\u30e1\u30e2\u3057\u3066",
])  # fmt: skip
def test_prefilter_keeps_commands(text):
    from core.memory.rules import prefilter

    assert prefilter(text), text


@pytest.mark.parametrize("text", [
    "I remember the old days", "I can't remember the formula for this", "I always forget my keys",
    "delete this file please", "my laptop has 16 GB of memory", "erase the whiteboard", "forget it",
    "never mind, forget about it", "the memory leak is in my code", "save the document",
    "\u6211\u5fd8\u4e86\u5e26\u4f1e", "\u6211\u8bb0\u5f97\u90a3\u5929", "\u6211\u5728\u5199\u7b14\u8bb0",
    "\u6211\u5728\u5199\u65e5\u8bb0", "\u5220\u9664\u8fd9\u4e2a\u6587\u4ef6", "\u5fd8\u308c\u305f",
])  # fmt: skip
def test_prefilter_skips_chatter(text):
    from core.memory.rules import prefilter

    assert not prefilter(text), text


@pytest.mark.parametrize("text", [
    "my exam is on Friday", "I have a tutorial tomorrow at 3", "Alice is moving to London next month",
    "I'm allergic to peanuts", "we are going to Paris on Saturday", "The lab report is due 2026-12-15",
    "Dan is a friend from school and he studies chemistry", "\u6211\u660e\u5929\u6709\u8003\u8bd5",
    "\u79c1\u306f\u7269\u7406\u3092\u52c9\u5f37\u3057\u3066\u3044\u307e\u3059",
])  # fmt: skip
def test_worth_recording_keeps_facts_and_plans(text):
    from core.memory.rules import worth_recording

    assert worth_recording(text), text


@pytest.mark.parametrize("text", [
    "", "hi", "hello hello", "ok", "okay thanks!", "lol", "haha", "good night", "yes", "sure, sounds good",
    "what is an op-amp?", "why?", "cool", "hmm ok", "explain that again?",
])  # fmt: skip
def test_worth_recording_skips_chatter(text):
    from core.memory.rules import worth_recording

    assert not worth_recording(text), text


def test_trivial_batch_is_marked_read_without_llm(tmp_path, store, clock):
    llm = FakeLLM(default=json.dumps({"changes": []}))
    f = flow(tmp_path, store, clock, llm=llm, quiet_s=600, summary_hour=4)
    f._state["summarized"] = [(clock.now().date() - timedelta(days=1)).isoformat()]
    f.turn({"user": "hello", "reply": "hi"})
    f.turn({"user": "ok thanks", "reply": "sure"})
    clock.advance(601)
    assert f.tick() == "pass" and not llm.calls and f.status()["turns_pending"] == 0
    assert f.tick() is None and not llm.calls


def _tx(f, day, *users):
    f.tx_dir.mkdir(parents=True, exist_ok=True)
    p = f.tx_dir / f"{day}.jsonl"
    with p.open("a", encoding="utf-8") as fh:
        for i, u in enumerate(users):
            fh.write(json.dumps({"ts": f"{day}T10:{i:02d}:00+00:00", "user": u, "reply": "ok", "proactive": False}) + "\n")


def test_old_unprocessed_transcripts_are_read_bounded(tmp_path, store, clock, monkeypatch):
    import core.memory.engine as eng

    monkeypatch.setattr(eng, "MAX_PASS_TURNS", 3)
    llm = FakeLLM(default=json.dumps({"changes": []}))
    f = flow(tmp_path, store, clock, llm=llm, quiet_s=600, summary_hour=4)
    f._state["summarized"] = [(clock.now().date() - timedelta(days=1)).isoformat()]
    _tx(f, "2026-11-20", *[f"my fact number {i} is true" for i in range(5)])    # 11 days old: never read before
    _tx(f, "2026-11-25", "I have a lab on Monday")
    assert f.status()["turns_pending"] == 6
    assert f.tick() == "pass" and "fact number 2" in llm.calls[0].messages[1].content
    assert "fact number 3" not in llm.calls[0].messages[1].content                         # bounded: 3 turns per run
    assert f.tick() == "pass" and "fact number 4" in llm.calls[1].messages[1].content
    assert "lab on Monday" not in llm.calls[1].messages[1].content                         # one file per run
    assert f.tick() == "pass" and "lab on Monday" in llm.calls[2].messages[1].content
    assert f.tick() is None and len(llm.calls) == 3 and f.status()["turns_pending"] == 0
    st = json.loads(f.state_path.read_text())
    assert st["tx_done"] == {"2026-11-20.jsonl": 5, "2026-11-25.jsonl": 1}
    g = flow(tmp_path, store, clock, llm=llm)                                                # survives a restart
    assert g.status()["turns_pending"] == 0


def test_state_from_before_memfix4_uses_the_watermark(tmp_path, store, clock):
    f = flow(tmp_path, store, clock)
    _tx(f, "2026-11-20", "I study physics", "I like tea")
    f.state_path.write_text(json.dumps({"pass_upto": "2026-11-20T10:00:00+00:00", "summarized": [], "last_pass": None}))
    g = flow(tmp_path, store, clock, llm=FakeLLM(default=json.dumps({"changes": []})))
    assert g.status()["turns_pending"] == 1                                                    # only the turn after it
    g.write_pass()
    assert "I like tea" in g.llm.calls[0].messages[1].content and "I study physics" not in g.llm.calls[0].messages[1].content


def _fill(store, rel, n, tag="auto", word="fact"):
    """Add up to n distinct lines; stop quietly when the file is full."""
    for i in range(n):
        try:
            store.add_line(rel, f"[{tag}] The user {word} number {i} " + "x" * 30)
        except StoreError:
            return


def test_compaction_merges_keeps_stated_and_is_audited(tmp_path, clock):
    s = MemoryStore(tmp_path / "m", max_bytes=1200)
    s.ensure()
    s.add_line("profile.md", "[stated] The user's exam is on 2026-12-15 in the Exam Schools.")
    _fill(s, "profile.md", 14)
    assert s.near_cap("profile.md")
    answer = {"lines": [{"text": "The user noted facts 0 to 13 about x.", "from": list(range(2, 16)), "until": None}]}
    llm = FakeLLM(script=[json.dumps(answer)])                     # the model drops the [stated] line
    f = flow(tmp_path, s, clock, llm=llm)
    assert f.compact_due() == ["profile.md"]
    assert f.compact("profile.md")
    lines = s.read("profile.md").lines
    assert "[stated] The user's exam is on 2026-12-15 in the Exam Schools." in lines          # put back verbatim
    assert "[auto] The user noted facts 0 to 13 about x." in lines and len(lines) == 2
    row = [a for a in audit(tmp_path) if a["type"] == "memory_compact"][-1]
    assert row["status"] == "ok" and row["params"]["method"] == "llm" and len(row["params"]["before"]) == 15
    assert not s.near_cap("profile.md") and f.compact_due() == []
    assert "Never drop a [stated] line" in llm.calls[0].messages[0].content


def test_compaction_stated_wins_and_tag_follows_sources(tmp_path, clock):
    s = MemoryStore(tmp_path / "m", max_bytes=1200)
    s.ensure()
    s.add_line("profile.md", "[auto] The user likes tea.")
    s.add_line("profile.md", "[stated] The user likes green tea.")
    _fill(s, "profile.md", 13)
    answer = {"lines": [{"text": "The user likes green tea.", "from": [1, 2]},
                        {"text": "The user has many x facts.", "from": list(range(3, 16))},
                        {"text": "no sources", "from": []}, {"text": "card 4111 1111 1111 1111", "from": [3]}]}
    f = flow(tmp_path, s, clock, llm=FakeLLM(script=[json.dumps(answer)]))
    f.compact("profile.md")
    assert s.read("profile.md").lines == ["[stated] The user likes green tea.", "[auto] The user has many x facts."]


def test_compaction_keeps_stated_lines_byte_for_byte(tmp_path, clock):
    s = MemoryStore(tmp_path / "m", max_bytes=1200)
    s.ensure()
    stated = "[stated] The user's exam is on 2026-12-15 in the Exam Schools (room 4B)."
    s.add_line("profile.md", stated)
    _fill(s, "profile.md", 14)
    answer = {"lines": [{"text": "Exam: 15 Dec 2026, Exam Schools.", "from": [1]},      # reworded [stated] fact
                        {"text": "The user noted facts 0 to 13 about x.", "from": list(range(2, 16))}]}
    f = flow(tmp_path, s, clock, llm=FakeLLM(script=[json.dumps(answer)]))
    assert f.compact("profile.md")
    lines = s.read("profile.md").lines
    assert stated in lines                                     # the original bytes, not the model's wording
    assert not any("15 Dec" in x for x in lines)


def test_compaction_without_llm_only_dedupes_unless_full(tmp_path, clock):
    s = MemoryStore(tmp_path / "m", max_bytes=1200)
    s.ensure()
    _fill(s, "profile.md", 13)
    dup = "[stated] The user fact number 0 " + "x" * 30                           # same text as an [auto] line
    s.replace_lines("profile.md", s.read("profile.md").lines + [dup])            # (add_line would refuse it)
    f = flow(tmp_path, s, clock, llm=None)
    n = len(s.read("profile.md").lines)
    assert f.compact("profile.md") and len(s.read("profile.md").lines) == n - 1
    assert s.read("profile.md").lines[0].startswith("[stated] The user fact number 0")   # stated copy wins, order kept
    assert not f.compact("profile.md")                                                   # nothing more without a model
    assert f.compact("profile.md", full=True)                                            # full: old [auto] lines go
    after = s.read("profile.md").lines
    assert after[0].startswith("[stated]") and len(after) < n - 1
    row = [a for a in audit(tmp_path) if a["type"] == "memory_compact"][-1]
    assert row["params"]["method"] == "rules" and row["params"]["dropped_auto"]


def test_full_file_is_compacted_then_the_remember_is_saved(tmp_path, clock):
    s = MemoryStore(tmp_path / "m", max_bytes=900)
    s.ensure()
    _fill(s, "profile.md", 30)                                     # stops when full (StoreError swallowed below)
    assert s.size("profile.md") > 900 * 0.8
    f = flow(tmp_path, s, clock, llm=None)
    r = f.context({"text": "remember that my tutorial is on Thursdays " + "y" * 60, "turn_id": "a"})
    assert "Saved to profile.md" in r["note"] and any("tutorial" in x for x in s.read("profile.md").lines)
    assert any(a["type"] == "memory_compact" and a["status"] == "ok" for a in audit(tmp_path))


def test_full_of_stated_says_honestly_it_was_not_saved(tmp_path, clock):
    s = MemoryStore(tmp_path / "m", max_bytes=700)
    s.ensure()
    _fill(s, "profile.md", 30, tag="stated")
    f = flow(tmp_path, s, clock, llm=None)
    before = s.read("profile.md").lines
    r = f.context({"text": "remember that my tutorial is on Thursdays " + "y" * 60, "turn_id": "a"})
    assert "NOT saved" in r["note"] and "could not be saved" in r["note"] and s.read("profile.md").lines == before
    assert "No memory was written this turn." in r["text"]


def test_tick_compacts_one_near_cap_file_once(tmp_path, clock):
    s = MemoryStore(tmp_path / "m", max_bytes=1200)
    s.ensure()
    _fill(s, "profile.md", 15)
    llm = FakeLLM(default=RuntimeError("down"))
    f = flow(tmp_path, s, clock, llm=llm, quiet_s=600)
    f._state["summarized"] = [(clock.now().date() - timedelta(days=1)).isoformat()]
    assert f.tick() == "compact" and len(llm.calls) == 1
    assert f.tick() is None and len(llm.calls) == 1                                          # not again at this size


LONG_REMEMBER = ("remember that " + " ".join(f"My friend number {i} lives in town {i} and likes subject {i}." for i in range(12)))


def test_long_remember_without_llm_is_split_not_dropped(tmp_path, store, clock):
    f = flow(tmp_path, store, clock, llm=None)
    assert len(LONG_REMEMBER) > 300
    r = f.context({"text": LONG_REMEMBER, "turn_id": "a"})
    lines = store.read("profile.md").lines
    assert r["command"] == "remember" and 2 <= len(lines) <= 6 and all(len(x) <= 220 for x in lines)
    assert "friend number 0" in lines[0] and "Saved this turn" in r["text"]
    if "friend number 11" not in " ".join(lines):                  # more than 6 pieces: the rest is reported
        assert "NOT saved" in r["note"] and "which part was not" in r["note"]


def test_long_remember_is_split_by_the_model(tmp_path, store, clock):
    notes = {"notes": [{"file": "people/alice.md", "line": "Alice is the user's lab partner.", "until": None},
                       {"file": "profile.md", "line": "The user studies physics at university.", "until": None},
                       {"file": "preferences.md", "line": "The user prefers short answers.", "until": None}]}
    llm = FakeLLM(script=[json.dumps(notes)])
    f = flow(tmp_path, store, clock, llm=llm)
    r = f.context({"text": "remember that " + "Alice is my lab partner, I study physics at university, and I prefer short "
                   "answers. " * 4, "turn_id": "a"})  # fmt: skip
    assert store.read("people/alice.md").lines == ["[stated] Alice is the user's lab partner."]
    assert store.read("preferences.md").lines == ["[stated] The user prefers short answers."]
    assert 'Saved to profile.md: "The user studies physics at university."' in r["note"]
    assert "NOT saved" not in r["note"] and llm.calls[0].max_tokens > 300


def test_interpreted_long_facts_list_is_kept(tmp_path, store, clock):
    facts = [f"the user's friend number {i} lives in town {i}" for i in range(3)]
    llm = FakeLLM(script=[j(kind="remember", facts=facts), RuntimeError("normalizer down")])
    f = flow(tmp_path, store, clock, llm=llm)
    f.context({"text": "hey so, could you please remember all of this for me? " + "; ".join(facts), "turn_id": "a"})
    joined = " ".join(store.read("profile.md").lines)
    assert all(x in joined for x in facts)


def test_interpreted_remember_with_nothing_says_not_saved(tmp_path, store, clock):
    f = flow(tmp_path, store, clock, llm=FakeLLM(script=[j(kind="remember", fact="")]))
    r = f.context({"text": "could you please remember this for me", "turn_id": "a"})
    assert r["command"] == "remember" and "NOTHING was saved" in r["note"]
    assert "No memory was written this turn." in r["text"] and all(not x.lines for x in store.files())


def test_message_over_2000_chars_says_the_rest_was_not_saved(tmp_path, store, clock):
    f = flow(tmp_path, store, clock, llm=None)
    r = f.context({"text": "remember that " + "I like tea. " * 200, "turn_id": "a"})
    assert "only its first 2000 characters were read" in r["note"]



# --- MEMFIX: natural speech, LLM interpretation, follow-ups, honesty --------------------------------------

MEETING = "\u6211\u660e\u5929\u4e0b\u53485\u70b9\u6709\u4f1a\u8bae"                     # I have a meeting tomorrow at 5 pm
GREET_CMD = "hello hello,\u6211\u660e\u5929\u4e0b\u53485\u70b9\u6709\u4f1a\u8bae\u5e2e\u6211\u8bb0\u4e00\u4e0b\u3002"
LIVE_FORGET_1 = "\u4f60\u597d\uff0c\u73b0\u5728\u6211\u60f3\u8bf7\u4f60\u5fd8\u6389\u3002"                  # please forget (no object)
LIVE_FORGET_2 = "\u60f3\u8ba9\u4f60\u5fd8\u6389\u6211\u660e\u5929\u7684\u4e8b\u60c5\u3002"                  # forget my tomorrow things
LIVE_FOLLOW = "\u8981\u6211\u660e\u5929\u7684\u4f1a\u8bae\u3002"                                    # the meeting I have tomorrow (follow-up)
LIVE_FORGET_3 = "\u4f60\u6587\u4ef6\u91cc\u8fd8\u6709\u6211\u8bf7\u4f60\u5fd8\u6389\u6211\u660e\u5929\u7684\u4f1a\u8bae\u3002"  # your file still has the meeting I asked you to forget


def j(**kw):
    return json.dumps(kw)


def with_meeting(tmp_path, store, clock, llm):
    store.add_line("profile.md", "[stated] " + MEETING)
    return flow(tmp_path, store, clock, llm=llm)


def test_greeting_is_not_saved_via_llm(tmp_path, store, clock):
    llm = FakeLLM(script=[j(kind="remember", fact="hello hello, " + MEETING), j(kind="none")])   # even a model that keeps it is cleaned; normalization unusable -> raw
    f = flow(tmp_path, store, clock, llm=llm)
    r = f.context({"text": GREET_CMD, "turn_id": "g1"})
    assert store.read("profile.md").lines == ["[stated] " + MEETING]
    assert 'Saved this turn: "[stated] ' + MEETING + '"' in r["text"] and "Saved to profile.md" in r["note"]
    assert len(llm.calls) == 2 and llm.calls[0].json_mode and llm.calls[0].temperature == 0.0 and llm.calls[0].max_tokens <= 300


def test_greeting_is_not_saved_by_the_regex_fallback(tmp_path, store, clock):
    f = flow(tmp_path, store, clock, llm=None)
    f.context({"text": GREET_CMD, "turn_id": "g2"})
    assert store.read("profile.md").lines == ["[stated] " + MEETING]


def test_live_forget_phrases_with_follow_up(tmp_path, store, clock):
    llm = FakeLLM(script=[
        j(kind="forget", lines=[], ask=True),                       # "please forget" - but what?
        j(kind="forget", lines=["profile.md#1"]),                   # the follow-up names it
        j(kind="forget", lines=["profile.md#1"]),                   # forget my tomorrow things
        j(kind="forget", lines=["profile.md#1"]),                   # your file still has ...
    ])
    f = with_meeting(tmp_path, store, clock, llm)
    f.turn({"user": "hello hello", "reply": "ok"})
    r1 = f.context({"text": LIVE_FORGET_1, "turn_id": "a"})
    assert "Ask in one short line what to forget" in r1["note"] and store.read("profile.md").lines != []
    assert "No memory was written this turn." in r1["text"]
    prompt = llm.calls[0].messages[1].content
    assert "profile.md#1: [stated] " + MEETING in prompt and "hello hello" in prompt        # numbered lines + previous turns
    f.turn({"user": LIVE_FORGET_1, "reply": "what should I forget?"})
    r2 = f.context({"text": LIVE_FOLLOW, "turn_id": "b"})                                    # no keyword: a follow-up
    assert r2["command"] == "forget" and 'Deleted this turn: "[stated] ' + MEETING in r2["text"]
    assert store.read("profile.md").lines == []
    assert "what should I forget?" in llm.calls[1].messages[1].content                       # the follow-up sees her question
    for n, phrase in enumerate((LIVE_FORGET_2, LIVE_FORGET_3)):
        store.add_line("profile.md", "[stated] " + MEETING)                                  # put it back for the next phrase
        assert store.read("profile.md").lines
        r = f.context({"text": phrase, "turn_id": f"f{n}"})
        assert "These notes were deleted" in r["note"] and store.read("profile.md").lines == [], phrase
    rows = [a for a in audit(tmp_path) if a["type"] == "memory_forget"]
    assert len(rows) == 3 and all(r["params"]["source"] == "interpreted" for r in rows)


def test_follow_up_expires(tmp_path, store, clock):
    llm = FakeLLM(default=j(kind="forget", lines=[], ask=True))
    f = with_meeting(tmp_path, store, clock, llm)
    f.context({"text": LIVE_FORGET_1, "turn_id": "a"})
    clock.advance(601)
    assert f.context({"text": LIVE_FOLLOW, "turn_id": "b"})["command"] is None
    assert len(llm.calls) == 1


def test_nothing_matches_says_so_and_waits_for_an_answer(tmp_path, store, clock):
    llm = FakeLLM(script=[j(kind="forget", lines=[]), j(kind="forget", lines=["profile.md#1"])])
    f = with_meeting(tmp_path, store, clock, llm)
    r = f.context({"text": "forget the dentist", "turn_id": "a"})
    assert "no stored note matches" in r["note"] and store.read("profile.md").lines
    assert f.context({"text": "the meeting", "turn_id": "b"})["command"] == "forget"
    assert store.read("profile.md").lines == []


def test_unknown_line_id_is_rejected(tmp_path, store, clock):
    f = with_meeting(tmp_path, store, clock, FakeLLM(default=j(kind="forget", lines=["profile.md#9", "../etc/passwd#1", "people/x.md#1"])))
    r = f.context({"text": "forget my meeting", "turn_id": "a"})
    assert store.read("profile.md").lines == ["[stated] " + MEETING] and "Nothing was deleted" in r["note"]
    assert not [a for a in audit(tmp_path) if a["type"] == "memory_forget"]


def test_secret_fact_from_the_model_is_refused(tmp_path, store, clock):
    f = flow(tmp_path, store, clock, llm=FakeLLM(default=j(kind="remember", fact="my card is 4111 1111 1111 1111")))
    r = f.context({"text": "note this down for me: my card is 4111 1111 1111 1111", "turn_id": "a"})
    assert store.read("profile.md").lines == [] and "NOT stored" in r["note"]
    assert "No memory was written this turn." in r["text"]


def test_llm_failure_falls_back_to_the_regexes(tmp_path, store, clock):
    store.add_line("profile.md", "[stated] my tutorial is on Thursdays")
    logs = []
    f = flow(tmp_path, store, clock, llm=FakeLLM(script=[RuntimeError("provider down"), "not json"]))
    f._log = logs.append
    r = f.context({"text": "forget my tutorial", "turn_id": "a"})        # provider error -> regex fallback
    assert "These notes were deleted" in r["note"] and store.read("profile.md").lines == []
    store.add_line("profile.md", "[stated] my tutorial is on Thursdays")
    r = f.context({"text": "forget my tutorial", "turn_id": "b"})        # unusable answer -> regex fallback
    assert store.read("profile.md").lines == [] and any("fallback" in x for x in logs)


def test_none_and_fast_path(tmp_path, store, clock):
    llm = FakeLLM(default=j(kind="none"))
    f = flow(tmp_path, store, clock, llm=llm)
    r = f.context({"text": "don't forget to drink water, it's hot today", "turn_id": "a"})   # said about something else
    assert r["command"] is None and r["note"] == "" and store.read("profile.md").lines == []
    assert len(llm.calls) == 1
    r = f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "b"})    # clear case: no interpretation call
    assert r["command"] == "remember" and len(llm.calls) == 2                              # (one normalization call)
    f.context({"text": "what do you remember about my tutorial?", "turn_id": "c"})          # recall: no LLM call
    assert len(llm.calls) == 2
    assert f.context({"text": "just chatting about the weather", "turn_id": "d"})["command"] is None   # pre-filter miss
    assert len(llm.calls) == 2


def test_reminder_request_stores_the_fact_only(tmp_path, store, clock):
    f = flow(tmp_path, store, clock, llm=FakeLLM(default=j(kind="remember", fact="meeting at 5 pm tomorrow")))
    f.context({"text": "remind me at 5 and note down that I have a meeting at 5 pm tomorrow", "turn_id": "a"})
    assert store.read("profile.md").lines == ["[stated] meeting at 5 pm tomorrow"]


def test_block_always_states_the_truth_and_the_instruction(tmp_path, store, clock):
    f = flow(tmp_path, store, clock)
    plain = f.context({"text": "hello there", "turn_id": "a"})["text"]
    assert "No memory was written this turn." in plain
    assert "answer only from the notes listed here" in plain and "Never claim to have saved or deleted" in plain
    assert "Kurisu" not in plain and "by name" not in plain.replace("how you address the user", "")   # no persona rules here
    r = f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "b"})["text"]
    assert 'Saved this turn: "[stated] my tutorial is on Thursdays"' in r and "No memory was written" not in r


# --- LATFIX: commands run in the background ------------------------------------------------------------










def test_deferred_context_writes_nothing_until_the_command_route(tmp_path, store, clock):
    llm = FakeLLM(default=j(kind="none"))
    f = flow(tmp_path, store, clock, llm=llm)
    body = {"text": "remember that my tutorial is on Thursdays", "turn_id": "a", "defer": True}
    r = f.context(body)
    assert r["deferred"] is True and r["command"] is None and llm.calls == [] and store.read("profile.md").lines == []
    assert "result is not known yet" in r["text"] and "No memory was written" not in r["text"]
    assert f.context(body)["deferred"] is False                           # a second LLM call of the same turn
    assert f.run_deferred(body) == {"ok": True, "outcome": "saved"}
    assert store.read("profile.md").lines == ["[stated] my tutorial is on Thursdays"]
    r = f.context({"text": "what do you remember about my tutorial?", "turn_id": "b", "defer": True})
    assert r["command"] == "recall" and r["deferred"] is False            # recall needs no LLM: still in the turn
    r = f.context({"text": "lovely weather", "turn_id": "c", "defer": True})
    assert r["deferred"] is False and "No memory was written this turn." in r["text"]


def test_deferred_outcomes(tmp_path, store, clock):
    f = flow(tmp_path, store, clock)                                      # no LLM: the regexes decide
    def run(text):
        return f.run_deferred({"text": text, "turn_id": text})["outcome"]

    assert run("remember that my tutorial is on Thursdays") == "saved"
    assert run("please remember that my tutorial is on Thursdays") == "known"
    assert run("remember that my card number is 4111 1111 1111 1111") == "not_saved"
    assert run("forget my dentist") == "nothing_deleted"
    assert f.context({"text": "the tutorial", "turn_id": "x", "defer": True})["deferred"] is True   # follow-up, no keyword
    assert run("forget my tutorial") == "deleted" and store.read("profile.md").lines == []
    assert run("lovely weather") is None


def test_deferred_write_error_is_not_a_success(tmp_path, store, clock, monkeypatch):
    f = flow(tmp_path, store, clock)

    def full(*a, **k):
        raise StoreError("disk")

    monkeypatch.setattr(f.store, "add_line", full)
    assert f.run_deferred({"text": "remember that my tutorial is on Thursdays", "turn_id": "a"})["outcome"] == "not_saved"


def test_json_truncated_with_inner_list_does_not_return_the_inner_list():
    from core.memory.engine import _json

    txt = '{"changes": [{"file": "people/a.md", "line": "x", "aliases": ["a", "b"]}, {"file": "profile.md", "li'
    assert _json(txt) == {"changes": [{"file": "people/a.md", "line": "x", "aliases": ["a", "b"]}]}


# --- MEMFIX3: plans with expiry, one normalized format, auto-record ---------------------------------------

from zoneinfo import ZoneInfo  # noqa: E402

from core.memory.engine import BLOCK_CHARS  # noqa: E402
from core.memory.store import _strip_tag  # noqa: E402


class DayClock:
    """A fixed local time (the shared clock fixture has no fixed calendar date)."""

    def __init__(self, *args):
        self.t = datetime(*args, tzinfo=ZoneInfo("Europe/London"))

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += timedelta(seconds=seconds)


GROCERY = "The user plans to buy groceries on Friday 2026-12-11."


def wed():
    return DayClock(2026, 12, 9, 0, 39)        # Wednesday


def test_friday_grocery_turn_becomes_a_dated_plan(tmp_path, store):
    llm = FakeLLM(script=[json.dumps({"changes": [{"file": "plans.md", "line": GROCERY, "until": "2026-12-11"}]})])
    f = flow(tmp_path, store, wed(), llm=llm)
    f.turn({"user": "I also plan to buy groceries on Friday", "reply": "Good plan."})
    applied = f.write_pass()
    assert applied and applied[0]["source"] == "auto"
    assert store.read("plans.md").lines == ["[auto] [until 2026-12-11] " + GROCERY]
    prompt = llm.calls[0].messages[1].content
    assert "Today: Wednesday 2026-12-09 (Europe/London)" in prompt and "[Wed 2026-12-09 00:39] USER: I also plan" in prompt
    assert "plans.md" in llm.calls[0].messages[0].content and "until" in llm.calls[0].messages[0].content


def test_plan_until_defaults_and_past_is_rejected(tmp_path, store):
    llm = FakeLLM(script=[json.dumps({"changes": [
        {"file": "plans.md", "line": "[auto] The user has a dentist appointment soon."},           # no until; tag stripped
        {"file": "plans.md", "line": "The user had a party on 2026-12-01.", "until": "2026-12-01"},  # past: rejected
        {"file": "plans.md", "line": "The user has a call on 2026-12-10.", "until": "not a date"},    # unparsable: default
        {"file": "profile.md", "line": "The user studies physics.", "until": "2026-12-01"},            # ignored off plans.md
    ]})])  # fmt: skip
    f = flow(tmp_path, store, wed(), llm=llm)
    f.turn({"user": "dentist soon, call tomorrow, I study physics", "reply": "ok"})
    f.write_pass()
    assert store.read("plans.md").lines == ["[auto] [until 2026-12-16] The user has a dentist appointment soon.",
                                            "[auto] [until 2026-12-16] The user has a call on 2026-12-10."]  # fmt: skip
    assert store.read("profile.md").lines == ["[auto] The user studies physics."]
    assert [r["status"] for r in audit(tmp_path) if r["type"] == "memory_write"].count("rejected") == 1


def test_prune_plans_expires_and_block_drops_them(tmp_path, store):
    clk = wed()
    store.add_line("plans.md", "[auto] [until 2026-12-11] " + GROCERY)
    store.add_line("plans.md", "[stated] [until 2026-12-20] The user has an exam on 2026-12-20.")
    store.add_line("plans.md", "[auto] The user has an undated plan.")                          # no until: kept
    f = flow(tmp_path, store, clk)
    assert f.prune_plans() == [] and "groceries" in f.block("x")
    clk.advance(3 * 86400)                                                                     # Saturday 2026-12-12
    b = f.block("x")
    assert "groceries" not in b and "The user has an exam on 2026-12-20." in b
    assert store.read("plans.md").lines == ["[stated] [until 2026-12-20] The user has an exam on 2026-12-20.",
                                            "[auto] The user has an undated plan."]  # fmt: skip
    rows = [r for r in audit(tmp_path) if r["type"] == "memory_expire"]
    assert len(rows) == 1 and rows[0]["params"] == {"file": "plans.md", "line": "[auto] [until 2026-12-11] " + GROCERY}
    assert f.prune_plans() == []


def test_tick_prunes_plans_even_when_not_quiet(tmp_path, store):
    clk = wed()
    store.add_line("plans.md", "[auto] [until 2026-12-09] The user has a tutorial today.")
    f = flow(tmp_path, store, clk, quiet_s=600)
    f.turn({"user": "hi", "reply": "hi"})
    clk.advance(86400)
    f.turn({"user": "hi again", "reply": "hi"})                                                  # just talked: not quiet
    assert f.tick() is None and store.read("plans.md").lines == []


def test_block_shows_upcoming_plans_within_the_cap(tmp_path):
    s = MemoryStore(tmp_path / "m", max_bytes=65536)
    s.ensure()
    s.add_line("profile.md", "[stated] The user studies electronics.")
    s.add_line("plans.md", "[auto] [until 2026-12-20] The user has an exam on 2026-12-20.")
    s.add_line("plans.md", "[auto] [until 2026-12-11] " + GROCERY)
    for i in range(30):
        s.add_line("plans.md", f"[auto] [until 2027-01-{i % 28 + 1:02d}] The user has plan number {i} " + "z" * 60)
    for i in range(200):
        s.add_line("courses/big.md", f"line {i} " + "y" * 60, description="Big course", aliases=["big"])
    b = flow(tmp_path, s, wed()).block("big")
    assert len(b) <= BLOCK_CHARS
    sec = b.split("### upcoming plans (today is Wednesday 2026-12-09)\n", 1)[1].split("\n\n", 1)[0]
    rows = sec.splitlines()
    assert rows[0] == "- " + GROCERY and rows[1] == "- The user has an exam on 2026-12-20."     # sorted by until, tags gone
    assert len(rows) <= 8 and len(sec) <= 900 and "[auto]" not in sec
    assert b.index("### profile") < b.index("### upcoming plans") < b.index("### index")
    assert "plans.md" not in b.split("### index", 1)[1]                                         # not shown twice


def test_remember_is_normalized(tmp_path, store):
    llm = FakeLLM(script=[j(file="courses/tutoring.md", line="[x] The user has a tutoring class on Thursdays.", until=None)])
    f = flow(tmp_path, store, wed(), llm=llm)
    r = f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "a"})
    assert store.read("courses/tutoring.md").lines == ["[stated] The user has a tutoring class on Thursdays."]
    assert 'Saved this turn: "[stated] The user has a tutoring class on Thursdays."' in r["text"]
    assert 'Saved to courses/tutoring.md: "The user has a tutoring class on Thursdays."' in r["note"]
    assert store.read("profile.md").lines == []
    c = llm.calls[0]
    assert c.json_mode and c.max_tokens == 300 and "Today: Wednesday 2026-12-09" in c.messages[1].content


def test_remember_a_plan_gets_until(tmp_path, store):
    llm = FakeLLM(script=[j(file="plans.md", line=GROCERY, until="2026-12-11")])
    f = flow(tmp_path, store, wed(), llm=llm)
    f.context({"text": "remember that I buy groceries on Friday", "turn_id": "a"})
    assert store.read("plans.md").lines == ["[stated] [until 2026-12-11] " + GROCERY]


def test_remember_refuses_secret_original_or_normalized(tmp_path, store):
    llm = FakeLLM(script=[j(file="profile.md", line="The user's card number is 4111 1111 1111 1111.", until=None)])
    f = flow(tmp_path, store, wed(), llm=llm)
    r = f.context({"text": "remember that my card number is 4111 1111 1111 1111", "turn_id": "a"})
    assert "NOT stored" in r["note"] and not llm.calls                                         # never sent to the model
    r = f.context({"text": "remember that my favourite shop is the corner one", "turn_id": "b"})
    assert "NOT stored" in r["note"] and len(llm.calls) == 1
    assert all(not x.lines for x in store.files())
    assert [a["status"] for a in audit(tmp_path)] == ["refused", "refused"]


def test_remember_falls_back_to_raw_text(tmp_path, store):
    logs = []
    llm = FakeLLM(script=[RuntimeError("down"), "not json", j(file="../x.md", line="bad path")])
    f = flow(tmp_path, store, wed(), llm=llm, log=logs.append)
    f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "a"})
    f.context({"text": "remember that I prefer short answers", "turn_id": "b"})
    f.context({"text": "remember that my exam is in June", "turn_id": "c"})
    assert store.read("profile.md").lines == ["[stated] my tutorial is on Thursdays", "[stated] my exam is in June"]
    assert store.read("preferences.md").lines == ["[stated] I prefer short answers"]
    assert len([x for x in logs if "normalization" in x]) == 1                                  # logged once


def test_strip_tag_strips_all_tags_and_dedupe_still_works(store):
    assert _strip_tag("[auto] [until 2026-12-11] The user shops.") == "The user shops."
    assert _strip_tag("[stated] x") == "x" and _strip_tag("plain") == "plain"
    assert store.add_line("plans.md", "[auto] [until 2026-12-11] The user shops on Friday.")
    assert not store.add_line("plans.md", "[stated] [until 2026-12-12] the user shops on friday.")
    assert store.update_line("plans.md", "The user shops on Friday.", "[auto] [until 2026-12-12] The user shops on Saturday.")
    assert store.read("plans.md").lines == ["[auto] [until 2026-12-12] The user shops on Saturday."]


# --- MEMFIX3b: honesty section, memory events, undo ------------------------------------------------------

from core.memory.engine import NO_WRITE_NOTE  # noqa: E402


class FakeHub:
    def __init__(self, fail=False):
        self.events, self.routes, self.gets, self.fail = [], {}, {}, fail

    def on(self, route, fn):
        self.routes[route] = fn

    def on_get(self, route, fn):
        self.gets[route] = fn

    def publish(self, event, data):
        if self.fail:
            raise RuntimeError("channel down")
        self.events.append((event, data))
        return 1


def hubbed(tmp_path, store, clock, llm=None, fail=False):
    h = FakeHub(fail=fail)
    return flow(tmp_path, store, clock, llm=llm).register(h), h


def _section(block):
    return block.rsplit("### this turn\n", 1)[1]


def test_no_write_turn_ends_with_the_honesty_section(tmp_path, store, clock):
    f = flow(tmp_path, store, clock)
    plain = f.context({"text": "I plan to buy groceries on Friday", "turn_id": "a"})["text"]
    assert plain.endswith("### this turn\n" + NO_WRITE_NOTE) and len("### this turn\n" + NO_WRITE_NOTE) < 450
    assert "Only claim" not in plain
    saved = f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "b"})["text"]
    sec = _section(saved)
    assert saved.endswith(sec) and 'Saved this turn: "[stated] my tutorial is on Thursdays"' in sec
    assert sec.endswith("Only claim what is listed here.") and "No memory was written" not in saved
    rec = f.context({"text": "what do you remember about my tutorial?", "turn_id": "c"})["text"]
    assert rec.endswith(NO_WRITE_NOTE) and rec.index("## Memory command") < rec.index("### this turn")   # note before
    pro = f.context({"text": "", "proactive": True})["text"]
    assert "### this turn" not in pro and "No memory was written" not in pro


def test_saved_section_stays_short(tmp_path, store, clock):
    f = flow(tmp_path, store, clock)
    st = f._status_line({"saved": ["[stated] " + "a" * 190] * 3, "deleted": ["[auto] " + "b" * 190] * 3})
    assert len("### this turn\n" + st) < 450 and st.endswith("Only claim what is listed here.")


def test_block_with_full_profile_stays_within_cap(tmp_path, clock):
    s = MemoryStore(tmp_path / "m", max_bytes=65536)
    s.ensure()
    for i in range(60):
        s.add_line("profile.md", f"[stated] profile fact number {i} " + "p" * 60)
    for i in range(200):
        s.add_line("courses/big.md", f"line {i} " + "y" * 60, description="Big course", aliases=["big"])
    f = flow(tmp_path, s, clock)
    b = f.context({"text": "tell me about big", "turn_id": "a"})["text"]
    assert len(b) <= BLOCK_CHARS and b.endswith("### this turn\n" + NO_WRITE_NOTE)


def test_events_for_remember_forget_auto_and_prune(tmp_path, store):
    clk = wed()
    llm = FakeLLM(script=[json.dumps({"changes": [
        {"file": "people/alice.md", "line": "Alice is the user's lab partner"},
        {"file": "profile.md", "old": "my tutorial is on Thursdays", "new": "The user's tutorial is on Fridays."},
    ]})])  # fmt: skip
    f, h = hubbed(tmp_path, store, clk)
    f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "a"})      # no LLM: raw fallback
    (ev, w), = h.events
    assert ev == "memory" and w["op"] == "write" and w["file"] == "profile.md" and w["text"] == "my tutorial is on Thursdays"
    assert w["tag"] == "stated" and w["source"] == "stated" and w["undoable"] is True and w["until"] is None
    assert len(w["id"]) == 12 and int(w["id"], 16) >= 0 and w["ts"] == clk.now().isoformat()
    f.llm = llm
    f.turn({"user": "Alice is my lab partner; the tutorial moved", "reply": "ok"})
    f.write_pass()
    add, upd = (d for _, d in h.events[1:3])
    assert add["op"] == "write" and add["tag"] == "auto" and add["source"] == "auto" and add["file"] == "people/alice.md"
    assert upd["op"] == "update" and upd["old"] == "my tutorial is on Thursdays" and upd["text"] == "The user's tutorial is on Fridays."
    f.llm = None
    store.add_line("profile.md", "[stated] my exam is in June")
    f.context({"text": "forget my exam", "turn_id": "b"})
    fg = h.events[-1][1]
    assert fg["op"] == "forget" and fg["text"] == "my exam is in June" and fg["source"] == "command" and fg["undoable"]
    store.add_line("plans.md", "[auto] [until 2026-12-09] The user has a tutorial today.")
    clk.advance(86400)
    assert f.prune_plans()
    ex = h.events[-1][1]
    assert ex["op"] == "expire" and ex["undoable"] is False and ex["until"] == "2026-12-09" and ex["tag"] == "auto"
    assert all({"id", "op", "file", "text", "tag", "source", "ts", "undoable", "until"} <= set(d) for _, d in h.events)
    assert len(h.events) == 5


def test_publish_failure_never_breaks_the_write(tmp_path, store, clock):
    logs = []
    f, _ = hubbed(tmp_path, store, clock, fail=True)
    f._log = logs.append
    f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "a"})
    f.context({"text": "remember that my exam is in June", "turn_id": "b"})
    assert store.read("profile.md").lines == ["[stated] my tutorial is on Thursdays", "[stated] my exam is in June"]
    assert len([x for x in logs if "publishing" in x]) == 1


def test_undo_write_forget_and_update(tmp_path, store, clock):
    f, h = hubbed(tmp_path, store, clock)
    assert h.routes["memory/undo"] == f.undo and "memory/status" in h.gets
    f.context({"text": "remember that my tutorial is on Thursdays", "turn_id": "a"})
    wid = h.events[-1][1]["id"]
    r = h.routes["memory/undo"]({"id": wid})
    assert r == {"ok": True, "op": "undo", "reverted": "write", "file": "profile.md", "text": "my tutorial is on Thursdays"}
    assert store.read("profile.md").lines == []
    u = h.events[-1][1]
    assert u["op"] == "undo" and u["undoable"] is False and u["reverted"] == "write" and u["of"] == wid
    assert f.undo({"id": wid}) == {"ok": False, "error": "unknown or already undone"}
    assert f.undo({"id": "nope"})["ok"] is False and f.undo({})["ok"] is False

    store.add_line("profile.md", "[stated] my exam is in June")
    f.context({"text": "forget my exam", "turn_id": "b"})
    assert store.read("profile.md").lines == []
    assert f.undo({"id": h.events[-1][1]["id"]})["reverted"] == "forget"
    assert store.read("profile.md").lines == ["[stated] my exam is in June"]

    f.apply_changes([{"file": "profile.md", "old": "my exam is in June", "new": "The user's exam is in July."}])
    upd = h.events[-1][1]
    assert upd["op"] == "update" and store.read("profile.md").lines == ["[auto] The user's exam is in July."]
    assert f.undo({"id": upd["id"]})["reverted"] == "update"
    assert store.read("profile.md").lines == ["[stated] my exam is in June"]
    rows = [a for a in audit(tmp_path) if a["type"] == "memory_undo"]
    assert [r["status"] for r in rows] == ["ok", "ok", "ok"] and rows[0]["params"]["id"] == wid
    assert rows[0]["params"]["line"] == "[stated] my tutorial is on Thursdays" and rows[0]["params"]["file"] == "profile.md"
