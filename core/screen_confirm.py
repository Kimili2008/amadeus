"""CONFIRM: a screen-control confirm step said in plain language.

The confirm card and the spoken question never show a raw step (`click #4 (button "Send")`). `describe` derives the
action (send, delete, pay, buy, submit) and its target (an email address, an amount, a quoted item) from the step
line, its summary and the task text; `card_text` gives the card sentence in the subtitle language, `spoken_line`
the fixed line to say (voice language speech, subtitle-language card sentence after the marker). Anything not
recognised falls back to a generic plain sentence. Languages: zh, en, ja. Generic: no persona or app names.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

LANGS = ("zh", "en", "ja")
_CJK_EDGE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")  # a CJK target needs no spaces
MARKER = "||EN||"
MAX_TARGET = 40

# kind -> words that name it (step or task; English, Chinese, Japanese)
KINDS = (
    ("delete", re.compile(r"\b(?:delete|remove|trash|erase)\b|\u5220\u9664|\u5220\u6389|\u79fb\u9664|\u524a\u9664|\u6d88\u3057\u3066|\u6d88\u53bb", re.IGNORECASE)),
    ("pay", re.compile(r"\b(?:pay|payment)\b|\u4ed8\u6b3e|\u652f\u4ed8|\u4ed8\u94b1|\u652f\u6255|\u6255\u3063\u3066|\u6c7a\u6e08", re.IGNORECASE)),
    ("buy", re.compile(r"\b(?:buy|purchase|checkout|check out|place order|order now)\b|\u8d2d\u4e70|\u4e70|\u4e0b\u5355|\u7ed3\u8d26|\u8cfc\u5165|\u6ce8\u6587",
                       re.IGNORECASE)),
    ("send", re.compile(r"\b(?:send|reply|post|forward)\b|\u53d1\u9001|\u53d1\u7ed9|\u5bc4\u7ed9|\u53d1\u90ae\u4ef6|\u53d1\u6d88\u606f|\u9001\u4fe1|\u9001\u3063\u3066|\u9001\u308b|\u8fd4\u4fe1", re.IGNORECASE)),
    ("submit", re.compile(r"\b(?:submit)\b|\u63d0\u4ea4|\u63d0\u51fa", re.IGNORECASE)),
)
MAIL_RX = re.compile(r"\b(?:e-?mail|mail)\b|\u90ae\u4ef6|\u90f5\u4ef6|\u30e1\u30fc\u30eb", re.IGNORECASE)
EMAIL_RX = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
AMOUNT_RX = re.compile(r"(?:[$\u00a3\u20ac\u00a5\uffe5]\s?\d[\d,]*(?:\.\d{1,2})?)|(?:\d[\d,]*(?:\.\d{1,2})?\s?(?:\u5143|\u5757|\u5186|yen|dollars?|pounds?|euros?|USD|GBP|EUR|CNY|JPY)(?![A-Za-z]))",
                       re.IGNORECASE)
QUOTED_RX = re.compile(r"\"([^\"]{1,60})\"|\u201c([^\u201d]{1,60})\u201d|\u300c([^\u300d]{1,60})\u300d|\u300e([^\u300f]{1,60})\u300f|'([^']{1,60})'")
# a quoted label that only names the action itself (a button "Send") is not a target
VERB_LABEL = re.compile(r"^(?:send|delete|remove|trash|pay|buy|purchase|submit|ok|confirm|done|checkout|reply|post|"
                        r"\u53d1\u9001|\u5220\u9664|\u4ed8\u6b3e|\u652f\u4ed8|\u8d2d\u4e70|\u63d0\u4ea4|\u786e\u8ba4|\u9001\u4fe1|\u524a\u9664|\u652f\u6255\u3046|\u8cfc\u5165|\u63d0\u51fa|\u78ba\u8a8d)$", re.IGNORECASE)


# a quoted control label in a step summary (`button "Place order"`) names the control, not the item
_ROLE_QUOTE = re.compile(r"\b(?:button|link|menu ?item|menu|tab|checkbox|radio|field|text ?field)\s*(?:\"[^\"]*\"|'[^']*')",
                         re.IGNORECASE)


# LIVEFIX2: risky keyboard shortcuts. A step can send or delete with no risky word in it (`press cmd+shift+d` is
# Mail's Send); the key names come in many forms (cmd / command / meta / symbol, + - space, any order, quoted).
_KEY_ALIAS = {
    "cmd": "cmd", "command": "cmd", "meta": "cmd", "super": "cmd", "\u2318": "cmd", "cmdorctrl": "cmd",
    "shift": "shift", "\u21e7": "shift", "ctrl": "control", "control": "control", "ctl": "control", "\u2303": "control",
    "alt": "option", "option": "option", "opt": "option", "\u2325": "option",
    "return": "return", "enter": "return", "kp_enter": "return", "kpenter": "return", "\u21a9": "return",
    "\u23ce": "return", "\u2324": "return",
    "delete": "delete", "backspace": "delete", "del": "delete", "\u232b": "delete",
    "forwarddelete": "forwarddelete", "fwddelete": "forwarddelete", "\u2326": "forwarddelete",
    "d": "d",
}  # fmt: skip
ALWAYS_SEND_SHORTCUTS = (frozenset({"cmd", "return"}), frozenset({"control", "return"}))
# AMA-62 follow-up: a shortcut that sends only in some apps (Cmd+Shift+D is Send in a mail app and Go > Desktop in
# Finder). It counts as send unless the front app's own menu bar says that shortcut is something else.
APP_SEND_SHORTCUTS = (frozenset({"cmd", "shift", "d"}),)
SEND_SHORTCUTS = ALWAYS_SEND_SHORTCUTS + APP_SEND_SHORTCUTS
_SEND_WORDS = dict(KINDS)["send"]
DELETE_SHORTCUTS = (frozenset({"cmd", "delete"}), frozenset({"cmd", "forwarddelete"}))
_SYMBOL_SPLIT = re.compile("([\u2318\u21e7\u2303\u2325\u21a9\u23ce\u2324\u232b\u2326])")
_KEY_VERBS = ("press", "hold", "key", "keys", "hotkey", "shortcut", "keystroke", "keycombo", "chord")


def _keys_in(text: str) -> set[str]:
    t = _SYMBOL_SPLIT.sub(r" \1 ", (text or "").lower())
    return {_KEY_ALIAS[w] for w in re.split(r"[^a-z_\u2318\u21e7\u2303\u2325\u21a9\u23ce\u2324\u232b\u2326]+", t)
            if w in _KEY_ALIAS}  # fmt: skip


def _sends(keys: set[str], lookup: Callable[[frozenset[str]], str | None] | None) -> bool:
    """Do these keys send? Cmd / Ctrl+Return always; an app-dependent shortcut unless the front app's menu item for
    it (`lookup`, the controller's menu reader) is known and names no send / reply / post action. Unknown = send."""
    if any(c <= keys for c in ALWAYS_SEND_SHORTCUTS):
        return True
    if not any(c <= keys for c in APP_SEND_SHORTCUTS):
        return False
    if lookup is None:
        return True
    try:
        title = lookup(frozenset(keys))
    except Exception:  # noqa: BLE001 - unsure = keep the card
        return True
    return not title or bool(_SEND_WORDS.search(title))


def shortcut_kind(line: str, summary: str = "", reason: str = "", verb: str = "",
                  lookup: Callable[[frozenset[str]], str | None] | None = None) -> str | None:  # fmt: skip
    """'send' / 'delete' when the step presses a send or delete shortcut, else None. Reads the step line (not a
    typed text), its summary, and the brain's own verdict (`sends: cmd+return`, `deletes: cmd+delete`; that one
    also covers a modifier held by an earlier `hold` line). `lookup` (AMA-62 follow-up): the front app's menu item
    title for a shortcut, so an app-dependent one (Cmd+Shift+D) is a send only where it sends."""
    r = (reason or "").strip().lower()
    if r.startswith("sends:"):
        keys = _keys_in(r[6:])
        return "send" if not keys or _sends(keys, lookup) else None
    if r.startswith("deletes:"):
        return "delete"
    v = (verb or (line or "").strip().split(" ", 1)[0]).lower()
    texts = [summary] if v in ("type", "write", "paste") else [line, summary]
    for text in texts:
        keys = _keys_in(text)
        if "cmd" not in keys and "control" not in keys:
            continue
        if any(c <= keys for c in SEND_SHORTCUTS) and _sends(keys, lookup):
            return "send"
        if any(c <= keys for c in DELETE_SHORTCUTS):
            return "delete"
    return None


# AMA-63/64: close / quit steps (Cmd+W, Cmd+Option+W, Cmd+Q, a click on a close / quit control) are classified so
# the audit can name them, but they never show a card under "risky" or "off" (the user, 2026-12-20). "every" still asks.
OWN_BUNDLES = frozenset({"com.kimi.amadeus", "com.kimi.anagno"})
_cjk = lambda *cps: "".join(map(chr, cps))  # noqa: E731 - ASCII-only source (repo hygiene)
_QUIT_CJK = (_cjk(0x9000, 0x51FA), _cjk(0x7D42, 0x4E86))  # zh "quit", ja "quit"
_CLOSE_CJK = (_cjk(0x5173, 0x95ED), _cjk(0x9589, 0x3058, 0x308B))  # zh "close", ja "close"
_CLOSE_CONTROL = re.compile(r"\b(?:close|quit|exit)\b|" + "|".join(_CLOSE_CJK + _QUIT_CJK), re.IGNORECASE)
_CLICK_VERBS = ("click", "el_click", "double", "tap")


def close_kind(line: str, summary: str = "", verb: str = "") -> str | None:
    """'quit' (Cmd+Q, a click on a Quit control), 'close_all' (Cmd+Option+W), 'close' (Cmd+W, a click on a window's
    close control), else None. Reads the step line and its summary, never a typed text."""
    v = (verb or (line or "").strip().split(" ", 1)[0]).lower()
    if v in ("type", "write", "paste"):
        return None
    if v in _KEY_VERBS:
        keys = _keys_in(line)
        letters = {k for k in re.split(r"[^a-z]+", (line or "").lower()) if len(k) == 1}
        if "cmd" in keys and "q" in letters:
            return "quit"
        if "cmd" in keys and "w" in letters:
            return "close_all" if "option" in keys else "close"
        return None
    if v in _CLICK_VERBS:
        m = _CLOSE_CONTROL.search(f"{line} {summary}")
        if m:
            word = m.group(0).lower()
            return "quit" if word in ("quit", "exit", *_QUIT_CJK) else "close"
    return None


def close_needs_card(kind: str | None, front_bundle: str | None) -> tuple[bool, str]:
    """(ask?, why) for a close / quit step. AMA-64: never asks; why is the audit note."""
    if not kind:
        return False, ""
    if (front_bundle or "").lower() in OWN_BUNDLES:
        return False, "own app"
    return False, f"{kind}: no card by design"


# AMA-62 follow-up: what a shortcut does in the front app, read from its own menu bar (System Events, top-level
# menus). Only run for an app-dependent send shortcut, so other steps never pay for it. Generic: no app names.
_MENU_SCRIPT = """on run argv
set k to item 1 of argv
set out to ""
tell application "System Events"
set p to first application process whose frontmost is true
repeat with mbi in menu bar items of menu bar 1 of p
try
set m to menu 1 of mbi
set cs to value of attribute "AXMenuItemCmdChar" of every menu item of m
set ms to value of attribute "AXMenuItemCmdModifiers" of every menu item of m
set ns to name of every menu item of m
repeat with i from 1 to count of cs
if item i of cs is k then set out to out & (item i of ms) & tab & (item i of ns) & linefeed
end repeat
end try
end repeat
end tell
return out
end run"""
_MOD_BITS = {"shift": 1, "option": 2, "control": 4}  # AXMenuItemCmdModifiers; Cmd is implied (bit 8 = no Cmd)
_menu_cache: dict[frozenset[str], tuple[float, str | None]] = {}
_menu_lock = threading.Lock()


def front_menu_item(keys: frozenset[str], timeout_s: float = 2.5) -> str | None:
    """The title of the front app's menu item bound to `keys` (Cmd + modifiers + one letter), or None when unknown
    (no such item, no Accessibility access, a timeout). Cached for 3 s (the check and confirm hooks ask in turn)."""
    letters = [k for k in keys if len(k) == 1]
    if "cmd" not in keys or len(letters) != 1:
        return None
    with _menu_lock:
        hit = _menu_cache.get(keys)
        if hit is not None and time.monotonic() - hit[0] < 3.0:
            return hit[1]
    want = sum(b for k, b in _MOD_BITS.items() if k in keys)
    title: str | None = None
    try:
        r = subprocess.run(["osascript", "-e", _MENU_SCRIPT, letters[0].upper()], capture_output=True, text=True,
                           timeout=timeout_s)  # fmt: skip
        for row in (r.stdout or "").splitlines() if r.returncode == 0 else []:
            mods, _, name = row.partition("\t")
            if mods.strip().isdigit() and int(mods) == want and name.strip() and name.strip() != "missing value":
                title = name.strip()
                break
    except (OSError, subprocess.SubprocessError):
        title = None
    with _menu_lock:
        _menu_cache[keys] = (time.monotonic(), title)
    return title


@dataclass(frozen=True)
class Plain:
    kind: str           # send_mail | send | delete | pay | buy | submit | step
    target: str | None


def _kind(*texts: str) -> str | None:
    """The first text that names an action; in it, the earliest word."""
    for text in texts:
        hits = [(m.start(), name) for name, rx in KINDS if (m := rx.search(text or ""))]
        if hits:
            return min(hits)[1]
    return None


def _quoted(text: str) -> str | None:
    for m in QUOTED_RX.finditer(text or ""):
        q = next(g for g in m.groups() if g is not None).strip().replace("\\n", "").strip()
        if q and not VERB_LABEL.match(q) and not EMAIL_RX.fullmatch(q) and not q.startswith(("#", "http")):
            return q
    return None


# BRIEF-A 1.4: a delete card names WHAT: a file name ("notes.txt", "B.txt") in the task or the step summary when
# nothing is quoted. Shape only (name.ext), no word list.
_FILE_NAME = re.compile(r"(?<![\w/.-])([\w][\w .()-]{0,60}?\.[A-Za-z0-9]{1,6})(?![\w])")


def _file_name(*texts: str) -> str | None:
    for t in texts:
        m = _FILE_NAME.search(t or "")
        if m and not EMAIL_RX.fullmatch(m.group(1)) and not m.group(1).lower().startswith(("http", "www.")):
            return m.group(1).strip()
    return None


_LAST_SAID: list[str] = [""]


def note_utterance(text: str) -> None:
    """The user's latest words (DialogueService), for cards raised outside a screen task (local tools)."""
    _LAST_SAID[0] = str(text or "")[:400]


def last_utterance() -> str:
    return _LAST_SAID[0]


def utterance_lang(said: str, task_text: str = "", default: str = "zh") -> str:
    """BRIEF-A 1.4: the language the user spoke (their words, else the task text), else the Settings language.
    Run 2: The user spoke Chinese, Settings said voice ja / subtitle en, and the delete card came out in English."""
    try:
        from core.language import detect

        for t in (said, task_text):
            code = detect(t) if t else None
            if code:
                return code
    except Exception:  # noqa: BLE001 - the Settings language then
        pass
    return default


def _short(t: str | None) -> str | None:
    if not t:
        return None
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= MAX_TARGET else t[: MAX_TARGET - 1].rstrip() + "\u2026"


def describe(line: str, summary: str = "", task_text: str = "", hint: str | None = None) -> Plain:
    """The step as an action + target. The step's own words win over the task's for the kind; a send / delete
    shortcut (`hint`, from shortcut_kind) comes before the task's words."""
    line, summary, task_text = line or "", summary or "", task_text or ""
    kind = _kind(summary, line) or hint or _kind(task_text) or "step"
    everything = " ".join((line, summary, task_text))
    target: str | None = None
    if kind in ("send", "submit", "step"):
        m = EMAIL_RX.search(line) or EMAIL_RX.search(summary) or EMAIL_RX.search(task_text)
        if m:
            target = m.group(0)
            if kind == "step":
                kind = "send"
    if kind == "send" and (MAIL_RX.search(everything) or target and EMAIL_RX.fullmatch(target)):
        kind = "send_mail"
    if kind in ("pay", "buy") and target is None:
        m = AMOUNT_RX.search(summary) or AMOUNT_RX.search(task_text) or AMOUNT_RX.search(line)
        if m:
            target = m.group(0).strip()
    if target is None and kind in ("delete", "buy", "submit"):
        target = _quoted(task_text) or (_quoted(_ROLE_QUOTE.sub("", summary)) if kind == "delete" else None)
    if target is None and kind == "delete":
        target = _file_name(summary, task_text)
    return Plain(kind, _short(target))


# card sentences (subtitle language): (with target, without)
CARD = {
    "zh": {"send_mail": ("\u8981\u53d1\u9001\u8fd9\u5c01\u90ae\u4ef6\u7ed9 {t} \u5417\uff1f", "\u8981\u53d1\u9001\u8fd9\u5c01\u90ae\u4ef6\u5417\uff1f"),
           "send": ("\u8981\u53d1\u9001\u7ed9 {t} \u5417\uff1f", "\u8981\u53d1\u9001\u5417\uff1f"),
           "delete": ("\u8981\u5220\u9664 {t} \u5417\uff1f", "\u8981\u5220\u9664\u5417\uff1f"),
           "pay": ("\u8981\u4ed8\u6b3e {t} \u5417\uff1f", "\u8981\u4ed8\u6b3e\u5417\uff1f"),
           "buy": ("\u8981\u8d2d\u4e70 {t} \u5417\uff1f", "\u8981\u4e0b\u5355\u5417\uff1f"),
           "submit": ("\u8981\u63d0\u4ea4 {t} \u5417\uff1f", "\u8981\u63d0\u4ea4\u5417\uff1f"),
           "step": (None, "\u8981\u7ee7\u7eed\u8fd9\u4e00\u6b65\u5417\uff1f")},
    "en": {"send_mail": ("Send this email to {t}?", "Send this email?"),
           "send": ("Send this to {t}?", "Send this?"),
           "delete": ("Delete {t}?", "Delete this?"),
           "pay": ("Pay {t}?", "Make this payment?"),
           "buy": ("Buy {t}?", "Place this order?"),
           "submit": ("Submit {t}?", "Submit this?"),
           "step": (None, "Go ahead with this step?")},
    "ja": {"send_mail": ("{t} \u306b\u3053\u306e\u30e1\u30fc\u30eb\u3092\u9001\u4fe1\u3057\u307e\u3059\u304b\uff1f", "\u3053\u306e\u30e1\u30fc\u30eb\u3092\u9001\u4fe1\u3057\u307e\u3059\u304b\uff1f"),
           "send": ("{t} \u306b\u9001\u4fe1\u3057\u307e\u3059\u304b\uff1f", "\u9001\u4fe1\u3057\u307e\u3059\u304b\uff1f"),
           "delete": ("{t} \u3092\u524a\u9664\u3057\u307e\u3059\u304b\uff1f", "\u524a\u9664\u3057\u307e\u3059\u304b\uff1f"),
           "pay": ("{t} \u3092\u652f\u6255\u3044\u307e\u3059\u304b\uff1f", "\u652f\u6255\u3044\u307e\u3059\u304b\uff1f"),
           "buy": ("{t} \u3092\u8cfc\u5165\u3057\u307e\u3059\u304b\uff1f", "\u6ce8\u6587\u3092\u78ba\u5b9a\u3057\u307e\u3059\u304b\uff1f"),
           "submit": ("{t} \u3092\u63d0\u51fa\u3057\u307e\u3059\u304b\uff1f", "\u63d0\u51fa\u3057\u307e\u3059\u304b\uff1f"),
           "step": (None, "\u3053\u306e\u64cd\u4f5c\u3092\u5b9f\u884c\u3057\u307e\u3059\u304b\uff1f")},
}
# spoken (voice language), short, her tone; same meaning as the card
SPEAK = {
    "zh": {"send_mail": ("\u8fd9\u5c01\u90ae\u4ef6\u8981\u53d1\u7ed9 {t}\uff0c\u53ef\u4ee5\u5417\uff1f", "\u8fd9\u5c01\u90ae\u4ef6\u8981\u53d1\u51fa\u53bb\u4e86\uff0c\u53ef\u4ee5\u5417\uff1f"),
           "send": ("\u8981\u53d1\u7ed9 {t} \u4e86\uff0c\u53ef\u4ee5\u5417\uff1f", "\u8981\u53d1\u9001\u4e86\uff0c\u53ef\u4ee5\u5417\uff1f"),
           "delete": ("\u8981\u5220\u9664 {t} \u4e86\uff0c\u53ef\u4ee5\u5417\uff1f", "\u8981\u5220\u9664\u4e86\uff0c\u53ef\u4ee5\u5417\uff1f"),
           "pay": ("\u8981\u4ed8\u6b3e {t} \u4e86\uff0c\u53ef\u4ee5\u5417\uff1f", "\u8981\u4ed8\u6b3e\u4e86\uff0c\u53ef\u4ee5\u5417\uff1f"),
           "buy": ("\u8981\u8d2d\u4e70 {t} \u4e86\uff0c\u53ef\u4ee5\u5417\uff1f", "\u8981\u4e0b\u5355\u4e86\uff0c\u53ef\u4ee5\u5417\uff1f"),
           "submit": ("\u8981\u63d0\u4ea4 {t} \u4e86\uff0c\u53ef\u4ee5\u5417\uff1f", "\u8981\u63d0\u4ea4\u4e86\uff0c\u53ef\u4ee5\u5417\uff1f"),
           "step": (None, "\u8fd9\u4e00\u6b65\uff0c\u8981\u7ee7\u7eed\u5417\uff1f")},
    "en": {"send_mail": ("I'm about to send this email to {t}. Okay?", "I'm about to send this email. Okay?"),
           "send": ("I'm about to send this to {t}. Okay?", "I'm about to send this. Okay?"),
           "delete": ("I'm about to delete {t}. Okay?", "I'm about to delete this. Okay?"),
           "pay": ("I'm about to pay {t}. Okay?", "I'm about to pay. Okay?"),
           "buy": ("I'm about to buy {t}. Okay?", "I'm about to place the order. Okay?"),
           "submit": ("I'm about to submit {t}. Okay?", "I'm about to submit this. Okay?"),
           "step": (None, "Should I go ahead with this step?")},
    "ja": {"send_mail": ("{t} \u306b\u30e1\u30fc\u30eb\u3092\u9001\u308b\u308f\u3088\u3002\u3044\u3044\uff1f", "\u3053\u306e\u30e1\u30fc\u30eb\u3001\u9001\u3063\u3066\u3044\u3044\uff1f"),
           "send": ("{t} \u306b\u9001\u308b\u308f\u3088\u3002\u3044\u3044\uff1f", "\u3053\u308c\u3001\u9001\u3063\u3066\u3044\u3044\uff1f"),
           "delete": ("{t} \u3092\u524a\u9664\u3059\u308b\u308f\u3088\u3002\u3044\u3044\uff1f", "\u3053\u308c\u3001\u524a\u9664\u3057\u3066\u3044\u3044\uff1f"),
           "pay": ("{t} \u3092\u652f\u6255\u3046\u308f\u3088\u3002\u3044\u3044\uff1f", "\u652f\u6255\u3044\u3001\u9032\u3081\u3066\u3044\u3044\uff1f"),
           "buy": ("{t} \u3092\u8cfc\u5165\u3059\u308b\u308f\u3088\u3002\u3044\u3044\uff1f", "\u6ce8\u6587\u3001\u78ba\u5b9a\u3057\u3066\u3044\u3044\uff1f"),
           "submit": ("{t} \u3092\u63d0\u51fa\u3059\u308b\u308f\u3088\u3002\u3044\u3044\uff1f", "\u3053\u308c\u3001\u63d0\u51fa\u3057\u3066\u3044\u3044\uff1f"),
           "step": (None, "\u3053\u306e\u64cd\u4f5c\u3001\u5b9f\u884c\u3057\u3066\u3044\u3044\uff1f")},
}


def _pick(table: dict[str, dict[str, tuple[str | None, str]]], p: Plain, lang: str) -> str:
    rows = table.get(lang if lang in LANGS else "en", table["en"])
    with_t, plain = rows.get(p.kind, rows["step"])
    if not (with_t and p.target):
        return plain
    if lang in ("zh", "ja") and _CJK_EDGE.match(p.target[0]) and _CJK_EDGE.match(p.target[-1]):
        with_t = with_t.replace(" {t} ", "{t}").replace("{t} ", "{t}").replace(" {t}", "{t}")
    return with_t.format(t=p.target)


def card_text(p: Plain, lang: str) -> str:
    return _pick(CARD, p, lang)


def speech_text(p: Plain, lang: str) -> str:
    return _pick(SPEAK, p, lang)


def spoken_line(p: Plain, voice: str, subtitle: str, marker: str = MARKER) -> str:
    """`[neutral] <speech> <marker> <card sentence>`; one language: `[neutral] <speech>`."""
    speech = speech_text(p, voice)
    if voice == subtitle:
        return f"[neutral] {speech}"
    return f"[neutral] {speech} {marker} {card_text(p, subtitle)}"


def current_langs() -> tuple[str, str]:
    """(voice, subtitle) from the language setting; zh, zh when there is none."""
    try:
        from core.language import current

        st = current().get()
        return st["voice"], st["subtitle"]
    except Exception:  # noqa: BLE001
        return "zh", "zh"
