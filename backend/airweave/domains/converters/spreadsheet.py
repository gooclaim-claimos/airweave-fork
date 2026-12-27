"""Gooclaim (T560): Excel and CSV files as the tables a reader sees in them.

🔴 Upstream wrote the formula ("=D4*1.15") where the sheet shows a rate, 0.125 where it shows 12.5%,
lost the first zero of a PIN code, and read the sheets that the sender had hidden (2026-12-27).

- What a cell shows is written: a formula's result, a percentage, a currency, a date with its month
  in letters (01/04 is April here and January elsewhere). No digit is rounded away.
- Hidden sheets and hidden columns are left out: who sends a file does not see that they are in it.
  Hidden rows are read: a filter hides them, and a list saved so is still the whole list.
- A file in which no formula has a result was written by a program that does not work them out: its
  cells say so. One empty result among others is what `=IF(x="","",x)` shows: nothing.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from airweave.core.logging import logger
from airweave.domains.converters._base import BaseTextConverter
from airweave.domains.converters.grid import Merged, to_markdown
from airweave.domains.converters.number_format import written
from airweave.domains.converters.readable import unpacks_to_too_much
from airweave.domains.converters.symbols import in_signs, is_picture_font
from airweave.domains.sync_pipeline.async_helpers import run_in_thread_pool
from airweave.domains.sync_pipeline.exceptions import EntityProcessingError

#: The cells of one file that are written, at most, the empty ones between them too.
CELLS = 3_000_000
#: What a cell says when the file does not hold its formula's result.
NOT_WORKED_OUT = "(formula not calculated)"
_OWN_NAME = re.compile(r"(?:sheet|worksheet|tabelle|feuil)\s*\d*$", re.IGNORECASE)


@dataclass
class Sheet:
    """What is seen of a sheet."""

    name: str
    rows: list[list[str]]
    merged: list[Merged] = field(default_factory=list)


class SpreadsheetConverter(BaseTextConverter):
    """Converts ``.xlsx``, ``.xls`` and ``.csv`` to Markdown."""

    def __init__(self, read: Callable[[str], list[Sheet]]) -> None:
        """``read`` gives the sheets of a file of this kind."""
        self._read = read

    async def convert_batch(self, file_paths: list[str]) -> dict[str, str | None]:
        """Read each file; one that cannot be read does not take the others with it."""
        return {path: await self._one(path) for path in file_paths}

    async def _one(self, path: str) -> str | None:
        try:
            return await run_in_thread_pool(self.to_markdown, path) or None
        except EntityProcessingError as error:
            logger.warning(f"[Spreadsheet] a file is left out: {error}")
        except Exception as error:  # the kind only: an error's words can hold a cell
            logger.error(f"[Spreadsheet] a file could not be read: {type(error).__name__}")
        return None

    def to_markdown(self, path: str) -> str:
        """The file's sheets, each under its name when it was given one."""
        parts = []
        for sheet in self._read(path):
            if text := to_markdown(sheet.rows, sheet.merged):
                named = sheet.name.strip() and not _OWN_NAME.match(sheet.name.strip())
                parts.append(f"## {sheet.name.strip()}\n\n{text}" if named else text)
        return "\n\n".join(parts)


