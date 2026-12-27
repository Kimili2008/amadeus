"""Plugin theme and look (spec v0.8.2 B.4, B.5): `theme/theme.yaml` -> CSS custom properties.

A theme is a flat map of known keys (palette, surfaces, ink, muted tones, accent, typography, radii, shadow).
Keys may be written bare (`accent`) or as CSS variables (`--accent`). Unknown keys are rejected. Every value
is checked against a strict per-kind pattern, so nothing but a colour, a length, a font list or a plain shadow
can reach a page: no `url()`, `expression()`, `var()`, `@import`, comments, semicolons, braces or quotes
that do not belong to a font name. An optional `dark:` map uses the same keys.

The built-in default edition (Part A.7 palette, Newsreader and IBM Plex Sans) fills every key a plugin leaves
out. `look/look.yaml` gives the look type only (`orrery` = the default A2 figure, `sprites`, `live2d`).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

MAX_THEME_BYTES = 32 * 1024
MAX_VALUE_LEN = 160

# key -> kind. The page uses `var(--<key>)` for each.
THEME_KEYS: dict[str, str] = {
    # palette and surfaces
    "bg": "color", "bg-wash": "color", "surface": "color", "stage": "color",
    # ink and muted text
    "text": "color", "text-dim": "color", "text-faint": "color", "text-past-sub": "color",
    "icon": "color", "user": "color", "thinking": "color", "hint": "color",
    # hairlines and rules
    "hairline": "color", "rule": "color", "rule-soft": "color", "rule-input": "color", "pin-line": "color",
    # accent and states
    "accent": "color", "on-accent": "color", "danger": "color", "ok": "color",
    "mute-fill": "color", "mute-line": "color",
    # the mini orb: its frosted body, its dots, the lighter dots (ui/orb.js derives the rest)
    "orb-glass": "color", "orb-dot": "color", "orb-edge": "color",
    # typography
    "font-reply": "font", "font-ui": "font", "font-digits": "font",
    "reply-size": "length", "reply-weight": "weight", "ui-size": "length",
    # shape
    "radius-card": "length", "radius-button": "length", "shadow": "shadow",
}  # fmt: skip

DEFAULT_THEME: dict[str, str] = {
    "bg": "#fbfaf8", "bg-wash": "#f1eeea", "surface": "#fdfcfa", "stage": "#e6e3df",
    "text": "#2f2b28", "text-dim": "#6f6963", "text-faint": "#9a938d", "text-past-sub": "#aaa39d",
    "icon": "#8a837d", "user": "#8f8881", "thinking": "#a9a29c", "hint": "#c9c3bd",
    "hairline": "#e1dcd6", "rule": "#ece7e1", "rule-soft": "#f0ece6", "rule-input": "#ece8e3", "pin-line": "#d8d2cb",
    "accent": "#C9644A", "on-accent": "#ffffff", "danger": "#b8483a", "ok": "#4f7d5a",
    "mute-fill": "#e9e5e0", "mute-line": "#ddd7d0",
    "orb-glass": "#E6E1D8", "orb-dot": "#575149", "orb-edge": "#A7A096",
    "font-reply": '"Newsreader UI", "Newsreader", Georgia, serif',
    "font-ui": '"Plex UI", "IBM Plex Sans", -apple-system, sans-serif',
    "font-digits": '"Plex UI", "IBM Plex Sans", -apple-system, sans-serif',
    "reply-size": "17px", "reply-weight": "420", "ui-size": "13px",
    "radius-card": "16px", "radius-button": "14px",
    "shadow": "0 10px 30px rgba(0,0,0,.12), 0 1px 3px rgba(0,0,0,.06)",
}  # fmt: skip

LOOK_TYPES = ("orrery", "sprites", "live2d")
LOOK_KEYS = frozenset({"kind", "model", "expressions", "sprites", "scale"})
DEFAULT_LOOK = "orrery"

_NUM = r"(?:\d{1,4}(?:\.\d{1,4})?|\.\d{1,4})"   # 12, 0.12, .12
_COLOR = re.compile(
    r"^(?:#[0-9a-fA-F]{3}|#[0-9a-fA-F]{4}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8}"
    rf"|rgba?\(\s*{_NUM}%?\s*,\s*{_NUM}%?\s*,\s*{_NUM}%?\s*(?:,\s*{_NUM}%?\s*)?\)"
    r"|transparent)$"
)  # fmt: skip
_LENGTH = re.compile(rf"^(?:0|{_NUM}(?:px|rem|em|%))$")
_WEIGHT = re.compile(r"^[1-9]\d{2}$")
_FAMILY = re.compile(r'^(?:"[A-Za-z0-9][A-Za-z0-9 \-]{0,48}"|-?[A-Za-z][A-Za-z0-9\-]{0,48})$')  # -apple-system
_SHADOW_PART = re.compile(
    rf"^(?:inset\s+)?(?:-?{_NUM}(?:px)?\s+){{1,3}}-?{_NUM}(?:px)?\s+"
    rf"(?:#[0-9a-fA-F]{{3,8}}|rgba?\(\s*{_NUM}\s*,\s*{_NUM}\s*,\s*{_NUM}\s*(?:,\s*{_NUM}\s*)?\))$"
    r"|^none$"
)  # fmt: skip
_FORBIDDEN = re.compile(r"url\s*\(|expression|javascript|@import|var\s*\(|attr\s*\(|image|\\|/\*|[;{}<>@!]",
                        re.IGNORECASE)  # fmt: skip


class ThemeError(ValueError):
    """An invalid theme or look (the message names the key, never echoes the value)."""


def _norm_key(key: Any) -> str:
    if not isinstance(key, str):
        raise ThemeError("theme keys must be strings")
    k = key[2:] if key.startswith("--") else key
    if k not in THEME_KEYS:
        raise ThemeError(f"theme: unknown key {key[:40]!r}")
    return k


def sanitize_value(key: str, value: Any) -> str:
    """One checked value. Raises ThemeError."""
    kind = THEME_KEYS[key]
    if isinstance(value, bool):
        raise ThemeError(f"theme: {key} must be text")
    if isinstance(value, int | float) and kind in ("length", "weight"):
        value = f"{value}px" if kind == "length" and value != 0 else str(value)
    if not isinstance(value, str):
        raise ThemeError(f"theme: {key} must be text")
    v = value.strip()
    if not v or len(v) > MAX_VALUE_LEN or any(ord(c) < 32 or ord(c) > 126 for c in v):
        raise ThemeError(f"theme: {key} is empty, too long or not plain ASCII")
    if _FORBIDDEN.search(v):
        raise ThemeError(f"theme: {key} contains a forbidden token")
    ok = {
        "color": lambda: bool(_COLOR.match(v)),
        "length": lambda: bool(_LENGTH.match(v)),
        "weight": lambda: bool(_WEIGHT.match(v)),
        "font": lambda: all(_FAMILY.match(p.strip()) for p in v.split(",")) and len(v.split(",")) <= 8,
        "shadow": lambda: all(_SHADOW_PART.match(p.strip()) for p in _split_shadow(v)),
    }[kind]()
    if not ok:
        raise ThemeError(f"theme: {key} is not a valid {kind}")
    return v


def _split_shadow(v: str) -> list[str]:
    """Split on commas outside parentheses."""
    parts, depth, cur = [], 0, ""
    for ch in v:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    if len(parts) > 4:
        raise ThemeError("theme: shadow has too many layers")
    return parts


def sanitize_theme(raw: Any) -> tuple[dict[str, str], dict[str, str]]:
    """(light, dark) maps of checked values; only the keys the theme sets. Raises ThemeError."""
    if raw is None:
        return {}, {}
    if not isinstance(raw, dict):
        raise ThemeError("theme.yaml must be a mapping")
    light: dict[str, str] = {}
    dark: dict[str, str] = {}
    for key, value in raw.items():
        if key in ("light", "dark"):
            if not isinstance(value, dict):
                raise ThemeError(f"theme: {key} must be a mapping")
            target = light if key == "light" else dark
            for k2, v2 in value.items():
                nk = _norm_key(k2)
                target[nk] = sanitize_value(nk, v2)
            continue
        nk = _norm_key(key)
        light[nk] = sanitize_value(nk, value)
    return light, dark


def css_vars(theme: dict[str, str]) -> dict[str, str]:
    """{"--accent": "#C9644A", ...}: the default edition with the plugin's values on top."""
    merged = {**DEFAULT_THEME, **theme}
    return {f"--{k}": merged[k] for k in THEME_KEYS}


