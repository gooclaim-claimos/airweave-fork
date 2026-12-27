"""Gooclaim (T531): the text of a document's first pages, for the product number printed there.

Quick to import: it runs in a process of its own (`core/aside.py`).
"""

from __future__ import annotations

from pathlib import Path

from airweave.core import aside

#: How much of a document is read for its UIN — it is printed on the first pages.
FIRST_PAGES = 2
#: Of a text file, and of each page: a real one has a few thousand.
_TEXT_CHARS = 20_000
_TEXT_EXTENSIONS = frozenset({".txt", ".md", ".html", ".htm", ".csv", ".json"})
#: Seconds. Two real pages take well under one.
_WITHIN = 10.0


async def first_pages_text(path: Path) -> str:
    """The text of the document's first pages, or "" when it cannot be read here.

    A scanned page has no text layer and Word files are read at sync time. Never raises: an
    unreadable file is simply not labelled for the tenant.
    """
    if path.suffix.lower() not in _TEXT_EXTENSIONS | {".pdf"}:
        return ""
    try:
        return await aside.run(_WITHIN, _read, str(path))
    except Exception as e:  # by its kind: a library's own words quote the document
        from airweave.core.logging import logger  # noqa: PLC0415 - the other process needs none

        why = str(e) if isinstance(e, aside.NotOpened) else type(e).__name__
        logger.warning(f"[Upload] first pages not read: {why}")
        return ""


def _read(path: str) -> str:
    if not path.lower().endswith(".pdf"):
        with open(path, encoding="utf-8", errors="ignore") as file:
            return file.read(_TEXT_CHARS)
    import fitz  # PyMuPDF  # noqa: PLC0415

    with fitz.open(path) as document:
        pages = range(min(FIRST_PAGES, len(document)))
        return "\n".join(document[page].get_text()[:_TEXT_CHARS] for page in pages)
