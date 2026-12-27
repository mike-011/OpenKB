"""The terminal and the transcript mark an unfinished turn; a failed
non-stream turn is saved (#723)."""

from __future__ import annotations

import pytest

from openkb.agent.chat import _print_resume_view, _save_transcript
from openkb.agent.chat_session import ChatSession, load_session
from tests.test_api import _auth, _client, _use_named_kb

_NOTES = {
    "stopped": "stopped, the answer is not complete",
    "failed": "failed, the answer is not complete",
}


def _session(kb_dir, answer: str, end: str) -> ChatSession:
    """A long finished turn, then an unfinished one."""
    session = ChatSession.new(kb_dir, "gpt-4o-mini", "en")
    session.record_turn("Whole question", "Whole answer.", [], trace=[])
    trace = [{"kind": "text", "text": answer}] if answer else []
    session.record_turn("Cut question", answer, [], trace=[*trace, {"kind": end}])
    return load_session(kb_dir, session.id)


@pytest.mark.parametrize("end", ["stopped", "failed"])
@pytest.mark.parametrize("answer", ["word " * 100, ""])
def test_the_terminal_marks_an_unfinished_turn(monkeypatch, kb_dir, end, answer):
    shown: list[str] = []
    monkeypatch.setattr(
        "openkb.agent.chat._fmt", lambda style, *parts: shown.extend(text for _, text in parts)
    )

    _print_resume_view(_session(kb_dir, answer, end), style=None)

    text = "".join(shown)
    assert text.count(_NOTES[end]) == 1
    assert text.index(_NOTES[end]) > text.index("Cut question")


@pytest.mark.parametrize("end", ["stopped", "failed"])
@pytest.mark.parametrize("answer", ["Half an", ""])
def test_the_transcript_marks_an_unfinished_turn(kb_dir, end, answer):
    path = _save_transcript(kb_dir, _session(kb_dir, answer, end), name="talk")

    text = path.read_text(encoding="utf-8")
    whole, cut = text.split("## [2] Cut question")
    assert _NOTES[end] not in whole
    assert _NOTES[end] in cut
    assert answer in cut
    assert "no response recorded" not in cut


@pytest.mark.parametrize("turns", [0, 1])
def test_a_failed_non_stream_turn_is_saved(monkeypatch, kb_dir, turns):
    async def fail(agent, input_data, **kwargs):
        yield {"event": "delta", "data": {"text": "Half an"}}
        raise RuntimeError("provider down")

    monkeypatch.setattr("openkb.api.build_chat_session_agent", lambda *a, **k: object())
    monkeypatch.setattr("openkb.agent.chat.iter_agent_response_events", fail)
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)
    session_id = None
    if turns:
        session = ChatSession.new(kb_dir, "gpt-4o-mini", "en")
        session.record_turn("Hi", "Hello", [{"role": "assistant", "content": "Hello"}])
        session_id = session.id

    response = client.post(
        "/api/v1/chat",
        json={"kb": kb, "message": "Question", "session_id": session_id, "stream": False},
        headers=_auth(),
    )

    assert response.status_code == 500
    (path,) = (kb_dir / ".openkb" / "chats").glob("*.json")
    saved = load_session(kb_dir, path.stem)
    assert saved.turn_count == turns + 1
    assert saved.assistant_texts[-1] == "Half an"
    assert saved.history[-2:] == [
        {"role": "user", "content": "Question"},
        {"role": "assistant", "content": "Half an"},
    ]
    assert saved.assistant_traces[-1][-1] == {"kind": "failed"}
