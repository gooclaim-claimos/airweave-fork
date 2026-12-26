"""A piece of a policy says what it stands under (Gooclaim, T560). The policies here are made up."""

from __future__ import annotations

import random
import re

import pytest

from airweave.platform.chunkers import paid, sections
from airweave.platform.chunkers.document import _by_form
from airweave.platform.chunkers.pages import Running

SAY = "The company pays the costs of this treatment up to the limit in the schedule. "


def _pieces(text: str) -> list[sections.Piece]:
    return sections.Outline(text).cut(text, 0, len(text))


def _with(text: str, words: str) -> str:
    """The one piece that holds these words."""
    (found,) = [p.text for p in _pieces(text) if words in p.text]
    return found


POLICY = f"""# C. BENEFITS

## I. COVERAGE

## 1. Hospital stay

{SAY * 14}

## 2. Ambulance

{SAY * 14}

# D. EXCLUSIONS

The company pays nothing for:

## I. STANDARD EXCLUSIONS

## 1. Waiting period

{SAY * 14}

## i. 24 months

{SAY * 14}Hernia

## 2. Diving

{SAY * 14}Scuba

# II. SPECIFIC EXCLUSIONS

**3.** War and invasion. {SAY * 14}
"""


def test_every_piece_says_what_it_stands_under() -> None:
    """🔴 "War and invasion" alone could be read as a cover."""
    assert _with(POLICY, "War and").startswith("D. EXCLUSIONS\n\n# II. SPECIFIC EXCLUSIONS\n\n**3.")
    assert _with(POLICY, "Scuba").startswith("D. EXCLUSIONS › I. STANDARD EXCLUSIONS\n\n## 2. Div")
    under = "D. EXCLUSIONS › I. STANDARD EXCLUSIONS › 1. Waiting period\n\n## i. 24 months"
    assert _with(POLICY, "Hernia").startswith(under)
    assert _with(POLICY, "## 2. Ambulance").startswith("C. BENEFITS › I. COVERAGE\n\n")


def test_a_clause_is_not_cut_from_its_points_while_it_fits() -> None:
    text = f"# A. ONE\n\n## 1. Cancel\n\n**A. By you** in 7 days.\n\n**B. By us** in 15 days.\n\n## 2. X\n\n{SAY * 20}"
    piece = _with(text, "By you")
    assert "1. Cancel" in piece and "By us" in piece


def test_small_neighbours_are_joined_and_only_under_one_heading() -> None:
    text = "# A. WORDS\n\n" + "\n\n".join(f"## {n}. Word {n}\n\nIt means {n}." for n in range(1, 99))
    text += "\n\n# B. MORE\n\n" + "\n\n".join(f"## {n}. Thing {n}\n\nIs {n}." for n in range(1, 99))
    pieces = _pieces(text)
    assert 3 < len(pieces) < 20
    assert all(len(p.text) <= sections.JOINED + 50 for p in pieces)
    assert not any("Word" in p.text and "Thing" in p.text for p in pieces)


def test_a_question_stays_with_its_answer() -> None:
    text = "# FAQ\n\n" + "\n\n".join(f"## {n}) What is {n}?\n\n{SAY * 7}So {n}." for n in range(1, 9))
    for n in range(1, 9):
        piece = _with(text, f"So {n}.")
        assert f"What is {n}?" in piece and piece.startswith("FAQ\n\n")


def test_a_long_clause_has_its_own_heading_on_every_part() -> None:
    points = "\n".join(f"{n}. {SAY}" for n in range(1, 90))
    text = f"# D. EXCLUSIONS\n\n## 1. Not paid\n\n{points}\n\n## 2. More\n\nx\n\n## 3. Y\n\ny"
    pieces = [p.text for p in _pieces(text) if SAY in p.text]
    assert len(pieces) > 3
    assert all(p.startswith("D. EXCLUSIONS › 1. Not paid\n\n") for p in pieces[1:])
    assert all(len(p) <= sections.PIECE for p in pieces)
    assert "".join(pieces).count(SAY.strip()) == 89


