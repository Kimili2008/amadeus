"""Two folders of the user's own data beside the curricula, never in git: PDFs kept for the preview, and cropped images.

    <curricula>/.pdf-cache/<curriculum id>/<key>.pdf             a public PDF; key = the start of the sha256 of its address
                                          /<key>.json            {"pages", "url"}
                                          /<key>.text            its text by page (extract.py)
                                          /<key>.lines           its lines with their boxes (extract.pdf_lines)
                                          /<key>.p<page>.<w>.png a page as an image, <w> pixels wide
                                          /<key>.c<page>.<x>.<y>.<w>.<h>.png  a piece of one (regions.py), in 1/10000 of the page
    <curricula>/.assets/<curriculum id>/<asset id>.png           a crop of a problem or of an answer

Folders 0700, files 0600. A path is built only from a checked curriculum id, a key or id of 32 hex digits, and whole numbers. A PDF
of the user (sources.py) has its source id as the key; the file itself stays where it is. macOS draws the pages (PDFKit).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import struct
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from core.curriculum import extract
from core.curriculum.extract import Part, SourceError, Unreadable
from core.curriculum.sources import SID, SourceFiles

WIDTHS = (1700, 3200)            # pixels: a page at its normal size on a Retina screen, and enlarged
MAX_IMAGE = 8 * 1024 * 1024
MAX_SIDE = 8000
CROP_BODY = MAX_IMAGE * 4 // 3 + 64 * 1024
ASSET = re.compile(r"[0-9a-f]{32}\.png")
DRAW_TIMEOUT_S = 30.0
JPEG_SIDE = 1600                 # pixels of the longer side of a picture for a model

_DRAW = """
ObjC.import('PDFKit'); ObjC.import('AppKit');
function run(argv) {
  const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
  if (doc.isNil()) return '{"error":"broken"}';
  if (doc.isLocked) return '{"error":"locked"}';
  const pages = Number(doc.pageCount), n = Number(argv[1]), width = Number(argv[2]);
  if (n >= 1 && n <= pages) {
    const page = doc.pageAtIndex(n - 1), box = page.boundsForBox(1), turned = Number(page.rotation) % 180 !== 0;
    const w = turned ? box.size.height : box.size.width, h = turned ? box.size.width : box.size.height;
    const image = page.thumbnailOfSizeForBox($.NSMakeSize(width, Math.min(3 * width, Math.round(width * h / w))), 1);
    const png = $.NSBitmapImageRep.imageRepWithData(image.TIFFRepresentation).representationUsingTypeProperties(4, $.NSDictionary.dictionary);
    if (!png.writeToFileAtomically(argv[3], true)) return '{"error":"not drawn"}';
  }
  return JSON.stringify({ pages });
}
"""


def draw(pdf: Path, page: int, width: int, to: Path) -> int:
    """One page as a PNG at `to`; the number of pages. A page that is not there draws nothing."""
    try:
        done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _DRAW, str(pdf), str(page), str(width), str(to)],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=DRAW_TIMEOUT_S, check=False)  # fmt: skip
        out = json.loads(done.stdout.decode("utf-8", "replace") or "{}")
    except subprocess.TimeoutExpired:
        raise Unreadable("This PDF takes too long to draw.") from None
    except (OSError, ValueError):
        raise Unreadable("This PDF could not be drawn.") from None
    if out.get("error") == "locked":
        raise SourceError("This PDF is protected by a password.")
    if not isinstance(out.get("pages"), int) or out["pages"] < 1:
        raise SourceError("This PDF is damaged and cannot be opened.")
    return out["pages"]


# A piece of a drawn page, in parts of it from its upper left corner
_CLIP = """
ObjC.import('AppKit');
function run(argv) {
  const rep = $.NSBitmapImageRep.imageRepWithContentsOfFile(argv[0]);
  if (rep.isNil()) return '{"error":"broken"}';
  const W = Number(rep.pixelsWide), H = Number(rep.pixelsHigh), [x, y, w, h] = argv.slice(2).map(Number);
  const cut = $.CGImageCreateWithImageInRect(rep.CGImage, $.CGRectMake(Math.floor(x * W), Math.floor(y * H), Math.ceil(w * W), Math.ceil(h * H)));
  const png = $.NSBitmapImageRep.alloc.initWithCGImage(cut).representationUsingTypeProperties(4, $.NSDictionary.dictionary);
  return JSON.stringify({ ok: !!png.writeToFileAtomically(argv[1], true) });
}
"""


def clip(image: Path, box: tuple[float, float, float, float], to: Path) -> None:
    try:
        done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _CLIP, str(image), str(to), *(f"{v:.4f}" for v in box)],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=DRAW_TIMEOUT_S, check=False)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        raise Unreadable("This page could not be cut.") from None
    if done.returncode or not to.is_file():
        raise Unreadable("This page could not be cut.")


def jpeg(image: Path) -> str:
    """A PNG as a compact JPEG in base64, for a model. Raises Unreadable."""
    try:
        size = struct.unpack(">II", image.read_bytes()[16:24])
        with tempfile.TemporaryDirectory(prefix="amadeus-page-") as work:
            to = Path(work) / "page.jpg"
            scale = ["-Z", str(JPEG_SIDE)] if max(size) > JPEG_SIDE else []         # sips -Z also enlarges
            subprocess.run(["/usr/bin/sips", *scale, "-s", "format", "jpeg", "-s", "formatOptions", "80", str(image), "--out", str(to)],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=DRAW_TIMEOUT_S, check=False)  # fmt: skip
            return base64.b64encode(to.read_bytes()).decode()
    except (OSError, struct.error, subprocess.TimeoutExpired):
        raise Unreadable("This page could not be read as an image.") from None


def key_of(url: str) -> str:
    return hashlib.sha256(url.split("#")[0].encode("utf-8", "replace")).hexdigest()[:32]


class _Box(SourceFiles):
    """One of the two folders; the checks of its paths are those of SourceFiles."""

    def __init__(self, root: Path, name: str) -> None:
        super().__init__(root)
        self.root = Path(root) / name

    def _save(self, path: Path, data: bytes) -> None:
        """At once or not at all; two requests for the same file do not disturb each other."""
        new = path.with_name(f".{uuid.uuid4().hex}.tmp")
        try:
            self._write(new, data)
            os.replace(new, path)
        finally:
            new.unlink(missing_ok=True)

    def _path(self, cid: Any, name: str) -> Path | None:
        folder = self.folder(cid)
        path = folder / name if folder else None
        return path if path is not None and path.is_file() and not path.is_symlink() else None

    def _make(self, cid: str) -> Path:
        folder = self.folder(cid, make=True)
        if folder is None:
            raise SourceError("The file could not be saved.")
        return folder


class PdfCache(_Box):
    def __init__(self, root: Path) -> None:
        super().__init__(root, ".pdf-cache")

    def pdf(self, cid: Any, key: Any) -> Path | None:
        return self._path(cid, f"{key}.pdf") if isinstance(key, str) and SID.fullmatch(key) else None

    def keep(self, cid: str, url: str, data: bytes, parts: list[Part] | None = None) -> str:
        """Stores a PDF that was fetched, and its text when it was read already. Returns its key."""
        if b"%PDF-" not in data[:1024]:
            raise SourceError("This is not a PDF file.")
        folder, key = self._make(cid), key_of(url)
        self._save(folder / f"{key}.pdf", data)
        if parts:
            self._save(folder / f"{key}.text", json.dumps(parts, ensure_ascii=False).encode("utf-8", "replace"))
        return key

    def fetch(self, cid: str, url: str) -> str:
        """The key of a public PDF, from the disk or from its site. Raises SourceError or Unreadable."""
        key = key_of(url)
        if self.pdf(cid, key) is None:
            _, _, data = extract.fetch(url, https_only=True)
            self.keep(cid, url, data)
        return key

    def text(self, cid: Any, key: Any, pdf: Path | None = None) -> list[Part]:
        """Its pages as text. Only with `pdf` is a text that is not there yet read from the file; [] when there is none."""
        path = self._path(cid, f"{key}.text") if isinstance(key, str) and SID.fullmatch(key) else None
        try:
            if path is not None:
                out = json.loads(path.read_text(encoding="utf-8"))
                return out if isinstance(out, list) else []
            if pdf is None:
                return []
            parts = extract.pdf_parts(pdf.read_bytes())
            self._save(self._make(cid) / f"{key}.text", json.dumps(parts, ensure_ascii=False).encode("utf-8", "replace"))
            return parts
        except (OSError, ValueError):      # CurriculumError is a ValueError: a scanned PDF has no text
            return []

    def lines(self, cid: str, key: str, pdf: Path) -> dict[str, Any]:
        """Its lines with their boxes, read once. Raises Unreadable."""
        path = self._path(cid, f"{key}.lines")
        try:
            if path is not None and isinstance(out := json.loads(path.read_text(encoding="utf-8")), dict):
                return out
        except (OSError, ValueError):
            pass
        out = extract.pdf_lines(pdf)
        self._save(self._make(cid) / f"{key}.lines", json.dumps(out, ensure_ascii=False).encode("utf-8", "replace"))
        return out

    def piece(self, cid: str, key: str, pdf: Path, region: dict[str, Any]) -> Path | None:
        """The image of a region of a page (regions.py), cut from the drawn page once. Only numbers get into its name."""
        page, box = int(region["page"]), [min(10_000, max(0, round(float(region[k]) * 10_000))) for k in ("x", "y", "w", "h")]
        if not box[2] or not box[3]:
            return None
        name = f"{key}.c{page}.{'.'.join(map(str, box))}.png"
        if ready := self._path(cid, name):
            return ready
        whole, _ = self.page(cid, key, pdf, page)
        if whole is None:
            return None
        with tempfile.TemporaryDirectory(prefix="amadeus-page-") as work:
            to = Path(work) / "piece.png"
            x, y, w, h = (v / 10_000 for v in box)
            clip(whole, (x, y, w, h), to)
            self._save(self._make(cid) / name, to.read_bytes())
        return self._path(cid, name)

    def page(self, cid: str, key: str, pdf: Path, page: int, width: int = WIDTHS[0]) -> tuple[Path | None, int]:
        """(the image of a page or None when there is no such page, the number of pages)"""
        name, folder = f"{key}.p{page}.{width}.png", self._make(cid)
        about = self._path(cid, f"{key}.json")
        try:
            pages = int(json.loads(about.read_text(encoding="utf-8"))["pages"]) if about else 0
        except (OSError, ValueError, KeyError, TypeError):
            pages = 0
        ready = self._path(cid, name)
        if pages and (ready or not 1 <= page <= pages):
            return ready, pages
        with tempfile.TemporaryDirectory(prefix="amadeus-page-") as work:
            to = Path(work) / "page.png"
            pages = draw(pdf, page, width, to)
            if to.is_file():
                self._save(folder / name, to.read_bytes())
        self._save(folder / f"{key}.json", json.dumps({"pages": pages}).encode())
        return self._path(cid, name), pages


class Assets(_Box):
    def __init__(self, root: Path) -> None:
        super().__init__(root, ".assets")

    def add(self, cid: str, data: bytes) -> str:
        """Its name. Raises SourceError for anything that is not a PNG of a reasonable size."""
        if len(data) > MAX_IMAGE:
            raise SourceError("The image is too large.")
        if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR" or b"IEND" not in data[-12:]:
            raise SourceError("This is not a PNG image.")
        if not all(1 <= side <= MAX_SIDE for side in struct.unpack(">II", data[16:24])):
            raise SourceError("The image is too large.")
        name = f"{uuid.uuid4().hex}.png"
        self._save(self._make(cid) / name, data)
        return name

    def path(self, cid: Any, name: Any) -> Path | None:
        return self._path(cid, name) if isinstance(name, str) and ASSET.fullmatch(name) else None

    def drop(self, cid: Any, name: Any) -> None:
        if path := self.path(cid, name):
            path.unlink(missing_ok=True)
