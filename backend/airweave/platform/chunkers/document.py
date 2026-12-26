"""Gooclaim (T560): cuts a document by its form. Its tables by `tables.py`, the rest as before."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from airweave.domains.sync_pipeline.async_helpers import run_in_thread_pool
from airweave.platform.chunkers import tables
from airweave.platform.chunkers._base import BaseChunker
from airweave.platform.chunkers.semantic import SemanticChunker


class DocumentChunker(BaseChunker):
    """The chunker of every document that is not code."""

    def __init__(self, prose: BaseChunker | None = None) -> None:
        """``prose`` cuts the text between the tables; the semantic chunker, unless a test says."""
        self._prose = prose or SemanticChunker()

    async def chunk_batch(self, texts: list[str]) -> list[list[dict[str, Any]]]:
        """Pieces of each text, in its order, with where in the text each one stands."""
        parts = await run_in_thread_pool(lambda: [tables.cut(text) for text in texts])
        # One batch for the prose of all documents, as before.
        prose = [part.text for of_one in parts for part in of_one if not part.is_table]
        cut = iter(await self._prose.chunk_batch(prose) if prose else [])
        return [[chunk for part in of_one for chunk in _chunks(part, cut)] for of_one in parts]


def _chunks(part: tables.Piece, cut: Iterator[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    if part.is_table:
        return [{"text": part.text, "start_index": part.start, "end_index": part.end}]
    return [
        {
            **chunk,
            "start_index": _moved(chunk["start_index"], part.start),
            "end_index": _moved(chunk["end_index"], part.start),
        }
        for chunk in next(cut)
    ]


def _moved(index: int | None, by: int) -> int | None:
    """An unknown place stays unknown: a page is never guessed (`domains/ocr/pages.py`)."""
    return None if index is None else index + by
