"""Gooclaim (T560): the shapes that real sheets have, each through the grid AND the splitter.

🔴 Four reviews each found one more shape where a guess about names went wrong. The fault shows on the
LAST piece: the splitter repeats title and names on it. A change of `grid.py` is judged by this list; a
new shape is a new line here first.
"""

import random

import pytest

from airweave.domains.converters.grid import Merged, to_markdown
from airweave.platform.chunkers import tables

M = Merged


def _priced(name: str, columns: int, first: int = 1, last: int = 150) -> list[list[str]]:
    return [
        [f"{name} {n}", *(str(n * k * 10) for k in range(2, columns + 1))] for n in range(first, last)
    ]


def _listed(columns: int, first: int = 1, last: int = 130) -> list[list[str]]:
    """With a serial number: "7 | Service 7 | 140 | 210"."""
    return [
        [str(n), f"Service {n}", *(str(n * k * 10) for k in range(2, columns))]
        for n in range(first, last)
    ]


def _said(columns: int, words: tuple[str, ...], last: int = 90) -> list[list[str]]:
    return [
        [f"Benefit {n}", *(words[(n + k) % len(words)] for k in range(columns - 1))]
        for n in range(last)
    ]


COVER = ("Covered", "Not covered")
PLANS, OVER = ["Benefit", "Silver", "", "Gold", ""], (M(0, 1, 0, 0), M(0, 0, 1, 2), M(0, 0, 3, 4))
SUMS = ["", "3 Lakh", "5 Lakh", "3 Lakh", "5 Lakh"]
FULL = "| Benefit | Silver 3 Lakh | Silver 5 Lakh | Gold 3 Lakh | Gold 5 Lakh |"
WARDS = ["Service", "General", "Private", "ICU"]
AGES = ["Age", "3 Lakh", "5 Lakh", "10 Lakh"]

