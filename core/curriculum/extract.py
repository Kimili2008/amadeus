"""The text of a study material, in parts that can be pointed at: the pages of a PDF, the sections of a text or a web page.

A part is {"kind", "a", "b", "heading", "text"}: kind "page" (a = b = the page), "sec" (a heading and what follows it), "lines" or
"par" (a text without headings, by line or paragraph numbers). `locator` turns a range of parts into words such as "pp. 3-5".

Standard library only. PDFs are read by macOS itself (PDFKit, through osascript). A web address is fetched only from a public
host: every address of the host is checked, for each redirect again, and the connection goes to an address that was checked.
"""

from __future__ import annotations

import http.client
import io
import ipaddress
import json
import re
import socket
import ssl
import subprocess
import tempfile
import time
import urllib.parse
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from core.curriculum.links import USER_AGENT
from core.curriculum.schema import CurriculumError, line

TYPES = {".pdf": "PDF", ".docx": "Word", ".txt": "Text", ".md": "Markdown"}
MAX_FILE = 20 * 1024 * 1024
MAX_PDF = 25 * 1024 * 1024        # of a PDF behind a link
MAX_PAGE = 5 * 1024 * 1024        # of a web page
MAX_CHARS = 2_000_000             # of one source; the rest is not read
MAX_PDF_PAGES = 2000
PDF_TIMEOUT_S = 60.0
FETCH_TIMEOUT_S = 10.0            # for one step
FETCH_TOTAL_S = 25.0
MAX_REDIRECTS = 5
BLOCK = 2500                      # characters of a part when there are no headings
MIN_LETTERS = 20                  # fewer in a whole file: there is no text in it
Part = dict[str, Any]


class SourceError(CurriculumError):
    """This cannot be a source."""


class Unreadable(CurriculumError):
    """It can be opened, but there is no text for us. `restricted`: the site refuses programs."""

    def __init__(self, message: str, restricted: bool = False) -> None:
        super().__init__(message)
        self.restricted = restricted


# --- parts ------------------------------------------------------------------------------------------------------------------------

_NUMBERED = re.compile(r"(?:(?:chapter|section|part|lecture)\s+(?:\d+(?:\.\d+)*|[ivxlc]+)\b.{0,90}|\d+(?:\.\d+){0,3}\.?\s+[^\W\d_].{1,90})", re.IGNORECASE)
_NUMBER = re.compile(r"(?:(?:section|sec\.)\s+)?(\d+(?:\.\d+){0,3})\.?(?=\s|$|:)", re.IGNORECASE)


def _part(kind: str, a: int, b: int, heading: str, text: str) -> Part:
    return {"kind": kind, "a": a, "b": b, "heading": line(heading, 120), "text": text.strip()}


def _sections(blocks: list[tuple[str, bool]]) -> list[Part]:
    """[(text, is a heading)] -> one part for each heading; what stands before the first one is a part without a heading."""
    out: list[Part] = []
    heading, texts = "", []
    for text, is_heading in [*blocks, ("", True)]:
        if not is_heading:
            texts.append(text)
            continue
        if heading or any(t.strip() for t in texts):
            out.append(_part("sec", len(out) + 1, len(out) + 1, heading, "\n".join(texts)))
        heading, texts = text, []
    return out


def _blocks(kind: str, rows: list[str]) -> list[Part]:
    """Lines or paragraphs in parts of about BLOCK characters."""
    out: list[Part] = []
    start, size = 0, 0
    for i, row in enumerate(rows):
        size += len(row) + 1
        if size >= BLOCK or i == len(rows) - 1:
            if "".join(rows[start : i + 1]).strip():
                out.append(_part(kind, start + 1, i + 1, "", "\n".join(rows[start : i + 1])))
            start, size = i + 1, 0
    return out


def _letters(parts: list[Part]) -> int:
    return sum(c.isalnum() for p in parts for c in p["heading"] + p["text"])


def locator(parts: list[Part], first: int, last: int) -> str:
    """Where parts[first..last] are; "" when that says nothing (the whole of a source without pages, a single part)."""
    if len(parts) < 2:
        return ""
    a, b = parts[first], parts[last]
    if a["kind"] == "page":
        return f"p. {a['a']}" if first == last else f"pp. {a['a']}-{b['b']}"
    if first == 0 and last == len(parts) - 1:
        return ""
    if a["kind"] != "sec":
        name = {"lines": "lines", "par": "par."}[a["kind"]]
        return f"{name} {a['a']}-{b['b']}" if b["b"] > a["a"] else f"{name.rstrip('s')} {a['a']}"
    x, y = _NUMBER.match(a["heading"]), _NUMBER.match(b["heading"])
    if x and y:
        return f"sec. {x[1]}" if first == last else f"sec. {x[1]}-{y[1]}"
    more = last - first
    return f"sec. {line(a['heading'], 48) or 'opening'}" + (f" and {more} more" if more else "")


