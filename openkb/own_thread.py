"""Run an event source that blocks outside the event loop of the server (#570)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, suppress
from typing import ParamSpec, TypeVar

P = ParamSpec("P")
T = TypeVar("T")


async def in_own_thread(
    source: Callable[P, AsyncGenerator[T, None]], *args: P.args, **kwargs: P.kwargs
) -> AsyncIterator[T]:
    """Yield the events of ``source(*args, **kwargs)``, which runs in its own thread.

    For a source that waits for the lock of a knowledge base or calls a model
    without ``await``. The thread has an event loop of its own and runs the
    whole source, so a lock is taken and released by the same thread.

    The source goes on only when the next event is asked for. When the caller
    stops early or is cancelled, the source is cancelled at its next ``await``.
    """
    caller = asyncio.get_running_loop()
    events: asyncio.Queue[tuple[T] | BaseException | None] = asyncio.Queue()
    runner = asyncio.Runner(loop_factory=asyncio.new_event_loop)
    own = runner.get_loop()
    wanted = asyncio.Event()

    def send(event: tuple[T] | BaseException | None) -> None:
        caller.call_soon_threadsafe(events.put_nowait, event)

    async def work() -> None:
        try:
            async with aclosing(source(*args, **kwargs)) as items:
                async for item in items:
                    send((item,))
                    await wanted.wait()
                    wanted.clear()
        except BaseException as exc:  # all of them: the caller waits for an event
            send(exc)
        else:
            send(None)

    task = own.create_task(work())

    def run() -> None:
        with runner:
            runner.run(asyncio.wait([task]))

    # A daemon: a wait for the lock must not keep a stopped server alive.
    threading.Thread(target=run, daemon=True, name="openkb-api-work").start()
    try:
        while (event := await events.get()) is not None:
            if isinstance(event, BaseException):
                raise event
            yield event[0]
            own.call_soon_threadsafe(wanted.set)
    finally:
        with suppress(RuntimeError):  # its loop is closed: the work has ended
            own.call_soon_threadsafe(task.cancel)
