"""Requests that wait for a busy knowledge base must not use up all threads (#732).

The shared pool gets fewer threads than there are waiting requests. Every
request needs one of them for the check of the token, so if the waiting ones
keep them, the later requests never arrive.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest
import starlette.concurrency

from openkb.api import create_app
from openkb.cli import AddFileResult
from openkb.kb_queue import run_for_kb
from openkb.locks import kb_ingest_lock

# Upper bound for a wait that is expected to end at once; never slept through.
_LIMIT = 10
_THREADS = 3
_WAITING = 6


def _make_kb(path: Path) -> Path:
    for folder in ("raw", ".openkb", "wiki/concepts"):
        (path / folder).mkdir(parents=True)
    (path / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    for number in range(_WAITING):
        (path / "wiki" / "concepts" / f"c{number}.md").write_text("# c\n", encoding="utf-8")
    return path


@pytest.fixture
def root(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "test")
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", tmp_path / "config" / "global.yaml")

    async def run_query(*args, **kwargs):
        return "answer"

    async def events(*args, **kwargs):
        yield {"event": "final", "data": {"answer": "answer", "history": []}}

    monkeypatch.setattr("openkb.api.run_query", run_query)
    monkeypatch.setattr("openkb.api_helpers.iter_agent_response_events", events)
    monkeypatch.setattr(
        "openkb.api_helpers._add_for_api",
        lambda path, kb_dir, **kwargs: AddFileResult(path.name, str(path), "added", "ok"),
    )
    for name in ("busy", "other"):
        _make_kb(tmp_path / name)
    return tmp_path


Send = Callable[[httpx.AsyncClient, str, int], Awaitable[httpx.Response]]


def _json(method: str, path: str, body: Callable[[str, int], dict]) -> Send:
    return lambda client, kb, i: client.request(
        method, f"/api/v1/{path}", json={"kb": kb, **body(kb, i)}
    )


def _add(stream: str) -> Send:
    return lambda client, kb, i: client.post(
        "/api/v1/add",
        data={"kb": kb, "stream": stream},
        files={"files": (f"n{i}.md", b"text")},
    )


def _query(stream: bool) -> Send:
    body = {"save": True, "stream": stream}
    return _json("POST", "query", lambda kb, i: {"question": f"q{i}", **body})


def _remove(stream: bool) -> Send:
    return _json("POST", "remove", lambda kb, i: {"identifier": "none", "stream": stream})


_PAGE_SAVE = _json("PUT", "page", lambda kb, i: {"path": f"concepts/c{i}", "content": "# n\n"})


@pytest.mark.parametrize(
    ("send", "status"),
    [
        pytest.param(_add("false"), 200, id="add"),
        pytest.param(_add("true"), 200, id="add-stream"),
        pytest.param(_query(False), 200, id="save-answer"),
        pytest.param(_query(True), 200, id="save-answer-stream"),
        pytest.param(_remove(False), 404, id="remove"),
        pytest.param(_remove(True), 200, id="remove-stream"),
        pytest.param(_PAGE_SAVE, 200, id="page-save"),
        pytest.param(
            _json("POST", "page/delete", lambda kb, i: {"path": f"concepts/c{i}"}),
            200,
            id="page-delete",
        ),
        pytest.param(
            _json("POST", "kb/delete", lambda kb, i: {"confirm_name": kb}), 200, id="kb-delete"
        ),
    ],
)
def test_waiting_requests_leave_threads_for_the_others(root, monkeypatch, send, status):
    arrived = 0

    def resolve(name: str) -> Path:
        nonlocal arrived
        arrived += name == "busy"
        return root / name

    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", resolve)
    monkeypatch.setattr("openkb.api_kbs_router.resolve_kb_alias", resolve)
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
        transport = httpx.ASGITransport(app=create_app())
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost", timeout=None
        ) as client:
            waiting = [asyncio.create_task(send(client, "busy", i)) for i in range(_WAITING)]
            try:
                await asyncio.wait_for(all_arrived(), _LIMIT)
                cheap = await asyncio.wait_for(client.get("/api/v1/version"), _LIMIT)
                other = await asyncio.wait_for(_PAGE_SAVE(client, "other", 0), _LIMIT)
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


class TestRunForKb:
    def test_one_at_a_time_and_in_order(self):
        running = threading.Lock()
        order = []

        def work(kb_dir: Path, number: int) -> int:
            assert running.acquire(blocking=False)
            order.append(number)
            running.release()
            return number

        async def main():
            return await asyncio.gather(*[run_for_kb(work, Path("a"), i) for i in range(20)])

        assert asyncio.run(main()) == list(range(20))
        assert order == list(range(20))

    def test_another_knowledge_base_does_not_wait(self):
        release = threading.Event()

        async def main():
            busy = asyncio.create_task(run_for_kb(lambda kb: release.wait(_LIMIT), Path("a")))
            await asyncio.sleep(0)
            assert await run_for_kb(lambda kb: kb.name, Path("b")) == "b"
            release.set()
            return await busy

        assert asyncio.run(main()) is True

    def test_waiting_work_is_done_although_the_client_has_left(self):
        started, release, done = (threading.Event() for _ in range(3))

        def first(kb_dir: Path) -> None:
            started.set()
            release.wait(_LIMIT)

        async def main():
            busy = asyncio.create_task(run_for_kb(first, Path("a")))
            assert await asyncio.to_thread(started.wait, _LIMIT)
            save = asyncio.create_task(run_for_kb(lambda kb: done.set(), Path("a")))
            await asyncio.sleep(0)
            save.cancel()
            with pytest.raises(asyncio.CancelledError):
                await save
            release.set()
            await busy
            assert await asyncio.to_thread(done.wait, _LIMIT)

        asyncio.run(main())

    def test_error_reaches_the_caller_and_the_next_one_runs(self):
        def broken(kb_dir: Path) -> None:
            raise OSError("disk full")

        async def main():
            with pytest.raises(OSError, match="disk full"):
                await run_for_kb(broken, Path("a"))
            return await run_for_kb(lambda kb: 1, Path("a"))

        assert asyncio.run(main()) == 1