HEAD = f"# D. EXCLUSIONS\n\n## 1. War\n\n{SAY * 9}\n\n## 2. Diving\n\n{SAY * 9}\n\n"


@pytest.mark.parametrize(
    "after",
    [
        f"## b. Papers to send\n\n{SAY * 9}Mine",  # its "a." and the chapter were not read
        f"## 1. Hospital stay\n\n{SAY * 9}Mine",  # a new chapter, its heading not read
        f"## 7.3 Hospital stay\n\n{SAY * 9}Mine",
        f"# Covers\n\n{SAY * 9}Mine",
        f"\n\f\n\n\f\n{SAY * 9}Mine",  # a page with nothing on it
        f"\n\f\n7\n\f\n## 3. Hospital stay\n\n{SAY * 9}Mine",
        f"## Annexure B\n\n{SAY * 9}Mine",
    ],
)
def test_nothing_is_written_over_what_may_not_stand_there(after: str) -> None:
    piece = _with(HEAD + after, "Mine")
    assert "EXCLUSIONS" not in piece and "Diving" not in piece


COVER = f"# C. BENEFITS\n\n## 1. Hospital\n\n{SAY * 9}\n\n## 2. Ambulance\n\n{SAY * 9}\n\n"


@pytest.mark.parametrize(
    "after",
    [
        f"D. EXCLUSIONS\n\n**1.** War. {SAY * 9}Mine",
        f"D. EXCLUSIONS\n\n## 3. War\n\n{SAY * 9}Mine",
        f"## 9. War\n\n{SAY * 9}Mine",
        f"3. What is not paid by us {SAY * 9}Mine",
        f"**EXCLUSIONS**\n\n{SAY * 9}Mine",
        f"**Annexure A**\n\n{SAY * 9}Mine",
        f"GENERAL EXCLUSIONS\n\n{SAY * 9}Mine",
        f"## GENERAL EXCLUSIONS\n\n{SAY * 9}Mine",
        f"**1.** War. {SAY * 9}Mine",
        f"| D. EXCLUSIONS |\n| --- |\n\n{SAY * 9}Mine",
        f"Exclusions\n\n{SAY * 9}Mine",
        f"Exclusions\n\n## 3. War\n\n{SAY * 9}Mine",
        f"EXCLUSIONS (what we do not pay)\n\n{SAY * 9}Mine",
        f"**Not payable:**\n\n{SAY * 9}Mine",
        f"## 3. Kinds\n\nA. One\nB. Two\nC. Three\n\nD. EXCLUSIONS\n\n## 4. War\n\n{SAY * 9}Mine",
        f"## What we do not pay\n\n{SAY * 9}Mine",
        f"## Waiting periods\n\n{SAY * 9}Mine",
        f"## 3. EXCLUSIONS\n\n{SAY * 9}Mine",
        f"## 3. EXCLUSIONS\n\n## 4. War\n\n{SAY * 9}Mine",
        f"**I. EXCLUSIONS**\n\n{SAY * 9}Mine",
        f"## I. EXCLUSIONS\n\nx\n\n## 3. War\n\n{SAY * 20}Mine",
        f"The Company shall not be liable to make any payment in respect of:\n\n## 3. War\n\n{SAY * 9}Mine",
        f"| D. EXCLUSIONS | D. EXCLUSIONS |\n| --- | --- |\n| a | b |\n\n## 3. War\n\n{SAY * 9}Mine",
        f"## 3. GENERAL EXCEPTIONS\n\n{SAY * 9}Mine",
        f"## 3. What is not insured\n\n{SAY * 9}Mine",
        f"## 3. अपवर्जन\n\n{SAY * 9}Mine",
        f"## 3. क्या कवर नहीं है\n\n{SAY * 9}Mine",
        f"## 3. Kya cover nahi hai\n\n{SAY * 9}Mine",
    ],
)
def test_an_exclusion_never_stands_under_the_benefits(after: str) -> None:
    """🔴 Each of these did (review, 2026-12-26): the chapter's own heading was not read as one."""
    piece = _with(COVER + after, "Mine")
    assert "BENEFITS" not in piece and "Ambulance" not in piece


