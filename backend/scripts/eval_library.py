r"""Gooclaim (T560): does ONE piece of a document hold a whole answer, and is that piece found?

A library cuts each document into pieces and shows an AI a few of them. A rate without its column's
name, or an illness without the waiting period it is listed under, is an answer the AI must guess.
The questions are in `eval_library_questions.json`; each names what must stand in ONE piece.

Two ways to run it, before and after every change of how documents are read, cut or searched:

    pieces    no server, no AI: the documents go through the sync's own cutting code
        python scripts/eval_library.py pieces --documents <folder>
    search    a running library that holds these documents, asked as our services ask it
        LIBRARY_KEY=… python scripts/eval_library.py search --library http://localhost:8001 \
            --organization <uuid> --collection <readable id>

`<folder>` holds one `<document>.md` for each document: the text that
gooclaim-common-data-extraction gave. It is not in git: the documents are their publishers'.
For `search` the library holds each under its `file` name (another ending is fine).
A change ships when no kind of document gets worse.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import statistics
import sys
import types
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

QUESTIONS = Path(__file__).with_name("eval_library_questions.json")
#: A call shows its AI this much of a piece (gooclaim-engine, `voice_knowledge.py`), no more. So an
#: answer that stands after it counts as not there: one piece for a whole document would hold all.
SEEN_ON_A_CALL = 2_500
#: How many pieces an answer is written from, in practice.
FIRST = 4

_MARKS = re.compile(r"</?u>|[*|#`]")


@dataclass(frozen=True)
class Question:
    """One question; ``together`` is empty when no document answers it. ``file``: its document's."""

    id: str
    document: str | None
    ask: str
    words: str
    together: tuple[str, ...]
    file: str = ""


@dataclass(frozen=True)
class Outcome:
    """``whole``: a piece holds all of the answer. ``at``: its place among the hits, from 1.

    ``by_words``: its place by keywords alone, when no library was asked.
    """

    question: Question
    whole: bool
    size: int = 0
    at: int | None = None
    hits: int = 0
    by_words: int | None = None


def plain(text: str) -> str:
    """The words as a reader sees them: no Markdown marks, one space, small letters."""
    return " ".join(_MARKS.sub(" ", text).split()).casefold()


def holds(piece: str, together: Sequence[str]) -> bool:
    """Whether this one piece holds every part of the answer: 600 is not in 1600, nor 5% in 15%."""
    seen, marked = plain(piece), " ".join(piece.split()).casefold()
    return all(
        # A mark that is the answer (`Hospital**` = a preferred one) is looked for as it stands.
        " ".join(part.split()).casefold() in marked
        if "*" in part
        else re.search(rf"(?<!\w)(?<!\d[.,]){re.escape(plain(part))}(?!\w)", seen)
        for part in together
    )


def load(path: Path = QUESTIONS) -> tuple[dict[str, dict[str, str]], list[Question]]:
    """The documents (kind, source) and the questions."""
    held = json.loads(path.read_text(encoding="utf-8"))
    questions = [
        Question(
            q["id"],
            q["document"],
            q["ask"],
            q["words"],
            tuple(q["together"]),
            held["documents"].get(q["document"], {}).get("file", ""),
        )
        for q in held["questions"]
    ]
    return held["documents"], questions


@dataclass(frozen=True)
class Kept:
    """A piece as the library keeps it: its text, and what it is found by."""

    text: str
    found_by: str


