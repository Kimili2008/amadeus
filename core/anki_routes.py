"""Hub handlers for AnkiConnect sync, and for importing Anki notes into Review."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from threading import Lock, Thread
from typing import Any

from core.anki_connect import STATE_DIR, AnkiConnect, AnkiConnectConfig, AnkiError, AnkiUnavailable
from core.anki_import import MAX_FILE, TOO_LARGE, AnkiImportError, cards_of, exported, read_apkg

Reply = dict[str, Any] | tuple[int, dict[str, Any]]
CLOSED = "Anki is not open, or AnkiConnect is not installed."


class AnkiRoutes:
    def __init__(self, state_dir: str | Path = STATE_DIR,
                 client_factory: Callable[[AnkiConnectConfig], AnkiConnect] = AnkiConnect) -> None:
        self.state_dir = Path(state_dir)
        self.client_factory = client_factory
        self._config_lock = Lock()
        self._sync_lock = Lock()
        self._worker_lock = Lock()
        self._running = False
        self._pending = False

    def request_auto_sync(self) -> None:
        with self._worker_lock:
            self._pending = True
            if not self._running:
                Thread(target=self._auto_sync, name="anki-auto-sync", daemon=True).start()
                self._running = True

    def _auto_sync(self) -> None:
        while True:
            with self._worker_lock:
                if not self._pending:
                    self._running = False
                    return
                self._pending = False
            try:
                with self._sync_lock:
                    config = AnkiConnectConfig.load(self.state_dir)
                    if config.enabled and config.auto_sync:
                        self._sync(config, None)
            except Exception:  # Future saves can retry a failed export.
                continue

    def configuration(self) -> dict[str, Any]:
        return {"ok": True, "config": AnkiConnectConfig.load(self.state_dir).public()}

    def status(self) -> dict[str, Any]:
        config = AnkiConnectConfig.load(self.state_dir)
        client = self.client_factory(config)
        result = {"ok": True, "config": config.public(), "connected": False, "version": None, "decks": []}
        try:
            result["version"] = client.get_version()
            result["connected"] = True
            result["decks"] = client.list_decks()
        except AnkiError as exc:
            result.update(ok=False, error=str(exc))
        return result

    def configure(self, body: dict[str, Any]) -> Reply:
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "Expected a configuration object"}
        with self._config_lock:
            try:
                config = replace(AnkiConnectConfig.load(self.state_dir), **body)
                config.save(self.state_dir)
            except (ValueError, TypeError) as exc:
                return 400, {"ok": False, "error": str(exc)}
        return {"ok": True, "config": config.public()}

    def sync(self, body: dict[str, Any]) -> Reply:
        if not isinstance(body, dict) or body.keys() - {"ids"}:
            return 400, {"ok": False, "error": "Expected an object with optional ids"}
        ids = body.get("ids", [])
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return 400, {"ok": False, "error": "ids must be a list of strings"}
        with self._sync_lock:
            return self._sync(AnkiConnectConfig.load(self.state_dir), body.get("ids"))

    def _sync(self, config: AnkiConnectConfig, ids: list[str] | None) -> Reply:
        try:
            raw = (self.state_dir / "review_cards.json").read_text(encoding="utf-8")
            cards = json.loads(raw)
            if not isinstance(cards, list) or not all(isinstance(card, dict) for card in cards):
                raise ValueError("Expected a list of review cards")
        except FileNotFoundError:
            cards = []
        except (OSError, ValueError) as exc:
            return 500, {"ok": False, "error": f"Cannot read review cards: {exc}"}
        cards = [card for card in cards if card.get("source") != "anki"]      # they came from Anki
        if ids is not None:
            selected = set(ids)
            cards = [card for card in cards if isinstance(card.get("id"), str) and card["id"] in selected]
        result = self.client_factory(config).sync_cards(cards)
        if result["errors"]:
            return {"ok": False, "error": result["errors"][0], **result}
        return {"ok": True, **result}

    def register(self, hub: Any) -> AnkiRoutes:
        hub.on_get("api/anki/config", self.configuration)
        hub.on_get("api/anki/status", self.status)
        hub.on("api/anki/config", self.configure)
        hub.on("api/anki/sync", self.sync)
        return self


class AnkiImportRoutes:
    """GET  /api/anki/decks            {"ok", "connected", "decks"}
    POST /api/anki/import/apkg      {"data": base64}
    POST /api/anki/import/connect   {"deck"}   -> both {"ok", "added", "duplicates", "skipped", "decks"}, counted in cards"""

    def __init__(self, cards: Any, state_dir: str | Path = STATE_DIR,
                 client_factory: Callable[[AnkiConnectConfig], AnkiConnect] = AnkiConnect) -> None:
        """cards: core.review_cards.ReviewCards."""
        self.cards, self.state_dir, self.client_factory = cards, Path(state_dir), client_factory

    def _client(self) -> AnkiConnect:
        return self.client_factory(AnkiConnectConfig.load(self.state_dir))

    def decks(self) -> dict[str, Any]:
        try:
            return {"ok": True, "connected": True, "decks": sorted(self._client().list_decks())}
        except AnkiUnavailable:
            return {"ok": False, "connected": False, "decks": [], "error": CLOSED}
        except AnkiError as exc:
            return {"ok": False, "connected": True, "decks": [], "error": str(exc)}

    def apkg(self, body: dict[str, Any]) -> Reply:
        data = body.get("data")
        if not isinstance(data, str) or not data:
            return 400, {"ok": False, "error": "data must be the .apkg file in base64"}
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            return 400, {"ok": False, "error": "data must be the .apkg file in base64"}
        if len(raw) > MAX_FILE:
            return 400, {"ok": False, "error": TOO_LARGE}
        try:
            return self._add(read_apkg(raw))
        except AnkiImportError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def connect(self, body: dict[str, Any]) -> Reply:
        deck = body.get("deck")
        if not isinstance(deck, str) or not deck.strip():
            return 400, {"ok": False, "error": "deck must be the name of a deck"}
        client = self._client()
        try:
            if deck not in client.list_decks():
                return 404, {"ok": False, "error": "This deck is not in Anki."}
            client.timeout = 30     # a large deck takes Anki a while
            return {**self._add(client.pull_notes(deck)), "deck": deck}
        except AnkiUnavailable:
            return {"ok": False, "error": CLOSED}
        except AnkiError as exc:
            return {"ok": False, "error": str(exc)}
        except (KeyError, TypeError, AttributeError):
            return {"ok": False, "error": "Invalid AnkiConnect response"}

    def _add(self, notes: list[dict[str, Any]]) -> dict[str, Any]:
        cards, skipped, own = [], 0, 0
        for note in notes:
            if exported(note):
                own += 1
                continue
            made, without = cards_of(note)
            cards += made
            skipped += without
        added = self.cards.import_anki(cards)
        return {"ok": True, "added": added, "duplicates": len(cards) - added + own, "skipped": skipped, "decks": sorted({n["deck"] for n in notes if n["deck"]})}

    def register(self, hub: Any) -> AnkiImportRoutes:
        hub.allow_body("api/anki/import/apkg", MAX_FILE * 4 // 3 + 1024)
        hub.on_get("api/anki/decks", self.decks)
        hub.on("api/anki/import/apkg", self.apkg)
        hub.on("api/anki/import/connect", self.connect)
        return self
