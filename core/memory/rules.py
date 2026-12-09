"""MEM phase A: what the user's words mean for memory (explicit commands) and what may never be stored.

All patterns are written with \\u escapes (the repository is ASCII only). EN / JA / ZH.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# --- never stored: passwords, card numbers, API keys / tokens, bank and government ID numbers -------
# MEMFIX4: plain long numbers (dates, student IDs, course codes, phone-style numbers) are allowed; a card number must
# pass the Luhn check.
_SENSITIVE = [
    re.compile(r"(?i)\b(password|passcode|passwd|pin code|pin number|security code|cvv|cvc)\b"),
    re.compile("\u30d1\u30b9\u30ef\u30fc\u30c9|\u6697\u8a3c\u756a\u53f7|\u5bc6\u7801|\u53e3\u4ee4"),  # JA / ZH password
    re.compile(r"(?i)\b[A-CEGHJ-PR-TW-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b"),   # UK National Insurance
    re.compile(r"(?i)\b(passport|national insurance|social security|ssn|iban|sort code)\b.{0,20}\d"),
    re.compile(r"(?i)\bGB\d{2}[A-Z]{4}\d{14}\b"),                 # UK IBAN
    re.compile("\u8eab\u4efd\u8bc1|\u62a4\u7167\u53f7|\u30de\u30a4\u30ca\u30f3\u30d0\u30fc"),  # ZH ID card, passport no., JA My Number
    # API keys / tokens: well-known prefixes, a JWT, or a "key / token / secret" followed by a long value
    re.compile(r"\b(?:sk|pk|rk)[-_](?:live[-_]|test[-_]|proj[-_]|ant[-_])?[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abposr]-[A-Za-z0-9-]{10,}|"
               r"AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|glpat-[A-Za-z0-9_-]{20,})"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),
    re.compile(r"(?i)\b(?:api[ _-]?key|access[ _-]?key|secret[ _-]?key|client[ _-]?secret|auth[ _-]?token|"
               r"access[ _-]?token|bearer|private[ _-]?key|token)\b\W{0,5}(?:is\W{0,3})?"
               r"(?=[A-Za-z_\-./+=]*\d)[A-Za-z0-9_\-./+=]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
# card-like: 13-19 digits in one run, in groups of four, or the 4-6-5 layout (a date such as 2026-12-09 is not)
_CARD = re.compile(r"(?<![\d-])(?:\d{13,19}|\d{4}(?:[ -]\d{4}){2}[ -]\d{1,7}|\d{4}[ -]\d{6}[ -]\d{4,5})(?!\d)")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _has_card(text: str) -> bool:
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and len(set(digits)) > 1 and _luhn(digits):
            return True
    return False

# --- sensitive topics: only when the user explicitly says "remember" ------------------------------
_HEALTH = re.compile(
    r"(?i)\b(diagnos\w*|illness|disease|medication|medicine|therapy|therapist|depress\w*|anxiety|adhd|pregnan\w*|"
    r"disorder|allerg\w*|surgery|hospital)\b|"
    "\u75c5\u6c17|\u85ac|\u901a\u9662|\u3046\u3064|\u75c5|\u836f|\u533b\u9662|\u6291\u90c1|\u7126\u8651|\u6000\u5b55"
)


def is_secret(text: str) -> bool:
    return any(rx.search(text) for rx in _SENSITIVE) or _has_card(text)


def is_sensitive_topic(text: str) -> bool:
    return bool(_HEALTH.search(text))


# --- explicit commands ------------------------------------------------------------------------
@dataclass(frozen=True)
class Command:
    kind: str   # "remember" | "forget" | "recall"
    arg: str
    lead: bool = True   # the keyword leads the sentence ("remember that ..."): a clear case for the fast path


# MEMFIX: a cheap pre-filter. A hit only means "maybe a memory command": the LLM interprets it (it can say "none").
# MEMFIX4: tightened. The bare words (remember / forget / delete / memory, ZH \u8bb0 \u5fd8 \u5220) also hit everyday
# chatter ("I remember the old days", "I forgot my keys", "delete this file", ZH notebook / diary / "I forgot"), which
# then cost an LLM call each turn. Now a hit needs a request form: the verb leads the message, follows a request word
# (please, can you, I want you to, don't ...), ends it ("..., remember that"), or the message is about the
# companion's memory or notes. ZH / JA: the request forms of remember / forget / note down / delete.
# "don't / never / always" count only at the start ("I don't remember", "I always forget my keys" are chatter)
_LEAD = (r"^\W*(?:(?:hey|hi|hello|ok(?:ay)?|so|and|also|oh|um+|well|right|alright|please|pls|don'?t|do\s+not|"
         r"never|always)\b\W*)*")  # fmt: skip
_ASK = (r"\b(?:please|pls|can\s+you|could\s+you|will\s+you|would\s+you|you\s+should|you\s+need\s+to|you\s+must|"
        r"(?:want|need|would\s+like|'d\s+like)\s+you\s+to|make\s+sure\s+you)\s+(?:(?:also|always|to|just|not)\s+)*")  # fmt: skip
_VERB = (r"(?:remember|forget(?!\s+(?:about\s+)?it\W*$)|memori[sz]e|note\s+(?:(?:it|this|that)\s+)?down|"
         r"write\s+(?:it|this|that)\s+down|keep\s+(?:it|this|that)\s+in\s+mind)")
_PREFILTER = re.compile(
    rf"(?i){_LEAD}{_VERB}\b|"                                                    # Remember that ... / Forget my ...
    rf"(?i:{_ASK}{_VERB}\b)|"                                                    # please / can you / don't ... remember
    r"(?i:\b(?:delete|erase|remove|wipe|clear)\b.{0,40}\b(?:memory|memories|notes?|what\s+you\s+(?:know|saved|stored))\b)|"
    r"(?i:\b(?:remember|memori[sz]e|note\s+down|keep\s+in\s+mind)\s+(?:that|this|it)\b\W*$)|"   # ..., remember that.
    r"(?i:\b(?:note|write)\s+(?:it|this|that)\s+down\b)|(?i:\bnote\s+down\b)|"
    r"(?i:\b(?:do|did|what|anything|everything)\s+(?:else\s+)?(?:do\s+|did\s+|have\s+)?you\s+(?:still\s+)?"
    r"(?:remember|know\s+about\s+me|have\s+(?:saved|stored|noted)|saved|stored|noted|wrote\s+down)\b)|"
    r"(?i:\b(?:your|the\s+companion'?s)\s+(?:memory|memories|notes?|files?)\b)|(?i:\b(?:from|in|to)\s+memory\b)|"
    # ZH: remember (\u8bb0\u4f4f \u8bb0\u4e00\u4e0b \u8bb0\u4e0b \u8bb0\u7740 \u5e2e\u6211\u8bb0), don't forget, forget (\u5fd8\u6389, \u5fd8\u8bb0 not after \u6211 / before \u4e86),
    # recall (\u4f60\u8bb0\u5f97 / \u4f60\u8fd8\u8bb0\u5f97), delete (\u5220\u6389, \u5220\u9664 near \u8bb0\u5fc6 / \u8bb0\u5f55 / \u7b14\u8bb0), memory (\u8bb0\u5fc6)
    "\u8bb0\u4f4f|\u8bb0\u4e00\u4e0b|\u8bb0\u4e0b|\u8bb0\u7740|\u5e2e\u6211\u8bb0|\u522b\u5fd8|\u4e0d\u8981\u5fd8|\u5fd8\u6389|(?<!\u6211)\u5fd8\u8bb0(?!\u4e86)|"
    "\u4f60(?:\u8fd8)?\u8bb0\u5f97|\u5220\u6389|\u5220\u9664.{0,10}(?:\u8bb0\u5fc6|\u8bb0\u5f55|\u7b14\u8bb0)|(?:\u8bb0\u5fc6|\u8bb0\u5f55|\u7b14\u8bb0).{0,10}\u5220|\u4f60(?:\u7684)?\u8bb0\u5fc6|\u8bb0\u5fc6(?:\u91cc|\u4e2d)|"
    # JA: \u899a\u3048\u3066 (remember / do you remember), \u5fd8\u308c\u3066 (forget it), \u30e1\u30e2\u3057\u3066 / \u30e1\u30e2\u3063\u3066 (note it), \u8a18\u61b6 (memory)
    "\u899a\u3048\u3066|\u5fd8\u308c\u3066|\u30e1\u30e2(?:\u3057|\u3063|\u3092|\u306b)|\u8a18\u61b6"
)


def prefilter(text: str) -> bool:
    return bool(_PREFILTER.search(text or ""))


# --- MEMFIX4: is a turn worth an auto-record LLM pass? -----------------------------------------------
# Cheap and generous: a turn is skipped only when it is short chatter with no sign of a personal fact or plan.
_TRIVIAL = re.compile(
    r"(?i)^\W*(?:(?:hi|hello|hey|yo|ok(?:ay)?|k|yes|yeah|yep|yup|no|nope|nah|sure|thanks?|thank\s+you|thx|ty|"
    r"cool|nice|great|good|fine|alright|right|lol|lmao|haha+|hmm+|um+|uh+|oh|ah|wow|bye|goodbye|good\s?night|"
    r"good\s+morning|morning|night|see\s+you|see\s+ya|later|cheers|please|sorry|what|why|how|really|i\s+see|"
    r"got\s+it|sounds\s+good|never\s?mind|nvm|me\s+too|same|indeed|exactly|true|of\s+course|go\s+on|continue|"
    r"stop|wait|again|test(?:ing)?|you\s+there|are\s+you\s+there)\b\W*)+$"
)
_PERSONAL = re.compile(
    r"(?i)\b(?:i|i'm|im|i've|i'll|i'd|my|me|mine|we|we're|our|us)\b|"
    r"\b(?:tomorrow|tonight|today|yesterday|next|this\s+(?:week|weekend|month|morning|afternoon|evening)|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekend|exam|deadline|appointment|meeting|"
    r"birthday|class|lecture|tutorial|course|friend|family|mum|mom|dad|brother|sister)\b|"
    r"\d|"
    # ZH / JA first person, dates and plans: \u6211 \u6211\u4eec \u660e\u5929 \u4eca\u5929 \u4e0b\u5468 \u5468 \u79c1 \u50d5 \u4ffa \u660e\u65e5 \u4eca\u65e5 \u6765\u9031
    "\u6211|\u660e\u5929|\u4eca\u5929|\u540e\u5929|\u4e0b\u5468|\u5468[\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u65e5\u672b]|\u79c1|\u50d5|\u4ffa|\u660e\u65e5|\u4eca\u65e5|\u6765\u9031"
)


def worth_recording(user_text: str) -> bool:
    """False only for short chatter (greetings, acknowledgements, fillers) or a message with no first-person / date /
    plan word at all and fewer than 4 words. Anything with a personal fact or plan sign goes to the model."""
    t = " ".join((user_text or "").split())
    if not t:
        return False
    if _TRIVIAL.match(t):
        return False
    if _PERSONAL.search(t):
        return True
    if t.rstrip().endswith(("?", "\uff1f")):   # a general question with no personal sign
        return False
    words = len(t.split()) if t.isascii() else len(t) // 2   # CJK: about 2 characters per word
    return words >= 4


# leading greetings / filler that must not end up in a stored fact
_GREETING = re.compile(
    r"(?i)^(?:(?:hello|hi|hey|ok(?:ay)?|so|um+|well|alright|right)\b[\s,!.]*)+|"
    "^(?:(?:\u4f60\u597d|\u60a8\u597d|\u55e8|\u54c8\u55bd|\u5582|\u90a3\u4e2a|\u5bf9\u4e86|\u597d\u7684|\u597d)[\uff0c,\uff01!\u3002.\\s]*)+|"
    "^(?:(?:\u3053\u3093\u306b\u3061\u306f|\u3082\u3057\u3082\u3057|\u306d\u3048|\u3042\u306e|\u3042\u3001)[\u3001,\uff01!\u3002\\s]*)+"
)


def strip_greeting(text: str) -> str:
    return _GREETING.sub("", (text or "").strip()).strip(_TRIM)


_TRIM = " \t\u3000.,!?\u3002\uff01\uff1f\u3001\"'\u300c\u300d"
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    # recall first ("what do you remember about X" also contains "remember")
    ("recall", re.compile(r"(?i)^\s*(?:hey,?\s*)?what\s+do\s+you\s+(?:remember|know)\s+about\s+(.+)$")),
    ("recall", re.compile(r"(?i)^\s*(?:do\s+you\s+remember|tell\s+me\s+what\s+you\s+remember\s+about)\s+(.+?)\??$")),
    # JA: X\u306b\u3064\u3044\u3066\u4f55\u3092\u899a\u3048\u3066\u308b / X\u306e\u3053\u3068\u899a\u3048\u3066\u308b?
    ("recall", re.compile("^(.+?)(?:\u306b\u3064\u3044\u3066|\u306e\u3053\u3068)(?:\u4f55\u3092|\u306a\u306b\u3092|\u3001)?"
                          "\u899a\u3048\u3066(?:\u308b|\u3044\u308b|\u307e\u3059)")),
    # ZH: \u5173\u4e8eX\u4f60\u8bb0\u5f97\u4ec0\u4e48 / \u4f60\u8bb0\u5f97X\u4ec0\u4e48 / \u4f60\u8fd8\u8bb0\u5f97X\u5417
    ("recall", re.compile("^\u5173\u4e8e(.+?)\u4f60(?:\u8fd8)?\u8bb0\u5f97(?:\u4ec0\u4e48|\u54ea\u4e9b)")),
    ("recall", re.compile("^\u4f60(?:\u8fd8)?\u8bb0\u5f97(.+?)(?:\u4ec0\u4e48|\u5417|\u54ea\u4e9b)")),
    # forget (not "don't forget", which is remember)
    ("forget", re.compile(r"(?i)^\s*(?:please\s+)?(?:forget|delete\s+(?:the\s+memory|what\s+you\s+know)\s+)(?:about\s+|that\s+)?(.+)$")),
    ("forget", re.compile("^(.+?)(?:\u306e\u3053\u3068)?(?:\u306f|\u3092)\u5fd8\u308c\u3066")),
    ("forget", re.compile("^(?:\u8bf7)?(?:\u5fd8\u6389|\u5fd8\u8bb0|\u522b\u8bb0\u4f4f|\u5220\u6389\u5173\u4e8e)(.+?)(?:\u7684\u8bb0\u5fc6)?$")),
    # remember
    ("remember", re.compile(r"(?i)^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:remember|don'?t\s+forget|note\s+down)\s+(?:that\s+)?(.+)$")),
    ("remember", re.compile("^(.+?)(?:\u3063\u3066|\u3068|\u3092|\u3053\u3068\u3092)?(?:\u899a\u3048\u3066(?:\u304a\u3044\u3066|\u304a\u3044\u3066\u306d|\u3066|\u304f\u308c|\u304a\u3044\u3066\u304f\u3060\u3055\u3044)?)\\s*[\u3002!\uff01]?$")),
    ("remember", re.compile("^(?:\u8bf7|\u5e2e\u6211)?(?:\u8bb0\u4f4f|\u8bb0\u4e00\u4e0b|\u8bb0\u4e0b)[\uff1a:\uff0c,]?(.+)$")),
    # ZH, trailing: X\uff0c\u8bb0\u4f4f / X\uff0c\u5e2e\u6211\u8bb0\u4e00\u4e0b
    ("remember", re.compile("^(.+?)[\uff0c,\u3002 ]*(?:\u8bf7|\u5e2e\u6211)?(?:\u8bb0\u4f4f|\u8bb0\u4e00\u4e0b|\u8bb0\u4e0b)(?:\u4e86|\u54e6|\u5427)?[\u3002!\uff01]?$")),
]
_VAGUE = {"it", "that", "this", "everything", "all", "about it", "\u305d\u308c", "\u8fd9\u4e2a", "\u90a3\u4e2a"}


def match_command(text: str) -> Command | None:
    t0 = (text or "").strip()
    if not t0 or len(t0) > 2000:
        return None
    t1 = strip_greeting(t0)
    for t in (t0, t1) if t1 and t1 != t0 else (t0,):
        c = _match(t, clear=(t is t0))
        if c is not None:
            return c
    return None


def _match(t: str, *, clear: bool) -> Command | None:
    for kind, rx in _PATTERNS:
        if len(t) > 300 and kind != "remember":   # MEMFIX4: a long message can still be an explicit "remember ..."
            continue
        m = rx.match(t)
        if not m:
            continue
        trailing = m.start(1) == 0 and kind == "remember"          # "X, remember" / "X\u3063\u3066\u899a\u3048\u3066\u304a\u3044\u3066"
        arg = m.group(1).strip(_TRIM)
        if kind == "remember":
            arg = strip_greeting(arg)
        if kind == "forget" and arg.lower().startswith(("about ",)):
            arg = arg[6:].strip(_TRIM)
        if kind in ("forget", "recall"):
            arg = re.sub(r"(?i)^(?:my|the|about)\s+", "", arg).strip(_TRIM)
            arg = re.sub("^(?:\u6211\u7684|\u79c1\u306e)", "", arg)
        if len(arg) < 2 or arg.lower() in _VAGUE:
            return None
        dont_forget = bool(re.match(r"(?i)\s*(?:please\s+)?don'?t\s+forget", t))   # ambiguous: the LLM decides
        return Command(kind, arg, lead=clear and not trailing and not dont_forget)
    return None


# --- where an explicit "remember" goes ---------------------------------------------------------
_PREF = re.compile(
    r"(?i)\b(i\s+(?:prefer|like|love|hate|dislike|don'?t\s+like|want\s+you)|call\s+me|don'?t\s+call|"
    r"(?:please\s+)?(?:don'?t|do\s+not|always|never)\s+(?:talk|speak|say|remind|wake|ask|use)|reply|answer\s+in|speak\s+(?:in|more|less))\b|"
    "\u597d\u304d|\u5acc\u3044|\u3067\u547c\u3093\u3067|\u559c\u6b22|\u4e0d\u559c\u6b22|\u8ba8\u538c|\u53eb\u6211|\u522b\u53eb|\u4e0d\u8981|\u8bf7\u7528"
)


def route(text: str, index: list[dict]) -> str:
    """profile.md / preferences.md, or an existing people/courses/projects file the text names."""
    low = text.lower()
    best = None
    for e in index:
        path = str(e.get("path", ""))
        if not path.startswith(("people/", "courses/", "projects/")):
            continue
        names = [path.rsplit("/", 1)[-1][:-3].replace("-", " ").replace("_", " ")] + list(e.get("aliases") or [])
        for n in names:
            n = str(n).lower().strip()
            if len(n) >= 2 and n in low and (best is None or len(n) > best[1]):
                best = (path, len(n))
    if best:
        return best[0]
    return "preferences.md" if _PREF.search(text) else "profile.md"
