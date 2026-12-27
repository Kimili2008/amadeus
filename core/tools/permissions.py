"""Tier enforcement for tool calls (spec v0.8.2 Part C.4), in code, never by prompt.

- read_only: validate args, run the handler, audit.
- needs_confirm: audit the request, publish `tool.pending` (the app shows a confirm card), wait for a
  tap (`resolve`) or a verbal / typed confirm (`offer_utterance`, a keyword matcher run before any LLM call);
  `tool.resolved` follows when the card is answered. No answer within `confirm_timeout_s` (30 s) = cancel.
  Barge-in cancels too. The outcome is audited.
- forbidden / unknown: rejected and audited; nothing runs.

Every call writes one structured JSON line to data/audit/actions.jsonl (source "tool").
"""

from __future__ import annotations

import re
import threading
import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from core.actions import ActionAudit
from core.clock import Clock
from core.tools.registry import Tier, ToolRegistry, validate_args

AUDIT_SOURCE = "tool"


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict[str, Any]
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])


@dataclass(frozen=True)
class ToolResult:
    call: ToolCall
    status: str  # ok | error | invalid | rejected | unknown | cancelled | timeout | denied
    data: Any = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def for_model(self) -> dict[str, Any]:
        return {"tool": self.call.name, "id": self.call.id, "status": self.status, "result": self.data}


# --- verbal confirm keywords (English, Japanese, Chinese; CJK built from code points: no CJK in source) ----

def _cp(*codes: int) -> str:
    return "".join(map(chr, codes))


