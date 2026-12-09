"""Speech intent bridge: deterministic keyword matching on the user's own words (no LLM call).

The primary path is llm_actions.py: the conversation LLM puts <act>...</act> markup in its
reply. This keyword table is only the FALLBACK for a turn in which the LLM emitted no valid
action (never both in one turn). It spots explicit requests ("make it bigger", "push this
window away", "lights back on") and the sender delivers the matching Amadeus action to the
core hub (POST /intent/action, plus /lights/snooze for lights). If the hub is down the
action goes straight to hands (POST /action). Everything runs in a background thread with
1 s timeouts; errors are logged and ignored.

Standard library only (also imported by the Amadeus test suite). CJK keywords are written
as hex code points (see `_k`) because the repository bans CJK literals.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

log = logging.getLogger("amadeus.intent")

HUB_URL = "http://127.0.0.1:12394"
HANDS_URL = "http://127.0.0.1:12396"
SNOOZE_MIN = 60
MAX_WORDS = 6  # generic English words only count in short utterances...
MAX_CJK_CHARS = 8  # ...or short Chinese/Japanese ones, unless a context word is present
MAX_TEXT = 400  # longer input is never matched (pasted text, not a request)

# Context words that make generic verbs ("bigger", "push") clearly about the window/screen.
EN_CONTEXT = re.compile(r"\b(window|screen|yourself|app|display|brightness)\b")


def _k(*codes: str) -> tuple[str, ...]:
    """CJK keywords written as hex code points ("7a97 53e3" -> one word), ASCII-only source."""
    return tuple("".join(chr(int(c, 16)) for c in word.split()) for word in codes)


# window, screen, window(JA), screen(JA), brightness, display(JA), window(JA katakana)
CJK_CONTEXT = _k("7a97 53e3", "5c4f 5e55", "7a97", "753b 9762", "4eae 5ea6", "30c7 30a3 30b9 30d7 30ec 30a4",
                 "30a6 30a3 30f3 30c9 30a6")  # fmt: skip
# Phrases that make "bigger"/"louder" about something else (volume, font) -> generic rules never match.
CJK_EXCLUDE = _k("58f0 97f3", "97f3 91cf", "5b57 4f53", "5b57")  # sound, volume, font, character
EN_EXCLUDE = re.compile(
    r"\b(volume|louder|quieter|font|text|dark mode|dark theme)\b"
    r"|\b(bigger|larger|smaller|darker|brighter) (than|picture|deal|problem|issue|part|number|mode|theme)\b"
)
NEGATION = re.compile(r"^(don'?t|do not|never|no|please don'?t|no need to)\b")
CJK_NEGATION = _k("4e0d 8981", "522b", "4e0d 7528", "3057 306a 3044 3067")  # don't, don't, no need, don't (JA)

_THE = r"(this|that|the|my|your)"
# AMA-22 M1: study / sleep mode (the LLM's <act> is primary; these are only the fallback).
_MODE = r"(study|focus|studying) mode"
# Verb + "study/focus/sleep mode" first. Loose spoken phrases are EN_STUDY_LOOSE (skipped if negated).
EN_STUDY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("study_exit", re.compile(
        rf"\b((exit|leave|end|stop|quit|finish|turn off|switch off|close|cancel) (the |my )?{_MODE}"
        rf"|{_MODE} off|exit study(ing)?|stop studying|done studying|finished studying"
        rf"|(exit|leave|end|stop|quit|finish|turn off|switch off|close|cancel) (the |my )?sleep mode"
        rf"|sleep mode off)\b")),
    ("study", re.compile(
        rf"\b((enter|start|begin|turn on|switch on|go into|activate|open) (the |my )?{_MODE}|{_MODE} on|^{_MODE}$)\b")),
    ("sleep", re.compile(
        r"\b((enter|start|turn on|switch on|go into|activate) (the |my )?sleep mode|sleep mode on|^sleep mode$)\b")),
]
# "I want to study", "let's sleep", etc. Mid-utterance negation is checked in match_intent.
EN_STUDY_LOOSE: list[tuple[str, re.Pattern[str]]] = [
    ("study_exit", re.compile(
        r"\b(i('m| am) done (studying|focusing)|let'?s (stop|quit|finish|end) stud(?:y|ying)"
        r"|time to (stop|quit|finish|end) stud(?:y|ying)"
        r"|i (want|need) to (stop|quit|finish|end) stud(?:y|ying)|stop focusing|done focusing)\b")),
    ("study", re.compile(
        r"\b(i want to study|let'?s study|time to study|start studying"
        r"|i need to (study|focus)|i want to focus)\b|\bfocus mode\b")),
    ("sleep", re.compile(
        r"\b(i want to sleep|let'?s sleep|time to sleep|time for bed"
        r"|i need to sleep|go to sleep|i('m| am) going to (sleep|bed))\b")),
]
LOOSE_NEGATION = re.compile(r"\b(don'?t|do not|never|no need to)\b")
# study mode, focus mode, study mode (JA)
CJK_STUDY = _k("5b66 4e60 6a21 5f0f", "4e13 6ce8 6a21 5f0f", "52c9 5f37 30e2 30fc 30c9")
# exit, close, end, turn off, stop, end (JA)
CJK_STUDY_EXIT = _k("9000 51fa", "5173 95ed", "7ed3 675f", "5173 6389", "505c 6b62", "7d42 308f")
CJK_SLEEP = _k("7761 7720 6a21 5f0f", "7761 89c9 6a21 5f0f")  # sleep mode x2
# (intent, pattern, generic). Generic patterns need a short utterance or a context word and
# are skipped when EN_EXCLUDE matches. Explicit patterns are tried first, then generic ones.
EN_RULES: list[tuple[str, re.Pattern[str], bool]] = [
    ("lights", re.compile(
        r"\b(turn (the )?lights? (back )?on|lights? back on|undim|un-dim"
        r"|(turn|bring|put) (the |screen |display )*brightness (back )?up|(raise|increase) (the )?(screen )?brightness"
        r"|brightness (back )?up|brighten (the |my |your )?(screen|display|lights?)"
        r"|(screen|display) (is )?too dark)\b"), False),
    ("dim", re.compile(
        r"\b(dim (the |my )?(screen|lights?|display)|lights? (down|off)"
        r"|(turn|bring|put) (the |screen |display )*brightness down|(lower|reduce|decrease) (the )?(screen )?brightness"
        r"|brightness down|(screen|display) (is )?too bright)\b"), False),
    ("reset", re.compile(
        r"\b(reset (your |the )?(window )?size|reset (your |the )?window|(normal|original|default|usual|regular) size)\b"),
        False),
    ("restore", re.compile(
        rf"\b((bring|put|move|slide) {_THE} window back|(bring|put) (that|this) one back|restore {_THE} window"
        r"|un-?dismiss)\b"), False),
    # Never "your window": that is her own window (hands refuses it anyway).
    ("dismiss", re.compile(
        r"\b((push|dismiss|move|shove|slide|hide) (this|that|the|my) window( away| aside| out of (my|the) way)?"
        r"|get (this|that|the|my) window (away|aside|out of (my|the) way)"
        r"|(push|move|shove|slide|get) (it|that|this) (away|aside|out of (my|the) way))\b"), False),
    ("grow", re.compile(r"\b(grow|enlarge) (the window|yourself|your window)\b"), False),
    ("shrink", re.compile(r"\b(shrink) (the window|yourself|your window)\b"), False),
    # generic
    ("lights", re.compile(r"\b(lights? on|brighten( it| up)?|brighter|too dark)\b"), True),
    ("dim", re.compile(r"\b(darker|too bright|dim it|dim down)\b"), True),
    ("restore", re.compile(r"\b((bring|put) (it|that) back)\b"), True),
    ("grow", re.compile(r"\b(bigger|larger|enlarge|zoom in)\b"), True),
    ("shrink", re.compile(r"\b(smaller|shrink|zoom out)\b"), True),
]
# (intent, keywords, generic, extra excludes for this rule)
CJK_RULES: list[tuple[str, tuple[str, ...], bool, tuple[str, ...]]] = [
    # brighten back, a bit brighter, turn up, brighter (JA), turn on the light, too dark,
    # brightness up x2, restore brightness, get brighter, turn on the light (JA)
    ("lights", _k("4eae 56de 6765", "4eae 4e00 70b9", "8c03 4eae", "660e 308b 304f", "5f00 706f", "592a 6697",
                  "4eae 5ea6 8c03 9ad8", "8c03 9ad8 4eae 5ea6", "6062 590d 4eae 5ea6", "53d8 4eae",
                  "96fb 6c17 3064 3051"), False, ()),  # fmt: skip
    # dim, a bit darker, go dark, darker (JA), too bright, brightness down x3, a little darker, glaring (JA) x2
    ("dim", _k("8c03 6697", "6697 4e00 70b9", "53d8 6697", "6697 304f", "592a 4eae", "4eae 5ea6 8c03 4f4e",
               "8c03 4f4e 4eae 5ea6", "964d 4f4e 4eae 5ea6", "6697 4e9b", "307e 3076 3057 3044",
               "7729 3057 3044"), False, ()),  # fmt: skip
    # restore size, original size, normal size, default size, original size (JA)
    ("reset", _k("6062 590d 5927 5c0f", "539f 6765 7684 5927 5c0f", "6b63 5e38 5927 5c0f", "9ed8 8ba4 5927 5c0f",
                 "5143 306e 5927 304d 3055"), False, ()),  # fmt: skip
    # bring back x2, put back, move back x2
    ("restore", _k("62ff 56de 6765", "62ff 56de", "653e 56de 6765", "632a 56de 6765", "79fb 56de 6765"), False, ()),
    # push away, wave away, push off, move away x3, move off x2, out of the way (JA) x2;
    # never when a door is pushed open (door, door JA)
    ("dismiss", _k("63a8 5f00", "6325 8d70", "63a8 8d70", "632a 5f00", "79fb 5f00", "62ff 5f00", "632a 8d70",
                   "79fb 8d70", "3069 304b 3057 3066", "3069 3051 3066"), True, _k("95e8", "30c9 30a2")),  # fmt: skip
    # bigger, enlarge, bigger (JA), turn bigger, a little bigger, enlarge (JA), zoom in (JA)
    ("grow", _k("5927 4e00 70b9", "653e 5927", "5927 304d 304f", "8c03 5927", "5927 4e9b",
                "62e1 5927", "30ba 30fc 30e0 30a4 30f3"), True, ()),  # fmt: skip
    # smaller, shrink, smaller (JA), turn smaller, a little smaller, shrink (JA), zoom out (JA)
    ("shrink", _k("5c0f 4e00 70b9", "7f29 5c0f", "5c0f 3055 304f", "8c03 5c0f", "5c0f 4e9b",
                  "7e2e 5c0f", "30ba 30fc 30e0 30a2 30a6 30c8"), True, ()),  # fmt: skip
]

ACTIONS: dict[str, dict[str, Any]] = {
    "grow": {"type": "window_self", "op": "grow"},
    "shrink": {"type": "window_self", "op": "shrink"},
    "reset": {"type": "window_self", "op": "reset"},
    "dismiss": {"type": "dismiss_window"},
    "restore": {"type": "window_restore"},
    "lights": {"type": "clear_overlay"},
    "dim": {"type": "dim", "level": 0.55, "fade_ms": 1200},
    "study": {"type": "study", "op": "enter"},  # AMA-22: hub POST /study/enter, not /intent/action
    "study_exit": {"type": "study", "op": "exit"},
    "sleep": {"type": "study", "op": "sleep"},
}
STUDY_OPS = ("enter", "exit", "sleep")
NOTES = {
    "grow": "window enlarged", "shrink": "window shrunk", "reset": "window size reset",
    "dismiss": "window pushed away", "restore": "window brought back", "lights": "lights back on",
}  # fmt: skip


def _is_cjk(ch: str) -> bool:
    return 0x3040 <= ord(ch) <= 0x30FF or 0x4E00 <= ord(ch) <= 0x9FFF


def match_intent(text: str) -> dict[str, Any] | None:
    """Return a copy of the action dict for an explicit request, else None.

    The result also carries "intent" (grow, shrink, reset, dismiss, restore, lights).
    """
    if not isinstance(text, str):
        return None
    t = " ".join(text.lower().split())
    if not t or len(t) > MAX_TEXT:
        return None
    t_en = " ".join(re.sub(r"[^\w\s'-]", " ", t.replace(chr(0x2019), "'")).split())
    words = t_en.split()
    cjk = "".join(ch for ch in t if _is_cjk(ch))
    if NEGATION.match(t_en) or any(n in t for n in CJK_NEGATION):
        return None
    for name, pattern in EN_STUDY_RULES:
        if pattern.search(t_en):
            return {**ACTIONS[name], "intent": name}
    if not LOOSE_NEGATION.search(t_en):
        for name, pattern in EN_STUDY_LOOSE:
            if pattern.search(t_en):
                return {**ACTIONS[name], "intent": name}
    if any(k in t for k in CJK_SLEEP):
        return {**ACTIONS["sleep"], "intent": "sleep"}
    if any(k in t for k in CJK_STUDY):
        name = "study_exit" if any(x in t for x in CJK_STUDY_EXIT) else "study"
        return {**ACTIONS[name], "intent": name}
    en_short_or_context = len(words) <= MAX_WORDS or bool(EN_CONTEXT.search(t_en))
    for want_generic in (False, True):
        for name, pattern, generic in EN_RULES:
            if generic != want_generic or not pattern.search(t_en):
                continue
            if generic and (EN_EXCLUDE.search(t_en) or not en_short_or_context):
                continue
            return {**ACTIONS[name], "intent": name}
    cjk_short_or_context = len(cjk) <= MAX_CJK_CHARS or any(c in t for c in CJK_CONTEXT)
    for want_generic in (False, True):
        for name, keys, generic, excludes in CJK_RULES:
            if generic != want_generic or not any(k in t for k in keys) or any(x in t for x in excludes):
                continue
            if generic and (any(x in t for x in CJK_EXCLUDE) or not cjk_short_or_context):
                continue
            return {**ACTIONS[name], "intent": name}
    return None


# --- LOCK1: a spoken yes / no to the open study lock card ------------------------------------
# Strict on purpose: the whole short utterance must consist of these words (plus politeness
# fillers). Anything else ("don't lock it yet, wait", "start studying", a question) is unclear
# and goes to the conversation LLM, which asks again. The core accepts the answer only while
# the card is open (POST /lock/voice), so a "yes" at any other time changes nothing.
LOCK_MAX_WORDS = 6
LOCK_MAX_CJK = 10
EN_LOCK_CONFIRM = frozenset({"yes", "yeah", "yep", "yup", "confirm", "confirmed", "ok", "okay", "sure", "lock", "start"})
EN_LOCK_STRONG = frozenset({"yes", "yeah", "yep", "yup", "confirm", "confirmed", "ok", "okay", "sure"})
EN_LOCK_CANCEL = frozenset({"no", "nope", "nah", "cancel", "stop", "not", "don't", "dont"})
EN_LOCK_FILLER = frozenset({"please", "it", "now", "do", "go", "ahead", "the", "lock", "right", "then"})
# JA / ZH confirm: yes x3, confirm (JA), lock it, lock, start it (JA), start (JA), please, okay (JA) x2;
# yes (ZH) x2, good, okay, confirm (ZH), lock it (ZH) x3, start (ZH), can, fine, mm, right
CJK_LOCK_CONFIRM = _k("306f 3044", "3046 3093", "3048 3048", "78ba 8a8d", "30ed 30c3 30af 3057 3066", "30ed 30c3 30af",
                      "59cb 3081 3066", "958b 59cb", "304a 9858 3044", "3044 3044 3088", "30aa 30c3 30b1 30fc",
                      "662f 7684", "662f", "597d 7684", "597d", "786e 8ba4", "9501 5427", "9501 5b9a", "9501",
                      "5f00 59cb", "53ef 4ee5", "884c", "55ef", "5bf9")  # fmt: skip
# JA / ZH cancel: no (JA) x2, cancel, stop it x2, stop, not now (JA), wait, quit; no, don't want, cancel (ZH),
# forget it, stop (ZH), don't, no need, wait (ZH), not good, not ok x2
CJK_LOCK_CANCEL = _k("3044 3044 3048", "3044 3084", "30ad 30e3 30f3 30bb 30eb", "3084 3081 3066", "6b62 3081 3066",
                     "30b9 30c8 30c3 30d7", "4eca 306f 3044 3044", "5f85 3063 3066", "3084 3081 308b",
                     "4e0d 8981", "53d6 6d88", "7b97 4e86", "505c", "522b", "4e0d 7528", "7b49 7b49",
                     "4e0d 597d", "4e0d 884c", "4e0d 53ef 4ee5", "4e0d")  # fmt: skip
# fillers: now (ZH), now (JA), ba, a, ya, le, de, please (ZH), ne, yo, wa, desu, please (JA) x2
CJK_LOCK_FILLER = _k("73b0 5728", "4eca 306f", "5427", "554a", "5440", "4e86", "7684", "8bf7", "306d", "3088", "308f",
                     "3067 3059", "304f 3060 3055 3044", "3057 3066")  # fmt: skip


def _segment_cjk(s: str) -> tuple[bool, bool] | None:
    """Split a CJK-only string into known lock words (longest first). (confirm seen, cancel seen) or None."""
    words = sorted({*((w, "y") for w in CJK_LOCK_CONFIRM), *((w, "n") for w in CJK_LOCK_CANCEL),
                    *((w, "f") for w in CJK_LOCK_FILLER)}, key=lambda x: -len(x[0]))  # fmt: skip
    yes = no = False
    i = 0
    while i < len(s):
        for w, kind in words:
            if s.startswith(w, i):
                yes, no = yes or kind == "y", no or kind == "n"
                i += len(w)
                break
        else:
            return None
    return yes, no


def match_lock_reply(text: Any) -> str | None:
    """"confirm" / "cancel" for a clear, short yes / no; None for anything unclear."""
    if not isinstance(text, str):
        return None
    t = " ".join(text.lower().replace(chr(0x2019), "'").split())
    if not t or len(t) > 80:
        return None
    cjk = "".join(ch for ch in t if _is_cjk(ch))
    latin = " ".join(re.sub(r"[^a-z' ]", " ", "".join(" " if _is_cjk(ch) else ch for ch in t)).split())
    yes = strong = no = False
    if latin:
        words = latin.replace("not now", "not").split()
        if len(words) > LOCK_MAX_WORDS:
            return None
        for w in words:
            if w in EN_LOCK_CANCEL:
                no = True
            elif w in EN_LOCK_CONFIRM:
                yes, strong = True, strong or w in EN_LOCK_STRONG
            elif w not in EN_LOCK_FILLER:
                return None
    if cjk:
        if len(cjk) > LOCK_MAX_CJK:
            return None
        seg = _segment_cjk(cjk)
        if seg is None:
            return None
        yes, strong, no = yes or seg[0], strong or seg[0], no or seg[1]
    if no and strong:
        return None  # "yes ... no": unclear
    if no:
        return "cancel"
    if yes:
        return "confirm"
    return None


# COREHEALTH: called when a POST to the hub fails to connect or times out (core down or hung). The bridge
# sets it to core_status.core_unreachable (marks the core offline, speaks the fixed line once). Never raises.
on_core_unreachable: Callable[[], Any] | None = None


def _core_unreachable(exc: BaseException) -> None:
    if not isinstance(exc, OSError) or isinstance(exc, urllib.error.HTTPError):
        return
    hook = on_core_unreachable
    if hook is None:
        return
    try:
        hook()
    except Exception:  # noqa: BLE001
        pass


def send_lock_reply(answer: str, *, poster: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
                    hub_url: str = HUB_URL, timeout_s: float = 1.0) -> bool:  # fmt: skip
    """POST /lock/voice. True when the core used the answer (the study lock card was open). Never raises."""
    try:
        reply = (poster or http_post_json)(f"{hub_url}/lock/voice", {"answer": answer}, timeout_s)
        return bool(reply.get("handled"))
    except Exception as exc:  # noqa: BLE001 - core down: the turn goes to the LLM as usual
        log.info("intent: lock/voice not delivered (%s)", type(exc).__name__)
        _core_unreachable(exc)
        return False


def http_post_json(url: str, body: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    """POST JSON, return the JSON reply ({} if none). Raises OSError when the server is not reachable."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never via a proxy
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json"})  # fmt: skip
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def note_for(intent: dict[str, Any]) -> str:
    return f"[system: {NOTES.get(intent.get('intent', ''), 'done')}]"


