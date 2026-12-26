"""Gooclaim (T560): a table is cut between its rows, and every piece says what its columns are.

The semantic chunker sees a table as text and cuts it at a size: a hospital's tariff left "OXYGEN
PER HOUR | 500 | 600 | 600 | 700" in a piece that no longer said which room is which, and the AI
had to guess (a whole answer for 6 of 17 questions about tables; `scripts/eval_library.py`).

What the field does, and so do we (Docling's `repeat_table_header`, Unstructured's
`repeat_table_headers`, Microsoft's advice for tables over pages):

- a table that fits stays whole;
- a longer one is cut between rows; its title, its column names and the group a row stands under
  are on every piece;
- a table that goes on over a page without its names gets those of the page before.

🔴 A wrong name is worse than none: the AI would answer with confidence. Names, title and group are
taken from another page only when nothing but page numbers and running heads stands between, and the
document shows that the table goes on: it repeats the names, or its serial numbers go on (26, 27).
Else the table keeps what the document gives it.

Known by its FORM, a Markdown table, in every kind of document: no list of documents and no setting.
Chonkie's `TableChunker` is not used: it takes the first line for the names. In ours that is often a
title ("In-Patient Tariff") or half of them (a rate list's "Rates" over "Non-NABH | NABH").
Not seen: a table written as HTML (Azure's Layout model gives one; it is switched off), or without
its outer bars. Such a table goes to the semantic chunker, as all did.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

from airweave.platform.chunkers.pages import Running, lines_of, may_be_page_number
from airweave.platform.chunkers.paid import disagree

#: The longest piece of a table, in characters, with all it repeats. A call shows its AI 2,500 of a
#: piece (gooclaim-engine, `voice_knowledge.py`); the semantic chunker's pieces are about as long.
PIECE = 2_000
#: Text beside a table up to this long is the table's own: the title over it, the note under it.
BESIDE = 400
#: A title is repeated on every piece; a paragraph is not.
TITLE = 160
#: Part of a row too long for a piece is never shorter than this.
PART = 200
#: Column names over more lines than this are no names.
NAME_ROWS = 3

_CELLS = re.compile(r"(?<!\\)\|")
_DASHES = re.compile(r":?-+:?")
_NUMBER = re.compile(r"\W*(?:rs|inr)?\W*\d", re.IGNORECASE)
_YEAR = re.compile(r"\W*(?:19|20)\d\d(?:\s*-\s*\d\d(?:\d\d)?)?\W*$")
#: The name of a column of serial numbers: "Sl No", "Sr. No", "S.No.", "#".
_SERIAL = re.compile(r"\W*(?:s(?:[lri]|erial)?\W*)?(?:no|number|#)\W*$|#", re.IGNORECASE)
_STAND_IN = re.compile(r"(?:col(?:umn)?|unnamed)\W*\d*$", re.IGNORECASE)
_NOTHING = frozenset({"", "nil", "na", "none"})  # without their dots and dashes
_NOT_A_TITLE = frozenset({"# Content"})  # what the text builder writes over every document


@dataclass(frozen=True)
class Line:
    """One line of the document and where it stands in it."""

    text: str
    start: int
    end: int

    @property
    def is_row(self) -> bool:
        """Between two bars."""
        text = self.text.strip()
        return len(text) > 1 and text[0] == text[-1] == "|"

    @property
    def cells(self) -> list[str]:
        """What stands in each column."""
        return [cell.strip() for cell in _CELLS.split(self.text.strip())[1:-1]]

    @property
    def is_rule(self) -> bool:
        """The line of dashes under the names."""
        return self.is_row and all(_DASHES.fullmatch(cell) for cell in self.cells)

    @property
    def form(self) -> list[tuple[bool, bool]]:
        """For each column: a number? words? "3 lakh" over "4500" is a name, not one more row."""
        return [
            (
                bool(_NUMBER.match(cell)) and not _YEAR.match(cell),
                any(char.isalpha() for char in cell),
            )
            for cell in self.cells
        ]

    @property
    def has_number(self) -> bool:
        """Whether a column holds a number. "Rate 2025" and a bare year are names."""
        return any(number for number, _ in self.form)

    @property
    def serial(self) -> int | None:
        """The number of the row, when its first cell is one."""
        first = self.cells[0].rstrip(".") if self.cells else ""
        return int(first) if first.isdecimal() and len(first) < 7 else None

    @property
    def is_alone(self) -> bool:
        """One cell filled, of several: a heading, or something with nothing said of it."""
        return len(self.cells) > 1 and sum(map(bool, self.cells)) == 1

    @property
    def is_group(self) -> bool:
        """A row that names those under it: alone, and written as a heading.

        "ICU CHARGES", "**Others**", "Visits:". "Ambulance" alone may be a service with no price:
        it is put over nothing, and it ends the group before it.
        """
        if not self.is_alone or len(self.text) > TITLE or not any(self.cells[:2]):
            return False
        cell = next(filter(None, self.cells))
        written = cell.isupper() or cell.startswith("**") or cell.endswith(":")
        return written and "".join(filter(str.isalnum, cell)).casefold() not in _NOTHING

    @property
    def is_data(self) -> bool:
        """Whether a column holds a bare number, which no name is: 450, not "3 lakh" or 2025."""
        return any(number and not words for number, words in self.form)


@dataclass(frozen=True)
class Table:
    """The names of the columns as the document writes them, and the rows."""

    names: tuple[Line, ...]
    rows: tuple[Line, ...]
    start: int
    end: int
    #: The names are those of the table before it, which this one goes on with.
    goes_on: bool = False

    @property
    def is_named(self) -> bool:
        """Whether the first line names columns, and is no row, nor a group alone in its line.

        🔴 A page began with "|  | Procedures on the breast |", and that stood over the dialysis
        and the fractures of three pages (2026-12-26): one cell names the rows under it at most.
        """
        return not self.names[0].is_data and not self.has_a_lone_cell

    @property
    def has_a_lone_cell(self) -> bool:
        """Whether one cell is all that stands where the names should."""
        return self.names[0].is_alone and all(line.is_rule for line in self.names[1:])

    @property
    def columns(self) -> int:
        """How many columns it has."""
        return len(self.names[0].cells)

    @property
    def says_names(self) -> list[str]:
        """Every name; none when a parser put a stand-in ("Col1") or nothing where they were."""
        names = [cell for line in self.names if not line.is_rule for cell in line.cells]
        return names if any(cell and not _STAND_IN.match(cell) for cell in names) else []


@dataclass(frozen=True)
class Piece:
    """What is kept of ``text[start:end]``. ``is_table``: cut here; the rest is another's to cut."""

    text: str
    start: int
    end: int
    is_table: bool


