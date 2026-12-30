"""A piece of a table says what its columns are (Gooclaim, T560). The tables here are made up."""

from __future__ import annotations

import time
from typing import Any

import pytest

from airweave.platform.chunkers import tables
from airweave.platform.chunkers._base import BaseChunker
from airweave.platform.chunkers.document import DocumentChunker
from airweave.platform.chunkers.pages import may_be_page_number

NAMES = "| Item | General | Single |\n| --- | --- | --- |"


def _rows(first: int, last: int) -> str:
    return "\n".join(
        f"| Service number {n} of this ward | {n}00 | {n}50 |" for n in range(first, last)
    )


def _table(rows: int) -> str:
    return f"{NAMES}\n{_rows(1, rows + 1)}"


def _all_there(text: str, pieces: list[tables.Piece]) -> bool:
    """Nothing of the document is lost, whatever is repeated."""
    kept = "\n".join(p.text for p in pieces)
    lines = [line.strip() for line in text.replace("\f", "\n").split("\n")]
    return all(line in kept for line in lines if not may_be_page_number(line))


def test_a_table_that_fits_stays_whole_with_its_title_and_note() -> None:
    text = f"## Ward charges\n\n{_table(5)}\n\nNote: for one day."
    (piece,) = tables.cut(text)
    assert piece.text == text and piece.is_table
    assert text[piece.start : piece.end].startswith("| Service number 1 ")


def test_every_piece_of_a_long_table_has_its_title_and_the_columns_names() -> None:
    text = f"## Ward charges\n\n{_table(120)}"
    pieces = tables.cut(text)
    assert len(pieces) > 2
    for piece in pieces:
        assert piece.text.startswith(f"## Ward charges\n\n{NAMES}\n| Service number")
        assert len(piece.text) <= tables.PIECE
    rows = [row for p in pieces for row in p.text.split("\n") if row.startswith("| Service")]
    assert rows == _rows(1, 121).split("\n")  # each once, whole, in order


def test_a_title_over_the_names_is_not_taken_for_them() -> None:
    """🔴 Chonkie's TableChunker repeats the first line only: "In-Patient Tariff"."""
    head = "| Tariff |  |  |\n| --- | --- | --- |\n| Item | General | Single |"
    pieces = tables.cut(f"{head}\n{_rows(1, 100)}")
    assert len(pieces) > 1 and all(p.text.startswith(head) for p in pieces)


def test_names_in_two_lines_are_both_repeated() -> None:
    head = (
        "| No | Test | Rates |  | Class |\n| --- | --- | --- | --- | --- |\n"
        "|  |  | Non-NABH | NABH |  |"
    )
    rows = "\n".join(f"| {n} | A test of the blood | {n}10 | {n}20 | Lab |" for n in range(1, 99))
    pieces = tables.cut(f"{head}\n{rows}")
    assert len(pieces) > 1 and all(p.text.startswith(head) for p in pieces)


def test_a_table_of_words_does_not_take_its_rows_for_names() -> None:
    text = "| Item |  |\n| --- | --- |\n| Gown |  |\n| Cap |  |\n| Slippers |  |\n| Comb |  |"
    (table,) = tables._tables(text)
    assert [n.text for n in table.names] == ["| Item |  |", "| --- | --- |"]
    plain = "| Item | Paid |\n| --- | --- |\n| Gown | No |\n| Cap | No |"
    (table,) = tables._tables(plain)
    assert len(table.rows) == 2


def test_the_group_a_row_stands_under_goes_with_it() -> None:
    group = "| ICU CHARGES |  |  |"
    pieces = tables.cut(f"{NAMES}\n{_rows(1, 5)}\n{group}\n{_rows(5, 150)}")
    after = [p for p in pieces if "number 5 of" in p.text or "number 6" in p.text]
    assert after and len(pieces) > 3
    assert all(group in p.text for p in pieces[1:])


def test_a_group_that_fits_a_piece_is_not_cut() -> None:
    """The first rows of a group often name the rest ("DISTANCE | 0-10 km | Above 10 km")."""
    group = f"| AMBULANCE |  |  |\n| DISTANCE | 0-10 km | Above 10 km |\n{_rows(1, 8)}"
    for before in range(20, 60):
        pieces = tables.cut(f"{NAMES}\n{_rows(100, 100 + before)}\n{group}")
        assert sum(group in p.text for p in pieces) == 1, before


LIST = "| No | Hospital | PIN |\n| --- | --- | --- |"


