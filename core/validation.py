"""Validate the model's JSON output: {"should_speak": bool, "message": str, "actions"?: [...]}.

On any failure the pipeline stays silent and logs it; there is no retry.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError


class SpeechOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    should_speak: StrictBool
    message: StrictStr
    # Optional action requests; each item is checked (and dropped if bad) by core.actions,
    # so a malformed action never silences an otherwise valid line.
    actions: list[Any] = Field(default_factory=list)


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    output: SpeechOutput | None = None
    error: str | None = None


# A single fenced block (```json ... ``` or ``` ... ```) and nothing else around it.
_FENCE = re.compile(r"\A\s*```(?:json|JSON)?[ \t]*\n(.*?)\n[ \t]*```\s*\Z", re.DOTALL)
TAG_RE = re.compile(r"\[([A-Za-z_][A-Za-z0-9_-]*)\]")

# Terminators. Full-width forms are written as escapes to keep the source ASCII:
# \u3002 ideographic full stop, \uff01 full-width !, \uff1f full-width ?, \uff0e full-width .
_ALWAYS_END = "!?\u3002\uff01\uff1f\uff0e"
_ELLIPSIS = re.compile(r"\.{2,}|\u2026+|\u3002{2,}")
_ABBREVIATIONS = ("e.g.", "i.e.", "etc.", "vs.", "Dr.", "Mr.", "Mrs.", "Ms.", "Prof.", "approx.")
_PLACEHOLDER = "\x00"


def strip_tags(text: str) -> str:
    return TAG_RE.sub("", text)


def find_tags(text: str) -> list[str]:
    return TAG_RE.findall(text)


def count_sentences(text: str) -> int:
    """Count sentences in English or CJK text.

    Emotion tags are ignored. A '.' ends a sentence only when followed by
    whitespace, a closing quote/bracket or the end of text, so decimals (3.5),
    versions and file names do not split. Ellipses are pauses, not ends.
    Runs like '?!' count once; trailing text without a terminator counts.
    """
    s = strip_tags(text)
    for abbr in _ABBREVIATIONS:
        s = s.replace(abbr, abbr.replace(".", _PLACEHOLDER))
    s = _ELLIPSIS.sub(_PLACEHOLDER, s)
    count = 0
    has_content = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        is_end = ch in _ALWAYS_END or (ch == "." and (i + 1 == n or s[i + 1] in " \t\n\"')]}\u201d\u2019"))
        if is_end:
            while i + 1 < n and (s[i + 1] in _ALWAYS_END or s[i + 1] == "."):
                i += 1
            if has_content:
                count += 1
            has_content = False
        elif ch.isalnum():
            has_content = True
        i += 1
    if has_content:
        count += 1
    return count


def _extract_json_text(raw: str) -> str:
    match = _FENCE.match(raw)
    return match.group(1) if match else raw.strip()


class OutputValidator:
    def __init__(
        self,
        allowed_tags: Iterable[str],
        *,
        max_sentences: int = 3,
        require_emotion_tag: bool = True,
    ) -> None:
        self.allowed_tags = frozenset(allowed_tags)
        self.max_sentences = max_sentences
        self.require_emotion_tag = require_emotion_tag

    def validate(self, raw: str) -> ValidationResult:
        try:
            data = json.loads(_extract_json_text(raw))
        except (json.JSONDecodeError, TypeError) as exc:
            return ValidationResult(False, error=f"not_json: {exc}")
        if not isinstance(data, dict):
            return ValidationResult(False, error="not_object: top-level JSON must be an object")
        try:
            output = SpeechOutput.model_validate(data)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or '<root>'}: {e['msg']}" for e in exc.errors())
            return ValidationResult(False, error=f"schema: {problems}")
        if output.should_speak:
            error = self._check_message(output.message)
            if error:
                return ValidationResult(False, error=error)
        return ValidationResult(True, output=output)

    def _check_message(self, message: str) -> str | None:
        if not strip_tags(message).strip():
            return "empty_message: should_speak is true but message has no text"
        tags = find_tags(message)
        if self.require_emotion_tag and not tags:
            return "missing_emotion_tag"
        unknown = sorted({t for t in tags if t not in self.allowed_tags})
        if unknown:
            return f"unknown_emotion_tag: {', '.join(unknown)}"
        sentences = count_sentences(message)
        if sentences > self.max_sentences:
            return f"too_many_sentences: {sentences} > {self.max_sentences}"
        return None
