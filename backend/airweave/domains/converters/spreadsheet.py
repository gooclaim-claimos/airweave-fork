"""Gooclaim (T560): Excel and CSV files as the tables a reader sees in them.

🔴 Upstream wrote the formula ("=D4*1.15") where the sheet shows a rate, 0.125 where it shows 12.5%,
lost the first zero of a PIN code, and read the sheets that the sender had hidden (2026-12-27).

- What a cell shows is written: a formula's result, a percentage, a currency, a date with its month
  in letters (01/04 is April here and January elsewhere). No digit is rounded away.
- Hidden sheets and hidden columns are left out: who sends a file does not see that they are in it.
  Hidden rows are read: a filter hides them, and a list saved so is still the whole list.
- A formula that no program has worked out has no result in the file; its cell says so.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from airweave.core.logging import logger
from airweave.domains.converters._base import BaseTextConverter
from airweave.domains.converters.grid import Merged, to_markdown
from airweave.domains.sync_pipeline.async_helpers import run_in_thread_pool
from airweave.domains.sync_pipeline.exceptions import EntityProcessingError

#: A workbook is a zip: 50 MB may hold gigabytes. Unpacked, no more than this is opened.
UNPACKED = 300 * 1024 * 1024
#: The cells of one file that are written, at most.
CELLS = 2_000_000
#: What a cell says when the file does not hold its formula's result.
NOT_WORKED_OUT = "(formula not calculated)"
_OWN_NAME = re.compile(r"(?:sheet|worksheet|tabelle|feuil)\s*\d*$", re.IGNORECASE)
_CURRENCY = re.compile(r"\[\$([^\]-]+)[^\]]*\]|\"?(₹|Rs\.?|INR|\$|€|£|AED|USD)\"?", re.IGNORECASE)
_DECIMALS = re.compile(r"[0#?]\.([0#?]+)")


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
        return str(value)
    if isinstance(value, (int, float)):
        return _number(value, number_format.split(";")[0])
    return str(value)


def _number(value: float, number_format: str) -> str:
    if re.fullmatch(r"0{2,}", number_format) and value == int(value) >= 0:  # a PIN code: 041001
        return f"{int(value):0{len(number_format)}d}"
    # As Excel does, fifteen digits: 0.1 + 0.2 is 0.3.
    exact = Decimal(f"{value:.15g}") * (100 if "%" in number_format else 1)
    text = f"{exact.normalize():f}"
    if found := _DECIMALS.search(number_format):
        wanted = found[1].count("0")
        whole, _, rest = text.partition(".")
        text = f"{whole}.{rest.ljust(wanted, '0')}" if wanted else text
    if "%" in number_format:
        return f"{text}%"
    unit = _CURRENCY.search(number_format)
    return f"{(unit[1] or unit[2]).strip()} {text}" if unit else text


def read_xlsx(path: str) -> list[Sheet]:
    """The sheets of an ``.xlsx``."""
    from openpyxl import load_workbook  # noqa: PLC0415

    _refuse_what_unpacks_to_too_much(path)
    try:
        results = load_workbook(path, data_only=True)
        formulas = load_workbook(path) if _has_formulas(path) else results
    except Exception as error:
        raise EntityProcessingError(f"no workbook ({type(error).__name__})") from error
    sheets, room = [], CELLS
    for sheet in results.worksheets:
        if sheet.sheet_state != "visible":
            continue
        asked = formulas[sheet.title]
        hidden = _hidden_columns(sheet)
        # `max_row` counts rows that are only coloured, a million of them: these are the filled.
        cells = {
            place: cell
            for place, cell in asked._cells.items()
            if cell.value is not None and place[1] not in hidden
        }
        room -= len(cells)
        if room < 0:
            raise EntityProcessingError(f"more than {CELLS} cells")
        width = max((column for _, column in cells), default=0)
        places = _places({row for row, _ in cells})
        rows = [[""] * width for _ in range(max(places.values(), default=-1) + 1)]
        for (row, column), cell in cells.items():
            result = sheet.cell(row, column)
            text = shown(result.value, result.number_format or "")
            if result.value is None and cell.data_type == "f":
                text = NOT_WORKED_OUT
            rows[places[row]][column - 1] = text
        down = [(one.min_row, one.max_row, one.min_col - 1) for one in sheet.merged_cells.ranges]
        sheets.append(Sheet(sheet.title, rows, _merged(down, places)))
    return sheets


def _places(filled: set[int]) -> dict[int, int]:
    """Where each filled row goes. Of blank rows between two, one is kept: it parts two tables."""
    places: dict[int, int] = {}
    at, before = 0, None
    for row in sorted(filled):
        at += 1 if before is not None and row > before + 1 else 0
        places[row] = at
        at, before = at + 1, row
    return places


def _merged(ranges: list[tuple[int, int, int]], places: dict[int, int]) -> list[Merged]:
    """Cells merged down, by where their rows went: (first row, last row, column)."""
    return [
        Merged(places[top], max(p for row, p in places.items() if top <= row <= bottom), column)
        for top, bottom, column in ranges
        if bottom > top and top in places
    ]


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
        hidden = {column for column, info in sheet.colinfo_map.items() if info.hidden}
        cells = {
            (row, column): text
            for row in range(sheet.nrows)
            for column in range(sheet.row_len(row))
            if column not in hidden and (text := _shown_xls(book, sheet.cell(row, column)))
        }
        room -= len(cells)
        if room < 0:
            raise EntityProcessingError(f"more than {CELLS} cells")
        places = _places({row for row, _ in cells})
        rows = [[""] * sheet.ncols for _ in range(max(places.values(), default=-1) + 1)]
        for (row, column), text in cells.items():
            rows[places[row]][column] = text
        # xlrd says the row and the column AFTER the last.
        down = [(top, below - 1, left) for top, below, left, _ in sheet.merged_cells]
        sheets.append(Sheet(sheet.name, rows, _merged(down, places)))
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
    form = book.format_map.get(book.xf_list[cell.xf_index].format_key)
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
        text = raw.decode("cp1252", errors="replace")  # Excel on Windows: "₹" is not in it, "–" is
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


def _has_formulas(path: str) -> bool:
    with zipfile.ZipFile(path) as file:
        return any(
            b"<f" in file.read(name)
            for name in file.namelist()
            if name.startswith("xl/worksheets/") and name.endswith(".xml")
        )


def _refuse_what_unpacks_to_too_much(path: str) -> None:
    try:
        with zipfile.ZipFile(path) as file:
            unpacked = sum(one.file_size for one in file.infolist())
    except zipfile.BadZipFile as error:
        raise EntityProcessingError("no .xlsx file, or one with a password") from error
    if unpacked > UNPACKED:
        raise EntityProcessingError("it unpacks to too much")