# --- files ------------------------------------------------------------------------------------------------------------------------

def decode(data: bytes, charset: str = "") -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        charset = "utf-16"
    for name in (charset, "utf-8-sig"):
        try:
            if name:
                return data.decode(name)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("latin-1")


def text_parts(text: str, markdown: bool = False) -> list[Part]:
    rows = text[:MAX_CHARS].replace("\r\n", "\n").replace("\r", "\n").replace("\0", "").split("\n")
    blocks: list[tuple[str, bool]] = []
    fenced = False
    for i, row in enumerate(rows):
        bare = row.strip()
        if markdown and bare.startswith(("```", "~~~")):
            fenced = not fenced
        mark = re.match(r"#{1,6}\s+(.+?)\s*#*$", bare) if markdown and not fenced else None
        alone = (i == 0 or not rows[i - 1].strip()) and (i + 1 == len(rows) or not rows[i + 1].strip())     # a list item has neighbours
        numbered = not fenced and alone and _NUMBERED.fullmatch(bare) and bare[-1] not in ".,;?!"
        blocks.append((mark[1] if mark else row, bool(mark or numbered)))
    return _sections(blocks) if any(h for _, h in blocks) else _blocks("lines", rows)


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _xml(archive: zipfile.ZipFile, name: str) -> ElementTree.Element:
    with archive.open(name) as fh:
        data = fh.read(4 * MAX_FILE + 1)        # a small zip can hold a huge file
    if len(data) > 4 * MAX_FILE or b"<!DOCTYPE" in data[:2000] or b"<!ENTITY" in data:
        raise SourceError("This Word file cannot be read.")
    return ElementTree.fromstring(data)


def _bold(p: ElementTree.Element) -> bool:
    """Every word of the paragraph is bold: a heading for people who do not use styles."""
    runs = [r for r in p.iter(f"{_W}r") if any((t.text or "").strip() for t in r.iter(f"{_W}t"))]
    marks = [r.find(f"{_W}rPr/{_W}b") for r in runs]
    return bool(marks) and all(m is not None and m.get(f"{_W}val") not in ("0", "false") for m in marks)


def docx_parts(data: bytes) -> list[Part]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            body = _xml(archive, "word/document.xml")
            names = {}
            if "word/styles.xml" in archive.namelist():
                for style in _xml(archive, "word/styles.xml").iter(f"{_W}style"):
                    name = style.find(f"{_W}name")
                    names[style.get(f"{_W}styleId")] = (name.get(f"{_W}val") or "").lower() if name is not None else ""
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, OSError, RuntimeError, NotImplementedError, ValueError) as exc:
        raise exc if isinstance(exc, SourceError) else SourceError("This is not a Word file that can be read.") from None
    blocks: list[tuple[str, bool]] = []
    size = 0
    cells = {p for table in body.iter(f"{_W}tbl") for p in table.iter(f"{_W}p")}
    for p in body.iter(f"{_W}p"):
        text = "".join(n.text or "" if n.tag == f"{_W}t" else " " if n.tag in (f"{_W}tab", f"{_W}br") else "" for n in p.iter())
        if not text.strip() or (size := size + len(text)) > MAX_CHARS:
            continue
        style = p.find(f"{_W}pPr/{_W}pStyle")
        key = style.get(f"{_W}val") if style is not None else ""
        heading = bool(re.match(r"heading \d|title$", names.get(key, ""))) or p.find(f"{_W}pPr/{_W}outlineLvl") is not None
        by_look = p not in cells and p.find(f"{_W}pPr/{_W}numPr") is None and len(text) <= 100 and text.strip()[-1] not in ".,;:?!"
        blocks.append((text.strip(), heading or by_look and (bool(_NUMBERED.fullmatch(text.strip())) or _bold(p))))
    return _sections(blocks) if any(h for _, h in blocks) else _blocks("par", [t for t, _ in blocks])


