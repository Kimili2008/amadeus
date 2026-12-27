"""ANKI IMPORT: the notes of an .apkg file or of an AnkiConnect deck as the text of review cards (core/review_cards.py).

A note, wherever it comes from, is {"guid", "note_id", "fields", "tags", "deck"}. `cards_of` turns it into cards:
    front and back    anki:<guid>          the first field is the question, the others are the answer
    cloze             anki:<guid>:c<n>     one card for each number, with [...] or [hint] in the question
AnkiConnect does not tell the guid; the ref is then anki:nid:<note id>, and ReviewCards.import_anki matches the two by the note id,
which an .apkg keeps. Pictures and sounds are left out. The file is untrusted: it is copied to a temporary folder and only read.
"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import tempfile
import zipfile
import zlib
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path
from typing import IO, Any

MAX_FILE = 100 * 1024 * 1024
MAX_COLLECTION = 512 * 1024 * 1024
EXPORTED = "anagno-card:"       # the tag of a note that "Sync to Anki" made
NOT_APKG = "This is not a readable .apkg file."
TOO_NEW = "This .apkg uses Anki's newest format. Export it again with 'Support older Anki versions' ticked."
TOO_LARGE = "This .apkg is too large."


class AnkiImportError(ValueError):
    """The file cannot be imported; the message is for the user."""


# --- the text of a field ----------------------------------------------------------------------------------------------------

BLOCKS = {"address", "article", "blockquote", "dd", "div", "dl", "dt", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "ol", "p", "pre", "section", "table", "tr", "ul"}
SOFT = "\v"        # a line break, unless a line starts here already
SILENT = {"style", "script", "rp"}
MARKUP = [(re.compile(r"\[sound:[^\]]*\]"), " "), (re.compile(r"\[\$\$\](.*?)\[/\$\$\]", re.S), r"\\[\1\\]"),
          (re.compile(r"\[\$\](.*?)\[/\$\]", re.S), r"\\(\1\\)"), (re.compile(r"\[latex\](.*?)\[/latex\]", re.S), r"\1")]  # fmt: skip


def _raised(tag: str, text: str) -> str:
    if tag == "rt":
        return f"({text})"
    if tag == "sup" and text.casefold() in ("st", "nd", "rd", "th"):
        return text
    return ("^" if tag == "sup" else "_") + (text if len(text) == 1 or text.isalnum() else f"({text})")


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.silent = self.pre = 0
        self.lists: list[int | None] = []       # the next number of an <ol>, None for a <ul>
        self.marks: list[tuple[str, int]] = []  # an open <sub>, <sup> or <rt>, and where its text starts

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in SILENT:
            self.silent += 1
        elif tag in ("sub", "sup", "rt"):
            self.marks.append((tag, len(self.out)))
        elif tag in ("td", "th"):
            self.out.append(" ")
        elif tag == "br":
            self.out.append("\n")
        elif tag in BLOCKS:
            self.out.append(SOFT)
            if tag in ("ul", "ol"):
                self.lists.append(1 if tag == "ol" else None)
            self.pre += tag == "pre"
        elif tag == "li":
            number = self.lists[-1] if self.lists else None
            self.out.append(SOFT + ("- " if number is None else f"{number}. "))
            if number is not None:
                self.lists[-1] = number + 1

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        if tag == "br" or tag in BLOCKS:
            self.out.append("\n" if tag == "br" else SOFT)

    def handle_endtag(self, tag: str) -> None:
        if tag in SILENT:
            self.silent = max(0, self.silent - 1)
        elif self.marks and self.marks[-1][0] == tag:
            _, start = self.marks.pop()
            text = "".join(self.out[start:]).strip()
            self.out[start:] = [_raised(tag, text)] if text else []
        elif tag in BLOCKS:
            self.out.append(SOFT)
            if tag in ("ul", "ol") and self.lists:
                self.lists.pop()
            if tag == "pre":
                self.pre = max(0, self.pre - 1)

    def handle_data(self, data: str) -> None:
        if not self.silent:     # inside <pre> the spaces count, so they are no-break spaces until the end
            self.out.append(data.replace(" ", "\u00a0").replace("\t", "\u00a0" * 4) if self.pre else re.sub(r"\s+", " ", data))


def clean(text: str) -> str:
    """The words of an Anki field: no tags, sounds or pictures; line breaks and LaTeX stay."""
    for pattern, new in MARKUP:
        text = pattern.sub(new, text)
    parser = _Text()
    parser.feed(text.replace("\0", ""))
    parser.close()
    out = re.sub(r" *([\n\v]) *", r"\1", re.sub(r" {2,}", " ", "".join(parser.out)))
    out = re.sub(r"(\n?)\v+", "\n", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip().replace("\u00a0", " ").rstrip()


# --- cloze deletions --------------------------------------------------------------------------------------------------------

CLOZE = re.compile(r"\{\{c(\d+(?:,\d+)*)::|\}\}")
DEEPEST = 8


class _Cloze:
    def __init__(self, numbers: str) -> None:
        self.numbers = {int(n) for n in numbers.split(",")}
        self.parts: list[str | _Cloze] = []
        self.hint = ""


def _parse(text: str) -> list[str | _Cloze]:
    root: list[str | _Cloze] = []
    open_: list[_Cloze] = []
    end = 0

    def put(part: str | _Cloze) -> None:
        (open_[-1].parts if open_ else root).append(part)

    for m in CLOZE.finditer(text):
        put(text[end:m.start()])
        end = m.end()
        if m[1] and len(open_) < DEEPEST:
            open_.append(_Cloze(m[1]))
        elif m[1] or not open_:
            put(m[0])
        else:
            done = open_.pop()
            if done.parts and isinstance(done.parts[-1], str):
                done.parts[-1], _, done.hint = done.parts[-1].partition("::")
            put(done)
    put(text[end:])
    while open_:                # never closed: it is ordinary text
        left = open_.pop()
        for part in ["{{c" + ",".join(map(str, sorted(left.numbers))) + "::", *left.parts]:
            put(part)
    return root


def _numbers(parts: list[str | _Cloze]) -> set[int]:
    return set().union(*(p.numbers | _numbers(p.parts) for p in parts if isinstance(p, _Cloze)))


def _render(parts: list[str | _Cloze], hidden: int | None) -> str:
    return "".join(p if isinstance(p, str) else f"[{p.hint.strip() or '...'}]" if hidden in p.numbers else _render(p.parts, hidden) for p in parts)


# --- from a note to cards -----------------------------------------------------------------------------------------------------


def _joined(texts: list[str]) -> str:
    return "\n\n".join(filter(None, texts))


def cards_of(note: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """The cards of a note, and how many were left out because a side has no text."""
    fields = [str(f) for f in note["fields"]]
    if any("::image-occlusion:" in f for f in fields):
        return [], 1
    parsed = [_parse(f) for f in fields]
    numbers = sorted(set().union(*map(_numbers, parsed)) - {0})
    sides: list[tuple[int, str, str]] = []
    if numbers:
        extra = [clean(f) for f, p in zip(fields, parsed, strict=True) if not _numbers(p)]
        for n in numbers:
            own = [p for p in parsed if n in _numbers(p)]
            sides.append((n, _joined([clean(_render(p, n)) for p in own]), _joined([*(clean(_render(p, None)) for p in own), *extra])))
    else:
        texts = [clean(f) for f in fields]
        sides.append((0, texts[0] if texts else "", _joined(texts[1:])))
    base = f"anki:{note['guid'] or 'nid:' + str(note['note_id'])}"
    deck = str(note.get("deck") or "")
    out = [{"source": "anki", "ref": f"{base}:c{n}" if n else base, "label": f"Anki, {deck.replace('::', ' / ')}" if deck else "Anki", "deck": deck,
            "tags": list(note.get("tags") or []), "link": {"guid": note["guid"], "note_id": note["note_id"], "cloze": n},
            "question": question, "answer": answer} for n, question, answer in sides if question and answer]  # fmt: skip
    return out, len(sides) - len(out)


def exported(note: dict[str, Any]) -> bool:
    """A note that came from Review in the first place."""
    return any(str(t).startswith(EXPORTED) for t in note.get("tags") or [])


# --- .apkg --------------------------------------------------------------------------------------------------------------------


def _copy(src: IO[bytes], to: Path) -> None:
    left = MAX_COLLECTION
    with to.open("wb") as out:
        while chunk := src.read(1024 * 1024):
            left -= len(chunk)
            if left < 0:
                raise AnkiImportError(TOO_LARGE)
            out.write(chunk)


def _unpack(data: bytes, to: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        # beside a .anki21b, collection.anki2 holds only a note that asks for a newer Anki
        name = next((n for n in ("collection.anki21", "collection.anki21b", "collection.anki2") if n in names), None)
        if name is None:
            raise AnkiImportError(NOT_APKG)
        with z.open(name) as src:
            if name != "collection.anki21b":
                _copy(src, to)
                return
            try:
                import zstandard
            except ImportError:
                raise AnkiImportError(TOO_NEW) from None
            try:
                _copy(zstandard.ZstdDecompressor().stream_reader(src), to)
            except zstandard.ZstdError as exc:
                raise AnkiImportError(NOT_APKG) from exc


def _deck_names(db: sqlite3.Connection) -> dict[int, str]:
    raw = db.execute("SELECT decks FROM col").fetchone()
    if raw and raw[0]:
        return {int(k): str(v["name"]) for k, v in json.loads(raw[0]).items()}
    return {int(k): str(v).replace("\x1f", "::") for k, v in db.execute("SELECT id, name FROM decks")}     # the newest format


def _notes(path: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.text_factory = lambda b: b.decode("utf-8", "replace")
        names = _deck_names(db)
        decks = {nid: odid or did for nid, did, odid in db.execute("SELECT nid, did, odid FROM cards ORDER BY ord DESC")}    # its first card counts
        return [{"guid": str(guid or ""), "note_id": int(nid), "fields": str(fields).split("\x1f"), "tags": str(tags or "").split(), "deck": names.get(decks.get(nid), "")}
                for nid, guid, tags, fields in db.execute("SELECT id, guid, tags, flds FROM notes ORDER BY id")]  # fmt: skip


def read_apkg(data: bytes) -> list[dict[str, Any]]:
    """The notes of an .apkg. Raises AnkiImportError."""
    with tempfile.TemporaryDirectory(prefix="anagno-apkg-") as tmp:
        path = Path(tmp) / "collection.db"
        try:
            _unpack(data, path)
            return _notes(path)
        except AnkiImportError:
            raise
        except (zipfile.BadZipFile, zlib.error, sqlite3.Error, EOFError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise AnkiImportError(NOT_APKG) from exc
