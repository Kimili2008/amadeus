"""ONBOARDING (core/onboarding.py, ui/onboarding.js): who sees it, what is kept, and that a step is checked by a real answer only.
The clicks themselves are in briefs/onboarding-ui-verify/flow.mjs."""

from __future__ import annotations

import json
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from core.curriculum.store import CurriculumStore
from core.hub import Hub
from core.hub_auth import HubAuth
from core.onboarding import STEPS, Onboarding
from tests.conftest import make_config
from tests.test_competitive import has_cjk
from tests.test_ui84fix3 import node_only

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"
PAGE, APP, JS, CSS = ((UI / n).read_text(encoding="utf-8") for n in ("index.html", "app.js", "onboarding.js", "app.css"))


@pytest.fixture
def cfg(tmp_path: Path) -> Any:
    c = make_config(tmp_path)
    c.paths.data_dir, c.paths.state_dir = str(tmp_path / "d"), str(tmp_path / "d/state")
    c.select_ask.stuck_points_path = str(tmp_path / "d/state/stuck_points.json")
    return c


def put(cfg: Any, rel: str, text: str = "{}") -> Path:
    p = Path(cfg.paths.data_dir) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def shown(o: Onboarding) -> tuple[bool, bool]:
    d = o.get()
    return d["card"], d["list"]


# --- who sees it ---------------------------------------------------------------------------------------------------------

def test_first_run_shows_only_the_list_and_remembers_dismissal(cfg: Any) -> None:
    assert shown(Onboarding.from_config(cfg)) == (False, True)
    put(cfg, "state/tone.json")   # what was made since the page first asked does not end it
    o = Onboarding.from_config(cfg)
    assert shown(o) == (False, True)
    assert o.set({"close": "card"})[1]["card"] is False
    assert shown(Onboarding.from_config(cfg)) == (False, True)
    assert o.set({"close": "list"})[0] == 200 and shown(Onboarding.from_config(cfg)) == (False, False)


@pytest.mark.parametrize("rel", ["curricula/algebra.json", "board/44d4f766316e.json", "competitive/m1/match.json", "dialogue/window.json",
                                 "state/study_sessions.json", "state/review_cards.json", "state/stuck_points.json", "state/teaching_model.json",
                                 "state/plugin.json", "state/onboarding.json"])  # fmt: skip
def test_an_installation_in_use_sees_nothing_and_nothing_is_written(cfg: Any, rel: str) -> None:
    kept = put(cfg, rel)
    before = {p for p in Path(cfg.paths.data_dir).rglob("*") if p.is_file()}
    o = Onboarding.from_config(cfg)
    assert shown(o) == (False, False)
    assert o.set({"done": "study"}) == (200, o.get()) and o.get()["done"] == []
    assert {p for p in Path(cfg.paths.data_dir).rglob("*") if p.is_file()} == before and kept.read_text() == "{}"
    assert o.set({"replay": True})[1]["guide"] and shown(Onboarding.from_config(cfg)) == (False, True)   # Replay always brings it back


def test_what_the_core_and_the_app_write_by_themselves_is_not_use(cfg: Any) -> None:
    for rel in ("state/hub-token", "state/language.json", "state/study.json", "state/lights_out.json", "competitive/arena.json", "memory/profile.md"):
        put(cfg, rel)
    assert shown(Onboarding.from_config(cfg)) == (False, True)


@pytest.mark.parametrize("text", ["", "[]", "{", '{"card": 1, "done": 3}'])
def test_a_broken_file_shows_nothing(cfg: Any, text: str) -> None:
    put(cfg, "state/onboarding.json", text)
    assert shown(Onboarding.from_config(cfg)) == (False, False)


# --- steps ---------------------------------------------------------------------------------------------------------------

def test_steps_are_kept_and_all_four_end_it(cfg: Any) -> None:
    o = Onboarding.from_config(cfg)
    for i, step in enumerate(("plugins", "curriculum", "practice")):
        d = o.set({"done": step})[1]
        assert len(d["done"]) == i + 1 and not d["card"] and d["list"]
    assert o.set({"done": "plugins"})[1]["done"] == ["curriculum", "practice", "plugins"] == Onboarding.from_config(cfg).get()["done"]
    assert o.set({"folded": True})[1]["folded"] is True
    d = o.set({"done": "study"})[1]
    assert d["done"] == list(STEPS) and not d["card"] and not d["list"]
    d = o.set({"replay": True})[1]
    assert (d["card"], d["list"], d["done"], d["folded"]) == (False, True, [], None)


