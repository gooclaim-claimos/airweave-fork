"""Gooclaim (T561): the mark on a document that the next sync reads again.

A sync takes a file for unchanged when its hash is the one saved. A document that was not
read, or not whole, is saved with this mark in place of the hash, so the next sync sees a
change. It is saved all the same: a document the database does not know is never deleted
when its file is.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

_PREFIX = "read-again"
#: A page nobody can ever read is not paid for in every sync for ever: a document is read
#: again for this long after the first time, and is then done with until its file changes.
_FOR = timedelta(days=7)


@dataclass(frozen=True)
class Mark:
    """What is known of the reading so far."""

    #: the day it was first not read whole
    since: date
    #: parts missing in what the library holds; None when it holds nothing of this file
    missing: Optional[int]
    #: the file's own hash
    file_hash: str

    def __str__(self) -> str:
        """As it is saved."""
        missing = "all" if self.missing is None else self.missing
        return f"{_PREFIX}:{self.since.isoformat()}:{missing}:{self.file_hash}"

    @classmethod
    def of(cls, saved: Optional[str], file_hash: str) -> Optional["Mark"]:
        """The mark that was saved for this very file, or None: another version, or no mark."""
        parts = (saved or "").split(":", 3)
        if len(parts) != 4 or parts[0] != _PREFIX or parts[3] != file_hash:
            return None
        missing = None if parts[2] == "all" else int(parts[2])
        return cls(date.fromisoformat(parts[1]), missing, file_hash)


def to_save(earlier: Optional[Mark], missing: Optional[int], file_hash: str, today: date) -> str:
    """What to save for a document of which the library now misses ``missing`` parts."""
    since = earlier.since if earlier else today
    if today - since >= _FOR:
        return file_hash
    return str(Mark(since, missing, file_hash))