def _numbered(first: int, last: int) -> str:
    return "\n".join(f"| {n} | City Hospital {n} | 41{n:04} |" for n in range(first, last))


def test_a_list_that_goes_on_over_pages_gets_its_names_and_title() -> None:
    """Its serial numbers go on: 9, 10. A running head is no title, a page's number no text."""
    head, rule = "General Insurance", "| --- | --- | --- |\n"
    text = (
        f"{head}\n\n## Network hospitals\n\n{LIST}\n{_numbered(1, 10)}\n\nPage 1 of 3\n\n\f\n\n"
        f"{head}\n\n{_numbered(10, 11)}\n{rule}{_numbered(11, 20)}\n\nPage 2 of 3\n\n\f\n\n"
        f"{head}\n\n{_numbered(20, 21)}\n{rule}{_numbered(21, 30)}"
    )
    for number, page in enumerate(tables.cut(text)):
        assert f"## Network hospitals\n\n{LIST}\n| {max(1, number * 10)} | City" in page.text
        assert text.count("\f", 0, page.start) == number


def test_a_list_whose_names_stand_at_a_pages_foot_goes_on_overleaf() -> None:
    """🔴 "KNEE IMMOBILIZER" alone does not say that it is one of the "Items not payable"."""
    foot = "Good Insurance\n\nUIN: GOOD123\n\nPage {} of 9"
    rule = "| --- | --- | --- |\n"
    pages = [f"Words {'ab' * n}" for n in range(3)] + [f"List I – Items not payable\n\n{LIST}"]
    pages += [f"{_numbered(n, n + 1)}\n{rule}{_numbered(n + 1, n + 9)}" for n in range(1, 40, 9)]
    text = "\n\n\f\n\n".join(f"{page}\n\n{foot.format(n)}" for n, page in enumerate(pages, 1))
    said = [piece.text for piece in tables.cut(text) if "City Hospital" in piece.text]
    assert len(said) == 5 and all(f"List I – Items not payable\n\n{LIST}\n" in one for one in said)


RULE = "| --- | --- | --- |"
ROW_10 = f"| 10 | City Hospital 10 | 410010 |\n{RULE}\n{_numbered(11, 14)}"


@pytest.mark.parametrize(
    "between",
    [
        "\n\n",  # a parser parted it on one page
        "\n|  |  |  |\n|  | **PUNE** |  |\n\n",  # after an empty row and a group
        "\n\n\f\n\n",
        "\n\n\f\n\n|  |  | requirement is payable |\n" + RULE + "\n",  # the end of a row the page cut
    ],
)
def test_the_next_serial_number_proves_one_table(between: str) -> None:
    rows = _numbered(10, 14) if RULE in between else ROW_10
    (*_, last) = tables.cut(f"## Items excluded\n\n{LIST}\n{_numbered(1, 10)}{between}{rows}")
    assert last.text.startswith(f"## Items excluded\n\n{LIST}\n") and "Hospital 10" in last.text


def test_a_group_at_the_top_of_a_page_names_no_columns() -> None:
    """🔴 "Haemodialysis" stood under "Procedures on the breast" (2026-12-26)."""
    page = "|  | Procedures on the breast |\n| --- | --- |\n"
    text = page + "".join(f"| {n} | Procedure number {n} |\n" for n in range(1, 150))
    text += f"\n\f\n\n| 150 | Dialysis |\n| --- | --- |\n| 151 | Fracture |"
    said = [piece.text for piece in tables.cut(f"## Day care\n\n{text}")]
    assert len(said) > 2 and sum("breast" in one for one in said) == 1
    assert all(one.startswith("## Day care\n\n") for one in said) and "150" in said[-1]


@pytest.mark.parametrize("mark", ["", "## "])
def test_the_head_of_another_ward_is_news(mark: str) -> None:
    """🔴 "GENERAL WARD" stood over the prices of "PRIVATE WARD" (review)."""
    said, number = [], 1
    for ward in ("GENERAL WARD", "PRIVATE WARD"):
        for page in range(5):
            rows = _numbered(number, number + 5)
            said.append(f"{mark * (page == 0)}{ward}\n\n{LIST}\n{rows}")
            number += 5
    pieces = [p.text for p in tables.cut("\n\n\f\n\n".join(said)) if p.is_table]
    assert len(pieces) == 10
    assert not any("GENERAL" in one for one in pieces[5:]) and all("PRIV" in one for one in pieces[5:])


