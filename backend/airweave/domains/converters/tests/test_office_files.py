"""Gooclaim (T560): Word, Excel and CSV are read as their reader sees them."""

import datetime as dt
import io
import re
import struct
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from openpyxl import Workbook
from openpyxl.styles import Font

from airweave.domains.converters.grid import Merged, to_markdown
from airweave.domains.converters.readable import PASSWORD, why_not
from airweave.domains.converters.registry import ConverterRegistry
from airweave.domains.converters.spreadsheet import NOT_WORKED_OUT, decoded, read_csv, shown
from airweave.domains.converters.symbols import in_signs
from airweave.domains.converters.text_extractors import doc
from airweave.domains.converters.text_extractors.doc import extract_doc_text
from airweave.domains.sync_pipeline.exceptions import EntityProcessingError
from airweave.domains.sync_pipeline.file_types import SUPPORTED_FILE_EXTENSIONS
from airweave.platform.chunkers import tables
from airweave.platform.sources.gooclaim_upload import SUPPORTED_EXTENSIONS

FILES = Path(__file__).parent / "files"


async def _read(path: Path) -> str:
    converter = ConverterRegistry().for_extension(path.suffix)
    assert converter is not None
    return (await converter.convert_batch([str(path)]))[str(path)] or ""


# ── what may be uploaded ─────────────────────────────────────────────


def test_every_kind_that_is_taken_is_read() -> None:
    """🔴 ".csv" was taken for a month and left out by the sync without a word."""
    registry = ConverterRegistry()
    for extension in SUPPORTED_EXTENSIONS:
        assert extension in SUPPORTED_FILE_EXTENSIONS and registry.for_extension(extension)


def test_the_screen_takes_what_the_api_takes() -> None:
    screen = Path(__file__).parents[5] / (
        "frontend/src/components/creation-views/NativeUploadView.tsx"
    )
    if not screen.is_file():
        pytest.skip("the image holds the backend alone")
    said = screen.read_text().split("const SUPPORTED_EXTS = [")[1].split("]")[0]
    assert {one.strip(" '\n") for one in said.split(",")} - {""} == set(SUPPORTED_EXTENSIONS)


def _zip(*names: str) -> bytes:
    """The same bytes at any time: they are in the tests' names, and a name with the clock in it is
    another one in each worker of a run."""
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as file:
        for name in names:
            file.writestr(zipfile.ZipInfo(name), "x")
    return body.getvalue()


OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


@pytest.mark.parametrize(
    ("body", "extension", "said"),
    [
        (_zip("word/document.xml"), ".docx", None),
        (_zip("xl/workbook.xml"), ".xlsx", None),
        (_zip("xl/workbook.xml"), ".docx", "no .docx file"),
        (b"PK\x03\x04 cut off", ".xlsx", "damaged"),
        (OLE + "EncryptedPackage".encode("utf-16-le"), ".xlsx", PASSWORD),
        (OLE + b"Workbook", ".xlsx", "older file with a new name"),
        (b"<html><table>", ".xls", "no real .xls file"),
        (b"{\\rtf1 Hello}", ".doc", "no real .doc file"),
        (OLE + b"\0" * 40, ".doc", "damaged"),
        (OLE + b"\0" * 40, ".xls", "damaged"),
        (b"\x09\x08\x10\0", ".xls", None),
        ((FILES / "made-by-textutil.doc").read_bytes(), ".doc", None),
        (b"a,b\n1,2", ".csv", None),
        ("a,b\n1,2".encode("utf-16"), ".csv", None),
        (_zip("x") + b"\0\0", ".csv", "no CSV file"),
        (b"%PDF-1.7", ".pdf", None),
    ],
)
def test_who_uploads_a_file_is_told_why_it_cannot_be_read(
    body: bytes, extension: str, said: str | None
) -> None:
    reason = why_not(body, extension)
    assert reason is None if said is None else said in (reason or "")


# ── the grid ─────────────────────────────────────────────────────────


def test_a_title_a_note_two_tables_and_a_cell_merged_down() -> None:
    rows = [
        ["Tariff 2025", "", ""],
        ["S.No", "Department", "Rate"],
        ["1", "Cardiology", "300"],
        ["2", "", "1500"],
        ["3", "ICU", "a|b\nc"],
        ["* Taxes extra", "", ""],
        ["", "", ""],
        ["City", "PIN", ""],
        ["Pune", "411001", ""],
    ]
    assert to_markdown(rows, [Merged(2, 3, 1, 1)]) == (
        "Tariff 2025\n\n| S.No | Department | Rate |\n| --- | --- | --- |\n| 1 | Cardiology | 300 |\n"
        "| 2 | Cardiology | 1500 |\n| 3 | ICU | a\\|b c |\n\n* Taxes extra\n\n"
        "| City | PIN |\n| --- | --- |\n| Pune | 411001 |"
    )
    assert to_markdown([["only"], ["lines"]]) == "only\n\nlines"
    assert to_markdown([]) == to_markdown([["", ""]]) == ""


def _last_piece(rows: list[list[str]], merged: tuple[Merged, ...] = ()) -> list[str]:
    """What an AI reads of the end of a long table: the splitter repeats title and names."""
    return tables.cut(to_markdown(rows, merged))[-1].text.split("\n")


def _priced(first: int, last: int, columns: int) -> list[list[str]]:
    return [[f"Row {n}", *(str(n * k) for k in range(2, columns + 1))] for n in range(first, last)]