def shown(value: Any, number_format: str = "") -> str:
    """What a sheet shows of a value: 0.125 with the format "0.0%" is 12.5%."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        at = "" if value.time() == time.min else f" {value:%H:%M}"
        return f"{value.day} {value:%b %Y}{at}"
    if isinstance(value, date):
        return f"{value.day} {value:%b %Y}"
    if isinstance(value, time):
        return f"{value:%H:%M}"
    if isinstance(value, timedelta):
        minutes = round(value.total_seconds() / 60)
        return f"{minutes // 60}:{minutes % 60:02d}"
    if isinstance(value, (int, float)):
        return written(value, number_format)
    return str(value)


def read_xlsx(path: str) -> list[Sheet]:
    """The sheets of an ``.xlsx``."""
    from openpyxl import load_workbook  # noqa: PLC0415

    try:
        with zipfile.ZipFile(path) as file:
            if unpacks_to_too_much(file):
                raise EntityProcessingError("it unpacks to too much")
            has_formulas, is_worked_out = _formulas(file)
        results = load_workbook(path, data_only=True)
        formulas = load_workbook(path) if has_formulas else results
    except EntityProcessingError:
        raise
    except Exception as error:
        raise EntityProcessingError(f"no workbook ({type(error).__name__})") from error
    # What stands in each sheet, formulas with it; the blank of a merged cell is not there.
    asked = {
        sheet.title: {place: cell for place, cell in sheet._cells.items() if cell.value is not None}
        for sheet in formulas.worksheets
    }
    unknown = NOT_WORKED_OUT
    if is_worked_out or any(
        results[title].cell(*place).value is not None
        for title, cells in asked.items()
        for place, cell in cells.items()
        if cell.data_type == "f"
    ):
        unknown = ""
    sheets, room = [], CELLS
    for sheet in results.worksheets:
        if sheet.sheet_state != "visible":
            continue
        said = ((place, _shown_xlsx(sheet.cell(*place), unknown)) for place in asked[sheet.title])
        merged = [(m.min_row, m.max_row, m.min_col, m.max_col) for m in sheet.merged_cells.ranges]
        cells = {place: text for place, text in said if text}
        one = _seen(sheet.title, cells, merged, _hidden_columns(sheet))
        room -= sum(map(len, one.rows))
        if room < 0:
            raise EntityProcessingError(f"more than {CELLS} cells")
        sheets.append(one)
    return sheets


def _shown_xlsx(cell: Any, unknown: str) -> str:
    if cell.value is None:
        return unknown
    if isinstance(cell.value, str) and is_picture_font(cell.font.name):
        return in_signs(cell.value, cell.font.name)
    return shown(cell.value, cell.number_format or "")


def _formulas(file: zipfile.ZipFile) -> tuple[bool, bool]:
    """Whether there are formulas, and whether a program has written their results as text."""
    has, worked_out = False, False
    for name in file.namelist():
        if name.startswith("xl/worksheets/") and name.endswith(".xml"):
            sheet = file.read(name)
            has, worked_out = has or b"<f" in sheet, worked_out or b't="str"' in sheet
    return has, worked_out


def _seen(
    name: str,
    cells: dict[tuple[int, int], str],
    merged: list[tuple[int, int, int, int]],
    hidden: set[int],
) -> Sheet:
    """A sheet without its hidden columns, its empty ones, and all but one of its blank rows.

    A stray cell in the last column of 16,384 made a grid of gigabytes of a file of 50 KB (review).
    """
    for top, _, left, right in merged:  # the text of a merged cell is in its first column
        if left in hidden and (top, left) in cells:
            if first := next((c for c in range(left, right + 1) if c not in hidden), None):
                cells[top, first] = cells[top, left]
    cells = {place: text for place, text in cells.items() if place[1] not in hidden}
    rows = _places({row for row, _ in cells})
    columns = {column: n for n, column in enumerate(sorted({column for _, column in cells}))}
    height = max(rows.values(), default=-1) + 1
    if height * len(columns) > CELLS:
        raise EntityProcessingError(f"more than {CELLS} cells")
    grid = [[""] * len(columns) for _ in range(height)]
    for (row, column), text in cells.items():
        grid[rows[row]][columns[column]] = text
    kept = []
    for top, bottom, left, right in merged:
        across = [n for column, n in columns.items() if left <= column <= right]
        if top in rows and across:
            down = max(n for row, n in rows.items() if top <= row <= bottom)
            kept.append(Merged(rows[top], down, across[0], across[-1]))
    return Sheet(name, grid, kept)


def _places(filled: set[int]) -> dict[int, int]:
    """Where each filled row goes. Of blank rows between two, one is kept: it parts two tables."""
    places: dict[int, int] = {}
    at, before = 0, None
    for row in sorted(filled):
        at += 1 if before is not None and row > before + 1 else 0
        places[row] = at
        at, before = at + 1, row
    return places


def read_xls(path: str) -> list[Sheet]:
    """The sheets of an ``.xls``, Excel's form until 2007. A formula has its result in it."""
    import xlrd  # noqa: PLC0415

    try:
        book = xlrd.open_workbook(path, formatting_info=True, logfile=io.StringIO())
    except Exception as error:
        raise EntityProcessingError(f"no workbook ({type(error).__name__})") from error
    sheets, room = [], CELLS
    for sheet in book.sheets():
        if sheet.visibility:
            continue
        cells = {
            (row, column): text
            for row in range(sheet.nrows)
            for column in range(sheet.row_len(row))
            if (text := _shown_xls(book, sheet.cell(row, column)))
        }
        # xlrd says the row and the column AFTER the last.
        merged = [(t, below - 1, left, after - 1) for t, below, left, after in sheet.merged_cells]
        hidden = {column for column, info in sheet.colinfo_map.items() if info.hidden}
        one = _seen(sheet.name, cells, merged, hidden)
        room -= sum(map(len, one.rows))
        if room < 0:
            raise EntityProcessingError(f"more than {CELLS} cells")
        sheets.append(one)
    return sheets


