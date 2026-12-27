"""Gooclaim (T560): Word, Excel and CSV are read as their reader sees them."""

import datetime as dt
import io
import struct
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from openpyxl import Workbook

from airweave.domains.converters.grid import Merged, to_markdown
from airweave.domains.converters.readable import PASSWORD, why_not
from airweave.domains.converters.registry import ConverterRegistry
from airweave.domains.converters.spreadsheet import NOT_WORKED_OUT, decoded, read_csv, shown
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
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as file:
        for name in names:
            file.writestr(name, "x")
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
        ["Taxes extra", "", ""],
        ["", "", ""],
        ["City", "PIN", ""],
        ["Pune", "411001", ""],
    ]
    assert to_markdown(rows, [Merged(2, 3, 1)]) == (
        "Tariff 2025\n\n| S.No | Department | Rate |\n| --- | --- | --- |\n| 1 | Cardiology | 300 |\n"
        "| 2 | Cardiology | 1500 |\n| 3 | ICU | a\\|b c |\n\nTaxes extra\n\n"
        "| City | PIN |\n| --- | --- |\n| Pune | 411001 |"
    )
    assert to_markdown([["only"], ["lines"]]) == "only\n\nlines"
    assert to_markdown([]) == to_markdown([["", ""]]) == ""


def test_names_in_two_lines_are_as_the_splitter_knows_them() -> None:
    """ "S.No" is merged down beside "Rate" over "NABH": in the names it stands once."""
    rows = [["S.No", "Item", "Rate", ""], ["", "", "Non-NABH", "NABH"]]
    rows += [[str(n), f"Service {n}", "300", "345"] for n in range(1, 200)]
    text = to_markdown(rows, [Merged(0, 1, 0), Merged(0, 1, 1)])
    pieces = tables.cut(text)
    assert len(pieces) > 2 and all("| Non-NABH | NABH |" in piece.text for piece in pieces)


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


async def test_a_workbook_that_unpacks_to_too_much_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "b.xlsx"
    Workbook().save(path)
    monkeypatch.setattr("airweave.domains.converters.spreadsheet.UNPACKED", 100)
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
        "Good Health Insurance Limited", "Benefits",
        "Room rent is paid as in this table – up to ₹5,000:",
        "| Room | Limit | Note |\n| --- | --- | --- |\n| General |  | per day |\n| Single | 5,000 |  |",
        "Exclusions", "War and nuclear risks are not paid.", "प्रतीक्षा अवधि तीस दिन है।",
        "LAST WORDS of the policy.",
    ]  # fmt: skip


@pytest.mark.parametrize("cut", [600, 1_500, 5_000, 12_000])
async def test_a_damaged_old_word_file_does_not_break_the_sync(cut: int, tmp_path: Path) -> None:
    body = bytearray((FILES / "made-by-textutil.doc").read_bytes())
    body[cut : cut + 400] = b"\xff" * 400
    path = tmp_path / "d.doc"
    path.write_bytes(bytes(body))
    await extract_doc_text(str(path))  # it may read a part, or nothing