PLANS = ["Age", "Silver", "", "Gold", ""]
SUMS = ["", "3 Lakh", "5 Lakh", "3 Lakh", "5 Lakh"]
OVER = (Merged(0, 1, 0, 0), Merged(0, 0, 1, 2), Merged(0, 0, 3, 4))


@pytest.mark.parametrize(
    ("names", "merged", "written"),
    [
        ([PLANS, SUMS], OVER, "| Age | Silver 3 Lakh | Silver 5 Lakh | Gold 3 Lakh | Gold 5 Lakh |"),
        ([PLANS, ["Age", *SUMS[1:]]], (), "| Age | Silver 3 Lakh | Silver 5 Lakh | Gold 3 Lakh | Gold 5 Lakh |"),
        (
            [["Age", "Sum insured", "", "", ""], ["", "300000", "500000", "700000", "1000000"]],
            (Merged(0, 1, 0, 0), Merged(0, 0, 1, 4)),
            "| Age | Sum insured 300000 | Sum insured 500000 | Sum insured 700000 | Sum insured 1000000 |",
        ),
        (
            [["", "2024", "", "2025", ""], ["Item", "Rate", "", "Rate", ""], ["", "Min", "Max", "Min", "Max"]],
            (Merged(0, 0, 1, 2), Merged(0, 0, 3, 4), Merged(1, 1, 1, 2), Merged(1, 1, 3, 4)),
            "| Item | 2024 Rate Min | 2024 Rate Max | 2025 Rate Min | 2025 Rate Max |",
        ),
    ],
)
def test_names_in_lines_are_one_line_on_every_piece(
    names: list[list[str]], merged: tuple[Merged, ...], written: str
) -> None:
    """🔴 "90 | 900 | 1800" with nothing that says whose sum insured it is for (review)."""
    assert _last_piece([*names, *_priced(1, 150, 5)], merged)[0] == written


def test_a_title_line_of_two_cells_does_not_hide_the_names() -> None:
    rows = [["City Care Hospital", "", "", "Tariff 2025"], ["S.No", "Service", "General", "ICU"]]
    rows += [[str(n), f"Service {n}", str(n), str(2 * n)] for n in range(1, 120)]
    said = _last_piece(rows)
    assert said[0] == "City Care Hospital · Tariff 2025"
    assert "| S.No | Service | General | ICU |" in said


def test_a_second_table_in_one_block_has_its_own_title_and_names() -> None:
    """🔴 The premiums of Zone 2 stood under "Zone 1", a corporate rate under "ICU" (review)."""
    ages = ["Age", "3 Lakh", "5 Lakh", "10 Lakh"]
    rows = [["Zone 1 (Delhi)", "", "", ""], ages, *_priced(1, 70, 4)]
    rows += [["Zone 2 (rest of India)", "", "", ""], ages, *_priced(1, 130, 4)]
    assert _last_piece(rows)[:3:2] == ["Zone 2 (rest of India)", "| Age | 3 Lakh | 5 Lakh | 10 Lakh |"]
    rows = [["Service", "General", "Private", "ICU"], *_priced(1, 60, 4), ["OPD", "", "", ""]]
    rows += [["Service", "CGHS rate", "Cash rate", "Corporate rate"], *_priced(60, 150, 4)]
    assert _last_piece(rows)[:3:2] == ["OPD", "| Service | CGHS rate | Cash rate | Corporate rate |"]


def test_a_row_of_text_under_a_heading_is_no_line_of_names() -> None:
    rows = [["Service", "General", "ICU"], ["Bed", "500", "900"], ["ICU CHARGES", "", ""]]
    rows += [["Oxygen", "As per actual", "As per actual"], ["Drip", "20", "30"]]
    assert to_markdown(rows).count("---") == 3


def test_after_a_blank_row_the_names_go_on_only_on_proof() -> None:
    """🔴 "Dental | Covered | Not covered" became the names of eighty benefits (review)."""
    rows = [["Benefit", "Silver", "Gold"], ["Room", "Covered", "Not covered"], ["", "", ""]]
    rows += [["Dental", "Covered", "Not covered"]]
    rows += [[f"Benefit {n}", "Covered", "Not covered"] for n in range(90)]
    assert _last_piece(rows)[0] == "| Benefit | Silver | Gold |"
    rows = [["Hospital", "City", "Zone"], ["A", "Surat", "West"], ["", "", ""]]
    rows += [["Clinic 0", "Delhi", "NCR"], *([f"Clinic {n}", "Pune", "West"] for n in range(120))]
    assert _last_piece(rows)[0] == "|  |  |  |"  # what is in them was not there before


def test_a_heading_from_the_second_column_stands_once() -> None:
    rows = [["S.No", "Service", "General", "ICU"], ["", "GENERAL WARD", "", ""]]
    rows += [[str(n), f"Service {n}", str(n), str(2 * n)] for n in range(1, 60)]
    rows += [["", "ICU CHARGES", "", ""]]
    rows += [[str(n), f"Service {n}", str(n), str(2 * n)] for n in range(60, 130)]
    last = _last_piece(rows, (Merged(61, 61, 1, 3),))
    assert last[2] == "|  | ICU CHARGES |  |  |" and "GENERAL WARD" not in "".join(last)


