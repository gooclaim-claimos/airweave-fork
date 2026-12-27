"""Gooclaim (T560): a grid of cells, from Word, Excel or CSV, as the tables a reader sees.

One way for the three, and the form that the splitter knows (`platform/chunkers/tables.py`): a title
over the table and not in it, the names in the first lines, one row in one line. What a grid needs:

- a line over the table with one cell filled is its title, one under it a note;
- blank rows part two tables; blank columns say nothing;
- a cell merged DOWN belongs to each of its rows: "Cardiology" over five services. Written once,
  four services have no department. In the names it stands once: "S.No" beside "Rate" over "NABH";
- a bar or a new line in a cell does not end the cell.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Merged:
    """Cells that are one: the first and the last row, and the column its text is in."""

    top: int
    bottom: int
    column: int


def to_markdown(rows: Sequence[Sequence[str]], merged: Sequence[Merged] = ()) -> str:
    """The tables of a grid, and the lines that stand over, between and under them."""
    cells = [[" ".join(str(cell).split()) for cell in row] for row in rows]
    return "\n\n".join(
        part for start, end in _blocks(cells) for part in _block(cells, start, end, merged) if part
    )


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
    cells: Sequence[Sequence[str]], start: int, end: int, merged: Sequence[Merged]
) -> list[str]:
    filled = [number for number in range(start, end) if _says(cells[number]) > 1]
    if not filled:  # no table: lines of text, each in a cell
        return [_only(cells[number]) for number in range(start, end)]
    first = filled[0]
    rows = [list(row) for row in cells[first:end]]
    for one in merged:  # before the last row is looked for: "ICU" and a merged note are a row
        if first < one.top < end and one.column < len(rows[one.top - first]):
            for row in rows[one.top + 1 - first : one.bottom + 1 - first]:
                if one.column < len(row) and any(row) and not row[one.column]:
                    row[one.column] = rows[one.top - first][one.column]
    last = first + max(number for number, row in enumerate(rows) if _says(row) > 1)
    rows = rows[: last + 1 - first]
    width = max(map(len, rows))
    rows = [[*row, *([""] * (width - len(row)))] for row in rows]
    used = [column for column in range(width) if any(row[column] for row in rows)]
    lines = [
        "| " + " | ".join(row[column].replace("|", "\\|") for column in used) + " |" for row in rows
    ]
    table = "\n".join([lines[0], "|" + " --- |" * len(used), *lines[1:]])
    return [
        *(_only(cells[number]) for number in range(start, first)),
        table,
        *(_only(cells[number]) for number in range(last + 1, end)),
    ]


def _says(row: Sequence[str]) -> int:
    return sum(map(bool, row))


def _only(row: Sequence[str]) -> str:
    """The one cell of a row that has one."""
    return next(filter(None, row), "")
