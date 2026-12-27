"""Plugin loading, validation and switching (spec v0.8.2 B.2, B.3, B.6, B.7 and C.2).

A plugin is a data-only folder `<plugins_dir>/<id>/` (default plugins_dir:
`~/Library/Application Support/Amadeus/plugins`). Before a plugin is used the loader checks:

- `plugin.yaml` against a strict schema (unknown keys rejected; no `user_name`);
- every file type (yaml, md, png, webp, json, moc3, m4a, wav, css, plus `LICENSE.txt`); no symlinks;
- the total size (cap 200 MB);
- `persona/system.md` (required), `persona/lines.yaml` (required keys, each a list of variants),
  `persona/examples.yaml` (optional few-shots).

That is format 1. A format 2 package (core/plugins/manifest2.py) names its files in the manifest and may also bring a
voice, sounds, images and names, and may ask for calls and the idle opener (core/plugins/state.py: asked, granted by the
user, switched on in the core). An executable is refused by name and by its first bytes. Only a private format 2 package may
bring page code, in `shell/`, for the interface it declares; it is served only while the user has chosen it
(core/plugins/shell.py).

The core exposes the persona text (`system.md` + examples), the fixed lines and the plugin's
`subtitle_marker`. With no plugin, or an invalid one, the core is a neutral tutor with generic fixed lines (or the
persona folder `paths.persona_dir`, when one is set). The loader only reads the plugin folder: switching
never touches memory, agenda, study history, audit logs or lock state. A switch applies at the next idle
moment (never during a turn, a confirm card, a call or a lock card). Plugin text is persona instructions
only: it cannot register tools or change tiers (nothing here touches core/tools).
"""

from __future__ import annotations

import random
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from core import lines as core_lines
from core.persona import FewShot, FewShotReply, Persona, PersonaMeta, load_persona
from core.plugins.state import PART_OF, PluginStore

CORE_VERSION = "0.9.0"
FORMATS = (1, 2)
MAX_TOTAL_BYTES = 200 * 1024 * 1024
MAX_TEXT_BYTES = 256 * 1024          # system.md, lines.yaml, examples.yaml, plugin.yaml each
ALLOWED_SUFFIXES = frozenset({".yaml", ".md", ".png", ".webp", ".json", ".moc3", ".m4a", ".wav", ".mp3", ".css"})
SHELL_SUFFIXES = frozenset({".js", ".html", ".woff2"})     # only in `shell/` of a package that declares a `shell`
# ELF, Mach-O (thin, both byte orders, and universal), a Windows program, a script
EXECUTABLE = (b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
              b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"MZ", b"#!")  # fmt: skip
EMOTION_TAGS = ("neutral", "anger", "disgust", "fear", "joy", "smirk", "sadness", "surprise", "shy")
ALLOWED_NAMES = frozenset({"LICENSE.txt"})
IGNORED_NAMES = frozenset({".DS_Store"})
LINE_KEYS = ("core_offline", "call_answer_ack", "lock_started", "lock_ended", "sleep_call", "idle_open",
             "memory_saved", "memory_forgotten")  # fmt: skip
DEFAULT_PLUGINS_DIR = "~/Library/Application Support/Amadeus/plugins"
LANGUAGE_PLACEHOLDER = "{reply_language}"

_ID = re.compile(r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9_-]*)+$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")

# Generic fixed lines for the no-plugin default: plain English, no character, no catchphrase.
GENERIC_LINES: dict[str, list[str]] = {
    "core_offline": ["[neutral] The core is not answering right now. Try again in a moment."],
    "call_answer_ack": ["[neutral] I'm here."],
    "lock_started": ["[neutral] The study lock has started."],
    "lock_ended": ["[happy] The study lock has ended. Well done."],
    "sleep_call": ["[neutral] It is late. Time to rest."],
    "idle_open": ["[neutral] Hello again."],
    "memory_saved": ["[neutral] Noted."],
    "memory_forgotten": ["[neutral] Forgotten."],
}
GENERIC_PERSONA = ("You are a calm, clear tutor and study assistant on the user's Mac. Explain step by step, say plainly when you "
                   "are not sure, and keep to the question. You play no character. Reply in {reply_language}.")  # fmt: skip


