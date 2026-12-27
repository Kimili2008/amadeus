"""Token saving for screen control (core/screen.py): work that needs no vision model.

- AppIndex: installed apps by bundle id, file name, CFBundleName and every localized name (InfoPlist.loctable),
  so a spoken name in any language resolves to an app without the model (and the lock knows its names).
- plan_free: open / switch to an app, open a URL or domain, search the web, press a key combination. These run
  as system commands (open -a, open URL) or one `freefall-client act` line: no model call at all.
- ReplayCache: successful replay-safe line sequences keyed by the normalized command, replayed without the model.
- UsageMeter: model tokens per local day (fed by the brain's "usage" hook events) for the daily cap.

Everything here is pure or takes an injected runner, so tests never touch the real Mac.
"""

from __future__ import annotations

import json
import plistlib
import re
import shlex
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

APP_DIRS = (Path("/Applications"), Path("/Applications/Utilities"), Path("/System/Applications"),
            Path("/System/Applications/Utilities"), Path.home() / "Applications")  # fmt: skip
DEFAULT_SEARCH_URL = "https://www.google.com/search?q={q}"


# --- app index -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AppInfo:
    bundle: str
    path: str
    name: str  # the file name without .app (what `open -a` and Freefall's `open` take)
    names: tuple[str, ...] = ()  # every known display name, lowercase


