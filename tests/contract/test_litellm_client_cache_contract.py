"""Contract of the private LiteLLM internals used to close one loop's clients (#833).

``openkb.agent.llm_clients`` finds the model clients of the running event loop
through internals that are not part of the LiteLLM API. Mock-based tests cannot
see a LiteLLM bump that renames them, so these tests read the REAL installed
LiteLLM and pin the names and shapes the module relies on. A bump such as
#521 (1.100.5 -> 1.115.0) that changes them turns this file red.
"""

from __future__ import annotations

import asyncio
import inspect

import litellm
import pytest
from litellm.llms.custom_httpx.http_handler import get_async_httpx_client

pytestmark = pytest.mark.contract


def _cache():
    cache = getattr(litellm, "in_memory_llm_clients_cache", None)
    assert cache is not None, "litellm.in_memory_llm_clients_cache is gone"
    return cache


def test_client_cache_has_the_dicts_the_closer_reads_and_pops():
    cache = _cache()
    assert isinstance(getattr(cache, "cache_dict", None), dict)
    assert isinstance(getattr(cache, "ttl_dict", None), dict)


def test_cache_key_of_the_running_loop_ends_with_the_loop_mark():
    """The closer matches `str(key).endswith(update_cache_key_with_event_loop(""))`."""
    cache = _cache()
    update = getattr(cache, "update_cache_key_with_event_loop", None)
    assert callable(update), "LLMClientCache.update_cache_key_with_event_loop is gone"

    async def main():
        mark = update("")
        assert isinstance(mark, str) and mark, "the loop mark is empty inside a loop"
        assert mark == update(""), "the loop mark changes between calls"
        get_async_httpx_client(llm_provider="anthropic")
        keys = [key for key in litellm.in_memory_llm_clients_cache.cache_dict]
        return mark, keys

    mark, keys = asyncio.run(main())
    assert keys, "LiteLLM cached no async client for anthropic"
    assert any(str(key).endswith(mark) for key in keys), (
        f"no cache key ends with the loop mark {mark!r}: {keys!r}"
    )


def test_loop_mark_is_empty_outside_a_loop():
    mark = _cache().update_cache_key_with_event_loop("")
    assert mark == ""


def test_shared_aiohttp_handler_has_client_session():
    shared = getattr(litellm, "base_llm_aiohttp_handler", None)
    assert shared is not None, "litellm.base_llm_aiohttp_handler is gone"
    assert hasattr(shared, "client_session")
    assert inspect.iscoroutinefunction(getattr(shared, "close", None))


def test_cached_async_clients_close_with_a_coroutine():
    async def main():
        get_async_httpx_client(llm_provider="anthropic")
        return list(litellm.in_memory_llm_clients_cache.cache_dict.values())

    clients = asyncio.run(main())
    assert clients
    assert any(inspect.iscoroutinefunction(getattr(c, "close", None)) for c in clients)


class _Without:
    """An object that shows every attribute of another except the removed ones."""

    def __init__(self, wrapped: object, *removed: str) -> None:
        object.__setattr__(self, "_wrapped", wrapped)
        object.__setattr__(self, "_removed", removed)

    def __getattr__(self, name: str) -> object:
        if name in self._removed:
            raise AttributeError(name)
        return getattr(self._wrapped, name)


@pytest.mark.parametrize(
    ("removed", "contract"),
    [
        ("cache_dict", test_client_cache_has_the_dicts_the_closer_reads_and_pops),
        ("ttl_dict", test_client_cache_has_the_dicts_the_closer_reads_and_pops),
        (
            "update_cache_key_with_event_loop",
            test_cache_key_of_the_running_loop_ends_with_the_loop_mark,
        ),
    ],
)
def test_contract_fails_when_a_cache_internal_is_removed(monkeypatch, removed, contract):
    monkeypatch.setattr(litellm, "in_memory_llm_clients_cache", _Without(_cache(), removed))
    with pytest.raises(AssertionError):
        contract()


def test_contract_fails_when_the_cache_itself_is_removed(monkeypatch):
    monkeypatch.setattr(litellm, "in_memory_llm_clients_cache", None)
    with pytest.raises(AssertionError):
        test_client_cache_has_the_dicts_the_closer_reads_and_pops()


def test_contract_fails_when_client_session_is_removed(monkeypatch):
    shared = litellm.base_llm_aiohttp_handler
    monkeypatch.setattr(litellm, "base_llm_aiohttp_handler", _Without(shared, "client_session"))
    with pytest.raises(AssertionError):
        test_shared_aiohttp_handler_has_client_session()


def test_contract_fails_when_the_key_no_longer_ends_with_the_loop_mark(monkeypatch):
    """A changed key format is the silent leak: the mark exists but matches nothing."""
    cache = _cache()
    original = cache.update_cache_key_with_event_loop

    def prefixed(key):
        mark = original(key)
        return f"loop{mark}:{key}" if mark else key

    monkeypatch.setattr(cache, "update_cache_key_with_event_loop", prefixed)
    with pytest.raises(AssertionError):
        test_cache_key_of_the_running_loop_ends_with_the_loop_mark()