#: What it is; its rows; its merged cells; what the LAST piece begins with, its title and its names.
SHAPES: list[tuple[str, list[list[str]], tuple[Merged, ...], list[str]]] = [
    ("one line", [WARDS, *_priced("Bed", 4)], (), ["| Service | General | Private | ICU |"]),
    ("a title", [["Tariff 2025"], WARDS, *_priced("Bed", 4)], (), ["Tariff 2025", "| Service | General | Private | ICU |"]),
    ("a premium chart", [PLANS, SUMS, *_priced("Age", 5)], OVER, [FULL]),
    ("the same, nothing merged", [PLANS, SUMS, *_priced("Age", 5)], (), [FULL]),
    ("its first row is text", [PLANS, SUMS, ["Room rent", "1% of SI", "1% of SI", "2% of SI", "2% of SI"], *_priced("B", 5)], OVER, [FULL]),
    ("the same, nothing merged, text", [PLANS, SUMS, ["Room rent", "Single room", "Any room", "Any room", "Suite"], *_priced("B", 5)], (), [FULL]),
    ("prices that look like sums insured", [["Procedure", "NABH", ""], ["", "General", "Private"], ["Bypass surgery", "150000", "200000"], *_priced("P", 3)], (M(0, 1, 0, 0), M(0, 0, 1, 2)), ["| Procedure | NABH General | NABH Private |"]),
    ("the same in one line of names", [["Procedure", "Package rate", ""], ["Bypass surgery", "150000", "200000"], *_priced("P", 3)], (M(0, 0, 1, 2),), ["| Procedure | Package rate |  |"]),
    ("one merged name over text", [["Benefit", "Limits", ""], ["Room rent", "Single private room", "Any room"], *_priced("B", 3)], (M(0, 0, 1, 2),), ["| Benefit | Limits |  |"]),
    ("a last column without a name", [["Code", "Service", "Rate", ""], ["OP1", "Consultation", "Rs. 500", "Specialist"], *([f"OP{n}", f"Visit {n}", str(n), ""] for n in range(2, 160))], (), ["| Code | Service | Rate |  |"]),
    ("sums insured as numbers", [["Age", "Sum insured", "", ""], ["", "300000", "500000", "1000000"], *_priced("Age", 4)], (M(0, 1, 0, 0), M(0, 0, 1, 3)), ["| Age | Sum insured 300000 | Sum insured 500000 | Sum insured 1000000 |"]),
    ("sums over kinds", [["", "3 Lakh", "", "5 Lakh", ""], ["Age band", "Individual", "Floater", "Individual", "Floater"], *_priced("Age", 5)], (M(0, 0, 1, 2), M(0, 0, 3, 4)), ["| Age band | 3 Lakh Individual | 3 Lakh Floater | 5 Lakh Individual | 5 Lakh Floater |"]),
    ("three lines of names", [["Item", "2024", "", "2025", ""], ["", "Rate", "", "Rate", ""], ["", "Min", "Max", "Min", "Max"], *_priced("I", 5)], (M(0, 2, 0, 0), M(0, 0, 1, 2), M(0, 0, 3, 4), M(1, 1, 1, 2), M(1, 1, 3, 4)), ["| Item | 2024 Rate Min | 2024 Rate Max | 2025 Rate Min | 2025 Rate Max |"]),
    ("a serial number beside two lines", [["S.No", "Service", "Rate", ""], ["", "", "Non-NABH", "NABH"], *_listed(4)], (M(0, 1, 0, 0), M(0, 1, 1, 1), M(0, 0, 2, 3)), ["| S.No | Service | Rate Non-NABH | Rate NABH |"]),
    ("a title of two cells", [["City Care Hospital", "", "", "Tariff 2025"], ["S.No", "Service", "General", "ICU"], *_listed(4)], (), ["City Care Hospital · Tariff 2025", "| S.No | Service | General | ICU |"]),
    ("the same, merged", [["City Care Hospital", "", "Tariff 2025", ""], ["S.No", "Service", "General", "ICU"], *_listed(4)], (M(0, 0, 0, 1), M(0, 0, 2, 3)), ["City Care Hospital · Tariff 2025", "| S.No | Service | General | ICU |"]),
    ("facts over the names", [["Hospital: City Care", "", "From: 1 Apr 2025", ""], ["S.No", "Service", "General", "ICU"], *_listed(4)], (), ["Hospital: City Care · From: 1 Apr 2025", "| S.No | Service | General | ICU |"]),
    ("two zones", [["Zone 1"], AGES, *_priced("Age", 4, 1, 70), ["Zone 2"], AGES, *_priced("Age", 4)], (), ["Zone 2", "| Age | 3 Lakh | 5 Lakh | 10 Lakh |"]),
    ("other names under a title", [WARDS, *_priced("Bed", 4, 1, 60), ["OPD"], ["Service", "CGHS", "Cash", "Corporate"], *_priced("Visit", 4)], (), ["OPD", "| Service | CGHS | Cash | Corporate |"]),
    ("other names that are like values", [["Service", "General", "ICU"], *_priced("Bed", 3, 1, 60), ["Optional covers"], ["Cover", "Limit", "Waiting period"], *_priced("Option", 3)], (), ["Optional covers", "| Cover | Limit | Waiting period |"]),
    ("a heading in the table", [WARDS, *_priced("Bed", 4, 1, 60), ["ICU CHARGES"], ["Oxygen", "As per actual", "As per actual", "Free"], *_priced("Drip", 4)], (), ["| Service | General | Private | ICU |", "| ICU CHARGES |  |  |  |"]),
    ("headings from the second column", [["S.No", "Service", "General", "ICU"], ["", "GENERAL WARD"], *_listed(4, 1, 60), ["", "ICU CHARGES"], *_listed(4, 60)], (M(61, 61, 1, 3),), ["| S.No | Service | General | ICU |", "|  | ICU CHARGES |  |  |"]),
    ("benefits after a blank row", [["Benefit", "Silver", "Gold"], ["Room", *COVER], [], *_said(3, COVER)], (), ["| Benefit | Silver | Gold |"]),
    ("and under a heading", [["Benefit", "Silver", "Gold"], ["Room", *COVER], [], ["DENTAL BENEFITS"], *_said(3, COVER)], (), ["DENTAL BENEFITS", "| Benefit | Silver | Gold |"]),
    ("and a heading between blank rows", [["Benefit", "Silver", "Gold"], ["Room", *COVER], [], ["DENTAL BENEFITS"], [], *_said(3, COVER)], (), ["DENTAL BENEFITS", "| Benefit | Silver | Gold |"]),
    ("another list after a blank row", [["Hospital", "City", "Zone"], ["A", "Surat", "West"], [], ["Clinic", "Delhi", "NCR"], *([f"Clinic {n}", "Pune", "South"] for n in range(120))], (), ["|  |  |  |"]),
    ("premiums after a blank row", [["Service", "General", "ICU"], ["Bed", "500", "3000"], [], ["Premium of seniors"], [], AGES[:3], *_priced("Age", 3)], (), ["Premium of seniors", "| Age | 3 Lakh | 5 Lakh |"]),
    ("steps without names", [row for n in range(1, 60) for row in ([f"Level {n}", "Claims desk", "claims@x.in"], ["", "Toll free line", "Day and night"], ["", "Branch office", "Working days"])], tuple(M(3 * n, 3 * n + 2, 0, 0) for n in range(59)), ["|  |  |  |"]),
    ("a benefit in words over one in numbers", [["Benefit", "Silver", "Gold"], ["Room", "Any room", "Suite"], [], ["MATERNITY"], ["Delivery", "Any network hospital", "Any hospital"], ["Newborn", "25000", "50000"], *_said(3, COVER)], (), ["MATERNITY", "|  |  |  |"]),
    ("zones under one line of names", [["Zone 1"], AGES, *_priced("Age", 4, 1, 70), ["Zone 2"], *_priced("Age", 4)], (), ["| Age | 3 Lakh | 5 Lakh | 10 Lakh |", "| **Zone 2** |  |  |  |"]),
    ("a service like the title", [["Room charges"], WARDS, *_priced("Bed", 4, 1, 60), ["Room service"], *_priced("Bed", 4, 60)], (), ["Room charges", "| Service | General | Private | ICU |"]),
    ("names that are in no list", [WARDS[:3], *_priced("Bed", 3, 1, 60), ["LABORATORY"], ["Assay", "Day rate", "Night rate"], *_priced("Test", 3)], (), ["LABORATORY", "| Assay | Day rate | Night rate |"]),
    ("a price in words under a heading", [WARDS[:3], *_priced("Bed", 3, 1, 60), ["SURGERY"], ["Implants", "At actuals", "At actuals"], *_priced("Item", 3)], (), ["| Service | General | Private |", "| SURGERY |  |  |"]),
    ("a price for a day under a heading", [WARDS[:3], *_priced("Bed", 3, 1, 60), ["SURGERY"], ["Bed", "2000 per day", "2050/day"], *_priced("Item", 3)], (), ["| Service | General | Private |", "| SURGERY |  |  |"]),
    ("a part of a fee under a heading", [WARDS[:3], *_priced("Bed", 3, 1, 60), ["SURGERY"], ["Anaesthetist", "30% of surgeon fee", "30% of surgeon fee"], *_priced("Item", 3)], (), ["| Service | General | Private |", "| SURGERY |  |  |"]),
    ("a price in rupees under a heading", [WARDS[:3], *_priced("Bed", 3, 1, 60), ["SURGERY"], ["Ventilator", "Rs. 1500", "Rs. 2000"], *_priced("Item", 3)], (), ["| Service | General | Private |", "| SURGERY |  |  |"]),
    ("one merged name over a bed", [["Category", "Rate", ""], ["Bed", "3000 per day", "4000 per day"], *_priced("Item", 3)], (M(0, 0, 1, 2),), ["| Category | Rate |  |"]),
    ("years as names under a heading", [WARDS[:3], *_priced("Bed", 3, 1, 60), ["LABORATORY"], ["Assay", "Rate 2024", "Rate 2025"], *_priced("Test", 3)], (), ["LABORATORY", "| Assay | Rate 2024 | Rate 2025 |"]),
]  # fmt: skip


