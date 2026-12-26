"""Gooclaim (T561): a library is read again, for its reader has changed and its files have not.

    POST /admin/syncs/{sync_id}/read-again      a platform admin only

A sync leaves a file alone while its hash is the one saved. Here every document of the library gets
the mark "read again" (``sync_pipeline/entity/read_again.py``) in place of its hash, and an ordinary
sync is started. So nothing in the pipeline is special about such a run: a document answers from its
old text until the new one is there whole, and what a run that broke left over, the next sync does.

Not ``skip_hash_comparison``: it writes beside what is there, and where the new text has fewer
pieces, the last pieces of the old one go on answering.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import UUID

from fastapi import Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from airweave.api import deps
from airweave.api.context import ApiContext
from airweave.api.deps import Inject
from airweave.api.router import TrailingSlashRouter
from airweave.api.v1.endpoints.admin import _require_admin, resync_with_execution_config
from airweave.core.shared_models import SyncJobStatus
from airweave.domains.sync_pipeline.config import SyncConfig
from airweave.domains.sync_pipeline.config.base import CursorConfig
from airweave.domains.sync_pipeline.entity.read_again import Mark, is_marked
from airweave.domains.temporal.protocols import TemporalWorkflowServiceProtocol
from airweave.models.collection import Collection
from airweave.models.entity import Entity
from airweave.models.source_connection import SourceConnection
from airweave.models.sync_job import SyncJob
from airweave.platform.destinations.vespa.client import VespaClient

router = TrailingSlashRouter()

_RUNNING = (SyncJobStatus.PENDING, SyncJobStatus.RUNNING, SyncJobStatus.CANCELLING)
#: Questions to Vespa open at the same time.
_AT_ONCE = 8


class ReadAgainStarted(BaseModel):
    """What was started."""

    sync_job_id: UUID
    #: documents that will be read again
    documents: int
    #: of those marked now, how many the library holds no text of today
    without_text: int


@router.post("/syncs/{sync_id}/read-again", response_model=ReadAgainStarted)
async def read_library_again(
    *,
    sync_id: UUID,
    db: AsyncSession = Depends(deps.get_db),
    ctx: ApiContext = Depends(deps.get_context),
    temporal_workflow_service: TemporalWorkflowServiceProtocol = Inject(
        TemporalWorkflowServiceProtocol
    ),
) -> ReadAgainStarted:
    """Read every document of one library again, and replace each when its new text is there."""
    _require_admin(ctx)
    collection_id = await _collection_of(db, sync_id)
    running = await db.scalar(
        select(SyncJob.id).where(SyncJob.sync_id == sync_id, SyncJob.status.in_(_RUNNING)).limit(1)
    )
    if running is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A sync of this library is running.")

    found = await db.execute(
        select(Entity.id, Entity.entity_id, Entity.hash).where(Entity.sync_id == sync_id)
    )
    every = found.all()
    rows = [row for row in every if not is_marked(row.hash)]
    # asked before anything is marked: without Vespa nothing is begun
    held = await _held({row.entity_id for row in rows}, collection_id)
    today = datetime.now(timezone.utc).date()
    for row in rows:
        mark = Mark(today, 0, 0 if row.entity_id in held else None, row.hash)
        # not over what another sync has saved meanwhile
        same = (Entity.id == row.id, Entity.hash == row.hash)
        await db.execute(update(Entity).where(*same).values(hash=str(mark)))
    await db.commit()

    try:
        job = await resync_with_execution_config(
            db=db,
            sync_id=sync_id,
            ctx=ctx,
            # a source that sends only what changed must send all of it
            execution_config=SyncConfig(cursor=CursorConfig(skip_load=True)),
            force_full_sync=False,
            tags=["read-again"],
            temporal_workflow_service=temporal_workflow_service,
        )
    except HTTPException as refused:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="The library is marked, but another sync began first: the next reads it again.",
        ) from refused
    ctx.logger.info(f"Library of sync {sync_id} is read again: {len(every)} documents")
    return ReadAgainStarted(
        sync_job_id=job.id,
        documents=len(every),
        without_text=sum(1 for row in rows if row.entity_id not in held),
    )


async def _collection_of(db: AsyncSession, sync_id: UUID) -> UUID:
    found = await db.scalar(
        select(Collection.id)
        .join(SourceConnection, SourceConnection.readable_collection_id == Collection.readable_id)
        .where(SourceConnection.sync_id == sync_id)
    )
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="There is no library of this sync.")
    return found


async def _held(entity_ids: set[str], collection_id: UUID) -> set[str]:
    """Those of which the library holds any text.

    A saved hash does not say so: it is also saved for a document that was refused.
    """
    client = await VespaClient.connect()
    turn = asyncio.Semaphore(_AT_ONCE)

    async def has_text(entity_id: str) -> bool:
        async with turn:
            return await client.holds(entity_id, collection_id)

    try:
        ids = sorted(entity_ids)
        answers = await asyncio.gather(*(has_text(i) for i in ids))
    finally:
        await client.close()
    return {entity_id for entity_id, yes in zip(ids, answers, strict=True) if yes}
