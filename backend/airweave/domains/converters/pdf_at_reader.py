"""Gooclaim: PDFs through gooclaim-common-data-extraction (``domains/document_reading``)."""

from __future__ import annotations

import asyncio
import os
from typing import Dict, List, Optional

import aiofiles

from airweave.core.gateway_tenant import current_gateway_tenant
from airweave.core.logging import logger
from airweave.domains.converters._base import BaseTextConverter
from airweave.domains.converters.protocols import ReadAgain
from airweave.domains.document_reading.client import (
    DocumentNotFinished,
    DocumentReader,
    DocumentRefused,
    ReaderUnavailable,
)
from airweave.domains.sync_pipeline.exceptions import SyncFailureError

#: The largest file the service takes.
_LARGEST = 50 * 1024 * 1024
#: How long upstream's converter may take for one file, in seconds: this converter speaks for
#: itself to the stall detector (``MAY_TAKE_HOURS``), so it must end by itself.
_UPSTREAM_WITHIN = 3600.0
#: Refused for what the file is, not for what is in it: upstream's converter may still read it.
_FOR_UPSTREAM = frozenset({"too_large", "not_a_pdf"})


class PdfAtReaderConverter(BaseTextConverter):
    """Takes the place of ``PdfConverter`` when the reading service is configured.

    What becomes of a document is told apart:

    - read: its text; ``ReadAgain`` when pages are missing;
    - too large for the service, or no PDF: upstream's converter reads it, as before;
    - cannot be read, or stopped by a person: skipped, until the file changes;
    - could not be read now: skipped, and read again by the next sync (an empty ``ReadAgain``);
    - the service is away: the sync fails, so that it is seen, rather than ending as a success
      with a tenant's documents left out.
    """

    MAY_TAKE_HOURS = True

    def __init__(self, reader: DocumentReader, upstream: BaseTextConverter) -> None:
        """Hold the reader, shared by every sync of the process, and upstream's converter."""
        self._reader = reader
        self._upstream = upstream

    async def convert_batch(self, file_paths: List[str]) -> Dict[str, Optional[str]]:
        """Read every file, side by side."""
        tenant_id = current_gateway_tenant()
        if tenant_id is None:
            raise SyncFailureError("a document is read for a tenant, and none is set")
        try:
            async with asyncio.TaskGroup() as group:
                tasks = {p: group.create_task(self._read(p, tenant_id)) for p in file_paths}
        except ExceptionGroup as errors:
            first = errors.exceptions[0]
            if isinstance(first, ReaderUnavailable):
                raise SyncFailureError(f"document reading: {first}") from None
            raise first from None
        return {path: task.result() for path, task in tasks.items()}

    async def _read(self, path: str, tenant_id: str) -> Optional[str]:
        """One file. Whatever is wrong with it leaves the others of the batch alone."""
        try:
            return await self._read_or_raise(path, tenant_id)
        except (ReaderUnavailable, SyncFailureError):
            raise
        except DocumentNotFinished as exc:
            why = str(exc)
        except Exception as exc:  # the kind only: an error's words can name the file
            why = type(exc).__name__
        logger.error(f"[DocumentReading] a document is left for the next sync: {why}")
        return ReadAgain("")

    async def _read_or_raise(self, path: str, tenant_id: str) -> Optional[str]:
        async def load() -> bytes:
            async with aiofiles.open(path, "rb") as file:
                return await file.read()

        try:
            if os.path.getsize(path) > _LARGEST:
                raise DocumentRefused("too_large")
            text = await self._reader.read(load, tenant_id)
        except DocumentRefused as exc:
            if exc.reason in _FOR_UPSTREAM:
                async with asyncio.timeout(_UPSTREAM_WITHIN):
                    return (await self._upstream.convert_batch([path])).get(path)
            logger.warning(f"[DocumentReading] a document is skipped: {exc.reason}")
            return None
        if not text.markdown.strip():  # page breaks alone are no text
            return ReadAgain("") if text.pages_missing else None
        if text.pages_missing:
            return ReadAgain.with_missing(text.markdown, text.pages_missing)
        return text.markdown