def test_a_benefit_never_stands_under_the_exclusions() -> None:
    for title in ("Benefits", "## 3. OPTIONAL COVERS", "**What is covered**"):
        assert "EXCLUSIONS" not in _with(f"{HEAD}{title}\n\n{SAY * 20}Mine", "Mine"), title


def test_a_table_of_contents_is_over_nothing() -> None:
    names = "\n\n".join(f"## {n}. {t}" for n, t in enumerate(("Covers", "Limits", "Exclusions"), 1))
    text = f"{names}\n\n\f\n\n{SAY * 30}Mine"
    assert "Exclusions" not in _with(text, "Mine")


def test_lines_in_capitals_are_joined() -> None:
    text = f"# A. ONE\n\n## 1. x\n\n{SAY}\n\n## 2. y\n\n{SAY}\n\n" + "SOME WORDS HERE\n" * 3000
    pieces = _pieces(text)
    assert len(pieces) < 100 and sum(p.text.count("SOME WORDS") for p in pieces) == 3000


@pytest.mark.parametrize("next_one", ["## EXCLUSIONS", "# Exclusions", "## What we do not cover"])
def test_a_chapter_does_not_stand_under_a_section(next_one: str) -> None:
    text = f"## SECTION B: BENEFITS\n\n{SAY * 9}\n\n## x\n\n{SAY * 9}\n\n{next_one}\n\n{SAY * 20}Mine"
    assert "BENEFITS" not in _with(text, "Mine")


def test_a_larger_heading_is_not_put_under_a_smaller() -> None:
    text = f"## 2. EXCLUSIONS\n\n{SAY * 9}\n\n# A. OPTIONAL COVERS\n\n{SAY * 20}\n\n# B. CASH\n\n{SAY * 20}Mine"
    assert not any("EXCLUSIONS" in p.text and "COVERS" in p.text for p in _pieces(text))
    assert "EXCLUSIONS" not in _with(text, "Mine")


def test_a_heading_with_nothing_of_its_own_is_over_what_follows() -> None:
    text = (
        f"# A. TERMS\n\n## 1. Cancellation\n\n**A. By you** {SAY * 9}\n\n**B. By us** {SAY * 12}Mine"
        f"\n\n## 2. Moving\n\n{SAY * 9}Yours"
    )
    assert _with(text, "Mine").startswith("A. TERMS › 1. Cancellation\n\n**B. By us**")
    assert _with(text, "Yours").startswith("A. TERMS\n\n## 2. Moving")


def test_a_list_in_capitals_is_no_row_of_chapters() -> None:
    names = "\n".join(f"{letter}. WORD {letter}" for letter in "ABCDEFGH")
    text = f"{HEAD}\n\n## 3. Names\n\n{names}\n\n** **\n\n*****"
    assert _with(text, "H. WORD").count("WORD") == 8


def test_a_list_in_a_clause_does_not_end_it() -> None:
    text = f"# D. EXCLUSIONS\n\n## 1. Not paid\n\n1. {SAY * 6}\n2. {SAY * 6}\n3. {SAY * 9}Mine\n\n## 2. More\n\nx"
    piece = _with(text, "Mine")
    assert piece.startswith("D. EXCLUSIONS") and "1. Not paid" in piece


def test_the_names_of_a_tables_columns_are_no_headings() -> None:
    names = "\n\n".join(["## Rates", "## Code", "## Non-NABH", "## NABH Speciality"])
    text = f"# Tier I\n\n{SAY * 9}\n\n{names}\n\n{SAY * 30}Mine\n\n## 1. a\n\nx\n\n## 2. b\n\ny"
    assert not any(p.text.startswith("NABH") or "› NABH" in p.text for p in _pieces(text))


