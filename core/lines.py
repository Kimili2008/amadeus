"""The fixed lines the core says without a model call: the study lock, study shortcuts and screen control.

`NEUTRAL` is what the core says by itself: plain English, no character (core/language.py translates it into the voice
and subtitle languages). The active plugin may say them its own way (`persona/lines.yaml`, the same keys). A plugin
variant that does not have exactly the placeholders of the line is not used, so an end time or an error is never lost.
"""

from __future__ import annotations

import re
from collections.abc import Callable

NEUTRAL: dict[str, str] = {
    "lock_confirm": "[neutral] Two hours, until {hhmm}. Locking in five seconds.",
    "lock_declined": "[neutral] All right, not this time.",
    "lock_failed": "[neutral] Sorry, the lock could not start. Error: {code}.",
    "study_failed": "[neutral] The shortcut {name} failed. Please check it in the Shortcuts app.",
    "study_timeout": "[neutral] The shortcut {name} did not finish in {seconds} seconds, so it was stopped. It failed.",
    "screen_lock_refused": "[neutral] The lock is on, so I won't open that.",
    "screen_lock_stopped": "[neutral] A blocked app or site came up during the lock, so I stopped.",
    "screen_confirm": "[neutral] Should I go ahead with this step?",
    "screen_token_cap": "[neutral] Today's screen control limit is used up.",
    "screen_done": "[neutral] Done.",
    "screen_failed": "[neutral] That didn't work.",
    "screen_unverified": "[neutral] I tried, but I couldn't confirm it worked.",
    "screen_working": "[neutral] Working on it.",
    "screen_paused_loop": "[neutral] I keep repeating the same steps, so I paused. Shall I continue?",
    "screen_paused_budget": "[neutral] This task reached its budget, so I paused. Say continue to go on.",
    "screen_wait_timeout": "[neutral] No answer, so I stopped.",
}
_KEY_OF = {text: key for key, text in NEUTRAL.items()}
_PLACE = re.compile(r"\{([a-z_]*)\}")

MARKER = "||EN||"   # between speech and subtitle, when the active plugin has no separator of its own
_source: Callable[[str], str | None] | None = None
_marker: Callable[[], str | None] | None = None


def placeholders(text: str) -> set[str]:
    return set(_PLACE.findall(text))


def set_source(source: Callable[[str], str | None] | None, marker: Callable[[], str | None] | None = None) -> None:
    """Where variants come from: `PluginManager.line` and `.subtitle_marker`. None = the neutral lines."""
    global _source, _marker
    _source, _marker = source, marker


def marker() -> str:
    try:
        return (_marker() if _marker is not None else None) or MARKER
    except Exception:  # noqa: BLE001
        return MARKER


def get(key: str, **values: object) -> str:
    """The line in the active plugin's words, else the neutral one, with its placeholders filled in. The values are put in
    as text: a plugin's `{...}` never reaches str.format."""
    text = NEUTRAL[key]
    if _source is not None:
        try:
            own = _source(key)
        except Exception:  # noqa: BLE001 - a plugin never silences a core line
            own = None
        if isinstance(own, str) and own.strip() and placeholders(own) == placeholders(text):
            text = own
    return _PLACE.sub(lambda m: str(values.get(m.group(1), m.group(0))), text)


def current(line: str) -> str:
    """The active plugin's words for a neutral line without placeholders; any other text as it is."""
    key = _KEY_OF.get(line)
    return get(key) if key is not None else line


def samples() -> list[str]:
    """Every line as it is said now, with sample values (translations are prepared from these; numbers are templates)."""
    return [get(k, hhmm="00:00", code="0", name="Study Mode", seconds=20) for k in NEUTRAL]
