"""Gooclaim (T560): a grid of cells, from Word, Excel or CSV, as the tables a reader sees.

One way for all, and the form that the splitter knows (`platform/chunkers/tables.py`): a title over
the table and not in it, the names in the first lines, one row in one line. What a grid needs:

- a line over the table with one cell filled is its title, one under it a note; "Hospital: City
  Care | Effective: 1 Apr" over the names is no line of names;
- a merged cell belongs to each row and column it is over: "Cardiology" over five services, "Not
  covered" over two plans. Written once, the others say nothing. In the NAMES it stands once: "S.No"
  beside "Rate" over "NABH", which the splitter reads. A cell over the whole row is a heading in it;
- blank rows part two tables; what comes after one without names, and in the same columns, is still
  under the names above. An empty column between others is kept: 70 is the price of the third;
- a bar or a new line in a cell does not end the cell.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

#: A longer text alone in the last line of a table is a note under it.
NOTE = 60
_BARE_NUMBER = re.compile(r"\W*\d[\d,.]*\W*$")


@dataclass(frozen=True)
class Merged:
    """Cells that are one: its first and last row, its first and last column."""

    top: int
    bottom: int
    left: int
    right: int

    def moved(self, by: int) -> Merged:
        """The same in rows that begin ``by`` later."""
        return Merged(self.top - by, self.bottom - by, self.left, self.right)


@dataclass(frozen=True)
class _Names:
    """The first line of the table above, and the columns it is over."""

    line: list[str]
    left: int
    right: int


def to_markdown(rows: Sequence[Sequence[str]], merged: Sequence[Merged] = ()) -> str:
    """The tables of a grid, and the lines that stand over, between and under them."""
    width = max(map(len, rows), default=0)
    cells = [
        [" ".join(str(cell).split()) for cell in row] + [""] * (width - len(row)) for row in rows
    ]
    parts: list[str] = []
    names: _Names | None = None
    for start, end in _blocks(cells):
        inside = [one.moved(start) for one in merged if start <= one.top < end]
        said, names = _block(cells[start:end], inside, names)
        parts += said
    return "\n\n".join(parts)


def _blocks(cells: Sequence[Sequence[str]]) -> list[tuple[int, int]]:
    """The rows between blank ones."""
    blocks, start = [], None
    for number, row in enumerate([*cells, []]):
        if any(row):
            start = number if start is None else start
        elif start is not None:
            blocks.append((start, number))
            start = None
    return blocks


def _block(
    rows: list[list[str]], merged: list[Merged], above: _Names | None
) -> tuple[list[str], _Names | None]:
    """What is written of the rows, and the names that what comes after may be under."""
    first = next((number for number, row in enumerate(rows) if _says(row) > 1), None)
    if first is None:  # no table: lines of text, each in a cell
        return [_text(row) for row in rows], above
    while first + 1 < len(rows) and _is_about_the_table(rows[first], rows[first + 1]):
        first += 1
    _fill(rows, merged, first)
    last = len(rows) - 1
    while _says(rows[last]) == 1 and _is_a_note(_text(rows[last])):
        last -= 1  # "* Taxes extra"; a short name alone is a service with nothing said of it
    table = rows[first : last + 1]
    filled = [column for column in range(len(table[0])) if any(row[column] for row in table)]
    left, right = filled[0], filled[-1]
    names = _Names(table[0], left, right)
    if first == 0 and above and _is_under(table, above, left, right):
        names, left, right = above, above.left, above.right
        table = [above.line, *table]
    elif any(_BARE_NUMBER.match(cell) for cell in table[0][1:]):
        names = None  # it has none itself
    lines = [
        "| " + " | ".join(cell.replace("|", "\\|") for cell in row[left : right + 1]) + " |"
        for row in table
    ]
    lines.insert(1, "|" + " --- |" * (right - left + 1))
    over, under = rows[:first], rows[last + 1 :]
    return [*map(_text, over), "\n".join(lines), *map(_text, under)], names


def _is_a_note(text: str) -> bool:
    return len(text) > NOTE or text[0] in "*#" or text.lower().startswith(("note", "n.b"))


def _is_about_the_table(row: list[str], below: list[str]) -> bool:
    """Tell "Hospital: City Care | Effective: 1 Apr" over a full line of names from names."""
    said = [cell for cell in row if cell]
    return (
        _says(row) < _says(below)
        and all(":" in cell or any(map(str.isdigit, cell)) for cell in said)
        and not any(_BARE_NUMBER.match(cell) for cell in [*said, *below])
        and all(under for cell, under in zip(row, below, strict=True) if cell)
    )


def _is_under(table: list[list[str]], above: _Names, left: int, right: int) -> bool:
    """Whether these rows go on under the names above the blank row: data, in its columns."""
    return (
        above.left <= left
        and right <= above.right
        and any(_BARE_NUMBER.match(cell) for cell in table[0][left + 1 :])
    )


def _fill(rows: list[list[str]], merged: list[Merged], first: int) -> None:
    """A merged cell's text into each of its cells, under the names."""
    names_end = first
    for _ in range(3):  # names in two or three lines: "Rate" over "NABH" over "Min | Max"
        for one in merged:
            if one.top <= names_end and one.top >= first and one.bottom < len(rows):
                over_some = one.right > one.left and _says(rows[one.top]) > 1
                names_end = max(names_end, one.bottom + (1 if over_some else 0))
    for one in merged:
        if one.top <= names_end or not (text := rows[one.top][one.left]):
            continue
        is_heading = one.right > one.left and one.top == one.bottom and _says(rows[one.top]) == 1
        if is_heading and one.right - one.left + 1 >= sum(
            any(row[column] for row in rows[first:]) for column in range(len(rows[0]))
        ):
            continue
        for row in rows[one.top : one.bottom + 1]:
            if not any(row):
                continue
            for column in range(one.left, min(one.right + 1, len(row))):
                row[column] = row[column] or text


def _says(row: Sequence[str]) -> int:
    return sum(map(bool, row))


def _text(row: Sequence[str]) -> str:
    return " · ".join(filter(None, row))
