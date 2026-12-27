"""BRIEF-A (AMA-66, 2.1): the cost-tiered tool ladder.

    1 GENERAL  built-in / local file and record tools (no shell, no screen)
    2 SHELL    shell / AppleScript (the local tools)
    3 AXOCR    accessibility tree / local OCR text of the front window (providers: core/screen_read.py)
    4 LOOK     one screenshot to the dialogue model (look-only)
    5 SCREEN   full Freefall screen control

A request starts at the lowest tier that can serve it (the Decider's route picks the entry tier) and moves up only
when a tier answers UNSURE or FAILED. DONE stops the ladder. Each tier is a plain callable, so a tier can be
switched off (config) or replaced in tests without touching the others.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Protocol, runtime_checkable


class Tier(IntEnum):
    GENERAL = 1
    SHELL = 2
    AXOCR = 3
    LOOK = 4
    SCREEN = 5


DONE, UNSURE, FAILED = "done", "unsure", "failed"


@dataclass
class Outcome:
    status: str  # done | unsure | failed
    detail: Any = None
    tier: Tier | None = None

    @property
    def done(self) -> bool:
        return self.status == DONE


@dataclass(frozen=True)
class FrontText:
    """What a tier-3 provider read from the front window."""

    text: str
    source: str                      # "ax" | "ocr" | a provider's own name
    app: str | None = None           # bundle id, when known
    confidence: float = 1.0          # 0..1; below the ladder's threshold counts as unsure


@runtime_checkable
class FrontTextProvider(Protocol):
    """Brief B extension point: an accessibility-tree or local-OCR reader of the front window.
    Return None when it cannot read it (the ladder then escalates to a screenshot)."""

    name: str

    def read_front(self, *, max_chars: int = 4000, timeout_s: float = 2.0) -> FrontText | None: ...


_PROVIDERS: list[FrontTextProvider] = []
_PLOCK = threading.Lock()


def register_front_text_provider(provider: FrontTextProvider) -> None:
    if not isinstance(provider, FrontTextProvider):
        raise TypeError("provider must have .name and .read_front(max_chars=, timeout_s=)")
    with _PLOCK:
        if all(p.name != provider.name for p in _PROVIDERS):
            _PROVIDERS.append(provider)


def unregister_front_text_provider(provider: str | FrontTextProvider) -> None:
    name = provider if isinstance(provider, str) else provider.name
    with _PLOCK:
        _PROVIDERS[:] = [p for p in _PROVIDERS if p.name != name]


def front_text_providers() -> list[FrontTextProvider]:
    with _PLOCK:
        return list(_PROVIDERS)


def read_front_text(min_confidence: float = 0.6, max_chars: int = 4000) -> FrontText | None:
    """Tier 3: the first registered provider that reads the front window confidently, else None."""
    for p in front_text_providers():
        try:
            got = p.read_front(max_chars=max_chars, timeout_s=float(getattr(p, "timeout_s", 2.0)))
        except Exception:  # noqa: BLE001 - a broken provider only costs a tier
            got = None
        if got is not None and got.text.strip() and got.confidence >= min_confidence:
            return got
    return None


@dataclass
class Ladder:
    """Runs tiers in cost order from `start`. `tiers` maps a tier to a callable(request) -> Outcome; a missing or
    disabled tier is skipped. `log(tier, outcome, ms)` records every attempt (audit)."""

    tiers: dict[Tier, Callable[[Any], Outcome]] = field(default_factory=dict)
    enabled: bool = True
    log: Callable[[Tier, Outcome, float], Any] | None = None

    def run(self, request: Any, start: Tier = Tier.GENERAL, stop: Tier = Tier.SCREEN,
            order: Sequence[Tier] | None = None) -> Outcome:  # fmt: skip
        seq = list(order) if order else [t for t in Tier if start <= t <= stop]
        if not self.enabled:  # ladder off: only the top requested tier runs (the old behaviour)
            seq = seq[-1:]
        last = Outcome(FAILED, "no tier available")
        for t in seq:
            fn = self.tiers.get(t)
            if fn is None:
                continue
            t0 = time.monotonic()
            try:
                out = fn(request)
            except Exception as exc:  # noqa: BLE001 - a failing tier escalates cleanly
                out = Outcome(FAILED, type(exc).__name__)
            out = out if isinstance(out, Outcome) else Outcome(DONE if out else FAILED, out)
            out.tier = t
            if self.log is not None:
                try:
                    self.log(t, out, (time.monotonic() - t0) * 1000)
                except Exception:  # noqa: BLE001
                    pass
            if out.done:
                return out
            last = out
        return last