@pytest.mark.parametrize("opening", ["Tariff\n\nopening\n\n\f\n\n", ""])
@pytest.mark.parametrize("goes_on", [False, True])
@pytest.mark.parametrize(
    "names",
    [
        ("GENERAL WARD", "PRIVATE WARD"),
        ("## Exclusions", "## Benefits"),
        ("Gold Plan\nBenefits", "Gold Plan\nExclusions"),
        ("Good Insurer\nExclusions", "Benefits"),
        ("Good Hospital\nGENERAL WARD", "PRIVATE WARD"),
        ("GENERAL WARD\n(per day)", "PRIVATE WARD\n(per day)"),
    ],
)
def test_two_titled_tables_on_each_page(names: tuple[str, str], goes_on: bool, opening: str) -> None:
    """🔴 The last title of a page was given to the first table of the next, which had its own."""
    number, pages = 1, []
    for mark in ("", "## ", ""):  # a parser marks the same title on one page only
        page = []
        for name in names:
            page.append(f"{mark}{name}\n\n{LIST}\n{_numbered(number, number + 4)}")
            number += 4 * goes_on
        pages.append("\n\n".join(page))
    pieces = [p.text for p in tables.cut(opening + "\n\n\f\n\n".join(pages)) if p.is_table]
    first, second = (name.split("\n")[-1 if "Plan" in name or "Good" in name else 0] for name in names)
    assert [(first in one, second in one) for one in pieces] == [(True, False), (False, True)] * 3


def test_another_department_has_not_the_title_of_the_one_before() -> None:
    rule = "\n| --- | --- | --- |\n"
    text = f"## ICU charges\n\n{LIST}\n{_numbered(1, 4)}\n\n| OPD |  |  |{rule}{_numbered(4, 6)}"
    last = tables.cut(text)[-1].text
    assert "ICU" not in last and LIST in last and "OPD" in last


def test_a_ward_that_fills_the_rest_has_no_title_of_the_one_before() -> None:
    pages = [f"{ward}\n\n{LIST}\n{_numbered(1, 5)}" for ward in ("ICU", *["GENERAL WARD"] * 4)]
    pieces = [p.text for p in tables.cut("\n\n\f\n\n".join(pages)) if p.is_table]
    assert len(pieces) == 5 and not any("ICU" in one for one in pieces[1:])


@pytest.mark.parametrize("between", ["\n\n", "\n\n\f\n\n"])
def test_covered_and_not_covered_in_one_numbering_are_two_tables(between: str) -> None:
    """🔴 "What is not covered" stood over Ambulance, which is (review)."""
    rule = "\n| --- | --- |\n"
    text = f"| S.No | What is not covered |{rule}| 1 | War |\n| 2 | Diving |{between}| What is covered |  |{rule}| 3 | Ambulance |"
    assert "not covered" not in tables.cut(text)[-1].text
    text = f"## Exclusions\n\n| S.No | Item |{rule}| 1 | War |{between}| BENEFITS |  |{rule}| 2 | Ambulance |"
    assert "Exclusions" not in tables.cut(text)[-1].text


@pytest.mark.parametrize(
    "foot",
    ["For exclusions read the policy wording", "All rates in INR", "GST of 18% extra", "Toll free 1800 (24 hours)"],
)
def test_a_foot_does_not_part_a_table(foot: str) -> None:
    pages = [f"{LIST}\n{_numbered(1, 5)}"]
    pages += [f"{_numbered(n, n + 1)}\n{RULE}\n{_numbered(n + 1, n + 5)}" for n in (5, 10)]
    text = "\n\n\f\n\n".join(f"{one}\n\n{foot}" for one in pages)
    assert [LIST in piece.text for piece in tables.cut(text)] == [True] * 3


def test_a_number_that_follows_takes_no_names_from_a_table_that_has_its_own() -> None:
    """🔴 Two ways found by review: the names under a group, and a list after a row of one fact."""
    first = "| No | Item | NABH | Other |\n| --- | --- | --- | --- |\n| 1 | A | 5 | 6 |"
    own = "| ICU |  |  |  |\n| --- | --- | --- | --- |\n| No | Item | Other | NABH |\n| 2 | B | 6 | 7 |"
    assert "| NABH | Other |" not in tables.cut(f"{first}\n\n{own}")[-1].text
    for between in ("\n\n", "\n\n\f\n\n"):
        text = f"| Room | Rs. 5000 |\n| --- | --- |{between}| 1 | Ambulance |\n| --- | --- |\n| 2 | Oxygen |"
        assert "Room" not in tables.cut(text)[-1].text