async def cut(name: str, text: str, file_name: str) -> list[Kept]:
    """The pieces the library would keep of this document, cut by the sync's own step."""
    # The app asks for its settings when it is imported. Nothing here connects to anything.
    for setting in ("ENCRYPTION_KEY", "STATE_SECRET", "SVIX_JWT_SECRET", "FIRST_SUPERUSER"):
        os.environ.setdefault(setting, "not-used-by-this-script-" + "x" * 16)
    for setting in ("FIRST_SUPERUSER_PASSWORD", "POSTGRES_HOST", "POSTGRES_USER"):
        os.environ.setdefault(setting, "not-used")
    os.environ.setdefault("POSTGRES_PASSWORD", "not-used")
    # The splitter's own small model, never a paid one: dev and the test environment run it so.
    os.environ["CHUNKER_EMBEDDER"] = "model2vec"
    from airweave.domains.sync_pipeline.pipeline.text_builder import (  # noqa: PLC0415
        TextualRepresentationBuilder,
    )
    from airweave.domains.sync_pipeline.processors.chunk_embed import (  # noqa: PLC0415
        ChunkEmbedProcessor,
    )
    from airweave.domains.sync_pipeline.search_context import found_by  # noqa: PLC0415
    from airweave.platform.entities._base import DataSourcesSystemMetadata  # noqa: PLC0415
    from airweave.platform.entities.gooclaim_upload import GooclaimUploadFileEntity  # noqa: PLC0415

    entity = GooclaimUploadFileEntity(
        entity_id=name,
        breadcrumbs=[],
        name=file_name,
        upload_id=name,
        file_name=file_name,
        url=f"gooclaim-upload://eval/{name}.pdf",
        size=len(text),
        file_type="application/pdf",
        mime_type="application/pdf",
        local_path=None,
        data_sources_system_metadata=DataSourcesSystemMetadata(),
    )
    about = TextualRepresentationBuilder().build_metadata_section(entity, "gooclaim_upload")
    entity.textual_representation = f"{about}\n\n# Content\n\n{text}"
    processor = ChunkEmbedProcessor(None, None, None)  # type: ignore[arg-type]
    context: Any = types.SimpleNamespace(logger=types.SimpleNamespace(debug=lambda *_a, **_k: None))
    pieces = await processor._chunk_textual_entities([entity], context)
    return [
        Kept(
            piece.textual_representation or "",
            found_by(piece),
        )
        for piece in pieces
    ]


def by_words(words: str, pieces: Sequence[Kept]) -> list[int]:
    """The pieces by plain keywords (BM25), best first: a stand-in for the search, with no server.

    It knows no meaning and no other language. It shows whether shorter pieces are lost in number.
    """
    asked = set(re.findall(r"\w+", plain(words)))
    scores = _bm25(asked, [piece.found_by for piece in pieces])
    return sorted(range(len(pieces)), key=lambda i: -scores[i])


def _bm25(asked: set[str], texts: Sequence[str]) -> list[float]:
    bags = [Counter(re.findall(r"\w+", plain(text))) for text in texts]
    usual = statistics.mean(sum(bag.values()) for bag in bags) or 1.0
    rare = {
        word: math.log(1 + (len(bags) - n + 0.5) / (n + 0.5))
        for word in asked
        if (n := sum(word in bag for bag in bags))
    }
    return [
        sum(
            weight * bag[word] * 2.2 / (bag[word] + 1.2 * (0.25 + 0.75 * bag.total() / usual))
            for word, weight in rare.items()
        )
        for bag in bags
    ]


def of_pieces(questions: Sequence[Question], pieces: dict[str, list[Kept]]) -> list[Outcome]:
    """Each question with an answer: does one piece hold it, and how long is the shortest?"""
    outcomes = []
    every = [(name, piece) for name, of_one in pieces.items() for piece in of_one]
    for question in questions:
        if question.document not in pieces:
            continue
        sizes = [
            len(p.text)
            for p in pieces[question.document]
            if holds(p.text[:SEEN_ON_A_CALL], question.together)
        ]
        order = by_words(question.words, [piece for _, piece in every])
        at = next(
            (
                place
                for place, i in enumerate(order, 1)
                if every[i][0] == question.document
                and holds(every[i][1].text[:SEEN_ON_A_CALL], question.together)
            ),
            None,
        )
        outcomes.append(Outcome(question, bool(sizes), min(sizes, default=0), by_words=at))
    return outcomes


#: One hit: the document it says it is from, and its words.
Hit = tuple[str, str]
Search = Callable[[str, str], Awaitable[list[Hit]]]


async def of_search(questions: Sequence[Question], search: Search, tier: str) -> list[Outcome]:
    """Ask the library: the fast search gets the question as worded, the full search as asked."""

    async def one(question: Question) -> Outcome:
        async with at_once:
            hits = await search(tier, question.words if tier == "instant" else question.ask)
        at = next(
            (
                i
                for i, (name, text) in enumerate(hits, 1)
                if question.document
                and Path(name).stem == Path(question.file).stem
                and holds(text[:SEEN_ON_A_CALL], question.together)
            ),
            None,
        )
        size = len(hits[at - 1][1]) if at else 0
        return Outcome(question, at is not None, size, at, len(hits))

    at_once = asyncio.Semaphore(4)
    return list(await asyncio.gather(*(one(q) for q in questions)))