def test_what_is_merged_across_is_said_of_each_plan() -> None:
    """🔴 "Not covered" over two plans was said of the first alone (review)."""
    rows = [["Cover", "Plans", "", ""], ["", "Silver", "Gold", "Platinum"], ["GENERAL", "", "", ""]]
    rows += [["Ambulance", "Rs 2,000 each time", "", ""], ["Dental", "", "Not covered", ""]]
    merged = [Merged(0, 1, 0, 0), Merged(0, 0, 1, 3), Merged(2, 2, 0, 3)]
    text = to_markdown(rows, [*merged, Merged(3, 3, 1, 3), Merged(4, 4, 2, 3)])
    assert text.split("\n") == [
        "| Cover | Plans Silver | Plans Gold | Plans Platinum |", "| --- | --- | --- | --- |",
        "| GENERAL |  |  |  |",
        "| Ambulance | Rs 2,000 each time | Rs 2,000 each time | Rs 2,000 each time |",
        "| Dental |  | Not covered | Not covered |",
    ]  # fmt: skip


def test_what_is_said_of_a_table_is_not_its_names() -> None:
    rows = [["Hospital: City Care", "", "From: 1 Apr 2025", ""], ["No", "Service", "General", "ICU"]]
    rows += [["1", "Bed", "2000", "8000"]]
    assert to_markdown(rows).startswith(
        "Hospital: City Care · From: 1 Apr 2025\n\n| No | Service | General | ICU |"
    )
    of_plans = [["Age", "Plan 2025", ""], ["", "Silver", "Gold"], ["18", "100", "200"]]
    assert to_markdown(of_plans).startswith("| Age | Plan 2025 Silver | Plan 2025 Gold |")


def test_what_comes_after_a_blank_row_has_not_the_names_above() -> None:
    """🔴 A premium stood under "ICU" (review). Its empty columns stay: 70 is the third's."""
    rows = [["Item", "General", "Private", "ICU"], ["Bed", "1", "2", "3"], ["", "", "", ""]]
    rows += [["Oxygen", "50", "", "70"], ["", "", "", ""], ["Sum insured", "300000", "500000", ""]]
    rows += [["Age 61-65", "21000", "26000", ""], ["", "", "", ""], ["City", "PIN", "", ""]]
    rows += [["Pune", "411001", "", ""]]
    assert to_markdown(rows).split("\n\n") == [
        "| Item | General | Private | ICU |\n| --- | --- | --- | --- |\n| Bed | 1 | 2 | 3 |",
        "| Oxygen | 50 |  | 70 |\n| --- | --- | --- | --- |",
        "| Sum insured | 300000 | 500000 |  |\n| --- | --- | --- | --- |\n"
        "| Age 61-65 | 21000 | 26000 |  |",
        "| City | PIN |\n| --- | --- |\n| Pune | 411001 |",
    ]


def test_a_list_that_a_blank_row_parts_goes_on_by_its_numbers() -> None:
    """The splitter's own proof gives it the names."""
    rows = [["No", "Hospital", "City"], *([str(n), f"H{n}", "Pune"] for n in range(1, 4)), [""] * 3]
    rows += [[str(n), f"H{n}", "Delhi"] for n in range(4, 7)]
    assert all("| No | Hospital | City |" in piece.text for piece in tables.cut(to_markdown(rows)))


def test_merged_cells_just_under_the_names_are_filled() -> None:
    rows = [["Benefit", "Plans", "", "", "Remark"], ["Dental", "Not covered", "", "", "b"]]
    rows += [["Eye", "Up to 5000", "", "", "c"], ["ICU CHARGES", "", "", "", ""], ["", "1", "2", "3", ""]]
    merged = [Merged(0, 0, 1, 3), Merged(1, 1, 1, 3), Merged(2, 2, 1, 3), Merged(3, 3, 0, 2)]
    assert to_markdown(rows, merged).split("\n")[2:] == [
        "| Dental | Not covered | Not covered | Not covered | b |",
        "| Eye | Up to 5000 | Up to 5000 | Up to 5000 | c |",
        "| ICU CHARGES |  |  |  |  |",  # a heading, that the splitter repeats
        "|  | 1 | 2 | 3 |  |",
    ]
    down = [["Dept", "Service", "Rate"], ["Cardio", "ECG", "300"], ["", "Echo", "1500"]]
    assert "| Cardio | Echo | 1500 |" in to_markdown(down, [Merged(1, 2, 0, 0)])


