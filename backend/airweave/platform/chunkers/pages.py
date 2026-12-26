"""Gooclaim (T560): what is on a page and no part of the text: its number, its head, its foot."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator

from airweave.platform.chunkers.paid import side

#: "12", "- 12 -", "Page 3 of 10". Not "₹ 500": an amount may stand alone on a line.
_NUMBER = re.compile(
    r"[\s*_\-–—]*(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?[\s*_\-–—]*$", re.IGNORECASE
)
_CLAUSE = re.compile(r"#+\s*\(?(?:\d|[a-z]{1,4}[.)])", re.IGNORECASE)
_MARKS = re.compile(r"^#+|</?u>|\*\*|__")
#: A line that says an amount, a share or a time is the document's own, on however many pages.
_VALUE = re.compile(
    r"₹|\d\s*%|\b(?:rs|inr|lakhs?|crores?|percent)\b|\d\s*(?:days?|months?|years?|hours?)\b",
    re.IGNORECASE,
)
#: A chapter's name is short.
WORDS = 7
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

    NO NEWS is what the page before had at the same edge, as an insurer's name from page 19 on (the
    field's way: Lin, "Header and Footer Extraction by Page-Association"). It may as well be a
    chapter's name on each of its pages, so it is never taken out: it only changes nothing.
    🔴 As a head it was: "Annexure I, items not payable" on five pages, under BENEFITS (review).
    """

    #: The lines of an edge: a foot of three is the product, its number and the page.
    EDGE = 3

    def __init__(self, text: str) -> None:
        """Read the pages of ``text``, which a form feed parts."""
        pages: list[list[tuple[int, str]]] = []
        at = 0
        for page in text.split("\f"):
            if lines := list(lines_of(page, at)):
                pages.append(lines)
            at += len(page) + 1
        # On a short page the upper half is the head's, the rest the foot's.
        middle = [(len(lines) + 1) // 2 for lines in pages]
        heads = [self._edge(p[: min(self.EDGE, m)]) for p, m in zip(pages, middle, strict=True)]
        feet = [
            self._edge(p[max(len(p) - self.EDGE, m) :]) for p, m in zip(pages, middle, strict=True)
        ]
        on: dict[str, int] = defaultdict(int)
        on_top: dict[str, int] = defaultdict(int)
        for head, foot in zip(heads, feet, strict=True):
            for key in {*head, *foot}:
                on[key] += 1
                on_top[key] += key in head
        self._keys = frozenset(
            key
            for key, count in on.items()
            if count >= max(3, len(pages) * 0.8)
            and not (_may_name_what_is_not_paid(key) and on_top[key] * 2 > count)
        )
        self._no_news = {
            place
            for edges in (heads, feet)
            for before, edge in zip(edges, edges[1:], strict=False)
            for key, place in edge.items()
            if key in before
        }
        # A foot is none on its first page either; what may be a head is: a chapter begins there.
        self._no_news |= {
            place
            for foot, after in zip(feet, feet[1:], strict=False)
            for key, place in foot.items()
            if key in after
        }
        self._numbers = frozenset(
            place
            for lines in pages
            for place, said in (lines[0], lines[-1])
            if len(pages) > 1 and may_be_page_number(said)
        )

    @classmethod
    def _edge(cls, lines: list[tuple[int, str]]) -> dict[str, int]:
        """The lines of an edge that may be a head or a foot, by their key."""
        return {
            key: place
            for place, said in lines
            if not said.startswith("|") and not _CLAUSE.match(said) and not _VALUE.search(said)
            if (key := cls.key(said))
        }

    def __contains__(self, line: str) -> bool:
        """Whether this line is a head or a foot."""
        return bool(line.strip()) and self.key(line.strip()) in self._keys

    def is_number(self, start: int) -> bool:
        """Whether the line that starts here is the number of its page: at its very edge."""
        return start in self._numbers

    def is_no_news(self, start: int) -> bool:
        """Whether the page next to it has the line that starts here at the same edge too."""
        return start in self._no_news

    def says_nothing(self, text: str, start: int) -> bool:
        """Whether all of ``text``, which starts at ``start``, is heads, feet, and page numbers."""
        return all(
            said in self or may_be_page_number(said) or self.is_no_news(place)
            for place, said in lines_of(text, start)
        )

    @staticmethod
    def key(line: str) -> str:
        """The line without its marks and the page's number: the same foot on every page."""
        return _PAGE.sub("page", " ".join(_MARKS.sub("", line).split()))


def _may_name_what_is_not_paid(line: str) -> bool:
    """Tell "EXCLUSIONS" from "For exclusions please read the policy wording carefully"."""
    return side(line) == "not paid" and len(line.split()) <= WORDS