def test_plans_on_their_own_pages_stay_four() -> None:
    """🔴 "Plan 1" and "Plan 2" were taken for one running head, and the sums went with them."""
    page = "## Plan {0}\n\n## 1. Room rent\n\nUp to {0} lakh\n\n## 2. ICU\n\nSum insured: Rs {0}00000"
    text = "\n\f\n".join(page.format(n) for n in range(1, 5))
    said = [p.text for p in _pieces(text)]
    for n in range(1, 5):
        (plan,) = [t for t in said if f"Plan {n}" in t]
        assert f"Up to {n} lakh" in plan and f"Rs {n}00000" in plan


def test_an_amount_alone_on_a_line_is_kept() -> None:
    text = f"# A. RATES\n\n## 1. Ward\n\nGeneral ward\n500\nICU\n1200\n₹ 5000\n\n## 2. b\n\nx\n\f\n7\n\n{SAY}"
    said = "\n".join(p.text for p in _pieces(text))
    assert all(amount in said for amount in ("500", "1200", "₹ 5000")) and "\n7\n" not in said


def test_nothing_is_joined_over_a_page_that_was_not_read() -> None:
    text = f"{HEAD}\n\n# E. TERMS\n\nShort.\n\f\n\n\f\nHospital stay is paid."
    assert "TERMS" not in _with(text, "Hospital stay is paid")


def test_numbers_that_run_on_through_the_chapters() -> None:
    text = f"# I. ONE\n\n## 1. A\n\n{SAY * 9}\n\n## 2. B\n\n{SAY * 9}\n\n# II. TWO\n\n## 3. C\n\n{SAY * 9}Mine"
    assert _with(text, "Mine").startswith("# II. TWO\n\n## 3. C")


def test_a_number_with_parts_stands_under_its_own() -> None:
    text = f"# 4. LIMITS\n\n{SAY * 9}\n\n## 4.1 Room\n\n{SAY * 9}\n\n## 4.2 ICU\n\n{SAY * 9}Mine"
    assert _with(text, "Mine").startswith("4. LIMITS\n\n## 4.2 ICU")


def test_the_letter_i_after_h_is_no_roman_one() -> None:
    names = "abcdefghij"
    text = "# 1. LIST\n\n" + "\n\n".join(f"## {n}. Point\n\n{SAY * 9}{n}{n}" for n in names)
    assert _with(text, "ii").startswith("1. LIST\n\n## i. Point")


def test_the_heads_and_feet_of_pages_do_not_cut_a_clause() -> None:
    """🔴 "24 Months waiting period" stood at the foot of a page, its illnesses on the next."""
    foot = "**Policy Wording (UIN 77) Page {} of 4**"
    head = "\n\f\n## Good Insurance Limited\n\n"
    page = head.join(
        [
            f"## Good Insurance Limited\n\n# D. EXCLUSIONS\n\n{SAY * 20}\n\n{foot.format(1)}",
            f"## 1. A\n\n{SAY * 18}\n\n## 2. 24 months\n\n{foot.format(2)}",
            f"1. Hernia\n2. Gout\n\n## 3. C\n\n{SAY * 9}\n\n{foot.format(3)}",
            f"{SAY * 3}\n\n{foot.format(4)}",
        ]
    )
    piece = _with(page, "Hernia")
    assert "## 2. 24 months\n" in piece and "Page 2" not in piece
    every = "\n".join(p.text for p in _pieces(page))
    assert every.count("UIN 77") == 1  # kept once: it holds the product's number


def test_places_are_true_and_nothing_is_lost() -> None:
    text = f"Before.\n\n{POLICY}\n\f\n{POLICY}"
    pieces = _pieces(text)
    kept = "\n".join(p.text for p in pieces)
    for line in filter(str.strip, text.replace("\f", "\n").split("\n")):
        words = line.strip("# *")
        assert words[:60] in kept, line
    for piece in pieces:
        assert text[piece.start : piece.end].split("\n")[0] in piece.text
    assert [p.start for p in pieces] == sorted(p.start for p in pieces)