def library(address: str, organization: str, collection: str, client: httpx.AsyncClient) -> Search:
    """A search of a running library, as gooclaim-mcp-server sends it."""
    headers = {"X-Organization-ID": organization}
    if key := os.getenv("LIBRARY_KEY"):
        headers["X-API-Key"] = key

    async def search(tier: str, query: str) -> list[Hit]:
        answer = await client.post(
            f"{address.rstrip('/')}/collections/{collection}/search/{tier}",
            json={"query": query, "limit": 10},
            headers=headers,
        )
        answer.raise_for_status()
        return [
            (hit.get("name") or "", hit.get("textual_representation") or "")
            for hit in answer.json()["results"]
        ]

    return search


def report(title: str, outcomes: Sequence[Outcome], kinds: dict[str, dict[str, str]]) -> str:
    """The numbers by kind of document, then every question that failed."""
    answered = [o for o in outcomes if o.question.document]
    good: Counter[str] = Counter()
    asked: Counter[str] = Counter()
    for outcome in answered:
        kind = kinds[outcome.question.document or ""]["kind"]
        asked[kind] += 1
        good[kind] += _good(outcome)
    lines = [f"== {title}: {sum(good.values())} of {len(answered)}"]
    for kind in sorted(asked):
        sizes = [
            o.size for o in answered if o.whole and kinds[o.question.document or ""]["kind"] == kind
        ]
        # Shorter is better at the same score: less that nobody asked for beside the answer.
        length = f", the piece {int(statistics.median(sizes))} characters" if sizes else ""
        lines.append(f"   {kind:10} {good[kind]:3} of {asked[kind]}{length}")
    if any(o.by_words for o in answered):
        early = sum((o.by_words or FIRST + 1) <= FIRST for o in answered)
        lines.append(f"   by keywords alone, among all pieces: in the first {FIRST} for {early}")
    lines += [f"   NOT {o.question.id}: {_why(o)}" for o in answered if not _good(o)]
    if nothing := [o for o in outcomes if not o.question.document]:
        empty = sum(o.hits == 0 for o in nothing)
        lines.append(
            f"   no document answers {len(nothing)} of them: {empty} came back with nothing"
        )
    return "\n".join(lines)


def _good(outcome: Outcome) -> bool:
    return outcome.whole and (outcome.at is None or outcome.at <= FIRST)


def _why(outcome: Outcome) -> str:
    if outcome.at:
        return f"found at place {outcome.at}"
    return "no piece holds all of: " + " + ".join(outcome.question.together)


async def _pieces(folder: Path) -> str:
    kinds, questions = load()
    if missing := [name for name in kinds if not (folder / f"{name}.md").is_file()]:
        raise SystemExit(f"{folder} lacks: {', '.join(missing)}")
    for name, document in kinds.items():
        text = (folder / f"{name}.md").read_bytes()
        if hashlib.sha256(text).hexdigest() != document["sha256"]:
            raise SystemExit(f"{name}.md is not the text these questions were written on")
    pieces = {
        name: await cut(name, (folder / f"{name}.md").read_text(encoding="utf-8"), kind["file"])
        for name, kind in kinds.items()
    }
    count = ", ".join(f"{name} {len(p)}" for name, p in pieces.items())
    return report("one piece holds the answer", of_pieces(questions, pieces), kinds) + (
        f"\n   pieces: {count}"
    )


async def _search(args: argparse.Namespace) -> str:
    kinds, questions = load()
    async with httpx.AsyncClient(timeout=90.0) as client:
        search = library(args.library, args.organization, args.collection, client)
        # One first: a gateway that was quiet counts calls that arrive together several times.
        await search("instant", questions[0].words)
        fast = await of_search(questions, search, "instant")
        full = await of_search(questions, search, "classic")
    return "\n".join(
        (
            report(f"fast search, first {FIRST}", fast, kinds),
            report(f"full search, first {FIRST}", full, kinds),
        )
    )


def main() -> None:
    """Run one of the two and print it."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ways = parser.add_subparsers(dest="way", required=True)
    pieces = ways.add_parser("pieces")
    pieces.add_argument("--documents", type=Path, required=True)
    search = ways.add_parser("search")
    for name in ("library", "organization", "collection"):
        search.add_argument(f"--{name}", required=True)
    args = parser.parse_args()
    said = asyncio.run(_pieces(args.documents) if args.way == "pieces" else _search(args))
    sys.stdout.write(said + "\n")


if __name__ == "__main__":
    main()
