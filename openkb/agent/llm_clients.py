"""Close the model clients of one event loop and leave the others alone (#730)."""

from __future__ import annotations

import asyncio
import inspect
import logging

import litellm

logger = logging.getLogger(__name__)


def _session_loop(client: object) -> object:
    """The loop of the open session of a LiteLLM handler that has no loop in its key."""
    transport = getattr(getattr(client, "_client", None), "_transport", None)
    return getattr(getattr(transport, "client", None), "_loop", None)


async def close_clients_of_this_loop() -> None:
    """Close and forget the async clients LiteLLM has cached for the running loop.

    ``litellm.close_litellm_async_clients()`` closes those of all loops, also
    the ones that serve a chat in another thread right now. LiteLLM has no call
    for one loop, but the key of a client made in a loop ends with a mark of that
    loop. The cache is asked for the mark: its form differs between versions.
    The few made while LiteLLM was imported go by the loop of their session.
    """
    loop = asyncio.get_running_loop()
    cache = litellm.in_memory_llm_clients_cache
    suffix = cache.update_cache_key_with_event_loop("")  # not empty inside a loop
    clients = []
    for key, client in list(cache.cache_dict.items()):
        close = getattr(client, "aclose", None) or getattr(client, "close", None)
        if not inspect.iscoroutinefunction(close):
            continue
        if str(key).endswith(suffix):
            # Forgotten too: a later loop can get the same mark and must not find it.
            cache.cache_dict.pop(key, None)
            cache.ttl_dict.pop(key, None)
            clients.append(close)
        elif _session_loop(client) is loop:
            clients.append(close)
    # One handler for a few providers is not in the cache; its session has a loop.
    shared = litellm.base_llm_aiohttp_handler
    if getattr(shared.client_session, "_loop", None) is loop:
        clients.append(shared.close)
    for close in clients:
        try:
            await close()
        except Exception:
            logger.debug("closing a model client failed", exc_info=True)