@pytest.mark.parametrize(
    "text", ["", "Only words. " * 300, "**Note:** words.\n\n**To:** you", "# One\n\nwords"]
)
def test_a_text_without_headings_is_left_to_the_other_chunker(text: str) -> None:
    assert not any(part.is_cut for part in _by_form(text))


def test_a_clause_of_one_line_is_not_lost() -> None:
    text = f"# D. EXCLUSIONS\n\n{SAY * 20}\n\n**1.** War and riot\n\n# E. TERMS\n\n{SAY * 20}"
    assert _with(text, "War and riot").startswith("D. EXCLUSIONS\n\n")


def test_a_section_goes_on_after_a_table() -> None:
    table = "| Item | Rate |\n| --- | --- |\n" + "\n".join(f"| Bed {n} | {n} |" for n in range(9))
    text = f"{HEAD}\n\n{SAY * 9}\n\n{table}\n\n{SAY * 9}Mine"
    (after,) = [part.text for part in _by_form(text) if "Mine" in part.text]
    assert after.startswith("D. EXCLUSIONS › 2. Diving\n\n")


def test_what_builds_the_text_is_no_heading_of_it() -> None:
    text = f"# Metadata\n\n**Name**: a.pdf\n\n# Content\n\n{POLICY}"
    assert not any("Content ›" in p.text or "Metadata ›" in p.text for p in _pieces(text))


def test_a_running_line_is_at_the_edge_of_nearly_every_page() -> None:
    pages = [f"Good Hospital\n\nWords {'abcdef'[n]}\n\nPage {n + 1} of 6" for n in range(6)]
    running = Running("\f".join(pages))
    assert "Good Hospital" in running and "Page 9 of 6" in running and "Words a" not in running
    in_turn = Running("\f".join(["## ICU charges\nx", "## OPD charges\ny"] * 4))
    assert "## ICU charges" not in in_turn and not Running("\f".join(["a\nb"] * 5)).is_number(0)


def _pages(heads: list[str], *said: str) -> str:
    """A page for each head, a text of its own on each."""
    texts = [*said, *(f"Text {n}." for n in range(len(said), len(heads)))]
    return "\n\n\f\n\n".join(f"{head}\n\n{text}" for head, text in zip(heads, texts, strict=True))


def test_a_head_that_a_parser_marks_in_three_ways_is_one_head() -> None:
    """🔴 An insurer's name was a chapter: "War" stood under it, and no longer under EXCLUSIONS."""
    name = "Good General Insurance Limited"
    heads = [f"## {name}", name, f"### {name}", f"**{name}**", f"# <u>{name}</u>"] * 2
    clauses = [f"**{n}.** War {n}. {SAY * 9}" for n in range(1, 10)]
    for piece in _pieces(_pages(heads, "# A. TERMS\n\n## I. Usual\n\nx", *["y"] * 9))[1:]:
        assert name not in piece.text.split("\n")[0]
    said = _pieces(_pages(heads, "# D. EXCLUSIONS\n\n## I. Usual", *clauses))
    assert len(said) > 4 and all("D. EXCLUSIONS" in piece.text for piece in said)


OTHERS = [f"Words {'ab' * n}" for n in range(9)]


@pytest.mark.parametrize(
    "head", ["Annexure I List of Non-Medical Items", "Claims Procedure", "EXCLUSIONS", "Good Hospital"]
)
def test_what_stands_over_a_part_of_the_pages_is_never_taken_out(head: str) -> None:
    """🔴 As a running head: the items not payable of an annexure stood under BENEFITS (review)."""
    texts = [*["x"] * 8, "# C. BENEFITS\n\n## 1. Room rent\n\nroom", *[f"item {n}" for n in range(6)]]
    for first in (head, f"# {head}"):
        text = _pages([*OTHERS, first, *[head] * 5], *texts)
        assert head not in Running(text)
        assert "BENEFITS" not in _under(text, "item 4") or head == "Good Hospital"