@dataclass
class _Open:
    """A piece being filled."""

    head: str
    rows: list[Line] = field(default_factory=list)

    def length(self, more: Sequence[Line] = ()) -> int:
        return len(self.head) + sum(len(row.text) + 1 for row in (*self.rows, *more))


def cut(text: str) -> list[Piece]:
    """The document in order: its tables cut as tables, and the text between them left whole."""
    pieces: list[Piece] = []
    at = 0
    before: Table | None = None
    title, group = "", None
    titles: set[str] = set()  # each line of those before
    found = list(_tables(text))
    running = Running(text)
    for number, table in enumerate(found):
        head = text[max(text.rfind("\f", 0, table.start) + 1, at) : table.start]
        if (
            before is not None
            and _goes_on(before, table, text, running, title)
            and not _is_of_another(head, title, titles)
        ):
            if table.has_a_lone_cell and table.names[0].is_group:
                title = ""  # "OPD" after "## ICU charges": the columns go on, not what they are of
            table = _named(table, before)
        else:
            title, group = "", None
        # What stands on an earlier page is not this table's: its page would be told wrongly.
        page = text.rfind("\f", at, table.start) + 1
        lead_at = max(page, at)
        if at < lead_at:
            pieces.append(Piece(text[at:lead_at], at, lead_at, is_table=False))
        lead = text[lead_at : table.start]
        # A page's head is a title where nothing better is known: it may be one, on many pages.
        title = _title(lead, lead_at, running) or title or _title(lead, lead_at)
        titles |= _said(title)
        following = found[number + 1].start if number + 1 < len(found) else None
        end = _note_end(text, table.end, following)
        above = lead.strip().replace("\r", "")
        written = _pieces(table, above, title, text[table.end : end].strip(), group)
        if above and above not in written[0].text:
            pieces.append(Piece(lead, lead_at, table.start, is_table=False))
        pieces += written
        group = _group_at_the_end(table.rows, group)
        at, before = end, table
    pieces.append(Piece(text[at:], at, len(text), is_table=False))
    return [piece for piece in pieces if piece.is_table or not _is_empty(piece.text)]


def _group_at_the_end(rows: Sequence[Line], group: Line | None) -> Line | None:
    """The group a row after these would stand under."""
    last = next((row for row in reversed(rows) if row.is_alone), None)
    return group if last is None else last if last.is_group else None