@pytest.mark.parametrize("body", [{}, {"done": "x"}, {"done": ["study"]}, {"close": "all"}, {"folded": 1}, {"replay": False}, {"replay": True, "done": "study"}])
def test_other_requests_are_refused(cfg: Any, body: dict[str, Any]) -> None:
    o = Onboarding.from_config(cfg)
    before = o.get()
    assert o.set(body)[0] == 400 and o.get() == before


def test_the_routes_need_the_secret(cfg: Any, tmp_path: Path) -> None:
    hub = Hub(0, auth=HubAuth()).start()
    try:
        Onboarding.from_config(cfg).register(hub)
        for data in (None, b'{"replay": true}'):
            req = urllib.request.Request(f"{hub.url}/settings/onboarding", data=data, headers={"Content-Type": "application/json"})
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=5)
            assert e.value.code == 403
        assert hub._get("settings/onboarding")[1]["list"] is True and hub._post("settings/onboarding", {"close": "card"})[1]["card"] is False
    finally:
        hub.stop()


def test_earlier_use_is_looked_for_before_the_rest_of_the_core_is_built() -> None:
    run = (ROOT / "core/cli.py").read_text(encoding="utf-8").split("def _run(")[1]
    assert 0 < run.index("Onboarding.from_config(cfg).register(hub)") < min(run.index(x) for x in ("wire_features(", "build_dialogue_service(", "wire_review_cards("))


# --- the page --------------------------------------------------------------------------------------------------------------

