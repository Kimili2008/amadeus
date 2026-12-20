"""Sanitized diagnostics zip exporter (never includes API keys)."""

from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from amadeus_desktop.config import (
    load_keys_env,
    read_version,
    resolve_blocklist_path,
    resolve_core_dir,
    resolve_desktop_data_dir,
    resolve_logs_dir,
    resolve_winlock_data_dir,
)

_SECRET_PATTERNS = [
    # KEY=value, KEY: value and "KEY": "value"
    re.compile(r"(?i)\b([A-Z0-9_]*API_KEY)(\"?\s*[=:]\s*\"?)[^\s\",}]+"),
    re.compile(r"\b(sk|pk|rk)[-_][A-Za-z0-9_-]{12,}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._-]{12,}"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{20,}"),
    # Calendar feeds: the address itself grants access
    re.compile(r"(?i)\b(?:webcals?://|https?://[^\s\"'<>]*(?:\.ics\b|/ical/))[^\s\"'<>]*"),
]


def _known_secrets(root: Path) -> list[str]:
    """Literal values to remove wherever they appear: keys from keys.env and calendar feed addresses."""
    found = [
        v for k, v in load_keys_env(root).items() if re.search(r"(?i)KEY|TOKEN|SECRET|PASSWORD", k) and len(v) >= 8
    ]
    try:
        data: Any = json.loads((resolve_desktop_data_dir(root) / "settings.json").read_text(encoding="utf-8"))
        sources = data["calendar"]["icsSources"]
        found += [str(s["url"]) for s in sources if isinstance(s, dict) and s.get("url")]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    found += [json.dumps(s, ensure_ascii=False)[1:-1] for s in found]  # as escaped inside JSON files
    return sorted(set(found), key=len, reverse=True)


def sanitize_text(text: str, secrets: Iterable[str] = ()) -> str:
    out = text
    for secret in secrets:
        out = out.replace(secret, "[REDACTED]")
    for idx, pat in enumerate(_SECRET_PATTERNS):
        if idx == 0:
            out = pat.sub(r"\1\2[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


def export_diagnostics(root: Path, dest_dir: Path | None = None) -> Path:
    """Create a zip with logs, version, and sanitized config files."""
    if dest_dir is None:
        desktop = Path.home() / "Desktop"
        dest_dir = desktop if desktop.is_dir() else root
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    zip_path = dest_dir / f"Amadeus-diagnostics-{stamp}.zip"

    core_dir = resolve_core_dir(root)
    candidates: list[tuple[Path, str]] = [
        (root / "VERSION", "VERSION"),
        (core_dir / "config" / "amadeus.yaml", "config/amadeus.yaml"),
        (core_dir / "config" / "llm.yaml", "config/llm.yaml"),
        (resolve_blocklist_path(root), "config/blocklist.yaml"),
        (resolve_desktop_data_dir(root) / "settings.json", "desktop/settings.json"),
        (core_dir / "data" / "state" / "study.json", "state/study.json"),
        (core_dir / "data" / "state" / "lights_out.json", "state/lights_out.json"),
        (resolve_winlock_data_dir(root) / "state.json", "state/winlock_state.json"),
    ]
    log_dirs = list(dict.fromkeys([
        resolve_logs_dir(root),
        root / "logs",
        core_dir / "data" / "logs",
        core_dir / "data" / "audit",
    ]))
    for log_dir in log_dirs:
        if log_dir.is_dir():
            for p in sorted(log_dir.iterdir()):
                if p.is_file() and p.suffix.lower() in (".log", ".jsonl", ".txt", ".1", ".2"):
                    rel = p.relative_to(root).as_posix()
                    candidates.append((p, rel))

    secrets = _known_secrets(root)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("MANIFEST.txt", f"Amadeus Win11 diagnostics\nversion={read_version(root)}\ngenerated={stamp}\n")
        for src, arcname in candidates:
            if not src.is_file():
                continue
            try:
                raw = src.read_text(encoding="utf-8", errors="replace")
                zf.writestr(arcname, sanitize_text(raw, secrets))
            except OSError:
                continue
    return zip_path
