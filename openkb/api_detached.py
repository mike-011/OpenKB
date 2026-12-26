"""Event streams whose work goes on when the client has gone."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from functools import wraps
from typing import ParamSpec

P = ParamSpec("P")

# The event loop keeps only weak references to tasks, so hold them here.
_running: set[asyncio.Task[None]] = set()


def detached_stream(
    source: Callable[P, AsyncIterator[str]],
) -> Callable[P, AsyncIterator[str]]:
    """Run the generator *source* in its own task, started by the call itself.

    The caller gets an iterator that only reads the events. When the client
    leaves, that reader is cancelled, or never started; the work is not.
    """

    @wraps(source)
    def start(*args: P.args, **kwargs: P.kwargs) -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def work() -> None:
            try:
                async for event in source(*args, **kwargs):
                    queue.put_nowait(event)
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(work())
        _running.add(task)
        task.add_done_callback(_running.discard)

        async def read() -> AsyncIterator[str]:
            while (event := await queue.get()) is not None:
                yield event

        return read()

    return start
