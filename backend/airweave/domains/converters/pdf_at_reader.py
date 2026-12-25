"""Gooclaim: PDFs through gooclaim-common-data-extraction (``domains/document_reading``)."""

from __future__ import annotations

import asyncio
from typing import Dict, List, Optional

import aiofiles

from airweave.core.gateway_tenant import current_gateway_tenant
from airweave.core.logging import logger
from airweave.domains.converters._base import BaseTextConverter, HybridDocumentConverter
from airweave.domains.document_reading.client import (
    DocumentReader,
    DocumentRefused,
    ReaderUnavailable,
)
from airweave.domains.sync_pipeline.exceptions import SyncFailureError


class PdfAtReaderConverter(BaseTextConverter):
    """Takes the place of ``PdfConverter`` when the reading service is configured.

    A document that cannot be read is skipped, as any converter's. A service that is away
    fails the sync, so that it is seen and run again: skipping would leave a tenant's documents
    out of its library and call the sync a success.
    """

    def __init__(self, reader: DocumentReader) -> None:
        """Hold the reader; it is shared by every sync of the process."""
        self._reader = reader

    async def convert_batch(self, file_paths: List[str]) -> Dict[str, Optional[str]]:
        """Read every file, side by side. ``None`` for one that cannot be read."""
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
        async def load() -> bytes:
            async with aiofiles.open(path, "rb") as file:
                return await file.read()

        try:
            markdown = await self._reader.read(load, tenant_id)
        except DocumentRefused as exc:
            if exc.reason == "not_a_pdf":  # plain text under a PDF's name, as before
                return HybridDocumentConverter._try_read_as_text(path)
            logger.warning(f"[DocumentReading] a document is skipped: {exc.reason}")
            return None
        except OSError as exc:  # its file is gone: the others of the batch are read
            logger.warning(f"[DocumentReading] a file could not be opened: {type(exc).__name__}")
            return None
        # page breaks alone are no text
        return markdown if markdown.strip() else None