# ── Excel and CSV ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "form", "said"),
    [
        (0.125, "0.0%", "12.5%"),
        (0.05, "0%", "5%"),
        (41001, "000000", "041001"),
        (12.0, "General", "12"),
        (0.1 + 0.2, "", "0.3"),
        (1200.5, "0.00", "1200.50"),
        (1200.55, "0", "1200.55"),  # what the sheet rounds away is still true
        (10300, '"₹" #,##0', "₹ 10300"),
        (500, "[$Rs.-4009] #,##0.00", "Rs. 500.00"),
        # 🔴 text in a format was dropped, or taken for a sign (review)
        (10, '0"%"', "10%"),
        (10, "0\\%", "10%"),
        (5, '#,##0" Lakh"', "5 Lakh"),
        (24, '0" hrs"', "24 hrs"),
        (2, '0" persons"', "2 persons"),
        (30, 'General" days"', "30 days"),
        (12, '"HOSP"000', "HOSP012"),
        (1, '"Yes";;"No"', "Yes"),
        (0, '"Yes";;"No"', "No"),
        (1500, '#,##0"/-"', "1500/-"),
        (12500000, "[>=10000000]##\\,##\\,##\\,##0;[>=100000]##\\,##\\,##0;##,##0", "12500000"),
        (1500000, "[>=10000000]##\\,##\\,##\\,##0;[>=100000]##\\,##\\,##0;##,##0", "1500000"),
        (-1234.5, '_(₹* #,##0.00_);_(₹* (#,##0.00);_(₹* "-"??_);_(@_)', "-₹ 1234.50"),
        (0, '_(₹* #,##0.00_);_(₹* (#,##0.00);_(₹* "-"??_);_(@_)', "₹ 0"),
        (5, "0;[Red]0", "5"),
        (1200000, '0.0,,"M"', "1.2M"),
        (411001, "000 000", "411 001"),
        (0.5, "# ?/?", "0.5"),
        (12500, "# ??/??", "12500"),
        (41001, "@", "41001"),
        (45000, "dd-mmm-yy", "45000"),
        (1234567, "# ##0", "1234567"),
        (-500, '#,##0.00" Dr";(#,##0.00)" Dr"', "-500.00 Dr"),
        (1234.5678, "0.00E+00", "1234.5678"),
        (dt.timedelta(hours=26, minutes=5), "[h]:mm", "26:05"),
        (1234567890123, "General", "1234567890123"),
        (1e21, "", "1000000000000000000000"),
        (-5, "0;[Red]0", "-5"),
        (dt.datetime(2025, 4, 1), "dd-mm-yy", "1 Apr 2025"),
        (dt.datetime(2025, 4, 1, 9, 30), "", "1 Apr 2025 09:30"),
        (dt.time(9, 5), "", "09:05"),
        (True, "", "TRUE"),
        ("  as it is ", "", "  as it is "),
        (None, "", ""),
    ],
)
def test_a_cell_says_what_the_sheet_shows(value: object, form: str, said: str) -> None:
    assert shown(value, form) == said


async def test_a_workbook_is_read_as_its_reader_sees_it(tmp_path: Path) -> None:
    book = Workbook()
    sheet = book.active
    sheet.title = "Tariff"
    for row in (["Rates from 1 April"], ["No", "Dept", "Rate", "Cost", "NABH"]):
        sheet.append(row)
    for number, dept in enumerate(("Cardiology", None, "ICU"), 1):
        sheet.append([number, dept, 100 * number, 60, f"=C{number + 2}*1.15"])
    sheet.merge_cells("A1:E1")
    sheet.merge_cells("B3:B4")
    sheet.column_dimensions["D"].hidden = True
    sheet.row_dimensions[4].hidden = True  # a filter was on
    sheet["A200000"].number_format = "0.00"  # coloured, and empty
    hidden = book.create_sheet("Margin")
    hidden.append(["Margin", "40%"])
    hidden.sheet_state = "hidden"
    book.create_sheet("Sheet3").append(["Loose", "row"])
    path = tmp_path / "t.xlsx"
    book.save(path)
    assert await _read(path) == (
        "## Tariff\n\nRates from 1 April\n\n| No | Dept | Rate | NABH |\n| --- | --- | --- | --- |\n"
        f"| 1 | Cardiology | 100 | {NOT_WORKED_OUT} |\n| 2 | Cardiology | 200 | {NOT_WORKED_OUT} |\n"
        f"| 3 | ICU | 300 | {NOT_WORKED_OUT} |\n\n| Loose | row |\n| --- | --- |"
    )


async def test_a_formula_gives_its_result_and_not_itself(tmp_path: Path) -> None:
    """🔴 "=D4*1.15" stood where the sheet shows 345. Excel keeps the result beside the formula."""
    book = Workbook()
    book.active.append(["Item", "Rate"])
    book.active.append(["ECG", "=300*1.15"])
    path = tmp_path / "f.xlsx"
    book.save(path)
    with zipfile.ZipFile(path) as file:
        parts = {name: file.read(name) for name in file.namelist()}
    name = "xl/worksheets/sheet1.xml"
    assert b"<v></v>" in parts[name] or b"<v />" in parts[name] or b"<v/>" in parts[name]
    for empty in (b"<v></v>", b"<v />", b"<v/>"):
        parts[name] = parts[name].replace(empty, b"<v>345</v>")
    with zipfile.ZipFile(path, "w") as file:
        for one, body in parts.items():
            file.writestr(one, body)
    assert "| ECG | 345 |" in await _read(path)


async def test_an_empty_result_is_empty_when_others_are_worked_out(tmp_path: Path) -> None:
    """`=IF(D2="","",D2)` shows nothing: it was "(formula not calculated)" all over (review)."""
    book = Workbook()
    for row in (["Item", "Rate"], ["ECG", "=300*1.15"], ["TMT", '=IF(D3="","",D3)']):
        book.active.append(row)
    path = tmp_path / "f.xlsx"
    book.save(path)
    with zipfile.ZipFile(path) as file:
        parts = {name: file.read(name) for name in file.namelist()}
    name = "xl/worksheets/sheet1.xml"
    parts[name] = re.sub(rb"(300\*1\.15</f>)<v ?/?>(?:</v>)?", rb"\1<v>345</v>", parts[name])
    with zipfile.ZipFile(path, "w") as file:
        for one, body in parts.items():
            file.writestr(one, body)
    assert (await _read(path)).endswith("| ECG | 345 |\n| TMT |  |")