class PluginError(ValueError):
    """An invalid plugin (the message says why; it never contains file contents)."""


# --- manifest ----------------------------------------------------------------------------------------

class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Languages(_Strict):
    reply: str = Field(min_length=2, max_length=16)
    subtitle: str | None = Field(None, min_length=2, max_length=16)


class ManifestBase(_Strict):
    """What `plugin.yaml` has in both formats (B.3). Strict: unknown keys are rejected. `subtitle_marker` is the plugin's
    own subtitle separator (B.6), e.g. "||EN||"; required when `languages.subtitle` is set."""

    id: str
    name: str = Field(min_length=1, max_length=80)
    version: str
    min_core: str
    authors: list[str] = Field(default_factory=list)
    languages: Languages
    content_rating: Literal["general", "teen", "mature"] = "general"
    subtitle_marker: str | None = Field(None, min_length=1, max_length=16)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID.match(v) or len(v) > 100:
            raise ValueError("id must be reverse-DNS, lowercase (e.g. com.example.default)")
        return v

    @field_validator("version", "min_core")
    @classmethod
    def _semver(cls, v: str) -> str:
        if not _VERSION.match(str(v)):
            raise ValueError("must look like 1.2.3")
        return str(v)


class PluginManifest(ManifestBase):
    """Format 1: the files have fixed places."""

    format: Literal[1]


def check_core(m: ManifestBase) -> None:
    if _ver(m.min_core) > _ver(CORE_VERSION):
        raise PluginError(f"plugin needs core {m.min_core} (this core is {CORE_VERSION})")


def _languages() -> dict[str, Any]:
    """LANG: the current voice / subtitle language for the page (GET /dialogue/plugins, SSE plugin_changed)."""
    from core.language import current

    st = current().get()
    return {"voice": st["voice"], "subtitle": st["subtitle"], "mono": st["mono"]}