# --- sender ---------------------------------------------------------------------------

Poster = Callable[[str, dict[str, Any], float], int]


def http_post(url: str, body: dict[str, Any], timeout_s: float) -> int:
    """POST JSON, return the HTTP status. Raises OSError when the server is not reachable."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never via a proxy
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json"})  # fmt: skip
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def send_intent(
    intent: dict[str, Any], *, poster: Poster = http_post,
    hub_url: str = HUB_URL, hands_url: str = HANDS_URL, timeout_s: float = 1.0,
) -> str:  # fmt: skip
    """Deliver one matched intent. Returns "hub", "hands" or "failed". Never raises."""
    action = {k: v for k, v in intent.items() if k != "intent"}
    if action.get("type") == "task_done":  # AMA-20: today.json tick lives in the core only
        try:
            code = poster(f"{hub_url}/task/done", {"task": action.get("task")}, timeout_s)
            if 200 <= code < 300:
                return "hub"
            log.warning("intent: task_done answered %s", code)
        except Exception as exc:  # noqa: BLE001
            log.info("intent: task_done not delivered (%s)", type(exc).__name__)
            _core_unreachable(exc)
        return "failed"
    if action.get("type") == "study":  # AMA-22: study/sleep mode lives in the core only (no hands fallback)
        op = action.get("op")
        if op not in STUDY_OPS:
            return "failed"
        try:
            code = poster(f"{hub_url}/study/{op}", {"source": "speech"}, timeout_s)
            if 200 <= code < 300:
                return "hub"
            log.warning("intent: study/%s answered %s", op, code)
        except Exception as exc:  # noqa: BLE001
            log.warning("intent: study/%s not delivered (%s); is the core running?", op, type(exc).__name__)
            _core_unreachable(exc)
        return "failed"
    hub_error: BaseException | None = None
    try:
        try:
            code = poster(f"{hub_url}/intent/action", action, timeout_s)
            if intent.get("intent") == "lights":
                poster(f"{hub_url}/lights/snooze", {"minutes": SNOOZE_MIN}, timeout_s)
            if 200 <= code < 300:
                return "hub"
            log.warning("intent: hub answered %s for %s; trying hands", code, action)
        except OSError as exc:
            log.info("intent: hub not reachable (%s); trying hands", type(exc).__name__)
            hub_error = exc
        code = poster(f"{hands_url}/action", action, timeout_s)
        if 200 <= code < 300:
            return "hands"
        if hub_error is not None:
            _core_unreachable(hub_error)
        return "failed"
    except Exception as exc:  # noqa: BLE001 - never disturb the conversation
        log.warning("intent: send failed: %s: %s", type(exc).__name__, exc)
        if hub_error is not None:
            _core_unreachable(hub_error)
        return "failed"


def handle_user_text(text: Any, *, send: Callable[[dict[str, Any]], Any] | None = None) -> dict[str, Any] | None:
    """Match and, if matched, send in a daemon thread. Returns the intent (or None) at once."""
    try:
        answer = match_lock_reply(text)
        if answer is not None:  # LOCK1: offer it to the open study lock card (ignored when none is open)
            threading.Thread(target=send_lock_reply, args=(answer,), daemon=True).start()
            return {"type": "lock_voice", "answer": answer, "intent": "lock_" + answer}
    except Exception:  # noqa: BLE001
        pass
    try:
        intent = match_intent(text) if isinstance(text, str) else None
    except Exception:  # noqa: BLE001
        return None
    if intent is not None:
        threading.Thread(target=send or send_intent, args=(intent,), daemon=True).start()
    return intent
