"""The stored form of a curriculum, and the repair of what a model wrote: every prerequisite exists, no cycles."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import UTC, datetime
from typing import Any

MASTERY = ("todo", "learning", "done")
# A stored resource: title, url, kind, author_or_source, note, link_status, core. `core` marks the one or two that must be
# finished; files written before it existed do not have it, and that means false. `paper` is newer than the other kinds.
KINDS = ("textbook", "course", "video", "paper", "article", "problem_set")
KIND_NAMES = {"book": "textbook", "lecture": "course", "lectures": "course", "lecture_notes": "course", "videos": "video",
              "research_paper": "paper", "exercises": "problem_set", "problems": "problem_set"}  # fmt: skip
# A resource the user added has `origin: "user"` and also id, source_id and locator ("pp. 3-5"); its kind is article (a link), "file"
# or "note". The curriculum then has `sources` (sources.py). Files written before that have none of these.
# Per topic, `problems`: real problems (problems.py); the curriculum has `answers` (problem_routes.py). Older files have neither.
# `practice_prompts` are exercises that the model wrote, plain strings: never shown as real problems. `practice_id` names one.
# Per topic, `problem_searches`: the web searches that look for its real problems; `marking`: the ids of the problems that were
# opened on their own to be marked. Older files have neither.
# Per topic, `tasks`: {kind: {status, credits, passed_at, note}}. Files written before it existed do not have it: all "todo".
# They are in the order of the learning loop: explain it, use it, then talk about what went wrong.
TASKS = ("feynman", "problem_set", "tutorial")
TASK_STATES = ("todo", "in_progress", "passed")
TASK_CREDITS = 10         # for each task, once
# `goal` is one of these; older files may hold free text. `goal_detail` is what the user wrote, for "custom" only.
GOALS = ("job", "exam", "interview", "interest", "custom")
# `scope` is one of these, "" in older files. `scope_detail` is what the user wrote for "custom"; empty = the model decides.
SCOPES = ("broad", "deep", "fast", "custom")
SCOPE_MEANS = {
    "broad": "the whole field at a working level: every main area, 40 to 55 topics",
    "deep": "fewer areas, each followed to its foundations, proofs, limits and hard cases: 25 to 45 topics, and problems that need several ideas",
    "fast": "the shortest path that reaches the goal: only what everything else rests on or the goal tests, 12 to 20 topics, no side branches",
}
# Per topic, `reviews`: what the last marked answers showed, [{task, result, note, problem_id, at}], newest last. Older files have none.
MAX_REVIEWS = 12
MIN_TOPICS = 8
MAX_TOPICS = 90
MAX_PREREQS = 5
ID = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")


class CurriculumError(ValueError):
    """The message is ours and safe to show."""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def line(value: Any, limit: int) -> str:
    """One trimmed line of text; "" for anything that is not text."""
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def kind_of(value: Any) -> str:
    """One of KINDS; anything unknown is a page to read."""
    name = re.sub(r"[\s-]+", "_", value.strip().lower()) if isinstance(value, str) else ""
    return name if name in KINDS else KIND_NAMES.get(name, "article")


def tasks_of(topic: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The three tasks, complete. Credits follow from the status alone, so no stored or sent number can add any."""
    stored = topic.get("tasks")
    out: dict[str, dict[str, Any]] = {}
    for kind in TASKS:
        raw = stored.get(kind) if isinstance(stored, dict) else None
        t: dict[str, Any] = raw if isinstance(raw, dict) else {}
        status = t.get("status") if t.get("status") in TASK_STATES else "todo"
        passed = status == "passed"
        at = t.get("passed_at")
        out[kind] = {"status": status, "credits": TASK_CREDITS if passed else 0,
                     "passed_at": at if passed and isinstance(at, str) else None, "note": line(t.get("note"), 200) if passed else ""}  # fmt: skip
    return out


def star_of(topic: dict[str, Any]) -> dict[str, Any]:
    """`starred` (matters most for the goal) and `star_reason`. Files written before they existed have neither: no star."""
    return {"starred": topic.get("starred") is True, "star_reason": line(topic.get("star_reason"), 80)}


def _yes(value: Any) -> bool:
    """A model's true: true, 1, "true", "yes"."""
    return value.strip().lower() in ("true", "yes", "1") if isinstance(value, str) else value in (True, 1)