def _ver(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


# --- persona ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Example:
    user: str
    reply: str
    situation: str = ""         # format 2: when it happened (the proactive prompt shows it)
    should_speak: bool = True   # format 2: False = an event the companion stays silent about; never shown in a chat


@dataclass(frozen=True)
class PluginVoice:
    provider: str
    voice_id: str


@dataclass(frozen=True)
class PluginPersona:
    """What the core uses from a plugin (or from the default persona)."""

    id: str
    name: str
    source: Literal["plugin", "default"]
    system_template: str
    reply_language: str
    examples: tuple[Example, ...] = ()
    lines: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    subtitle_marker: str | None = None
    subtitle_language: str | None = None
    directory: Path | None = None
    # UI84S1 (B.4, B.5): checked theme values (only what the plugin sets) and the look type.
    version: str = CORE_VERSION
    theme: Mapping[str, str] = field(default_factory=dict)
    theme_dark: Mapping[str, str] = field(default_factory=dict)
    look: str = "orrery"
    # LANG: True = voice and subtitle language are the same this turn (one plain language, no marker)
    single_language: bool = False
    # format 2 (core/plugins/manifest2.py)
    format: int = 1
    distribution: str = "private"
    applies_to: tuple[str, ...] = ("chat", "calls")
    voice: PluginVoice | None = None
    assets: Mapping[str, str] = field(default_factory=dict)      # "sound.<key>", "look.<key>" -> file in the package
    identity: Mapping[str, str] = field(default_factory=dict)
    requests: tuple[str, ...] = ()
    authors: tuple[str, ...] = ()
    content_rating: str = "general"
    shell: Mapping[str, Any] = field(default_factory=dict)       # the interface it brings, {} = none (core/plugins/shell.py)

    def capabilities(self) -> tuple[str, ...]:
        """What the plugin asks for: its `requests`, and the Fish Audio module when its voice is one of Fish."""
        return (*self.requests, *(("fish_tts",) if self.voice is not None and self.voice.provider == "fish" else ()))

    def for_pipeline(self) -> Persona:
        """The persona as the proactive prompt takes it (core/context.py)."""
        shots = [FewShot(id=f"example-{i}", topic="", situation=e.situation, input=e.user,
                         reply=FewShotReply(should_speak=e.should_speak, message=e.reply))
                 for i, e in enumerate(self.examples)]  # fmt: skip
        meta = PersonaMeta(name=self.id, assistant_name=self.identity.get("assistant_name") or self.name,
                           emotion_tags=list(EMOTION_TAGS), reply_language=self.reply_language)  # fmt: skip
        return Persona(meta=meta, system_prompt_template=self.system_template, few_shots=shots,
                       directory=self.directory or Path("."))  # fmt: skip

    def theme_info(self) -> dict[str, Any]:
        """Theme variables for the page: the default edition with this plugin's values on top."""
        from core.plugins.theme import css_vars

        dark = {f"--{k}": v for k, v in self.theme_dark.items()}
        return {"vars": css_vars(dict(self.theme)), "dark": dark, "look": {"type": self.look}}

    def system_prompt(self, reply_language: str | None = None) -> str:
        return self.system_template.replace(LANGUAGE_PLACEHOLDER, reply_language or self.reply_language).strip()

    def persona_text(self, reply_language: str | None = None, few_shot_limit: int | None = 2) -> str:
        """The persona block: system.md, then a few examples (tone only)."""
        text = self.system_prompt(reply_language)
        shots = tuple(e for e in self.examples if e.should_speak)[:few_shot_limit]
        if shots:
            text += "\n\n## Examples (tone only)\n" + "\n".join(f"User: {e.user}\nYou: {e.reply}" for e in shots)
        return text

    def line(self, key: str, rng: random.Random | None = None) -> str | None:
        """One random variant of a fixed line, or None for an unknown key."""
        variants = self.lines.get(key)
        if not variants:
            return None
        return (rng or random).choice(list(variants))

    def info(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "source": self.source, "reply_language": self.reply_language,
                "subtitle_language": self.subtitle_language, "subtitle_marker": self.subtitle_marker}  # fmt: skip


# --- validation -----------------------------------------------------------------------------------------

def _read_text(path: Path, what: str) -> str:
    if not path.is_file() or path.is_symlink():
        raise PluginError(f"{what} is missing")
    if path.stat().st_size > MAX_TEXT_BYTES:
        raise PluginError(f"{what} is larger than {MAX_TEXT_BYTES // 1024} KB")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PluginError(f"{what} is not UTF-8 text") from exc


def _read_yaml(path: Path, what: str) -> Any:
    try:
        return yaml.safe_load(_read_text(path, what))
    except yaml.YAMLError as exc:
        raise PluginError(f"{what} is not valid YAML") from exc


def allowed_file(rel: PurePosixPath) -> bool:
    """May a package have this file, by its name and place?"""
    kind = rel.suffix.lower()
    return kind in ALLOWED_SUFFIXES or rel.name in ALLOWED_NAMES or (kind in SHELL_SUFFIXES and rel.parts[0] == "shell")


def check_files(root: Path, *, max_bytes: int = MAX_TOTAL_BYTES) -> int:
    """File types, symlinks and the size cap. Returns the total size in bytes."""
    if root.is_symlink() or not root.is_dir():
        raise PluginError("plugin is not a folder")
    total = 0
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            raise PluginError(f"symlinks are not allowed ({rel})")
        if p.is_dir():
            continue
        if p.name in IGNORED_NAMES:
            continue
        if not allowed_file(PurePosixPath(rel)):
            raise PluginError(f"file type not allowed: {rel}")
        with p.open("rb") as f:
            if f.read(4).startswith(EXECUTABLE):
                raise PluginError(f"executable files are not allowed: {rel}")
        total += p.stat().st_size
        if total > max_bytes:
            raise PluginError(f"plugin is larger than {max_bytes // (1024 * 1024)} MB")
    return total


def _lines(raw: Any, marker: str | None, bilingual: bool, checked: bool = False) -> dict[str, tuple[str, ...]]:
    """`checked` (format 2): a line of core/lines.py must have the placeholders of the core's own line."""
    if not isinstance(raw, dict):
        raise PluginError("persona/lines.yaml must be a mapping of line keys to lists")
    out: dict[str, tuple[str, ...]] = {}
    for key, variants in raw.items():
        if not isinstance(key, str) or not re.match(r"^[a-z][a-z0-9_]{0,47}$", key):
            raise PluginError(f"lines.yaml: bad key {key!r}")
        if not isinstance(variants, list) or not variants:
            raise PluginError(f"lines.yaml: {key} must be a non-empty list of variants")
        clean = []
        for v in variants:
            if not isinstance(v, str) or not v.strip() or len(v) > 500:
                raise PluginError(f"lines.yaml: {key} has an empty or too long variant")
            if bilingual and marker and marker not in v:
                raise PluginError(f"lines.yaml: {key} variant lacks the subtitle marker")
            if checked and key in core_lines.NEUTRAL:
                want = core_lines.placeholders(core_lines.NEUTRAL[key])
                if core_lines.placeholders(v) != want:
                    raise PluginError(f"lines.yaml: {key} needs exactly the placeholders {sorted(want)}")
            clean.append(v.strip())
        out[key] = tuple(clean)
    missing = [k for k in LINE_KEYS if k not in out]
    if missing:
        raise PluginError(f"lines.yaml: missing required keys {missing}")
    return out


def _examples(raw: Any, extended: bool = False) -> tuple[Example, ...]:
    """`extended` (format 2): also `situation`, and `should_speak: false` with an empty reply."""
    items = raw.get("examples") if isinstance(raw, dict) else raw
    if items is None:
        return ()
    if not isinstance(items, list):
        raise PluginError("examples.yaml must be a list (or {examples: [...]})")
    out = []
    for it in items:
        if extended:
            known = {"user", "reply", "situation", "should_speak"}
            if not isinstance(it, dict) or set(it) - known or not isinstance(it.get("should_speak", True), bool):
                raise PluginError("examples.yaml: an example has user, reply, situation and should_speak only")
            speak, texts = it.get("should_speak", True), [it.get("user"), it.get("reply", ""), it.get("situation", "")]
            if not all(isinstance(t, str) for t in texts) or not texts[0].strip() or bool(texts[1].strip()) != speak:
                raise PluginError("examples.yaml: `user` needs text, and `reply` too unless should_speak is false")
            out.append(Example(texts[0].strip(), texts[1].strip(), texts[2].strip(), speak))
            continue
        if not isinstance(it, dict) or set(it) - {"user", "reply"} or not all(
                isinstance(it.get(k), str) and it[k].strip() for k in ("user", "reply")):
            raise PluginError("examples.yaml: each example needs exactly `user` and `reply` text")
        out.append(Example(it["user"].strip(), it["reply"].strip()))
    return tuple(out)


def validate_plugin_dir(root: str | Path, *, expected_id: str | None = None,
                        max_bytes: int = MAX_TOTAL_BYTES) -> PluginPersona:  # fmt: skip
    """Validate a plugin folder and return its persona. Raises PluginError. Reads only; never writes."""
    root = Path(root).expanduser()
    check_files(root, max_bytes=max_bytes)
    raw = _read_yaml(root / "plugin.yaml", "plugin.yaml")
    if not isinstance(raw, dict):
        raise PluginError("plugin.yaml must be a mapping")
    if not raw.get("shell") and any(p.suffix.lower() in SHELL_SUFFIXES for p in (root / "shell").rglob("*")):
        raise PluginError("page code is allowed only in a package that declares a shell")
    if raw.get("format") == 2:
        from core.plugins import manifest2

        p = manifest2.load(root, raw)
        if expected_id is not None and p.id != expected_id:
            raise PluginError(f"plugin.yaml id {p.id!r} does not match folder {expected_id!r}")
        return p
    try:
        m = PluginManifest.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(x) for x in first.get("loc", ())) or "plugin.yaml"
        raise PluginError(f"plugin.yaml: {where}: {first.get('msg')}") from None
    if expected_id is not None and m.id != expected_id:
        raise PluginError(f"plugin.yaml id {m.id!r} does not match folder {expected_id!r}")
    check_core(m)
    bilingual = m.languages.subtitle is not None
    if bilingual and not m.subtitle_marker:
        raise PluginError("plugin.yaml: subtitle_marker is required when languages.subtitle is set")
    system = _read_text(root / "persona" / "system.md", "persona/system.md").strip()
    if not system:
        raise PluginError("persona/system.md is empty")
    lines = _lines(_read_yaml(root / "persona" / "lines.yaml", "persona/lines.yaml"), m.subtitle_marker, bilingual)
    ex_path = root / "persona" / "examples.yaml"
    examples = _examples(_read_yaml(ex_path, "persona/examples.yaml")) if ex_path.exists() else ()
    from core.plugins.theme import ThemeError, load_look, load_theme

    try:
        theme, theme_dark = load_theme(root)
        look = load_look(root)
    except ThemeError as exc:
        raise PluginError(str(exc)) from None
    return PluginPersona(m.id, m.name, "plugin", system, m.languages.reply, examples, lines, m.subtitle_marker,
                         m.languages.subtitle, root, m.version, theme, theme_dark, look, authors=tuple(m.authors),
                         content_rating=m.content_rating)  # fmt: skip


