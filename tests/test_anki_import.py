"""ANKI IMPORT: the text of notes, .apkg files, a deck over AnkiConnect, one card for each note, and what the rest of Review does with them."""

from __future__ import annotations

import base64
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
import zipfile
from types import SimpleNamespace

import pytest

from core.anki_connect import AnkiConnect, AnkiUnavailable
from core.anki_import import NOT_APKG, TOO_NEW, AnkiImportError, cards_of, clean, read_apkg
from core.anki_routes import CLOSED, AnkiImportRoutes, AnkiRoutes
from core.config import REPO_ROOT
from core.curriculum.store import CurriculumStore
from core.review_cards import ReviewCards
from core.stuck_points import StuckPointStore
from core.topic_links import TopicLinks, of_card, source_topic

BASIC = (1700000000001, "guid-a", ["What is <b>delta</b>?", "dV/dS&nbsp;&amp; more[sound:a.mp3]<img src='x.png'>"], "greeks options", 10)
CLOZE = (1700000000002, "guid-b", ["{{c1::Ito}} wrote {{c2::the lemma::what}}", "In 1944"], "", 11)
BLANK = (1700000000003, "guid-c", ["<img src='only.png'>", "x"], "", 10)
OWN = (1700000000004, "guid-d", ["Mine", "Yes"], "anagno-card:abc", 10)
DECKS = {10: "Finance", 11: "Finance::Ito"}


def collection(path, notes, schema=11):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE col (id INTEGER, decks TEXT)")
    db.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, guid TEXT, tags TEXT, flds TEXT)")
    db.execute("CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, odid INTEGER, ord INTEGER)")
    db.execute("INSERT INTO col VALUES (1, ?)", (json.dumps({k: {"name": v} for k, v in DECKS.items()}) if schema == 11 else "",))
    if schema != 11:
        db.execute("CREATE TABLE decks (id INTEGER PRIMARY KEY, name TEXT)")
        db.executemany("INSERT INTO decks VALUES (?, ?)", [(k, v.replace("::", "\x1f")) for k, v in DECKS.items()])
    for nid, guid, fields, tags, did in notes:
        db.execute("INSERT INTO notes VALUES (?, ?, ?, ?)", (nid, guid, f" {tags} ", "\x1f".join(fields)))
        db.execute("INSERT INTO cards (nid, did, odid, ord) VALUES (?, ?, 0, 0)", (nid, did))
        db.execute("INSERT INTO cards (nid, did, odid, ord) VALUES (?, 99, 0, 1)", (nid,))      # its first card says the deck
    db.commit()
    db.close()
    return path.read_bytes()