async def test_a_tick_is_a_tick(tmp_path: Path) -> None:
    """🔴 In Wingdings "ü" is a tick: covered and not covered read the same (review)."""
    book = Workbook()
    for row in (["Cover", "Gold", "Silver"], ["Dental", "ü", "û"]):
        book.active.append(row)
    for cell in ("B2", "C2"):
        book.active[cell].font = Font(name="Wingdings")
    path = tmp_path / "t.xlsx"
    book.save(path)
    assert "| Dental | ✓ | ✗ |" in await _read(path)
    document = Document()
    table = document.add_table(2, 3)
    for n, text in enumerate(("Cover for the family, as chosen", "Gold", "Silver")):
        table.cell(0, n).text = text
    table.cell(1, 0).text = "Dental treatment after an accident"
    table.cell(1, 1).paragraphs[0].add_run("ü").font.name = "Wingdings"
    table.cell(1, 2).paragraphs[0]._p.append(
        parse_xml(f'<w:r {nsdecls("w")}><w:sym w:font="Wingdings" w:char="F0FB"/></w:r>')
    )
    assert "| Dental treatment after an accident | ✓ | ✗ |" in await _read(_save(document, tmp_path))


def test_the_digits_of_the_font_symbol() -> None:
    assert in_signs("\xb3 18, 5%", "Symbol") == "≥ 18, 5%"
    assert in_signs("x", "Wingdings") == "[symbol]"


async def test_one_stray_cell_does_not_fill_the_memory(tmp_path: Path) -> None:
    book = Workbook()
    for number in range(2_000):
        book.active.append([number, "x"])
    book.active["XFD9000"] = "stray"
    path = tmp_path / "s.xlsx"
    book.save(path)
    assert len(await _read(path)) < 60_000


async def test_the_text_of_a_merged_cell_that_begins_in_a_hidden_column(tmp_path: Path) -> None:
    book = Workbook()
    for row in ([None, "Item", "Rate"], ["General ward rates"], [None, "Bed", 5]):
        book.active.append(row)
    book.active.merge_cells("A2:C2")
    book.active.column_dimensions["A"].hidden = True
    path = tmp_path / "h.xlsx"
    book.save(path)
    assert await _read(path) == "| Item | Rate |\n| --- | --- |\n| General ward rates |  |\n| Bed | 5 |"


async def test_a_workbook_that_unpacks_to_too_much_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "b.xlsx"
    Workbook().save(path)
    monkeypatch.setattr("airweave.domains.converters.readable.UNPACKED", 100)
    assert await _read(path) == ""


def _xls() -> bytes:
    """An .xls written by hand ([MS-XLS]), without its container, which xlrd does not ask for."""

    def record(kind: int, *body: bytes) -> bytes:
        said = b"".join(body)
        return struct.pack("<HH", kind, len(said)) + said

    def text(row: int, column: int, said: str) -> bytes:
        letters = said.encode("utf-16-le")
        return record(0x204, struct.pack("<HHHHB", row, column, 0, len(said), 1), letters)

    def number(row: int, column: int, value: float, form: int = 0) -> bytes:
        return record(0x203, struct.pack("<HHHd", row, column, form, value))

    def begin(kind: int) -> bytes:
        return record(0x809, struct.pack("<HHHHII", 0x600, kind, 0x0DBB, 0x07CC, 0, 6))

    forms = b"".join(
        record(0x41E, struct.pack("<HHB", 200 + n, len(form), 0), form.encode())
        for n, form in enumerate(("000000", "dd-mm-yy"))
    )
    cells = b"".join(
        record(0xE0, struct.pack("<HHH", 0, form, 0), bytes(14)) for form in (0, 10, 200, 201)
    )
    font = record(0x31, struct.pack("<HHHHHBBBBB", 200, 0, 0x7FFF, 400, 0, 0, 0, 0, 0, 1), b"\0A")
    seen = b"".join(
        [
            begin(0x10),
            record(0x7D, struct.pack("<HHHHHH", 3, 3, 2560, 0, 1, 0)),  # column D is hidden
            text(0, 0, "Dept"), text(0, 1, "Off"), text(0, 2, "PIN"), text(0, 3, "Cost"), text(0, 4, "From"),
            text(1, 0, "कार्डियो"), number(1, 1, 0.125, 1), number(1, 2, 41001, 2), number(1, 3, 9),
            number(1, 4, 45748, 3),
            number(2, 1, 0.05, 1), number(2, 2, 411001, 2),
            record(0xE5, struct.pack("<HHHHH", 1, 1, 2, 0, 0)),  # A2:A3 merged
            record(0x0A),
        ]
    )  # fmt: skip
    unseen = begin(0x10) + text(0, 0, "Margin") + text(0, 1, "40") + record(0x0A)
    head = begin(0x05) + record(0x42, struct.pack("<H", 1200)) + font + forms + cells

    def sheet(at: int, state: int, name: bytes) -> bytes:
        return record(0x85, struct.pack("<IBBBB", at, state, 0, len(name), 0), name)

    at = len(head) + len(sheet(0, 0, b"Tariff")) + len(sheet(0, 1, b"Margin")) + 4
    book = head + sheet(at, 0, b"Tariff") + sheet(at + len(seen), 1, b"Margin") + record(0x0A)
    return book + seen + unseen


async def test_an_old_workbook_is_read_the_same_way(tmp_path: Path) -> None:
    path = tmp_path / "t.xls"
    path.write_bytes(_xls())
    assert await _read(path) == (
        "## Tariff\n\n| Dept | Off | PIN | From |\n| --- | --- | --- | --- |\n"
        "| कार्डियो | 12.50% | 041001 | 1 Apr 2025 |\n| कार्डियो | 5.00% | 411001 |  |"
    )