CONFIRM_WORDS = (
    "yes", "yeah", "yep", "yup", "ok", "okay", "confirm", "sure", "go ahead", "do it", "allow", "approve",
    "proceed", "alright", "all right", "go for it", "delete it", "send it",
    _cp(0x306F, 0x3044),                     # hai
    _cp(0x3046, 0x3093),                     # un
    _cp(0x3048, 0x3048),                     # ee
    _cp(0x304A, 0x9858, 0x3044),             # onegai
    _cp(0x78BA, 0x8A8D),                     # kakunin
    _cp(0x3069, 0x3046, 0x305E),             # douzo
    _cp(0x30AA, 0x30C3, 0x30B1, 0x30FC),     # okke-
    _cp(0x3084, 0x3063, 0x3066),             # yatte
    _cp(0x6D88, 0x3057, 0x3066),             # keshite
    _cp(0x786E, 0x8BA4),                     # queren
    _cp(0x786E, 0x5B9A),                     # queding
    _cp(0x597D),                             # hao (whole-answer only: single CJK characters never match inside speech)
    _cp(0x597D, 0x7684),                     # hao de
    _cp(0x5BF9),                             # dui
    _cp(0x662F),                             # shi
    _cp(0x662F, 0x7684),                     # shi de
    _cp(0x53EF, 0x4EE5),                     # keyi (CONFIRM: the screen question ends in "keyi ma")
    _cp(0x884C),                             # xing
    _cp(0x540C, 0x610F),                     # tongyi
    _cp(0x5141, 0x8BB8),                     # yunxu
    _cp(0x7EE7, 0x7EED),                     # jixu
    _cp(0x6267, 0x884C),                     # zhixing
    _cp(0x6CA1, 0x95EE, 0x9898),             # mei wenti
    _cp(0x5220),                             # shan
    _cp(0x5220, 0x5427),                     # shan ba
    _cp(0x5220, 0x6389),                     # shan diao
    _cp(0x5220, 0x9664),                     # shanchu
    _cp(0x53D1),                             # fa (send)
    _cp(0x53D1, 0x5427),                     # fa ba
    _cp(0x3044, 0x3044),                     # ii (iie is a cancel word; the longest match wins)
)  # fmt: skip
CANCEL_WORDS = (
    "no", "nope", "nah", "cancel", "stop", "never mind", "don't", "dont", "deny", "reject", "abort", "not now",
    "no thanks", "do not",
    _cp(0x3044, 0x3044, 0x3048),             # iie
    _cp(0x3044, 0x3084),                     # iya
    _cp(0x30AD, 0x30E3, 0x30F3, 0x30BB, 0x30EB),  # kyanseru
    _cp(0x3084, 0x3081, 0x3066),             # yamete
    _cp(0x3084, 0x3081),                     # yame
    _cp(0x3044, 0x3089, 0x306A, 0x3044),     # iranai
    _cp(0x4E2D, 0x6B62),                     # chuushi
    _cp(0x7D50, 0x69CB),                     # kekkou (no thanks)
    _cp(0x53D6, 0x6D88),                     # quxiao
    _cp(0x4E0D),                             # bu (whole-answer only)
    _cp(0x4E0D, 0x8981),                     # buyao
    _cp(0x4E0D, 0x7528),                     # buyong
    _cp(0x7B97, 0x4E86),                     # suanle
    _cp(0x4E0D, 0x884C),                     # buxing
    _cp(0x4E0D, 0x53EF, 0x4EE5),             # bukeyi
    _cp(0x4E0D, 0x5BF9),                     # budui
    _cp(0x4E0D, 0x662F),                     # bushi
    _cp(0x4E0D, 0x5220),                     # bu shan
    _cp(0x522B),                             # bie
    _cp(0x522B, 0x5220),                     # bie shan
    _cp(0x522B, 0x53D1),                     # bie fa
    _cp(0x62D2, 0x7EDD),                     # jujue
    _cp(0x505C),                             # ting
    _cp(0x505C, 0x6B62),                     # tingzhi
    _cp(0x5148, 0x4E0D),                     # xian bu
    _cp(0x5148, 0x522B),                     # xian bie
    _cp(0x3060, 0x3081),                     # dame
    _cp(0x30C0, 0x30E1),                     # DAME
)  # fmt: skip
# Words that carry no yes / no of their own but may surround an answer ("hao de ba", "yes please", "hai, onegai
# shimasu"). An utterance made only of answer words and these is a whole answer.
FILLER_WORDS = (
    "please", "just", "it", "then", "that", "thats", "that's", "fine", "thanks", "thank", "you", "do", "go", "ahead",
    "the", "file", "delete", "send", "now", "oh", "um", "uh", "hmm", "well",
    _cp(0x5427), _cp(0x554A), _cp(0x5440), _cp(0x5462), _cp(0x561B), _cp(0x5566), _cp(0x4E86), _cp(0x54E6),
    _cp(0x5594), _cp(0x55EF), _cp(0x90A3), _cp(0x5C31), _cp(0x8BF7), _cp(0x7684), _cp(0x5457), _cp(0x54C8),
    _cp(0x76F4, 0x63A5), _cp(0x5427, 0x5427), _cp(0x4E5F),
    _cp(0x3088), _cp(0x306D), _cp(0x3067, 0x3059), _cp(0x3057, 0x307E, 0x3059), _cp(0x304F, 0x3060, 0x3055, 0x3044),
    _cp(0x3058, 0x3083), _cp(0x3042), _cp(0x3001),
)  # fmt: skip
# "en" / "um" alone (no other answer word) count as a yes when the whole utterance is fillers like these
WEAK_CONFIRM = (_cp(0x55EF), _cp(0x55EF, 0x55EF))
_MAX_KEYWORD_UTTERANCE = 24  # longer utterances are real speech, not a confirm answer (partial matches only)
_MAX_WHOLE_ANSWER = 60       # an utterance made only of answer words and fillers


def _scan(t: str) -> tuple[set[str], set[str], bool]:
    """Leftmost-longest scan of `t` over the answer and filler words. Returns (polarities of every hit,
    polarities of strong hits, whether every character was covered). Strong = ASCII words and CJK words of 2+
    characters (a single CJK character like hao / bu only counts when the whole utterance is an answer)."""
    entries = [(w, "confirm") for w in CONFIRM_WORDS] + [(w, "cancel") for w in CANCEL_WORDS] + \
        [(w, "") for w in FILLER_WORDS]
    entries.sort(key=lambda e: -len(e[0]))
    hits: set[str] = set()
    strong: set[str] = set()
    covered = True
    i, n = 0, len(t)
    while i < n:
        if t[i] == " ":
            i += 1
            continue
        for w, pol in entries:
            if not t.startswith(w, i):
                continue
            if w.isascii() and ((i > 0 and t[i - 1].isalnum()) or (i + len(w) < n and t[i + len(w)].isascii()
                                                                    and (t[i + len(w)].isalnum() or t[i + len(w)] == "'"))):
                continue  # ASCII words match whole words only ("no" never inside "know")
            if pol:
                hits.add(pol)
                if w.isascii() or len(w) >= 2:
                    strong.add(pol)
            i += len(w)
            break
        else:
            covered = False
            if t[i].isascii() and t[i].isalnum():
                while i < n and t[i] != " " and t[i].isascii():
                    i += 1
            else:
                i += 1
    return hits, strong, covered