def _plist(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as f:
            v = plistlib.load(f)
        return v if isinstance(v, dict) else {}
    except Exception:  # noqa: BLE001 - OSError, InvalidFileException, ExpatError (a malformed XML plist), ...
        return {}


def read_app(app: Path) -> AppInfo | None:
    info = _plist(app / "Contents" / "Info.plist")
    bundle = info.get("CFBundleIdentifier")
    if not isinstance(bundle, str) or not bundle:
        return None
    names: list[str] = []

    def add(v: Any) -> None:
        if isinstance(v, str) and v.strip() and len(v) <= 60:
            n = unicodedata.normalize("NFKC", v.strip()).lower()
            if n not in names:
                names.append(n)

    add(app.stem)
    add(info.get("CFBundleDisplayName"))
    add(info.get("CFBundleName"))
    for loc in _plist(app / "Contents" / "Resources" / "InfoPlist.loctable").values():
        if isinstance(loc, dict):
            add(loc.get("CFBundleDisplayName"))
            add(loc.get("CFBundleName"))
    return AppInfo(bundle, str(app), app.stem, tuple(names))


# SPEEDFIX: generic targets resolve through the macOS default handler of a URL scheme (LaunchServices), so
# "the browser" / "my email" work on any Mac whatever its default browser or mail client.
# browser (ZH simp. / trad., JA), mailbox, mail (ZH simp. / trad.), mail (JA)
GENERIC_TARGETS: dict[str, tuple[str, ...]] = {
    "https": ("browser", "web browser", "internet browser", "default browser", "internet", "the web",
              "\u6d4f\u89c8\u5668", "\u700f\u89bd\u5668", "\u30d6\u30e9\u30a6\u30b6", "\u30d6\u30e9\u30a6\u30b6\u30fc"),
    "mailto": ("mail", "email", "e-mail", "mail app", "email app", "mail client", "email client", "inbox",
               "\u90ae\u7bb1", "\u90ae\u4ef6", "\u90f5\u4ef6", "\u90f5\u7bb1", "\u30e1\u30fc\u30eb"),
}  # fmt: skip
FALLBACK_HANDLERS = {"https": "com.apple.safari", "mailto": "com.apple.mail"}
_SCHEME_PROBE = {"https": "https://example.com", "mailto": "mailto:someone@example.com"}
_LS_PLIST = Path.home() / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
# NSWorkspace.URLForApplicationToOpenURL: the LaunchServices answer itself (also when the plist has no entry)
_JXA_HANDLER = ("ObjC.import('AppKit');var u=$.NSWorkspace.sharedWorkspace.URLForApplicationToOpenURL("
                "$.NSURL.URLWithString('{url}'));u.isNil()?'':ObjC.unwrap($.NSBundle.bundleWithURL(u).bundleIdentifier)")
_ARTICLE = re.compile(r"^(?:the|my|a|an|your|default|our)\s+")
_APP_SUFFIX = re.compile(r"\s+(?:app|application)$")


def _norm_name(name: str) -> str:
    return unicodedata.normalize("NFKC", (name or "").strip().strip("\"'")).lower().removesuffix(".app").strip()


def _is_bundle_key(k: str) -> bool:
    return "." in k and " " not in k and k.count(".") >= 2


def default_handler(scheme: str, *, sh: Callable[[list[str]], tuple[int, str]] | None = None,
                    plist: Path | None = None) -> str | None:  # fmt: skip
    """Bundle id (lowercase) of the app macOS opens `scheme:` URLs with, else None."""
    probe = _SCHEME_PROBE.get(scheme, scheme + ":")
    rc, out = (sh or _sh)(["osascript", "-l", "JavaScript", "-e", _JXA_HANDLER.replace("{url}", probe)])
    bid = out.strip().splitlines()[-1].strip() if rc == 0 and out.strip() else ""
    if re.fullmatch(r"[A-Za-z0-9.-]{3,200}", bid or ""):
        return bid.lower()
    for h in _plist(plist or _LS_PLIST).get("LSHandlers") or []:  # the user's choice in System Settings
        if isinstance(h, dict) and str(h.get("LSHandlerURLScheme", "")).lower() == scheme:
            v = h.get("LSHandlerRoleAll") or h.get("LSHandlerRoleViewer")
            if isinstance(v, str) and v and v != "-":
                return v.lower()
    return None


class AppIndex:
    """Installed apps, scanned lazily and again after `ttl_s` (a new install shows up without a restart).
    SPEEDFIX: generic names ("browser", "mail") follow the system default handler; other names match fuzzily
    (a word of the display name, a prefix, a near spelling), cached per scan, so no per-user alias table."""

    def __init__(self, dirs: Iterable[Path] = APP_DIRS, *, ttl_s: float = 600.0,
                 scan: Callable[[], list[AppInfo]] | None = None,
                 handler: Callable[[str], str | None] | None = None,
                 preferred: dict[str, str] | None = None) -> None:  # fmt: skip
        self.dirs = [Path(d) for d in dirs]
        # REAL-BUGS: scheme -> bundle id the user prefers over the system default (screen.email_app for mailto),
        # used when that app is installed
        self.preferred = {k: v.strip().lower() for k, v in (preferred or {}).items() if v and v.strip()}
        self.ttl_s = ttl_s
        self._scan = scan or self._scan_dirs
        # an injected scan (tests) never probes the real Mac unless a handler is injected too
        self._handler = handler or (default_handler if scan is None else (lambda _s: None))
        self._handlers: dict[str, tuple[float, str | None]] = {}
        self._fuzzy: dict[str, AppInfo | None] = {}
        self._apps: list[AppInfo] = []
        self._by_name: dict[str, AppInfo] = {}
        self._at = 0.0
        self._lock = threading.Lock()

    def _scan_dirs(self) -> list[AppInfo]:
        out: list[AppInfo] = []
        seen: set[str] = set()
        for d in self.dirs:
            try:
                entries = sorted(d.iterdir())
            except OSError:
                continue
            for p in entries:
                if p.suffix != ".app" or p.name in seen:
                    continue
                a = read_app(p)
                if a is not None:
                    seen.add(p.name)
                    out.append(a)
        return out

    def apps(self) -> list[AppInfo]:
        with self._lock:
            if not self._at or time.monotonic() - self._at > self.ttl_s:
                try:
                    self._apps = self._scan()
                except Exception:  # noqa: BLE001 - a broken scan only costs the free path
                    self._apps = []
                self._by_name = {}
                self._fuzzy = {}
                for a in self._apps:
                    for n in a.names:
                        self._by_name.setdefault(n, a)
                    self._by_name.setdefault(a.bundle.lower(), a)
                self._at = time.monotonic()
            return self._apps

    def handler_bundle(self, scheme: str) -> str | None:
        """The default app for a URL scheme (cached for `ttl_s`; Safari / Mail when it cannot be read)."""
        pref = self.preferred.get(scheme)
        if pref and self.by_bundle(pref) is not None:
            return pref
        now = time.monotonic()
        hit = self._handlers.get(scheme)
        if hit is None or now - hit[0] > self.ttl_s:
            try:
                bid = self._handler(scheme)
            except Exception:  # noqa: BLE001 - a broken probe only costs the generic name
                bid = None
            hit = (now, (bid or FALLBACK_HANDLERS.get(scheme) or "").lower() or None)
            self._handlers[scheme] = hit
        return hit[1]

    def generic(self, name: str) -> AppInfo | None:
        """"browser" / "the web browser" / "my email" (ZH / JA too) -> the default handler app, else None."""
        n = _APP_SUFFIX.sub("", _ARTICLE.sub("", _norm_name(name))).strip()
        for scheme, words in GENERIC_TARGETS.items():
            if n in words:
                bid = self.handler_bundle(scheme)
                app = self.by_bundle(bid) if bid else None
                if app is None and bid != FALLBACK_HANDLERS.get(scheme):
                    app = self.by_bundle(FALLBACK_HANDLERS[scheme])
                return app
        return None

    def resolve(self, name: str) -> AppInfo | None:
        self.apps()
        n = _norm_name(name)
        if not n:
            return None
        g = self.generic(n)
        if g is not None:
            return g
        hit = self._exact(n)
        if hit is None:
            bare = _APP_SUFFIX.sub("", _ARTICLE.sub("", n)).strip()
            hit = self._exact(bare) if bare and bare != n else None
            if hit is None and bare:
                hit = self._fuzzy_match(bare)
        return hit

    def _exact(self, n: str) -> AppInfo | None:
        flat = re.sub(r"\s+", "", n)
        return self._by_name.get(n) or self._by_name.get(flat) or \
            next((a for k, a in self._by_name.items() if re.sub(r"\s+", "", k) == flat), None)

    def _fuzzy_match(self, n: str) -> AppInfo | None:
        """One app whose name has `n` as a whole word ("outlook" -> "microsoft outlook"), starts with it, or is a
        near spelling ("chrom" -> "chrome"). Ambiguous or short (< 4 chars) -> None. Cached per scan."""
        if n in self._fuzzy:
            return self._fuzzy[n]
        found: AppInfo | None = None
        if len(n) >= 4 and len(n) <= 40:
            word = re.compile(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])")
            for test in (lambda k: bool(word.search(k)) and n.isascii(), lambda k: k.startswith(n)):
                bundles = {a.bundle for k, a in self._by_name.items() if not _is_bundle_key(k) and test(k)}
                if len(bundles) == 1:
                    b = next(iter(bundles))
                    found = next(a for a in self._apps if a.bundle == b)
                    break
                if len(bundles) > 1:
                    break
            if found is None:
                import difflib

                keys = [k for k in self._by_name if not _is_bundle_key(k)]
                close = difflib.get_close_matches(n, keys, n=2, cutoff=0.86)
                if close and (len(close) == 1 or self._by_name[close[0]].bundle == self._by_name[close[1]].bundle):
                    found = self._by_name[close[0]]
        self._fuzzy[n] = found
        return found

    def names_for(self, bundle: str) -> list[str]:
        b = (bundle or "").lower()
        return [n for a in self.apps() if a.bundle.lower() == b for n in a.names]

    def by_bundle(self, bundle: str) -> AppInfo | None:
        b = (bundle or "").lower()
        return next((a for a in self.apps() if a.bundle.lower() == b), None)