@pytest.mark.parametrize("written", ["utf-8", "utf-8-sig", "utf-16"])
@pytest.mark.parametrize("sign", [",", ";", "\t", "|"])
async def test_a_csv_of_any_program(written: str, sign: str, tmp_path: Path) -> None:
    rows = [["S.No", "Hospital", "Rate"], ["1", "City, Pune; east", "₹ 1,200"], ["2", "अपोलो", ""]]
    lines = "\r\n".join(sign.join(f'"{cell}"' for cell in row) for row in rows)
    path = tmp_path / "h.csv"
    path.write_bytes(lines.encode(written))
    assert await _read(path) == (
        "| S.No | Hospital | Rate |\n| --- | --- | --- |\n"
        "| 1 | City, Pune; east | ₹ 1,200 |\n| 2 | अपोलो |  |"
    )


async def test_a_csv_with_a_title_and_a_cell_of_two_lines(tmp_path: Path) -> None:
    path = tmp_path / "h.csv"
    path.write_text('sep=;\nNetwork;;\nNo;Hospital;City\n1;"City\nHospital";Pune\n')
    assert await _read(path) == (
        "Network\n\n| No | Hospital | City |\n| --- | --- | --- |\n| 1 | City Hospital | Pune |"
    )


def test_one_damaged_letter_does_not_change_the_others() -> None:
    raw = ("नाम,शहर\n" * 20).encode()
    assert decoded(raw + b"\xff").startswith("नाम,शहर\nनाम")


def test_the_letters_of_excel_on_windows() -> None:
    assert decoded("Café – 5".encode("cp1252")) == "Café – 5"
    with pytest.raises(EntityProcessingError):
        decoded(b"\0\1\2\0" * 50)


def test_a_csv_of_one_column_is_lines(tmp_path: Path) -> None:
    path = tmp_path / "h.csv"
    path.write_text("War is not paid.\nNor is, say, diving.\n")
    assert [row[0] for sheet in read_csv(str(path)) for row in sheet.rows][0] == "War is not paid."


# ── Word ─────────────────────────────────────────────────────────────


def _save(document, tmp_path: Path) -> Path:  # noqa: ANN001
    path = tmp_path / "d.docx"
    document.save(path)
    return path


async def test_a_table_stands_where_it_stood(tmp_path: Path) -> None:
    """🔴 The table of BENEFITS was written under EXCLUSIONS."""
    document = Document()
    document.sections[0].header.paragraphs[0].text = "Good Insurance Limited"
    document.sections[0].footer.paragraphs[0].text = "Page 1 of 9"
    document.add_heading("Benefits", 1)
    table = document.add_table(3, 3)
    for r, row in enumerate(
        (["Room", "Limit", "Note"], ["General", "2,000", "a day"], ["ICU", "", ""])
    ):
        for c, text in enumerate(row):
            table.cell(r, c).text = text
    table.cell(1, 2).merge(table.cell(2, 2))
    document.add_heading("Exclusions", 1)
    document.add_paragraph("War is not paid.").runs[0].bold = True
    document.add_paragraph("Nor is diving, or any other sport that is done for a price.")
    assert await _read(_save(document, tmp_path)) == (
        "Good Insurance Limited\n\n# Benefits\n\n| Room | Limit | Note |\n| --- | --- | --- |\n"
        "| General | 2,000 | a day |\n| ICU |  | a day |\n\n# Exclusions\n\n**War is not paid.**\n\n"
        "Nor is diving, or any other sport that is done for a price."
    )


def _numbered(document, levels: list[tuple[str, str]]) -> int:  # noqa: ANN001
    """A list as a policy has it: each level's kind and how it is written."""
    rules = document.part.numbering_part.element
    said = "".join(
        f'<w:lvl w:ilvl="{n}"><w:start w:val="1"/><w:numFmt w:val="{form}"/><w:lvlText w:val="{text}"/></w:lvl>'
        for n, (form, text) in enumerate(levels)
    )
    kind = parse_xml(f'<w:abstractNum {nsdecls("w")} w:abstractNumId="77">{said}</w:abstractNum>')
    rules.insert(0, kind)
    rules.append(
        parse_xml(f'<w:num {nsdecls("w")} w:numId="77"><w:abstractNumId w:val="77"/></w:num>')
    )
    return 77


def _point(document, text: str, level: int, number: int = 77, style: str | None = None):  # noqa: ANN001, ANN202
    paragraph = document.add_paragraph(text, style=style)
    paragraph._p.get_or_add_pPr().append(
        parse_xml(
            f'<w:numPr {nsdecls("w")}><w:ilvl w:val="{level}"/><w:numId w:val="{number}"/></w:numPr>'
        )
    )
    return paragraph


async def test_a_clause_has_the_number_that_word_shows(tmp_path: Path) -> None:
    """The file holds "count on"; a clause is cited as 4.1 (b)."""
    document = Document()
    _numbered(
        document,
        [("decimal", "%1."), ("decimal", "%1.%2"), ("lowerLetter", "(%3)"), ("lowerRoman", "%4.")],
    )
    _point(document, "Definitions", 0, style="Heading 1")
    _point(document, "Exclusions", 0, style="Heading 1")
    _point(document, "War", 1)
    for text in ("on land", "at sea"):
        _point(document, text, 2)
    document.add_paragraph("A text between them.")
    _point(document, "Diving", 1)
    _point(document, "for a price", 2)
    _point(document, "at any depth", 3)
    _point(document, "no number here", 0, number=0)
    assert (await _read(_save(document, tmp_path))).split("\n\n") == [
        "# 1. Definitions", "# 2. Exclusions", "2.1 War", "(a) on land", "(b) at sea",
        "A text between them.", "2.2 Diving", "(a) for a price", "i. at any depth", "no number here",
    ]  # fmt: skip


