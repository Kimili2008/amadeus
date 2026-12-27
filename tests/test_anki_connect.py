"""Exercise the v6 wire protocol without contacting Anki."""

from __future__ import annotations

import io
import json
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.anki_connect import AnkiConnect, AnkiConnectConfig, AnkiUnavailable, format_mathjax
from core.anki_routes import AnkiRoutes


class FakeAnki:
    def __init__(self) -> None:
        self.decks: set[str] = set()
        self.notes: dict[int, dict[str, Any]] = {}
        self.requests: list[dict[str, Any]] = []
        self.offline = False

    def open(self, req: urllib.request.Request, timeout: int) -> io.BytesIO:
        assert req.get_method() == "POST" and timeout == 2
        assert req.data is not None
        payload = json.loads(req.data)
        assert payload["version"] == 6
        self.requests.append(payload)
        if self.offline:
            raise ConnectionRefusedError()
        params, error, result = payload["params"], None, None
        match payload["action"]:
            case "version":
                result = 6
            case "createDeck":
                self.decks.add(params["deck"])
                result = 123
            case "deckNames":
                result = sorted(self.decks)
            case "findNotes":
                result = [i for i, n in self.notes.items() if params["query"] == f'tag:"{n["tags"][0]}"']
            case "addNote":
                note = params["note"]
                if note["fields"]["Front"] == "bad":
                    error = "rejected note"
                else:
                    result = len(self.notes) + 1
                    self.notes[result] = note
            case "updateNoteFields":
                note = params["note"]
                self.notes[note["id"]]["fields"] = note["fields"]
            case other:
                pytest.fail(f"Unexpected action {other}")
        return io.BytesIO(json.dumps({"result": result, "error": error}).encode())


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> FakeAnki:
    fake = FakeAnki()
    monkeypatch.setattr(urllib.request, "urlopen", fake.open)
    return fake


def test_protocol(server: FakeAnki) -> None:
    client = AnkiConnect(AnkiConnectConfig(api_key="secret"))
    assert client.ping()
    assert server.requests == [{"action": "version", "params": {}, "key": "secret", "version": 6}]
    client.ensure_deck("A")
    client.ensure_deck("A")
    assert client.list_decks() == ["A"]
    server.offline = True
    with pytest.raises(AnkiUnavailable, match="unavailable"):
        client.ping()


@pytest.mark.parametrize(("source", "expected"), [
    ("Use $x+y$.", r"Use \(x+y\)."),
    ("$$x\n+ y$$", "\\[x\n+ y\\]"),
    (r"Pay \$5 for $x$", r"Pay \$5 for \(x\)"),
    ("`$x$` and $y$", r"`$x$` and \(y\)"),
    ("```py\n$x$\n```", "```py<br>$x$<br>```"),
    ("Costs $5 or $10.", "Costs $5 or $10."),
    ("$5 each (use $x$).", r"$5 each (use \(x\))."),
    ("$2 x$", r"\(2 x\)"),
    ("$5 and $x$ or $2x$", r"$5 and \(x\) or \(2x\)"),
    ("one $ unmatched", "one $ unmatched"),
    (r"\(a + $b$\) and \[c\]", r"\(a + $b$\) and \[c\]"),
    ("a<&b\nc", "a&lt;&amp;b<br>c"),
])
def test_math(source: str, expected: str) -> None:
    assert format_mathjax(source) == expected


def test_sync(server: FakeAnki) -> None:
    client = AnkiConnect(AnkiConnectConfig())
    card = {"id": "abc", "question": "$x$", "context": "<ctx>", "line": "line", "answer": "A"}
    result = client.sync_cards([{}, {"id": "x", "question": " "}, {"question": "Q"},
                                {"id": "fail", "question": "bad"}, card])
    assert result == {"added": 1, "updated": 0, "skipped": 3, "errors": ["fail: rejected note"]}
    assert server.notes[1] == {"fields": {"Front": r"\(x\)<br><br>&lt;ctx&gt;<br><br>line", "Back": "A"},
                               "deckName": "Anagno", "tags": ["anagno-card:abc"], "modelName": "Basic",
                               "options": {"allowDuplicate": True}}
    card["answer"] = "B"
    assert client.sync_cards([card]) == {"added": 0, "updated": 1, "skipped": 0, "errors": []}
    assert len(server.notes) == 1 and server.notes[1]["fields"]["Back"] == "B"
    assert client.sync_cards([dict(card, id='a b"*')], "Other")["added"] == 1
    assert server.notes[2]["deckName"] == "Other"
    assert " " not in server.notes[2]["tags"][0]
    assert all("key" not in req for req in server.requests)


