"""SSE views of deck and skill generation for :mod:`openkb.api`.

The event sources stay in :mod:`openkb.api_helpers` and are called through the
module, so a replacement there (tests) is seen here too.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import AsyncIterator

from fastapi import Request

from openkb import api_helpers
from openkb.api_models import DeckRequest, SkillRequest


async def _stream_deck(
    request: DeckRequest,
    kb_dir: Path,
    mutation_lock: asyncio.Lock,
    fastapi_request: Request,
    *,
    bundle=None,
) -> AsyncIterator[str]:
    """SSE-formatted view of ``_iter_deck``, for the ``stream=true`` branch."""
    # Hold the per-KB asyncio.Lock for the entire stream so concurrent
    # same-KB deck generations are serialized (mirrors ``_stream_recompile``);
    # ``_preflight_skill_new`` does not gate overwrite, so unlocked concurrent
    # streams would race on the same ``output_dir`` bytes.
    async with mutation_lock:
        async for event in api_helpers._iter_deck(request, kb_dir, bundle=bundle):
            # Cooperative stop on client abort so the lock is released rather
            # than held for the whole unwatched generation (see recompile).
            if await fastapi_request.is_disconnected():
                break
            name = event.pop("event")
            yield api_helpers._sse(name, event)
    yield api_helpers._sse("done", {})


async def _stream_skill(
    request: SkillRequest,
    kb_dir: Path,
    mutation_lock: asyncio.Lock,
    fastapi_request: Request,
    *,
    bundle=None,
) -> AsyncIterator[str]:
    """SSE-formatted view of ``_iter_skill``, for the ``stream=true`` branch."""
    # Hold the per-KB asyncio.Lock for the entire stream so concurrent
    # same-KB skill generations are serialized (mirrors ``_stream_recompile``);
    # ``_preflight_skill_new`` does not gate overwrite, so unlocked concurrent
    # streams would race on the same ``output_dir`` bytes.
    async with mutation_lock:
        async for event in api_helpers._iter_skill(request, kb_dir, bundle=bundle):
            # Cooperative stop on client abort so the lock is released rather
            # than held for the whole unwatched generation (see recompile).
            if await fastapi_request.is_disconnected():
                break
            name = event.pop("event")
            yield api_helpers._sse(name, event)
    yield api_helpers._sse("done", {})