def test_a_line_that_counts_the_pages_is_a_foot() -> None:
    """It was on 17 of 25 pages, in bold, and cut each page's clauses from their chapter."""
    feet = [f"**Good Policy Page {n} of 25**" if n < 9 else "" for n in range(1, 14)]
    pages = [f"text{n}\n\n{SAY}{n}\n\n{SAY}b{n}\n\n{foot}" for n, foot in enumerate(feet)]
    text = "\n\n\f\n\n".join(["# D. EXCLUSIONS\n\n## I. Usual\n\nx", *pages])
    assert _under(text, "text7") == "D. EXCLUSIONS › I. Usual"


def _under(text: str, said: str) -> str:
    return " › ".join(h.title for h in sections.Outline(text).at(text.index(said)))


@pytest.mark.parametrize(
    "foot",
    ["For exclusions read the policy wording", "Subject to terms and exclusions", "Good Health Cover"],
)
def test_a_foot_may_speak_of_exclusions(foot: str) -> None:
    """🔴 It was no foot then, and each page's clauses lost their headings (review)."""
    said = ["# A. BENEFITS\n\n## 1. Room", "one", "two\n\n## 2. ICU\n\nthree"]
    for more in ("", f"{SAY}\n\n{SAY}a\n\n"):  # a short page, and a longer one
        text = "\n\n\f\n\n".join(f"{one}\n\n{more}{foot}" for one in said)
        assert foot in Running(text)
        assert _under(text, "two") == "A. BENEFITS › 1. Room"
        assert _under(text, "three") == "A. BENEFITS › 2. ICU"


@pytest.mark.parametrize("over", ["", "Plan Gold\n\n"])
@pytest.mark.parametrize(
    ("first", "then", "wanted"),
    [
        ("OPTIONAL ITEMS", "## Benefits", ""),
        ("Waiting periods", "## Benefits", ""),
        ("DAY CARE PROCEDURES", "## Exclusions", ""),
        ("**A. Waiting periods**", "**B. Benefits**", "A. Waiting periods"),
        ("**1. Room rent**", "**2. ICU charges**", "1. Room rent"),
    ],
)
def test_a_page_for_each_plan(over: str, first: str, then: str, wanted: str) -> None:
    """🔴 The second plan's waiting periods stood under the first plan's Benefits (review)."""
    page = f"{over}{first}\n\nwait{{0}} {SAY}\n\nmore\n\n{then}\n\ncover{{0}} {SAY}"
    text = "\n\n\f\n\n".join(page.format(n) for n in "12")
    assert _under(text, "wait2") in ("", wanted) and "wait2" in text


@pytest.mark.parametrize("name", ["NON-MEDICAL ITEMS", "Annexure I List of Non-Medical Items",
    "LIST I ITEMS FOR WHICH COVERAGE IS NOT AVAILABLE IN THE POLICY"])  # fmt: skip
@pytest.mark.parametrize("above", ["", "a\n\nb\n\nc\n\nd\n\n"])
@pytest.mark.parametrize("mark", ["", "# "])
def test_a_chapter_that_fills_the_rest_is_not_under_the_one_before(
    name: str, above: str, mark: str
) -> None:
    """🔴 Belts, which nobody pays, under BENEFITS: in a short document, and low on a page."""
    for count in (2, 5):
        pages = [f"{above}{mark * (n == 0)}{name}\n\nbelt{n}" for n in range(count)]
        text = "\n\n\f\n\n".join(["# C. BENEFITS\n\nroom\n\n## 2. ICU\n\nicu", *pages])
        assert not any("BENEFITS" in _under(text, f"belt{n}") for n in range(count))


