"""Event streams stay alive while the server is silent (#490)."""

from __future__ import annotations

import asyncio
import contextvars
import time

import pytest

from openkb import api_stream
from openkb.api_stream import _keep_alive

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _short_interval(monkeypatch):
    monkeypatch.setattr(api_stream, "PING_SECONDS", 0.05)


async def test_a_silent_stream_pings_and_loses_nothing():
    intervals = 0

    async def events():
        nonlocal intervals
        yield "a"
        while got.count(": ping\n\n") < 3 and intervals < 50:
            await asyncio.sleep(api_stream.PING_SECONDS)
            intervals += 1
        yield "b"

    got: list[str] = []
    start = time.monotonic()
    async for chunk in _keep_alive(events()):
        got.append(chunk)
    seconds = time.monotonic() - start

    pings = len(got) - 2
    assert got == ["a", *[": ping\n\n"] * pings, "b"]
    # Both count in one event loop, so a slow machine delays the pings and the intervals.
    assert pings >= 3 and intervals <= 6, f"{intervals} intervals for {pings} pings"
    # A slow machine makes the pauses longer, never shorter.
    assert seconds >= pings * api_stream.PING_SECONDS * 0.99, f"{pings} pings in {seconds:.3f} s"


async def test_a_busy_stream_sends_no_ping():
    async def events():
        for i in range(50):
            yield str(i)

    assert [c async for c in _keep_alive(events())] == [str(i) for i in range(50)]


async def test_an_error_reaches_the_response():
    async def events():
        yield "a"
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        [c async for c in _keep_alive(events())]


@pytest.mark.parametrize("read", [1, 2])
async def test_the_work_stops_and_releases_its_lock_when_the_client_goes(read):
    lock = asyncio.Lock()

    async def events():
        async with lock:
            yield "a"
            await asyncio.sleep(60)

    stream = _keep_alive(events())
    for _ in range(read):
        await anext(stream)
    assert lock.locked()
    await stream.aclose()
    await asyncio.wait_for(lock.acquire(), 1)


async def test_context_variables_can_be_reset_after_a_pause():
    var = contextvars.ContextVar("var", default=0)

    async def events():
        token = var.set(1)
        yield "a"
        await asyncio.sleep(0.1)
        var.reset(token)
        yield "b"

    assert "b" in [c async for c in _keep_alive(events())]
