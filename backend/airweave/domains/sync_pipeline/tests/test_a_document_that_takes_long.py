"""Gooclaim (T561): a document may be read for hours, fail, or come with pages missing.

It must not leave the library meanwhile, be taken for done, or have its sync ended as stuck.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from airweave.domains.converters.protocols import ReadAgain
from airweave.domains.sync_pipeline import orchestrator as module
from airweave.domains.sync_pipeline.contexts.runtime import SyncRuntime
from airweave.domains.sync_pipeline.entity.actions import (
    EntityActionBatch,
    EntityInsertAction,
    EntityUpdateAction,
)
from airweave.domains.sync_pipeline.entity.handlers.destination import DestinationHandler
from airweave.domains.sync_pipeline.exceptions import SyncFailureError
from airweave.domains.sync_pipeline.orchestrator import SyncOrchestrator
from airweave.domains.sync_pipeline.pipeline.text_builder import TextualRepresentationBuilder


class Entity:
    def __init__(self, entity_id: str) -> None:
        self.entity_id = entity_id
        self.data_sources_system_metadata = SimpleNamespace(
            hash=f"hash-{entity_id}", original_entity_id=entity_id
        )
        self.textual_representation = ""

    def model_copy(self, deep: bool) -> "Entity":
        return Entity(self.entity_id)


class Library:
    """A destination that writes down what is done to it, in order."""

    soft_fail = False

    def __init__(self) -> None:
        self.done: list[tuple[str, list[str]]] = []

    async def bulk_insert(self, entities: list[Entity]) -> None:
        self.done.append(("insert", [e.entity_id for e in entities]))

    async def bulk_delete_by_parent_ids(self, ids: list[str], sync_id: Any) -> None:
        self.done.append(("delete", list(ids)))


class Processor:
    """Reads as told: text for an entity, "" when it could not be read, or an error."""

    def __init__(self, library: Library, read: dict[str, Any]) -> None:
        self.library, self.read = library, read

    async def process(self, entities: list[Entity], ctx: Any, runtime: SyncRuntime) -> list[Entity]:
        self.library.done.append(("read", [e.entity_id for e in entities]))
        registry = MagicMock()
        texts = {e.entity_id: self.read[e.entity_id] for e in entities}
        for text in texts.values():
            if isinstance(text, Exception):
                raise text
        converter = SimpleNamespace(convert_batch=AsyncMock(return_value=texts))
        pairs = [(e, e.entity_id) for e in entities]
        dropped = await TextualRepresentationBuilder(registry)._convert_partitions(
            {converter_key(converter): pairs}, ctx, runtime
        )
        return [e for e in entities if e not in dropped]


def converter_key(converter: Any) -> Any:
    class Key:
        convert_batch = converter.convert_batch
        MAY_TAKE_HOURS = True

    return Key()


def runtime() -> SyncRuntime:
    return SyncRuntime(source=MagicMock(), entity_tracker=MagicMock())


TODAY = datetime.now(timezone.utc).date()


def mark(missing: object, entity_id: str = "a", days_ago: int = 0, tries: int = 1) -> str:
    return f"read-again:{TODAY - timedelta(days=days_ago)}:{tries}:{missing}:hash-{entity_id}"


def batch(
    inserts: list[str] = [],  # noqa: B006
    updates: list[str] = [],  # noqa: B006
    saved: dict[str, str] = {},  # noqa: B006
) -> EntityActionBatch:
    def action(kind: Any, entity_id: str) -> Any:
        made = MagicMock(spec=kind)
        made.entity_id, made.entity = entity_id, Entity(entity_id)
        made.entity_definition_short_name = "Pdf"
        return made

    return EntityActionBatch(
        inserts=[action(EntityInsertAction, i) for i in inserts],
        updates=[action(EntityUpdateAction, i) for i in updates],
        existing_map={(i, "Pdf"): SimpleNamespace(hash=h) for i, h in saved.items()},
    )


async def handled(read: dict[str, Any], work: EntityActionBatch) -> tuple[Library, SyncRuntime]:
    library, state = Library(), runtime()
    handler = DestinationHandler([library], processor=Processor(library, read))  # type: ignore
    await handler.handle_batch(work, MagicMock(), state)
    return library, state


def hashes(work: EntityActionBatch) -> list[str]:
    return [a.entity.data_sources_system_metadata.hash for a in [*work.inserts, *work.updates]]


async def test_the_old_version_goes_only_when_the_new_one_is_ready() -> None:
    library, _ = await handled({"a": "new"}, batch(updates=["a"]))
    assert library.done == [("read", ["a"]), ("delete", ["a"]), ("insert", ["a"])]


async def test_a_read_that_fails_leaves_the_old_version_where_it_is() -> None:
    library = Library()
    processor = Processor(library, {"a": SyncFailureError("the service is away")})
    handler = DestinationHandler([library], processor=processor)  # type: ignore
    with pytest.raises(SyncFailureError):
        await handler.handle_batch(batch(updates=["a"]), MagicMock(), runtime())
    assert library.done == [("read", ["a"])]


async def test_what_was_not_read_keeps_its_old_version_and_is_read_again() -> None:
    work = batch(inserts=["new"], updates=["a", "b"])
    library, state = await handled({"a": ReadAgain(""), "b": "text", "new": ReadAgain("")}, work)
    assert library.done[1:] == [("delete", ["b"]), ("insert", ["b"])]
    assert hashes(work) == [mark("all", "new"), mark("all"), "hash-b"]
    assert state.long_conversions == 0


async def test_a_document_with_pages_missing_is_used_and_read_again() -> None:
    work = batch(updates=["a"])
    library, _ = await handled({"a": ReadAgain.with_missing("one page of two", 1)}, work)
    assert library.done[1:] == [("delete", ["a"]), ("insert", ["a"])]
    assert hashes(work) == [mark(1)]


async def test_a_document_that_cannot_be_read_is_done_with() -> None:
    """Its file is not asked for again until it changes, and the old text is not its text."""
    work = batch(updates=["a"])
    library, _ = await handled({"a": None}, work)
    assert library.done[1:] == [("delete", ["a"])]
    assert hashes(work) == ["hash-a"]


async def test_a_sync_says_it_is_alive_only_while_documents_are_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "_ALIVE_EVERY_SECONDS", 0.01)
    state = runtime()
    said = AsyncMock(side_effect=[RuntimeError("redis is away"), *[None] * 1000])
    sync: Any = SimpleNamespace(
        runtime=state, _publish_acl_heartbeat=said, sync_context=MagicMock()
    )
    alive = asyncio.create_task(SyncOrchestrator._say_it_is_alive(sync))
    await asyncio.sleep(0.05)
    assert said.await_count == 0
    state.long_conversions = 1
    await asyncio.sleep(0.05)
    assert said.await_count >= 2, "one that could not be sent does not end it"
    alive.cancel()


@pytest.mark.parametrize(
    ("held", "now", "done", "saved"),
    [
        (3, 9, [], 3),  # worse: the better one stays
        (3, 3, [], 3),  # no better: not written again
        (3, 1, ["delete", "insert"], 1),  # better: it takes its place
        ("all", 9, ["delete", "insert"], 9),  # better than nothing
    ],
)
async def test_a_second_reading_takes_the_place_of_the_first_only_when_it_is_better(
    held: object, now: int, done: list[str], saved: object
) -> None:
    work = batch(updates=["a"], saved={"a": mark(held, days_ago=2)})
    library, _ = await handled({"a": ReadAgain.with_missing("text", now)}, work)
    assert [what for what, _ in library.done[1:]] == done
    assert hashes(work) == [mark(saved, days_ago=2, tries=2)], "the first day stays"


async def test_another_version_of_the_file_takes_the_place_of_the_first_whatever_is_missing() -> (
    None
):
    work = batch(updates=["a"], saved={"a": mark(1, "of-another-version")})
    library, _ = await handled({"a": ReadAgain.with_missing("text", 9)}, work)
    assert [what for what, _ in library.done[1:]] == ["delete", "insert"]
    assert hashes(work) == [mark(9)]


@pytest.mark.parametrize("read", [ReadAgain(""), ReadAgain.with_missing("text", 1)])
@pytest.mark.parametrize(
    ("days", "tries", "given_up"), [(7, 4, True), (40, 1, False), (6, 100, False)]
)
async def test_when_a_document_is_given_up(
    read: ReadAgain, days: int, tries: int, given_up: bool
) -> None:
    """A page nobody can ever read is not paid for in every sync for ever."""
    work = batch(updates=["a"], saved={"a": mark(1, days_ago=days, tries=tries)})
    await handled({"a": read}, work)
    expected = "hash-a" if given_up else mark(1, days_ago=days, tries=tries + 1)
    assert hashes(work) == [expected]


async def test_a_second_reading_that_is_refused_does_not_empty_the_library() -> None:
    """A person stopped it: what the first one gave is still the document's text."""
    work = batch(updates=["a"], saved={"a": mark(1)})
    library, _ = await handled({"a": None}, work)
    assert library.done[1:] == []
    assert hashes(work) == ["hash-a"], "and it is not read again"