def test_two_tables_on_one_page_are_two() -> None:
    """The same names, and row 1 again; or its next number, and a text of its own between."""
    first = f"## Pune\n\n{LIST}\n{_numbered(1, 10)}"
    for second in (f"{LIST}\n{_numbered(1, 5)}", f"## Delhi\n\n{ROW_10}"):
        assert "Pune" not in tables.cut(f"{first}\n\n{second}")[-1].text


def test_a_table_that_repeats_its_names_on_the_next_page_keeps_its_title() -> None:
    pieces = tables.cut(f"## Ward charges\n\n{_table(4)}\n\n\f\n\n{NAMES}\n{_rows(5, 9)}")
    assert pieces[1].text.startswith(f"## Ward charges\n\n{NAMES}\n| Service number 5")


@pytest.mark.parametrize(
    "first",
    [
        "| 12 | City Hospital | 411001 |",  # not the next number
        "| Oxygen | NA | 600 |",
        "| Age band | 125000 | 175000 |",
        "| Family size | 1 | 2 |",
        "| 5 | 10 | 15 |",
    ],
)
def test_what_does_not_show_that_it_goes_on_gets_no_names(first: str) -> None:
    more = f"{first}\n| --- | --- | --- |\n| Adult | 4500 | 6200 |"
    text = f"{LIST}\n{_numbered(1, 10)}\n\n\f\n\n{more}\n\n\f\n\n{more}"
    pieces = tables.cut(text)
    assert not any(LIST in p.text for p in pieces[1:])
    # Nor is a row that stood for names handed on.
    assert [text.count("\f", 0, p.start) for p in pieces] == [0, 1, 2]


@pytest.mark.parametrize("names", ["| City | Rate 2025 | Rate 2026 |", "| City | 2025 | 2025-26 |"])
def test_another_table_on_the_next_page_keeps_its_own_names(names: str) -> None:
    other = f"{names}\n| --- | --- | --- |\n| Pune | 10 | 20 |"
    pieces = tables.cut(f"{_table(5)}\n\n\f\n\n{other}")
    assert NAMES not in pieces[-1].text and other in pieces[-1].text


GOLD = "| Plan | 3 lakh | 5 lakh |\n| --- | --- | --- |\n| Individual | 4500 | 6200 |"
SHARES = "| 75% | 50% | 25% |\n| --- | --- | --- |\n| 60% | 40% | 20% |"


@pytest.mark.parametrize(
    "between_and_table",
    [
        f"\n\n\f\n\n## Premium\n\n{GOLD}",
        f"\n\n\f\n\n{GOLD}",
        f"\n\n\f\n\n## Refund on cancellation\n\n{SHARES}",
        f"\n\n\f\n\nThe insurer returns this share.\n\n{SHARES}",
        f"\n\n\f\n\n2\n\n\f\n\n{SHARES}",
        f"\n\n{SHARES}",
        "\n\n\f\n\n| Sum insured | 300000 | 5,00,000 |\n| --- | --- | --- |\n| Rent | 45 | 50 |",
        "\n\n\f\n\n| 1 | Bypass | 90 |\n| --- | --- | --- |\n| 2 | Stent | 80 |",
    ],
)
def test_a_table_never_gets_the_names_of_another(between_and_table: str) -> None:
    """🔴 It did (review, 2026-12-26): a premium under "General | Single" is a confident lie."""
    pieces = tables.cut(f"## Ward charges\n\n{_table(6)}{between_and_table}")
    assert NAMES not in pieces[-1].text and "Ward charges" not in pieces[-1].text


def test_a_group_does_not_go_into_the_next_section() -> None:
    icu = f"## ICU\n\n{NAMES}\n| ICU CHARGES |  |  |\n{_rows(1, 4)}"
    for gap in ("\n\n", "\n\n\f\n\n"):
        pieces = tables.cut(f"{icu}{gap}## OPD charges\n\n{NAMES}\n{_rows(4, 8)}")
        assert "ICU CHARGES" not in pieces[-1].text
    on_a_page = tables.cut(f"{icu}\n\n\f\n\n{NAMES}\n{_rows(4, 8)}")
    assert "| ICU CHARGES |" in on_a_page[-1].text


def test_an_empty_corner_does_not_make_a_row_a_name() -> None:
    for row in ("| ICU CHARGES |  |  |", "| Room rent | Covered | Not covered |"):
        text = f"|  | Gold | Silver |\n| --- | --- | --- |\n{row}\n{_rows(1, 5)}"
        (table,) = tables._tables(text)
        assert len(table.names) == 2


