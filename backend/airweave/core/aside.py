"""Gooclaim: opening somebody's file in a process of its own, with a time and a memory limit.

A PDF of 2 KB can keep its library busy for minutes and fill gigabytes, and nothing stops a call
into such a library but the end of the process it runs in. In the event loop it stops every answer
of this backend, every tenant's search with it (🔴 one upload did, for a minute, 2026-12-27); a
thread cannot be stopped, and PyMuPDF does not support threads.

The same way as gooclaim-upload's `aside.py` and gooclaim-common-data-extraction (its ADR-006).
It is no sandbox: the process has this one's rights.
"""

from __future__ import annotations

import os
import resource
import sys
from typing import Callable, TypeVar

import anyio
from anyio import BrokenWorkerProcess, CapacityLimiter, to_process

Answer = TypeVar("Answer")

#: Files opened at once; the rest wait their turn, but not long: a request waits with them.
_AT_ONCE = 2
_TURN_WITHIN = 10.0
#: The most memory one may take, as in gooclaim-common-data-extraction. Held to on Linux.
_MOST_MEMORY = 900 * 1024 * 1024

_turns: CapacityLimiter | None = None
_processes: CapacityLimiter | None = None  # anyio's own would be the number of processors


class NotOpened(Exception):
    """No turn came, or the file took too long or ended the process that opened it."""


async def run(within: float, work: Callable[..., Answer], *args: object) -> Answer:
    """`work(*args)` in another process: a function of a module that is quick to import.

    What it raises is raised here; ``NotOpened`` after `within` seconds, a crash or the memory.
    Waiting for a turn is not counted against the file, nor, but for a rare race, a process's start.
    """
    global _turns, _processes
    if _turns is None or _processes is None:
        _turns, _processes = CapacityLimiter(_AT_ONCE), CapacityLimiter(_AT_ONCE)
    try:
        with anyio.fail_after(_TURN_WITHIN):
            await _turns.acquire()
    except TimeoutError:
        raise NotOpened("no turn") from None
    try:
        # 🔴 The process is started first, by itself: anyio forgets one whose start is cut off, and
        # it would stay until the backend ends (review). Another task can still take this one.
        await to_process.run_sync(os.getpid, limiter=_processes)
        with anyio.fail_after(within):
            return await to_process.run_sync(
                _held, work, args, cancellable=True, limiter=_processes
            )
    except (TimeoutError, MemoryError, BrokenWorkerProcess) as e:
        raise NotOpened(type(e).__name__) from None
    finally:
        _turns.release()


def _held(work: Callable[..., Answer], args: tuple[object, ...]) -> Answer:
    if sys.platform == "linux":  # macOS has no such limit
        resource.setrlimit(resource.RLIMIT_DATA, (_MOST_MEMORY, _MOST_MEMORY))
    return work(*args)
