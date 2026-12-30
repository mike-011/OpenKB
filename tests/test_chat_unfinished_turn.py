"""A turn of a web chat that is stopped or fails is saved (#586, #719)."""

from __future__ import annotations

import asyncio
from contextlib import suppress

import pytest

from openkb.agent.chat_session import ChatSession, load_session
from openkb.api_helpers import _stream_chat
from openkb.api_models import ChatRequest
from tests.test_api import _auth, _client, _events_from_sse, _use_named_kb

_READ = {"name": "read_file", "arguments": '{"path": "concepts/x"}'}


def _fake_agent(monkeypatch, events) -> None:
    monkeypatch.setattr("openkb.api_helpers.build_chat_session_agent", lambda *a, **k: object())
    monkeypatch.setattr("openkb.agent.chat.iter_agent_response_events", events)


def _new_session(kb_dir, turns: int) -> ChatSession:
    session = ChatSession.new(kb_dir, "gpt-4o-mini", "en")
    if turns:
        session.record_turn(
            "Hi",
            "Hello",
            [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}],
        )
    return session


class _Connected:
    async def is_disconnected(self) -> bool:
        return False


def _stop(kb_dir, session: ChatSession, message: str, silent: asyncio.Event) -> None:
    """Run a streamed turn and end the request, as the server does on Stop.

    The stop comes when *silent* is set: the model has sent all it will send.
    """

    async def run() -> None:
        stream = _stream_chat(
            ChatRequest(kb="test-kb", message=message), kb_dir, session, _Connected()
        )

        async def read() -> None:
            async for _ in stream:
                pass

        task = asyncio.create_task(read())
        waiting = asyncio.create_task(silent.wait())
        await asyncio.wait({task, waiting}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        assert silent.is_set(), "the turn ended or hung before the model had sent its events"

    asyncio.run(run())


@pytest.mark.parametrize("turns", [0, 1])
@pytest.mark.parametrize("text", ["Half an", ""])
def test_a_stopped_turn_is_saved(monkeypatch, kb_dir, turns, text):
    silent = asyncio.Event()

    async def hang(agent, input_data, **kwargs):
        yield {"event": "tool_call", "data": _READ}
        if text:
            yield {"event": "delta", "data": {"text": text}}
        silent.set()
        await asyncio.sleep(3600)

    _fake_agent(monkeypatch, hang)
    session = _new_session(kb_dir, turns)
    before = list(session.history)

    _stop(kb_dir, session, "Question", silent)

    saved = load_session(kb_dir, session.id)
    assert saved.turn_count == turns + 1
    assert saved.user_turns[-1] == "Question"
    assert saved.assistant_texts[-1] == text
    answered = [{"role": "assistant", "content": text}] if text else []
    assert saved.history == [*before, {"role": "user", "content": "Question"}, *answered]
    narrated = [{"kind": "text", "text": text}] if text else []
    read = {"kind": "tool", **_READ}
    assert saved.assistant_traces[-1] == [read, *narrated, {"kind": "stopped"}]


@pytest.mark.parametrize("turns", [0, 1])
@pytest.mark.parametrize("text", ["Half an", ""])
def test_a_failed_turn_is_saved_and_the_next_question_sees_it(monkeypatch, kb_dir, turns, text):
    asked = []

    async def fail_once(agent, input_data, **kwargs):
        asked.append(input_data)
        if len(asked) == 1:
            if text:
                yield {"event": "delta", "data": {"text": text}}
            raise RuntimeError("provider down")
        yield {"event": "final", "data": {"answer": "Fine.", "history": input_data}}

    _fake_agent(monkeypatch, fail_once)
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)
    session = _new_session(kb_dir, turns)
    session_id = session.id if turns else None

    def ask(message: str) -> list:
        body = {"kb": kb, "message": message, "session_id": session_id}
        response = client.post("/api/v1/chat", json=body, headers=_auth())
        assert response.status_code == 200
        return _events_from_sse(response.text)

    session_id = ask("Question")[0]["data"]["session_id"]
    loaded = client.post(
        "/api/v1/chat/sessions/load", json={"kb": kb, "session_id": session_id}, headers=_auth()
    ).json()
    ask("Next")

    assert loaded["assistant_traces"][-1][-1]["kind"] == "failed"
    assert loaded["assistant_texts"][-1] == text
    assert {"role": "user", "content": "Question"} in asked[1]
    assert asked[1][-1] == {"role": "user", "content": "Next"}
    assert load_session(kb_dir, session_id).turn_count == turns + 2


def test_a_turn_that_fails_before_the_model_is_asked_is_saved(monkeypatch, kb_dir):
    def broken(*args, **kwargs):
        raise RuntimeError("bad settings")

    monkeypatch.setattr("openkb.api_helpers.build_chat_session_agent", broken)
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post("/api/v1/chat", json={"kb": kb, "message": "Hi"}, headers=_auth())

    events = _events_from_sse(response.text)
    saved = load_session(kb_dir, events[0]["data"]["session_id"])
    assert saved.user_turns == ["Hi"]
    assert saved.assistant_traces == [[{"kind": "failed"}]]


def test_a_finished_turn_has_no_mark(monkeypatch, kb_dir):
    async def answer(agent, input_data, **kwargs):
        yield {"event": "delta", "data": {"text": "Hello"}}
        yield {"event": "final", "data": {"answer": "Hello", "history": input_data}}

    _fake_agent(monkeypatch, answer)
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post("/api/v1/chat", json={"kb": kb, "message": "Hi"}, headers=_auth())

    events = _events_from_sse(response.text)
    saved = load_session(kb_dir, events[0]["data"]["session_id"])
    assert saved.assistant_traces == [[{"kind": "text", "text": "Hello"}]]