def test_a_service_without_a_price_is_put_over_nothing() -> None:
    for alone in ("| Ambulance |  |  |", "|  | N.A. |  |", "|  |  | GIVEN |"):
        text = f"{NAMES}\n| ICU CHARGES |  |  |\n{_rows(1, 5)}\n{alone}\n{_rows(5, 150)}"
        pieces = tables.cut(text)
        assert len(pieces) > 2
        # And it ends the group before it: what follows is no part of the ICU.
        assert not any(alone in p.text or "ICU" in p.text for p in pieces[2:]), alone


@pytest.mark.parametrize("note", ["", "\n\n" + "note " * 60])
def test_a_heading_as_long_as_a_piece_ends(note: str) -> None:
    """🔴 It never did (review, 2026-12-26): the group took all the room of its own row."""
    for length in (100, 1_700, 1_960, 6_000):
        heading = f"| {'LONG ' * (length // 5)}|  |  |"
        pieces = tables.cut(f"{NAMES}\n{heading}\n{_rows(1, 60)}{note}")
        assert all(len(p.text) <= tables.PIECE + 1 for p in pieces)


def test_a_title_on_two_pages_is_no_running_head() -> None:
    page = "## {0} charges\n\n" + NAMES + "\n| {0} VISITS |  |  |\n" + _rows(1, 4)
    text = "\n\n\f\n\n".join(page.format(ward) for ward in ("ICU", "OPD", "ICU"))
    last = tables.cut(text)[-1].text
    assert "OPD" not in last and last.count("## ICU charges") == 1
    for written in (page, page.replace("## {0} charges", "**{0} charges**")):
        in_turn = "\n\n\f\n\n".join(written.format(ward) for ward in ("ICU", "OPD") * 3)
        for piece in tables.cut(in_turn):
            assert ("ICU" in piece.text) != ("OPD" in piece.text)


@pytest.mark.parametrize("names", ["|  |  |  |", "| Col1 | Col2 | Col3 |", "| Unnamed: 0 |  |  |"])
def test_names_that_say_nothing_do_not_prove_one_table(names: str) -> None:
    rule = "| --- | --- | --- |"
    pieces = tables.cut(
        f"## ICU charges\n\n{names}\n{rule}\n| ICU CHARGES |  |  |\n| Bed | 9 | 8 |\n\n\f\n\n"
        f"{names}\n{rule}\n| Consultation | 700 | 900 |"
    )
    assert "ICU" not in pieces[-1].text


def test_a_heading_at_the_foot_of_a_page_is_not_the_note_of_the_table_over_it() -> None:
    pieces = tables.cut(f"{_table(3)}\n\n## OPD charges\n\n\f\n\n{NAMES}\n{_rows(4, 6)}")
    assert "OPD" not in pieces[0].text and pieces[1].text.strip() == "## OPD charges"


def test_a_row_that_stands_for_names_is_not_repeated() -> None:
    """The page before had other units: its names are not taken, and "NA | 600" names nothing."""
    odd = "| Oxygen | NA | 600 |\n| --- | --- | --- |"
    pieces = tables.cut(f"{_table(5)}\n\n\f\n\n{odd}\n{_rows(1, 120)}")
    assert sum("Oxygen" in p.text for p in pieces) == 1
    assert not any(NAMES in p.text for p in pieces[1:])


def test_two_tables_with_no_line_between_are_two() -> None:
    other = "| Name | Limit | Share |\n| --- | --- | --- |\n| y | 4 | 5 |"
    first, second = tables._tables(f"{_table(3)}\n| - | - | - |\n{other}")
    assert len(first.rows) == 4 and second.names[0].text == "| Name | Limit | Share |"


def test_text_of_an_earlier_page_is_not_put_on_the_tables_page() -> None:
    text = f"Contact: 1800-111.\n\f\nAbout us.\n\f\n## Tariff\n\n{_table(3)}"
    prose, table = tables.cut(text)
    assert "Contact" in prose.text and not prose.is_table
    assert table.text.startswith("## Tariff")
    assert text.count("\f", 0, table.start) == 2


def test_a_row_longer_than_a_piece_is_cut_between_words_under_its_names() -> None:
    row = f"| Claims | {'word ' * 1500}| 9 |"
    pieces = tables.cut(f"{NAMES}\n{row}\n{_rows(1, 3)}")
    assert len(pieces) > 3
    assert all(p.text.startswith(NAMES) and len(p.text) <= tables.PIECE for p in pieces)
    assert "".join(p.text.removeprefix(NAMES + "\n") for p in pieces).count("word ") == 1500


