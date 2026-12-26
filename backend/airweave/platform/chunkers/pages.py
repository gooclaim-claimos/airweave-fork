"""Gooclaim (T560): what is on a page and no part of the text: its number, its head, its foot."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence

from airweave.platform.chunkers.paid import side

#: "12", "- 12 -", "Page 3 of 10". Not "₹ 500": an amount may stand alone on a line.
_NUMBER = re.compile(
    r"[\s*_\-–—]*(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?[\s*_\-–—]*$", re.IGNORECASE
)
_CLAUSE = re.compile(r"#+\s*\(?(?:\d|[a-z]{1,4}[.)])", re.IGNORECASE)
_MARKS = re.compile(r"^#+|</?u>|\*\*|__")
_PAGE = re.compile(r"\bpage\s*\d+(?:\s*(?:of|/)\s*\d+)?", re.IGNORECASE)


def may_be_page_number(line: str) -> bool:
    """Whether the line has the form of one. Whether it is one, its place says (`Running`)."""
    return bool(_NUMBER.match(line))


class Running:
    """The heads and feet of a document: at the edge of nearly every page, of three at least.

    Nearly every: "ICU charges" may come back on every other page, and is a title. Only the page's
    own number may differ in them ("Wording (UIN …) Page 6 of 25"): "Plan 1" and "Plan 2" are two.
    A parser marks the same head "##" on one page and not on the next: the marks do not count.
    Pages with no text are not counted. A product may be called "Health Cover", none "Exclusions":
    that is a chapter, on however many pages.

    A part of a document may have its own (an insurer's name from page 19 on). What the field does
    is to look at the pages next to a page (Lin, "Header and Footer Extraction by
    Page-Association"). So a line that `FOLLOWING` pages or more have one after the other is one
    too, unless it may be a chapter's name: marked as a heading, or it says what is paid or not.
    """

    FOLLOWING = 5
    #: The lines of an edge: a foot of three is the product, its number and the page.
    EDGE = 3

    def __init__(self, text: str) -> None:
        """Read the pages of ``text``, which a form feed parts."""
        edges: list[list[tuple[int, str]]] = []
        at = 0
        for page in text.split("\f"):
            lines, place = [], at
            for raw in page.split("\n"):
                if said := raw.strip():
                    lines.append((place, said))
                place += len(raw) + 1
            if lines:
                edges.append([*lines[: self.EDGE], *lines[-self.EDGE :]])
            at += len(page) + 1
        on: dict[str, list[int]] = defaultdict(list)
        marked: dict[str, int] = defaultdict(int)
        for number, edge in enumerate(edges):
            lines_of_it = {
                self.key(said): said
                for _, said in edge
                if not said.startswith("|") and not _CLAUSE.match(said)
            }
            for key, said in lines_of_it.items():
                on[key].append(number)
                marked[key] += said.startswith("#")
        self._keys = frozenset(
            key
            for key, pages in on.items()
            if key
            and (
                (len(pages) >= max(3, len(edges) * 0.8) and side(key) != "not paid")
                or (
                    _following(pages) >= self.FOLLOWING
                    and marked[key] * 2 < len(pages)
                    and not side(key)
                )
            )
        )
        self._numbers = frozenset(
            place
            for edge in edges
            for place, said in (edge[0], edge[-1])
            if len(edges) > 1 and may_be_page_number(said)
        )

    def __contains__(self, line: str) -> bool:
        """Whether this line is a head or a foot."""
        return bool(line.strip()) and self.key(line.strip()) in self._keys

    def is_number(self, start: int) -> bool:
        """Whether the line that starts here is the number of its page: at its very edge."""
        return start in self._numbers

    def says_nothing(self, text: str) -> bool:
        """Whether all of ``text`` is heads, feet, and what may be a page's number."""
        return all(
            not line.strip() or line in self or may_be_page_number(line)
            for line in text.splitlines()
        )

    @staticmethod
    def key(line: str) -> str:
        """The line without its marks and the page's number: the same foot on every page."""
        return _PAGE.sub("page", " ".join(_MARKS.sub("", line).split()))


def _following(pages: Sequence[int]) -> int:
    """The most of ``pages`` that come one after the other."""
    longest = now = 1
    for before, page in zip(pages, pages[1:], strict=False):
        now = now + 1 if page == before + 1 else 1
        longest = max(longest, now)
    return longest