def package(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


@pytest.fixture
def apkg(tmp_path):
    made = iter(range(99))

    def make(*notes, name="collection.anki2", schema=11):
        return package({name: collection(tmp_path / f"c{next(made)}.db", notes or (BASIC, CLOZE), schema), "media": "{}"})

    return make


class FakeConnect:
    """What the import uses of AnkiConnect."""

    def __init__(self, *notes):
        self.notes, self.calls, self.offline = {n[0]: n for n in notes}, [], False

    def invoke(self, action, **params):
        self.calls.append((action, params))
        if self.offline:
            raise AnkiUnavailable("no")
        match action:
            case "deckNames":
                return ["Finance::Ito", "Finance"]
            case "findNotes":
                return list(self.notes)
            case "notesInfo":
                return [{"noteId": n, "modelName": "Any", "tags": self.notes[n][3].split(), "cards": [n * 10],
                         "fields": {f"F{i}": {"value": v, "order": i} for i, v in reversed(list(enumerate(self.notes[n][2])))}} for n in params["notes"]]  # fmt: skip
            case "getDecks":
                out = {}
                for card in params["cards"]:
                    out.setdefault(DECKS[self.notes[card // 10][4]], []).append(card)
                return out
        raise AssertionError(action)


@pytest.fixture
def world(tmp_path, clock):
    w = SimpleNamespace(path=tmp_path, clock=clock, events=[], anki=FakeConnect(BASIC, CLOZE))

    def client(config):
        c = AnkiConnect(config)
        c.invoke = w.anki.invoke
        return c

    w.cards = ReviewCards(tmp_path, StuckPointStore(tmp_path / "stuck_points.json"), clock, publish=lambda n, d: w.events.append(d["what"]))
    w.routes = AnkiImportRoutes(w.cards, tmp_path, client)
    w.file = lambda data: w.routes.apkg({"data": base64.b64encode(data).decode()})
    w.refs = lambda: sorted(c["ref"] for c in w.cards.store.list())
    return w


def note(*fields, **more):
    return {"guid": "g", "note_id": 1, "fields": list(fields), "tags": [], "deck": "D", **more}


# --- text ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("html", "text"), [
    ("<style>.x{}</style><div>One</div><div>Two&nbsp;&lt;3</div>", "One\nTwo <3"),
    ("<div>One<br></div><div><br></div><div>Two</div>Three", "One\n\nTwo\nThree"),
    ("a[sound:x y.mp3]<br><br/><br><img src=x>b", "a\n\nb"),
    ("<ul><li>x</li><li>y</li></ul><ol><li>p</li><li>q</li></ol>", "- x\n- y\n1. p\n2. q"),
    (r"\(a &lt; b\) and \[x^2\]", r"\(a < b\) and \[x^2\]"),
    ("[$]x[/$] [$$]y[/$$] [latex]$z$[/latex]", r"\(x\) \[y\] $z$"),
    ("10<sup>-3</sup> x<sub>1</sub> 1<sup>st</sup>", "10^(-3) x_1 1st"),
    ("<pre>if x:\n    y</pre>", "if x:\n    y"),
    ("<ruby>\u0061<rt>b</rt></ruby>", "a(b)"),
    ("5 < 6 & 7", "5 < 6 & 7"),
    ("<script>bad()</script>  ", ""),
])  # fmt: skip
def test_clean(html, text):
    assert clean(html) == text


def test_front_and_back():
    (card,), skipped = cards_of(note("Q", "A", "", "More", deck="A::B", tags=["t"]))
    assert (card["ref"], card["question"], card["answer"], card["label"], card["tags"], skipped) == ("anki:g", "Q", "A\n\nMore", "Anki, A / B", ["t"], 0)
    assert cards_of(note("", "A")) == ([], 1) == cards_of(note("Q", "<img src=x>"))


def test_cloze_gives_one_card_for_each_number():
    cards, skipped = cards_of(note("{{c1::Ito}} wrote {{c2::the <b>lemma</b>::what}}, {{c1::he}} did", "In 1944"))
    assert [(c["ref"], c["question"]) for c in cards] == [("anki:g:c1", "[...] wrote the lemma, [...] did"), ("anki:g:c2", "Ito wrote [what], he did")]
    assert {c["answer"] for c in cards} == {"Ito wrote the lemma, he did\n\nIn 1944"} and skipped == 0


def test_cloze_nested_in_math_and_broken():
    cards, _ = cards_of(note(r"{{c1::a {{c2::b}} c}} \({{c3::x}}\)"))
    assert [c["question"] for c in cards] == [r"[...] \(x\)", r"a [...] c \(x\)", r"a b c \([...]\)"]
    assert cards_of(note("{{c1::never closed", "A"))[0][0]["question"] == "{{c1::never closed"
    assert cards_of(note("{{c1::image-occlusion:rect:left=.1}}", "<img>")) == ([], 1)
    assert cards_of(note("{{c1::" * 5000, "A"))[0]


# --- .apkg ----------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["collection.anki2", "collection.anki21"])
def test_an_apkg_becomes_cards(world, apkg, name):
    out = world.file(apkg(BASIC, CLOZE, BLANK, OWN, name=name))
    assert out == {"ok": True, "added": 3, "duplicates": 1, "skipped": 1, "decks": ["Finance", "Finance::Ito"]}
    card = world.cards.cards({"source": "anki"})["card"]
    assert (card["question"], card["answer"], card["deck"], card["tags"]) == ("What is delta?", "dV/dS & more", "Finance", ["greeks", "options"])
    assert world.refs() == ["anki:guid-a", "anki:guid-b:c1", "anki:guid-b:c2"] and world.events == ["added"]


def test_anki21_comes_before_the_old_file_beside_it(world, apkg, tmp_path):
    new, old = collection(tmp_path / "n.db", [BASIC]), collection(tmp_path / "o.db", [CLOZE])
    assert world.file(package({"collection.anki2": old, "collection.anki21": new}))["added"] == 1 and world.refs() == ["anki:guid-a"]


def test_the_newest_format_says_what_to_do(world, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "zstandard", None)
    data = package({"collection.anki2": collection(tmp_path / "o.db", [BASIC]), "collection.anki21b": b"zstd"})
    assert world.file(data) == (400, {"ok": False, "error": TOO_NEW}) and world.refs() == []


def test_the_newest_format_with_zstandard(world, tmp_path, monkeypatch):
    """The decompressor is a stand-in; the tables are those of the newest format."""
    fake = SimpleNamespace(ZstdError=OSError, ZstdDecompressor=lambda: SimpleNamespace(stream_reader=lambda src: src))
    monkeypatch.setitem(sys.modules, "zstandard", fake)
    out = world.file(package({"collection.anki21b": collection(tmp_path / "n.db", [CLOZE], schema=18)}))
    assert out["added"] == 2 and out["decks"] == ["Finance::Ito"]


def test_importing_again_adds_nothing(world, apkg):
    assert world.file(apkg())["added"] == 3
    before = (world.path / "review_cards.json").read_bytes()
    assert world.file(apkg()) == {"ok": True, "added": 0, "duplicates": 3, "skipped": 0, "decks": ["Finance", "Finance::Ito"]}
    edited = (BASIC[0], BASIC[1], ["Other words", "B"], "", 11)
    assert world.file(apkg(edited))["duplicates"] == 1 and (world.path / "review_cards.json").read_bytes() == before
    assert world.events == ["added"]


def test_bad_files_are_refused(world, apkg):
    whole = apkg()
    bad = [b"not a zip", package({"x": b""}), package({"collection.anki2": b"not a database" * 99}), whole[: len(whole) // 2],
           package({"collection.anki2": b""})]  # fmt: skip
    for data in bad:
        assert world.file(data) == (400, {"ok": False, "error": NOT_APKG})
    for body in ({}, {"data": 5}, {"data": "?!"}, {"data": "\u00e9"}):
        assert world.routes.apkg(body)[0] == 400
    with pytest.raises(AnkiImportError):
        read_apkg(b"")


def test_a_collection_that_unpacks_too_large(world, apkg, monkeypatch):
    monkeypatch.setattr("core.anki_import.MAX_COLLECTION", 100)
    code, out = world.file(apkg())
    assert code == 400 and "too large" in out["error"]


# --- AnkiConnect ------------------------------------------------------------------------------------------------------------------


def test_a_deck_over_ankiconnect(world):
    assert world.routes.decks() == {"ok": True, "connected": True, "decks": ["Finance", "Finance::Ito"]}
    out = world.routes.connect({"deck": "Finance"})
    assert out == {"ok": True, "added": 3, "duplicates": 0, "skipped": 0, "deck": "Finance", "decks": ["Finance", "Finance::Ito"]}
    assert ("findNotes", {"query": 'deck:"Finance" OR deck:"Finance::*"'}) in world.anki.calls
    card = world.cards.cards({"source": "anki"})["card"]
    assert (card["question"], card["answer"], card["deck"]) == ("What is delta?", "dV/dS & more", "Finance")
    assert world.routes.connect({"deck": "Finance"})["duplicates"] == 3


def test_a_deck_name_is_taken_literally(world):
    AnkiConnect.pull_notes(SimpleNamespace(invoke=world.anki.invoke), 'a"b*_\\')
    assert world.anki.calls[0][1]["query"] == r'deck:"a\"b\*\_\\" OR deck:"a\"b\*\_\\::*"'


@pytest.mark.parametrize("file_first", [True, False])
def test_the_same_note_from_both_is_one_card(world, apkg, file_first):
    ways = [lambda: world.file(apkg()), lambda: world.routes.connect({"deck": "Finance"})]
    first, second = ways if file_first else reversed(ways)
    assert first()["added"] == 3
    out = second()
    assert (out["added"], out["duplicates"]) == (0, 3) and len(world.refs()) == 3


def test_two_notes_with_one_id_and_other_guids_are_two(world, apkg):
    world.file(apkg(BASIC))
    assert world.file(apkg((BASIC[0], "other", ["Q", "A"], "", 10)))["added"] == 1


def test_anki_is_closed(world):
    world.anki.offline = True
    assert world.routes.decks() == {"ok": False, "connected": False, "decks": [], "error": CLOSED}
    assert world.routes.connect({"deck": "Finance"}) == {"ok": False, "error": CLOSED}
    world.anki.offline = False
    assert world.routes.connect({"deck": "Nope"})[0] == 404 and world.routes.connect({})[0] == 400


# --- in Review ----------------------------------------------------------------------------------------------------------------------


def test_an_imported_card_is_reviewed_like_the_others(world, apkg):
    world.file(apkg())
    out = world.cards.cards()
    assert out["counts"]["anki"] == 3 == out["counts"]["all"] == len(world.cards.all_cards()["cards"])
    code, rated = world.cards.rate({"id": out["card"]["id"], "rating": 3, "reps": 0})
    assert code == 200 and rated["state"] == "review" and world.cards.cards({"source": "anki"})["counts"]["anki"] == 2
    assert world.file(apkg())["added"] == 0      # a second import leaves the rating alone
    assert [c["reps"] for c in world.cards.store.list()].count(1) == 1


def test_imported_cards_never_go_back_to_anki(world, apkg):
    world.file(apkg())
    world.cards.store.change(lambda items: (items.append({"id": "own", "source": "problem", "question": "Q"}), True))
    sent = []

    def client(_config):
        return SimpleNamespace(sync_cards=lambda cards: sent.append([c["id"] for c in cards]) or {"added": 0, "updated": 0, "skipped": 0, "errors": []})

    routes = AnkiRoutes(world.path, client)
    imported = [c["id"] for c in world.cards.store.list() if c.get("source") == "anki"]
    routes.sync({})
    routes.sync({"ids": imported})
    routes.configure({"enabled": True, "auto_sync": True})
    routes._pending = True
    routes._auto_sync()
    assert sent == [["own"], [], ["own"]]


def test_topics_of_imported_cards(world, apkg):
    world.file(apkg(BASIC))
    card = world.cards.store.list()[0]
    record = of_card(card)
    assert record["ref"] == "anki:guid-a" and record["topic"] is None is source_topic(card)
    for words in ("What is delta?", "Anki, Finance", "greeks, options", "dV/dS"):
        assert words in record["text"]
    curricula = CurriculumStore(world.path / "curricula")
    curricula.add({"id": "maths", "subject": "Maths", "updated_at": "2026-01-01", "categories": [],
                   "topics": [{"id": "greeks", "title": "Greeks", "summary": "", "prereqs": [], "problems": [], "practice_prompts": []}]})  # fmt: skip
    links = world.cards.links = TopicLinks(world.path / "topic_links.json", curricula, lambda: [of_card(c) for c in world.cards.store.list()])
    assert [r["ref"] for r in links.pending()] == ["anki:guid-a"]
    code, out = world.cards.set_topic({"ref": "anki:guid-a", "topic": {"curriculum_id": "maths", "topic_id": "greeks"}})
    assert code == 200 and out["topic"]["title"] == "Greeks" and links.pending() == []
    assert world.cards.all_cards()["cards"][0]["topic"]["title"] == "Greeks"
    assert world.cards.topics({"curriculum_id": "maths"})["topics"]["greeks"]["cards"] == 1
    links._wake.clear()
    world.file(apkg())
    assert links._wake.is_set()


def test_over_http(config, clock, apkg):
    from core.cli import wire_review_cards
    from core.hub import MAX_BODY, Hub

    hub = Hub(port=0)
    review = wire_review_cards(config, clock, hub, None, None)
    hub.start()
    try:
        data = base64.b64encode(apkg((1, "big", ["Q", "".join(chr(33 + i * i % 90) for i in range(3 * MAX_BODY))], "", 10), name="collection.anki21")).decode()
        body = json.dumps({"data": data + ""}).encode() + b" " * MAX_BODY
        request = urllib.request.Request(f"http://127.0.0.1:{hub.port}/api/anki/import/apkg", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as reply:
            assert json.load(reply)["added"] == 1
    finally:
        hub.stop()
    assert review.cards()["counts"]["anki"] == 1


# --- the page -------------------------------------------------------------------------------------------------------------------------


def test_the_page():
    js = (REPO_ROOT / "ui/review.js").read_text(encoding="utf-8")
    for words in ("'Import Anki'", "'.apkg'", "'/api/anki/decks'", "'/api/anki/import/apkg'", "'/api/anki/import/connect'"):
        assert words in js
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not installed")
    code = """const R=require('./ui/review.js');console.log(JSON.stringify([R.importLine({added:12,duplicates:3,skipped:0}),R.importLine({added:0,duplicates:0,skipped:2})]))"""
    out = subprocess.run([exe, "-e", code], cwd=REPO_ROOT, capture_output=True, text=True, check=True, timeout=30).stdout
    assert json.loads(out) == ["Imported 12, 3 already there", "Imported 0, 2 without text"]


def test_no_cjk_in_what_was_written():
    cjk = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in ((0x3000, 0x30FF), (0x3400, 0x9FFF), (0xAC00, 0xD7AF), (0xF900, 0xFAFF), (0xFF00, 0xFFEF))) + "]")
    for name in ("core/anki_import.py", "core/anki_connect.py", "core/anki_routes.py", "core/topic_links.py", "core/review_cards.py", "core/cli.py",
                 "ui/review.js", "ui/app.css", "tests/test_anki_import.py", "tests/test_review_cards.py"):  # fmt: skip
        assert not cjk.search((REPO_ROOT / name).read_text(encoding="utf-8")), name