# --- normalize, free plans ---------------------------------------------------------------------------------

# Polite wrappers dropped from a cache key (help me / please / for me / a moment ...). Code points only.
_LEAD = ("\u5e2e\u6211", "\u5e6b\u6211", "\u8bf7", "\u8acb", "\u9ebb\u70e6", "\u9ebb\u7169", "\u7ed9\u6211",
         "please", "can you", "could you", "pls")  # fmt: skip
_TAIL = ("\u4e00\u4e0b", "\u5427", "\u5427\u3002", "\u304f\u3060\u3055\u3044", "\u4e0b\u3055\u3044",
         "please", "for me", "\u5440", "\u554a")  # fmt: skip
# SPEEDFIX: an apostrophe inside a word stays ("tomorrow's weather" is searched as said)
_PUNCT = re.compile(r"(?:[\s,!?~\u2026\u3001\u3002\uff01\uff1f\uff0c\u300c\u300d\"]|'(?!\w)|(?<!\w)'|\.(?!\w))+")


def normalize(text: str) -> str:
    """Cache key: NFKC, lowercase, no punctuation, no polite wrapper words."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = _PUNCT.sub(" ", t).strip()
    changed = True
    while changed and t:
        changed = False
        for w in _LEAD:
            if t.startswith(w + " ") or (not w.isascii() and t.startswith(w)):
                t, changed = t[len(w):].strip(), True
        for w in _TAIL:
            if t.endswith(" " + w) or (not w.isascii() and t.endswith(w) and len(t) > len(w)):
                t, changed = t[: -len(w)].strip(), True
    return re.sub(r"\s+", " ", t)


@dataclass(frozen=True)
class FreeStep:
    kind: str  # app | url | keys
    target: str  # app path / URL / key combination
    line: str  # the equivalent Freefall line (lock check, audit, replay cache)
    app: str = ""  # for url: the browser app path ("" = the default browser)
    risky: bool = False  # card under the "risky" policy (return / delete keys)


# Verbs: open, open (trad.), start, start (trad.), switch to, switch to (trad.), go to (trad.)
_OPEN_ZH = ("\u6253\u5f00", "\u6253\u958b", "\u542f\u52a8", "\u555f\u52d5", "\u5207\u6362\u5230", "\u5207\u63db\u5230",
            "\u6253\u5f00\u4e00\u4e0b", "\u53bb")  # fmt: skip
_OPEN_JA = re.compile(r"^(.+?)(?:\u3092|\u306b)?(?:\u958b\u3044\u3066|\u8d77\u52d5\u3057\u3066|\u5207\u308a\u66ff\u3048\u3066|"
                      r"\u958b\u3051\u3066)$")  # fmt: skip
_OPEN_EN = re.compile(r"^(?:open|launch|start|switch to|go to|focus|bring up)\s+(?:the\s+)?(.+?)(?:\s+app)?$")
# LIVEFIX: "(can you) ba X (gei) open (yixia)" (ZH object-first form, anywhere in a short sentence); X must resolve
_BA_OPEN_ZH = re.compile(r"\u628a\s*([^\s\u628a]+?)\s*(?:\u7ed9|\u7d66)?\s*(?:\u6253\u5f00|\u6253\u958b)(?:\u4e00\u4e0b)?(?:\s|$)")
# then, ok?, can you?, ah, please (beg): filler that may follow it
_BA_TAIL_OK = frozenset({"", "\u7136\u540e", "\u5417", "\u597d\u5417", "\u53ef\u4ee5\u5417", "\u554a",
                         "\u5427", "\u6c42\u4f60\u4e86", "\u8c22\u8c22"})  # fmt: skip
# search: in X search Y (ZH), search Y (ZH), Y wo kensaku shite (JA), X de Y wo kensaku (JA), search Y [in X] (EN)
_SEARCH_ZH_IN = re.compile(r"^(?:\u5728|\u7528)\s*(.+?)\s*(?:\u91cc|\u88e1|\u4e0a|\u4e2d)?\s*"
                           r"(?:\u641c\u7d22|\u641c\u4e00\u4e0b|\u67e5\u4e00\u4e0b|\u641c|\u67e5)\s*(.+)$")  # fmt: skip
# open X and search Y (ZH: open / use X, optional and / then / comma, search Y), (EN: open X and search for Y)
_OPEN_SEARCH_ZH = re.compile(r"^(?:\u6253\u5f00|\u6253\u958b|\u7528)\s*(.+?)\s*(?:\u5e76|\u4e26|\u7136\u540e|\u7136\u5f8c|,)?\s*"
                             r"(?:\u641c\u7d22|\u641c\u4e00\u4e0b|\u67e5\u4e00\u4e0b|\u641c)\s*(.+)$")  # fmt: skip
# SPEEDFIX: multi-word targets with an article ("open the web browser and search ..."), "to find / check"
_OPEN_SEARCH_EN = re.compile(r"^(?:open|use|launch|go to|bring up|pull up)\s+(?:up\s+)?(.+?)\s+(?:and\s+|then\s+|to\s+)?"
                             r"(?:then\s+)?(?:search(?: the web)?(?: for)?|look up|google|find|check)\s+(.+)$")
# NATIVE1: bare "cha" (look up) and a "help me / please" lead count; not "cha kan" (view) / "cha shou" (receive)
_SEARCH_ZH = re.compile(r"^(?:\u5e2e\u6211|\u8bf7|\u7ed9\u6211|\u9ebb\u70e6)?\s*"
                        r"(?:\u641c\u7d22|\u641c\u4e00\u4e0b|\u67e5\u4e00\u4e0b|\u641c|\u67e5(?!\u770b|\u6536))\s*(.+)$")
_SEARCH_JA_IN = re.compile(r"^(.+?)\u3067(.+?)\u3092(?:\u691c\u7d22|\u8abf\u3079)(?:\u3057\u3066|\u3066)$")
_SEARCH_JA = re.compile(r"^(.+?)\u3092(?:\u691c\u7d22|\u8abf\u3079)(?:\u3057\u3066|\u3066)$")
_SEARCH_EN = re.compile(r"^(?:search(?: the web| online| google)?(?: for)?|google|look up)\s+(.+?)"
                        r"(?:\s+(?:in|on|with|using)\s+(.+))?$")
_SCOPE_TAIL = re.compile(r"\b(?:in|on|with|using)\s+(?:the\s+)?(.+)$")
_ON_SITE = re.compile(r"\s+on\s+(?!the\b)(.+)$")
_WEB_TAIL = re.compile(r"\s+(?:(?:on|in)\s+(?:the\s+)?(?:web|internet|google)|online)$")
# SPEEDFIX: a request inside chatter ("Alright, just a few minutes... can you open the browser"): the part after
# the ask, in the last sentence
_SENT_END = re.compile(r"(?:[.!?;…\u3002\uff01\uff1f\uff1b]+|\.\.\.)(?:\s+|$)|\n+")
_ASK_EN = re.compile(r"\b(?:(?:can|could|would|will) you(?:\s+(?:please|kindly|just|quickly|maybe))*|please|pls|"
                     r"i (?:want|need) you to|i'?d like you to|i would like you to|go ahead and|help me)\s+")
_FILLER_EN = re.compile(r"^(?:(?:hey|ok(?:ay)?|so|um+|uh+|and|then|now|also|just|quickly|right|alright|all right|"
                        r"yeah|first(?:ly)?|well|actually|next)\b\s*)+")
_TRAILER_EN = re.compile(r"\s+(?:for me|please|ok|okay|thanks|thank you|right now|now)$")
# keys: press K (ZH), press K (EN), K wo oshite (JA)
_KEYS_ZH = re.compile(r"^(?:\u6309\u4e0b|\u6309)\s*(.+)$")
_KEYS_EN = re.compile(r"^(?:press|hit|type the key)\s+(.+)$")
_KEYS_JA = re.compile(r"^(.+?)(?:\u3092|\u30ad\u30fc\u3092)?\u62bc\u3057\u3066$")

KEY_NAMES = {
    "cmd": "cmd", "command": "cmd", "\u2318": "cmd", "control": "control", "ctrl": "control", "option": "option",
    "opt": "option", "alt": "option", "shift": "shift", "return": "return", "enter": "return", "tab": "tab",
    "space": "space", "escape": "escape", "esc": "escape", "delete": "delete", "backspace": "delete",
    "up": "up", "down": "down", "left": "left", "right": "right", "home": "home", "end": "end",
    "pageup": "pageup", "pagedown": "pagedown",
    # enter, return (JA), space, space (JA), delete, back space, escape (JA), up/down/left/right arrows
    "\u56de\u8f66": "return", "\u56de\u8eca": "return", "\u30a8\u30f3\u30bf\u30fc": "return",
    "\u7a7a\u683c": "space", "\u30b9\u30da\u30fc\u30b9": "space", "\u5220\u9664": "delete", "\u522a\u9664": "delete",
    "\u9000\u683c": "delete", "\u30a8\u30b9\u30b1\u30fc\u30d7": "escape",
    "\u4e0a": "up", "\u4e0b": "down", "\u5de6": "left", "\u53f3": "right",
}  # fmt: skip
_MODS = ("cmd", "control", "option", "shift")
RISKY_KEYS = frozenset({"return", "delete"})
_URL = re.compile(r"^(?:https?://\S+|(?:[a-z0-9-]+\.)+[a-z]{2,24}(?:/\S*)?)$", re.IGNORECASE)


def parse_keys(text: str) -> str | None:
    """'command t' / 'cmd+shift+t' / 'enter' -> 'cmd+t' (Freefall key names), else None."""
    t = unicodedata.normalize("NFKC", text or "").strip().lower().removesuffix(" key").removesuffix("\u952e")
    parts = [p for p in re.split(r"\s*(?:\+|-|\s|\u52a0)\s*", t) if p]
    if not parts or len(parts) > 4:
        return None
    keys: list[str] = []
    for p in parts:
        k = KEY_NAMES.get(p) or (p if re.fullmatch(r"[a-z0-9]|f(?:[1-9]|1[0-2])", p) else None)
        if k is None:
            return None
        keys.append(k)
    mods = [k for k in keys if k in _MODS]
    rest = [k for k in keys if k not in _MODS]
    if len(rest) != 1 or len(set(mods)) != len(mods):
        return None
    return "+".join([m for m in _MODS if m in mods] + rest)


def _url(target: str) -> str | None:
    t = target.strip().strip("\"'")
    if not _URL.match(t):
        return None
    return t if re.match(r"^https?://", t, re.IGNORECASE) else "https://" + t


def _strip_target(t: str) -> str:
    return re.sub(r"^(?:\u4e00\u4e0b|\u4e2a|\u500b)\s*", "", t.strip().strip("\"'\u300c\u300d")).strip()


def command_candidates(text: str) -> list[str]:
    """SPEEDFIX: normalized command forms of a raw utterance: the whole text, then its last sentence (the one
    before when the last is only "thanks" / "ok"), without leading filler and with the part after the last ask
    ("can you", "please"). Only the last sentence: "open Safari. Then log in to my bank" must not open Safari only."""
    raw = unicodedata.normalize("NFKC", text or "").strip()
    out: list[str] = []

    def add(s: str) -> None:
        s = normalize(s)
        prev = None
        while s and s != prev:
            prev = s
            s = _TRAILER_EN.sub("", _FILLER_EN.sub("", s)).strip()
        if s and s not in out:
            out.append(s)

    add(raw)
    sents = [s for s in _SENT_END.split(raw) if s and normalize(s)]
    if len(sents) > 1 and len(normalize(sents[-1]).split()) <= 2 and not plan_shape(normalize(sents[-1])):
        sents = sents[:-1]
    if sents:
        last = sents[-1]
        add(last)
        low = unicodedata.normalize("NFKC", last).lower()
        asks = list(_ASK_EN.finditer(low))
        if asks:
            add(low[asks[-1].end():])
    return out


def plan_shape(t: str) -> bool:
    """A cheap check that a short sentence starts like a command (used to keep a 2-word last sentence)."""
    return bool(re.match(r"^(?:open|launch|search|google|press|go to|switch to|look up)\b", t)) or \
        any(t.startswith(v) for v in _OPEN_ZH)


def intent_key(text: str) -> str:
    """SPEEDFIX: replay cache key = the user's command, not a model paraphrase: the command part of the raw
    words, no articles, generic names folded ("the web browser" -> "browser", "my email" -> "mail")."""
    cands = command_candidates(text)
    t = cands[-1] if cands else normalize(text)
    t = re.sub(r"\b(?:the|a|an|my|your|some|me)\b", " ", t)
    t = re.sub(r"\b(?:web|internet|default)\s+browser\b", "browser", t)
    t = re.sub(r"\b(?:e-?mail|mail)\s+(?:app|client)\b|\be-?mail\b", "mail", t)
    t = re.sub(r"\b(?:app|application)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def plan_free(text: str, index: AppIndex, *, search_url: str = DEFAULT_SEARCH_URL) -> list[FreeStep] | None:
    """The steps for a command that needs no model, else None (the model path). SPEEDFIX: tried on the whole
    utterance first, then on the command inside chatter (command_candidates)."""
    for cand in command_candidates(text):
        steps = _plan_one(cand, index, search_url)
        if steps:
            return steps
    return None


def _plan_one(t: str, index: AppIndex, search_url: str) -> list[FreeStep] | None:
    if not t or len(t) > 80:
        return None

    def open_target(target: str) -> list[FreeStep] | None:
        target = _strip_target(target)
        if not target:
            return None
        url = _url(target)
        if url:
            return [FreeStep("url", url, f'open "{url}"')]
        app = index.resolve(target)
        if app is None:
            return None
        return [FreeStep("app", app.path, f'open "{app.name}"')]

    def search(query: str, where: str | None) -> list[FreeStep] | None:
        query = _WEB_TAIL.sub("", query.strip()).strip().strip("\"'\u300c\u300d")
        if not query or "{q}" not in search_url:
            return None
        browser = ""
        if where:
            app = index.resolve(_strip_target(where))
            if app is None or not _is_browser(app, index):
                return None  # "search X in YouTube / in Notes": a site or app search is the model's job
            browser = app.path
        url = search_url.replace("{q}", quote_plus(query))
        return [FreeStep("url", url, f'open "{url}"', app=browser)]

    for rx in (_SEARCH_ZH_IN, _SEARCH_JA_IN, _OPEN_SEARCH_ZH, _OPEN_SEARCH_EN):
        m = rx.match(t)
        if m:
            return search(m.group(2), m.group(1))
    m = _SEARCH_EN.match(t)
    if m:
        where = m.group(2)
        if where and index.resolve(_strip_target(where)) is None and not _WEB_TAIL.search(" in " + where):
            tail = _SCOPE_TAIL.search(where)
            if tail:  # "weather in London in Notes": scoped to an installed app that is no browser
                app = index.resolve(_strip_target(tail.group(1)))
                if app is not None and not _is_browser(app, index):
                    return None
            if _ON_SITE.search(t) and not tail:
                return None  # "search cats on youtube": a site search is the model's job
            return search(m.group(1) + " in " + where, None)  # "weather in London": a place, not an app
        return search(m.group(1), None if where and _WEB_TAIL.search(" in " + where) else where)
    for rx in (_SEARCH_ZH, _SEARCH_JA):
        m = rx.match(t)
        if m:
            return search(m.group(1), None)
    for rx in (_KEYS_ZH, _KEYS_EN, _KEYS_JA):
        m = rx.match(t)
        if m:
            combo = parse_keys(m.group(1))
            if combo:
                return [FreeStep("keys", combo, f"press {combo}", risky=combo.split("+")[-1] in RISKY_KEYS)]
            return None
    for v in sorted(_OPEN_ZH, key=len, reverse=True):
        if t.startswith(v):
            return open_target(t[len(v):])
    m = _OPEN_JA.match(t) or _OPEN_EN.match(t)
    if m:
        return open_target(m.group(1))
    found = list(_BA_OPEN_ZH.finditer(t))
    if len(found) == 1 and t[found[0].end():].strip() in _BA_TAIL_OK:
        return open_target(found[0].group(1))  # nothing more is asked after it (else the model does the rest)
    return None


BROWSER_BUNDLES = frozenset({"com.apple.safari", "com.google.chrome", "com.microsoft.edgemac", "com.brave.browser",
                             "company.thebrowser.browser", "org.mozilla.firefox"})  # fmt: skip


def _is_browser(app: AppInfo, index: AppIndex | None = None) -> bool:
    """A known browser, or whatever app is the system's default for https (any browser, plug and play)."""
    if app.bundle.lower() in BROWSER_BUNDLES:
        return True
    try:
        return index is not None and app.bundle.lower() == (index.handler_bundle("https") or "")
    except Exception:  # noqa: BLE001
        return False


