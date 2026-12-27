"""Files handed in with a solution: PNG, JPG and PDF. The name the user gave is only ever shown; on the disk a file has a name of ours."""

from __future__ import annotations

import base64
import binascii
import re
import struct
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.competitive.store import new_id

KINDS = {   # extension -> (kind, content type, first bytes)
    "png": ("png", "image/png", b"\x89PNG\r\n\x1a\n"),
    "jpg": ("jpg", "image/jpeg", b"\xff\xd8\xff"),
    "jpeg": ("jpg", "image/jpeg", b"\xff\xd8\xff"),
    "pdf": ("pdf", "application/pdf", b"%PDF-"),
}
TYPES = {kind: mime for kind, mime, _ in KINDS.values()}
MAX_FILES = 8                 # of one person in one match
MAX_PIXELS = 60_000_000
SEND_RAW = 900_000            # a JPEG up to this size goes to the model as it is


class UploadError(ValueError):
    """Why a file is not taken, in words for the page."""


def clean_name(name: Any) -> str:
    """A file name as a label: no folders, no control characters."""
    text = re.split(r"[/\\]", name)[-1] if isinstance(name, str) else ""
    return "".join(c for c in text if c.isprintable()).strip(" .")[:120]


def png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 33 or data[12:16] != b"IHDR":
        raise UploadError("This PNG is damaged.")
    return struct.unpack(">II", data[16:24])


def check(name: Any, mime: Any, data: Any, *, max_bytes: int) -> tuple[str, str, bytes]:
    """(shown name, kind, the bytes). The extension, the type the browser gives and the first bytes must all say the same."""
    if not isinstance(name, str) or not name.strip() or "\0" in name or re.search(r"[/\\]", name) or name.strip().startswith("."):
        raise UploadError("This file name is not accepted.")
    shown = clean_name(name)
    known = KINDS.get(shown.rpartition(".")[2].lower()) if "." in shown else None
    if known is None:
        raise UploadError("Only PNG, JPG and PDF files can be handed in.")
    kind, want, head = known
    if mime not in (want, None, ""):
        raise UploadError("The type of this file does not match its name.")
    if not isinstance(data, str):
        raise UploadError("The file is empty.")
    if len(data) > max_bytes * 4 // 3 + 8:
        raise UploadError(f"This file is larger than {max_bytes // 1_000_000} MB.")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise UploadError("The file did not arrive whole.") from None
    if not raw:
        raise UploadError("The file is empty.")
    if len(raw) > max_bytes:
        raise UploadError(f"This file is larger than {max_bytes // 1_000_000} MB.")
    if not raw.startswith(head):
        raise UploadError(f"This is not a {kind.upper()} file.")
    if kind == "png":
        w, h = png_size(raw)
        if not 0 < w * h <= MAX_PIXELS:
            raise UploadError("This picture is too large.")
    return shown, kind, raw


def pdf_pages(path: Path) -> int:
    from core.curriculum.assets import draw

    return draw(path, 0, 100, path.with_suffix(".none"))


def add(folder: Path, name: Any, mime: Any, data: Any, *, max_bytes: int, max_pages: int, pages: Callable[[Path], int] = pdf_pages) -> dict[str, Any]:
    shown, kind, raw = check(name, mime, data, max_bytes=max_bytes)
    folder.mkdir(parents=True, exist_ok=True)
    fid = new_id()
    path = folder / f"{fid}.{kind}"
    path.write_bytes(raw)
    n = 1
    if kind == "pdf":
        try:
            n = pages(path)
        except Exception as exc:  # noqa: BLE001 - damaged, locked, or no answer in time
            path.unlink(missing_ok=True)
            raise UploadError(str(exc) or "This PDF cannot be opened.") from None
        if n > max_pages:
            path.unlink(missing_ok=True)
            raise UploadError(f"This PDF has {n} pages. At most {max_pages} can be handed in.")
    return {"id": fid, "name": shown, "kind": kind, "size": len(raw), "pages": n, "part": ""}


def path_of(folder: Path, up: dict[str, Any]) -> Path:
    return folder / f"{up['id']}.{up['kind']}"


def remove(folder: Path, up: dict[str, Any]) -> None:
    for path in folder.glob(f"{up['id']}*"):
        path.unlink(missing_ok=True)


def page_png(folder: Path, up: dict[str, Any], page: int, width: int = 1400) -> Path | None:
    """One page of a PDF as a picture, drawn once."""
    if up["kind"] != "pdf" or not 1 <= page <= up["pages"]:
        return None
    to = folder / f"{up['id']}-p{page}.png"
    if not to.is_file():
        from core.curriculum.assets import draw

        draw(path_of(folder, up), page, width, to)
    return to if to.is_file() else None


def jpeg_of(path: Path) -> str:
    """A picture for the model, as base64 JPEG. Raises when it cannot be read."""
    if path.suffix == ".png":
        from core.curriculum.assets import jpeg

        return jpeg(path)
    if path.stat().st_size <= SEND_RAW:
        return base64.b64encode(path.read_bytes()).decode()
    with tempfile.TemporaryDirectory(prefix="amadeus-hand-") as work:
        to = Path(work) / "page.jpg"
        subprocess.run(["/usr/bin/sips", "-Z", "1800", "-s", "format", "jpeg", "-s", "formatOptions", "80", str(path), "--out", str(to)],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)  # fmt: skip
        return base64.b64encode(to.read_bytes()).decode()


def read(folder: Path, up: dict[str, Any], *, picture: Callable[[Path], str] = jpeg_of) -> tuple[str, list[str], list[str]]:
    """(the text of a PDF, pictures of the pages, notes about pages nobody could read)."""
    path, text, images, notes = path_of(folder, up), "", [], []
    if up["kind"] != "pdf":
        try:
            return "", [picture(path)], []
        except Exception:  # noqa: BLE001
            return "", [], [f"{up['name']} could not be read."]
    texts: list[str] = []
    try:
        from core.curriculum.extract import pdf_parts

        texts = [p["text"] for p in pdf_parts(path.read_bytes())]
    except Exception:  # noqa: BLE001 - a scan has no text; its pictures are what counts
        pass
    for n in range(1, up["pages"] + 1):
        words = texts[n - 1].strip() if n <= len(texts) else ""
        text += f"\n[page {n}]\n{words}" if words else ""
        try:
            page = page_png(folder, up, n)
            if page is None:
                raise OSError("no page")
            images.append(picture(page))
        except Exception:  # noqa: BLE001
            if not words:
                notes.append(f"Page {n} of {up['name']} could not be read.")
    return text.strip(), images, notes
