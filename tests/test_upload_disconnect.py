"""Uploaded files are added even when the browser has gone (#575)."""

from __future__ import annotations

import asyncio
import threading
import time

import httpx
import pytest
import uvicorn

from openkb import api_helpers
from openkb.api import create_app
from openkb.cli import AddFileResult

NAMES = ["a.md", "b.md", "c.md", "d.md"]


class _SlowAdd:
    """Stands in for the add pipeline; every file waits until ``release`` is set."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.added: list[str] = []

    def __call__(self, file_path, kb_dir, *, bundle=None) -> AddFileResult:
        assert self.release.wait(60)
        self.added.append(file_path.name)
        return AddFileResult(file_path.name, str(file_path), "added", "Added")

    def wait_for_all(self) -> list[str]:
        deadline = time.monotonic() + 5
        while len(self.added) < len(NAMES) and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.added


@pytest.fixture
def slow_add(monkeypatch):
    add = _SlowAdd()
    monkeypatch.setattr(api_helpers, "_add_for_api", add)
    yield add
    add.release.set()


@pytest.fixture
def request_ended() -> threading.Event:
    """Set when the server is done with a request, or has dropped it."""
    return threading.Event()


@pytest.fixture
def server_url(monkeypatch, kb_dir, request_ended):
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr(api_helpers, "resolve_kb_alias", lambda kb: kb_dir)
    app = create_app()

    async def watched_app(scope, receive, send) -> None:
        try:
            await app(scope, receive, send)
        finally:
            if scope["type"] == "http":
                request_ended.set()

    server = uvicorn.Server(uvicorn.Config(watched_app, port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)


def test_all_files_are_added_when_the_connection_closes_at_the_first(
    slow_add, server_url, request_ended
):
    files = [("files", (name, name.encode(), "text/markdown")) for name in NAMES]
    with httpx.Client(trust_env=False, timeout=20) as client:
        with client.stream(
            "POST", f"{server_url}/api/v1/add", data={"kb": "test-kb"}, files=files
        ) as response:
            assert response.status_code == 200
            for line in response.iter_lines():
                if line == "event: file_start":
                    break
    noticed = request_ended.wait(20)
    slow_add.release.set()

    assert slow_add.wait_for_all() == NAMES
    assert noticed, "the server did not notice that the client has gone"


def _saved(kb_dir):
    return [(kb_dir / "raw" / name, name) for name in NAMES]


def test_all_files_are_added_when_the_response_is_never_read(slow_add, kb_dir):
    slow_add.release.set()

    async def scenario() -> None:
        api_helpers._stream_add_uploads("test-kb", kb_dir, _saved(kb_dir))
        await asyncio.to_thread(slow_add.wait_for_all)

    asyncio.run(scenario())
    assert slow_add.added == NAMES


def test_an_add_that_breaks_is_logged(monkeypatch, kb_dir, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("disk is full")

    monkeypatch.setattr(api_helpers, "_add_for_api", broken)

    async def scenario() -> list[str]:
        frames = api_helpers._stream_add_uploads("test-kb", kb_dir, _saved(kb_dir))
        return [frame async for frame in frames]

    frames = asyncio.run(scenario())
    assert "Add failed: see server logs" in frames[-2]  # fixed text (#689)
    assert "disk is full" not in frames[-2]
    assert frames[-1].startswith("event: done")
    assert "disk is full" in caplog.text
