"""Configuration, keys.env loading, and persistent desktop settings."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def resolve_root(start: Path | None = None) -> Path:
    if start is not None:
        return Path(start).resolve()
    env_root = os.environ.get("AMADEUS_WIN_ROOT")
    if env_root:
        return Path(env_root).resolve()
    # winapp/desktop/amadeus_desktop/config.py -> repo root (or parent of desktop/ in standalone layout)
    p = Path(__file__).resolve()
    if p.parents[2].name == "winapp":
        return p.parents[3]
    return p.parents[2]


def resolve_core_dir(root: Path) -> Path:
    core_sub = root / "core"
    if (core_sub / "pyproject.toml").is_file():
        return core_sub
    return root


def resolve_ui_dir(root: Path) -> Path:
    for candidate in (root / "ui", root / "macapp" / "Resources" / "ui"):
        if candidate.is_dir():
            return candidate
    return root / "macapp" / "Resources" / "ui"


def resolve_blocklist_path(root: Path) -> Path:
    for candidate in (root / "config" / "blocklist.yaml", root / "macapp" / "blocklist.yaml"):
        if candidate.is_file():
            return candidate
    return root / "macapp" / "blocklist.yaml"


MAC_SNAPSHOT_FILE = "~/Library/Application Support/Amadeus/calendar.json"
WIN_SNAPSHOT_FILE = "~/AppData/Local/Amadeus/calendar.json"


def resolve_calendar_snapshot_path(root: Path) -> Path:
    """The file Core reads its calendar from (same rules as `core.config.platform_snapshot_file`)."""
    core_dir = resolve_core_dir(root)
    configured = None
    try:
        data = yaml.safe_load((core_dir / "config" / "amadeus.yaml").read_text(encoding="utf-8")) or {}
        configured = (data.get("calendar") or {}).get("snapshot_file")
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        pass
    if not configured or configured == MAC_SNAPSHOT_FILE:
        configured = WIN_SNAPSHOT_FILE
    p = Path(str(configured)).expanduser()
    return p if p.is_absolute() else core_dir / p


def resolve_olv_dir(root: Path) -> Path:
    env_olv = os.environ.get("AMADEUS_OLV_DIR")
    if env_olv:
        return Path(env_olv).expanduser().resolve()
    for candidate in (root / "olv", root.parent / "Open-LLM-VTuber"):
        if candidate.is_dir():
            return candidate
    return root / "olv"


def resolve_desktop_data_dir(root: Path) -> Path:
    if (root / "winapp" / "desktop").is_dir():
        return root / "winapp" / "desktop" / "data"
    return root / "desktop" / "data"


def resolve_winlock_data_dir(root: Path) -> Path:
    if (root / "winapp" / "winlock").is_dir():
        return root / "winapp" / "winlock" / "data"
    return root / "winlock" / "data"


def resolve_logs_dir(root: Path) -> Path:
    if (root / "winapp").is_dir():
        return root / "winapp" / "logs"
    return root / "logs"


def load_keys_env(root: Path) -> dict[str, str]:
    """Read key=value pairs from keys.env (and .env fallback) without failing if missing."""
    env: dict[str, str] = {}
    search_dirs = [root]
    winapp_dir = root / "winapp"
    if winapp_dir.is_dir():
        search_dirs.append(winapp_dir)
    for base in search_dirs:
        for name in (".env", "keys.env"):
            p = base / name
            if not p.is_file():
                continue
            for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    env[k] = v
    return env


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def default_settings() -> dict[str, Any]:
    return {
        "onTop": False,
        "clickThrough": False,
        "startClickThrough": False,
        "miniMode": False,
        "visible": True,
        "dim": {"on": False, "level": 0},
        "proactive": True,
        "idleSeconds": 60,
        "devMode": False,
        "launchAtLogin": False,
        "calls": {
            "enabled": True,
            "when": {"hidden": True, "mini": True, "locked": True},
            "cooldownMin": 10,
            "ringSeconds": 37,
            "ringtone": "",
        },
        "locks": {
            "propose": True,
            "night": True,
        },
        "calendar": {
            "icsSources": [],  # list of {id, title, url, color, on}
        },
    }


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class SettingsStore:
    path: Path
    data: dict[str, Any] = field(default_factory=default_settings)

    @classmethod
    def load(cls, path: Path) -> SettingsStore:
        base = default_settings()
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    base = _deep_merge(base, loaded)
            except (OSError, ValueError):
                pass
        return cls(path=path, data=base)

    def save(self) -> None:
        atomic_write_text(self.path, json.dumps(self.data, ensure_ascii=False, indent=2) + "\n")


def read_core_timezone(root: Path) -> str:
    cfg_path = resolve_core_dir(root) / "config" / "amadeus.yaml"
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if isinstance(data, dict) and data.get("timezone"):
            return str(data["timezone"]).strip()
    except (OSError, yaml.YAMLError):
        pass
    return "system"


def write_core_timezone(root: Path, tz_value: str) -> bool:
    cfg_path = resolve_core_dir(root) / "config" / "amadeus.yaml"
    try:
        raw = cfg_path.read_text(encoding="utf-8")
        lines = raw.splitlines(keepends=True)
        replaced = False
        for i, line in enumerate(lines):
            if line.lstrip().startswith("timezone:") and not line.lstrip().startswith("#"):
                comment = ""
                if "#" in line:
                    comment = "  " + line[line.index("#") :].rstrip("\r\n")
                lines[i] = f"timezone: {tz_value}{comment}\n"
                replaced = True
                break
        if not replaced:
            lines.insert(0, f"timezone: {tz_value}\n")
        atomic_write_text(cfg_path, "".join(lines))
        return True
    except OSError:
        return False


def read_version(root: Path) -> str:
    p = root / "VERSION"
    try:
        return p.read_text(encoding="utf-8").strip() or "0.5-win11"
    except OSError:
        return "0.5-win11"