def match_confirm_keyword(text: str) -> str | None:
    """'confirm', 'cancel' or None (not an answer, or both a yes and a no: ambiguous).

    A whole answer (only answer words and fillers, e.g. "hao", "shan ba", "bu yong le", "yes please") decides
    on any answer word; otherwise a short utterance (<= 24 characters) decides on its strong answer words only."""
    t = unicodedata.normalize("NFKC", text or "").strip().lower()
    t = re.sub(r"[\s.,!?~\u3001\u3002\uff01\uff1f\uff0c\u2026\u301c]+", " ", t).strip()
    t = t.replace("\u2019", "'")
    if not t or len(t) > _MAX_WHOLE_ANSWER:
        return None
    hits, strong, covered = _scan(t)
    if covered:
        if not hits and any(w in t for w in WEAK_CONFIRM):
            hits = {"confirm"}
        pols = hits
    elif len(t) <= _MAX_KEYWORD_UTTERANCE:
        pols = strong
    else:
        return None
    return next(iter(pols)) if len(pols) == 1 else None


# --- pending confirm ---------------------------------------------------------------------------------


@dataclass
class PendingConfirm:
    call: ToolCall
    turn_id: str | None
    _event: threading.Event = field(default_factory=threading.Event)
    outcome: str | None = None  # confirm | cancel | timeout | barge_in

    def resolve(self, outcome: str) -> bool:
        if self._event.is_set():
            return False
        self.outcome = outcome
        self._event.set()
        return True

    def wait(self, timeout_s: float) -> str:
        if not self._event.wait(timeout_s):
            self.resolve("timeout")
        return self.outcome or "timeout"


Emit = Callable[[str, dict[str, Any]], Any]


def _audit_params(args: Any) -> Any:
    """AMA-60: tool args as written to the audit: secret values redacted, long strings (file content) cut."""
    try:
        from core.tools.local import redact_deep

        out = redact_deep(dict(args))
        return {k: (v[:400] + "...[cut]" if isinstance(v, str) and len(v) > 400 else v) for k, v in out.items()}
    except Exception:  # noqa: BLE001 - audit must never fail a call
        return dict(args)