# --- running steps -------------------------------------------------------------------------------------------


def _sh(argv: list[str], timeout: float = 15.0) -> tuple[int, str]:
    import subprocess

    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, type(exc).__name__
    return r.returncode, (r.stdout + r.stderr)[-2000:]


class StepRunner:
    """Runs free steps and replayed lines. `sh` is injected in tests (argv -> (returncode, output))."""

    def __init__(self, client_bin: Path, index: AppIndex, *,
                 sh: Callable[[list[str]], tuple[int, str]] = _sh) -> None:  # fmt: skip
        self.client_bin = Path(client_bin)
        self.index = index
        self.sh = sh

    def free(self, step: FreeStep, front_app: str | None) -> str | None:
        """None when done, else the error."""
        if step.kind == "app":
            rc, out = self.sh(["open", "-a", step.target])
            return None if rc == 0 else f"open failed: {out.strip()[:120]}"
        if step.kind == "url":
            rc, out = self.sh(["open", "-a", step.app, step.target] if step.app else ["open", step.target])
            return None if rc == 0 else f"open failed: {out.strip()[:120]}"
        if step.kind == "keys":
            return self.act(f"press {step.target}", front_app)
        return f"unknown step {step.kind}"

    def activate(self, app: str) -> str | None:
        """Bring an app to the front (also when it is already running). `app`: bundle id, path or name."""
        if "/" in app:
            argv = ["open", "-a", app]
        elif "." in app and " " not in app and self.index.by_bundle(app) is not None:
            argv = ["open", "-b", app]
        else:
            info = self.index.resolve(app)
            argv = ["open", "-b", info.bundle] if info is not None else ["open", "-a", app]
        rc, out = self.sh(argv)
        return None if rc == 0 else f"activate failed: {out.strip()[:120]}"

    def act(self, line: str, app: str | None) -> str | None:
        """One Freefall line through `freefall-client act` (background mode). It always exits 0: parse ok / FAIL."""
        if not self.client_bin.is_file():
            return "freefall-client not installed"
        argv = [str(self.client_bin), "act", "--mode", "background"]
        if app:
            argv += ["--app", app]
        rc, out = self.sh([*argv, line])
        for row in out.splitlines():
            s = row.strip()
            if s.startswith("ok "):
                return None
            if s.startswith("FAIL") or s.startswith("REJECT"):
                return s[:200]
        return f"no result (rc {rc})"

    def replay_line(self, line: str, app: str | None) -> tuple[str | None, str | None]:
        """(error or None, the app later lines target). `open` goes through the system (it activates the app)."""
        verb, arg = split_line(line)
        if verb == "open":
            url = _url(arg)
            if url:
                rc, out = self.sh(["open", url])
                return (None if rc == 0 else f"open failed: {out.strip()[:120]}"), app
            info = self.index.resolve(arg)
            rc, out = self.sh(["open", "-a", info.path if info else arg])
            return (None if rc == 0 else f"open failed: {out.strip()[:120]}"), (info.name if info else arg)
        if verb == "wait":
            try:
                time.sleep(min(5.0, max(0.0, float(arg or "0") / 1000.0)))
            except ValueError:
                pass
            return None, app
        return self.act(line, app), app