def test_config(tmp_path: Path) -> None:
    defaults = AnkiConnectConfig()
    assert AnkiConnectConfig.load(tmp_path) == defaults
    config = AnkiConnectConfig(enabled=True, auto_sync=True, url="https://localhost:9876",
                               deck_prefix="Study", model_name="Custom", api_key="secret")
    config.save(tmp_path)
    assert AnkiConnectConfig.load(tmp_path) == config
    for bad in ("{", "[]", '{"url":"file:///here"}', '{"enabled":"no"}'):
        (tmp_path / "ankiconnect.json").write_text(bad)
        assert AnkiConnectConfig.load(tmp_path) == defaults


def test_routes(tmp_path: Path, server: FakeAnki) -> None:
    gets: dict[str, Any] = {}
    posts: dict[str, Any] = {}
    AnkiRoutes(tmp_path).register(SimpleNamespace(on_get=gets.__setitem__, on=posts.__setitem__))
    status, configure, sync = gets["api/anki/status"], posts["api/anki/config"], posts["api/anki/sync"]
    config = configure({"api_key": "secret", "enabled": True})["config"]
    assert config["api_key_set"] and "api_key" not in config
    config = configure({"deck_prefix": "Q"})["config"]
    assert config["enabled"] and config["api_key_set"]
    assert configure({"url": "file:///bad"})[0] == 400
    assert configure({"enabled": 1})[0] == 400
    assert status() == {"ok": True, "connected": True, "version": 6, "decks": [], "config": config}
    assert sync({})["added"] == 0
    path = tmp_path / "review_cards.json"
    raw = json.dumps([{"id": x, "question": x} for x in ("a", "b")])
    path.write_text(raw)
    assert sync({"ids": "a"})[0] == 400
    assert sync({"ids": []})["added"] == 0
    assert sync({"ids": ["b"]})["added"] == 1
    assert server.notes[1]["tags"] == ["anagno-card:b"]
    assert sync({}) == {"ok": True, "added": 1, "updated": 1, "skipped": 0, "errors": []}
    assert status()["decks"] == ["Q"]
    server.offline = True
    assert status()["connected"] is False
    result = sync({})
    assert result["ok"] is False and "unavailable" in result["error"]
    assert path.read_text() == raw


def test_real_hub_wiring(config, clock, server):
    from core.cli import wire_review_cards
    from core.hub import Hub

    hub = Hub(port=0)
    review = wire_review_cards(config, clock, hub, None, None)
    review.store._save([{"id": "first", "question": "Q"}])
    code, saved = hub._post("api/anki/config", {"enabled": True, "deck_prefix": "Review"})
    assert code == 200 and saved["ok"]
    assert hub._get("api/anki/config") == (200, saved)
    code, status = hub._get("api/anki/status")
    assert code == 200 and status["connected"] and status["config"] == saved["config"]
    code, synced = hub._post("api/anki/sync", {})
    assert code == 200 and synced["added"] == 1
    assert server.notes[1]["deckName"] == "Review"


def test_saves_continue_and_coalesce_during_auto_sync(config, clock, monkeypatch):
    from threading import Event, current_thread

    from core.cli import wire_review_cards
    from core.hub import Hub

    hub = Hub(port=0)
    review = wire_review_cards(config, clock, hub, None, None)
    entered, release, finished = Event(), Event(), Event()
    snapshots = []

    def slow_sync(client, cards):
        snapshots.append(([c["id"] for c in cards], current_thread().daemon))
        if len(snapshots) == 1:
            entered.set()
            if not release.wait(3):
                snapshots.append("save blocked")
        else:
            finished.set()
        return {"added": 0, "updated": 0, "skipped": 0, "errors": []}

    monkeypatch.setattr(AnkiConnect, "sync_cards", slow_sync)
    hub._post("api/anki/config", {"enabled": True, "auto_sync": True})
    review.store._save([{"id": "a"}])
    try:
        assert entered.wait(2)
        for value in ("b", "c", "d"):
            review.store._save([{"id": value}])
    finally:
        release.set()
    assert finished.wait(2)
    assert snapshots == [(["a"], True), (["d"], True)]