def _read_yaml(path: Path, what: str) -> Any:
    if path.is_symlink() or not path.is_file():
        raise ThemeError(f"{what} is missing")
    if path.stat().st_size > MAX_THEME_BYTES:
        raise ThemeError(f"{what} is too large")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ThemeError(f"{what} is not valid YAML text") from exc


def load_theme(root: Path) -> tuple[dict[str, str], dict[str, str]]:
    """`<plugin>/theme/theme.yaml` if present (optional), checked."""
    path = root / "theme" / "theme.yaml"
    if not path.exists() and not path.is_symlink():
        return {}, {}
    return sanitize_theme(_read_yaml(path, "theme/theme.yaml"))


def load_look(root: Path) -> str:
    """The look type from `<plugin>/look/look.yaml` (optional; default `orrery`).

    look.yaml is a look asset (Slice 2 reads the rest of it). It never reaches CSS, so a file that is not
    YAML text or not a mapping does not make the plugin invalid: the look falls back to the default.
    A mapping with an unknown key or an unknown kind is still rejected."""
    path = root / "look" / "look.yaml"
    if not path.exists() and not path.is_symlink():
        return DEFAULT_LOOK
    try:
        raw = _read_yaml(path, "look/look.yaml")
    except ThemeError:
        return DEFAULT_LOOK
    if not isinstance(raw, dict):
        return DEFAULT_LOOK
    unknown = [k for k in raw if k not in LOOK_KEYS]
    if unknown:
        raise ThemeError(f"look.yaml: unknown key {str(unknown[0])[:40]!r}")
    kind = raw.get("kind", DEFAULT_LOOK)
    if kind not in LOOK_TYPES:
        raise ThemeError(f"look.yaml: kind must be one of {', '.join(LOOK_TYPES)}")
    return str(kind)
