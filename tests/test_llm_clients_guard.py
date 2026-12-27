"""Closing one loop's model clients survives a changed LiteLLM internal (#833)."""

from __future__ import annotations

import asyncio
import logging
from importlib.metadata import version

import litellm
import pytest
from litellm.llms.custom_httpx.http_handler import get_async_httpx_client

from openkb.agent import llm_clients
from openkb.agent.llm_clients import close_clients_of_this_loop


@pytest.fixture(autouse=True)
def own_cache(monkeypatch):
    cache = type(litellm.in_memory_llm_clients_cache)()
    monkeypatch.setattr(litellm, "in_memory_llm_clients_cache", cache)
    # Reset the once-per-process warnings; the unfixed module has none.
    getattr(llm_clients, "_warned", set()).clear()
    return cache


class _Without:
    """An object that shows every attribute of another except the removed ones."""

    def __init__(self, wrapped: object, *removed: str) -> None:
        object.__setattr__(self, "_wrapped", wrapped)
        object.__setattr__(self, "_removed", removed)

    def __getattr__(self, name: str) -> object:
        if name in self._removed:
            raise AttributeError(name)
        return getattr(self._wrapped, name)


class _LoopClient:
    """A cached client made while LiteLLM was imported: no loop mark in its key."""

    def __init__(self, loop: object) -> None:
        self.closed = False
        session = type("Session", (), {"_loop": loop})()
        transport = type("Transport", (), {"client": session})()
        self._client = type("Inner", (), {"_transport": transport})()

    async def close(self) -> None:
        self.closed = True


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def test_missing_client_session_still_closes_the_cached_clients(monkeypatch, own_cache, caplog):
    shared = litellm.base_llm_aiohttp_handler
    monkeypatch.setattr(litellm, "base_llm_aiohttp_handler", _Without(shared, "client_session"))
    caplog.set_level(logging.WARNING)

    async def main():
        handler = get_async_httpx_client(llm_provider="anthropic")
        http_client = handler.client
        await close_clients_of_this_loop()
        assert http_client.is_closed
        assert own_cache.cache_dict == {}

    asyncio.run(main())
    messages = _warnings(caplog)
    assert len(messages) == 1
    assert "base_llm_aiohttp_handler.client_session" in messages[0]
    assert version("litellm") in messages[0]


def test_the_warning_for_a_missing_internal_is_logged_once(monkeypatch, caplog):
    shared = litellm.base_llm_aiohttp_handler
    monkeypatch.setattr(litellm, "base_llm_aiohttp_handler", _Without(shared, "client_session"))
    caplog.set_level(logging.WARNING)

    async def main():
        await close_clients_of_this_loop()
        await close_clients_of_this_loop()

    asyncio.run(main())
    assert len(_warnings(caplog)) == 1


def test_missing_loop_mark_closes_only_the_clients_of_this_loop(monkeypatch, own_cache, caplog):
    monkeypatch.setattr(
        litellm,
        "in_memory_llm_clients_cache",
        _Without(own_cache, "update_cache_key_with_event_loop"),
    )
    caplog.set_level(logging.WARNING)
    other_loop = asyncio.new_event_loop()
    try:
        mine, theirs = _LoopClient(None), _LoopClient(other_loop)

        async def main():
            mine._client._transport.client._loop = asyncio.get_running_loop()
            own_cache.cache_dict["mine"] = mine
            own_cache.cache_dict["theirs"] = theirs
            await close_clients_of_this_loop()

        asyncio.run(main())
    finally:
        other_loop.close()
    assert mine.closed
    assert not theirs.closed
    messages = _warnings(caplog)
    assert len(messages) == 1
    assert "update_cache_key_with_event_loop" in messages[0]


def test_missing_cache_dict_still_closes_the_shared_handler(monkeypatch, own_cache, caplog):
    from litellm.llms.custom_httpx.aiohttp_handler import BaseLLMAIOHTTPHandler

    monkeypatch.setattr(litellm, "in_memory_llm_clients_cache", _Without(own_cache, "cache_dict"))
    shared = BaseLLMAIOHTTPHandler()
    monkeypatch.setattr(litellm, "base_llm_aiohttp_handler", shared)
    caplog.set_level(logging.WARNING)

    async def main():
        session = shared._get_async_client_session()
        await close_clients_of_this_loop()
        assert session.closed

    asyncio.run(main())
    messages = _warnings(caplog)
    assert len(messages) == 1
    assert "cache_dict" in messages[0]


def test_missing_cache_still_closes_the_shared_handler(monkeypatch, caplog):
    from litellm.llms.custom_httpx.aiohttp_handler import BaseLLMAIOHTTPHandler

    monkeypatch.setattr(litellm, "in_memory_llm_clients_cache", None)
    shared = BaseLLMAIOHTTPHandler()
    monkeypatch.setattr(litellm, "base_llm_aiohttp_handler", shared)
    caplog.set_level(logging.WARNING)

    async def main():
        session = shared._get_async_client_session()
        await close_clients_of_this_loop()
        assert session.closed

    asyncio.run(main())
    assert any("in_memory_llm_clients_cache" in m for m in _warnings(caplog))


def test_missing_ttl_dict_still_closes_and_forgets_the_client(monkeypatch, own_cache, caplog):
    monkeypatch.setattr(litellm, "in_memory_llm_clients_cache", _Without(own_cache, "ttl_dict"))
    caplog.set_level(logging.WARNING)

    async def main():
        handler = get_async_httpx_client(llm_provider="anthropic")
        http_client = handler.client
        await close_clients_of_this_loop()
        assert http_client.is_closed
        assert own_cache.cache_dict == {}

    asyncio.run(main())
    assert any("ttl_dict" in m for m in _warnings(caplog))


def test_an_internal_that_raises_does_not_stop_the_closing(monkeypatch, own_cache):
    def broken(key):
        raise RuntimeError("changed")

    monkeypatch.setattr(own_cache, "update_cache_key_with_event_loop", broken)
    mine = _LoopClient(None)

    async def main():
        mine._client._transport.client._loop = asyncio.get_running_loop()
        own_cache.cache_dict["mine"] = mine
        await close_clients_of_this_loop()  # no exception escapes

    asyncio.run(main())
    assert mine.closed