@pytest.mark.parametrize(
    ("held", "read", "done", "saved"),
    [
        (0, "text", ["delete", "insert"], "hash-a"),  # whole: it takes the old one's place
        (0, ReadAgain.with_missing("text", 2), [], mark(0)),  # not whole: the old one stays
        (0, ReadAgain(""), [], mark(0)),  # the reader is away: the same, and tried again
        (0, None, [], "hash-a"),  # refused: the old text is all there will be
        ("all", ReadAgain.with_missing("text", 2), ["delete", "insert"], mark(2)),
    ],
)
async def test_a_library_read_again_only_gets_better(
    held: object, read: Any, done: list[str], saved: str
) -> None:
    """The mark that ``endpoints/read_again.py`` leaves: the reader changed, not the file."""
    work = batch(updates=["a"], saved={"a": mark(held, tries=0)})
    library, _ = await handled({"a": read}, work)
    assert [what for what, _ in library.done[1:]] == done
    assert hashes(work) == [saved]


@pytest.mark.parametrize(("holds", "done"), [(True, []), (False, ["delete", "insert"])])
async def test_a_part_is_taken_when_the_library_lost_the_document(
    holds: bool, done: list[str]
) -> None:
    """A sync broke between the delete and the insert: the mark still says it is held whole."""
    work = batch(updates=["a"], saved={"a": mark(0)})
    library = Library()
    library.holds = AsyncMock(return_value=holds)  # type: ignore[attr-defined]
    read = Processor(library, {"a": ReadAgain.with_missing("text", 2)})
    await DestinationHandler([library], processor=read).handle_batch(work, MagicMock(), runtime())  # type: ignore
    assert [what for what, _ in library.done[1:]] == done
    assert hashes(work) == [mark(0 if holds else 2, tries=2)]


async def test_a_mark_that_is_not_ours_does_not_stop_a_sync() -> None:
    work = batch(updates=["a"], saved={"a": "read-again:x:y:z:hash-a"})
    library, _ = await handled({"a": "text"}, work)
    assert [what for what, _ in library.done[1:]] == ["delete", "insert"]


async def test_a_converter_that_should_be_quick_is_not_spoken_for() -> None:
    """One that hangs is found by the stall detector, as before."""
    state, seen = runtime(), []

    class Quick:
        async def convert_batch(self, keys: list[str]) -> dict[str, str]:
            seen.append(state.long_conversions)
            return dict.fromkeys(keys, "text")

    builder = TextualRepresentationBuilder(MagicMock())
    await builder._convert_partitions({Quick(): [(Entity("a"), "a")]}, MagicMock(), state)
    assert seen == [0]
