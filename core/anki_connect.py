"""AnkiConnect v6: export saved review-card text, and read the notes of a deck."""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, TypedDict
from urllib.parse import urlsplit

STATE_DIR = Path("data/state")


@dataclass(frozen=True)
class AnkiConnectConfig:
    enabled: bool = False
    url: str = "http://127.0.0.1:8765"
    deck_prefix: str = "Anagno"
    model_name: str = "Basic"
    auto_sync: bool = False
    api_key: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool) or not isinstance(self.auto_sync, bool):
            raise ValueError("enabled and auto_sync must be booleans")
        for name in ("url", "deck_prefix", "model_name"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a nonempty string")
        parts = urlsplit(self.url)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or re.search(r"[\s\x00-\x1f\x7f]", self.url) or not self.url.isascii()):
            raise ValueError("url must be an HTTP or HTTPS URL")
        _ = parts.port  # Reject malformed or out-of-range ports.
        if self.api_key is not None and not isinstance(self.api_key, str):
            raise ValueError("api_key must be a string or null")

    @classmethod
    def load(cls, state_dir: str | Path = STATE_DIR) -> AnkiConnectConfig:
        try:
            return cls(**json.loads((Path(state_dir) / "ankiconnect.json").read_text(encoding="utf-8")))
        except (FileNotFoundError, ValueError, TypeError):
            return cls()

    def save(self, state_dir: str | Path = STATE_DIR) -> None:
        path = Path(state_dir) / "ankiconnect.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        try:
            with tmp:
                json.dump(asdict(self), tmp)
            Path(tmp.name).replace(path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def public(self) -> dict[str, Any]:
        values = asdict(self)
        values["api_key_set"] = bool(values.pop("api_key"))
        return values


class AnkiError(Exception):
    """AnkiConnect could not complete the request."""


class AnkiUnavailable(AnkiError):
    """AnkiConnect could not be reached."""


# Match code and existing MathJax before looking for dollar delimiters.
_PROTECTED = re.compile(r"(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)|\\\(.*?\\\)|\\\[.*?\\\]", re.S)
_DOLLARS = re.compile(
    r"(?<!\\)\$\$(?P<display>(?:\\.|[^$\\]|\$(?!\$))+?)\$\$"
    r"|(?<![\\$])\$(?![\s$])(?!\d[\d,.]*\s+[A-Za-z][^$\n]*\$[^\s$][^$\n]*\$)"
    r"(?P<inline>(?:\\[^\n]|[^$\\\n])+?)(?<!\s)\$(?![\d$])"
)


def _plain(text: str) -> str:
    return html.escape(text, quote=False).replace("\n", "<br>")


def _format_segment(text: str) -> str:
    parts = []
    end = 0
    for match in _DOLLARS.finditer(text):
        parts.append(_plain(text[end:match.start()]))
        display = match.group("display")
        if display is None:
            parts.append(r"\(" + html.escape(match["inline"], quote=False) + r"\)")
        else:
            parts.append(r"\[" + html.escape(display, quote=False) + r"\]")
        end = match.end()
    return "".join(parts) + _plain(text[end:])


def format_mathjax(text: str) -> str:
    parts = []
    end = 0
    for match in _PROTECTED.finditer(text):
        parts.append(_format_segment(text[end:match.start()]))
        token = match[0]
        parts.append(_plain(token) if match["ticks"] else html.escape(token, quote=False))
        end = match.end()
    return "".join(parts) + _format_segment(text[end:])


class SyncResult(TypedDict):
    added: int
    updated: int
    skipped: int
    errors: list[str]


class AnkiConnect:
    timeout: float = 2      # seconds without an answer

    def __init__(self, config: AnkiConnectConfig | None = None) -> None:
        self.config = config if config is not None else AnkiConnectConfig.load()

    def invoke(self, action: str, **params: Any) -> Any:
        payload = {"action": action, "version": 6, "params": params}
        if self.config.api_key:
            payload["key"] = self.config.api_key
        request = urllib.request.Request(self.config.url, data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                reply = json.load(response)
        except urllib.error.HTTPError as exc:
            raise AnkiError(f"AnkiConnect returned HTTP {exc.code}") from exc
        except (OSError, HTTPException) as exc:
            endpoint = urlsplit(self.config.url)
            host = endpoint.hostname
            if ":" in host:
                host = f"[{host}]"
            if endpoint.port is not None:
                host = f"{host}:{endpoint.port}"
            raise AnkiUnavailable(f"Anki unavailable ({host})") from exc
        except ValueError as exc:
            raise AnkiError("Invalid JSON from AnkiConnect") from exc
        if not isinstance(reply, dict) or "error" not in reply:
            raise AnkiError("Invalid AnkiConnect response")
        if reply["error"] is not None:
            raise AnkiError(str(reply["error"]))
        if "result" not in reply:
            raise AnkiError("Missing AnkiConnect result")
        return reply["result"]

    def get_version(self) -> int:
        version = self.invoke("version")
        if type(version) is not int:
            raise AnkiError("Invalid AnkiConnect version")
        return version

    def ping(self) -> bool:
        self.get_version()
        return True

    def list_decks(self) -> list[str]:
        decks = self.invoke("deckNames")
        if not isinstance(decks, list) or not all(isinstance(name, str) for name in decks):
            raise AnkiError("Invalid AnkiConnect deck list")
        return decks

    def ensure_deck(self, deck_name: str) -> None:
        self.invoke("createDeck", deck=deck_name)

    def pull_notes(self, deck: str) -> list[dict[str, Any]]:
        """The notes of a deck and its subdecks, as core/anki_import.py wants them."""
        name = re.sub(r'([\\"*_])', r"\\\1", deck)
        ids = self.invoke("findNotes", query=f'deck:"{name}" OR deck:"{name}::*"')
        if not isinstance(ids, list) or not all(type(n) is int for n in ids):
            raise AnkiError("Invalid findNotes result")
        out = []
        for start in range(0, len(ids), 100):
            infos = self.invoke("notesInfo", notes=ids[start:start + 100])
            if not isinstance(infos, list) or not all(isinstance(n, dict) for n in infos):
                raise AnkiError("Invalid notesInfo result")
            infos = [n for n in infos if n]     # {} = deleted meanwhile
            first = {n["noteId"]: n["cards"][0] for n in infos if n.get("cards")}
            decks = self.invoke("getDecks", cards=list(first.values())) if first else {}
            deck_of = {card: name for name, cards in decks.items() for card in cards}
            for n in infos:
                fields = sorted(n["fields"].values(), key=lambda f: f["order"])
                out.append({"guid": str(n.get("guid") or ""), "note_id": n["noteId"], "fields": [f["value"] for f in fields],
                            "tags": n.get("tags") or [], "deck": deck_of.get(first.get(n["noteId"]), deck)})
        return out

    def sync_cards(self, cards: Iterable[Mapping[str, Any]], deck_name: str | None = None) -> SyncResult:
        result: SyncResult = {"added": 0, "updated": 0, "skipped": 0, "errors": []}
        deck = deck_name or self.config.deck_prefix
        deck_ready = False
        for card in cards:
            card_id, question = card.get("id"), card.get("question")
            if not isinstance(card_id, str) or not card_id.strip() or not isinstance(question, str) or not question.strip():
                result["skipped"] += 1
                continue
            # Preserve native lowercase IDs. Hex-encode other IDs in a disjoint,
            # case-insensitive namespace so Anki search treats them literally.
            suffix = card_id if re.fullmatch(r"[a-z0-9-]+", card_id) else "~" + card_id.encode().hex()
            tag = "anagno-card:" + suffix
            try:
                if not deck_ready:
                    self.ensure_deck(deck)
                    deck_ready = True
                front = [question, card.get("context"), card.get("line")]
                fields = {"Front": "<br><br>".join(format_mathjax(s) for s in front if s),
                          "Back": format_mathjax(card.get("answer") or "")}
                notes = self.invoke("findNotes", query=f'tag:"{tag}"')
                if not isinstance(notes, list) or not all(type(n) is int for n in notes):
                    raise AnkiError("Invalid findNotes result")
                if notes:
                    self.invoke("updateNoteFields", note={"id": notes[0], "fields": fields})
                    result["updated"] += 1
                else:
                    self.invoke("addNote", note={"deckName": deck, "modelName": self.config.model_name,
                                                 "fields": fields, "tags": [tag], "options": {"allowDuplicate": True}})
                    result["added"] += 1
            except AnkiUnavailable as exc:
                result["errors"].append(str(exc))
                break
            except (AnkiError, TypeError) as exc:
                result["errors"].append(f"{card_id}: {exc}")
        return result
