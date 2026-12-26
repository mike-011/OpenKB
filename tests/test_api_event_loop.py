"""A slow request must not stop the other requests of the API server (#570).

No luck with timing: the slow part of a request waits until the test has the
answer of a cheap request. If the slow part runs on the event loop, that answer
cannot come, and the wait gives up after ``_LIMIT``.
"""

from __future__ import annotations

import asyncio
import json
import pkgutil
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from openkb.api import create_app
from openkb.cli import AddFileResult
from openkb.locks import kb_ingest_lock
from openkb.own_thread import in_own_thread
from openkb.watch_service import WatchRegistry

# Upper bound for a wait that is expected to end at once; never slept through.
_LIMIT = 10


class Gate:
    """The slow part of a request: it waits until the test opens the gate."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.opened = threading.Event()
        self.gave_up = False

    def wait(self) -> None:
        self.reached.set()
        if not self.opened.wait(_LIMIT):
            self.gave_up = True

    def before(self, function):
        def slow(*args, **kwargs):
            self.wait()
            return function(*args, **kwargs)

        return slow


@pytest.fixture
def gate() -> Gate:
    return Gate()


@pytest.fixture
def kb(kb_dir: Path, monkeypatch) -> Path:
    """The knowledge base ``kb`` with one short document; it is also ``alias``."""
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "test")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda name: kb_dir)
    (kb_dir / "wiki" / "sources" / "a.md").write_text("text", encoding="utf-8")
    entry = {"name": "a.md", "doc_name": "a", "type": "md"}
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps({"0" * 64: entry}), encoding="utf-8")
    return kb_dir


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    async def text(*args, **kwargs):
        return "answer"

    async def events(*args, **kwargs):
        yield {"event": "final", "data": {"answer": "answer", "history": []}}

    async def compiled(*args, **kwargs):
        return None

    monkeypatch.setattr("openkb.api.run_query", text)
    monkeypatch.setattr("openkb.api_helpers.iter_agent_response_events", events)
    monkeypatch.setattr("openkb.agent.linter.run_knowledge_lint", text)
    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compiled)


def _client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=create_app())
    return httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=None)


async def _reached(event: threading.Event) -> None:
    assert await asyncio.to_thread(event.wait, _LIMIT)


def _assert_others_are_served(gate: Gate, method: str, path: str, **request) -> httpx.Response:
    """Send the slow request, get a cheap answer meanwhile, let the slow one end."""

    async def main() -> httpx.Response:
        async with _client() as client:
            slow = asyncio.create_task(client.request(method, path, **request))
            await _reached(gate.reached)
            cheap = await client.get("/api/v1/version")
            assert cheap.status_code == 200
            assert not gate.gave_up, "the slow request held the event loop"
            assert not slow.done()
            gate.opened.set()
            return await slow

    response = asyncio.run(main())
    assert response.status_code == 200, response.text
    return response


@contextmanager
def _busy(kb: Path, gate: Gate, monkeypatch):
    """Another thread holds the lock of the knowledge base until the gate opens."""
    held = threading.Event()

    def hold() -> None:
        with kb_ingest_lock(kb / ".openkb"):
            held.set()
            if not gate.opened.wait(_LIMIT):
                gate.gave_up = True

    def announced(openkb_dir: Path):
        gate.reached.set()
        return kb_ingest_lock(openkb_dir)

    monkeypatch.setattr("openkb.cli.kb_ingest_lock", announced)
    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(_LIMIT)
    try:
        yield
    finally:
        gate.opened.set()
        holder.join()


_RECOMPILE = {"kb": "kb", "all_docs": True}
_SAVE = {"kb": "kb", "question": "q", "save": True}


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("recompile", {**_RECOMPILE, "stream": False}),
        ("recompile", {**_RECOMPILE, "stream": True}),
        ("lint", {"kb": "kb", "fix": True}),
        ("query", {**_SAVE, "stream": False}),
        ("query", {**_SAVE, "stream": True}),
    ],
)
def test_waiting_for_a_busy_knowledge_base(kb, gate, monkeypatch, path, body):
    with _busy(kb, gate, monkeypatch):
        response = _assert_others_are_served(gate, "POST", f"/api/v1/{path}", json=body)

    assert "error" not in response.text
    if path == "query":
        assert (kb / "wiki" / "explorations" / "q.md").is_file()


@pytest.mark.parametrize("stream", [False, True])
def test_blocking_model_call_of_a_recompile(kb, gate, monkeypatch, stream):
    async def compile_short_doc(*args, **kwargs):
        gate.wait()  # like the first model call of the real one: without await

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)

    body = {**_RECOMPILE, "stream": stream}
    response = _assert_others_are_served(gate, "POST", "/api/v1/recompile", json=body)

    assert "recompiled" in response.text


_SESSION = {"kb": "kb", "session_id": "s"}


@pytest.mark.parametrize(
    ("method", "path", "body", "slow", "result"),
    [
        ("GET", "kbs", None, "api._list_knowledge_bases", {"root": "", "knowledge_bases": []}),
        ("GET", "kb/config?kb=kb", None, "api.read_kb_config", None),
        ("PATCH", "kb/config", {"kb": "kb"}, "api.apply_kb_config_patch", None),
        ("POST", "chat/sessions", {"kb": "kb"}, "api.list_sessions", None),
        ("POST", "chat/sessions/load", _SESSION, "api.load_session", "session"),
        ("POST", "chat/sessions/delete", _SESSION, "api.delete_session", True),
        ("POST", "list", {"kb": "kb"}, "api.get_kb_list", None),
        ("POST", "status", {"kb": "kb"}, "api.get_kb_status", None),
        ("POST", "lint", {"kb": "kb"}, "lint.run_structural_lint", None),
        ("GET", "deck?kb=kb", None, "deck.decks_root", None),
        ("GET", "skill?kb=kb", None, "skill.skills_root", None),
        ("GET", "skill/s/archive?kb=kb", None, "skill.skill_dir", None),
        ("POST", "watch/start", {"kb": "kb"}, "watch_service.WatchRegistry.start", "start"),
        ("POST", "watch/stop", {"kb": "kb"}, "watch_service.WatchRegistry.stop", True),
        ("POST", "watch/status", {"kb": "kb"}, "watch_service.WatchRegistry.status", None),
        ("GET", "watch/events?kb=kb", None, "watch_service.WatchRegistry.get", None),
    ],
)
def test_slow_reads_and_watch_calls(kb, gate, monkeypatch, method, path, body, slow, result):
    from openkb.skill import skill_dir

    skill_dir(kb, "s").mkdir(parents=True)
    module, _, name = f"openkb.{slow}".rpartition(".")
    if result is None:
        real = getattr(pkgutil.resolve_name(module), name)
    elif result == "session":
        session = SimpleNamespace(
            id="s", title="", turn_count=0, user_turns=[], assistant_texts=[], assistant_traces=[]
        )
        real = lambda *args: session  # noqa: E731
    else:
        real = lambda *args, **kwargs: result  # noqa: E731
    monkeypatch.setattr(f"openkb.{slow}", gate.before(real))

    _assert_others_are_served(gate, method, f"/api/v1/{path}", json=body)


@pytest.mark.parametrize("path", ["query", "chat", "lint", "recompile", "deck", "skill", "add"])
def test_search_for_a_local_model_server(kb, gate, monkeypatch, path):
    """The first request asks some local ports, and a silent one costs half a second."""
    from openkb import api

    async def generated(*args, **kwargs):
        data = {"answer": "answer"}
        yield {"event": "final", "name": "n", "status": "done", "path": "p", "data": data}

    slow = gate.before(api.resolve_credential_bundle)
    monkeypatch.setattr(api, "resolve_credential_bundle", slow)
    monkeypatch.setattr(api, "_iter_deck", generated)
    monkeypatch.setattr(api, "_iter_skill", generated)
    monkeypatch.setattr(api, "iter_chat_turn_events", generated)

    body = {"kb": "kb", "stream": False}
    if path == "add":
        done = AddFileResult("n.md", None, "added", "ok")
        monkeypatch.setattr("openkb.api_helpers._add_for_api", lambda *args, **kwargs: done)
        request = {"data": {"kb": "kb", "stream": "false"}, "files": {"files": ("n.md", b"text")}}
    else:
        body |= {"query": {"question": "q"}, "chat": {"message": "m"}}.get(path, {})
        body |= {"recompile": {"all_docs": True}}.get(path, {})
        body |= {"name": "n", "intent": "i"} if path in ("deck", "skill") else {}
        request = {"json": body if path != "lint" else {"kb": "kb"}}

    _assert_others_are_served(gate, "POST", f"/api/v1/{path}", **request)


def test_reserving_the_names_of_an_upload(kb, gate, monkeypatch):
    from openkb import api

    monkeypatch.setattr(api, "_reserve_add_uploads", gate.before(api._reserve_add_uploads))
    done = AddFileResult("n.md", None, "added", "ok")
    monkeypatch.setattr("openkb.api_helpers._add_for_api", lambda *args, **kwargs: done)

    upload = {"data": {"kb": "kb", "stream": "false"}, "files": {"files": ("n.md", b"text")}}
    _assert_others_are_served(gate, "POST", "/api/v1/add", **upload)


def test_two_recompiles_of_one_knowledge_base_run_one_after_the_other(kb, gate, monkeypatch):
    """Also under two names, which the queue by name in the API does not cover."""
    running = 0
    most_at_once = 0
    lock_asked = threading.Semaphore(0)

    async def compile_short_doc(*args, **kwargs):
        nonlocal running, most_at_once
        running += 1
        most_at_once = max(most_at_once, running)
        gate.reached.set()
        await asyncio.to_thread(gate.opened.wait, _LIMIT)
        running -= 1

    def announced(openkb_dir: Path):
        lock_asked.release()
        return kb_ingest_lock(openkb_dir)

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli.kb_ingest_lock", announced)

    async def main() -> list[httpx.Response]:
        async with _client() as client:

            def recompile(name: str) -> asyncio.Task[httpx.Response]:
                body = {"kb": name, "all_docs": True, "stream": False}
                return asyncio.create_task(client.post("/api/v1/recompile", json=body))

            first = recompile("kb")
            await _reached(gate.reached)
            second = recompile("alias")
            for _ in range(2):  # the second one now waits for the lock
                assert await asyncio.to_thread(lock_asked.acquire, timeout=_LIMIT)
            gate.opened.set()
            return list(await asyncio.gather(first, second))

    assert [r.json()["recompiled"] for r in asyncio.run(main())] == [1, 1]
    assert most_at_once == 1


def test_stop_during_a_start_finds_a_running_worker(kb, monkeypatch):
    registry = WatchRegistry()
    errors: list[Exception] = []
    stops: list[threading.Thread] = []

    def stop() -> None:
        try:
            registry.stop("kb")
        except Exception as exc:
            errors.append(exc)

    class SlowStart(threading.Thread):
        def start(self) -> None:
            stops.append(threading.Thread(target=stop))
            stops[0].start()
            stops[0].join(0.2)  # it ends at once (with an error) or waits for the start
            super().start()

    patched = SimpleNamespace(Thread=SlowStart, Event=threading.Event, Lock=threading.Lock)
    monkeypatch.setattr("openkb.watch_service.threading", patched)

    registry.start("kb", kb, debounce=0.1)
    stops[0].join(_LIMIT)

    assert errors == []
    assert registry.status("kb")["active"] is False


class TestInOwnThread:
    def test_source_waits_until_the_next_event_is_wanted(self):
        made = []

        async def numbers(count):
            for number in range(count):
                made.append((number, threading.get_ident()))
                yield number

        async def main():
            seen = []
            async for number in in_own_thread(numbers, 3):
                assert len(made) == number + 1
                seen.append(number)
            return seen

        assert asyncio.run(main()) == [0, 1, 2]
        threads = {thread for _, thread in made}
        assert len(threads) == 1
        assert threading.get_ident() not in threads

    def test_error_reaches_the_caller(self):
        async def broken():
            yield 1
            raise OSError("disk full")

        async def main():
            async for _ in in_own_thread(broken):
                pass

        with pytest.raises(OSError, match="disk full"):
            asyncio.run(main())

    @pytest.mark.parametrize("leave", ["break", "cancel"])
    def test_source_is_closed_when_the_caller_leaves(self, leave):
        started = threading.Event()
        closed = threading.Event()

        async def endless():
            try:
                yield 1
                started.set()
                await asyncio.Event().wait()
            finally:
                closed.set()

        async def read():
            async for _ in in_own_thread(endless):
                if leave == "break":
                    break

        async def main():
            reader = asyncio.create_task(read())
            if leave == "cancel":
                await _reached(started)
                reader.cancel()
            await asyncio.wait([reader])
            await _reached(closed)

        asyncio.run(main())