@pytest.mark.parametrize(
    "head",
    ["Policy Terms, Conditions and Exclusions", "All rates in INR", "Toll free: 18001234", "Good Cover 5 Lakhs"],
)
@pytest.mark.parametrize("mark", ["", "# "])
def test_a_marked_head_on_every_page_is_no_chapter(head: str, mark: str) -> None:
    """🔴 A cover stood under "Policy Terms, Conditions and Exclusions" on each page (review)."""
    pages = ["# C. BENEFITS\n\n## 1. Room\n\none", "two\n\nmore", "## 2. ICU\n\nthree", "four"]
    text = "\n\n\f\n\n".join(f"{mark}{head}\n\n{page}" for page in pages)
    assert _under(text, "two") == "C. BENEFITS › 1. Room"
    assert _under(text, "four") == "C. BENEFITS › 2. ICU"


@pytest.mark.parametrize("name", ["Annexure I List of Non-Medical Items", "Waiting Periods"])
def test_a_chapter_that_begins_on_the_first_page_and_fills_the_rest(name: str) -> None:
    first = f"# A. BENEFITS\n\n## 1. Room\n\nroom\n\nroom b\n\n# {name}\n\nbelt0\n\nmore"
    text = "\n\n\f\n\n".join([first, *[f"{name}\n\nbelt{n}\n\nmore {n}" for n in range(1, 5)]])
    assert not any("BENEFITS" in _under(text, f"belt{n}") for n in range(5))


def test_a_chapter_written_smaller_than_its_points_is_not_under_one() -> None:
    text = "**A. Day care list**\n\nx\n\n## 1. Point\n\ny\n\n**B. Optional items**\n\nbelt"
    assert _under(text, "belt") == "B. Optional items"


def test_what_is_over_each_page_is_a_heading_in_the_middle_of_one() -> None:
    first = f"Benefits\n\nbed\n\nmore\n\n# Exclusions\n\nwar\n\n# Benefits\n\neyes\n\n{SAY}\n\nx\n\ny"
    text = "\n\n\f\n\n".join([first, *[f"Benefits\n\npage {n}\n\n{SAY}{n}" for n in range(3)]])
    assert _under(text, "war") == "Exclusions" and _under(text, "eyes") == "Benefits"


def test_the_head_of_the_first_page_stands_under_what_the_builder_wrote() -> None:
    pages = "\n\n\f\n\n".join(f"# Good Insurer\n\nW{n}\n\nX{n}\n\nY{n}\n\nZ{n}" for n in range(3))
    text = f"# Metadata\n\n**Name**: a.pdf\n\n# Content\n\n{pages}"
    running = Running(text)
    assert running.is_head_or_foot("# Good Insurer", text.index("# Good"))
    assert not running.is_new(text.index("# Good"))


def test_what_every_plan_says_is_kept_of_every_plan() -> None:
    """🔴 The same sum on each plan's page was a foot, and all plans but the first lost it."""
    plan = "**Plan {}**\n\n## 1. Stay\n\nMaternity: Rs 50000\n\nWait: 24 months\n\nCo-payment: 10%"
    plan += "".join(f"\n\n{said}" for said in ("Bed: 5000/-", "Van: Rs2000", "Tax: Nil", "Eye: 2,000"))
    for count in (3, 5):
        text = "\n\n\f\n\n".join(plan.format(name) for name in "PQRST"[:count])
        said = "\n".join(piece.text for piece in _pieces(text))
        for part in ("Rs 50000", "24 months", "10%", "5000/-", "Rs2000", "Nil", "2,000"):
            assert said.count(part) == count


@pytest.mark.parametrize(
    "title", ["2. Items for which coverage is not available", "2. No cover for", "2. Benefit not available"]
)
def test_not_available_is_not_paid(title: str) -> None:
    assert _under(f"# C. BENEFITS\n\n## 1. Room\n\nroom\n\n## {title}\n\nbelts", "belts") == title


