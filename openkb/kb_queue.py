"""Threads for work that takes the lock of a knowledge base (#732)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from pathlib import Path
from typing import Concatenate, ParamSpec, TypeVar

P = ParamSpec("P")
T = TypeVar("T")

# More would only wait for each other: the lock lets one of them work at a time.
THREADS_PER_KB = 1

_pools: dict[Path, ThreadPoolExecutor] = {}
# A sync of a cloud source downloads for a long time and takes the lock only
# to add each file, so it must not use the thread of the other changes (#737).
_sync_pools: dict[Path, ThreadPoolExecutor] = {}


class QueueTimeoutError(TimeoutError):
    """The work did not get its turn in time. It was not run and will not be."""


def _submit(
    pools: dict[Path, ThreadPoolExecutor], kb_dir: Path, work: Callable[[], T]
) -> Future[T]:
    if kb_dir not in pools:
        pools[kb_dir] = ThreadPoolExecutor(THREADS_PER_KB, thread_name_prefix="openkb-kb")
    return pools[kb_dir].submit(copy_context().run, work)


async def run_for_kb(
    function: Callable[Concatenate[Path, P], T], kb_dir: Path, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run ``function(kb_dir, ...)``, which waits for the lock of ``kb_dir``, in a thread.

    Not in the shared pool of ``run_in_threadpool``: every request needs that
    one, and the waiting ones would use it up. Each knowledge base has a thread
    of its own; the other requests for it wait in order and without a thread.

    The work is done even if the caller is cancelled while it waits.
    """
    job = _submit(_pools, kb_dir, partial(function, kb_dir, *args, **kwargs))
    return await asyncio.shield(asyncio.wrap_future(job))


async def run_for_kb_within(
    seconds: float,
    function: Callable[Concatenate[Path, P], T],
    kb_dir: Path,
    *args: P.args,
    **kwargs: P.kwargs,
) -> T:
    """``run_for_kb`` that gives up if the work has not started after ``seconds``.

    For work with a time limit of its own on the lock: that limit counts only
    from the start, so behind other work the caller would wait without any.
    """
    job = _submit(_pools, kb_dir, partial(function, kb_dir, *args, **kwargs))
    waiter = asyncio.wrap_future(job)
    done, _ = await asyncio.wait({waiter}, timeout=seconds)
    if not done and job.cancel():  # cancel() fails once the work has started
        raise QueueTimeoutError("the work did not get its turn in time")
    return await asyncio.shield(waiter)


async def run_sync_for_kb(
    function: Callable[Concatenate[Path, P], T], kb_dir: Path, *args: P.args, **kwargs: P.kwargs
) -> T:
    """``run_for_kb`` for a sync of cloud sources, in a second thread of ``kb_dir``."""
    job = _submit(_sync_pools, kb_dir, partial(function, kb_dir, *args, **kwargs))
    return await asyncio.shield(asyncio.wrap_future(job))