_PDFKIT = """
ObjC.import('PDFKit');
function run(argv) {
  const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
  if (doc.isNil()) return '{"error":"broken"}';
  if (doc.isLocked) return '{"error":"locked"}';
  const count = Math.min(Number(doc.pageCount), Number(argv[1])), pages = [], outline = [];
  let left = Number(argv[2]);
  for (let i = 0; i < count; i++) {
    const s = left > 0 ? doc.pageAtIndex(i).string : null, text = s && !s.isNil() ? String(ObjC.unwrap(s)).slice(0, left) : '';
    left -= text.length; pages.push(text);
  }
  const walk = (node, depth) => {
    for (let i = 0; i < Number(node.numberOfChildren) && outline.length < 1000; i++) {
      const child = node.childAtIndex(i), to = child.destination;
      if (!to.isNil() && !to.page.isNil()) outline.push([Number(doc.indexForPage(to.page)), String(ObjC.unwrap(child.label))]);
      if (depth < 2) walk(child, depth + 1);
    }
  };
  try { if (!doc.outlineRoot.isNil()) walk(doc.outlineRoot, 0); } catch (e) { /* without it */ }
  return JSON.stringify({ pages, outline });
}
"""


def pdf_parts(data: bytes) -> list[Part]:
    if b"%PDF-" not in data[:1024]:
        raise SourceError("This is not a PDF file.")
    with tempfile.NamedTemporaryFile(suffix=".pdf") as fh:
        fh.write(data)
        fh.flush()
        try:
            done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _PDFKIT, fh.name, str(MAX_PDF_PAGES), str(MAX_CHARS)],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=PDF_TIMEOUT_S, check=False)  # fmt: skip
            out = json.loads(done.stdout.decode("utf-8", "replace") or "{}")
        except subprocess.TimeoutExpired:
            raise Unreadable("This PDF takes too long to read.") from None
        except (OSError, ValueError):
            raise Unreadable("This PDF could not be read.") from None
    if out.get("error") == "locked":
        raise SourceError("This PDF is protected by a password.")
    if out.get("error") or not isinstance(out.get("pages"), list):
        raise SourceError("This PDF is damaged and cannot be read.")
    headings: dict[int, list[str]] = {}
    for page, label in out.get("outline") or []:
        headings.setdefault(page, []).append(label)
    parts = [_part("page", n, n, "; ".join(headings.get(n - 1, [])[:3]), text) for n, text in enumerate(out["pages"], 1)]
    if sum(c.isalnum() for p in parts for c in p["text"]) < MIN_LETTERS:
        raise Unreadable("No readable text found in this PDF (it may be scanned).")
    return parts


# The lines of every page with their boxes, in parts of the crop box from its upper left corner (assets.py draws the same box)
_LINES = """
ObjC.import('PDFKit');
function run(argv) {
  const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
  if (doc.isNil() || doc.isLocked) return '{"error":"broken"}';
  const count = Math.min(Number(doc.pageCount), Number(argv[1])), pages = [], outline = [], r = v => Math.round(v * 1e5) / 1e5;
  for (let i = 0; i < count; i++) {
    const page = doc.pageAtIndex(i), box = page.boundsForBox(1), rows = [], n = Number(page.numberOfCharacters);
    if (n > 0 && Number(page.rotation) % 360 === 0) {
      const all = page.selectionForRange($.NSMakeRange(0, n)), lines = all.isNil() ? null : all.selectionsByLine;
      for (let k = 0; lines && k < Number(lines.count); k++) {
        const s = lines.objectAtIndex(k), b = s.boundsForPage(page), t = s.string;
        if (t.isNil() || !(b.size.width > 0 && b.size.height > 0)) continue;
        rows.push([r((b.origin.x - box.origin.x) / box.size.width), r(1 - (b.origin.y + b.size.height - box.origin.y) / box.size.height),
          r(b.size.width / box.size.width), r(b.size.height / box.size.height), String(ObjC.unwrap(t))]);
      }
    }
    pages.push(rows);
  }
  const walk = (node, depth) => {
    for (let i = 0; i < Number(node.numberOfChildren) && outline.length < 3000; i++) {
      const child = node.childAtIndex(i), to = child.destination;
      if (!to.isNil() && !to.page.isNil()) outline.push([Number(doc.indexForPage(to.page)) + 1, depth, String(ObjC.unwrap(child.label))]);
      if (depth < 3) walk(child, depth + 1);
    }
  };
  try { if (!doc.outlineRoot.isNil()) walk(doc.outlineRoot, 0); } catch (e) { /* without it */ }
  return JSON.stringify({ pages, outline });
}
"""


