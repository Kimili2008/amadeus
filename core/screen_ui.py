"""BRIEF-C: what a screen task shows in Amadeus's own UI (orb, floating subtitle, result card, formula drawer).

Freefall's own overlay is hidden by default (config `screen.ui.hide_freefall_overlay`), so everything a screen task
wants to show goes out as SSE:

    screen.ui  {"kind": progress | question | result | confirm, "text", "task_id", "final", "spoken"}
    formula    the usual drawer payload plus {"source": "screen"}, when a text holds LaTeX

Texts are plain words in the subtitle language: never a raw step line, typed text or a full URL. `spoken` = the same
words are also said (so the page does not repeat them after the voice). No persona or app names here.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

KINDS = ("progress", "question", "result", "confirm")
MAX_TEXT = 2000
MAX_TARGET = 40
MARKER = "||EN||"
_TAG = re.compile(r"^\s*\[[A-Za-z_]{2,20}\]\s*")
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"', re.DOTALL)
_BARE_DONE = re.compile(r"^\W*(?:done)?\W*$", re.IGNORECASE)
# Freefall's own protocol verbs (not words of the user): the two that show a text card
ANSWER_VERBS = frozenset({"answer", "card"})
# ... and the ones that mark a place, sometimes with a label
SHOW_VERBS = frozenset({"point", "point_at", "circle", "ellipse", "arrow", "line", "box", "highlight", "step", "label",
                        "text"})  # fmt: skip

# protocol verb -> progress phrase
_VERB = {"click": "click", "double": "click", "type": "type", "press": "press", "hold": "press", "scroll": "scroll",
         "drag": "drag", "copy": "copy", "open": "open"}  # fmt: skip
PROGRESS = {
    "en": {"look": "Looking at the screen", "open": "Opening {t}", "click": "Clicking", "type": "Typing",
           "press": "Pressing keys", "scroll": "Scrolling", "drag": "Dragging", "copy": "Copying",
           "work": "Working on it"},
    "zh": {"look": "\u6b63\u5728\u770b\u5c4f\u5e55", "open": "\u6b63\u5728\u6253\u5f00 {t}",
           "click": "\u6b63\u5728\u70b9\u51fb", "type": "\u6b63\u5728\u8f93\u5165",
           "press": "\u6b63\u5728\u6309\u952e", "scroll": "\u6b63\u5728\u6eda\u52a8",
           "drag": "\u6b63\u5728\u62d6\u52a8", "copy": "\u6b63\u5728\u590d\u5236",
           "work": "\u6b63\u5728\u5904\u7406"},
    "ja": {"look": "\u753b\u9762\u3092\u898b\u3066\u3044\u307e\u3059",
           "open": "{t} \u3092\u958b\u3044\u3066\u3044\u307e\u3059",
           "click": "\u30af\u30ea\u30c3\u30af\u3057\u3066\u3044\u307e\u3059",
           "type": "\u5165\u529b\u3057\u3066\u3044\u307e\u3059",
           "press": "\u30ad\u30fc\u3092\u62bc\u3057\u3066\u3044\u307e\u3059",
           "scroll": "\u30b9\u30af\u30ed\u30fc\u30eb\u3057\u3066\u3044\u307e\u3059",
           "drag": "\u30c9\u30e9\u30c3\u30b0\u3057\u3066\u3044\u307e\u3059",
           "copy": "\u30b3\u30d4\u30fc\u3057\u3066\u3044\u307e\u3059",
           "work": "\u4f5c\u696d\u4e2d\u3067\u3059"},
}  # fmt: skip


def base_verb(verb: str) -> str:
    return (verb or "").strip().lower().removeprefix("el_")


def quoted(line: str) -> str:
    """The first quoted text of a Freefall line (backslashes of LaTeX kept; only \\" and \\n are unescaped)."""
    m = _QUOTED.search(line or "")
    if not m:
        return ""
    return re.sub(r"\\n(?![A-Za-z])", "\n", m.group(1).replace('\\"', '"')).strip()


def _target(line: str) -> str:
    """What an `open` line opens: an app name, or only the host of an address."""
    t = quoted(line) or (line or "").strip().partition(" ")[2].strip()
    if "://" in t:
        t = urlsplit(t).hostname or ""
    t = " ".join(t.split())
    return t if len(t) <= MAX_TARGET else t[: MAX_TARGET - 1].rstrip() + "\u2026"


def progress_text(line: str = "", verb: str = "", lang: str = "en") -> str:
    """One step in plain words. An empty line = the task is looking at the screen."""
    words = PROGRESS.get(lang, PROGRESS["en"])
    if not line:
        return words["look"]
    key = _VERB.get(base_verb(verb or line.split(" ", 1)[0]), "work")
    if key == "open":
        t = _target(line)
        return words["open"].format(t=t) if t else words["work"]
    return words[key]


def shown_part(line: str) -> str:
    """The subtitle half of a fixed line (`[tag] speech ||EN|| subtitle`) in the subtitle language. Cache only:
    never a model call."""
    from core import lines

    line, marker = lines.current(line), lines.marker()
    try:
        from core.language import localize_line

        line = localize_line(line, marker, allow_call=False)
    except Exception:  # noqa: BLE001 - the line as written
        pass
    return _TAG.sub("", line).split(marker, 1)[-1].strip()


def informative(summary: Any) -> str:
    """The brain's own result words, or "" for a bare "done"."""
    t = str(summary or "").strip()
    return "" if _BARE_DONE.match(t) else t


def event(kind: str, text: str, *, task_id: Any = None, final: bool = False, spoken: bool = False) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError("kind must be one of " + ", ".join(KINDS))
    return {"kind": kind, "text": str(text or "").strip()[:MAX_TEXT], "task_id": task_id, "final": bool(final),
            "spoken": bool(spoken)}  # fmt: skip


def formula(text: str, *, topic: str = "", task_id: Any = None) -> dict[str, Any] | None:
    """The Formula Drawer payload for a text with LaTeX, else None."""
    from core.voice_bridge import formula_from_reply

    try:
        out = formula_from_reply(text, topic=topic, turn_id=f"screen-{task_id if task_id is not None else 0}")
    except ValueError:
        return None
    return None if out is None else {**out, "source": "screen"}
