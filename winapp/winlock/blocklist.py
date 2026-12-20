"""Blocklist loader mapping `config/blocklist.yaml` categories to Win11 domains & processes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

BUNDLE_TO_WIN_EXE: dict[str, list[str]] = {
    "com.hnc.Discord": ["Discord.exe"],
    "com.tinyspeck.slackmacgap": ["slack.exe"],
    "ru.keepcoder.Telegram": ["Telegram.exe"],
    "com.tencent.xinWeChat": ["WeChat.exe", "Weixin.exe"],
    "net.whatsapp.WhatsApp": ["WhatsApp.exe"],
    "com.netflix.Netflix": ["Netflix.exe"],
    "tv.danmaku.bilibili": ["bilibili.exe"],
    "com.valvesoftware.steam": ["steam.exe"],
    "com.epicgames.EpicGamesLauncher": ["EpicGamesLauncher.exe"],
}


def load_blocklist(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: blocklist root must be a mapping")
    return data


def resolve_targets(
    data: dict[str, Any],
    mode: str,
    *,
    extra_categories: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return `(domains, windows_exes)` for `mode` (`study` or `sleep`)."""
    modes = data.get("modes") or {}
    categories_map = data.get("categories") or {}
    always_allow = data.get("always_allow") or {}
    allowed_sites = {str(s).strip().lower() for s in (always_allow.get("sites") or []) if str(s).strip()}

    chosen_cats = list(modes.get(mode) or [])
    if extra_categories:
        for cat in extra_categories:
            if cat not in chosen_cats:
                chosen_cats.append(cat)

    domains: list[str] = []
    seen_domains: set[str] = set()
    exes: list[str] = []
    seen_exes: set[str] = set()

    for cat_name in chosen_cats:
        cat = categories_map.get(cat_name)
        if not isinstance(cat, dict):
            continue
        for site in cat.get("sites") or []:
            d = str(site).strip().lower().lstrip(".")
            if not d or d in allowed_sites or d in seen_domains:
                continue
            seen_domains.add(d)
            domains.append(d)
        for app_id in cat.get("apps") or []:
            for exe in BUNDLE_TO_WIN_EXE.get(str(app_id).strip(), []):
                key = exe.lower()
                if key not in seen_exes:
                    seen_exes.add(key)
                    exes.append(exe)

    return domains, exes