def goal_of(goal: Any, detail: Any) -> tuple[str, str]:
    """(goal, goal_detail) as they are stored."""
    goal = line(goal, 200)
    if goal.lower() in GOALS:
        goal = goal.lower()
    text = "".join(c if c.isprintable() else " " for c in detail) if isinstance(detail, str) else ""
    return goal, line(text, 120) if goal == "custom" else ""


def goal_text(doc: dict[str, Any]) -> str:
    """The goal as a planning model reads it."""
    goal, detail = goal_of(doc.get("goal"), doc.get("goal_detail"))
    return f"custom: {detail}" if detail else "" if goal == "custom" else goal


def scope_of(scope: Any, detail: Any) -> tuple[str, str]:
    """(scope, scope_detail) as they are stored."""
    scope = line(scope, 20).lower()
    text = "".join(c if c.isprintable() else " " for c in detail) if isinstance(detail, str) else ""
    return (scope if scope in SCOPES else ""), line(text, 200) if scope == "custom" else ""


def scope_text(doc: dict[str, Any]) -> str:
    """The scope as a model reads it; "" when none was chosen."""
    scope, detail = scope_of(doc.get("scope"), doc.get("scope_detail"))
    if scope == "custom":
        return f"custom: {detail}" if detail else "you decide the breadth, depth and length that fit the goal and the background best"
    return f"{scope}: {SCOPE_MEANS[scope]}" if scope else ""


