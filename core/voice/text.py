"""Split a reply into what is spoken and what is shown.

Replies of a bilingual persona are one line per sentence: `[emotion] speech <marker> subtitle`. Only the speech
part goes to TTS; the subtitle part is shown on screen. Loose marker forms (`|EN|`, fullwidth bars) are accepted
through the dialogue loop's `normalize_marker`. LaTeX goes to the formula drawer and is never read aloud.
Emotion tags, bracketed and parenthesised text are not spoken.
"""

from __future__ import annotations

import re
from typing import Any

from core.dialogue.loop import normalize_marker
from core.voice_bridge import _MATH

DEFAULT_MARKER = "||EN||"
_TAG = re.compile(r"\[[A-Za-z_]{1,20}\]")
_BRACKETS = re.compile(r"\[[^\]\n]*\]|\u3010[^\u3011\n]*\u3011")
_PARENS = re.compile(r"\([^)\n]*\)|\uff08[^\uff09\n]*\uff09")
_SPACES = re.compile(r"[ \t\u3000]{2,}")
_WORDY = re.compile(r"\w")


# Markdown: what is there to be looked at and never read aloud. A block that has not ended yet goes up to the end.
_FENCE = re.compile(r"^[ \t>]*(`{3,}|~{3,}).*?(?:^[ \t>]*\1[ \t]*$|\Z)", re.DOTALL | re.MULTILINE)
_SVG = re.compile(r"^[ \t]*<svg\b.*?(?:</svg>|\Z)", re.DOTALL | re.MULTILINE | re.IGNORECASE)
_TABLE = re.compile(r"^[^\n]*\|[^\n]*\n(?=[^\n]*\|)[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$(?:\n[^\n]*\|[^\n]*)*",
                    re.MULTILINE)  # fmt: skip
_MD_HEAD = re.compile(r"^[ \t]*#{1,6}[ \t]+(.*?)[ \t#]*$", re.MULTILINE)
_MD_RULE = re.compile(r"^[ \t]*(?:[-*_][ \t]*){3,}$", re.MULTILINE)
_MD_LEAD = re.compile(r"^[ \t]*(?:>[ \t]?)*(?:(?:[-*+]|\d{1,3}[.)])[ \t]+)?(?:\[[ xX]\][ \t]+)?", re.MULTILINE)
_MD_LINK = re.compile(r"(!?)\[([^\]\n]*)\]\([^)\n]*\)")
_MD_MARK = re.compile(r"(\*\*|__|~~)(?=\S)(.+?)(?<=\S)\1|(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])|`+([^`\n]+)`+")
_HTML = re.compile(r"</?[A-Za-z][^<>\n]{0,200}>")


def drop_blocks(text: str) -> str:
    """Without fenced code (also svg and mermaid), bare <svg> drawings and tables."""
    if "```" in text or "~~~" in text:
        text = _FENCE.sub("", text)
    if "<svg" in text.lower():
        text = _SVG.sub("", text)
    return _TABLE.sub("", text) if "|" in text else text


_FENCE_LINE = re.compile(r"[ \t>]*(`{3,}|~{3,})([^`]*)")


def open_block(text: str) -> str:
    """The first line of the fenced block or <svg> that `text` ends inside of ("" = none). A reply spoken piece by piece puts
    it in front of the next piece, so `drop_blocks` also drops the rest of the block."""
    fence, rest = "", []
    for line in text.splitlines():
        if fence:
            if line.strip(" \t>") == fence:
                fence = ""
        elif m := _FENCE_LINE.fullmatch(line):
            fence = m.group(1)
        else:
            rest.append(line)
    if fence:
        return fence
    return "<svg>" if (at := [m.group(0) for m in _SVG.finditer("\n".join(rest))]) and not at[-1].lower().endswith("</svg>") else ""


def markdown_prose(text: str, *, headings: bool = True, math: str = " ") -> str:
    """The sentences of a Markdown text, line by line: no blocks (see `drop_blocks`), no markup; `math` stands for a formula."""
    text = _MATH.sub(lambda _m: math, drop_blocks(text or "")).replace("\\$", "$")
    text = _MD_RULE.sub("", _MD_HEAD.sub(r"\1" if headings else "", text))
    text = _MD_LINK.sub(lambda m: "" if m.group(1) else m.group(2), _MD_LEAD.sub("", text))
    for _ in range(2):                                        # `code` inside **bold**
        text = _MD_MARK.sub(lambda m: m.group(2) or m.group(3) or m.group(4), text)
    return "\n".join(x for x in (_SPACES.sub(" ", y).strip() for y in _HTML.sub("", text).splitlines()) if x)


def _clean_speech(text: str) -> str:
    text = _MATH.sub(" ", text).replace("\\$", "$")     # an escaped dollar is a dollar, once the formulas are out
    text = _TAG.sub(" ", text)
    text = _BRACKETS.sub(" ", text)
    text = _PARENS.sub(" ", text)
    text = _SPACES.sub(" ", text).strip()
    return text if _WORDY.search(text) else ""