def _level(document, level: int, more: str) -> None:  # noqa: ANN001
    rule = document.part.numbering_part.element.find(qn("w:abstractNum"))
    rule.findall(qn("w:lvl"))[level].append(parse_xml(f"<w:{more} {nsdecls('w')}/>"))


async def test_a_clause_has_the_number_that_was_set(tmp_path: Path) -> None:
    """🔴 Invented numbers: "1." for a list set to begin at 7, "II.1" for 2.1 (review)."""
    document = Document()
    _numbered(document, [("upperRoman", "%1."), ("decimal", "%1.%2")])
    _level(document, 1, "isLgl")
    _level(document, 1, 'lvlRestart w:val="0"')
    document.part.numbering_part.element.append(
        parse_xml(
            f'<w:num {nsdecls("w")} w:numId="78"><w:abstractNumId w:val="77"/><w:lvlOverride w:ilvl="0">'
            '<w:startOverride w:val="7"/></w:lvlOverride></w:num>'
        )
    )
    for text, level in (("Cover", 0), ("Bed", 1), ("Terms", 0), ("Notice", 1)):
        _point(document, text, level)
    gone = _point(document, "", 1)
    gone._p.get_or_add_pPr().append(parse_xml(f'<w:rPr {nsdecls("w")}><w:del w:id="1"/></w:rPr>'))
    frame = document.add_table(1, 1).cell(0, 0)
    inner = _point(document, "In a frame", 1)._p
    frame._tc.append(inner)
    _point(document, "After it", 1)
    _point(document, "Set to seven, and it is a text of its own", 0, number=78)
    said = (await _read(_save(document, tmp_path))).split("\n\n")
    assert said == [
        "I. Cover", "1.1 Bed", "II. Terms", "2.2 Notice", "2.3 In a frame", "2.4 After it",
        "VII. Set to seven, and it is a text of its own",
    ]  # fmt: skip


async def test_only_the_level_that_is_named_starts_again(tmp_path: Path) -> None:
    document = Document()
    _numbered(document, [("decimal", "%1."), ("decimal", "%1.%2")])
    document.part.numbering_part.element.append(
        parse_xml(
            f'<w:num {nsdecls("w")} w:numId="79"><w:abstractNumId w:val="77"/><w:lvlOverride w:ilvl="1">'
            '<w:startOverride w:val="5"/></w:lvlOverride></w:num>'
        )
    )
    for text, level, number in (("One", 0, 77), ("Two", 0, 77), ("a", 1, 77), ("b", 1, 79), ("c", 1, 79)):
        _point(document, f"{text} is a clause of its own", level, number=number)
    said = (await _read(_save(document, tmp_path))).split("\n\n")
    assert [one.split()[0] for one in said] == ["1.", "2.", "2.1", "2.5", "2.6"]


async def test_frames_in_frames_end(tmp_path: Path) -> None:
    """🔴 Each was read twice: thirty of them, one in the other, would not have ended (review)."""
    document = Document()
    cell = document.add_table(1, 1).cell(0, 0)
    for _ in range(40):
        cell = cell.add_table(1, 1).cell(0, 0)
    cell.text = "The innermost of forty frames says this one thing."
    assert await _read(_save(document, tmp_path)) == "The innermost of forty frames says this one thing."


async def test_a_heading_of_another_program_has_no_level(tmp_path: Path) -> None:
    document = Document()
    level = document.styles["Heading 2"].element.find(f"{qn('w:pPr')}/{qn('w:outlineLvl')}")
    level.getparent().remove(level)
    document.add_heading("Exclusions", 2)
    document.add_paragraph("War is not paid, and nor is any nuclear risk whatever.")
    hidden = document.add_paragraph("Not seen by anyone").runs[0]
    hidden.font.hidden = True
    assert (await _read(_save(document, tmp_path))).split("\n\n") == [
        "## Exclusions",
        "War is not paid, and nor is any nuclear risk whatever.",
    ]


async def test_an_old_word_table_with_merged_cells() -> None:
    """As the program that wrote it says; what is merged by edges is below."""
    text = await extract_doc_text(str(FILES / "merged-by-textutil.doc"))
    assert (text or "").split("\n\n") == [
        "Tariff of the hospital for the year 2025, by the kind of room",
        "| Item | General | Private | ICU |\n| --- | --- | --- | --- |\n"
        # textutil gives the row four equal cells and says that the last is one with the third
        "| Bed | 500 for both | 3000 | 3000 |\n| Nursing | 100 | 200 | 300 |\n"
        "| Nursing | 110 |  | 310 |",
        "**12.** Treatment for alcoholism is not paid.",
        "Paid up to 3 lakh 5 lakh.",
    ]