def mod(code: str) -> Any:
    r = subprocess.run(["node", "-e", f"const O = require({json.dumps(str(UI / 'onboarding.js'))}); console.log(JSON.stringify((() => {{ {code} }})()));"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


@node_only
def test_a_step_is_done_by_a_real_answer_only() -> None:
    assert mod("""const ok = b => ({status: 200, body: {ok: true, ...b}}), T = {topics: []}, P = {plugins: []}; return [
      ['curriculum', 'GET', '/api/curriculum/qf', null, ok(T)], ['curriculum', 'GET', '/api/curricula', null, ok({curricula: []})], ['study', 'GET', '/api/curriculum/qf', null, ok(T)],
      ['curriculum', 'GET', '/api/curriculum/qf', null, {status: 200, body: {ok: false}}],
      ['study', 'POST', '/study/room/start', {}, ok({active: {id: 1}})], ['study', 'POST', '/study/room/start', {}, {status: 409, body: {ok: false}}], ['home', 'POST', '/study/room/end', {}, ok({})],
      ['board', 'POST', '/api/board/save', {items: {a: {}}}, ok({})], ['board', 'POST', '/api/board/save', {items: {}}, ok({})], ['board', 'POST', '/api/board/open', {}, ok({board: {}})],
      ['review', 'POST', '/api/review/rate', {}, ok({})], ['review', 'POST', '/api/review/rate', {}, {status: 409, body: {}}], ['review', 'POST', '/api/review/add', {}, ok({})],
      ['plugins', 'GET', '/plugins', null, ok(P)], ['home', 'GET', '/plugins', null, ok(P)], ['plugins', 'GET', '/plugins/active', null, ok({})]].map(a => O.stepOf(...a))""") == [
        "curriculum", "", "", "", "study", "", "", "practice", "", "", "practice", "", "", "plugins", "", ""]  # fmt: skip


def test_delete_restart_and_replay(cfg: Any) -> None:
    state = Onboarding.from_config(cfg)
    guide_id = state.get()["guide"]
    store = CurriculumStore(Path(cfg.paths.data_dir) / "curricula")
    guide = store.get(guide_id)
    assert guide and len(guide["categories"]) == 6 and all(t["practice_prompts"] for t in guide["topics"])
    assert store.delete(guide_id)
    state = Onboarding.from_config(cfg)
    assert state.get()["list"] and store.all() == []
    personal = store.add({"id": guide_id, "subject": "My notes", "topics": [], "updated_at": "9999"})
    restored = state.set({"replay": True})[1]["guide"]
    assert restored != personal["id"]
    assert state.set({"replay": True})[1]["guide"] == restored
    assert [d["id"] for d in store.all()] == [restored, personal["id"]]


def test_interrupted_seed_recovers_on_restart(cfg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    original = CurriculumStore.add
    def interrupt(store, doc):
        original(store, doc)
        raise OSError("interrupted after curriculum write")

    with monkeypatch.context() as patch:
        patch.setattr(CurriculumStore, "add", interrupt)
        Onboarding.from_config(cfg)
    state = Onboarding.from_config(cfg).get()
    store = CurriculumStore(Path(cfg.paths.data_dir) / "curricula")
    assert state["list"] and [d["id"] for d in store.all()] == [state["guide"]]
    assert "guide_pending" not in state


def test_only_the_expanded_checklist_is_rendered() -> None:
    assert "What would you like to start with?" not in JS and "folded" not in JS
    assert "Dismiss" in JS and "@media (max-width:700px){.on-s" in CSS


@node_only
def test_the_page_and_the_core_mean_the_same_steps() -> None:
    assert mod("return O.STEPS.map(x => x[0])") == list(STEPS)


def test_the_row_in_settings_and_where_it_is_drawn() -> None:
    general = PAGE.split("<h2>General</h2>")[1].split("</section>")[0]
    assert re.findall(r'<div class="r" id="(\w+)" hidden>', general)[-1] == "rowIntro" and general.rindex("Introduction") > general.index("Reduce motion")
    assert re.search(r'Introduction</div><button class="b card" id="introAgain" type="button"><span class="f">Replay</span>', general)
    assert "Tutorial" not in PAGE + JS and 'id="setTeach"' in general
    assert PAGE.index('id="home"') < PAGE.index('id="intro"') < PAGE.index('id="study"')   # a part of Home: pages and dialogs are above it
    assert PAGE.index("onboarding.js") < PAGE.index('"app.js"') and "localStorage" not in JS
    assert all(int(z) < 5 for z in re.findall(r"\.on-[cs]\{[^}]*z-index:(\d+)", CSS))


@pytest.mark.parametrize("path", [UI / "onboarding.js", UI / "app.js", UI / "app.css", UI / "index.html", ROOT / "core/onboarding.py", Path(__file__)], ids=lambda p: p.name)
def test_words(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert not has_cjk(text) and (path == Path(__file__) or not re.search(r"kurisu|makise|steins|okabe", text, re.I))


@pytest.mark.parametrize("version", [None, 1])
def test_old_guide_upgrades_in_place_and_readings_survive_replay(cfg: Any, version: int | None) -> None:
    store = CurriculumStore(Path(cfg.paths.data_dir) / "curricula")
    old = {"id": "kept-guide", "starter_guide": True, "topics": [
        {"title": "Work on the Board", "mastery": "done", "starred": True},
        {"title": "Build a topic list", "mastery": "learning"},
    ]}
    if version is not None:
        old["guide_version"] = version
    store.add(old)
    state = Onboarding.from_config(cfg)
    assert not state.get()["list"]
    guide, = store.all()
    assert guide["id"] == "kept-guide" and guide["guide_version"] == 3
    topics = guide["topics"]
    assert [t["title"][:3] for t in topics] == [f"{n:02}." for n in range(1, 11)]
    assert [t["prereqs"] for t in topics] == [[]] + [[t["id"]] for t in topics[:-1]]
    assert [len(t["resources"]) for t in topics] == [3, 3, 0, 0, 4, 1, 0, 3, 0, 0]
    assert all(r["url"].startswith("https://") for t in topics for r in t["resources"])
    assert topics[5]["mastery"] == "done" and topics[5]["starred"] and topics[2]["mastery"] == "learning"
    assert state.set({"replay": True})[1]["guide"] == guide["id"] and store.all() == [guide]


def test_v2_guide_keeps_progress_and_adds_typed_resources(cfg: Any) -> None:
    store = CurriculumStore(Path(cfg.paths.data_dir) / "curricula")
    guide_id = Onboarding.from_config(cfg).get()["guide"]
    personal = {"origin": "user", "kind": "note", "title": "My notes", "source_id": "my-notes"}

    def restore_v2(doc):
        doc["guide_version"] = 2
        for topic in doc["topics"]:
            topic["resources"] = [dict(r, kind="article") for r in topic["resources"] if r["kind"] != "video"]
        doc["topics"][0].update(mastery="learning", starred=True)
        doc["topics"][0]["resources"].append(personal)

    store.update(guide_id, restore_v2)
    Onboarding.from_config(cfg)
    guide, = store.all()
    assert guide["id"] == guide_id and guide["guide_version"] == 3
    topics = guide["topics"]
    assert topics[0]["mastery"] == "learning" and topics[0]["starred"]
    assert topics[0]["resources"][-1] == personal
    assert [r["kind"] for r in topics[0]["resources"]] == ["paper", "paper", "video", "note"]
    assert [r["kind"] for r in topics[7]["resources"]] == ["paper", "guide", "video"]
    expected = {1: ["hJP5GqnTrNo"], 2: ["V8RxHtoLVTk"], 5: ["ukLnPbIffxE", "fBXnxlLR0PY"],
                6: ["5eW6Eagr9XA"], 8: ["VV0uti-b4VY"]}
    for step, topic in enumerate(topics, 1):
        assert [r["url"] for r in topic["resources"] if r["kind"] == "video"] == [
            f"https://www.youtube.com/watch?v={video_id}" for video_id in expected.get(step, [])
        ]
