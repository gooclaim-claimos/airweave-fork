"""The library's own test tells a whole answer from half of one (scripts/eval_library.py)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "eval_library.py"
_spec = importlib.util.spec_from_file_location("eval_library", SCRIPT)
assert _spec and _spec.loader
ev = importlib.util.module_from_spec(_spec)
sys.modules["eval_library"] = ev
_spec.loader.exec_module(ev)

KINDS = {"tariff": {"kind": "rows"}, "policy": {"kind": "clause"}}
OXYGEN = ev.Question("oxygen", "tariff", "Oxygen?", "oxygen", ("Triple", "OXYGEN PER HOUR", "600"), "tariff.pdf")
HERNIA = ev.Question("hernia", "policy", "Hernia?", "hernia", ("24 Months", "Hernia"))
NOTHING = ev.Question("mri", None, "MRI?", "mri", ())
WITH_NAMES = "| Item | **Triple** |\n| --- | --- |\n| OXYGEN  PER HOUR | 600 |"
WITHOUT_NAMES = "| OXYGEN PER HOUR | 600 |"


def _kept(*texts: str) -> list:
    """Pieces that are found by their own words alone."""
    return [ev.Kept(text, text) for text in texts]


def test_a_rate_without_its_columns_name_is_half_an_answer() -> None:
    assert ev.holds(WITH_NAMES, OXYGEN.together)
    assert not ev.holds(WITHOUT_NAMES, OXYGEN.together)


@pytest.mark.parametrize(
    ("part", "piece", "there"),
    [
        ("600", "| 1600 |", False),
        ("600", "Rs 1,600", False),
        ("600", "Rs 600/-", True),
        ("5%", "a 15% increase", False),
        ("5%", "an increase of 5% on", True),
        ("Rs.5000", "maximum of Rs.5000 /-, per day", True),
    ],
)
def test_a_number_inside_another_is_not_the_answer(part: str, piece: str, there: bool) -> None:
    assert ev.holds(piece, (part,)) is there


def test_a_document_left_in_one_piece_does_not_win() -> None:
    """🔴 It scored 50 of 50 (review, 2026-12-26): nobody is shown all of it."""
    whole = {"tariff": _kept("x " * ev.SEEN_ON_A_CALL + WITH_NAMES)}
    assert not ev.of_pieces([OXYGEN], whole)[0].whole


def test_a_mark_that_is_the_answer_is_looked_for() -> None:
    assert ev.holds("| Lotus Home** | Eluru |", ("Lotus Home**",))
    assert not ev.holds("| Lotus Home | Eluru |", ("Lotus Home**",))


def test_an_answer_over_two_pieces_is_not_whole() -> None:
    pieces = {
        "tariff": _kept(WITH_NAMES),
        "policy": _kept("24 Months waiting period", "12. Hernia"),
    }
    oxygen, hernia = ev.of_pieces([OXYGEN, HERNIA, NOTHING], pieces)
    assert oxygen.whole and oxygen.size == len(WITH_NAMES)
    assert not hernia.whole
    said = ev.report("pieces", [oxygen, hernia], KINDS)
    assert "== pieces: 1 of 2" in said
    assert "NOT hernia: no piece holds all of: 24 Months + Hernia" in said


@pytest.mark.asyncio
async def test_the_search_is_asked_as_our_services_ask_it() -> None:
    asked: list[tuple[str, str, str | None]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        query = json.loads(request.content)["query"]
        asked.append((request.url.path, query, request.headers.get("X-Organization-ID")))
        # The first holds the answer's words, and is another document.
        first = [("guide.pdf", WITH_NAMES)] + [("tariff.md", WITHOUT_NAMES)] * 3
        hits = [*first, ("tariff.pdf", WITH_NAMES)] if "xygen" in query else []
        return httpx.Response(
            200, json={"results": [{"name": n, "textual_representation": h} for n, h in hits]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        search = ev.library("http://library.test/", "org-1", "books", client)
        fast = await ev.of_search([OXYGEN, NOTHING], search, "instant")
        await ev.of_search([OXYGEN], search, "classic")

    assert asked[0] == ("/collections/books/search/instant", "oxygen", "org-1")
    assert asked[-1] == ("/collections/books/search/classic", "Oxygen?", "org-1")
    assert (fast[0].at, fast[1].hits) == (5, 0)
    said = ev.report("search", fast, KINDS)
    assert "== search: 0 of 1" in said and "found at place 5" in said
    assert "no document answers 1 of them: 1 came back with nothing" in said


def test_every_question_names_a_document_we_know_and_what_must_stand_together() -> None:
    documents, questions = ev.load()
    assert len({q.id for q in questions}) == len(questions) >= 50
    assert {d["kind"] for d in documents.values()} >= {"rows", "clause", "section"}
    for question in questions:
        assert (question.document in documents) == bool(question.together), question.id
        assert question.ask and question.words
    assert {q.document for q in questions} - {None} == set(documents)


def test_a_piece_is_placed_by_its_keywords() -> None:
    pieces = _kept("the ambulance waits", "oxygen per hour for a ward", "oxygen " + "word " * 300)
    assert ev.by_words("oxygen per hour", pieces)[0] == 1
    oxygen, hernia = ev.of_pieces([OXYGEN, HERNIA], {"tariff": _kept(WITH_NAMES), "policy": _kept("x")})
    assert oxygen.by_words == 1 and hernia.by_words is None
    assert "in the first 4 for 1" in ev.report("pieces", [oxygen, hernia], KINDS)


def test_a_piece_is_found_by_the_name_of_its_document() -> None:
    """The name counts once: a piece that says it too is not placed before the answer."""
    said = ["12. War is not paid", "Go Digit Insurance, Go Digit"]
    pieces = [ev.Kept(text, f"{name} {text}") for name in ("iffco", "go digit") for text in said]
    assert ev.by_words("go digit war", pieces)[0] == 2
