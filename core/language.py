"""LANG: voice language and subtitle language (two independent settings).

- voice     the language she speaks (TTS) and the main text of every reply
- subtitle  the language shown on screen (call slip, /ui subtitles)

Each is one of `zh` (Chinese), `en` (English), `ja` (Japanese); both default to `zh`. A change applies from the next
reply (every turn asks `current()`), no restart. The app (Settings > Voice) keeps the setting in UserDefaults and
pushes it here (POST /settings/language) at start, on every change and when the hub stream reconnects; the core
keeps the last value in `<state_dir>/language.json`, so a restarted core (or a run without the app) keeps it.

Replies: same language = one plain text, no marker, the subtitle is the spoken text. Different languages = one
model call writes `[emotion] <voice text> <marker> <subtitle text>` (the marker is the persona's own separator;
the core and the page split on it and never show it). Fixed lines (`[tag] text <marker> text`, any languages) are
re-cut for the current pair by `localize_line`: a part already in the wanted language is kept, a missing one is
translated once by the dialogue model and cached in `<state_dir>/line_translations.json` (warmed in the
background after a change). Without a translator a missing part falls back to the line as written.

Generic: no persona names, no voice model names. The TTS layer receives the voice language as a plain parameter.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

CODES = ("zh", "en", "ja")
DEFAULT = "zh"
NAMES = {"zh": "Simplified Chinese (Mandarin)", "en": "English", "ja": "Japanese"}
FALLBACK_MARKER = "||EN||"
TRANSLATE_TIMEOUT_S = 8.0

_KANA = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f]")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN = re.compile(r"[A-Za-z]")
_TAG = re.compile(r"\[[A-Za-z_]{1,20}\]")
_LEAD_TAG = re.compile(r"^\s*(\[[A-Za-z_]{1,20}\])\s*")
_NUM = re.compile(r"\d{1,2}:\d{2}|\d+")
_PLACE = re.compile(r"\{n(\d+)\}")


def code_of(value: Any) -> str | None:
    """`zh` / `en` / `ja` from a code or a loose name ("Chinese", "ja-JP", "English"); None if unknown."""
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    if v in CODES:
        return v
    if v.startswith(("zh", "cmn", "chinese", "mandarin")):
        return "zh"
    if v.startswith(("en", "english")):
        return "en"
    if v.startswith(("ja", "jp", "japanese")):
        return "ja"
    return None


def detect(text: str) -> str | None:
    """Rough script check: kana = ja, Han without kana = zh, Latin = en; None = nothing to tell."""
    t = _TAG.sub(" ", text or "")
    if _KANA.search(t):
        return "ja"
    if _HAN.search(t):
        return "zh"
    if _LATIN.search(t):
        return "en"
    return None


# --- the setting -------------------------------------------------------------------------------------------

class LanguagePrefs:
    """The two settings, thread-safe, persisted as JSON. `on_change(dict)` runs after a real change."""

    def __init__(self, path: str | Path | None = None, *, voice: str = DEFAULT, subtitle: str = DEFAULT) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self.voice, self.subtitle = voice, subtitle
        self.on_change: list[Callable[[dict[str, Any]], Any]] = []
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            self.voice = code_of(data.get("voice")) or self.voice
            self.subtitle = code_of(data.get("subtitle")) or self.subtitle

    def get(self) -> dict[str, Any]:
        with self._lock:
            v, s = self.voice, self.subtitle
        return {"voice": v, "subtitle": s, "mono": v == s, "voice_name": NAMES[v], "subtitle_name": NAMES[s],
                "options": list(CODES)}  # fmt: skip

    @property
    def mono(self) -> bool:
        return self.voice == self.subtitle

    def set(self, voice: Any = None, subtitle: Any = None) -> tuple[bool, dict[str, Any]]:
        """Change one or both. Returns (changed, state). Unknown values raise ValueError."""
        v = code_of(voice) if voice is not None else None
        s = code_of(subtitle) if subtitle is not None else None
        if (voice is not None and v is None) or (subtitle is not None and s is None):
            raise ValueError("language must be one of zh, en, ja")
        with self._lock:
            old = (self.voice, self.subtitle)
            self.voice, self.subtitle = v or self.voice, s or self.subtitle
            changed = old != (self.voice, self.subtitle)
            if changed and self.path is not None:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = self.path.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"voice": self.voice, "subtitle": self.subtitle}), encoding="utf-8")
                    tmp.replace(self.path)
                except OSError:
                    pass
        state = self.get()
        if changed:
            for fn in list(self.on_change):
                try:
                    fn(state)
                except Exception:  # noqa: BLE001 - a listener never fails the setting
                    pass
        return changed, state


_PREFS = LanguagePrefs()


def current() -> LanguagePrefs:
    return _PREFS


def configure(path: str | Path | None) -> LanguagePrefs:
    """The process-wide setting, stored at `path` (the core calls this once at start)."""
    global _PREFS
    _PREFS = LanguagePrefs(path)
    _LINES.configure(Path(path).with_name("line_translations.json") if path else None)
    return _PREFS


def reset_for_tests(voice: str = DEFAULT, subtitle: str = DEFAULT) -> LanguagePrefs:
    global _PREFS
    _PREFS = LanguagePrefs(None, voice=voice, subtitle=subtitle)
    _LINES.configure(None)
    _LINES.translator = None
    return _PREFS


# --- persona / prompt --------------------------------------------------------------------------------------

def speech_part(text: str, marker: str | None) -> str:
    """The text before the marker on every line (the whole line when it has none)."""
    if not marker or marker not in (text or ""):
        return text
    from core.dialogue.loop import normalize_marker

    lines = []
    for line in normalize_marker(text, marker).splitlines():
        lines.append(line.split(marker, 1)[0].rstrip())
    return "\n".join(lines)


def localize_persona(persona: Any, prefs: LanguagePrefs | None = None, fallback_marker: str | None = None) -> Any:
    """The persona with this turn's languages: reply_language = the voice language; a subtitle marker and
    subtitle language only when the subtitle differs (else one plain language and the examples cut to their
    first part, so no marker is shown to the model)."""
    p = prefs or current()
    st = p.get()
    if not hasattr(persona, "reply_language"):
        return persona
    marker = getattr(persona, "subtitle_marker", None) or fallback_marker or FALLBACK_MARKER
    changes: dict[str, Any] = {"reply_language": st["voice_name"]}
    if st["mono"]:
        changes.update(subtitle_marker=None, subtitle_language=None)
        examples = getattr(persona, "examples", None)
        old_marker = getattr(persona, "subtitle_marker", None)
        if examples and old_marker:
            changes["examples"] = tuple(replace(e, reply=speech_part(e.reply, old_marker)) for e in examples)
    else:
        changes.update(subtitle_marker=marker, subtitle_language=st["subtitle_name"])
    if hasattr(persona, "single_language"):
        changes["single_language"] = st["mono"]
    try:
        return replace(persona, **changes)
    except (TypeError, ValueError):
        return persona


def persona_source(source: Callable[[], Any], prefs_fn: Callable[[], LanguagePrefs] = current,
                   fallback_marker: str | None = None) -> Callable[[], Any]:  # fmt: skip
    """A persona source (e.g. PluginManager.active_persona) that applies the current languages on each call."""

    def active() -> Any:
        return localize_persona(source(), prefs_fn(), fallback_marker)

    return active


def note_language_rule(prefs: LanguagePrefs | None = None) -> str:
    """One sentence for event / call notes: which languages to use."""
    st = (prefs or current()).get()
    if st["mono"]:
        return f"Speak in {st['voice_name']} only, no subtitle line."
    return f"Speak in {st['voice_name']}, with the {st['subtitle_name']} subtitle after the marker as usual."


# --- fixed lines -------------------------------------------------------------------------------------------

def _template(text: str) -> tuple[str, list[str]]:
    nums: list[str] = []

    def sub(m: re.Match[str]) -> str:
        nums.append(m.group(0))
        return "{n%d}" % (len(nums) - 1)

    return _NUM.sub(sub, text), nums


def _fill(text: str, nums: list[str]) -> str:
    return _PLACE.sub(lambda m: nums[int(m.group(1))] if int(m.group(1)) < len(nums) else "", text)


class LineTranslations:
    """Cache of fixed-line translations: (source text with numbers as {n0}.., language) -> text."""

    def __init__(self) -> None:
        self.path: Path | None = None
        self.cache: dict[str, str] = {}
        self.translator: Callable[[str, str], str | None] | None = None
        self._lock = threading.Lock()

    def configure(self, path: Path | None) -> None:
        with self._lock:
            self.path, self.cache = path, {}
            if path is not None and path.is_file():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        self.cache = {str(k): str(v) for k, v in data.items() if isinstance(v, str)}
                except (OSError, ValueError):
                    pass

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.cache, ensure_ascii=True, indent=0), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def get(self, source: str, lang: str, *, allow_call: bool = True) -> str | None:
        tpl, nums = _template(source.strip())
        key = f"{lang}\t{tpl}"
        with self._lock:
            hit = self.cache.get(key)
        if hit is None and allow_call and self.translator is not None:
            try:
                out = self.translator(tpl, lang)
            except Exception:  # noqa: BLE001 - no translation = the line as written
                out = None
            out = _clean_translation(out, tpl)
            if out and detect(out) in (lang, None):
                with self._lock:
                    self.cache[key] = out
                    self._save()
                hit = out
        return _fill(hit, nums) if hit else None


def _clean_translation(out: Any, source: str) -> str | None:
    if not isinstance(out, str):
        return None
    t = out.strip().strip('"').strip()
    t = _TAG.sub(" ", t)
    t = re.sub(r"[ \t]{2,}", " ", t).strip()
    if not t or len(t) > max(400, len(source) * 6) or "\n" in t:
        return None
    if set(_PLACE.findall(t)) != set(_PLACE.findall(source)):
        return None
    return t


_LINES = LineTranslations()


def line_cache() -> LineTranslations:
    return _LINES


def set_translator(fn: Callable[[str, str], str | None] | None) -> None:
    _LINES.translator = fn


def llm_translator(client: Any, timeout_s: float = TRANSLATE_TIMEOUT_S) -> Callable[[str, str], str | None]:
    """A translator for fixed lines backed by any client with `complete(messages, json_mode=, max_tokens=)`."""
    from core.llm.base import ChatMessage

    def translate(text: str, lang: str) -> str | None:
        msgs = [ChatMessage("system", "You translate one short spoken line for a voice assistant. Output only the "
                                      "translation on one line: no quotes, no notes, no emotion tags. Keep every "
                                      "placeholder like {n0} and any LaTeX between \\( and \\) exactly as it is. "
                                      "Never add a name."),
                ChatMessage("user", f"Translate into {NAMES[lang]}:\n{text}")]  # fmt: skip
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                cap = max(200, min(800, 2 * len(text)))   # a whole answer may come here, not only a fixed line
                box["out"] = client.complete(msgs, json_mode=False, max_tokens=cap, temperature=0.0).text
            except Exception as exc:  # noqa: BLE001
                box["err"] = type(exc).__name__

        t = threading.Thread(target=run, daemon=True, name="line-translate")
        t.start()
        t.join(timeout_s)
        return box.get("out")

    return translate


def _parts(line: str, marker: str | None) -> tuple[str, str, str | None]:
    """`[tag] a <marker> b` -> ("[tag]", "a", "b"); no marker -> ("[tag]", "a", None)."""
    m = _LEAD_TAG.match(line)
    tag = m.group(1) if m else ""
    body = line[m.end():] if m else line
    if marker and marker in body:
        a, b = body.split(marker, 1)
        return tag, _TAG.sub(" ", a).strip(), _TAG.sub(" ", b.replace(marker, " ")).strip()
    return tag, body.strip(), None


def _pick(lang: str, parts: Iterable[str], source: str, allow_call: bool) -> str | None:
    for p in parts:
        if p and detect(p) == lang:
            return p
    return _LINES.get(source, lang, allow_call=allow_call) if source else None


def localize_line(text: str, marker: str | None = None, prefs: LanguagePrefs | None = None, *,
                  allow_call: bool = True) -> str:  # fmt: skip
    """A fixed line re-cut for the current pair. Lines already right are returned unchanged."""
    if not isinstance(text, str) or not text.strip():
        return text
    from core.dialogue.loop import normalize_marker

    st = (prefs or current()).get()
    v, s = st["voice"], st["subtitle"]
    mk = (marker or FALLBACK_MARKER).strip()
    raw = normalize_marker(text, mk)
    out: list[str] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        tag, a, b = _parts(line, mk)
        if detect(a) in (v, None) and ((v == s and b is None) or (v != s and b is not None and detect(b) in (s, None))):
            out.append(line.strip())  # already right: kept as written
            continue
        parts = [x for x in (a, b) if x]
        # translate from the English part when there is one (most reliable), else the first part
        source = next((x for x in parts if detect(x) == "en"), parts[0] if parts else "")
        speech = _pick(v, parts, source, allow_call) or a or (b or "")
        if v == s:
            out.append(f"{tag} {speech}".strip())
            continue
        sub = _pick(s, parts, source, allow_call)
        if sub is None:
            sub = b if b and b != speech else speech
        out.append(f"{tag} {speech} {mk} {sub}".strip())
    return "\n".join(out)


def _sure(text: str) -> str | None:
    """`detect`, but only when the script makes it clear (a short kanji-only line may be Japanese)."""
    t = _TAG.sub(" ", text or "")
    lang = detect(t)
    if lang == "zh" and len(_HAN.findall(t)) < 6:
        return None
    return lang


def _no_stray_places(out: Any, source: str) -> str | None:
    """LANG2: the translator is told to keep placeholders like {n0}; for a model sentence (no placeholders) it
    sometimes invents them, and TTS would read them out. Placeholders not in the source are dropped."""
    if not isinstance(out, str):
        return None
    keep = set(_PLACE.findall(source))
    t = _PLACE.sub(lambda m: m.group(0) if m.group(1) in keep else "", out)
    return re.sub(r"[ \t]{2,}", " ", t).strip() or None


def fix_unit(speech: str, subtitle: str, prefs: LanguagePrefs | None = None,
             translate: Callable[[str, str], str | None] | None = None) -> tuple[str, str]:  # fmt: skip
    """LANG safety net for one spoken sentence of a model reply: a weak model sometimes answers in the
    user's language. A part clearly in the wrong language is translated (the subtitle reuses the original
    when that is already in the subtitle language). Anything uncertain, or a failed call, is kept as is."""
    st = (prefs or current()).get()
    v, s = st["voice"], st["subtitle"]
    raw_fn = translate if translate is not None else _LINES.translator
    if raw_fn is None or not isinstance(speech, str) or not speech.strip():
        return speech, subtitle

    def fn(text: str, lang: str) -> str | None:
        return _no_stray_places(raw_fn(text, lang), text)
    sp, sb = _sure(speech), (_sure(subtitle) if subtitle else None)
    new_speech, new_sub = speech, subtitle
    if sp is not None and sp != v:
        if not subtitle or (sb is not None and sb != s):
            new_sub = speech if sp == s else (fn(speech, s) or subtitle)
        new_speech = (fn(speech, v) or "").strip() or speech
    elif subtitle and sb is not None and sb != s:
        new_sub = speech if sp == s else (fn(subtitle, s) or subtitle)
    if v == s:
        new_sub = new_speech if subtitle else new_sub
    return new_speech.strip(), (new_sub or "").strip()


def missing_subtitle(speech: str, prefs: LanguagePrefs | None = None,
                     translate: Callable[[str, str], str | None] | None = None) -> str:  # fmt: skip
    """The subtitle for a model reply that came without one although the two languages differ; "" when it needs none (one
    language, or words that are not in the voice language) or cannot be had. Without it the page shows the voice language."""
    st = (prefs or current()).get()
    fn = translate if translate is not None else _LINES.translator
    if st["mono"] or fn is None or detect(speech) != st["voice"]:
        return ""
    try:
        out = _no_stray_places(fn(" ".join(speech.split()), st["subtitle"]), speech)
    except Exception:  # noqa: BLE001 - the reply as written
        return ""
    out = " ".join((out or "").split())
    return out if detect(out) == st["subtitle"] else ""


_CJK_END = re.compile("[{}-{}{}-{}]$".format(*map(chr, (0x3000, 0x303F, 0xFF01, 0xFF60))))   # CJK / fullwidth punctuation


def join_text(parts: Iterable[str], marker: str | None = None) -> str:
    """Reply pieces as one text. Chinese and Japanese put no space after a full stop; two pieces that each carry a subtitle
    stay on lines of their own, or the second one's speech would be read as part of the first one's subtitle."""
    out = ""
    for p in parts:
        gap = "" if not out or _CJK_END.search(out) else " "
        if marker and marker in out and marker in p:
            gap = "\n"
        out += gap + p
    return out


def warm_lines(lines: Iterable[str], marker: str | None = None, prefs: LanguagePrefs | None = None,
               log: Callable[[str], Any] | None = None) -> threading.Thread | None:  # fmt: skip
    """Translate the given fixed lines for the current pair in the background (fills the cache)."""
    items = [x for x in lines if isinstance(x, str) and x.strip()]
    if not items or _LINES.translator is None:
        return None

    def run() -> None:
        n = 0
        for x in items:
            try:
                localize_line(x, marker, prefs)
                n += 1
            except Exception:  # noqa: BLE001
                pass
        if log is not None:
            log(f"lang: fixed lines ready for {(prefs or current()).get()['voice']}/"
                f"{(prefs or current()).get()['subtitle']} ({n})")

    t = threading.Thread(target=run, daemon=True, name="line-warm")
    t.start()
    return t
