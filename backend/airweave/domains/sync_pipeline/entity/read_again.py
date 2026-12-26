"""Gooclaim (T561): the mark on a document that the next sync reads again.

A sync takes a file for unchanged when its hash is the one saved. A document that was not
read, or not whole, is saved with this mark in place of the hash, so the next sync sees a
change. It is saved all the same: a document the database does not know is never deleted
when its file is. A whole library gets it when its reader has changed
(``api/v1/endpoints/read_again.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

_PREFIX = "read-again"
#: A page nobody can ever read is not paid for in every sync for ever: a document is given
#: up, until its file changes, when both are over. The days alone would give up after two tries
#: where a library syncs once a month, the tries alone after an hour where it syncs all the time.
_FOR, _TRIES = timedelta(days=7), 5


@dataclass(frozen=True)
class Mark:
    """What is known of the reading so far."""

    #: the day it was first not read whole
    since: date
    #: how often it was read since then
    tries: int
    #: parts missing in what the library holds; None when it holds nothing of this file
    missing: Optional[int]
    #: the file's own hash
    file_hash: str

    def __str__(self) -> str:
        """As it is saved."""
        missing = "all" if self.missing is None else self.missing
        return f"{_PREFIX}:{self.since.isoformat()}:{self.tries}:{missing}:{self.file_hash}"

    @classmethod
    def of(cls, saved: Optional[str], file_hash: str) -> Optional["Mark"]:
        """The mark that was saved for this very file, or None: another version, or no mark."""
        parts = (saved or "").split(":", 4)
        if len(parts) != 5 or parts[0] != _PREFIX or parts[4] != file_hash:
            return None
        try:
            missing = None if parts[3] == "all" else int(parts[3])
            return cls(date.fromisoformat(parts[1]), int(parts[2]), missing, file_hash)
        except ValueError:  # not written by us: the document is taken for a changed one
            return None


def is_marked(saved: str) -> bool:
    """Is it a mark, and not a file's own hash?"""
    return saved.startswith(f"{_PREFIX}:")


def to_save(earlier: Optional[Mark], missing: Optional[int], file_hash: str, today: date) -> str:
    """What to save for a document of which the library now misses ``missing`` parts.

    The file's own hash when it is given up: the next sync takes it for unchanged.
    """
    since = earlier.since if earlier else today
    tries = earlier.tries + 1 if earlier else 1
    if today - since >= _FOR and tries >= _TRIES:
        return file_hash
    return str(Mark(since, tries, missing, file_hash))