def test_the_cells_of_an_old_word_table_stand_by_their_edges() -> None:
    """🔴 The ICU's rate stood under Private: a wide cell was counted as one (review)."""
    whole, wide = (0, 2000, 4000, 6000, 8000), (10, 2000, 6015, 8000)
    begins, goes_on = 3 << 5, 1 << 5
    rows = [
        (["Item", "General", "Private", "ICU"], doc._Cells(whole, (0, 0, 0, 0))),
        (["Bed", "500 for both", "3000"], doc._Cells(wide, (0, 0, 0))),
        (["Nursing", "100", "", "300"], doc._Cells(whole, (begins, 0, 0, 0))),
        (["", "110", "", "310"], doc._Cells(whole, (goes_on, 0, 0, 0))),
    ]
    assert doc._table(rows).split("\n")[2:] == [
        "| Bed | 500 for both | 500 for both | 3000 |",
        "| Nursing | 100 |  | 300 |",
        "| Nursing | 110 |  | 310 |",
    ]


def test_an_old_word_table_that_a_hand_drew() -> None:
    """Edges moved a little, and a second table directly after the first (review)."""
    zeros = (0, 0, 0)
    rows = [
        (["Item", "General", "ICU"], doc._Cells((0, 2000, 4000, 6000), zeros)),
        (["Bed", "1", "2"], doc._Cells((100, 2100, 4100, 6100), zeros)),
        (["Drip", "3", "4"], doc._Cells((0, 2000, 4300, 6000), zeros)),
        (["Plan", "Premium"], doc._Cells((0, 3000, 6000), (0, 0))),
    ]
    assert doc._table(rows).split("\n\n") == [
        "| Item | General | ICU |\n| --- | --- | --- |\n| Bed | 1 | 2 |\n| Drip | 3 | 4 |",
        "| Plan | Premium |\n| --- | --- |",
    ]


def test_hidden_and_deleted_letters_of_an_old_word_file_are_not_read() -> None:
    text = "Up to 3 lakh 5 lakh.\r"
    looks = [(0, (True, False)), (6, (False, False)), (13, (True, True))]
    read, bold = doc._looked_at(text, range(len(text)), looks)
    assert doc._plain(read) == "Up to 5 lakh." and bold == bytes(13) + b"\1" * 8
    rule = struct.pack("<HB", doc._DELETED, 1) + struct.pack("<HB", doc._BOLD, 1)
    assert doc._letters(b"\0" + bytes([len(rule)]) + rule + bytes(9), 1, 20) == (False, True)


async def test_what_python_docx_leaves_out_is_read(tmp_path: Path) -> None:
    document = Document()
    first = document.add_paragraph("Paid up to ")
    first._p.append(parse_xml(f"<w:ins {nsdecls('w')}><w:r><w:t>5 lakh</w:t></w:r></w:ins>"))
    first._p.append(
        parse_xml(f"<w:del {nsdecls('w')}><w:r><w:delText>3 lakh</w:delText></w:r></w:del>")
    )
    control = parse_xml(
        f"<w:sdt {nsdecls('w')}><w:sdtContent><w:p><w:r><w:t>In a control.</w:t></w:r></w:p></w:sdtContent></w:sdt>"
    )
    document.element.body.insert(1, control)
    box = OxmlElement("w:r")
    box.append(
        parse_xml(
            f"<w:pict {nsdecls('w')}><w:txbxContent><w:p><w:r><w:t>In a box.</w:t></w:r></w:p></w:txbxContent></w:pict>"
        )
    )
    document.add_paragraph("Beside it.")._p.append(box)
    frame = document.add_table(1, 1)
    frame.cell(0, 0).text = "A frame around a text that is long enough."
    text = await _read(_save(document, tmp_path))
    assert text.split("\n\n") == [
        "Paid up to 5 lakh", "In a control.", "Beside it.", "In a box.",
        "A frame around a text that is long enough.",
    ]  # fmt: skip


async def test_a_table_in_a_table_is_not_lost(tmp_path: Path) -> None:
    document = Document()
    outer = document.add_table(2, 2)
    outer.cell(0, 0).text, outer.cell(0, 1).text = "Plan", "Limits of the plan that is chosen here"
    outer.cell(1, 0).text = "Gold"
    inner = outer.cell(1, 1).add_table(1, 2)
    inner.cell(0, 0).text, inner.cell(0, 1).text = "Room", "5,000"
    text = await _read(_save(document, tmp_path))
    assert "Gold" in text and "Room" in text and "5,000" in text
    assert qn("w:tbl")  # both are tables of the same kind


async def test_an_old_word_file_is_read_as_word_reads_it() -> None:
    """🔴 A real one gave nothing: the reader looked for the text where it is not."""
    text = await extract_doc_text(str(FILES / "made-by-textutil.doc"))
    assert (text or "").split("\n\n") == [
        "**Good Health Insurance Limited**", "**Benefits**",
        "Room rent is paid as in this table – up to ₹5,000:",
        "| Room | Limit | Note |\n| --- | --- | --- |\n| General |  | per day |\n| Single | 5,000 |  |",
        "**Exclusions**", "War and nuclear risks are not paid.", "प्रतीक्षा अवधि तीस दिन है।",
        "LAST WORDS of the policy.",
    ]  # fmt: skip


@pytest.mark.parametrize("cut", [600, 1_500, 5_000, 12_000])
async def test_a_damaged_old_word_file_does_not_break_the_sync(cut: int, tmp_path: Path) -> None:
    body = bytearray((FILES / "made-by-textutil.doc").read_bytes())
    body[cut : cut + 400] = b"\xff" * 400
    path = tmp_path / "d.doc"
    path.write_bytes(bytes(body))
    await extract_doc_text(str(path))  # it may read a part, or nothing