class PermissionGate:
    def __init__(self, registry: ToolRegistry, audit: ActionAudit, clock: Clock, *,
                 confirm_timeout_s: float = 30.0) -> None:  # fmt: skip
        self.registry = registry
        self.audit = audit
        self.clock = clock
        self.confirm_timeout_s = confirm_timeout_s
        self._lock = threading.Lock()
        self._pending: PendingConfirm | None = None

    # --- confirm-card hooks (app tap, verbal keyword, barge-in) ---------------------------------------

    @property
    def pending(self) -> PendingConfirm | None:
        return self._pending

    def resolve(self, call_id: str, confirmed: bool) -> bool:
        """The app's confirm card: tap confirm / cancel. False if nothing with that id is pending."""
        p = self._pending
        if p is None or p.call.id != call_id:
            return False
        return p.resolve("confirm" if confirmed else "cancel")

    def offer_utterance(self, text: str) -> bool:
        """Verbal confirm: run before any LLM call. True if the utterance answered the pending card."""
        p = self._pending
        if p is None:
            return False
        kw = match_confirm_keyword(text)
        if kw is None:
            return False
        return p.resolve(kw)

    def cancel_pending(self, reason: str = "barge_in") -> bool:
        p = self._pending
        return p.resolve(reason) if p is not None else False

    # --- execution ---------------------------------------------------------------------------------

    def execute(self, call: ToolCall, *, turn_id: str | None = None, emit: Emit | None = None,
                cancelled: Callable[[], bool] | None = None) -> ToolResult:  # fmt: skip
        """Run one model tool call under its fixed tier. Never raises."""
        tier = self.registry.tier_of(call.name)
        if tier is None:
            return self._done(call, None, "unknown", "no such tool", turn_id)
        if tier is Tier.FORBIDDEN:
            return self._done(call, tier, "rejected", "forbidden tier", turn_id)
        spec = self.registry.get(call.name)
        assert spec is not None
        err = validate_args(spec.schema, call.args)
        if err:
            return self._done(call, tier, "invalid", err, turn_id)
        if cancelled is not None and cancelled():
            return self._done(call, tier, "cancelled", "turn cancelled", turn_id)
        if tier is Tier.NEEDS_CONFIRM:
            outcome = self._await_confirm(call, turn_id, emit)
            if outcome != "confirm":
                status = "timeout" if outcome == "timeout" else "cancelled"
                return self._done(call, tier, status, f"confirm: {outcome}", turn_id)
        try:
            data = spec.handler(dict(call.args))
        except Exception as exc:  # noqa: BLE001 - a broken handler never stops the loop
            return self._done(call, tier, "error", f"{type(exc).__name__}", turn_id)
        status = "error" if isinstance(data, dict) and data.get("ok") is False else "ok"
        return self._done(call, tier, status, None, turn_id, data)

    def request_confirm(self, call: ToolCall, *, turn_id: str | None = None, emit: Emit | None = None) -> str:
        """SCREEN: the same confirm card for a step inside a running tool (screen control's risky steps).
        Returns confirm | cancel | timeout | barge_in | superseded. Audited like any confirm."""
        outcome = self._await_confirm(call, turn_id, emit)
        self._audit(call, Tier.NEEDS_CONFIRM, "confirmed" if outcome == "confirm" else outcome, None, turn_id)
        return outcome

    def _await_confirm(self, call: ToolCall, turn_id: str | None, emit: Emit | None) -> str:
        pending = PendingConfirm(call, turn_id)
        with self._lock:
            if self._pending is not None:
                self._pending.resolve("superseded")
            self._pending = pending
        self._audit(call, Tier.NEEDS_CONFIRM, "confirm_requested", None, turn_id)
        if emit is not None:
            emit("tool.pending", {"id": call.id, "name": call.name, "args": dict(call.args),
                                  "timeout_s": self.confirm_timeout_s, "turn_id": turn_id})  # fmt: skip
        outcome = "timeout"
        try:
            outcome = pending.wait(self.confirm_timeout_s)
            return outcome
        finally:
            with self._lock:
                if self._pending is pending:
                    self._pending = None
            if emit is not None:  # AMA-62: the app clears the card however it was answered (tap, voice, typing, timeout)
                try:
                    emit("tool.resolved", {"id": call.id, "name": call.name, "outcome": outcome, "turn_id": turn_id})
                except Exception:  # noqa: BLE001 - a broken sink never stops the gate
                    pass

    def record(self, name: str | None, params: Any, status: str, note: str | None, turn_id: str | None) -> None:
        """Audit something that never reached execute (a malformed call, a model error, the round cap)."""
        try:
            self.audit.record(ts=self.clock.now(), source=AUDIT_SOURCE, type=name, params=params, status=status,
                              batch_id=turn_id, note=note)  # fmt: skip
        except OSError:
            pass

    def _done(self, call: ToolCall, tier: Tier | None, status: str, note: str | None, turn_id: str | None,
              data: Any = None) -> ToolResult:  # fmt: skip
        self._audit(call, tier, status, note, turn_id)
        return ToolResult(call, status, data if status in ("ok", "error") and data is not None else note)

    def _audit(self, call: ToolCall, tier: Tier | None, status: str, note: str | None, turn_id: str | None) -> None:
        try:
            self.audit.record(ts=self.clock.now(), source=AUDIT_SOURCE, type=call.name, params=_audit_params(call.args),
                              status=status, batch_id=turn_id, note=note,
                              tier=tier.value if tier else None, call_id=call.id)  # fmt: skip
        except OSError:
            pass
