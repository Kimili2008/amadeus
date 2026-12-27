"""UI84S2: live voice state and formula steps for the app-native page (/ui) over the hub's SSE stream.

The core voice service and Swift app
report what happens; the core checks each report and publishes one SSE event, so /ui animates A2 and Orb B
live. Nothing here is stored or replayed.

POST routes (loopback only, like every hub route):

    POST /voice/state  {"state": "thinking" | "speaking" | "idle", "source"?}  -> SSE voice.state
    POST /voice/asr    {"text", "final"?: bool}                                -> SSE voice.asr
    POST /voice/mic    {"on": bool}                                            -> SSE voice.mic
    POST /formula      {"topic"?, "steps"?, "step"?, "close"?, "turn_id"?}     -> SSE formula

Formula event (the page's F1 drawer): `steps` is a list of `{"sec": title}` (a section heading) or
`{"tex": text}` (one derivation step); `step` is the index of the active `tex` step. A first event carries
`topic` + `steps` (opens the drawer); later events carry only `step` (moves the active step); `close: true`
closes it. Teaching Beats: a lesson's event also has `beats` (see `beats_event`): all of them so far. It is sent again with
the same `turn_id` for every beat that the model has finished, each time before that beat's `reply.delta`, whose `beat`
(and the `beat` of its voice.audio) says which one is being said. `formula_event` validates and trims; `publish_formula`
sends one from Python code.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

STATES = ("thinking", "speaking", "idle")
SOURCES = ("app", "core")
MAX_ASR = 2000
MAX_TOPIC = 120
MAX_STEPS = 60
MAX_SEC = 80
MAX_TEX = 400
MAX_TURN_ID = 80
ROUTES = ("voice/state", "voice/asr", "voice/mic", "formula")
EVENTS = ("voice.state", "voice.asr", "voice.mic", "formula")

Reply = tuple[int, dict[str, Any]]
Publish = Callable[[str, dict[str, Any]], Any]


class FormulaError(ValueError):
    """A formula payload the page cannot show (the message says why)."""


def formula_event(*, topic: Any = None, steps: Any = None, step: Any = None, close: Any = False,
                  turn_id: Any = None) -> dict[str, Any]:  # fmt: skip
    """The checked SSE `formula` payload. Raises FormulaError."""
    if close is True:
        out: dict[str, Any] = {"close": True}
        if isinstance(turn_id, str) and turn_id:
            out["turn_id"] = turn_id[:MAX_TURN_ID]
        return out
    out = {}
    if steps is not None:
        if not isinstance(steps, list) or not steps:
            raise FormulaError("steps must be a non-empty list")
        clean: list[dict[str, str]] = []
        for s in steps[:MAX_STEPS]:
            if isinstance(s, dict) and set(s) == {"sec"} and isinstance(s["sec"], str) and s["sec"].strip():
                clean.append({"sec": s["sec"].strip()[:MAX_SEC]})
            elif isinstance(s, dict) and set(s) == {"tex"} and isinstance(s["tex"], str) and s["tex"].strip():
                clean.append({"tex": s["tex"].strip()[:MAX_TEX]})
            else:
                raise FormulaError("each step must be {sec: text} or {tex: text}")
        n_tex = sum(1 for s in clean if "tex" in s)
        if n_tex == 0:
            raise FormulaError("steps need at least one tex step")
        out["topic"] = topic.strip()[:MAX_TOPIC] if isinstance(topic, str) else ""
        out["steps"] = clean
        if step is None:
            step = 0
    elif topic is not None:
        raise FormulaError("topic needs steps")
    if step is not None:
        if isinstance(step, bool) or not isinstance(step, int) or step < 0 or step >= MAX_STEPS:
            raise FormulaError("step must be a small non-negative integer")
        if "steps" in out and step >= sum(1 for s in out["steps"] if "tex" in s):
            raise FormulaError("step is past the last tex step")
        out["step"] = step
    if not out:
        raise FormulaError("nothing to show: give steps, step or close")
    if isinstance(turn_id, str) and turn_id:
        out["turn_id"] = turn_id[:MAX_TURN_ID]
    return out


# UI84FIX2: LaTeX the model writes inside a reply (`\(..\)`, `\[..\]`, `$$..$$`, `$..$`). Inline `$..$` must look
# like math (a backslash, ^, _, = or braces) and may not start or end with a space, so prices ("$5 and $10") stay text.
# As in ui/app.js: the words of \text{..}, \mbox{..} and the like are one piece (braces three deep), so a $ or \) inside
# them does not end the formula.
_TEXT = r"\\(?:text[a-z]*|[mh]box)\s*\{(?:[^{}\\]|\\.|\{(?:[^{}\\]|\\.|\{(?:[^{}\\]|\\.)*\})*\})*\}"
_SLASH = r"\\(?!(?:text[a-z]*|[mh]box)\s*\{)"      # any other backslash
_MATH = re.compile(
    r"\\\[(?P<d1>.+?)\\\]"
    r"|(?<!\\)\$\$(?P<d2>(?:[^\\$]|" + _TEXT + "|" + _SLASH + r".)+?)\$\$"      # no other $ inside
    r"|\\\((?P<i1>(?:[^\\]|" + _TEXT + "|" + _SLASH + r")+?)\\\)"
    r"|(?<![\\$\w])\$(?=\S)(?P<i2>(?:\\\$|" + _TEXT + "|" + _SLASH + r"|[^\\$\n]){1,400}?)(?<=[^\s\\])\$(?![\w$])",
    re.DOTALL,
)
_MATHY = re.compile(r"[\\^_={}]")
_WORDS = re.compile(r"\s+(?=.*[A-Za-z]{2})[A-Za-z\s,.;:'’-]+\s", re.DOTALL)      # between two stray $$: words, no formula


def tex_spans(text: str) -> list[str]:
    """Distinct LaTeX expressions in `text`, in order (a formula repeated in the subtitle counts once)."""
    out: list[str] = []
    seen: set[str] = set()
    for m in _MATH.finditer(text or ""):
        tex = next(g for g in m.groups() if g is not None).strip()
        if not tex or (m.group("i2") is not None and not _MATHY.search(tex.replace("\\$", ""))) or _WORDS.fullmatch(m.group("d2") or ""):
            continue
        key = re.sub(r"\s+", "", tex)
        if key not in seen:
            seen.add(key)
            out.append(tex[:MAX_TEX])
    return out


def formula_from_reply(text: str, *, topic: Any = None, turn_id: Any = None) -> dict[str, Any] | None:
    """The `formula` payload for a finished reply that contains LaTeX (all formulas shown, the last active), or None."""
    spans = tex_spans(text)[:MAX_STEPS]
    if not spans:
        return None
    title = " ".join(topic.split())[:MAX_TOPIC] if isinstance(topic, str) else ""
    return formula_event(topic=title, steps=[{"tex": t} for t in spans], step=len(spans) - 1, turn_id=turn_id)


def beats_event(beats: list[dict[str, str]], *, topic: Any = None, turn_id: Any = None) -> dict[str, Any]:
    """Teaching Beats: the `formula` payload of a lesson. `beats` = [{"spoken"?, "latex"?, "note"?}] in order; `steps` holds
    the same equations for a page that does not know beats (absent when there is no equation)."""
    title = " ".join(topic.split())[:MAX_TOPIC] if isinstance(topic, str) else ""
    # \\hl{x} (the changed term) is the page's own macro: plain LaTeX in `steps`
    steps = [{"tex": re.sub(r"\\hl(?=\s*\{)", "", b["latex"])[:MAX_TEX]} for b in beats if b.get("latex")]
    out: dict[str, Any] = {"topic": title, "beats": [dict(b) for b in beats], "step": 0}
    if steps:
        out["steps"] = steps
    if isinstance(turn_id, str) and turn_id:
        out["turn_id"] = turn_id[:MAX_TURN_ID]
    return out


def publish_formula(publish: Publish, **kw: Any) -> dict[str, Any]:
    """Validate and send one SSE `formula` event (e.g. `publish_formula(hub.publish, topic=..., steps=[...])`)."""
    payload = formula_event(**kw)
    publish("formula", payload)
    return payload


class VoiceBridge:
    """The four POST routes above. `publish` is the hub's SSE publish."""

    def __init__(self, publish: Publish | None = None) -> None:
        self.publish = publish
        self.last: dict[str, Any] = {"state": "idle", "mic": None}
        # NATIVE2: partial / final transcripts also go here (the screen Decider's speculative pre-check)
        self.transcript_sinks: list[Any] = []

    def add_transcript_sink(self, sink: Any) -> None:
        if callable(sink) and sink not in self.transcript_sinks:
            self.transcript_sinks.append(sink)

    def _tap(self, text: str, final: bool) -> None:
        for sink in list(self.transcript_sinks):
            try:
                sink(text, final)
            except Exception:  # noqa: BLE001 - a pre-check never breaks the relay
                pass

    def register(self, hub: Any) -> VoiceBridge:
        if self.publish is None:
            self.publish = hub.publish
        hub.on("voice/state", self.state)
        hub.on("voice/asr", self.asr)
        hub.on("voice/mic", self.mic)
        hub.on("formula", self.formula)
        hub.on_get("voice/status", self.status)
        return self

    def _emit(self, name: str, payload: dict[str, Any]) -> None:
        if self.publish is not None:
            self.publish(name, payload)

    def state(self, body: dict[str, Any]) -> Reply:
        st = body.get("state")
        if st not in STATES:
            return 400, {"ok": False, "error": f"state must be one of {', '.join(STATES)}"}
        src = body.get("source", "app")
        if src not in SOURCES:
            return 400, {"ok": False, "error": "unknown source"}
        self.last["state"] = st
        self._emit("voice.state", {"state": st, "source": src})
        return 200, {"ok": True}

    def asr(self, body: dict[str, Any]) -> Reply:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return 400, {"ok": False, "error": "text must be a non-empty string"}
        final = body.get("final", True)
        if not isinstance(final, bool):
            return 400, {"ok": False, "error": "final must be true or false"}
        self._emit("voice.asr", {"text": text.strip()[:MAX_ASR], "final": final})
        self._tap(text.strip()[:MAX_ASR], final)
        return 200, {"ok": True}

    def mic(self, body: dict[str, Any]) -> Reply:
        on = body.get("on")
        if not isinstance(on, bool):
            return 400, {"ok": False, "error": "on must be true or false"}
        self.last["mic"] = on
        self._emit("voice.mic", {"on": on})
        return 200, {"ok": True}

    def formula(self, body: dict[str, Any]) -> Reply:
        try:
            payload = formula_event(topic=body.get("topic"), steps=body.get("steps"), step=body.get("step"),
                                    close=body.get("close", False), turn_id=body.get("turn_id"))  # fmt: skip
        except FormulaError as exc:
            return 400, {"ok": False, "error": str(exc)}
        self._emit("formula", payload)
        return 200, {"ok": True, "formula": payload}

    def status(self) -> dict[str, Any]:
        """GET /voice/status: the last reported speaking state and mic (for a page that just loaded)."""
        return dict(self.last)
