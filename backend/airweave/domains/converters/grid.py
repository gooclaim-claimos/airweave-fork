"""Gooclaim (T560): a grid of cells, from Word, Excel or CSV, as the tables a reader sees.

One way for all, and the form that the splitter knows (`platform/chunkers/tables.py`): a title over
the table and not in it, ONE line of names, one row in one line. The splitter repeats that line on
every piece, so what is in it must be the names, all of them, and nothing else:

- names in two or three lines are written as one: "Silver" over "3 Lakh | 5 Lakh" is "Silver 3
  Lakh | Silver 5 Lakh". A premium that does not say its sum insured is of no use;
- a row says what it is about in its first cell, a second line of names does not: "Room rent | 1% |
  2%" under "Benefit | Silver | Gold" is a row, and was on every piece as a name (review);
- a table begins at a blank row, and where the names come again, or others do, under a line of their
  own ("Zone 2"). 🔴 Zone 2's premiums stood under "Zone 1" (review, 2026-12-27);
- a wrong name is worse than none. Rows after a blank one get the names above only when what is in
  them was in those columns before; else no line of names, and their empty columns are kept: 70 is
  the price of the third;
- a line over the table with one cell filled is its title, one under it a note. Is another of its
  kind in the table, "Zone 2" under "Zone 1", both stand in it over their rows;
- a merged cell belongs to each row and column it is over: "Cardiology" over five services, "Not
  covered" over two plans. Alone in its row it is a heading, and stands once;
- a bar or a new line in a cell does not end the cell.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

#: A longer text alone in the last line of a table is a note under it.
NOTE = 60
#: Names stand in no more lines than this.
NAME_LINES = 3
_BARE_NUMBER = re.compile(r"\W*\d[\d,.]*\W*$")
#: What stands in a cell, and is no column's name.
_VALUE = re.compile(
    r"\W*$|\W*(?:not? |un)?(?:covered|payable|paid|applicable|available|included|allowed|limit)\b"
    r"|(?:yes|no|nil|none|na|n/a|free|full|actuals?|optional|excluded|unlimited|waived)\W*$"
    r"|(?:as per|on|at|up ?to|within|above|below|upon|subject|per)\b.*\w|(?:max|min)\b.*\d|[✓✗☑☒]",
    re.IGNORECASE,
)
#: "3000 per day", "30% of the fee", "Rs. 1500": a price, no name. "3 Lakh" and "2025" may be one,
#: "2000 per day" is not a year.
_YEAR = r"(?:19|20)\d\d\b(?!\W*(?:per|a|each|for|rs|inr|day|hour|visit|session|sitting)\b|\s*[%+])"
_AMOUNT = re.compile(
    rf"\W*(?!{_YEAR})(?:rs|inr)?\W*\d[\d,.]*(?!\d)(?!\s*(?:lakhs?|lacs?|cr|crores?|l)\b)",
    re.IGNORECASE,
)
#: How the first column of a table is called. Not "Bed" or "Surgery": rows are called so too.
_FIRST_NAME = re.compile(
    r"\W*(?:(?:s|sl|sr|serial)\W*(?:no|number)?|no|#|code|age(?: (?:band|group|in years))?|year"
    r"|(?:name of (?:the )?)?(?:service|item|particular|description|benefit|cover|coverage|plan"
    r"|room|relationship|package|procedure|treatment|test|department|speciality|specialty|hospital|city|state|location"
    r"|category|ward|sum insured|type|name|document|disease|illness|feature|section|clause)s?"
    r"(?: (?:name|code|type|category|description))?|क्र.*|विवरण|सेवा|आयु)\W*$",
    re.IGNORECASE,
)


#: A part of a list: "Zone 2 (rest of India)", "Tier II", "Plan Gold". Not "Room service".
_PART = re.compile(
    r"((?i:zone|tier|plan|category|class|part|section|annexure|group|region|option|schedule|slab)"
    r"|\w+(?=\W+(?:\d+|[A-Z]|[IVX]+)\b))\b"
)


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


@dataclass
class _Table:
    """What was written of a table, for the rows that come after it."""

    names: list[str]
    left: int
    right: int
    #: What stood in each column.
    held: dict[int, set[str]] = field(default_factory=dict)


def to_markdown(rows: Sequence[Sequence[str]], merged: Sequence[Merged] = ()) -> str:
    """The tables of a grid, and the lines that stand over, between and under them."""
    width = max(map(len, rows), default=0)
    cells = [[" ".join(str(c).split()) for c in row] + [""] * (width - len(row)) for row in rows]
    parts: list[str] = []
    above: _Table | None = None
    for start, end in _tables(cells):
        inside = [
            Merged(one.top, one.bottom, one.left, min(one.right, width - 1)).moved(start)
            for one in merged
            if start <= one.top < end and one.left < width
        ]
        said, above = _table(cells[start:end], inside, above)
        parts += said
    return "\n\n".join(parts)


def _tables(cells: Sequence[Sequence[str]]) -> list[tuple[int, int]]:
    """The rows between blank ones, parted again where another table begins."""
    found, start, names = [], None, None
    for number, row in enumerate([*cells, []]):
        if not any(row):
            if start is not None:
                found.append((start, number))
            start = names = None
            continue
        if start is None:
            start = number
        elif names is not None and (begins := _where_another_begins(cells, number, names, start)):
            found.append((start, begins))
            start, names = begins, row
        if names is None and _says(row) > 1:
            names = row
    return found


def _where_another_begins(
    cells: Sequence[Sequence[str]], number: int, names: Sequence[str], start: int
) -> int | None:
    """The row where a table begins whose names are in row ``number``: its title goes with it."""
    row, before = cells[number], cells[number - 1]
    has_a_title = _says(before) == 1 and number - 1 > start
    is_again = row == names and not _has_bare_number(row)
    is_other = (
        has_a_title
        and number + 1 < len(cells)
        and _are_names(row, names, under_a_title=True, after=cells[number + 1])
    )
    if is_again or is_other:
        return number - 1 if has_a_title else number
    if has_a_title and number + 1 < len(cells):
        rows = [one for one in cells[start : number - 1] if _says(one) > 1][1:]
        held = {n: {one[n] for one in rows} for n in range(len(row))}
        if _are_over_numbers(row, cells[number + 1], held):
            return number - 1
    return None


def _are_over_numbers(
    row: Sequence[str], after: Sequence[str], held: Mapping[int, Collection[str]]
) -> bool:
    """Whether a row of text is names by what is under it: numbers, where numbers were before.

    "Investigation | Day rate" in a tariff. Not "Delivery | Any hospital" over "Newborn | 25000" in
    a table of words: that is a row, and stood as names over all the benefits (review).
    """
    columns = [column for column, cell in enumerate(row) if cell][1:]
    return (
        bool(columns)
        and not _has_bare_number(row)
        and not _is_value(row)
        and not any(_AMOUNT.match(row[n]) for n in columns)
        and all(_BARE_NUMBER.match(after[n]) and _are_numbers(held.get(n, ())) for n in columns)
    )


def _are_numbers(cells: Collection[str]) -> bool:
    """Whether most of what a column holds are bare numbers."""
    said = [cell for cell in cells if cell]
    return 2 * sum(bool(_BARE_NUMBER.match(cell)) for cell in said) > len(said)


def _are_names(
    row: Sequence[str],
    above: Sequence[str],
    *,
    under_a_title: bool = False,
    after: Sequence[str] = (),
) -> bool:
    """Whether a row of text is the names of a table: by what its first column is called.

    "Limit" and "Per day" are values under "Covered", and names over numbers.
    """
    first = next((column for column, cell in enumerate(row) if cell), 0)
    if _says(row) < 2 or _has_bare_number(row):
        return False
    is_called_so = _FIRST_NAME.match(row[first]) is not None
    if is_called_so and under_a_title and _has_bare_number(after):
        return True
    has_values = _is_value(row[first + 1 :])
    return not has_values and (is_called_so or row[first].casefold() == above[first].casefold())


def _table(
    rows: list[list[str]], merged: list[Merged], above: _Table | None
) -> tuple[list[str], _Table | None]:
    """What is written of the rows of one table."""
    first = next((number for number, row in enumerate(rows) if _says(row) > 1), None)
    if first is None:  # no table: lines of text, each in a cell
        return [_text(row) for row in rows], above
    while first + 1 < len(rows) and (
        _is_about_the_table(rows[first], rows[first + 1])
        or _is_a_title(rows[first], rows[first + 1])
    ):
        first += 1
    columns = [n for n in range(len(rows[0])) if any(row[n] for row in rows[first:])]
    left, right = columns[0], columns[-1]
    is_later = above is not None and above.left <= left and right <= above.right
    last_name = _last_of_the_names(rows, merged, first)
    if (is_later and not _has_its_own_names(rows, merged, first, above)) or (
        # "Level 1", over three rows of its own
        any(m.left == left and m.top == first and m.bottom > last_name for m in merged)
        and not _FIRST_NAME.match(rows[first][left])
    ):
        last_name = first - 1
    has_names = last_name >= first
    _fill(rows, merged, last_name, left)
    names = (
        _in_one_line(rows[first : last_name + 1], merged, first)
        if has_names
        else [""] * len(rows[0])
    )
    data = rows[last_name + 1 :]
    notes: list[str] = []
    while len(data) > 1 and _says(data[-1]) == 1 and _is_a_note(_text(data[-1])):
        notes.insert(0, _text(data.pop()))  # a short name alone is a service with no price
    if not has_names and above is not None and is_later:
        left, right = above.left, above.right
        if _was_there(data[0], above):
            names = above.names
        elif _has_bare_number(data[0]):  # the splitter sees that it is no line of names
            names = data.pop(0)
    over = [_text(row) for row in rows[:first]]
    if first and _says(rows[first - 1]) == 1 and _mark_parts(over[-1], data):
        data.insert(0, [""] * left + [f"**{over.pop()}**"] + [""] * (len(rows[0]) - left - 1))
    held = {n: {row[n].casefold() for row in data if row[n]} for n in range(left, right + 1)}
    lines = [
        "| " + " | ".join(cell.replace("|", "\\|") for cell in row[left : right + 1]) + " |"
        for row in [names, *data]
    ]
    lines.insert(1, "|" + " --- |" * (right - left + 1))
    said = [*over, "\n".join(lines), *notes]
    return said, _Table(names, left, right, held)


def _has_its_own_names(
    rows: list[list[str]], merged: list[Merged], first: int, above: _Table
) -> bool:
    """Whether a table in the columns of the one above it begins with names."""
    row, after = rows[first], rows[first + 1] if first + 1 < len(rows) else []
    if _are_names(row, above.names, under_a_title=first > 0, after=after):
        return True
    if _is_value(row) or _has_bare_number(row):
        return False
    is_over_two = any(one.top == first and one.right > one.left for one in merged)
    return is_over_two or (bool(after) and _are_over_numbers(row, after, above.held))


def _mark_parts(title: str, data: list[list[str]]) -> bool:
    """Mark the lines in a table that are of one kind with its title; whether there are any.

    🔴 "Zone 1" stood over the premiums of Zone 2, whose line was in the table (review). Marked, the
    splitter puts each over its own rows.
    """
    if not (kind := _PART.match(title)):
        return False
    parts = [
        row
        for row in data
        if _says(row) == 1
        and (part := _PART.match(_text(row)))
        and part[1].casefold() == kind[1].casefold()
    ]
    for row in parts:
        row[:] = [f"**{cell}**" if cell else "" for cell in row]
    return bool(parts)


def _was_there(row: Sequence[str], above: _Table) -> bool:
    """Whether a row goes on with the table above: each column but the first holds what it held."""
    rest = range(above.left + 1, above.right + 1)
    return bool(row[above.left]) and all(
        row[n] and (row[n].casefold() in above.held.get(n, ()) or bool(_VALUE.match(row[n])))
        for n in rest
    )


def _is_value(row: Sequence[str]) -> bool:
    return any(_VALUE.match(cell) for cell in row if cell)


def _is_a_note(text: str) -> bool:
    return len(text) > NOTE or text[0] in "*#" or text.lower().startswith(("note", "n.b"))


def _is_about_the_table(row: list[str], below: list[str]) -> bool:
    """Tell "Hospital: City Care | Effective: 1 Apr" over a full line of names from names.

    "3 Lakh | 5 Lakh" over "Individual | Floater" are names in two lines: no colon in them.
    """
    said = [cell for cell in row if cell]
    return (
        1 < _says(row) < _says(below)
        and any(":" in cell for cell in said)
        and all(":" in cell or any(map(str.isdigit, cell)) for cell in said)
        and not _has_bare_number([*row, *below])
        and all(under for cell, under in zip(row, below, strict=True) if cell)
    )


def _is_a_title(row: list[str], below: list[str]) -> bool:
    """Tell "City Care Hospital | | | Tariff 2025" over "S.No | Service | …" from names."""
    first = next((column for column, cell in enumerate(row) if cell), 0)
    return (
        1 < _says(row) < _says(below)
        and _FIRST_NAME.match(row[first]) is None
        and _FIRST_NAME.match(below[first]) is not None
        and not _has_bare_number([*row, *below])
    )


def _has_bare_number(cells: Sequence[str]) -> bool:
    return any(_BARE_NUMBER.match(cell) for cell in cells)


def _last_of_the_names(rows: list[list[str]], merged: list[Merged], first: int) -> int:
    """The last line of the names: "Rate" over "NABH | Non-NABH" over "Min | Max".

    A line belongs to them when it holds no value and no bare number, and names, in more than one
    of its columns, what a merged cell above it is over. Of a program that merges nothing: when it
    fills columns that the line above left empty, the two fill all, and a row comes after it.
    """
    last = first
    while last - first + 1 < NAME_LINES and last + 1 < len(rows):
        if not _is_a_line_of_names(rows, merged, first, last):
            break
        last += 1
    return last


def _is_a_line_of_names(rows: list[list[str]], merged: list[Merged], first: int, last: int) -> bool:
    """Whether the row after ``last`` goes on with the names."""
    line, below = rows[last], rows[last + 1]
    begins = min(n for row in rows[first:] for n, cell in enumerate(row) if cell)
    if below[begins]:  # a row says there what it is about: "Room rent", "Bypass surgery"
        is_called_so = _FIRST_NAME.match(below[begins]) is not None  # "Age" under "Plan"
        if not is_called_so or _says(line) >= _says(below):
            return False
    if _is_value(below) or (_has_bare_number(below) and not _are_sums(below)):
        return False
    fills = any(under and not cell for cell, under in zip(line, below, strict=True))
    over = [one for one in merged if first <= one.top <= last <= one.bottom]
    if fills and any(one.top == first and one.bottom > last for one in over):
        return True  # "S.No" is merged down over it
    for one in over:
        named = _says(below[one.left : one.right + 1])
        # "Rate", over the same two columns as "2024", is a name when "Min | Max" are under it.
        again = Merged(last + 1, last + 1, one.left, one.right)
        if one.right > one.left and (
            named > 1
            or (again in merged and last + 2 < len(rows) and _says(below) > 1)
            and _is_a_line_of_names(rows, [again], last + 1, last + 1)
        ):
            return True
    after = rows[last + 2] if last + 2 < len(rows) else []
    return (
        min(_says(line), _says(below)) > 1
        and fills
        and (_has_bare_number(after) or (not below[begins] and bool(after) and bool(after[begins])))
        and all(a or b or not c for a, b, c in zip(line, below, after, strict=True))
    )


def _are_sums(row: Sequence[str]) -> bool:
    """Whether these numbers are sums insured and not premiums: round, and each larger, or again."""
    numbers = [re.sub(r"\D", "", cell) for cell in row if _BARE_NUMBER.match(cell)]
    return len(numbers) > 1 and all(len(n) >= 6 and n.endswith("0000") for n in numbers)


def _in_one_line(lines: list[list[str]], merged: list[Merged], first: int) -> list[str]:
    """The names of each column, from the top: "Silver 3 Lakh"."""
    if len(lines) == 1:
        return lines[0]
    whole = [list(line) for line in lines]
    for number, line in enumerate(whole[:-1]):
        across = [one for one in merged if one.top == first + number and one.right > one.left]
        for one in across:
            for column in range(one.left, one.right + 1):
                line[column] = line[column] or line[one.left]
        if across:
            continue
        for column in range(1, len(line)):  # nothing merged: a name is over what is empty after it
            if not line[column] and lines[number + 1][column] and column > 1:
                line[column] = line[column - 1]
    return [
        " ".join(dict.fromkeys(filter(None, (line[column] for line in whole))))
        for column in range(len(whole[0]))
    ]


def _fill(rows: list[list[str]], merged: list[Merged], last_name: int, begins: int) -> None:
    """A merged cell's text into each of its cells, under the names."""
    for one in merged:
        if one.top <= last_name or not (text := rows[one.top][one.left]):
            continue
        is_of_a_row = any(m.left == begins and m.top < one.top <= m.bottom for m in merged)
        if one.top == one.bottom and _says(rows[one.top]) == 1 and not is_of_a_row:
            continue  # "ICU CHARGES", a heading over rows, or a note: how wide it is says nothing
        for row in rows[one.top : one.bottom + 1]:
            if not any(row):
                continue
            for column in range(one.left, min(one.right + 1, len(row))):
                row[column] = row[column] or text


def _says(row: Sequence[object]) -> int:
    return sum(map(bool, row))


def _text(row: Sequence[str]) -> str:
    return " · ".join(filter(None, row))
