"""Gooclaim: opening somebody's file in a process of its own, with a time and a memory limit.

A PDF of 2 KB can keep its library busy for minutes and fill gigabytes, and nothing stops a call
into such a library but the end of the process it runs in. In the event loop it stops every answer
of this backend, every tenant's search with it (🔴 an upload did, for 64 seconds, 2026-12-27); a
thread cannot be stopped, and PyMuPDF does not support threads.

The same way as gooclaim-upload's `aside.py` and gooclaim-common-data-extraction (its ADR-006).
It is no sandbox: the process has this one's rights.
"""

from __future__ import annotations

import resource
import sys
from typing import Callable, TypeVar

import anyio
from anyio import BrokenWorkerProcess, CapacityLimiter, to_process

Answer = TypeVar("Answer")

#: Files opened at once; the rest wait their turn.
_AT_ONCE = 2
#: The most memory one may take, as in gooclaim-common-data-extraction. Held to on Linux.
_MOST_MEMORY = 900 * 1024 * 1024

_limiter: CapacityLimiter | None = None


class NotOpened(Exception):
    """The file took too long, or ended the process that opened it."""


async def run(within: float, work: Callable[..., Answer], *args: object) -> Answer:
    """`work(*args)` in another process: a function of a module that is quick to import.

    What it raises is raised here; ``NotOpened`` after `within` seconds, a crash or the memory.
    """
    global _limiter
    if _limiter is None:
        _limiter = CapacityLimiter(_AT_ONCE)
    async with _limiter:  # waiting for a turn is not counted against the file
        try:
            with anyio.fail_after(within):
                return await to_process.run_sync(_held, work, args, cancellable=True)
        except (TimeoutError, MemoryError, BrokenWorkerProcess) as e:
            raise NotOpened(type(e).__name__) from None


def _held(work: Callable[..., Answer], args: tuple[object, ...]) -> Answer:
    if sys.platform == "linux":  # macOS has no such limit
        resource.setrlimit(resource.RLIMIT_DATA, (_MOST_MEMORY, _MOST_MEMORY))
    return work(*args)
