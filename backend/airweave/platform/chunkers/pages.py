"""Gooclaim (T560): what is on a page and no part of the text: its number, its head, its foot."""

from __future__ import annotations

import re
from collections import Counter

_NUMBER = re.compile(r"\W*(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?\W*$", re.IGNORECASE)
_DIGITS = re.compile(r"\d+")


def is_page_number(line: str) -> bool:
    """Whether the line is one: "12", "Page 3 of 10"."""
    return bool(_NUMBER.match(line))


class Running:
    """The heads and feet of a document: at the edge of nearly every page, of three at least.

    Nearly every: "ICU charges" may come back on every other page, and is a title. The numbers in a
    line may differ ("Wording (UIN …) Page 6 of 25"). Pages with no text are not counted.
    """

    def __init__(self, text: str) -> None:
        """Read the pages of ``text``, which a form feed parts."""
        pages = [
            [line for raw in page.splitlines() if (line := raw.strip())]
            for page in text.split("\f")
        ]
        pages = [page for page in pages if page]
        on = Counter(
            key
            for page in pages
            for key in {self.key(line) for line in (*page[:2], *page[-2:]) if line[0] != "|"}
        )
        self._keys = frozenset(
            key for key, count in on.items() if count >= max(3, len(pages) * 0.8)
        )

    def __contains__(self, line: str) -> bool:
        """Whether this line is one of them, or a page's number."""
        said = line.strip()
        return bool(said) and (is_page_number(said) or self.key(said) in self._keys)

    @staticmethod
    def key(line: str) -> str:
        """The line without its numbers: the same foot on every page."""
        return _DIGITS.sub("0", line)
