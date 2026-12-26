"""The end of a compile must not close the model clients of other loops (#730)."""

from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import litellm
import pytest
from litellm.llms.custom_httpx.http_handler import get_async_httpx_client

from openkb.agent.compiler import _close_async_llm_clients

# Upper bound for a wait that is expected to end at once; never slept through.
_LIMIT = 10


@pytest.fixture(autouse=True)
def own_cache(monkeypatch):
    cache = type(litellm.in_memory_llm_clients_cache)()
    monkeypatch.setattr(litellm, "in_memory_llm_clients_cache", cache)
    return cache


@pytest.fixture
def server():
    """A local server that answers ``/slow`` only when ``release`` is set."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/slow":
                server.asked.set()
                server.release.wait(_LIMIT)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.asked, server.release = threading.Event(), threading.Event()
    server.url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.release.set()
    server.shutdown()
    thread.join()
    server.server_close()


def _client():
    return get_async_httpx_client(llm_provider="anthropic")


def test_request_of_another_loop_finishes(server):
    async def compile_ends():
        await _client().get(server.url)
        await _close_async_llm_clients()

    async def chat():
        request = asyncio.create_task(_client().get(f"{server.url}/slow"))
        assert await asyncio.to_thread(server.asked.wait, _LIMIT)
        await asyncio.to_thread(asyncio.run, compile_ends())
        server.release.set()
        return (await request).status_code

    assert asyncio.run(chat()) == 200


def test_clients_of_the_own_loop_are_closed_and_forgotten(server, own_cache):
    async def main():
        handler = _client()
        await handler.get(server.url)
        http_client = handler.client
        await _close_async_llm_clients()
        assert http_client.is_closed
        assert own_cache.cache_dict == {}
        assert _client() is not handler  # and a new one works
        assert (await _client().get(server.url)).status_code == 200
        await _close_async_llm_clients()

    asyncio.run(main())


def test_client_made_without_a_loop_is_closed_by_the_loop_that_used_it(server):
    handler = _client()  # as LiteLLM does while it is imported

    async def main():
        await handler.get(server.url)
        session = handler.client._transport.client
        await asyncio.to_thread(asyncio.run, _close_async_llm_clients())
        assert not session.closed
        await _close_async_llm_clients()
        assert session.closed

    asyncio.run(main())
    asyncio.run(main())  # it can be used again


@pytest.mark.parametrize("own", [True, False])
def test_shared_handler_is_closed_only_by_the_loop_of_its_session(monkeypatch, own):
    from litellm.llms.custom_httpx.aiohttp_handler import BaseLLMAIOHTTPHandler

    shared = BaseLLMAIOHTTPHandler()
    monkeypatch.setattr(litellm, "base_llm_aiohttp_handler", shared)

    async def main():
        session = shared._get_async_client_session()
        if own:
            await _close_async_llm_clients()
        else:
            await asyncio.to_thread(asyncio.run, _close_async_llm_clients())
        assert session.closed is own
        await shared.close()

    asyncio.run(main())


def test_a_client_that_cannot_be_closed_does_not_stop_the_others(server, own_cache):
    class Broken:
        async def close(self):
            raise OSError("gone")

    async def main():
        own_cache.set_cache("broken", Broken())
        handler = _client()
        await handler.get(server.url)
        http_client = handler.client
        await _close_async_llm_clients()
        assert http_client.is_closed

    asyncio.run(main())