def _shown_xls(book: Any, cell: Any) -> str:
    import xlrd  # noqa: PLC0415

    value = cell.value
    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return ""
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(value, "#ERROR")
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        value = bool(value)
    elif cell.ctype == xlrd.XL_CELL_DATE:
        try:
            value = xlrd.xldate_as_datetime(value, book.datemode)
            value = value.time() if value.year < 1901 else value
        except (ValueError, OverflowError, xlrd.XLDateError):
            pass
    look = book.xf_list[cell.xf_index]
    font = book.font_list[look.font_index].name if look.font_index < len(book.font_list) else ""
    if isinstance(value, str) and is_picture_font(font):
        return in_signs(value, font)
    form = book.format_map.get(look.format_key)
    return shown(value, form.format_str if form else "")


def read_csv(path: str) -> list[Sheet]:
    """The one table of a ``.csv``, whichever program and country wrote it."""
    with open(path, "rb") as file:
        text = decoded(file.read())
    separator = ""
    if found := re.match(r"sep=(.)\r?\n", text, re.IGNORECASE):  # Excel's own first line
        separator, text = found[1], text[found.end() :]
    separator = separator or _separator(text)
    csv.field_size_limit(10_000_000)
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=separator))
    if sum(map(len, rows)) > CELLS:
        raise EntityProcessingError(f"more than {CELLS} cells")
    return [Sheet("", rows)]


def decoded(raw: bytes) -> str:
    """The text of a file that does not say how it is written."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("utf-8-sig", errors="replace")
        broken = text.count("\ufffd")
        # One damaged letter in a list in Hindi, or a file in another writing.
        if sum(letter > "\x7f" for letter in text) < 10 * broken:
            text = raw.decode("cp1252", errors="replace")  # Excel on Windows
    if text.count("\0") > len(text) // 100:
        raise EntityProcessingError("it is no text")
    return text


def _separator(text: str) -> str:
    """The sign that parts the most lines into the same number of cells, two at least."""
    lines = io.StringIO(text[:200_000], newline="")

    def agree(sign: str) -> tuple[int, int]:
        lines.seek(0)
        widths = [len(row) for row in _first(csv.reader(lines, delimiter=sign), 100) if any(row)]
        usual = max(set(widths), key=lambda width: (widths.count(width), width), default=1)
        return (widths.count(usual) if usual > 1 else 0, usual)

    return max(",;\t|", key=agree)


def _first(rows: Iterator[list[str]], count: int) -> Iterator[list[str]]:
    for _, row in zip(range(count), rows, strict=False):
        yield row


def _hidden_columns(sheet: Any) -> set[int]:
    return {
        column
        for one in sheet.column_dimensions.values()
        if one.hidden and one.min
        for column in range(one.min, min(one.max, 16_384) + 1)
    }
