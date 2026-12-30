"""The terminal chat keeps a turn that is interrupted or fails (#865)."""

from __future__ import annotations

import asyncio
import signal
from unittest.mock import MagicMock

import pytest

from openkb.agent import chat
from openkb.agent.chat_session import ChatSession, load_session, unfinished_note

_READ = {"name": "read_file", "arguments": '{"path": "concepts/x"}'}


def _new_session(kb_dir) -> ChatSession:
    session = ChatSession.new(kb_dir, "gpt-4o-mini", "en")
    session.record_turn(
        "Hi",
        "Hello",
        [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}],
    )
    return session


def _interrupted(text: str):
    """A model answer that is cut by Ctrl-C after ``text``."""

    async def events(agent, input_data, **kwargs):
        yield {"event": "tool_call", "data": _READ}
        if text:
            yield {"event": "delta", "data": {"text": text}}
        signal.raise_signal(signal.SIGINT)
        await asyncio.Event().wait()

    return events


def _turn(session: ChatSession, message: str) -> None:
    asyncio.run(chat._run_turn(MagicMock(), session, message, MagicMock(), use_color=False))


@pytest.mark.parametrize("text", ["Half an", ""])
def test_ctrl_c_keeps_the_question_and_the_shown_answer(monkeypatch, capsys, kb_dir, text):
    monkeypatch.setattr(chat, "iter_agent_response_events", _interrupted(text))
    session = _new_session(kb_dir)

    with pytest.raises(KeyboardInterrupt):
        _turn(session, "And then?")

    saved = load_session(kb_dir, session.id)
    assert saved.user_turns == ["Hi", "And then?"]
    assert saved.assistant_texts == ["Hello", text]
    assert unfinished_note(saved, 1) == "stopped, the answer is not complete"
    assert unfinished_note(saved, 0) is None
    # The next question sees it.
    asked = [{"role": "user", "content": "And then?"}]
    if text:
        asked.append({"role": "assistant", "content": text})
    assert saved.history[2:] == asked
    assert text in capsys.readouterr().out


def test_a_failed_answer_is_kept(monkeypatch, kb_dir):
    async def events(agent, input_data, **kwargs):
        yield {"event": "delta", "data": {"text": "Half"}}
        raise RuntimeError("model is gone")

    monkeypatch.setattr(chat, "iter_agent_response_events", events)
    session = _new_session(kb_dir)

    with pytest.raises(RuntimeError, match="model is gone"):
        _turn(session, "And then?")

    saved = load_session(kb_dir, session.id)
    assert saved.user_turns == ["Hi", "And then?"]
    assert unfinished_note(saved, 1) == "failed, the answer is not complete"


def test_a_finished_answer_is_saved_once(monkeypatch, kb_dir):
    async def events(agent, input_data, **kwargs):
        yield {"event": "delta", "data": {"text": "Done"}}
        yield {"event": "final", "data": {"answer": "Done", "history": input_data}}

    monkeypatch.setattr(chat, "iter_agent_response_events", events)
    session = _new_session(kb_dir)

    _turn(session, "And then?")

    saved = load_session(kb_dir, session.id)
    assert saved.user_turns == ["Hi", "And then?"]
    assert unfinished_note(saved, 1) is None


@pytest.mark.parametrize("leave", [[EOFError], [KeyboardInterrupt, KeyboardInterrupt]])
def test_leaving_the_chat_after_an_interrupt_keeps_the_session(monkeypatch, kb_dir, leave):
    """Ctrl-D, and Ctrl-C twice at the prompt, lose nothing."""
    keys = iter(["What is it?", *leave])

    async def prompt_async():
        key = next(keys)
        if isinstance(key, str):
            return key
        raise key

    prompt = MagicMock()
    prompt.prompt_async = prompt_async
    monkeypatch.setattr(chat, "_make_prompt_session", lambda *a, **k: prompt)
    monkeypatch.setattr(chat, "build_chat_agent", lambda *a, **k: MagicMock())
    monkeypatch.setattr(chat, "_fmt", lambda *a, **k: None)
    monkeypatch.setattr(chat, "_print_header", lambda *a, **k: None)
    monkeypatch.setattr(chat, "iter_agent_response_events", _interrupted("Half an"))
    session = ChatSession.new(kb_dir, "gpt-4o-mini", "en")

    asyncio.run(chat.run_chat(kb_dir, session, no_color=True))

    saved = load_session(kb_dir, session.id)
    assert saved.user_turns == ["What is it?"]
    assert saved.assistant_texts == ["Half an"]