def slug(text: str, limit: int = 48) -> str:
    """A safe file and id name. A title with no Latin letters gets a short hash instead."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    out = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    if len(out) > limit:      # whole words only, unless it is one long word
        out = out[: limit + 1].rpartition("-")[0] or out[:limit]
    return out or "t-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


def practice_id(text: str) -> str:
    """The id of an exercise the model wrote. It comes from its words, so old files need no change; other words are another exercise."""
    return "ai-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _unique(name: str, taken: set[str]) -> str:
    out, n = name, 2
    while out in taken:
        out, n = f"{name}-{n}", n + 1
    taken.add(out)
    return out


def _within(value: Any, low: int, high: int, default: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def repair_graph(topics: list[dict[str, Any]]) -> dict[str, int]:
    """Drop unknown, repeated and self prerequisites, then the edges that close a cycle. Returns what was dropped."""
    prereqs: dict[str, list[str]] = {}
    known = {t["id"] for t in topics}
    invalid = 0
    for t in topics:
        given = t.get("prereqs") or []
        kept = [p for p in dict.fromkeys(given) if p in known and p != t["id"]]
        invalid += len(given) - len(kept)
        prereqs[t["id"]] = t["prereqs"] = kept
    state: dict[str, int] = {}       # 1 = on the current path, 2 = finished
    cycles = 0
    for root in prereqs:
        if root in state:
            continue
        state[root] = 1
        stack = [(root, iter(list(prereqs[root])))]
        while stack:
            node, rest = stack[-1]
            for p in rest:
                if state.get(p) == 1:         # p already needs node: this edge closes the circle
                    prereqs[node].remove(p)
                    cycles += 1
                elif p not in state:
                    state[p] = 1
                    stack.append((p, iter(list(prereqs[p]))))
                    break
            else:
                state[node] = 2
                stack.pop()
    return {"invalid": invalid, "cycles": cycles}


def graph_errors(topics: list[dict[str, Any]]) -> list[str]:
    """An independent check (Kahn's algorithm): [] means unique ids, no dangling reference and no cycle."""
    ids = [t["id"] for t in topics]
    errors = ["duplicate topic id"] if len(set(ids)) != len(ids) else []
    known = set(ids)
    errors += [f"{t['id']}: unknown prerequisite {p}" for t in topics for p in t["prereqs"] if p not in known]
    left = {t["id"]: {p for p in t["prereqs"] if p in known} for t in topics}
    while free := [i for i, need in left.items() if not need]:
        for i in free:
            del left[i]
        for need in left.values():
            need.difference_update(free)
    return errors + (["cycle: " + ", ".join(sorted(left))] if left else [])


def teach_prompt(topic: dict[str, Any], titles: dict[str, str], subject: str, goal: str, level: str) -> str:
    parts = [f"Teach me {topic['title']} (part of {subject})."]
    if topic["summary"]:
        parts.append(f"It covers: {topic['summary'].rstrip('.')}.")
    if topic["prereqs"]:
        parts.append(f"It builds on {', '.join(titles[p] for p in topic['prereqs'])}.")
    if goal:
        parts.append(f"My goal: {goal}.")
    if level:
        parts.append(f"My background: {level}.")
    return " ".join(parts)


def build(raw: Any, subject: str, goal: str = "", level: str = "", goal_detail: str = "",
          scope: str = "", scope_detail: str = "") -> tuple[dict[str, Any], dict[str, int]]:  # fmt: skip
    """A model's skeleton -> (curriculum, repairs). The model numbers its topics; here they get readable ids.

    raw: {"categories": [{"title", "topics": [[number, title, summary, importance, difficulty, [numbers], starred?, reason?], ...]}]}"""
    goal, goal_detail = goal_of(goal, goal_detail)
    scope, scope_detail = scope_of(scope, scope_detail)
    sections = raw.get("categories") if isinstance(raw, dict) else None
    if not isinstance(sections, list):
        raise CurriculumError("the model sent no categories")
    categories: list[dict[str, Any]] = []
    topics: list[dict[str, Any]] = []
    by_number: dict[str, str] = {}
    wanted: list[list[str]] = []
    category_ids: set[str] = set()
    topic_ids: set[str] = set()
    titles_seen: set[str] = set()
    for section in sections:
        rows = section.get("topics") if isinstance(section, dict) else None
        name = line(section.get("title"), 60) if isinstance(section, dict) else ""
        if not name or not isinstance(rows, list):
            continue
        category = {"id": _unique(slug(name), category_ids), "title": name}
        before = len(topics)
        for row in rows:
            if not isinstance(row, list) or len(row) < 2 or len(topics) >= MAX_TOPICS:
                continue
            number, title, summary, weight, hard, needs, star, reason = (row + [None] * 8)[:8]
            title = line(title, 90)
            if not title:
                continue
            if title.casefold() in titles_seen:      # the same topic twice: later references go to the first one
                by_number.setdefault(str(number), next(t["id"] for t in topics if t["title"].casefold() == title.casefold()))
                continue
            titles_seen.add(title.casefold())
            tid = _unique(slug(title), topic_ids)
            by_number.setdefault(str(number), tid)
            wanted.append([str(n) for n in needs] if isinstance(needs, list) else [])
            topics.append({
                "id": tid, "category_id": category["id"], "title": title, "summary": line(summary, 160),
                "importance": _within(weight, 1, 3, 2), "difficulty": _within(hard, 1, 4, 2), "prereqs": [],
                "mastery": "todo", "resources_status": "pending", "resources": [], "practice_prompts": [], "teach_prompt": "",
                "tasks": tasks_of({}), **star_of({"starred": True, "star_reason": reason} if _yes(star) else {}),
            })  # fmt: skip
        if len(topics) > before:
            categories.append(category)
    if len(topics) < MIN_TOPICS:
        raise CurriculumError(f"the model sent only {len(topics)} usable topics")
    missing = 0
    for topic, numbers in zip(topics, wanted, strict=True):
        topic["prereqs"] = [by_number[n] for n in numbers if n in by_number]
        missing += len(numbers) - len(topic["prereqs"])
    repairs = repair_graph(topics)
    repairs["invalid"] += missing
    for topic in topics:      # after the repair, so a dropped edge does not take one of the places
        topic["prereqs"] = topic["prereqs"][:MAX_PREREQS]
    names = {t["id"]: t["title"] for t in topics}
    for topic in topics:
        topic["teach_prompt"] = teach_prompt(topic, names, subject, goal_detail if goal == "custom" else goal, level)
    at = now()
    return {"id": slug(subject), "subject": subject, "goal": goal, "goal_detail": goal_detail, "scope": scope, "scope_detail": scope_detail, "level": level,
            "created_at": at, "updated_at": at, "stage": "skeleton", "categories": categories, "topics": topics}, repairs  # fmt: skip


def stats(doc: dict[str, Any]) -> dict[str, int]:
    topics = doc["topics"]
    return {"total": len(topics), "done": sum(t["mastery"] == "done" for t in topics),
            "learning": sum(t["mastery"] == "learning" for t in topics),
            "enriched": sum(t["resources_status"] == "done" for t in topics),
            "credits_earned": sum(task["credits"] for t in topics for task in tasks_of(t).values())}  # fmt: skip
