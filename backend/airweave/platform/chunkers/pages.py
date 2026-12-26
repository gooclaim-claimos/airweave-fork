"""Gooclaim (T560): what is on a page and no part of the text: its number, its head, its foot."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator

from airweave.platform.chunkers.paid import side

#: "12", "- 12 -", "Page 3 of 10". Not "₹ 500": an amount may stand alone on a line.
_NUMBER = re.compile(
    r"[\s*_\-–—]*(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?[\s*_\-–—]*$", re.IGNORECASE
)
_CLAUSE = re.compile(r"#+\s*\(?(?:\d|[a-z]{1,4}[.)])", re.IGNORECASE)
_MARKS = re.compile(r"^#+|</?u>|\*\*|__")
#: A line that says an amount, a share, a time or whether is the document's own, on every page.
_VALUE = re.compile(
    r"₹|\d\s*%|\b(?:inr|lakhs?|crores?|percent)\b|\brs\b|\brs\.?\s*\d|\d\s*/-|\d,\d{2,3}\b"
    r"|\d\s*(?:days?|months?|years?|hours?)\b"
    r"|:\s*(?:[\d.]+|nil|na|n/a|yes|no|none|not\b.*|(?:fully )?covered|actuals?)\W*$",
    re.IGNORECASE,
)
#: The lines at an edge of a page: a foot of three is the product, its number and the page.
EDGE = 3
#: A chapter's name is short.
WORDS = 7
_PAGE_OF = re.compile(r"\bpage\s*\d+\s*(?:of|/)\s*\d+", re.IGNORECASE)
_PAGE = re.compile(r"\bpage\s*\d+(?:\s*(?:of|/)\s*\d+)?", re.IGNORECASE)


def may_be_page_number(line: str) -> bool:
    """Whether the line has the form of one. Whether it is one, its place says (`Running`)."""
    return bool(_NUMBER.match(line))


def lines_of(text: str, start: int = 0) -> Iterator[tuple[int, str]]:
    """Each line that says something, without the space around it, and where it starts."""
    for raw in re.split(r"(?<=[\n\f])", text):
        if said := raw.strip():
            yield start, said
        start += len(raw)


class Running:
    """What stands at the edges of the pages: heads and feet, and lines that say nothing new.

    A HEAD OR FOOT is at the edge of nearly every page, of three at least, and is kept once.
    Nearly every: "ICU charges" may come back on every other page, and is a title. Only the
    page's own number may differ in it ("Wording (UIN …) Page 6 of 25"): "Plan 1" and "Plan 2"
    are two. A parser marks the same head "##" on one page and not on the next: the marks do not
    count. A product may be called "Health Cover", none "Exclusions": that is a chapter. Pages
    with no text do not count.

    A line that counts the pages ("Wording Page 3 of 25") is one on three pages too.

    One seen first after the first page may be a chapter that fills the rest: there it is NEW.

    NO NEWS is what the page before had at the same edge, as an insurer's name from page 19 on (the
    field's way: Lin, "Header and Footer Extraction by Page-Association"). It may as well be the
    name of a chapter, so it is never taken out and tells nothing of headings: only that a table
    may go on under it.
    🔴 As a head it was: "Annexure I, items not payable" on five pages, under BENEFITS (review).
    """

    def __init__(self, text: str) -> None:
        """Read the pages of ``text``, which a form feed parts."""
        pages: list[list[tuple[int, str]]] = []
        at = 0
        for page in text.split("\f"):
            if lines := list(lines_of(page, at)):
                pages.append(lines)
            at += len(page) + 1
        self._read_heads(pages)
        self._no_news = _no_news(pages)
        self._numbers = frozenset(
            place
            for lines in pages
            for place, said in (lines[0], lines[-1])
            if len(pages) > 1 and may_be_page_number(said)
        )

    def _read_heads(self, pages: list[list[tuple[int, str]]]) -> None:
        """What is at the edge of nearly every page, and where one is new."""
        on: dict[str, int] = defaultdict(int)
        on_top: dict[str, int] = defaultdict(int)
        first: dict[str, tuple[int, int]] = {}
        counted: set[str] = set()  # "Wording Page 3 of 25": no chapter's name says so
        for number, lines in enumerate(pages):
            counted.update(self.key(said) for _, said in lines if _PAGE_OF.search(said))
            top = _keys(line for line in lines[: min(2, (len(lines) + 1) // 2)])
            for key, place in _keys(
                line for line in (*lines[:2], *lines[-2:]) if not _VALUE.search(line[1])
            ).items():
                on[key] += 1
                on_top[key] += key in top
                first.setdefault(key, (number, place))
        self._keys = frozenset(
            key
            for key, count in on.items()
            if count >= max(3, 0 if key in counted else len(pages) * 0.8)
            and not (_may_name_what_is_not_paid(key) and on_top[key] * 2 > count)
        )
        self._new = frozenset(
            first[key][1] for key in self._keys if first[key][0] > 0 and on_top[key] * 2 > on[key]
        )

    def __contains__(self, line: str) -> bool:
        """Whether this line is a head or a foot."""
        return bool(line.strip()) and self.key(line.strip()) in self._keys

    def is_number(self, start: int) -> bool:
        """Whether the line that starts here is the number of its page: at its very edge."""
        return start in self._numbers

    def is_new(self, start: int) -> bool:
        """Whether a head is seen for the first time in the line that starts here, not on page 1."""
        return start in self._new

    def says_nothing(self, text: str, start: int) -> bool:
        """Whether all of ``text``, which starts at ``start``, is heads, feet, and page numbers."""
        return all(
            may_be_page_number(said)
            or place in self._no_news
            or (said in self and not self.is_new(place))
            for place, said in lines_of(text, start)
        )

    @staticmethod
    def key(line: str) -> str:
        """The line without its marks and the page's number: the same foot on every page."""
        return _PAGE.sub("page", " ".join(_MARKS.sub("", line).split()))


def _keys(lines: Iterable[tuple[int, str]]) -> dict[str, int]:
    """The lines that may be a head or a foot, by their key, and where each starts."""
    return {
        key: place
        for place, said in lines
        if not said.startswith("|") and not _CLAUSE.match(said)
        if (key := Running.key(said))
    }


def _no_news(pages: list[list[tuple[int, str]]]) -> frozenset[int]:
    """Where a line starts that the page next to it has too: a foot, or a head of the one before.

    On a short page the upper half is the head's, the rest the foot's.
    """
    middle = [(len(lines) + 1) // 2 for lines in pages]
    heads = [_keys(p[: min(EDGE, m)]) for p, m in zip(pages, middle, strict=True)]
    feet = [_keys(p[max(len(p) - EDGE, m) :]) for p, m in zip(pages, middle, strict=True)]
    beside = [*zip(heads[1:], heads, strict=False), *zip(feet[1:], feet, strict=False)]
    beside += zip(feet, feet[1:], strict=False)
    return frozenset(place for edge, other in beside for key, place in edge.items() if key in other)


def _may_name_what_is_not_paid(line: str) -> bool:
    """Tell "EXCLUSIONS" from "For exclusions please read the policy wording carefully"."""
    return side(line) == "not paid" and len(line.split()) <= WORDS