def test_a_list_that_a_heading_cut_goes_on_where_it_was() -> None:
    """🔴 "7.3 War" stood under "(i) Any sterilization", a point of 7.2."""
    text = (
        f"# 6 COVER\n\n6.1 Beds. {SAY * 9}\n\n# 7 EXCLUSIONS\n\n7.1 Tests. {SAY * 9}\n\n7.2 Infertility. {SAY * 9}"
        f"\n\n**(i)** Any sterilization {SAY * 9}\n\n7.3 War. {SAY * 9}\n\n**a)** Gas {SAY * 9}\n\n7.4 Abroad. {SAY * 9}"
    )
    outline = sections.Outline(text)
    for said in ("7.3 War", "7.4 Abroad"):
        assert [h.title for h in outline.at(text.index(said))] == ["7 EXCLUSIONS"]


PAID = ("Benefits", "What is covered", "Coverage", "Section B: Benefits", "Optional Covers", "क्या कवर है")
NOT_PAID = ("Exclusions", "What is not covered", "What we do not pay", "Items not payable", "General Exceptions", "What is not insured", "अपवर्जन", "क्या कवर नहीं है", "Kya cover nahi hai", "The Company shall not be liable to make any payment under this Policy in respect of:")
WRITTEN = ("# {}", "## {}", "### {}", "**{}**", "{}", "{}:", "| {} |  |\n| --- | --- |", "| {0} | {0} |\n| --- | --- |", "## <u>{}</u>")


def _policy(pick: random.Random) -> str:
    """Chapters of covers and of exclusions, their headings written, spoilt or lost as parsers do."""
    chapters, numbers, points = pick.choice(("A.", "I.", "1.", "")), pick.random() < 0.4, 0
    usual, clause = pick.choice(WRITTEN[:4]), pick.choice(("## {}. War", "### {}. War", "**{}.**"))
    said = []
    sides = [("paid", PAID), ("none", NOT_PAID), ("paid", PAID)][:: pick.choice((1, -1))]
    for number, (side, names) in enumerate(sides[: pick.randint(2, 3)]):
        label = {"A.": "ABC"[number] + ". ", "I.": "I" * (number + 1) + ". ", "": ""}
        name = label.get(chapters, f"{number + 1}. ") + pick.choice(names)
        heading = pick.choice((usual, usual, pick.choice(WRITTEN))).format(name)
        said.append(pick.choice((heading, heading.upper(), heading, "\f\n\n\f")))
        points = points if numbers else 0
        for _ in range(pick.randint(1, 4)):
            points += 1
            said += [clause.format(points), f"{SAY * pick.choice((1, 5, 14, 25))}<{side}>"]
            said += ["\f"] * (pick.random() < 0.15)
    return "\n\n".join(said)


NAMES = ("Good General Insurance Limited", "Good Health Cover", "Exclusive Insurance")


def _headed(text: str, pick: random.Random) -> str:
    """With the name of an insurer or a product over each page, marked now so and now so."""
    marks = ("# {}", "## {}", "{}", "**{}**")
    name = pick.choice(NAMES)
    return "\f".join(f"\n{pick.choice(marks).format(name)}\n\n{page}" for page in text.split("\f"))


@pytest.mark.parametrize("has_heads", [False, True])
def test_what_is_paid_and_what_is_not_never_stand_under_each_other(has_heads: bool) -> None:
    """🔴 The worst fault there is: an exclusion read as a cover. Before the guard, about one in 13 of such policies had it."""
    pick, named = random.Random(560), 0
    for _ in range(1500):
        text = _policy(pick)
        text = _headed(text, pick) if has_heads else text
        outline = sections.Outline(text)
        for piece in outline.cut(text, 0, len(text)):
            chain = outline.at(piece.start)
            over = [h.title for h in chain if h.start < piece.start]
            sides = {paid.side(title) for title in over if title not in NAMES} - {""}
            named += bool(sides)
            for side in re.findall("<(paid|none)>", piece.text):
                assert sides <= {"paid" if side == "paid" else "not paid"}, (over, text)
    assert named > 1000  # and the guard is not passed by writing nothing
