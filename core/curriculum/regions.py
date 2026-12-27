"""Where a problem and its official solution stand in a PDF, as boxes that can be cut out of the drawn page.

`Layout` is made of the lines PDFKit gives with their boxes (extract.pdf_lines). They are read in the order of the eye: one column after
the other, from top to bottom, without running heads and feet. In this text a problem is found with the same rules as in problems.py: from
its label to the next problem, a solution, or the heading of a section. No model is asked, and nothing here knows a certain book.

A region is {"page", "x", "y", "w", "h"}, all but the page in parts of the page from its upper left corner. [] means "not sure": the
page is then shown as a whole.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Any

from core.curriculum import problems as pr

SPAN = 4                         # pages of a statement; one that goes on longer was not read rightly
SOLUTION_SPAN = 8
PAD_X, PAD_Y = 0.015, 0.006
GAP = 0.05                       # more empty space than this under the last line can be a figure
Region = dict[str, Any]

# "Solutions to exercises", "Appendix A: Answers", "3 Selected solutions"
_SOLUTIONS = re.compile(rf"(?:{pr._SECTION_NO.pattern}[ \t:.-]*|(?:appendix|chapter)[ \t]+\w+[ \t:.-]+)?(?:(?:selected|detailed|worked|full|model|brief|short|hints(?:,)?(?: and|,)|official|answers and)[ \t]+)*"
                        r"(?:solutions?|answers?)(?:[ \t]+(?:to|for|of)\b[^\n.?!]{0,60}|[ \t]+(?:and|manual|key|sheet)\b[^\n.?!]{0,30})?[ \t]*:?", re.IGNORECASE)  # fmt: skip
# "Solution to Exercise 2.1", "Answer 3."
_SOLUTION_OF = re.compile(rf"^[ \t]*(?:{pr._SECTION_NO.pattern}[ \t]+)?(?:solution|answer)s?[ \t]*(?:(?:to|of|for)[ \t]+(?:the[ \t]+)?)?(?:({pr._WORD})\.?[ \t]*)?[#(]?({pr._NO})(?!\w|\.\d)", re.IGNORECASE | re.MULTILINE)
_DOTS = re.compile(r"(?:\.[ \t]?){5,}")
_WORDS = {"problem", "exercise", "question", "task"}


@dataclass
class Row:
    page: int
    col: int
    x: float
    y: float
    w: float
    h: float
    text: str


def _merge(lines: list[Row]) -> list[Row]:
    """The pieces of one printed line (PDFKit parts it at wide gaps, signs and formulas) as one row."""
    out: list[list[Row]] = []
    for r in sorted(lines, key=lambda r: r.y + r.h / 2):
        last = out[-1][0] if out else None
        if last and abs(r.y + r.h / 2 - last.y - last.h / 2) < 0.4 * min(r.h, last.h):
            out[-1].append(r)
        else:
            out.append([r])
    rows = []
    for group in out:
        group.sort(key=lambda r: r.x)
        x, y = min(r.x for r in group), min(r.y for r in group)
        rows.append(Row(group[0].page, group[0].col, x, y, max(r.x + r.w for r in group) - x, max(r.y + r.h for r in group) - y, " ".join(r.text for r in group)))
    return rows


def _columns(lines: list[Row]) -> bool:
    """Two columns: many wide lines in either half, and hardly one across the middle."""
    left, right = [r for r in lines if r.x + r.w <= 0.52], [r for r in lines if r.x >= 0.48 and r.w >= 0.2]
    return len(right) >= 8 and sum(r.w >= 0.2 for r in left) >= 8 and len(lines) - len(left) - sum(r.x >= 0.48 for r in lines) <= 0.15 * len(lines)


class Layout:
    def __init__(self, raw: dict[str, Any]) -> None:
        pages: list[list[Row]] = []
        for n, rows in enumerate(raw["pages"], 1):
            lines = [Row(n, 0, x, y, w, h, " ".join(pr._plain(t).split())) for x, y, w, h, t in rows if t.strip()]
            if _columns(lines):
                top = min(r.y for r in lines if r.x >= 0.48)
                for r in lines:      # what lies across the columns above them is read first, anything else across them last
                    r.col = 1 if r.x + r.w <= 0.52 else 2 if r.x >= 0.48 else 0 if r.y <= top else 3
            pages.append([r for c in range(4) for r in _merge([r for r in lines if r.col == c])])
        self.pages = len(pages)
        by_eye = [sorted(p, key=lambda r: r.y) for p in pages]
        off = [{id(p[i]) for i in idx} for p, idx in zip(by_eye, pr.running([[r.text for r in p] for p in by_eye]), strict=True)]
        self.feet = [min((r.y for r in p if id(r) in o and r.y > 0.5), default=1.0) for p, o in zip(pages, off, strict=True)]
        self.wide = [[r for r in p if id(r) not in o] for p, o in zip(pages, off, strict=True)]
        self.contents = {n for n, p in enumerate(pages, 1) if sum(bool(_DOTS.search(r.text)) for r in p) >= 3}
        self.rows = [r for p in self.wide for r in p]
        self.at: list[int] = []
        size = 0
        for r in self.rows:
            self.at.append(size)
            size += len(r.text) + 1
        self.text = "\n".join(r.text for r in self.rows)
        outline = raw.get("outline") or []
        names, tops = ({n for _, depth, h in outline if depth <= deep for n in pr.names(pr._plain(h))} for deep in (9, 0))
        heads = [(i, r) for i, r in enumerate(self.rows) if r.page not in self.contents and pr.is_heading(r.text, names)]
        self.stops = [self.at[i] for i, _ in heads]
        self.solved = [self.at[i] for i, r in enumerate(self.rows) if r.page not in self.contents and _SOLUTIONS.fullmatch(r.text)]
        self.chapters = [self.at[i] for i, r in heads if pr._CHAPTER.fullmatch(r.text) or not pr.names(r.text).isdisjoint(tops)]

    def _row(self, at: int) -> int:
        return max(0, bisect_right(self.at, at) - 1)

    def _page(self, page: int) -> tuple[int, int]:
        """Where the text of a page begins and ends."""
        mine = [i for i, r in enumerate(self.rows) if r.page == page]
        return (self.at[mine[0]], self.at[mine[-1]] + len(self.rows[mine[-1]].text)) if mine else (0, 0)

    def find(self, page: int, no: str, begins: str = "") -> tuple[int, re.Match[str] | None] | None:
        """(where the problem begins, its label)"""
        a, b = self._page(page)
        if a == b or page in self.contents:
            return None
        c, d = self._page(page + 1) if page < self.pages else (0, 0)
        here, no = self.text[a:b], no.casefold()
        at, label = pr._begin(here, no, begins, self.text[c:d])
        if at is None or label and label[1] and not pr._heads(here, label):
            return None
        if label and pr.where(here, begins, self.text[c:d]) is None and sum((m[1] or m[2]).casefold() == no and pr._heads(here, m) for m in pr._LABEL.finditer(here)) > 1:
            return None          # its first words are not there, and more than one thing has this number
        return a + at, pr._LABEL.match(self.text, a + at) if label else None

    def boxes(self, start: int, end: int, span: int) -> list[Region]:
        """The rows from `start` up to `end`, as one box for each column of each page they are on."""
        first, last = self._row(start), self._row(max(start, end - 1))
        groups: dict[tuple[int, int], list[int]] = {}
        for i in range(first, last + 1):
            if self.rows[i].page < self.rows[first].page + span:
                groups.setdefault((self.rows[i].page, self.rows[i].col), []).append(i)
        out = []
        for (page, col), rows in groups.items():
            own = [r for r in self.wide[page - 1] if r.col == col]
            x0, x1 = max(0.0, min(r.x for r in own) - PAD_X), min(1.0, max(r.x + r.w for r in own) + PAD_X)
            top, bottom = min(self.rows[i].y for i in rows), max(self.rows[i].y + self.rows[i].h for i in rows)
            over = [r.y + r.h for r in own if r.y + r.h / 2 < top and r not in self.rows[rows[0] : rows[-1] + 1]]
            under = [r.y for r in own if r.y >= self.rows[rows[-1]].y + self.rows[rows[-1]].h / 2 and r not in self.rows[rows[0] : rows[-1] + 1]]
            above = max(over, default=0.0)
            low = bottom + PAD_Y
            if under:                    # the next thing: up to it when a figure may lie between, and never into it
                low = min(under) - 0.002 if min(under) - bottom > GAP else min(low, max(bottom, min(under) - 0.001))
            elif rows[-1] < last:        # it goes on after this page: down to the foot, with a figure that stands there
                low = max(low, min(self.feet[page - 1] - PAD_Y, max(r.y + r.h for q in self.wide for r in q) + PAD_Y))
            if self.feet[page - 1] > bottom:
                low = max(bottom, min(low, self.feet[page - 1] - PAD_Y))
            y0 = max(0.0, top - PAD_Y, min(above + 0.002, top))
            out.append({"page": page, "x": round(x0, 4), "y": round(y0, 4), "w": round(x1 - x0, 4), "h": round(min(1.0, low) - y0, 4)})
        return [r for r in out if r["h"] > 0.004]


def statement(doc: Layout, page: int | None, no: str, begins: str = "") -> list[Region]:
    """The boxes of a problem; [] when its label or its end is not certain."""
    found = doc.find(page, no, begins) if page else None
    if found is None:
        return []
    start, label = found
    end = pr._end(doc.text, label.end() if label else start, label, no.casefold(), False, doc.stops)
    a, b = doc.rows[doc._row(start)], doc.rows[doc._row(max(start, end - 1))]
    if b.page - a.page >= SPAN or len(doc.text[start:end].strip()) < 12:
        return []
    return doc.boxes(start, end, SPAN)


def solved_on(doc: Layout, page: int, no: str) -> list[Region]:
    """The boxes of what has this number on a page of solutions, in a PDF of its own; [] when there is no such label."""
    found = doc.find(page, no) if no else None
    if found is None or found[1] is None:
        return []
    return doc.boxes(found[0], pr._end(doc.text, found[1].end(), found[1], no.casefold(), True, doc.stops), SOLUTION_SPAN)


def _fits(own: str, other: str) -> bool:
    """ "Exercise 3" is not solved by "Problem 3"; a number alone goes with either."""
    return own not in _WORDS or other not in _WORDS or own == other


def solution(doc: Layout, page: int | None, no: str, begins: str = "") -> list[Region]:
    """The official solution of a problem in the same PDF: right under the statement, or with the same number in a section of
    solutions. [] unless there is exactly one."""
    found = doc.find(page, no, begins) if page and no else None
    if found is None or found[1] is None:
        return []
    (start, label), no = found, no.casefold()
    style, text = pr._style(label), doc.text
    end = pr._end(text, label.end(), label, no, False, doc.stops)
    if (under := pr._SOLVED.match(text, end)) and re.search(r"solution|answer", under[0], re.IGNORECASE):
        return doc.boxes(end, pr._end(text, under.end(), label, no, True, doc.stops), SOLUTION_SPAN)

    def outside(m: re.Match[str]) -> bool:
        return m.start() != start and doc.rows[doc._row(m.start())].page not in doc.contents

    spots: dict[int, tuple[int, re.Match[str]]] = {}        # by the row: a line can match in two ways
    for m in _SOLUTION_OF.finditer(text):
        word = pr._SAME.get((m[1] or "").casefold(), (m[1] or "").casefold())
        inside = any(s < m.start() for s in doc.solved)
        if m[2].casefold() == no and outside(m) and (word in _WORDS and _fits(style, word) or not word and inside):
            spots[doc._row(m.start())] = (m.end(), m)
    for at in doc.solved:
        stop = min([c for c in doc.chapters if c > at + len(doc.rows[doc._row(at)].text)], default=len(text))
        own = [m for m in pr._LABEL.finditer(text, at, stop) if outside(m)]
        named = [m for m in own if m[1] and m[1].casefold() == no and pr._heads(text, m) and _fits(style, pr._style(m))]
        first = next((pr._style(m) for m in own if not m[1]), "")          # the way the solutions are counted; their parts have another one
        for m in named or [m for m in own if not m[1] and m[2].casefold() == no and pr._style(m) == first]:
            spots.setdefault(doc._row(m.start()), (m.end(), m))
    if len(spots) != 1:
        return []
    row, (after, m) = next(iter(spots.items()))
    next_one = [n.start() for n in _SOLUTION_OF.finditer(text, after) if n[2].casefold() != no][:1] if m.re is _SOLUTION_OF else []
    return doc.boxes(doc.at[row], pr._end(text, after, pr._LABEL.match(text, m.start()) or label, no, True, sorted([*doc.stops, *next_one])), SOLUTION_SPAN)
