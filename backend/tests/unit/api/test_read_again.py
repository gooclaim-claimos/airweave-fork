"""Gooclaim (T561): a whole library is read again when its reader has changed."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from airweave.api.v1.endpoints import admin
from airweave.api.v1.endpoints import read_again as module

SYNC, COLLECTION = uuid4(), uuid4()
TODAY = datetime.now(timezone.utc).date()


class Database:
    """Answers the three questions in their order, and writes down what is changed."""

    def __init__(self, running: Any = None, collection: Any = COLLECTION) -> None:
        self.saved: dict[Any, str] = {}
        self.committed = 0
        self.scalar = AsyncMock(side_effect=[collection, running])
        self.rows = [
            SimpleNamespace(id=1, entity_id="held", hash="h1"),
            SimpleNamespace(id=2, entity_id="refused once", hash="h2"),
            SimpleNamespace(id=3, entity_id="half", hash=f"read-again:{TODAY}:2:4:h3"),
        ]

    async def execute(self, asked: Any) -> Any:
        if asked.is_update:
            values = asked.compile().params
            assert values["hash_1"] == self.rows[values["id_1"] - 1].hash, "only what was read"
            self.saved[values["id_1"]] = values["hash"]
        return SimpleNamespace(all=lambda: self.rows)

    async def commit(self) -> None:
        self.committed += 1


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    resync = AsyncMock(return_value=SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(module, "resync_with_execution_config", resync)
    monkeypatch.setattr(admin.settings, "EXTERNAL_ORG_ID_PROVISIONING", True)
    return resync


def vespa(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    client = SimpleNamespace(holds=AsyncMock(side_effect=answer), close=AsyncMock())
    monkeypatch.setattr(module.VespaClient, "connect", AsyncMock(return_value=client))


def who(platform_admin: bool = True) -> Any:
    return SimpleNamespace(auth_metadata={"platform_admin": platform_admin}, logger=MagicMock())


async def ask(db: Database, ctx: Any) -> module.ReadAgainStarted:
    return await module.read_library_again(
        sync_id=SYNC,
        db=db,  # type: ignore[arg-type]
        ctx=ctx,
        temporal_workflow_service=MagicMock(),
    )


async def test_every_document_is_marked_by_what_the_library_holds_and_a_sync_starts(
    monkeypatch: pytest.MonkeyPatch, started: AsyncMock
) -> None:
    async def holds(entity_id: str, collection: Any) -> bool:
        assert collection == COLLECTION
        return entity_id == "held"

    vespa(monkeypatch, holds)
    db = Database()
    answer = await ask(db, who())
    assert db.saved == {
        1: f"read-again:{TODAY}:0:0:h1",
        2: f"read-again:{TODAY}:0:all:h2",
    }, "one that is marked already keeps its mark"
    assert db.committed == 1
    assert (answer.documents, answer.without_text) == (3, 1)
    config = started.await_args.kwargs["execution_config"]
    assert config.cursor.skip_load
    assert not config.behavior.skip_hash_comparison, "that one leaves old pieces behind"


async def test_without_vespa_nothing_is_begun(
    monkeypatch: pytest.MonkeyPatch, started: AsyncMock
) -> None:
    vespa(monkeypatch, RuntimeError("away"))
    db = Database()
    with pytest.raises(RuntimeError, match="away"):
        await ask(db, who())
    assert db.saved == {}
    started.assert_not_awaited()


async def test_a_sync_that_began_first_is_said(
    monkeypatch: pytest.MonkeyPatch, started: AsyncMock
) -> None:
    async def holds(*_: Any) -> bool:
        return True

    vespa(monkeypatch, holds)
    started.side_effect = HTTPException(400, "already running")
    db = Database()
    with pytest.raises(HTTPException, match="is marked") as refused:
        await ask(db, who())
    assert (refused.value.status_code, db.committed) == (409, 1)


@pytest.mark.parametrize(
    ("db", "admin", "status"),
    [
        (Database(), False, 403),
        (Database(collection=None), True, 404),
        (Database(running=uuid4()), True, 409),
    ],
)
async def test_who_and_when_not(started: AsyncMock, db: Database, admin: bool, status: int) -> None:
    with pytest.raises(HTTPException) as refused:
        await ask(db, who(admin))
    assert refused.value.status_code == status
    assert db.saved == {}
    started.assert_not_awaited()