@pytest.mark.parametrize(
    ("rows", "merged", "wanted"), [shape[1:] for shape in SHAPES], ids=[shape[0] for shape in SHAPES]
)
def test_the_last_piece_says_whose_numbers_it_holds(
    rows: list[list[str]], merged: tuple[Merged, ...], wanted: list[str]
) -> None:
    text = to_markdown(rows, merged)
    last = [line for line in tables.cut(text)[-1].text.split("\n") if line and "---" not in line]
    assert last[: len(wanted)] == wanted
    # Nothing is lost, and each row is a row: not one of them has gone into the names.
    for row in rows:
        for cell in filter(None, row):
            assert cell in text
    lines = text.split("\n")
    for row in rows:
        is_title = bool(row) and wanted[0].startswith(row[0])
        if row and row[0] and sum(map(bool, row)) > 1 and not is_title:
            assert [line for line in lines if line.startswith(f"| {row[0]} |")], row


def test_no_cell_is_lost_and_no_grid_stops_the_reader() -> None:
    """🔴 A wider table without names under a narrow one lost its last column (random grids)."""
    words = ["", "", "Zone 1", "Zone 2", "Age", "Service", "3 Lakh", "300000", "500", "Covered"]
    words += ["As per actual", "ICU CHARGES", "Any hospital", "Note: x", "Rate", "*", "2025"]
    for seed in range(4000):
        rnd = random.Random(seed)
        high, wide = rnd.randint(1, 12), rnd.randint(1, 6)
        rows = [[rnd.choice(words) for _ in range(rnd.randint(0, wide))] for _ in range(high)]
        merged = [
            M(top, top + rnd.randint(0, 3), left, left + rnd.randint(0, 3))
            for top, left in ((rnd.randrange(high), rnd.randrange(wide)) for _ in range(3))
        ]
        text = to_markdown(rows, merged)
        assert not [cell for row in rows for cell in row if cell not in text], seed
