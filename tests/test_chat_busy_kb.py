"""The terminal chat does not wait silently for a busy knowledge base (#606)."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import portalocker
import pytest

import openkb.agent.chat as chat
from openkb.agent.chat_session import ChatSession
from openkb.locks import kb_ingest_lock


def _kb(tmp_path: Path) -> Path:
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: fake/m\n", encoding="utf-8")
    (tmp_path / "wiki").mkdir()
    return tmp_path


@contextmanager
def _busy(kb_dir: Path):
    """Hold the lock in another thread, as a running ``add`` does. Yields a
    function that ends the "add" and waits until the lock is free."""
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with kb_ingest_lock(kb_dir / ".openkb"):
            held.set()
            release.wait(timeout=30)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    assert held.wait(timeout=5)

    def finish() -> None:
        release.set()
        thread.join(timeout=5)

    try:
        yield finish
    finally:
        finish()


class _Prompt:
    def __init__(self, *lines: str) -> None:
        self.lines = list(lines)
        self.asked_at = 0.0

    async def prompt_async(self) -> str:
        if not self.lines:
            raise EOFError
        self.asked_at = time.monotonic()
        return self.lines.pop(0)


def _log(kb_dir: Path) -> str:
    path = kb_dir / "wiki" / "log.md"
    return path.read_text(encoding="utf-8") if path.exists() else ""


async def _chat(kb_dir: Path, prompt: _Prompt, run_turn) -> list[str]:
    printed: list[str] = []
    session = ChatSession.new(kb_dir, "fake/m", "en")
    with (
        patch("openkb.agent.chat.build_chat_agent", return_value=object()),
        patch("openkb.agent.chat._print_header"),
        patch("openkb.agent.chat._make_prompt_session", return_value=prompt),
        patch("openkb.agent.chat._run_turn", new=run_turn),
        patch(
            "openkb.agent.chat._fmt", new=lambda style, *parts: printed.extend(p[1] for p in parts)
        ),
    ):
        await chat.run_chat(kb_dir, session, no_color=True)
    return printed


@pytest.mark.asyncio
async def test_a_question_is_answered_at_once_while_a_document_is_added(tmp_path):
    kb_dir = _kb(tmp_path)
    prompt = _Prompt("What is in the wiki?")
    waited: list[float] = []

    with _busy(kb_dir) as finish_add:

        async def run_turn(*args, **kwargs) -> None:
            waited.append(time.monotonic() - prompt.asked_at)
            assert "What is in the wiki?" not in _log(kb_dir)  # the add still runs
            finish_add()

        await _chat(kb_dir, prompt, run_turn)

    assert waited and waited[0] < 1.0
    # The line was not lost: it was written when the chat ended.
    assert "query | What is in the wiki?" in _log(kb_dir)


@pytest.mark.asyncio
async def test_a_question_that_could_not_be_logged_is_logged_with_the_next_one(tmp_path):
    kb_dir = _kb(tmp_path)
    prompt = _Prompt("first", "second")
    seen: list[str] = []

    with _busy(kb_dir) as finish_add:

        async def run_turn(agent, session, user_input, *args, **kwargs) -> None:
            seen.append(_log(kb_dir))
            finish_add()

        await _chat(kb_dir, prompt, run_turn)

    assert "query | first" not in seen[0]
    assert seen[1].index("query | first") < seen[1].index("query | second")


@pytest.mark.asyncio
async def test_with_a_free_knowledge_base_the_question_is_logged_before_the_answer(tmp_path):
    kb_dir = _kb(tmp_path)
    seen: list[str] = []

    async def run_turn(*args, **kwargs) -> None:
        seen.append(_log(kb_dir))

    await _chat(kb_dir, _Prompt("hello"), run_turn)

    assert "query | hello" in seen[0]


@pytest.mark.asyncio
async def test_save_says_busy_instead_of_waiting(tmp_path, monkeypatch):
    kb_dir = _kb(tmp_path)
    monkeypatch.setattr(chat, "_SAVE_WAIT_SECONDS", 0.2)
    session = ChatSession.new(kb_dir, "fake/m", "en")
    session.record_turn("q", "a", [])
    printed: list[str] = []
    monkeypatch.setattr(chat, "_fmt", lambda style, *parts: printed.extend(p[1] for p in parts))

    with _busy(kb_dir):
        started = time.monotonic()
        result = await chat._handle_slash("/save", kb_dir, session, None)
        elapsed = time.monotonic() - started

    assert result is None
    assert elapsed < 2.0
    assert any("knowledge base is busy" in text for text in printed)
    assert not any("Saved to" in text for text in printed)


@pytest.mark.asyncio
async def test_questions_that_never_got_into_the_log_are_named_at_the_end(tmp_path, monkeypatch):
    kb_dir = _kb(tmp_path)
    monkeypatch.setattr(chat, "_EXIT_LOG_WAIT_SECONDS", 0.2)

    async def run_turn(*args, **kwargs) -> None:
        pass

    with _busy(kb_dir):
        printed = await _chat(kb_dir, _Prompt("Что такое Їжак?", "second"), run_turn)

    assert _log(kb_dir) == ""
    message = next(text for text in printed if "wiki/log.md" in text)
    assert "Bye" in printed[-1]  # the last line, not in front of the message (#877)
    assert "  Что такое Їжак?\n  second\n" in message
    assert "openkb chat --list" in message


@pytest.mark.asyncio
async def test_nothing_is_said_when_all_questions_are_in_the_log(tmp_path):
    kb_dir = _kb(tmp_path)

    async def run_turn(*args, **kwargs) -> None:
        pass

    printed = await _chat(kb_dir, _Prompt("hello"), run_turn)

    assert not any("log.md" in text for text in printed)


@pytest.mark.asyncio
async def test_save_does_not_say_busy_when_locks_do_not_work(tmp_path, monkeypatch):
    kb_dir = _kb(tmp_path)
    monkeypatch.setattr(chat, "_SAVE_WAIT_SECONDS", 0.1)
    session = ChatSession.new(kb_dir, "fake/m", "en")
    session.record_turn("q", "a", [])

    def no_locks(*args, **kwargs) -> None:
        raise portalocker.LockException("no locks available")

    monkeypatch.setattr("openkb.locks.portalocker.lock", no_locks)

    printed: list[str] = []
    monkeypatch.setattr(chat, "_fmt", lambda style, *parts: printed.extend(p[1] for p in parts))
    assert await chat._handle_slash("/save", kb_dir, session, None) is None
    assert "no locks available" in printed[0] and "busy" not in printed[0]


@pytest.mark.asyncio
async def test_the_wait_at_the_end_is_announced(tmp_path):
    kb_dir = _kb(tmp_path)

    async def run_turn(*args, **kwargs) -> None:
        pass

    with _busy(kb_dir) as finish_add:
        threading.Timer(1.2, finish_add).start()
        printed = await _chat(kb_dir, _Prompt("hello"), run_turn)

    assert "query | hello" in _log(kb_dir)
    assert any("waiting to save" in text for text in printed)
    assert not any("could not be written" in text for text in printed)


def test_ctrl_c_ends_the_wait_and_still_names_the_questions(tmp_path, monkeypatch):
    kb_dir = _kb(tmp_path)
    monkeypatch.setattr(chat, "_EXIT_LOG_WAIT_SECONDS", 20.0)
    printed: list[str] = []

    async def loop(kb_dir, session, pending_log, **kwargs) -> None:
        pending_log.append("Їжак?")

    def fmt(style, *parts) -> None:
        printed.extend(p[1] for p in parts)
        if "waiting" in parts[0][1]:
            threading.Timer(0.3, signal.raise_signal, [signal.SIGINT]).start()

    monkeypatch.setattr(chat, "_chat_loop", loop)
    monkeypatch.setattr(chat, "_fmt", fmt)
    session = ChatSession.new(kb_dir, "fake/m", "en")
    # A test run in the background of a shell ignores the signal.
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with _busy(kb_dir):
            started = time.monotonic()
            with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
                asyncio.run(chat.run_chat(kb_dir, session, no_color=True))
            elapsed = time.monotonic() - started
    finally:
        signal.signal(signal.SIGINT, before)

    assert elapsed < 10
    assert any("Їжак?" in text and "could not be written" in text for text in printed)


def test_an_interrupt_inside_the_wait_still_names_the_questions(tmp_path, monkeypatch):
    printed: list[str] = []

    def interrupted(*args, **kwargs) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(chat, "_log_questions", interrupted)
    monkeypatch.setattr(chat, "_fmt", lambda style, *parts: printed.extend(p[1] for p in parts))
    chat._log_rest(tmp_path, ["second"], use_color=False)

    assert "  second\n" in printed[-1]
