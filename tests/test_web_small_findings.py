"""Server side of the small findings of the web pages and the chat (#586)."""

from __future__ import annotations

import asyncio
from contextlib import suppress

from openkb.agent.chat_session import ChatSession, load_session
from openkb.api_helpers import _stream_chat
from openkb.api_models import ChatRequest
from tests.test_api import _auth, _client, _events_from_sse, _use_named_kb


def _fake_agent(monkeypatch, events) -> None:
    monkeypatch.setattr("openkb.api_helpers.build_chat_session_agent", lambda *a, **k: object())
    monkeypatch.setattr("openkb.agent.chat.iter_agent_response_events", events)


def _session_of(kb_dir) -> ChatSession:
    return ChatSession.new(kb_dir, "gpt-4o-mini", "en")


class _Connected:
    async def is_disconnected(self) -> bool:
        return False


def test_a_failed_first_turn_is_kept(monkeypatch, kb_dir):
    async def fail(agent, input_data, **kwargs):
        yield {"event": "delta", "data": {"text": "Half an"}}
        raise RuntimeError("provider down")

    _fake_agent(monkeypatch, fail)
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post(
        "/api/v1/chat", json={"kb": kb, "message": "First question"}, headers=_auth()
    )

    events = _events_from_sse(response.text)
    session = load_session(kb_dir, events[0]["data"]["session_id"])
    assert session.user_turns == ["First question"]
    assert session.assistant_texts == ["Half an"]
    assert session.history == [
        {"role": "user", "content": "First question"},
        {"role": "assistant", "content": "Half an"},
    ]


def test_a_stopped_first_turn_is_kept(monkeypatch, kb_dir):
    async def hang(agent, input_data, **kwargs):
        yield {"event": "delta", "data": {"text": "Half an"}}
        await asyncio.sleep(3600)

    _fake_agent(monkeypatch, hang)
    session = _session_of(kb_dir)

    async def run() -> None:
        stream = _stream_chat(
            ChatRequest(kb="test-kb", message="First question"), kb_dir, session, _Connected()
        )

        async def read() -> None:
            async for _ in stream:
                pass

        task = asyncio.create_task(read())
        await asyncio.sleep(0.2)
        # What the server does when the browser ends the request.
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    asyncio.run(run())

    loaded = load_session(kb_dir, session.id)
    assert loaded.user_turns == ["First question"]
    assert loaded.assistant_texts == ["Half an"]


def test_a_stopped_later_turn_changes_nothing(monkeypatch, kb_dir):
    async def fail(agent, input_data, **kwargs):
        raise RuntimeError("provider down")
        yield

    _fake_agent(monkeypatch, fail)
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)
    session = _session_of(kb_dir)
    session.record_turn("Hi", "Hello", [{"role": "assistant", "content": "Hello"}])

    client.post(
        "/api/v1/chat",
        json={"kb": kb, "message": "Again", "session_id": session.id},
        headers=_auth(),
    )

    assert load_session(kb_dir, session.id).user_turns == ["Hi"]


def test_an_unsupported_file_does_not_refuse_the_others(monkeypatch, kb_dir):
    monkeypatch.setattr("openkb.cli.add_single_file", lambda *a, **k: "added")
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post(
        "/api/v1/add",
        data={"kb": kb, "stream": "false"},
        files=[
            ("files", ("photo.xyz", b"bad", "application/octet-stream")),
            ("files", ("notes.md", b"# Notes", "text/markdown")),
        ],
        headers=_auth(),
    )

    assert response.status_code == 200, response.text
    skipped, added = response.json()["files"]
    assert (skipped["original_name"], skipped["status"]) == ("photo.xyz", "skipped")
    assert skipped["reason_code"] == "unsupported"
    assert "not supported" in skipped["message"]
    assert added["status"] == "added"
    assert not list((kb_dir / "raw").glob("*.xyz"))
    assert not list((kb_dir / ".openkb" / "staging").glob("unsupported-*"))


def test_only_unsupported_files_are_refused(monkeypatch, kb_dir):
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post(
        "/api/v1/add",
        data={"kb": kb, "stream": "false"},
        files=[("files", (name, b"bad")) for name in ("a.xyz", "b.abc")],
        headers=_auth(),
    )

    assert response.status_code == 400
    assert "Unsupported file type: .xyz" in response.json()["detail"]
    assert not list((kb_dir / ".openkb" / "staging").glob("*"))
