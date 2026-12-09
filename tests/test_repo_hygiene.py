"""Repository-wide checks: English only (no CJK characters) and no obvious secrets."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from core.config import REPO_ROOT

# CJK punctuation, kana, CJK ideographs (incl. extension A), compatibility
# ideographs, half/full-width forms and Hangul syllables.
CJK_RE = re.compile(
    "[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef\uac00-\ud7af]"
)
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "data", "htmlcov", ".ruff_cache"}


def repo_files() -> list[Path]:
    """Tracked plus untracked-but-not-ignored files; falls back to a directory walk."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=REPO_ROOT, capture_output=True, check=True, text=True,
        ).stdout  # fmt: skip
        paths = [REPO_ROOT / p for p in out.split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        paths = [p for p in REPO_ROOT.rglob("*") if p.is_file()]
    return [p for p in paths if p.is_file() and not SKIP_DIRS.intersection(p.relative_to(REPO_ROOT).parts)]


def text_of(path: Path) -> str | None:
    data = path.read_bytes()
    if b"\0" in data[:4096]:
        return None  # binary
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def test_scan_finds_files():
    names = {p.relative_to(REPO_ROOT).as_posix() for p in repo_files()}
    assert {"README.md", "pyproject.toml", "core/validation.py", "persona/kurisu/few_shots.yaml"} <= names


def test_no_cjk_characters_anywhere():
    offenders = []
    for path in repo_files():
        text = text_of(path)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if CJK_RE.search(line):
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}")
    assert not offenders, "CJK characters found (write them as \\u escapes in tests):\n" + "\n".join(offenders)


def test_cjk_regex_detects_samples():
    assert CJK_RE.search("\u4f60\u597d") and CJK_RE.search("\u3002") and CJK_RE.search("\uff01")
    assert not CJK_RE.search("plain ASCII, caf\u00e9, \u2026")


def test_no_api_keys_committed():
    key_like = re.compile(r"(sk-ant-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{32,}|AIza[0-9A-Za-z_-]{30,}|sk-or-v1-[0-9a-f]{20,})")
    hits = [str(p) for p in repo_files() if (t := text_of(p)) and key_like.search(t)]
    assert not hits, hits


def test_no_memory_data_tracked():
    """MEM: the long-term memory (data/memory/...) is personal: never committed, never even staged."""
    out = subprocess.run(["git", "ls-files", "--cached", "data/"], cwd=REPO_ROOT, capture_output=True, text=True).stdout
    tracked = [p for p in out.split("\n") if p.startswith("data/memory") or "/memory/" in p and p.startswith("data/")]
    assert not tracked, tracked
    ignored = subprocess.run(["git", "check-ignore", "-q", "data/memory/profile.md"], cwd=REPO_ROOT).returncode
    assert ignored == 0, "data/memory must stay gitignored"
