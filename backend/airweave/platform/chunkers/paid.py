"""Gooclaim (T560): whether a line speaks of what is paid, or of what is not.

🔴 The two never stand under each other, and a line that says one of them may be a chapter's name.
"""

from __future__ import annotations

import re

_NOT_PAID = re.compile(
    r"\bexclu(?!siv)|\bexceptions?\b|\bdisallow|\bdeductions?\b"
    r"|\bnon-?\s?(?:payable|admissible)|\binadmissible"
    r"|\bnot\s+(?:be\s+)?(?:cover|pa(?:y|id)|admissible|reimburs|insured|liable)"
    r"|\b(?:cover|pay|paid|milega|milta|milti)\b.{0,20}\bnahi|\bnahi\b.{0,20}\b(?:cover|mileg|milt)"
    r"|\b(?:cover|benefit)\w*\b.{0,20}\bnot\s+(?:be\s+)?available|\bno\s+(?:cover|benefit)"
    r"|अपवर्जन|बहिष्करण|(?:कवर|भुगतान|देय|शामिल|मिले).{0,20}नहीं|नहीं.{0,20}(?:कवर|भुगतान|मिले)",
    re.IGNORECASE,
)
_PAID = re.compile(r"\bbenefits?\b|\bcover(?:s|age|ages|ed)?\b|\bpayable\b|लाभ|कवर", re.IGNORECASE)


def side(title: str) -> str:
    """Tell whether the line speaks of what is paid, of what is not, or of neither."""
    if _NOT_PAID.search(title):
        return "not paid"
    return "paid" if _PAID.search(title) else ""


def disagree(one: str, other: str) -> bool:
    """Whether one speaks of what is paid and the other of what is not."""
    return {side(one), side(other)} == {"paid", "not paid"}
