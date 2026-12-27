"""FSRS-5 spaced repetition in pure Python: the published formulas and default weights.

A card is a dict with: state ("new" | "learning" | "review" | "relearning"), stability (days until recall falls to 90 %),
difficulty (1 to 10), due, last_review (ISO times), reps, lapses. `schedule` never changes the card it is given.

"Again" has one short step of ten minutes; every other answer gives an interval of whole days.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

W = (0.40255, 1.18385, 3.173, 15.69105, 7.1949, 0.5345, 1.4604, 0.0046, 1.54575, 0.1192, 1.01925, 1.9395, 0.11, 0.29605, 2.2698, 0.2315,
     2.9898, 0.51655, 0.6621)  # fmt: skip
RETENTION = 0.9
DECAY, FACTOR = -0.5, 19 / 81
MAX_DAYS = 36500
AGAIN, HARD, GOOD, EASY = RATINGS = (1, 2, 3, 4)
STEP = timedelta(minutes=10)
FIELDS = ("state", "stability", "difficulty", "due", "last_review", "reps", "lapses")


def new_card(now: datetime) -> dict[str, Any]:
    return {"state": "new", "stability": None, "difficulty": None, "due": now.isoformat(), "last_review": None, "reps": 0, "lapses": 0}


def retrievability(days: float, stability: float) -> float:
    return (1 + FACTOR * days / stability) ** DECAY


def interval(stability: float) -> int:
    """Whole days until recall falls to RETENTION."""
    return min(MAX_DAYS, max(1, round(stability / FACTOR * (RETENTION ** (1 / DECAY) - 1))))


def _first_difficulty(rating: int) -> float:
    return W[4] - math.exp(W[5] * (rating - 1)) + 1


def next_difficulty(d: float, rating: int) -> float:
    moved = d - W[6] * (rating - 3) * (10 - d) / 9
    return min(10.0, max(1.0, W[7] * _first_difficulty(EASY) + (1 - W[7]) * moved))


def next_stability(d: float, s: float, days: int, rating: int) -> float:
    if days < 1:                 # a second look on the same day
        out = s * math.exp(W[17] * (rating - 3 + W[18]))
    else:
        r = retrievability(days, s)
        if rating == AGAIN:
            out = min(W[11] * d ** -W[12] * ((s + 1) ** W[13] - 1) * math.exp(W[14] * (1 - r)), s / math.exp(W[17] * W[18]))
        else:
            bonus = W[15] if rating == HARD else W[16] if rating == EASY else 1.0
            out = s * (1 + math.exp(W[8]) * (11 - d) * s ** -W[9] * (math.exp(W[10] * (1 - r)) - 1) * bonus)
    return min(float(MAX_DAYS), max(0.01, out))


def _memory(card: dict[str, Any], rating: int, now: datetime) -> tuple[float, float]:
    s, d, last = card["stability"], card["difficulty"], card["last_review"]
    if card["state"] == "new" or not s or not d or not last:
        return W[rating - 1], min(10.0, max(1.0, _first_difficulty(rating)))
    days = max(0, (now - datetime.fromisoformat(last)).days)
    return next_stability(d, s, days, rating), next_difficulty(d, rating)


def schedule(card: dict[str, Any], now: datetime) -> dict[int, dict[str, Any]]:
    """What each of the four answers would make of the card now."""
    memory = {r: _memory(card, r, now) for r in RATINGS}
    hard, good, easy = (interval(memory[r][0]) for r in (HARD, GOOD, EASY))
    hard = min(hard, good)       # a better answer always waits longer
    good = max(good, hard + 1)
    easy = max(easy, good + 1)
    wait = {AGAIN: STEP, HARD: timedelta(days=hard), GOOD: timedelta(days=good), EASY: timedelta(days=easy)}
    out = {}
    for r in RATINGS:
        state = "review" if r != AGAIN else "learning" if card["state"] in ("new", "learning") else "relearning"
        out[r] = {"state": state, "stability": round(memory[r][0], 4), "difficulty": round(memory[r][1], 4), "due": (now + wait[r]).isoformat(),
                  "last_review": now.isoformat(), "reps": card["reps"] + 1,
                  "lapses": card["lapses"] + (r == AGAIN and card["state"] == "review")}  # fmt: skip
    return out


def words(wait: timedelta) -> str:
    """The interval on a button: <10m, 5d, 2.4mo, 1.3y."""
    days = wait.total_seconds() / 86400
    if days < 1:
        return f"<{max(1, round(wait.total_seconds() / 60))}m"
    if days < 30.5:
        return f"{round(days)}d"
    n, unit = (days / 30.44, "mo") if days < 365 else (days / 365.25, "y")
    return f"{n:.1f}".removesuffix(".0") + unit