def load_plugin(plugins_dir: str | Path, plugin_id: str) -> PluginPersona:
    """`<plugins_dir>/<plugin_id>/`, validated. The id is checked before it touches a path."""
    if not isinstance(plugin_id, str) or not _ID.match(plugin_id):
        raise PluginError("bad plugin id")
    base = Path(plugins_dir).expanduser()
    target = base / plugin_id
    if target.is_symlink() or target.resolve().parent != base.resolve():  # UI84S1: stay inside plugins_dir
        raise PluginError("plugin folder is outside the plugins folder")
    return validate_plugin_dir(target, expected_id=plugin_id)


def default_persona(persona_dir: str | Path | None = None) -> PluginPersona:
    """The neutral tutor with generic fixed lines, or the old-style persona folder that the config names. Never raises:
    an unreadable folder gives the neutral tutor."""
    lines = {k: tuple(v) for k, v in GENERIC_LINES.items()}
    if persona_dir is not None:
        try:
            p = load_persona(persona_dir)
            shots = tuple(Example(s.input, s.reply.message) for s in p.few_shots if s.reply.should_speak)
            return PluginPersona("default", "Default", "default", p.system_prompt_template, p.meta.reply_language,
                                 shots, lines, None, None, Path(persona_dir))  # fmt: skip
        except Exception:  # noqa: BLE001 - fall through to the generic persona
            pass
    return PluginPersona("default", "Default", "default", GENERIC_PERSONA, "en", (), lines)