def _is_empty(text: str) -> bool:
    """Blank, or the number of a page and nothing else."""
    said = [line for line in text.splitlines() if line.strip()]
    return not said or (len(said) == 1 and may_be_page_number(said[0]))


def _lines(text: str) -> Iterator[Line]:
    at = 0
    for raw in text.split("\n"):
        yield Line(raw.rstrip("\r"), at, at + len(raw))
        at += len(raw) + 1


def _tables(text: str) -> Iterator[Table]:
    """Every Markdown table: a row, a rule under it of as many columns, and the rows that follow."""
    lines = list(_lines(text))
    at, fenced = 0, False
    while at < len(lines):
        if lines[at].text.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        if fenced or not _starts(lines, at):
            at += 1
            continue
        end = at + 2
        while end < len(lines) and lines[end].is_row and not (_starts(lines, end, sure=True)):
            end += 1
        names = 2 + _more_names(lines[at], lines[at + 2 : end])
        yield Table(
            tuple(lines[at : at + names]),
            tuple(lines[at + names : end]),
            lines[at].start,
            lines[end - 1].end,
        )
        at = end


def _starts(lines: Sequence[Line], at: int, *, sure: bool = False) -> bool:
    """Whether a table starts here. ``sure``: inside another, where "| - | - |" may be a row."""
    if at + 1 >= len(lines) or not lines[at].is_row:
        return False
    first, second = lines[at], lines[at + 1]
    if not second.is_rule or first.is_rule or len(first.cells) != len(second.cells):
        return False
    return not sure or all("---" in cell for cell in second.cells)


def _more_names(first: Line, rows: Sequence[Line]) -> int:
    """How many rows under the rule still name columns the first line left without a name.

    Two forms are known: a title in the first line and the names in the next, and names in two
    lines ("Rates" over "Non-NABH | NABH"), where the second leaves its first cell empty. The corner
    of a table may be empty: it needs no name.
    """
    named = [bool(cell) for cell in first.cells]
    is_title = sum(named) == 1 and len(named) > 2
    taken = 0
    while not all(named[1:]) and taken < min(NAME_ROWS, len(rows) - 1):
        row = rows[taken]
        cells = [*row.cells, *([""] * len(named))][: len(named)]
        fills = any(cell and not name for cell, name in zip(cells[1:], named[1:], strict=True))
        if row.has_number or row.is_group or not fills or not (is_title or not cells[0]):
            break
        named = [name or bool(cell) for cell, name in zip(cells, named, strict=True)]
        taken += 1
    return taken


def _is_of_another(lead: str, title: str, titles: set[str]) -> bool:
    """Whether a table's title stands here, and it is not that of the table before.

    🔴 "GENERAL WARD" and "PRIVATE WARD" on each page: the second's title was given to the first of
    the next page, which had its own (review).
    """
    return bool(_said(lead) & (titles - _said(title)))


def _said(text: str) -> set[str]:
    """Its lines, without their marks: "## WARD" on one page is "WARD" on the next."""
    return {Running.key(said) for _, said in lines_of(text)}


def _goes_on(before: Table, table: Table, text: str, running: Running, title: str) -> bool:
    """Whether this is the table before it: its names over the page, or its next serial number.

    🔴 A first line that only looked like the rows before it was "Age | 25 | 35", the names of a
    premium chart (review, 2026-12-26). Without one of the two proofs nothing is carried.
    """
    if before.names[0].is_data:  # it had no names itself
        return False
    between = text[before.end : table.start]
    pages = between.count("\f")
    if pages > 1 or table.columns != before.columns:
        return False
    # 🔴 "PRIVATE WARD" over this page and "GENERAL WARD" over the one before is news.
    if not running.says_nothing(between, before.end):
        return False
    # One numbering may run through what is covered and what is not.
    over = [title, *before.says_names, *(row.text for row in before.rows if row.is_alone)]
    lone = "".join(table.names[0].cells) if table.has_a_lone_cell else ""
    if not lone[:1].islower() and any(disagree(lone, said) for said in over):
        return False
    # On one page a parser parts a table too: there its next serial number is the only proof.
    if pages and before.says_names and table.says_names == before.says_names:
        return True
    said = (row for row in reversed(before.rows) if any(row.cells) and not row.is_alone)
    last = next((row.serial for row in said), None)
    if not before.rows and pages and _SERIAL.match(before.names[0].cells[0]):
        last = 0  # names at the foot of a page and no row under them: row 1 comes overleaf
    if last is None:
        return False
    # The end of a row that the page cut ("|  |  | is payable |"), or a group: row 196 is under it.
    # 🔴 Not where names stand under the group: they are this table's own.
    is_under = table.has_a_lone_cell and table.rows
    return (table.rows[0] if is_under else table.names[0]).serial == last + 1