def pdf_lines(pdf: Path) -> dict[str, Any]:
    """{"pages": [[[x, y, width, height, text], ...], ...], "outline": [[page, depth, heading], ...]}; a turned or scanned page has no
    lines. Raises Unreadable."""
    try:
        done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _LINES, str(pdf), str(MAX_PDF_PAGES)],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=PDF_TIMEOUT_S, check=False)  # fmt: skip
        out = json.loads(done.stdout.decode("utf-8", "replace") or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise Unreadable("The lines of this PDF could not be read.") from None
    if not isinstance(out.get("pages"), list):
        raise Unreadable("The lines of this PDF could not be read.")
    return {"pages": out["pages"], "outline": out.get("outline") or []}


def file_parts(ext: str, data: bytes) -> list[Part]:
    if ext == ".pdf":
        return pdf_parts(data)
    if ext == ".docx":
        parts = docx_parts(data)
    else:
        parts = text_parts(decode(data), ext == ".md")
    if _letters(parts) < 1:
        raise Unreadable("No readable text found in this file.")
    return parts


# --- web pages ----------------------------------------------------------------------------------------------------------------------

_FAKE_IP = ipaddress.ip_network("198.18.0.0/15")      # VPN clients on a Mac answer DNS with it (see links.py); no real host has one
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.sixtofour or ip.teredo or ip.scope_id:
            return False
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in _NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip.version == 4 and ip in _FAKE_IP:
        return True
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified)


def resolve(url: str) -> tuple[urllib.parse.SplitResult, str, int, list[str]]:
    """(the address in pieces, host, port, the IP addresses to connect to). SourceError unless all of them are public."""
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = (parts.hostname or "").encode("idna").decode("ascii"), parts.port
    except (ValueError, UnicodeError):
        raise SourceError("This is not a web address.") from None
    if parts.scheme not in ("http", "https") or not host or parts.username is not None or re.search(r"[\s\x00-\x1f]", url):
        raise SourceError("Only http and https addresses can be added.")
    port = port or (443 if parts.scheme == "https" else 80)
    try:
        found = list(dict.fromkeys(str(i[4][0]) for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    except (OSError, UnicodeError):
        raise SourceError("This site was not found.") from None
    if not found or not all(is_public(ip) for ip in found):
        raise SourceError("Only public web addresses can be added.")
    return parts, host, port, sorted(found, key=lambda ip: ":" in ip)[:3]


class _Pinned(http.client.HTTPConnection):
    """Connects to the addresses that were checked, not to what the name means a moment later."""

    def __init__(self, host: str, port: int, ips: list[str], tls: bool) -> None:
        super().__init__(host, port, timeout=FETCH_TIMEOUT_S)
        self._ips, self._tls = ips, tls

    def connect(self) -> None:
        problem: OSError = OSError("no address")
        for ip in self._ips:
            try:
                self.sock = socket.create_connection((ip, self.port), FETCH_TIMEOUT_S)
                break
            except OSError as exc:
                problem = exc
        else:
            raise problem
        if self._tls:
            self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=self.host)


def _request(parts: urllib.parse.SplitResult, host: str, port: int, ips: list[str], deadline: float) -> tuple[int, Any, bytes]:
    """(status, headers, body) of one GET. Of a page that is too long, the beginning; a PDF that is too long is an error."""
    tls = parts.scheme == "https"
    conn = _Pinned(host, port, ips, tls)
    name = f"[{host}]" if ":" in host else host
    path = urllib.parse.quote(parts.path or "/", safe="%/:=&?~+!$,;'@()*") + (
        "?" + urllib.parse.quote(parts.query, safe="%/:=&?~+!$,;'@()*[]") if parts.query else "")
    try:
        conn.request("GET", path, headers={"Host": name if port == (443 if tls else 80) else f"{name}:{port}", "User-Agent": USER_AGENT,
                                           "Accept": "text/html,application/pdf,text/plain;q=0.9,*/*;q=0.5", "Accept-Encoding": "identity"})  # fmt: skip
        resp = conn.getresponse()
        is_pdf = "pdf" in (resp.headers.get("Content-Type") or "").lower()
        limit, body = MAX_PDF if is_pdf else MAX_PAGE, bytearray()
        while resp.status == 200 and len(body) <= limit and (piece := resp.read1(65536)):
            body += piece
            if not is_pdf and body[:5] == b"%PDF-":      # some sites send one as application/octet-stream
                is_pdf, limit = True, MAX_PDF
            if time.monotonic() > deadline:
                raise TimeoutError
        if is_pdf and len(body) > limit:
            raise Unreadable("The PDF behind this link is larger than 25 MB.")
        return resp.status, resp.headers, bytes(body[:limit])
    finally:
        conn.close()


def fetch(url: str, https_only: bool = False) -> tuple[str, str, bytes]:
    """(content type, charset, body). SourceError: not a usable address. Unreadable: the link may be fine, but not for us.
    `https_only` holds for every redirect too."""
    deadline = time.monotonic() + FETCH_TOTAL_S
    for _ in range(MAX_REDIRECTS + 1):
        if https_only and not url.lower().startswith("https://"):
            raise SourceError("Only https addresses can be opened.")
        target = resolve(url)
        try:
            status, headers, body = _request(*target, deadline)
        except TimeoutError:
            raise Unreadable("The site did not answer in time.") from None
        except (OSError, http.client.HTTPException):
            raise Unreadable("The site could not be read.") from None
        to = headers.get("Location")
        if status in (301, 302, 303, 307, 308) and to:
            url = urllib.parse.urljoin(url, to)
            continue
        if status in (404, 410):
            raise SourceError("This page does not exist.")
        if status != 200:
            raise Unreadable("The site does not let a program read this page.", status in (401, 403, 429))
        kind, _, more = (headers.get("Content-Type") or "text/html").partition(";")
        charset = re.search(r"charset=[\"']?([\w-]+)", more)
        return kind.strip().lower(), charset[1] if charset else "", body
    raise Unreadable("This link leads from one page to the next without an end.")


class _Page(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "template", "svg", "math", "nav", "aside", "footer", "button", "select"})
    HEADS = frozenset({"h1", "h2", "h3"})
    BREAKS = frozenset({"p", "div", "li", "tr", "br", "section", "article", "main", "ul", "ol", "table", "pre", "blockquote", "dd", "dt",
                        "h1", "h2", "h3", "h4", "h5", "h6", "header", "figure", "figcaption", "hr"})  # fmt: skip

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title, self.rows = "", []              # rows: (text, is a heading, inside <main> or <article>)
        self._skip: list[str] = []
        self._head = self._in_title = False
        self._main, self._text = 0, ""

    def _flush(self) -> None:
        text = " ".join(self._text.split())
        if self._head:
            text = re.sub(r"\s*\[\s*edit\s*\]$", "", text)
        if text:
            self.rows.append((text, self._head, self._main > 0))
        self._text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip or tag in self.SKIP:
            if tag in self.SKIP:
                self._skip.append(tag)
            return
        if tag in self.BREAKS:
            self._flush()
            self._head = tag in self.HEADS
        self._main += tag in ("main", "article")
        self._in_title = tag == "title" and not self.title

    def handle_endtag(self, tag: str) -> None:
        if self._skip:
            if tag in self._skip:
                del self._skip[self._skip.index(tag):]
            return
        if tag in self.BREAKS:
            self._flush()
            self._head = False
        if tag in ("main", "article"):
            self._main = max(0, self._main - 1)
        self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            self._text += data

    def close(self) -> None:
        super().close()
        self._flush()