# --- replay cache ------------------------------------------------------------------------------------------

_REPLAY_SAFE = re.compile(r'^(?:open\s+"[^"\n]{1,200}"|press\s+[a-z0-9+]{1,40}|type\s+"[^"\n]{0,300}"|wait\s+\d{1,5})$')


def split_line(line: str) -> tuple[str, str]:
    s = (line or "").strip()
    verb, _, rest = s.partition(" ")
    rest = rest.strip()
    if rest.startswith('"'):
        try:
            rest = shlex.split(rest)[0]
        except ValueError:
            rest = rest.strip('"')
    return verb.lower(), rest


def replay_safe(line: str) -> bool:
    """Lines that mean the same on the next run: no #N element ids, no pixel coordinates."""
    return bool(_REPLAY_SAFE.match((line or "").strip()))


@dataclass
class CachedRun:
    lines: list[str]
    confirm: list[bool] = field(default_factory=list)  # the step needed a card in the run that was cached
    hits: int = 0


class ReplayCache:
    def __init__(self, path: Path | None, *, max_entries: int = 200) -> None:
        self.path = Path(path) if path else None
        self.max_entries = max_entries
        self._d: OrderedDict[str, CachedRun] = OrderedDict()
        self._lock = threading.Lock()
        if self.path is not None and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                for k, v in (raw.get("entries") or {}).items():
                    lines = [str(x) for x in v.get("lines") or []]
                    if lines and all(replay_safe(x) for x in lines):
                        conf = [bool(x) for x in v.get("confirm") or []]
                        self._d[k] = CachedRun(lines, (conf + [False] * len(lines))[: len(lines)],
                                               int(v.get("hits") or 0))  # fmt: skip
            except (OSError, ValueError, AttributeError, TypeError):
                pass

    def get(self, key: str) -> CachedRun | None:
        with self._lock:
            run = self._d.get(key)
            if run is not None:
                self._d.move_to_end(key)
            return run

    def put(self, key: str, lines: list[str], confirm: list[bool] | None = None) -> bool:
        lines = [x.strip() for x in lines if x.strip()]
        if not key or not lines or len(lines) > 30 or not all(replay_safe(x) for x in lines):
            return False
        conf = ((confirm or []) + [False] * len(lines))[: len(lines)]
        with self._lock:
            self._d[key] = CachedRun(lines, conf)
            self._d.move_to_end(key)
            while len(self._d) > self.max_entries:
                self._d.popitem(last=False)
            self._save()
        return True

    def hit(self, key: str) -> None:
        with self._lock:
            if key in self._d:
                self._d[key].hits += 1
                self._save()

    def drop(self, key: str) -> None:
        with self._lock:
            if self._d.pop(key, None) is not None:
                self._save()

    def __len__(self) -> int:
        return len(self._d)

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._d)

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = {"entries": {k: {"lines": v.lines, "confirm": v.confirm, "hits": v.hits} for k, v in self._d.items()}}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=True), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass


