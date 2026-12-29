"""Close the model clients of one event loop and leave the others alone (#730).

:func:`closed_after_use` does the same for the answer of one sync call (#985).

The closing reads private LiteLLM internals. Each read is guarded, so an
internal that a newer LiteLLM renames or removes never stops the clients
already found from being closed, and never closes the clients of other loops
(#833).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, version

import litellm

logger = logging.getLogger(__name__)

_warned: set[str] = set()


@contextmanager
def closed_after_use(stream: object) -> Iterator[None]:
    """Close the HTTP response under a sync LiteLLM stream, however the reading ends (#985).

    LiteLLM leaves the response of its Responses API open. Python then ends it in a
    garbage collection, which can start while the same thread holds the lock of the
    connection pool for the next request. Ending it needs that lock too, so the thread
    waits for itself and the command never ends.
    """
    # Read before the first chunk: at an error LiteLLM forgets its inner stream.
    answer = getattr(getattr(stream, "completion_stream", None), "streaming_response", None)
    try:
        yield
    finally:
        close = getattr(answer, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # the answer or its own error counts, not the closing
                logger.debug("closing the answer of a model failed", exc_info=True)


def _session_loop(client: object) -> object:
    """The loop of the open session of a LiteLLM handler that has no loop in its key."""
    transport = getattr(getattr(client, "_client", None), "_transport", None)
    return getattr(getattr(transport, "client", None), "_loop", None)


def _litellm_version() -> str:
    try:
        return version("litellm")
    except PackageNotFoundError:
        return "unknown"


def _warn_once(name: str, fallback: str) -> None:
    """Warn one time per missing internal, naming it and the LiteLLM version."""
    if name in _warned:
        return
    _warned.add(name)
    logger.warning(
        "LiteLLM %s: %s is missing or changed; %s (#833)",
        _litellm_version(),
        name,
        fallback,
    )


def _async_close(client: object) -> object:
    close = getattr(client, "aclose", None) or getattr(client, "close", None)
    return close if inspect.iscoroutinefunction(close) else None


def _forget(cache: object, key: object) -> None:
    """Drop a closed client from the cache, so a later loop never finds it."""
    for name in ("cache_dict", "ttl_dict"):
        entries = getattr(cache, name, None)
        if isinstance(entries, dict):
            entries.pop(key, None)
        elif name == "ttl_dict":
            _warn_once(
                "in_memory_llm_clients_cache.ttl_dict",
                "the closed client is dropped from cache_dict only",
            )


def _loop_suffix(cache: object) -> str | None:
    """The mark LiteLLM puts at the end of the cache keys of the running loop."""
    update = getattr(cache, "update_cache_key_with_event_loop", None)
    suffix = None
    if callable(update):
        try:
            suffix = update("")  # not empty inside a loop
        except Exception:
            logger.debug("asking LiteLLM for the event loop mark failed", exc_info=True)
    if isinstance(suffix, str) and suffix:
        return suffix
    _warn_once(
        "in_memory_llm_clients_cache.update_cache_key_with_event_loop",
        "closing only the clients whose session belongs to this event loop",
    )
    return None


def _cached_clients_of_loop(loop: object) -> list:
    """Close methods of the cached clients of this loop; forget those clients."""
    cache = getattr(litellm, "in_memory_llm_clients_cache", None)
    if cache is None:
        _warn_once("in_memory_llm_clients_cache", "no cached client is closed")
        return []
    entries = getattr(cache, "cache_dict", None)
    if not isinstance(entries, dict):
        _warn_once("in_memory_llm_clients_cache.cache_dict", "no cached client is closed")
        return []
    suffix = _loop_suffix(cache)
    clients = []
    for key, client in list(entries.items()):
        try:
            close = _async_close(client)
            if close is None:
                continue
            if suffix is not None and str(key).endswith(suffix):
                # Forgotten too: a later loop can get the same mark and must not find it.
                _forget(cache, key)
                clients.append(close)
            elif _session_loop(client) is loop:
                clients.append(close)
        except Exception:
            logger.debug("reading a cached model client failed", exc_info=True)
    return clients


def _shared_handler_of_loop(loop: object) -> list:
    """Close method of the shared aiohttp handler, if its session is of this loop."""
    shared = getattr(litellm, "base_llm_aiohttp_handler", None)
    if shared is None:
        return []
    # One handler for a few providers is not in the cache; its session has a loop.
    if not hasattr(shared, "client_session"):
        _warn_once(
            "base_llm_aiohttp_handler.client_session",
            "the shared aiohttp handler is not closed",
        )
        return []
    if getattr(shared.client_session, "_loop", None) is not loop:
        return []
    close = _async_close(shared)
    return [] if close is None else [close]


async def close_clients_of_this_loop() -> None:
    """Close and forget the async clients LiteLLM has cached for the running loop.

    ``litellm.close_litellm_async_clients()`` closes those of all loops, also
    the ones that serve a chat in another thread right now. LiteLLM has no call
    for one loop, but the key of a client made in a loop ends with a mark of that
    loop. The cache is asked for the mark: its form differs between versions.
    The few made while LiteLLM was imported go by the loop of their session.
    """
    loop = asyncio.get_running_loop()
    clients: list = []
    for collect in (_cached_clients_of_loop, _shared_handler_of_loop):
        try:
            clients.extend(collect(loop))
        except Exception:
            logger.warning(
                "LiteLLM %s: reading the model clients failed; closing the ones found so far",
                _litellm_version(),
                exc_info=True,
            )
    for close in clients:
        try:
            await close()
        except Exception:
            logger.debug("closing a model client failed", exc_info=True)