def html_parts(markup: str) -> tuple[str, list[Part]]:
    """(the page's title, its sections)"""
    page = _Page()
    page.feed(markup)
    page.close()
    own = [(t, h) for t, h, main in page.rows if main]
    rows = own if sum(len(t) for t, _ in own) > 500 else [(t, h) for t, h, _ in page.rows]
    return line(page.title, 160), _sections(rows)


def url_parts(url: str) -> tuple[str, list[Part]]:
    """(name, parts) of what is behind a web address."""
    kind, charset, body = fetch(url)
    path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
    name = line(path.rstrip("/").rpartition("/")[2], 160)
    if kind == "application/pdf" or body[:5] == b"%PDF-":
        try:
            return name, pdf_parts(body)
        except SourceError as exc:
            raise Unreadable(str(exc)) from None
    if kind in ("text/plain", "text/markdown"):
        return name, text_parts(decode(body, charset), path.lower().endswith(".md"))
    if kind not in ("text/html", "application/xhtml+xml"):
        raise Unreadable("There is no text to read behind this link.")
    if not charset:
        meta = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.IGNORECASE)
        charset = meta[1].decode("ascii") if meta else ""
    title, parts = html_parts(decode(body, charset)[:MAX_CHARS * 2])
    if not parts and title:
        parts = [_part("sec", 1, 1, title, "")]      # a video page: its title is still something to go by
    if not parts:
        raise Unreadable("No readable text found on this page.")
    return title or name, parts