# --- usage meter -------------------------------------------------------------------------------------------


class UsageMeter:
    """Model tokens (input + output) per local day, kept for 14 days."""

    def __init__(self, path: Path | None, today: Callable[[], str]) -> None:
        self.path = Path(path) if path else None
        self.today = today
        self._days: dict[str, dict[str, int]] = {}
        self._lock = threading.Lock()
        if self.path is not None and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self._days = {str(k): {kk: int(vv) for kk, vv in v.items()} for k, v in (raw.get("days") or {}).items()}
            except (OSError, ValueError, AttributeError, TypeError):
                self._days = {}

    def add(self, input_tokens: Any, output_tokens: Any, images: Any = 0) -> int:
        def n(v: Any) -> int:
            try:
                return max(0, int(v or 0))
            except (TypeError, ValueError):
                return 0

        with self._lock:
            d = self._days.setdefault(self.today(), {"input": 0, "output": 0, "calls": 0, "images": 0})
            d["input"] = d.get("input", 0) + n(input_tokens)
            d["output"] = d.get("output", 0) + n(output_tokens)
            d["calls"] = d.get("calls", 0) + 1
            d["images"] = d.get("images", 0) + n(images)
            for k in sorted(self._days)[:-14]:
                del self._days[k]
            self._save()
            return d["input"] + d["output"]

    def used_today(self) -> int:
        d = self._days.get(self.today()) or {}
        return int(d.get("input", 0)) + int(d.get("output", 0))

    def today_detail(self) -> dict[str, int]:
        return dict(self._days.get(self.today()) or {})

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"days": self._days}), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass
