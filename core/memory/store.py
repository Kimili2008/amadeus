"""MEM phase A: the long-term memory store (Markdown files under data/memory/, gitignored).

One subject per file. Each file starts with front matter, then short bullet facts:

    ---
    description: Courses, tutorials and exams
    aliases: [tutorial, lecture]
    ---
    - [stated] The user has a tutorial on Thursdays.
    - [auto] [until 2026-12-11] The user plans to go grocery shopping on Friday 2026-12-11.   (plans.md)

Layout: profile.md, preferences.md, plans.md, people/<slug>.md, courses/<slug>.md, projects/<slug>.md,
days/YYYY-MM-DD.md. Writes are atomic; every file has a size cap (MAX_FILE_BYTES).
The store knows nothing about any persona; it only keeps lines.
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

MAX_FILE_BYTES = 4096
NEAR_CAP = 0.8
SUBDIRS = ("people", "courses", "projects", "days")
CORE_FILES = ("profile.md", "preferences.md")
_SLUG = r"[a-z0-9][a-z0-9_-]{0,40}"
WRITABLE = re.compile(rf"^(?:profile\.md|preferences\.md|plans\.md|(?:people|courses|projects)/{_SLUG}\.md)$")
DAY_FILE = re.compile(r"^days/\d{4}-\d{2}-\d{2}\.md$")
SEEDS = {
    "profile.md": "Who the user is: studies, languages, time zone, routines",
    "preferences.md": "How the user wants the companion to behave",
    "plans.md": "Dated near-term plans and events; expired ones are removed automatically",
}
_TAGS = re.compile(r"^(?:\[[^\]]{1,40}\]\s*)+")


@dataclass
class MemoryFile:
    path: str                       # relative to the store root, e.g. "people/alice.md"
    description: str = ""
    aliases: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)   # bullet facts without the leading "- "

    @property
    def name(self) -> str:
        return Path(self.path).stem.replace("-", " ").replace("_", " ")

    def render(self) -> str:
        fm = yaml.safe_dump({"description": self.description, "aliases": list(self.aliases)},
                            allow_unicode=True, sort_keys=False, default_flow_style=None).strip()
        body = "\n".join(f"- {x}" for x in self.lines)
        return f"---\n{fm}\n---\n{body}\n" if body else f"---\n{fm}\n---\n"


def parse(path: str, text: str) -> MemoryFile:
    """Front matter (description, aliases) + bullet lines. Tolerates files edited by hand."""
    f = MemoryFile(path)
    body = text
    m = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.S)
    if m:
        body = text[m.end():]
        try:
            meta = yaml.safe_load(m.group(1)) or {}
        except yaml.YAMLError:
            meta = {}
        if isinstance(meta, dict):
            f.description = str(meta.get("description") or "").strip().split("\n")[0]
            al = meta.get("aliases") or []
            if isinstance(al, str):
                al = [a.strip() for a in al.split(",")]
            f.aliases = [str(a).strip() for a in al if str(a).strip()]
    for raw in body.split("\n"):
        line = raw.strip()
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        elif not line or line.startswith("#"):
            continue
        if line:
            f.lines.append(line)
    return f


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class StoreError(ValueError):
    """A write that is not allowed (bad path, file full)."""


class StoreFull(StoreError):
    """MEMFIX4: the write would take the file over its size cap (the caller may compact and retry)."""


class MemoryStore:
    def __init__(self, root: str | Path, *, max_bytes: int = MAX_FILE_BYTES, log: Any = None) -> None:
        self.root = Path(root)
        self.max_bytes = max_bytes
        self._lock = threading.RLock()
        self._log = log or (lambda msg: None)

    # --- files ----------------------------------------------------------------------------------

    def ensure(self) -> None:
        """Create the folder and the two core files (empty: nothing personal is shipped)."""
        with self._lock:
            for d in SUBDIRS:
                (self.root / d).mkdir(parents=True, exist_ok=True)
            for name, desc in SEEDS.items():
                p = self.root / name
                if not p.exists():
                    _atomic_write(p, MemoryFile(name, desc).render())

    def _safe_path(self, rel: str, *, allow_days: bool = False) -> Path:
        rel = rel.strip().lstrip("./")
        ok = WRITABLE.match(rel) or (allow_days and DAY_FILE.match(rel))
        if not ok or ".." in Path(rel).parts:
            raise StoreError(f"path not allowed: {rel[:80]!r}")
        p = (self.root / rel).resolve()
        if self.root.resolve() not in p.parents:
            raise StoreError(f"path outside the store: {rel[:80]!r}")
        return p

    def read(self, rel: str) -> MemoryFile | None:
        p = self.root / rel
        if not p.is_file():
            return None
        try:
            return parse(rel, p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            return None

    def files(self, *, include_days: bool = False) -> list[MemoryFile]:
        out = []
        if not self.root.is_dir():
            return out
        for p in sorted(self.root.rglob("*.md")):
            rel = p.relative_to(self.root).as_posix()
            if any(part.startswith(".") for part in Path(rel).parts):
                continue
            if rel.startswith("days/") and not include_days:
                continue
            f = self.read(rel)
            if f is not None:
                out.append(f)
        return out

    def index(self) -> list[dict[str, Any]]:
        """From the front matter only: [{path, description, aliases}] (days excluded)."""
        return [{"path": f.path, "description": f.description, "aliases": f.aliases} for f in self.files()]

    def _write(self, f: MemoryFile) -> None:
        text = f.render()
        size = len(text.encode("utf-8"))
        if size > self.max_bytes:
            raise StoreFull(f"{f.path} would be {size} bytes (cap {self.max_bytes})")
        if size > self.max_bytes * NEAR_CAP:
            self._log(f"memory: {f.path} is near its size cap ({size}/{self.max_bytes} bytes)")
        _atomic_write(self.root / f.path, text)

    # --- changes ----------------------------------------------------------------------------------

    def add_line(self, rel: str, line: str, *, description: str = "", aliases: list[str] | None = None,
                 allow_days: bool = False) -> bool:  # fmt: skip
        """Append a fact. False if the same line is already there. Raises StoreError if not allowed."""
        self._safe_path(rel, allow_days=allow_days)
        line = " ".join(line.split())
        with self._lock:
            f = self.read(rel) or MemoryFile(rel, description or SEEDS.get(rel, Path(rel).stem.replace("-", " ")),
                                             list(aliases or []))  # fmt: skip
            if any(_same(line, x) for x in f.lines):
                return False
            f.lines.append(line)
            self._write(f)
            return True

    def write_file(self, rel: str, description: str, lines: list[str], *, allow_days: bool = False) -> None:
        self._safe_path(rel, allow_days=allow_days)
        with self._lock:
            self._write(MemoryFile(rel, description, [], [" ".join(x.split()) for x in lines]))

    def size(self, rel: str) -> int:
        """Bytes on disk (0 when the file does not exist)."""
        try:
            return (self.root / rel).stat().st_size
        except OSError:
            return 0

    def near_cap(self, rel: str) -> bool:
        return self.size(rel) > self.max_bytes * NEAR_CAP

    def replace_lines(self, rel: str, lines: list[str]) -> None:
        """MEMFIX4: rewrite a file's lines (compaction), keeping its front matter."""
        self._safe_path(rel)
        with self._lock:
            f = self.read(rel) or MemoryFile(rel, SEEDS.get(rel, Path(rel).stem.replace("-", " ")))
            f.lines = [" ".join(x.split()) for x in lines if x.strip()]
            self._write(f)

    def update_line(self, rel: str, old: str, new: str) -> bool:
        """Replace the line that matches `old`. False if no line matches."""
        self._safe_path(rel)
        new = " ".join(new.split())
        with self._lock:
            f = self.read(rel)
            if f is None:
                return False
            for i, x in enumerate(f.lines):
                if _same(old, x) or _same(old, _strip_tag(x)):
                    f.lines[i] = new
                    self._write(f)
                    return True
            return False

    def forget(self, phrase: str) -> list[tuple[str, str]]:
        """Remove every line (all files except days/) that contains the phrase. Returns (file, line) removed."""
        key = _norm(phrase)
        if len(key) < 2:
            return []
        removed: list[tuple[str, str]] = []
        with self._lock:
            for f in self.files():
                keep = [x for x in f.lines if key not in _norm(x)]
                if len(keep) != len(f.lines):
                    removed += [(f.path, x) for x in f.lines if key in _norm(x)]
                    f.lines = keep
                    self._write(f)
        return removed

    def remove_line(self, rel: str, line: str) -> bool:
        """Remove one exact line (first match) from a non-days file. False if it is not there."""
        self._safe_path(rel)
        with self._lock:
            f = self.read(rel)
            if f is None or line not in f.lines:
                return False
            f.lines.remove(line)
            self._write(f)
            return True

    def search(self, phrase: str) -> list[tuple[str, str]]:
        key = _norm(phrase)
        if len(key) < 2:
            return []
        hits = []
        for f in self.files(include_days=True):
            names = [_norm(f.name)] + [_norm(a) for a in f.aliases]
            whole = any(key in n or (n and n in key) for n in names if n)
            for x in f.lines:
                if whole or key in _norm(x):
                    hits.append((f.path, x))
        return hits


def _norm(s: str) -> str:
    return " ".join(str(s).lower().split())


def _strip_tag(s: str) -> str:
    """Remove ALL leading tags ("[auto] [until 2026-12-11] x" -> "x")."""
    return _TAGS.sub("", str(s).strip()).strip()


def _same(a: str, b: str) -> bool:
    return _norm(_strip_tag(a)) == _norm(_strip_tag(b))
