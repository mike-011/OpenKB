"""Threads for work that takes the lock of a knowledge base (#732)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from pathlib import Path
from typing import Concatenate, ParamSpec, TypeVar

P = ParamSpec("P")
T = TypeVar("T")

# More would only wait for each other: the lock lets one of them work at a time.
THREADS_PER_KB = 1

_pools: dict[Path, ThreadPoolExecutor] = {}


async def run_for_kb(
    function: Callable[Concatenate[Path, P], T], kb_dir: Path, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run ``function(kb_dir, ...)``, which waits for the lock of ``kb_dir``, in a thread.

    Not in the shared pool of ``run_in_threadpool``: every request needs that
    one, and the waiting ones would use it up. Each knowledge base has a thread
    of its own; the other requests for it wait in order and without a thread.

    The work is done even if the caller is cancelled while it waits.
    """
    if kb_dir not in _pools:
        _pools[kb_dir] = ThreadPoolExecutor(THREADS_PER_KB, thread_name_prefix="openkb-kb")
    work = partial(copy_context().run, partial(function, kb_dir, *args, **kwargs))
    return await asyncio.shield(asyncio.get_running_loop().run_in_executor(_pools[kb_dir], work))
