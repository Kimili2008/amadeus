"""A solution handed in for marking: the pages of a board (typed lines and a picture of the handwriting), or one file (PDF, PNG, JPG; a
photo is a JPG). `read` turns the body of POST /api/curriculum-task/submit into the words and the pictures of one graded turn. The file is
checked the way a match checks its uploads (core/competitive/uploads.py) and is not kept."""

from __future__ import annotations

import base64
import binascii
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.competitive import uploads
from core.competitive.uploads import UploadError

MAX_FILE = 15_000_000
MAX_PICTURE = 6_000_000        # base64, of one page of the board
MAX_PICTURES = 10              # of one submission: board pages with handwriting, or pages of a PDF
MAX_BOARD_PAGES = 60
MAX_LINES, MAX_LINE, MAX_WORDS = 400, 1000, 12_000
MAX_BODY = 40_000_000


def _picture(data: Any) -> str:
    if not isinstance(data, str) or len(data) > MAX_PICTURE:
        raise UploadError("A page of the board could not be read.")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raw = b""
    if not raw.startswith(b"\xff\xd8\xff"):
        raise UploadError("A page of the board could not be read.")
    return data


def _board(pages: Any) -> tuple[str, list[str]]:
    if not isinstance(pages, list) or len(pages) > MAX_BOARD_PAGES or not all(isinstance(p, dict) for p in pages):
        raise UploadError("The board could not be read.")
    parts, pictures = [], []
    for n, p in enumerate(pages, 1):
        lines = p.get("lines") if isinstance(p.get("lines"), list) else []
        typed = [x.strip()[:MAX_LINE] for x in lines if isinstance(x, str) and x.strip()][:MAX_LINES]
        said = []
        if p.get("picture"):
            pictures.append(_picture(p["picture"]))
            said.append(f"(handwriting: picture {len(pictures)})")
        if typed or said:
            parts.append("\n".join([*([f"Page {n}"] if len(pages) > 1 else []), *typed, *said]))
    if not parts:
        raise UploadError("There is nothing on the board yet.")
    return "\n\n".join(parts), pictures


def _file(up: Any, pages: Callable[[Path], int], picture: Callable[[Path], str]) -> tuple[str, list[str]]:
    if not isinstance(up, dict):
        raise UploadError("The file is empty.")
    with tempfile.TemporaryDirectory(prefix="amadeus-submit-") as work:
        folder = Path(work)
        got = uploads.add(folder, up.get("name"), up.get("type"), up.get("data"), max_bytes=MAX_FILE, max_pages=MAX_PICTURES, pages=pages)
        text, pictures, notes = uploads.read(folder, got, picture=picture)
    if not text and not pictures:
        raise UploadError(" ".join(notes) or "This file could not be read.")
    n = len(pictures)
    where = "" if not n else "(picture 1)" if n == 1 else f"(pictures 1 to {n})"
    return "\n".join(x for x in (f"File: {got['name']} {where}".strip(), text, *notes) if x), pictures


def read(body: dict[str, Any], *, pages: Callable[[Path], int] = uploads.pdf_pages, picture: Callable[[Path], str] = uploads.jpeg_of) -> tuple[str, list[str]]:
    """(the words of the solution, its pictures as base64 JPEG). UploadError, in words for the page, when there is nothing to mark."""
    words, pictures = _file(body["file"], pages, picture) if body.get("file") is not None else _board(body.get("pages"))
    if len(pictures) > MAX_PICTURES:
        raise UploadError(f"At most {MAX_PICTURES} pages with handwriting can be marked at once.")
    if len(words) > MAX_WORDS:
        words = words[:MAX_WORDS] + "\n(the rest was cut off)"
    return words, pictures
