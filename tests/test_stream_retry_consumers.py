"""Consumers of a retried streamed run drop the failed attempt's text (#194).

``_RetryableStreamResult`` yields an ``AttemptResetEvent`` between a failed
streamed attempt and its retry. ``tests/test_ollama_adapter.py`` pins the
adapter side; these tests pin every consumer: the answer that is returned,
saved or recorded into chat history holds only the successful attempt, and
output that already left the process (terminal, SSE) gets an explicit signal.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from agents import RawResponsesStreamEvent
from agents.exceptions import ModelBehaviorError
from openai.types.responses import ResponseTextDeltaEvent

from openkb.agent import chat as chat_mod
from openkb.agent import query as query_mod
from openkb.agent.chat_session import ChatSession

FAILED_TEXT = "Let me look that up. "
GOOD_TEXT = "Widgets were invented in 1900."


def _delta(text: str) -> RawResponsesStreamEvent:
    data = ResponseTextDeltaEvent(
        type="response.output_text.delta",
        delta=text,
        content_index=0,
        item_id="i",
        output_index=0,
        sequence_number=0,
        logprobs=[],
    )
    return RawResponsesStreamEvent(data=data)


def _stream_result(events: list[Any], error: Exception | None = None, final: str = "x") -> Any:
    result = MagicMock()
    result.final_output = final
    result.to_input_list.return_value = [{"role": "assistant", "content": final}]

    async def _gen() -> Any:
        for event in events:
            yield event
        if error is not None:
            raise error

    result.stream_events = _gen
    return result


def _runs() -> list[Any]:
    """First attempt streams text then hits a hallucinated tool; second succeeds."""
    return [
        _stream_result(
            [_delta(FAILED_TEXT)],
            ModelBehaviorError("Tool get_topics not found in agent wiki-query"),
            final="FAILED",
        ),
        _stream_result([_delta(GOOD_TEXT)], final=GOOD_TEXT),
    ]


def _ollama_agent() -> Any:
    tool = MagicMock()
    tool.name = "read_file"
    agent = MagicMock()
    agent.model = "ollama_chat/fake"
    agent.tools = [tool]
    agent.model_settings.extra_args = {}
    return agent


def _patch_runner(runs: list[Any]) -> Any:
    return patch(
        "openkb.agent.ollama_adapter.Runner.run_streamed",
        side_effect=lambda *a, **k: runs.pop(0),
    )


@pytest.mark.asyncio
async def test_event_iterator_final_answer_holds_only_the_successful_attempt() -> None:
    with _patch_runner(_runs()):
        events = [
            e async for e in query_mod.iter_agent_response_events(_ollama_agent(), "q", config={})
        ]

    assert [e["event"] for e in events] == ["delta", "reset", "delta", "final"]
    assert events[1]["data"] == {"attempt": 2, "reason": "retry"}
    assert events[-1]["data"]["answer"] == GOOD_TEXT
    assert events[-1]["data"]["history"] == [{"role": "assistant", "content": GOOD_TEXT}]


@pytest.mark.asyncio
async def test_run_query_stream_returns_only_the_successful_attempt(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "wiki").mkdir()
    (tmp_path / ".openkb").mkdir()

    with (
        _patch_runner(_runs()),
        patch.object(query_mod, "build_query_agent", return_value=_ollama_agent()),
    ):
        answer = await query_mod.run_query("q", tmp_path, "ollama_chat/fake", stream=True)

    # What ``openkb query --save`` persists is this return value.
    assert answer == GOOD_TEXT

    # The failed fragment is already on the terminal and cannot be unsent:
    # a visible marker separates it from the retried answer.
    out = capsys.readouterr().out
    assert out.index(FAILED_TEXT) < out.index(query_mod.STREAM_RETRY_NOTICE) < out.index(GOOD_TEXT)
    marker_line = [line for line in out.splitlines() if query_mod.STREAM_RETRY_NOTICE in line]
    assert marker_line == [query_mod.STREAM_RETRY_NOTICE]


@pytest.mark.asyncio
async def test_chat_turn_records_only_the_successful_attempt(tmp_path: Any) -> None:
    session = ChatSession.new(tmp_path, "ollama_chat/fake", "en")

    with _patch_runner(_runs()):
        events = [
            e
            async for e in chat_mod.iter_chat_turn_events(_ollama_agent(), session, "q", config={})
        ]

    assert [e["event"] for e in events] == ["delta", "reset", "delta", "final"]
    assert events[-1]["data"]["answer"] == GOOD_TEXT
    assert session.assistant_texts[-1] == GOOD_TEXT
    assert session.assistant_traces[-1] == [{"kind": "text", "text": GOOD_TEXT}]
    assert FAILED_TEXT.strip() not in str(session.history)


@pytest.mark.asyncio
async def test_chat_turn_reset_drops_the_failed_attempts_trace(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failed attempt's tool reads leave the persisted trace too."""
    session = ChatSession.new(tmp_path, "ollama_chat/fake", "en")

    async def _events(agent: Any, input_data: Any, **kwargs: Any) -> Any:
        yield {"event": "tool_call", "data": {"name": "read_file", "arguments": '{"path":"a"}'}}
        yield {"event": "delta", "data": {"text": FAILED_TEXT}}
        yield {"event": "reset", "data": {"attempt": 2, "reason": "retry"}}
        yield {"event": "delta", "data": {"text": GOOD_TEXT}}
        yield {"event": "final", "data": {"answer": GOOD_TEXT, "history": []}}

    monkeypatch.setattr(chat_mod, "iter_agent_response_events", _events)

    _ = [e async for e in chat_mod.iter_chat_turn_events(object(), session, "q")]

    assert session.assistant_traces[-1] == [{"kind": "text", "text": GOOD_TEXT}]


@pytest.mark.asyncio
async def test_rest_query_stream_sends_reset_and_saves_only_the_successful_attempt(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from openkb import api_helpers
    from openkb.api_models import QueryRequest

    (tmp_path / "wiki").mkdir()
    (tmp_path / ".openkb").mkdir()
    saved: list[str] = []

    def _save(kb_dir: Any, question: str, answer: str) -> None:
        saved.append(answer)

    monkeypatch.setattr(api_helpers, "_save_query_answer", _save)
    monkeypatch.setattr(api_helpers, "build_query_agent", lambda *a, **k: _ollama_agent())
    monkeypatch.setattr(api_helpers, "append_log", lambda *a, **k: None)

    class _Request:
        async def is_disconnected(self) -> bool:
            return False

    request = QueryRequest(kb="kb", question="q", save=True)
    with _patch_runner(_runs()):
        frames = [
            f
            async for f in api_helpers._stream_query(
                request, tmp_path, "ollama_chat/fake", _Request()
            )
        ]

    parsed = [
        (f.splitlines()[0].removeprefix("event: "), json.loads(f.splitlines()[1][6:]))
        for f in frames
    ]
    assert [name for name, _ in parsed] == ["start", "delta", "reset", "delta", "final", "done"]
    assert parsed[2][1] == {"attempt": 2, "reason": "retry"}
    assert parsed[4][1]["answer"] == GOOD_TEXT
    assert saved == [GOOD_TEXT]
