"""Sync runtime — per-sync mutable state.

Separated from SyncContext (frozen data) so that context is pure data
and runtime holds only per-sync mutable state.

Stateless app-scoped services (event_bus, usage_checker, embedders)
are injected directly into their consumers via constructor DI.
"""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, List, Optional, Set

if TYPE_CHECKING:
    from airweave.domains.sync_pipeline.pipeline.entity_tracker import EntityTracker
    from airweave.domains.syncs.cursors.cursor import SyncCursor
    from airweave.platform.destinations._base import BaseDestination
    from airweave.platform.sources._base import BaseSource


@dataclass
class SyncRuntime:
    """Per-sync mutable state.

    Built by SyncFactory alongside SyncContext.
    Contains only per-sync stateful objects — stateless singletons
    (event_bus, usage_checker, embedders) are DI'd directly into consumers.
    """

    source: "BaseSource"
    entity_tracker: "EntityTracker"
    cursor: Optional["SyncCursor"] = None
    destinations: List["BaseDestination"] = field(default_factory=list)
    # Gooclaim (T561): entities the next sync reads again though their file has not changed,
    # by id. ``unread``: nothing of them was read now, so what the library holds of an earlier
    # version stays. ``incomplete``: read, with parts missing.
    unread: Set[str] = field(default_factory=set)
    incomplete: Set[str] = field(default_factory=set)
    # How many batches are being converted now. A document may be read for hours, and the
    # stall detector is told so meanwhile (``SyncOrchestrator._say_it_is_alive``).
    batches_converting: int = 0
