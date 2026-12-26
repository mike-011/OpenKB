"""Requests on cloud sources of a busy knowledge base must not use up all threads (#737).

As in ``test_api_busy_kb.py``, the shared pool gets fewer threads than there are
waiting requests, and every request needs one of them for the check of the token.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import httpx
import pytest
import starlette.concurrency

from openkb.api import create_app
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.store import load_bindings, upsert_binding
from openkb.locks import kb_ingest_lock

# Upper bound for a wait that is expected to end at once; never slept through.
_LIMIT = 10
_THREADS = 3
_WAITING = 6

_DOWNLOAD = threading.Event()  # cleared by a test to keep a download running
_DOWNLOADING = threading.Event()


class _Backend:
    def __init__(self, *args) -> None:
        pass

    def list_objects(self) -> list[RemoteObject]:
        return [RemoteObject(identity="s3://bucket/a.md", name="a.md", version="")]

    def download(self, obj: RemoteObject, dest: Path) -> None:
        _DOWNLOADING.set()
        _DOWNLOAD.wait(_LIMIT)
        dest.write_text("text", encoding="utf-8")


def _add_file(path: Path, kb_dir: Path, **kwargs) -> str:
    with kb_ingest_lock(kb_dir / ".openkb"):
        return "added"


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setenv("OPENKB_S3_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("OPENKB_S3_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", tmp_path / "config" / "global.yaml")
    monkeypatch.setattr("openkb.connectors.sync.S3Backend", _Backend)
    monkeypatch.setattr("openkb.cli.add_single_file", _add_file)
    for name in ("busy", "other"):
        for folder in ("raw", ".openkb", "wiki/concepts"):
            (tmp_path / name / folder).mkdir(parents=True)
        (tmp_path / name / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
        (tmp_path / name / "wiki" / "concepts" / "c.md").write_text("# c\n", encoding="utf-8")
    upsert_binding(tmp_path / "busy", _binding("docs"))
    _DOWNLOAD.set()
    _DOWNLOADING.clear()
    return tmp_path


def _binding(name: str):
    return parse_s3_binding(name=name, region="eu-central-1", bucket="bucket", prefix="")


def _add(client: httpx.AsyncClient, number: int):
    body = {"kb": "busy", "name": f"n{number}", "region": "eu-central-1", "bucket": "bucket"}
    return client.post("/api/v1/connectors", json=body)


def _remove(client: httpx.AsyncClient, name: str):
    return client.post("/api/v1/connectors/remove", json={"kb": "busy", "name": name})


def _sync(client: httpx.AsyncClient):
    return client.post("/api/v1/connectors/sync", json={"kb": "busy", "name": "docs"})


def _page_save(client: httpx.AsyncClient, kb: str):
    body = {"kb": kb, "path": "concepts/c", "content": "# n\n"}
    return client.put("/api/v1/page", json=body)


def _client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=create_app())
    return httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=None)


@pytest.mark.parametrize(
    ("send", "status"),
    [
        pytest.param(_add, 200, id="add"),
        pytest.param(lambda client, i: _remove(client, "none"), 404, id="remove"),
        pytest.param(lambda client, i: _sync(client), 200, id="sync"),
    ],
)
def test_waiting_requests_leave_threads_for_the_others(root, monkeypatch, send, status):
    arrived = 0

    def resolve(name: str) -> Path:
        nonlocal arrived
        arrived += name == "busy"
        return root / name

    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", resolve)
    held, free = threading.Event(), threading.Event()

    def hold() -> None:
        with kb_ingest_lock(root / "busy" / ".openkb"):
            held.set()
            free.wait(3 * _LIMIT)

    async def all_arrived() -> None:
        while arrived < _WAITING:
            await asyncio.sleep(0.01)

    async def main() -> list[httpx.Response]:
        # "anyio" is not a declared package of its own; starlette runs on it.
        limiter = starlette.concurrency.anyio.to_thread.current_default_thread_limiter()
        limiter.total_tokens = _THREADS
        async with _client() as client:
            waiting = [asyncio.create_task(send(client, i)) for i in range(_WAITING)]
            try:
                await asyncio.wait_for(all_arrived(), _LIMIT)
                cheap = await asyncio.wait_for(client.get("/api/v1/version"), _LIMIT)
                other = await asyncio.wait_for(_page_save(client, "other"), _LIMIT)
                assert not any(task.done() for task in waiting)
            finally:
                free.set()
            assert (cheap.status_code, other.status_code) == (200, 200)
            return list(await asyncio.wait_for(asyncio.gather(*waiting), _LIMIT))

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(_LIMIT)
    try:
        responses = asyncio.run(main())
    finally:
        free.set()
        holder.join()

    assert [response.status_code for response in responses] == [status] * _WAITING


def test_a_download_of_a_sync_does_not_hold_up_a_change(root, monkeypatch):
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda name: root / name)
    _DOWNLOAD.clear()

    async def main() -> None:
        async with _client() as client:
            sync = asyncio.create_task(_sync(client))
            try:
                assert await asyncio.to_thread(_DOWNLOADING.wait, _LIMIT)
                saved = await asyncio.wait_for(_page_save(client, "busy"), _LIMIT / 2)
                assert saved.status_code == 200
                assert not sync.done()
            finally:
                _DOWNLOAD.set()
            assert (await sync).json()["results"][0]["added"] == 1

    asyncio.run(main())


@pytest.mark.parametrize(
    "send",
    [
        pytest.param(lambda client: _add(client, 1), id="add"),
        pytest.param(lambda client: _remove(client, "docs"), id="remove"),
    ],
)
def test_a_source_that_gets_no_turn_is_answered_busy_and_left_alone(root, monkeypatch, send):
    from openkb.kb_queue import run_for_kb

    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda name: root / name)
    monkeypatch.setattr("openkb.api_connectors_router.LOCK_TIMEOUT_SECONDS", 0.1, raising=False)
    release = threading.Event()

    async def main() -> None:
        async with _client() as client:
            other_work = asyncio.create_task(
                run_for_kb(lambda kb: release.wait(3 * _LIMIT), root / "busy")
            )
            await asyncio.sleep(0)
            try:
                response = await asyncio.wait_for(send(client), _LIMIT / 2)
                assert response.status_code == 409
                assert "busy" in response.json()["detail"]
            finally:
                release.set()
            await other_work
            await run_for_kb(lambda kb: None, root / "busy")  # the queue is empty now

    asyncio.run(main())
    assert [binding.name for binding in load_bindings(root / "busy")] == ["docs"]


def test_work_that_has_started_is_not_given_up():
    from openkb.kb_queue import run_for_kb_within

    async def main() -> str:
        release = threading.Event()
        asyncio.get_running_loop().call_later(0.3, release.set)

        def work(kb_dir: Path) -> str:
            release.wait(_LIMIT)
            return "done"

        return await run_for_kb_within(0.1, work, Path("started"))

    assert asyncio.run(main()) == "done"