def test_a_page_number_is_no_title_and_no_piece() -> None:
    pieces = tables.cut(f"Page 3 of 10\n\n{_table(120)}\n\n\f\n\n12\n")
    assert all(p.is_table for p in pieces)
    assert not any("Page 3" in p.text for p in pieces[1:])


def test_line_ends_of_windows_are_seen_and_places_stay_true() -> None:
    text = f"## Tariff\r\n\r\n{_table(100)}".replace("\n", "\r\n").replace("\r\r", "\r")
    pieces = tables.cut(text)
    assert len(pieces) > 1 and all(NAMES in p.text for p in pieces)
    assert pieces[0].text.count("Tariff") == 1 and "\r" not in pieces[0].text
    assert text[pieces[1].start :].startswith("| Service number")


def test_a_line_made_to_be_slow_is_not() -> None:
    begun = time.process_time()  # not the clock: the other workers of a run share the processors
    tables.cut("| a |\n|" + " " * 50_000 + "x\n" + "|" + "-" * 50_000 + " x|\n" + "\n" * 50_000)
    assert time.process_time() - begun < 1


def test_text_between_tables_is_left_to_the_other_chunker() -> None:
    long = "A sentence of the policy that is no title. " * 20
    text = f"{long}\n\n{_table(3)}\n\n{long}\n\n{_table(4)}\n\nThe end."
    pieces = tables.cut(text)
    assert [p.is_table for p in pieces] == [False, True, False, True]
    assert text[pieces[2].start : pieces[2].end].strip() == long.strip()
    assert _all_there(text, pieces)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Only words.",
        "a | b\nc | d",
        "| one line |",
        "| a | b |\nno rule",
        "```\n| a | b |\n| --- | --- |\n| 1 | 2 |\n```",
        "---\n\nA line drawn over a text.",
    ],
)
def test_what_is_no_table_is_left_alone(text: str) -> None:
    assert not any(p.is_table for p in tables.cut(text))
    assert "".join(p.text for p in tables.cut(text)) == text


@pytest.mark.parametrize("rows", [0, 1, 7, 33, 90])
@pytest.mark.parametrize("lead", ["", "# T", "word " * 60, "word " * 200, "a\n\n\f\n\nb"])
@pytest.mark.parametrize("after", ["", "note", "word " * 200, "\n\f\nnext page"])
def test_nothing_is_lost_and_places_are_true(rows: int, lead: str, after: str) -> None:
    text = f"{lead}\n\n{_table(rows)}\n\n{after}"
    pieces = tables.cut(text)
    assert _all_there(text, pieces)
    assert all(0 <= p.start <= p.end <= len(text) for p in pieces)
    assert [p.start for p in pieces] == sorted(p.start for p in pieces)


def test_names_longer_than_the_rows_are_not_repeated() -> None:
    names = f"| {'name ' * 300} | B |\n| --- | --- |"
    pieces = tables.cut(names + "\n" + "\n".join(f"| row {n} | {n} |" for n in range(300)))
    assert pieces[0].text.startswith(names)
    assert all(len(p.text) <= tables.PIECE for p in pieces[1:])


class _Prose(BaseChunker):
    """Cuts at blank lines and says where; remembers what it was given."""

    def __init__(self) -> None:
        self.given: list[str] = []

    async def chunk_batch(self, texts: list[str]) -> list[list[dict[str, Any]]]:
        self.given += texts
        cut = []
        for text in texts:
            chunks, at = [], 0
            for block in text.split("\n\n"):
                chunks.append({"text": block, "start_index": at, "end_index": at + len(block)})
                at += len(block) + 2
            cut.append([c for c in chunks if c["text"].strip()])
        return cut


@pytest.mark.asyncio
async def test_the_document_comes_back_in_its_order_with_true_places() -> None:
    long = "A sentence of the policy that is no title. " * 20
    texts = [f"{long}\n\nSecond.\n\n{_table(3)}\n\n{long}", "Only words.", ""]
    prose = _Prose()
    first, second, third = await DocumentChunker(prose).chunk_batch(texts)
    assert [c["text"][:8] for c in first] == ["A senten", "Second.", "Second.\n", "A senten"]
    assert third == [] and [c["text"] for c in second] == ["Only words."]
    for chunk in (first[0], first[1], first[3]):
        assert texts[0][chunk["start_index"] : chunk["end_index"]] == chunk["text"]