def _named(table: Table, before: Table) -> Table:
    """With the names of the page before; a first line that is a row goes back to the rows."""
    if table.says_names == before.says_names:
        return table
    rows = tuple(line for line in table.names if not line.is_rule) + table.rows
    return Table(before.names, rows, table.start, table.end, goes_on=True)


def _note_end(text: str, start: int, following: int | None) -> int:
    """Where the note under a table ends: a short text, to the end of its page or of the document.

    With another table under it on the same page, the text is that one's title.
    """
    end = len(text) if following is None else following
    page = text.find("\f", start, end)
    if page < 0 and following is not None:
        return start
    end = end if page < 0 else page
    if (heading := text.find("\n#", start, end)) >= 0:  # it is over what comes, not under this
        end = heading
    return end if 0 < len(text[start:end].strip()) <= BESIDE else start


def _title(lead: str, start: int, running: Running | None = None) -> str:
    """The last block over the table, when it is short enough to be its title.

    With ``running``, without what the page before had there too.
    """
    block: list[str] = []
    for line in reversed(list(_lines(lead))):
        said = line.text.strip()
        if said and not (
            running.says_nothing(line.text, start + line.start)
            if running
            else may_be_page_number(said)
        ):
            block.append(said)
        elif block:
            break
    title = "\n".join(reversed(block))
    return "" if len(title) > TITLE or title in _NOT_A_TITLE else title


def _groups(rows: Sequence[Line]) -> list[list[Line]]:
    groups: list[list[Line]] = [[]]
    for row in rows:
        if row.is_alone and groups[-1]:
            groups.append([])
        groups[-1].append(row)
    return groups


def _short(row: Line, room: int) -> list[Line]:
    """A row longer than a piece in parts, between words where it can be."""
    parts, text, room = [], row.text, max(room, PART)
    while len(text) > room:
        at = text.rfind(" ", 1, room)
        at = at if at > 0 else room
        parts.append(text[:at])
        text = text[at:]
    return [Line(part, row.start, row.end) for part in (*parts, text)]


def _pieces(table: Table, lead: str, title: str, note: str, group: Line | None) -> list[Piece]:
    """The table in pieces; ``lead`` stands over the first one if it is short enough."""
    names = "\n".join(line.text for line in table.names) + "\n"
    over = f"{title}\n\n{names}" if title else names
    rows = table.rows
    if len(over) > PIECE // 2 or not table.is_named:
        # Names longer than the rows they name are not repeated, nor a row that stands for names.
        over = f"{title}\n\n" if title else ""
        rows = table.rows if table.goes_on else (*table.names, *table.rows)
    room = PIECE - (len(note) + 2 if note else 0)

    def opened(under: Line | None) -> _Open:
        return _Open(over + (f"{under.text}\n" if under else ""))

    done = [_under(lead, title, opened(group), room - len(rows[0].text if rows else "") - 1)]
    for rows_of_one in _groups(rows):
        under = None if rows_of_one and rows_of_one[0].is_alone else group
        fits = opened(under).length(rows_of_one) <= room
        if done[-1].length(rows_of_one) > room and done[-1].rows and fits:
            # A group that fits a piece is not cut: its first rows often name the rest.
            done.append(opened(under))
        for row in rows_of_one:
            if row.is_alone:
                group = row if row.is_group else None
            for part in _short(row, room - opened(group).length() - 1):
                if done[-1].rows and done[-1].length([part]) > room:
                    done.append(opened(None if row.is_alone else group))
                done[-1].rows.append(part)
    written = [_written(piece, table) for piece in done]
    if note:
        last = written[-1]
        written[-1] = Piece(f"{last.text}\n\n{note}", last.start, last.end, is_table=True)
    return written


def _under(lead: str, title: str, first: _Open, room: int) -> _Open:
    """The first piece with the short text over the table, which takes the title's place."""
    above = lead if title in lead else f"{lead}\n\n{title}"
    if not lead or len(lead) > BESIDE or first.length() + len(above) + 2 > room:
        return first
    names = first.head.removeprefix(f"{title}\n\n") if title else first.head
    return _Open(f"{above}\n\n{names}")


def _written(piece: _Open, table: Table) -> Piece:
    return Piece(
        piece.head + "\n".join(row.text for row in piece.rows),
        piece.rows[0].start if piece.rows else table.start,
        piece.rows[-1].end if piece.rows else table.end,
        is_table=True,
    )