def default_pipeline_persona(cfg: Any) -> Persona:
    """The default persona for the proactive prompt. A folder named by the config gives its own emotion tags."""
    if cfg.paths.persona_dir:
        try:
            return load_persona(cfg.resolve(cfg.paths.persona_dir))
        except (OSError, ValueError, yaml.YAMLError):
            pass
    return default_persona().for_pipeline()


# --- manager (switching at idle) --------------------------------------------------------------------------

class PluginManager:
    """Holds the active persona; switches only at an idle moment.

    `active_persona()` is the builder's persona source: it applies a pending switch first when
    `is_idle()` says so. An invalid plugin is never activated (the current one stays)."""

    def __init__(self, plugins_dir: str | Path | None, fallback: PluginPersona | Callable[[], PluginPersona], *,
                 active_id: str | None = None, is_idle: Callable[[], bool] | None = None,
                 log: Callable[[str], Any] | None = None,
                 on_change: Callable[[PluginPersona], Any] | None = None,
                 extra_dirs: tuple[str | Path | None, ...] | list[str | Path | None] = (),
                 store: PluginStore | None = None) -> None:  # fmt: skip
        self.store = store or PluginStore()
        self.turn_scope = "chat"   # core/dialogue/service.py: "calls" for a turn that nobody asked for
        self.plugins_dir = Path(plugins_dir).expanduser() if plugins_dir else None
        # UI84S2: every folder searched, in order (plugins_dir first, then e.g. the git-ignored data/plugins)
        dirs: list[Path] = [self.plugins_dir] if self.plugins_dir is not None else []
        for d in extra_dirs:
            p = Path(d).expanduser() if d else None
            if p is not None and p not in dirs:
                dirs.append(p)
        self.plugin_dirs: tuple[Path, ...] = tuple(dirs)
        self._fallback = fallback
        self.is_idle = is_idle or (lambda: True)
        self._log = log or (lambda msg: None)
        self.on_change = on_change  # UI84S1: called after a switch is applied (SSE plugin_changed)
        self._lock = threading.Lock()
        self._pending: tuple[str | None, PluginPersona] | None = None
        self.last_error: str | None = None
        # core/plugins/shell.py: a part of the plugin that the user has switched off in its interface
        self.part_on: Callable[[str, str], bool] = lambda plugin_id, part: True
        self._active = self._resolve(self.store.active if self.store.chosen else active_id)

    def _default(self) -> PluginPersona:
        fb = self._fallback
        return fb() if callable(fb) else fb

    def _resolve(self, plugin_id: str | None) -> PluginPersona:
        if not plugin_id:
            return self._default()
        try:
            return self._load(plugin_id)
        except PluginError as exc:
            self.last_error = f"{plugin_id}: {exc}"
            self._log(f"plugins: {plugin_id} invalid ({exc}); using the default persona")
            return self._default()

    def _load(self, plugin_id: str) -> PluginPersona:
        if not self.plugin_dirs:
            raise PluginError("no plugins folder configured")
        if not isinstance(plugin_id, str) or not _ID.match(plugin_id):
            raise PluginError("bad plugin id")
        for base in self.plugin_dirs:   # UI84S2: the first folder that has this id wins
            if (base / plugin_id).exists() or (base / plugin_id).is_symlink():
                return load_plugin(base, plugin_id)
        return load_plugin(self.plugin_dirs[0], plugin_id)   # not installed: the usual error from the first folder

    @property
    def active(self) -> PluginPersona:
        return self._active

    @property
    def pending_id(self) -> str | None:
        p = self._pending
        return (p[0] or "default") if p else None

    def active_persona(self) -> PluginPersona:
        self.apply_pending()
        p = self.speaker()
        return p if self.turn_scope in p.applies_to else self._default()

    def speaker(self) -> PluginPersona:
        """Whose words and languages are used: the active plugin, or the default while its persona part is off."""
        p = self._active
        return p if p.source == "default" or self.part_on(p.id, "persona") else self._default()

    def pipeline_persona(self) -> Persona:
        """For the proactive prompt: the active plugin as it is now."""
        self.apply_pending()
        p = self.speaker()
        if p.source == "default" or "calls" not in p.applies_to:
            p = self._default()
            return load_persona(p.directory) if p.directory is not None else p.for_pipeline()
        return p.for_pipeline()

    def allowed(self, capability: str) -> bool:
        """Asked for by the active plugin, granted to it by the user, and switched on in the core."""
        p = self._active
        return (capability in p.capabilities() and capability in self.store.grants(p.id)
                and self.store.modules().get(capability, False) and self.part_on(p.id, PART_OF[capability]))  # fmt: skip

    def may_speak(self, batch: Any) -> bool:
        """May the core say something about these events by itself? A calendar entry is a call; the rest is small talk."""
        if any(getattr(e.kind, "value", e.kind) == "calendar" for e in batch.events) and self.allowed("calls"):
            return True
        return self.allowed("idle_opener")

    def capability_info(self, p: PluginPersona) -> dict[str, dict[str, bool]]:
        granted, modules = self.store.grants(p.id), self.store.modules()
        return {c: {"granted": c in granted, "module": modules[c] and self.part_on(p.id, PART_OF[c]),
                    "active": p.id == self._active.id and self.allowed(c)} for c in p.capabilities()}  # fmt: skip

    def find(self, plugin_id: str) -> Path | None:
        """The folder of an installed plugin, valid or not."""
        if not isinstance(plugin_id, str) or not _ID.match(plugin_id):
            return None
        return next((d / plugin_id for d in self.plugin_dirs if (d / plugin_id).is_dir()), None)

    def reload(self, plugin_id: str) -> None:
        """Its package has been replaced: use the new one from the next idle moment on."""
        if self._active.id == plugin_id:
            self.request_switch(plugin_id)

    def line(self, key: str) -> str | None:
        return self.speaker().line(key)

    def subtitle_marker(self) -> str | None:
        return self.speaker().subtitle_marker

    def request_switch(self, plugin_id: str | None) -> dict[str, Any]:
        """Validate now; apply now if idle, else at the next idle moment. None / "default" = default persona."""
        target_id = None if plugin_id in (None, "", "default") else plugin_id
        try:
            persona = self._load(target_id) if target_id else self._default()
        except PluginError as exc:
            self.last_error = f"{target_id}: {exc}"
            return {"ok": False, "error": str(exc), "active": self._active.id}
        with self._lock:
            self._pending = (target_id, persona)
        applied = self.apply_pending()
        return {"ok": True, "applied": applied, "pending": None if applied else persona.id, "active": self._active.id}

    def apply_pending(self) -> bool:
        if self._pending is None:
            return False
        try:
            idle = bool(self.is_idle())
        except Exception:  # noqa: BLE001 - unknown = not idle
            idle = False
        if not idle:
            return False
        with self._lock:
            if self._pending is None:
                return False
            target_id, persona = self._pending
            self._pending = None
            self._active = persona
        self.last_error = None
        try:
            self.store.set_active(target_id)
        except OSError as exc:
            self.last_error = f"the choice is not saved ({type(exc).__name__}): a restart undoes it"
        self._log(f"plugins: active persona is now {persona.id}")
        if self.on_change is not None:
            try:
                self.on_change(persona)
            except Exception:  # noqa: BLE001 - a broken listener never undoes the switch
                pass
        return True

    def describe(self, p: PluginPersona) -> dict[str, Any]:
        """One list entry: id, name, version, active, theme vars, look type (UI84S1)."""
        info = p.theme_info()
        return {"id": p.id, "name": p.name, "version": p.version, "valid": True, "active": p.id == self._active.id,
                "builtin": p.source == "default", "theme": info["vars"], "theme_dark": info["dark"],
                "look": info["look"], "shell": bool(p.shell), "format": p.format, "distribution": p.distribution, "authors": list(p.authors),
                "content_rating": p.content_rating, "identity": dict(p.identity), "assets": sorted(p.assets),
                "voice": p.voice.provider if p.voice is not None else None,
                "capabilities": self.capability_info(p)}  # fmt: skip

    def theme_payload(self) -> dict[str, Any]:
        """The active plugin's theme (SSE plugin_changed and GET /dialogue/plugins)."""
        p = self._active
        info = p.theme_info()
        return {"id": p.id, "name": p.name, "version": p.version, "vars": info["vars"], "dark": info["dark"],
                "look": info["look"], "subtitle_marker": self.subtitle_marker(),
                "languages": _languages()}  # fmt: skip

    def list_plugins(self) -> list[dict[str, Any]]:
        """The built-in default first, then every folder in plugins_dir (invalid ones flagged, never loaded)."""
        out: list[dict[str, Any]] = [self.describe(self._default())]
        seen: set[str] = set()
        for base in self.plugin_dirs:   # UI84S2: every plugins folder; an id is listed once (first folder wins)
            if not base.is_dir():
                continue
            for d in sorted(base.iterdir()):
                if d.is_symlink() or not d.is_dir() or d.name.startswith(".") or d.name in seen:
                    continue
                seen.add(d.name)
                try:
                    out.append(self.describe(load_plugin(base, d.name)))
                except PluginError as exc:
                    out.append({"id": d.name[:100], "valid": False, "active": False, "error": str(exc)})
        return out

    def status(self) -> dict[str, Any]:
        return {"active": self._active.info(), "pending": self.pending_id, "error": self.last_error}
