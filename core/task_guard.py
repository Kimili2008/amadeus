"""BRIEF-A (AMA-66): generic cost guards for one screen task. No app names, no word lists.

- LoopGuard: the same step sequence (same lines, same order, one planner turn) seen `repeat` times in a task while
  the screen signature (front app + tab, or any richer signature a caller passes) did not change -> pause and ask.
- TaskBudget: per-task step and token allowance; when used up -> pause and ask once. A resume grants a new allowance.
- WaitThrottle: the planner asked the user something and keeps looking: slow its turns to `poll_s` and give up after
  `timeout_s` with one short line instead of tight screenshot polling.
- PausedTask: what a paused task did so far; `resume_text` hands that progress to the next run of the same task.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

RESUMED = "\n[Resumed after a pause"
PAUSE_LOOP = "loop"
PAUSE_BUDGET_STEPS = "step budget"
PAUSE_BUDGET_TOKENS = "token budget"
PAUSE_WAIT = "wait timeout"


class LoopGuard:
    """Counts identical per-turn step sequences seen with the same screen signature."""

    def __init__(self, repeat: int = 3) -> None:
        self.repeat = max(2, int(repeat))
        self._turn: list[str] = []
        self._seen: Counter[tuple[tuple[str, ...], Any]] = Counter()

    @staticmethod
    def _norm(line: str) -> str:
        return " ".join(str(line or "").split()).lower()

    def step(self, line: str) -> None:
        """A step line of the current planner turn ran (ok or failed)."""
        if line:
            self._turn.append(self._norm(line))

    def end_turn(self, screen_sig: Any = None) -> bool:
        """The planner turn ended (its next model call starts). True = this exact sequence has now been seen
        `repeat` times with this same screen signature: the task is looping."""
        seq, self._turn = tuple(self._turn), []
        if not seq:
            return False
        key = (seq, screen_sig)
        self._seen[key] += 1
        return self._seen[key] >= self.repeat

    def reset(self) -> None:
        self._turn.clear()
        self._seen.clear()


@dataclass
class TaskBudget:
    max_steps: int = 15
    max_tokens: int = 50_000
    steps: int = 0
    tokens: int = 0
    cached: int = 0  # BRIEF-D: input tokens served from the prompt cache (reported; they still count in `tokens`)
    _step_base: int = 0
    _token_base: int = 0

    def add_tokens(self, input_tokens: Any, output_tokens: Any) -> None:
        for v in (input_tokens, output_tokens):
            try:
                self.tokens += max(0, int(v or 0))
            except (TypeError, ValueError):
                pass

    def add_cached(self, cached: Any) -> None:
        if isinstance(cached, int) and not isinstance(cached, bool):
            self.cached += max(0, cached)

    def add_step(self) -> None:
        self.steps += 1

    def exceeded(self) -> str | None:
        if self.steps - self._step_base >= self.max_steps:
            return PAUSE_BUDGET_STEPS
        if self.tokens - self._token_base >= self.max_tokens:
            return PAUSE_BUDGET_TOKENS
        return None

    def grant(self) -> None:
        """A resume: a fresh allowance on top of what was used."""
        self._step_base, self._token_base = self.steps, self.tokens


class WaitThrottle:
    """The planner said something to the user (a question) and keeps taking turns without an answer."""

    def __init__(self, poll_s: float = 3.0, timeout_s: float = 60.0, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Any] = time.sleep) -> None:  # fmt: skip
        self.poll_s, self.timeout_s, self.clock, self.sleep = float(poll_s), float(timeout_s), clock, sleep
        self.asked_at: float | None = None
        self._last_turn: float | None = None

    def asked(self) -> None:
        self.asked_at = self.clock()
        self._last_turn = None

    def answered(self) -> None:
        self.asked_at = None
        self._last_turn = None

    def turn(self) -> bool:
        """Called at each planner turn. Sleeps so turns are at least `poll_s` apart while waiting; True = the wait
        has timed out (give up once)."""
        if self.asked_at is None:
            return False
        now = self.clock()
        if now - self.asked_at >= self.timeout_s:
            return True
        if self._last_turn is not None:
            gap = self.poll_s - (now - self._last_turn)
            if gap > 0:
                self.sleep(min(gap, self.poll_s))
        self._last_turn = self.clock()
        return False


@dataclass
class PausedTask:
    text: str
    reason: str
    lines: list[str] = field(default_factory=list)
    steps: int = 0
    tokens: int = 0
    at: float = field(default_factory=time.monotonic)

    def alive(self, ttl_s: float, now: float | None = None) -> bool:
        return ((now if now is not None else time.monotonic()) - self.at) <= ttl_s

    def resume_text(self, said: str) -> str:
        """The resumed task's instruction: the original goal, what already ran, and what the user just said. The
        planner decides (no word list): carry on when they asked to go on, else do what they now ask."""
        done = "; ".join(dict.fromkeys(self.lines))[-600:] or "nothing yet"
        goal = self.text.split(RESUMED, 1)[0]  # BRIEF-D: a second pause does not nest the first one's note
        return (f"{goal}{RESUMED} ({self.reason}). Steps already done: {done}. Do not repeat "
                f"steps that already worked; if the same steps did not work before, try a different way or ask. "
                f"The user now said: {' '.join(said.split())[:200]}. If they want to go on, continue this task "
                f"from where it stopped; otherwise do what they now ask.]")  # fmt: skip


def screen_signature(front: Callable[[], Sequence[Any]] | None) -> Any:
    """The cheap screen signature: the front app and its tab URL (None when unknown)."""
    if front is None:
        return None
    try:
        return tuple(front())
    except Exception:  # noqa: BLE001 - a signature is a hint only
        return None