def _residue(marker: str) -> re.Pattern[str] | None:
    """BRIEF13: pieces of the marker that can still sit in a subtitle after the split (a cut-off `||EN|` or
    `||E` at the end, a lone `|EN`, a run of bars). Built from the active marker, like `normalize_marker`."""
    if marker in _RESIDUE:
        return _RESIDUE[marker]
    m = re.fullmatch(r"([^\w\s]+)[ \t]*([A-Za-z0-9]+)[ \t]*([^\w\s]+)", marker.strip())
    pat = None
    if m:
        chars = set(m.group(1) + m.group(3))
        chars |= {chr(ord(c) + 0xFEE0) for c in list(chars) if 0x21 <= ord(c) <= 0x7E}
        cls = "[" + "".join(re.escape(c) for c in sorted(chars)) + "]"
        letters = [f"[{re.escape(c)}{re.escape(chr(ord(c) + 0xFEE0))}]" for c in m.group(2)]
        label = "".join(letters)
        prefix = "(?:" + "|".join("".join(letters[:i]) for i in range(len(letters), 0, -1)) + ")"
        pat = re.compile(
            rf"{cls}+[ \t]*{label}[ \t]*{cls}*"            # ||EN, |EN|, |EN
            rf"|(?<![A-Za-z0-9]){label}[ \t]*{cls}+"        # EN|, EN||
            rf"|{cls}{{2,}}"                                # a run of bars
            rf"|[ \t]*{cls}+[ \t]*{prefix}?[ \t]*$",         # cut off at the end: `||E`, `||`, `|`
            re.IGNORECASE,
        )
    _RESIDUE[marker] = pat
    return pat


_RESIDUE: dict[str, re.Pattern[str] | None] = {}


def clean_subtitle(text: str, marker: str | None = DEFAULT_MARKER) -> str:
    """The subtitle as shown: emotion tags and every leftover piece of the bilingual marker removed."""
    text = _TAG.sub(" ", text or "")
    mk = (marker or "").strip()
    if mk:
        text = text.replace(mk, " ")
        pat = _residue(mk)
        if pat is not None:
            text = pat.sub(" ", text)
    return _SPACES.sub(" ", text).strip()


def _clean_subtitle(text: str, marker: str | None = DEFAULT_MARKER) -> str:
    return clean_subtitle(text, marker)


def _langs(mono: bool | None, voice: str | None, subtitle: str | None) -> tuple[bool, str, str]:
    """LANG: (mono, voice, subtitle) for a split; unset values come from the current setting."""
    from core.language import current

    st = current().get()
    v, s = voice or st["voice"], subtitle or st["subtitle"]
    return (v == s) if mono is None else bool(mono), v, s


def split_reply(reply: Any, marker: str | None = DEFAULT_MARKER, *, mono: bool | None = None,
                voice: str | None = None, subtitle: str | None = None) -> list[dict[str, str]]:  # fmt: skip
    """[{"speech", "subtitle"}] per reply line.

    LANG: one language (voice == subtitle): each line is spoken and is its own subtitle; a stray marker and what
    follows it are dropped. Two languages: `speech <marker> subtitle`; a line without the marker is shown only
    (not spoken) when it is in the subtitle language, else spoken. No marker in the whole reply: every line is
    spoken as is, no subtitle (a monolingual persona)."""
    if not isinstance(reply, str) or not reply.strip():
        return []
    from core.language import detect

    one, v_lang, s_lang = _langs(mono, voice, subtitle)
    mk = (marker or "").strip()
    text = drop_blocks(normalize_marker(reply, mk) if mk else reply)
    bilingual = bool(mk) and mk in text
    out: list[dict[str, str]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if one:
            speech = line.split(mk, 1)[0] if mk and mk in line else line
            item = {"speech": _clean_speech(speech), "subtitle": _clean_subtitle(speech, mk)}
            if item["speech"] or item["subtitle"]:
                out.append(item)
            continue
        if bilingual and mk in line:
            speech, subtitle = line.split(mk, 1)
            subtitle = subtitle.replace(mk, " ")
        elif bilingual and _subtitle_only(line, v_lang, s_lang, detect):
            speech, subtitle = "", line
        else:
            speech, subtitle = line, ""
        item = {"speech": _clean_speech(speech), "subtitle": _clean_subtitle(subtitle, mk)}
        if item["speech"] or item["subtitle"]:
            out.append(item)
    return out


def _subtitle_only(line: str, voice: str, subtitle: str, detect: Any) -> bool:
    """LANG: a bilingual reply's line without a marker: shown only when it is in the subtitle language."""
    if subtitle == "en" and voice != "en":
        return line.isascii() or detect(line) == "en"  # the pre-LANG rule (plain ASCII = the English subtitle)
    d = detect(line)
    return d is not None and d == subtitle and d != voice


def speech_text(reply: Any, marker: str | None = DEFAULT_MARKER) -> str:
    """The text to synthesise for a whole reply (speech parts joined; empty when nothing is speakable)."""
    return " ".join(p["speech"] for p in split_reply(reply, marker) if p["speech"])


# --- V85S2: sentence units for streamed speech -------------------------------------------------------------

# A sentence ends after a fullwidth or ASCII full stop / ! / ? (Japanese needs no space after it); an ASCII "."
# only ends one when a space follows (keeps "3.14" and "e.g." whole). Pieces without a word character
# (a lone "!") are joined to the piece before.
_SENT_END = re.compile(r"(?<=[\u3002\uff01\uff1f!?\u2026])\s*|(?<=\.)\s+")


def sentences_of(speech: str) -> list[str]:
    out: list[str] = []
    for piece in _SENT_END.split(speech or ""):
        piece = piece.strip()
        if not piece:
            continue
        if out and not _WORDY.search(piece):
            out[-1] += piece
        else:
            out.append(piece)
    return out


def speech_units(delta: Any, marker: str | None = DEFAULT_MARKER) -> list[dict[str, str]]:
    """One reply.delta -> [{"speech", "subtitle"}] per sentence to synthesise, in order. The subtitle of a
    line rides on its first sentence; a subtitle-only line is one unit with empty speech (shown, not spoken)."""
    out: list[dict[str, str]] = []
    for line in split_reply(delta, marker):
        parts = sentences_of(line["speech"])
        if not parts:
            out.append({"speech": "", "subtitle": line["subtitle"]})
            continue
        for i, s in enumerate(parts):
            out.append({"speech": s, "subtitle": line["subtitle"] if i == 0 else ""})
    return out
