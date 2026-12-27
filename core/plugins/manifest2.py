"""`plugin.yaml` of format 2: a data-only package (persona, voice, look, sounds, identity, requests).

    format: 2
    id: com.example.companion
    name: Example
    version: 1.0.0
    min_core: 0.9.0
    distribution: shareable            # private = never offered by a catalog
    languages: {reply: en-GB}
    persona: {system: persona/system.md, examples: persona/examples.yaml, lines: persona/lines.yaml, applies_to: [chat, calls]}
    voice: {provider: fish, voice_id: abc123, fallback: core}
    sounds: {ringtone: sounds/ring.mp3}
    look: {kind: orrery, theme: theme/theme.yaml, call_skin: look/call.png, images: {portrait: look/a.png}}
    identity: {assistant_name: Example, caller_name: Example, input_hint: Ask me anything}
    requests: [calls, idle_opener]
    shell:                             # an interface of its own (core/plugins/shell.py); only in a private package
      script: shell/shell.js
      style: shell/shell.css
      html: shell/shell.html
      boot: shell/logo.png             # the image of a start screen
      live2d: {model: shell/model/a.model3.json, fallback: shell/a.png}
      phone: {wallpapers: shell/wallpapers, ringtones: sounds}
      theme: shell/theme.yaml          # the keys of core/plugins/theme.py, for the whole window

Every key is listed here and any other is refused, so a manifest cannot name a tool, a permission tier, a route, a command,
a key or an address. A path points to a file of the package, and its content must be of the kind its place asks for.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import Field, ValidationError, field_validator

from core.plugins.loader import (EMOTION_TAGS, GENERIC_LINES, ManifestBase, PluginError, PluginPersona, PluginVoice,
                                 _examples, _lines, _read_text, _read_yaml, _Strict, check_core)
from core.plugins.theme import ThemeError, sanitize_theme

MAX_ASSETS = 32
AUDIO = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".wav": "audio/wav"}
IMAGE = {".png": "image/png", ".webp": "image/webp"}
MEDIA = {**AUDIO, **IMAGE}

_KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_ADDRESS = re.compile(r"://|^\s*(?:file|data|javascript|https?|mailto):|\bwww\.", re.IGNORECASE)


def _path(value: str, suffixes: Any) -> str:
    p = PurePosixPath(value)
    if (not value or len(value) > 200 or "\\" in value or "\0" in value or p.is_absolute() or p.as_posix() != value
            or any(part in ("..", ".") or part.startswith(".") for part in p.parts)):  # fmt: skip
        raise ValueError("must be a path inside the package")
    if p.suffix.lower() not in suffixes:
        raise ValueError("file type must be one of " + ", ".join(sorted(suffixes)))
    return value


def _words(value: str) -> str:
    if any(ord(c) < 32 or ord(c) == 127 for c in value) or not value.strip():
        raise ValueError("must be one line of text")
    return value.strip()


class PersonaPart(_Strict):
    system: str
    examples: str | None = None
    lines: str | None = None
    applies_to: list[Literal["chat", "calls"]] = Field(default_factory=lambda: ["chat", "calls"], min_length=1, max_length=2)

    _md = field_validator("system")(classmethod(lambda cls, v: _path(v, {".md"})))
    _yaml = field_validator("examples", "lines")(classmethod(lambda cls, v: v if v is None else _path(v, {".yaml"})))


class VoicePart(_Strict):
    """A provider this core does not know is no error: the core voice speaks then."""

    provider: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    voice_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,99}$")
    fallback: Literal["core"] = "core"


class LookPart(_Strict):
    kind: Literal["orrery", "sprites", "live2d"] = "orrery"
    theme: str | None = None
    call_skin: str | None = None
    images: dict[str, str] = Field(default_factory=dict, max_length=MAX_ASSETS)

    _yaml = field_validator("theme")(classmethod(lambda cls, v: v if v is None else _path(v, {".yaml"})))
    _img = field_validator("call_skin")(classmethod(lambda cls, v: v if v is None else _path(v, IMAGE)))

    @field_validator("images")
    @classmethod
    def _images(cls, v: dict[str, str]) -> dict[str, str]:
        return _assets(v, IMAGE)


class IdentityPart(_Strict):
    assistant_name: str | None = Field(None, max_length=60)
    caller_name: str | None = Field(None, max_length=60)
    input_hint: str | None = Field(None, max_length=120)

    _text = field_validator("assistant_name", "caller_name", "input_hint")(classmethod(lambda cls, v: v if v is None else _words(v)))


def _assets(v: dict[str, str], suffixes: Any) -> dict[str, str]:
    for key, path in v.items():
        if not _KEY.match(key):
            raise ValueError("asset keys are lowercase words")
        _path(path, suffixes)
    return v


def _folder(value: str) -> str:
    return _path(value, {""})


class ShellLive2D(_Strict):
    model: str
    fallback: str | None = None

    _model = field_validator("model")(classmethod(lambda cls, v: _path(v, {".json"})))
    _img = field_validator("fallback")(classmethod(lambda cls, v: v if v is None else _path(v, IMAGE)))


class ShellPhone(_Strict):
    wallpapers: str
    ringtones: str

    _dirs = field_validator("wallpapers", "ringtones")(classmethod(lambda cls, v: _folder(v)))


class ShellPart(_Strict):
    script: str
    style: str
    html: str | None = None
    boot: str | None = None
    live2d: ShellLive2D | None = None
    phone: ShellPhone | None = None
    theme: str | None = None

    _js = field_validator("script")(classmethod(lambda cls, v: _path(v, {".js"})))
    _css = field_validator("style")(classmethod(lambda cls, v: _path(v, {".css"})))
    _html = field_validator("html")(classmethod(lambda cls, v: v if v is None else _path(v, {".html"})))
    _img = field_validator("boot")(classmethod(lambda cls, v: v if v is None else _path(v, IMAGE)))
    _yaml = field_validator("theme")(classmethod(lambda cls, v: v if v is None else _path(v, {".yaml"})))


class Manifest2(ManifestBase):
    format: Literal[2]
    distribution: Literal["private", "shareable"]
    persona: PersonaPart
    voice: VoicePart | None = None
    sounds: dict[str, str] = Field(default_factory=dict, max_length=MAX_ASSETS)
    look: LookPart = Field(default_factory=LookPart)
    identity: IdentityPart = Field(default_factory=IdentityPart)
    requests: list[Literal["calls", "idle_opener"]] = Field(default_factory=list, max_length=2)
    shell: ShellPart | None = None

    @field_validator("sounds")
    @classmethod
    def _sounds(cls, v: dict[str, str]) -> dict[str, str]:
        return _assets(v, AUDIO)


def _strings(value: Any) -> Any:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def media_ok(path: Path) -> bool:
    """The first bytes are those of the type the name says."""
    try:
        with path.open("rb") as f:
            head = f.read(12)
    except OSError:
        return False
    return {".png": head.startswith(b"\x89PNG\r\n\x1a\n"), ".webp": head[:4] == b"RIFF" and head[8:12] == b"WEBP",
            ".wav": head[:4] == b"RIFF" and head[8:12] == b"WAVE", ".m4a": head[4:8] == b"ftyp",
            ".mp3": head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0),
            }.get(path.suffix.lower(), False)  # fmt: skip


def _shell(root: Path, m: Manifest2) -> dict[str, Any]:
    """The checked interface: paths in the package, and the colours of its theme."""
    if m.shell is None:
        return {}
    if m.distribution != "private":
        raise PluginError("plugin.yaml: shell: only a private package may bring an interface")
    s = m.shell.model_dump(exclude_none=True)
    live, phone = s.get("live2d", {}), s.get("phone", {})
    for rel in (s["script"], s["style"], s.get("html"), s.get("boot"), live.get("model"), live.get("fallback")):
        if rel and not (root / rel).is_file():
            raise PluginError(f"plugin.yaml: shell: {rel} is missing")
    for rel in phone.values():
        if not (root / rel).is_dir():
            raise PluginError(f"plugin.yaml: shell: the folder {rel} is missing")
    if "theme" in s:
        try:
            s["theme"] = sanitize_theme(_read_yaml(root / s["theme"], s["theme"]))[0]
        except ThemeError as exc:
            raise PluginError(str(exc)) from None
    return s


def load(root: Path, raw: dict[str, Any]) -> PluginPersona:
    """The checked package. Raises PluginError. The caller has checked the files (types, symlinks, size)."""
    if any(_ADDRESS.search(s) for s in _strings(raw)):
        raise PluginError("plugin.yaml: addresses are not allowed in a manifest")
    try:
        m = Manifest2.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(x) for x in first.get("loc", ())) or "plugin.yaml"
        raise PluginError(f"plugin.yaml: {where}: {first.get('msg')}") from None
    check_core(m)
    bilingual = m.languages.subtitle is not None
    if bilingual and not m.subtitle_marker:
        raise PluginError("plugin.yaml: subtitle_marker is required when languages.subtitle is set")
    system = _read_text(root / m.persona.system, m.persona.system).strip()
    if not system:
        raise PluginError(f"{m.persona.system} is empty")
    lines = {k: tuple(v) for k, v in GENERIC_LINES.items()}
    if m.persona.lines:
        lines = _lines(_read_yaml(root / m.persona.lines, m.persona.lines), m.subtitle_marker, bilingual, checked=True)
    examples = _examples(_read_yaml(root / m.persona.examples, m.persona.examples), extended=True) if m.persona.examples else ()
    if any(e.should_speak and not e.reply.startswith(tuple(f"[{t}]" for t in EMOTION_TAGS)) for e in examples):
        raise PluginError(f"{m.persona.examples}: each spoken reply starts with one of [" + "], [".join(EMOTION_TAGS) + "]")
    theme: tuple[dict[str, str], dict[str, str]] = ({}, {})
    if m.look.theme:
        try:
            theme = sanitize_theme(_read_yaml(root / m.look.theme, m.look.theme))
        except ThemeError as exc:
            raise PluginError(str(exc)) from None
    assets = {f"sound.{k}": v for k, v in m.sounds.items()} | {f"look.{k}": v for k, v in m.look.images.items()}
    if m.look.call_skin:
        assets["look.call_skin"] = m.look.call_skin
    for key, rel in assets.items():
        if not (root / rel).is_file():
            raise PluginError(f"plugin.yaml: {key}: {rel} is missing")
        if not media_ok(root / rel):
            raise PluginError(f"plugin.yaml: {key}: {rel} is not a {Path(rel).suffix[1:]} file")
    return PluginPersona(
        m.id, m.name, "plugin", system, m.languages.reply, examples, lines, m.subtitle_marker, m.languages.subtitle, root,
        m.version, theme[0], theme[1], m.look.kind, format=2, distribution=m.distribution,
        applies_to=tuple(m.persona.applies_to), voice=PluginVoice(m.voice.provider, m.voice.voice_id) if m.voice else None,
        assets=assets, identity={k: v for k, v in m.identity.model_dump().items() if v}, requests=tuple(m.requests),
        authors=tuple(m.authors), content_rating=m.content_rating, shell=_shell(root, m))  # fmt: skip

