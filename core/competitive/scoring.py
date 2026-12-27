"""Marks, time bonus, ratings and rooms: plain arithmetic, nothing else."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def time_bonus(part_marks: int, paper_marks: int, left_s: float, length_s: float, cap: float = 0.9) -> float:
    """What one part with full marks earns for its time. The parts of a paper add up to less than `cap`."""
    if part_marks <= 0 or paper_marks <= 0 or length_s <= 0:
        return 0.0
    return cap * part_marks / paper_marks * max(0.0, min(1.0, left_s / length_s))


def score(parts: Sequence[dict[str, Any]], length_s: float, cap: float = 0.9) -> dict[str, Any]:
    """`parts`: {"of": marks of the part, "marks": what was given or None, "at": seconds from the start of the last hand-in or None}.
    A part nobody could mark (None) leaves the score open: `total` is None, never a guess."""
    whole = sum(p["of"] for p in parts)
    marks = sum(p["marks"] or 0 for p in parts)
    bonus = sum(time_bonus(p["of"], whole, length_s - p["at"], length_s, cap)
                for p in parts if p["marks"] is not None and p["marks"] == p["of"] and p.get("at") is not None)  # fmt: skip
    done = all(p["marks"] is not None for p in parts)
    return {"marks": marks, "of": whole, "bonus": bonus, "total": marks + bonus if done else None}


def expected(rating: float, other: float) -> float:
    return 1 / (1 + 10 ** ((other - rating) / 400))


def result(mine: float, theirs: float) -> float:
    return 0.5 if abs(mine - theirs) < 1e-9 else 1.0 if mine > theirs else 0.0


def change(rating: float, others: Sequence[tuple[float, float]], *, paper_rating: float, k: float = 24, paper_weight: float = 1.1,
           opponent_weight: float = 1.0, ceiling_offset: float = 200, rated: bool = True) -> float:  # fmt: skip
    """`others`: (rating, my result against them) of each opponent. Three people: the average over the pairs (provisional). A paper lifts
    nobody above its own rating plus the offset; what is lost has no limit."""
    if not rated or not others:
        return 0.0
    raw = sum(k * (r - expected(rating, other)) * paper_weight * opponent_weight for other, r in others) / len(others)
    return raw if raw <= 0 else min(raw, max(0.0, paper_rating + ceiling_offset - rating))


def stakes(rating: float, other: float, **how: Any) -> dict[str, float]:
    return {name: round(change(rating, [(other, r)], **how), 1) for name, r in (("win", 1.0), ("draw", 0.5), ("lose", 0.0))}


def rooms(people: Sequence[Any]) -> list[list[Any]]:
    """Everyone with a seat in rooms of two or three, threes first. One person alone makes no room."""
    n, out, at = len(people), [], 0
    if n < 2:
        return []
    twos = (3 - n % 3) % 3          # n = 3a + 2 twos, with twos 0, 1 or 2
    for size in [3] * ((n - 2 * twos) // 3) + [2] * twos:
        out.append(list(people[at : at + size]))
        at += size
    return out
