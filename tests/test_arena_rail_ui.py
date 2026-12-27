"""ARENA-RAIL: the order of the rail, the two ways to the Study room slip, and the Competition overview on what the core really sends."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core.hub import Hub
from tests.test_competitive import ANN, BEN, TOPIC, friends, has_cjk, ok, service
from tests.test_competitive_ui import APP, CSS, DOM, JS, PAGE, UI, node
from tests.test_ui84fix3 import node_only

STUDY = (UI / "study.js").read_text(encoding="utf-8")
RAIL = PAGE[PAGE.index('<nav class="rail"'):PAGE.index("</nav>")]


def test_the_rail_in_its_order() -> None:
    top, bottom = RAIL.split('<div class="rail-g">')[1:]
    assert re.findall(r'data-page="(\w+)"', top) == ["home", "study", "points", "review", "curriculum", "competition"]
    assert re.findall(r'data-page="(\w+)"', bottom) == ["plugins", "settings"]
    assert re.search(r'id="railShot"[^>]* hidden>', top)
    for page, name in (("study", "Study room"), ("review", "Review"), ("competition", "Competition"), ("plugins", "Plugins")):
        button = re.search(rf'<button class="rc" type="button" data-page="{page}".*?</button>', RAIL)
        assert button and f'data-tip="{name}" aria-label="{name}"' in button[0]
        assert '<svg viewBox="0 0 24 24" aria-hidden="true">' in button[0] and "stroke" not in button[0]       # the stroke is the one of all icons


def test_one_slip_for_home_and_the_rail() -> None:
    assert STUDY.count("mk('h2', '', 'Study room')") == 1 and PAGE.count('id="study"') == 1
    assert APP.count("STU.show()") == 1                 # inside openStudy: whoever asks, the same slip
    assert "open: () => openStudy('home')" in APP and "stuBtn.addEventListener('click', () => openStudy('home'))" in APP
    assert "=== 'study') openStudy('study')" in APP and "railMark(from)" in APP
    assert "strict: false" in STUDY and "S.strict = false" in STUDY and "stop.hidden = a.strict" in STUDY


def test_the_match_pages_mark_competition() -> None:
    assert "name === 'compete' ? 'competition' : name" in APP and "openCompete({ hash: '#compete/overview' })" in APP
    assert "o.rail(view === 'replay' ? 'points' : 'competition')" in JS.read_text(encoding="utf-8")
    assert "arenaLine.addEventListener('click', () => openCompete({}))" in APP and "compete: openCompete" in APP         # Home and Curriculum, as before


def test_the_core_counts_the_matches_that_are_over(tmp_path: Path) -> None:
    s, _, _ = service(tmp_path)
    lobby = lambda who: ok(s.get_lobby({"player": who}))  # noqa: E731
    assert (lobby(ANN)["rating"], lobby(ANN)["played"]) == (1500, 0)
    mid = friends(s, ANN, BEN)
    assert lobby(ANN)["played"] == 0 and lobby(ANN)["live"] == mid
    for who in (ANN, BEN):
        ok(s.finish({"player": who, "match": mid}))
    assert [lobby(who)["played"] for who in (ANN, BEN, "c" * 16)] == [1, 1, 0]


@node_only
def test_the_words_of_the_rows() -> None:
    assert node("return [50, 150, 120].map(M.length)") == ["50 min", "2 h 30", "2 h"]
    assert node("return [true, false].map(today => M.arenaName({today, time: '20:00'}))") == ["Open arena at 20:00", "Open arena tomorrow at 20:00"]
    assert node("return [[0, false], [1, true], [1, false], [3, true]].map(([seats, held]) => M.seatsLine({seats, held}))") == [
        "No one has a seat yet.", "You have the only seat so far.", "1 person has a seat.", "3 people have a seat."]  # fmt: skip
    assert node("return [null, {rating: 1500, sample: true}, {rating: 1525}].map(M.recordLine)") == [
        "Nobody has offered an attempt on this topic yet.", "Sample record, rated 1,500.", "Someone rated 1,525."]  # fmt: skip


def overview(tmp_path: Path, code: str, players: dict[str, Any] | None = None) -> dict[str, Any]:
    """Runs `code` on the page against a real core. `players`: ratings that are there already."""
    s, _, _ = service(tmp_path)
    s.store.change("players", lambda d: d.update(players or {}))
    hub = Hub(0)
    s.register(hub)
    hub.start()
    js = DOM.replace("JSFILE", json.dumps(str(JS))).replace("store = {}", f"store = {{'anagno.compete.player': '{ANN}'}}") + r"""
      const by = c => root.all().filter(e => e.className.split(' ').includes(c)), v = k => root.querySelector(`[data-v="${k}"]`), last = () => hashes[hashes.length - 1];
      const topic = () => root.all().find(e => e.tag === 'select');
      (async () => { await page.open({ hash: '#compete/overview' }); """ + code + """ console.log(JSON.stringify(out)); process.exit(0); })().catch(e => { console.error(e); process.exit(1); });"""
    try:
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, env={**os.environ, "BASE": f"http://127.0.0.1:{hub.port}"})
    finally:
        hub.stop()
        s.close()
    assert r.returncode == 0, r.stderr[-1500:]
    return json.loads(r.stdout)


@node_only
def test_the_overview_shows_what_the_core_has(tmp_path: Path) -> None:
    got = overview(tmp_path, r"""
      out.hash = last(); out.rating = by('cp-num')[0].textContent; out.sum = by('cp-sum')[0].textContent; out.go = v('match').textContent; out.modes = by('cp-len')[0].textContent;
      out.rows = by('cp-rows').map(u => u.children.map(li => li.textContent)); out.examples = by('cp-ex').map(e => e.textContent); out.rank = by('cp-rank')[0].children.map(tr => tr.children.map(c => c.textContent));
      out.dead = by('cp-rows')[1].all().filter(e => e.tag === 'button').length;
      await v('seat').click(); out.seat = by('cp-rows')[0].children[0].textContent; await v('seat').click(); out.back = by('cp-rows')[0].children[0].textContent;
      await v('deep').click(); await rest(150); out.deep = [v('sprint'), v('deep')].map(b => b.attrs['aria-checked']); await v('match').click(); await rest(150);
      out.lobby = [last(), !!topic(), v('deep').attrs['aria-checked'], v('go') !== null];""")  # fmt: skip
    assert got["hash"] == "#compete/overview" and got["rating"] == "1,500" and got["sum"] == "1,500Rating0 matches played"
    assert got["go"] == "Start a match" and got["modes"] == "Sprint50 min·Deep2 h 30"
    arena, invite, record = got["rows"][0]
    assert arena == "Open arena at 20:00No one has a seat yet.Hold a seat" and invite == "Invite a classmateOne or two people.Copy link"
    assert re.fullmatch(r"Past record, \d+ \w+Sample record, rated 1,\d{3}\.Start against this record", record)       # a sample is called one
    assert got["examples"] == ["Example data"] * 2 and got["dead"] == 0             # nothing to press on a room that is not there
    assert got["rows"][1] == ["Sprint · Ito Integral and Ito's Lemma2 in the room — ends 14:40", "Deep · Linear Algebra3 in the room — starts 21:00"]
    assert got["rank"] == [["Rank", "Handle", "Rating", "Recent"], ["1", "quiet-fox", "1,702", "+12"], ["2", "paper-kite", "1,668", "−7"], ["3", "north-lamp", "1,615", "+3"],
                           ["4", "slow-river", "1,574", "+9"], ["5", "ink-stone", "1,521", "−4"], ["6", "late-owl", "1,456", "+6"]]  # fmt: skip
    assert got["seat"].endswith("You have the only seat so far.Release your seat") and got["back"].endswith("No one has a seat yet.Hold a seat")
    assert got["deep"] == ["false", "true"] and got["lobby"] == ["#compete", True, "true", True]


@node_only
def test_the_actions_go_on_in_the_lobby_and_the_numbers_are_real(tmp_path: Path) -> None:
    got = overview(tmp_path, r"""
      out.first = by('cp-num')[0].textContent; await v('copy').click(); await rest(150); out.invite = [last(), !!topic(), has('Nobody has opened it yet.'), by('cp-link')[0].value.includes('#compete/invite/')]; const link = by('cp-link')[0].value;
      await page.open({ hash: '#compete/overview' }); await v('copy').click(); await rest(150); out.same = by('cp-link')[0].value === link;
      await page.open({ hash: '#compete/overview' }); await v('record').click(); await rest(150); out.record = [last(), live, has('A sample record changes no rating')];
      await v('go').click(); await rest(150); out.live = live; await page.open({ hash: '#compete/overview' }); out.back = [v('match').textContent, live, page.running]; await v('match').click(); await rest(150); out.match = [last().startsWith('#compete/match/'), page.running];
      await button('Finish early').click(); await button('End it').click(); await rest(200); await page.open({ hash: '#compete/overview' }); out.after = [by('cp-sum')[0].textContent, v('match').textContent, live];""",
                   {ANN: {"rating": 2012.4}})  # fmt: skip
    assert got["first"] == "2,012" and got["invite"] == ["#compete", True, True, True] and got["same"] is True
    assert got["record"] == ["#compete", False, True] and got["live"] is True       # the clock starts only in the lobby
    assert got["back"] == ["Go back to your match", True, False] and got["match"] == [True, True]
    assert got["after"] == ["2,012Rating1 match played", "Start a match", False]


@node_only
def test_the_ways_from_home_and_curriculum_open_the_lobby(tmp_path: Path) -> None:
    got = overview(tmp_path, f"await page.open({{ topic: '{TOPIC}' }}); out.home = [last(), topic().children.find(e => e.selected).value]; await page.open({{}}); out.bare = last();")
    assert got == {"home": ["#compete", TOPIC], "bare": "#compete"}


@pytest.mark.parametrize("path", [JS, CSS, UI / "study.js", UI / "index.html", UI / "app.css", UI / "app.js", Path(__file__)], ids=lambda p: p.name)
def test_no_cjk(path: Path) -> None:
    assert not has_cjk(path.read_text(encoding="utf-8"))
