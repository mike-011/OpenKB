"""Server-Sent Events responses that stay alive while the server is working."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from typing import cast

from fastapi.responses import StreamingResponse

# Proxies close a silent connection: nginx after 60 seconds, Cloudflare after 125.
PING_SECONDS = 15.0
_PING = ": ping\n\n"


async def _keep_alive(events: AsyncIterator[str]) -> AsyncIterator[str]:
    """Pass *events* on and send a comment line whenever they pause.

    One task runs the whole generator, so its locks and context variables are
    taken and released in the same place. It is cancelled when the client goes.
    """
    queue: asyncio.Queue[str | Exception | None] = asyncio.Queue(maxsize=1)

    async def pump() -> None:
        try:
            async with aclosing(cast("AsyncGenerator[str, None]", events)) as source:
                async for event in source:
                    await queue.put(event)
        except Exception as exc:
            await queue.put(exc)
        else:
            await queue.put(None)

    worker = asyncio.create_task(pump())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), PING_SECONDS)
            except TimeoutError:
                yield _PING
                continue
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        worker.cancel()


def event_stream(events: AsyncIterator[str]) -> StreamingResponse:
    """Send *events* (ready-made SSE frames) as a response."""
    return StreamingResponse(_keep_alive(events), media_type="text/event-stream")
