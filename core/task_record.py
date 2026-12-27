"""BRIEF-A (AMA-66, 2.3 / 2.4): persistent record of recent local jobs and the known-path Trash helper.

A record = {ts, summary, paths (verified absolute paths that exist), dirs}. Paths come from the local tools'
arguments and from the path-shaped words of the shell commands they ran (`mkdir -p ~/x`, `touch ~/x/{a,b}.txt`),
kept only when they really exist afterwards. Files created inside a recorded folder during the job are added.
Stored as JSON under data/state, so "open the file I just made" works after a restart too. Generic: no app names,
no word lists; a file is found by its name (case-insensitive) in what the user said.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

MAX_RECORDS = 20
MAX_PATHS = 40
_BRACE = re.compile(r"\{([^{}]*,[^{}]*)\}")


def expand_braces(word: str) -> list[str]:
    """`a/{x,y}.txt` -> [`a/x.txt`, `a/y.txt`] (zsh / bash brace lists, nested by repetition, capped)."""
    out, todo = [], [word]
    while todo and len(out) < MAX_PATHS:
        w = todo.pop(0)
        m = _BRACE.search(w)
        if not m:
            out.append(w)
            continue
        todo.extend(w[: m.start()] + alt + w[m.end():] for alt in m.group(1).split(","))
    return out


def command_paths(command: str, cwd: str | Path | None = None) -> list[str]:
    """Path-shaped words of a shell command (`~/...`, `/...`, `./...`, or a word with a slash), absolute."""
    try:
        words = shlex.split(command or "", posix=True)
    except ValueError:
        words = (command or "").split()
    base = Path(cwd).expanduser() if cwd else Path.home()
    found: list[str] = []
    for w in words:
        if w.startswith("-") or "://" in w or not ("/" in w or w.startswith("~")):
            continue
        for e in expand_braces(w.rstrip(";&|")):
            p = Path(e).expanduser()
            p = p if p.is_absolute() else base / p
            s = os.path.normpath(str(p))
            if s not in found:
                found.append(s)
    return found


def verified(paths: Iterable[str]) -> list[str]:
    out: list[str] = []
    for p in paths:
        try:
            ap = os.path.realpath(os.path.expanduser(str(p)))
        except (OSError, ValueError):
            continue
        if os.path.exists(ap) and ap not in out and ap != str(Path.home()) and ap != "/":
            out.append(ap)
    return out[:MAX_PATHS]


class TaskRecordStore:
    """Recent local jobs on disk (newest last). Thread-safe; a broken file starts empty."""

    def __init__(self, path: str | Path | None, *, ttl_s: float = 7 * 24 * 3600,
                 clock: Any = time.time) -> None:  # fmt: skip
        self.path = Path(path) if path else None
        self.ttl_s = ttl_s
        self.clock = clock
        self._lock = threading.Lock()
        self.records: list[dict[str, Any]] = []
        if self.path is not None and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self.records = [r for r in raw if isinstance(r, dict) and isinstance(r.get("paths"), list)]
            except (OSError, ValueError, TypeError):
                self.records = []

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.records[-MAX_RECORDS:], ensure_ascii=True), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def add(self, summary: str, candidates: Iterable[str], *, since: float | None = None) -> dict[str, Any] | None:
        """Record a job: only candidates that exist now are kept; files written inside a recorded folder since
        `since` (epoch seconds) are added. None when nothing verified."""
        paths = verified(candidates)
        start = since if since is not None else self.clock() - 120
        for d in [p for p in paths if os.path.isdir(p)]:
            try:
                for e in sorted(os.scandir(d), key=lambda x: x.name)[:MAX_PATHS]:
                    if e.path not in paths and e.stat().st_mtime >= start - 1:
                        paths.append(e.path)
            except OSError:
                pass
        if not paths:
            return None
        rec = {"ts": self.clock(), "summary": " ".join(str(summary or "").split())[:200],
               "paths": paths[:MAX_PATHS], "dirs": [p for p in paths if os.path.isdir(p)][:10]}  # fmt: skip
        with self._lock:
            self.records.append(rec)
            self.records = self.records[-MAX_RECORDS:]
            self._save()
        return rec

    def live(self) -> list[dict[str, Any]]:
        now = self.clock()
        return [r for r in self.records if now - float(r.get("ts") or 0) <= self.ttl_s]

    def last(self) -> dict[str, Any] | None:
        recs = self.live()
        return recs[-1] if recs else None

    def find(self, text: str) -> list[str]:
        """Existing recorded paths whose file / folder name appears in `text` (case-insensitive; also with the
        dots and spaces speech recognition drops: "a txt", "atxt"), newest job first."""
        low = " ".join((text or "").lower().split())
        squashed = re.sub(r"[\s._-]+", "", low)
        hits: list[str] = []
        for rec in reversed(self.live()):
            for p in rec.get("paths") or []:
                name = os.path.basename(str(p)).lower()
                if len(name) < 3 or p in hits or not os.path.exists(p):
                    continue
                stem = re.sub(r"[\s._-]+", "", name)
                if re.search(r"(?<![\w])" + re.escape(name) + r"(?![\w])", low) or (len(stem) >= 4 and stem in squashed):
                    hits.append(p)
        return hits

    def forget(self, path: str) -> None:
        with self._lock:
            for r in self.records:
                r["paths"] = [p for p in r.get("paths") or [] if p != path and not str(p).startswith(path + os.sep)]
            self.records = [r for r in self.records if r["paths"]]
            self._save()

    def hint(self, n: int = 2) -> str:
        """The last jobs' verified paths, for the routing Decider and the local-tool turn."""
        rows = []
        for r in self.live()[-n:]:
            rows.append(f"{r.get('summary', '')} (verified paths: {', '.join(r.get('paths', [])[:8])})")
        return " | ".join(rows)


def move_to_trash(path: str | Path, *, runner: Any = subprocess.run, trash_dir: str | Path | None = None) -> dict[str, Any]:
    """Move one existing path to the user's Trash: Finder's `delete` (keeps Put Back), else a safe move into
    ~/.Trash under a unique name. Never `rm`. Returns {ok, path, how | error}."""
    p = Path(os.path.realpath(os.path.expanduser(str(path))))
    home = Path.home().resolve()
    if not p.exists():
        return {"ok": False, "path": str(p), "error": "no such file or folder"}
    if p in (home, Path("/")) or home not in p.parents and not str(p).startswith(("/tmp/", "/private/tmp/")):
        return {"ok": False, "path": str(p), "error": "only paths inside the home folder or /tmp can be trashed"}
    script = 'on run argv\ntell application "Finder" to delete (POSIX file (item 1 of argv) as alias)\nend run'
    try:
        r = runner(["/usr/bin/osascript", "-e", script, str(p)], capture_output=True, text=True, timeout=10)
        if getattr(r, "returncode", 1) == 0 and not p.exists():
            return {"ok": True, "path": str(p), "how": "finder"}
    except (OSError, subprocess.SubprocessError):
        pass
    trash = Path(trash_dir) if trash_dir is not None else home / ".Trash"
    try:
        trash.mkdir(exist_ok=True)
        dest = trash / p.name
        n = 1
        while dest.exists():
            dest = trash / f"{p.stem} {n}{p.suffix}"
            n += 1
        shutil.move(str(p), str(dest))
        return {"ok": True, "path": str(p), "how": "moved to ~/.Trash", "trash_path": str(dest)}
    except OSError as exc:
        return {"ok": False, "path": str(p), "error": f"{type(exc).__name__}"}
