"""Ctrl-C stops the answer or the command, not the terminal chat (#559)."""

from __future__ import annotations

import asyncio
import signal
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import openkb.agent.chat as chat
from openkb.agent.chat_session import ChatSession


def _press_ctrl_c() -> None:
    """Do what Python does on Ctrl-C: call the handler that is installed now.

    No signal is sent, so the test runner cannot be hit by it."""
    handler = signal.getsignal(signal.SIGINT)
    assert callable(handler)
    handler(signal.SIGINT, None)


class _Prompt:
    """Gives ``lines`` one after another, then ends the chat like Ctrl-D."""

    def __init__(self, *lines: str | type[BaseException]) -> None:
        self.lines = list(lines)
        self.handlers: list[object] = []

    async def prompt_async(self) -> str:
        self.handlers.append(signal.getsignal(signal.SIGINT))
        line = self.lines.pop(0) if self.lines else EOFError
        if isinstance(line, str):
            return line
        raise line


class _Chat:
    def __init__(self, kb_dir: Path) -> None:
        self.kb_dir = kb_dir
        self.session = ChatSession.new(kb_dir, "fake/m", "en")
        self.printed: list[str] = []
        self.interrupted = False  # the program was ended by Ctrl-C

    def run(self, prompt: _Prompt) -> None:
        def fmt(style, *parts) -> None:
            self.printed.extend(text for _, text in parts)

        with (
            patch("openkb.agent.chat.build_chat_agent", return_value=object()),
            patch("openkb.agent.chat._print_header"),
            patch("openkb.agent.chat._make_prompt_session", return_value=prompt),
            patch("openkb.agent.chat._fmt", new=fmt),
        ):
            try:
                asyncio.run(chat.run_chat(self.kb_dir, self.session, no_color=True))
            except KeyboardInterrupt:
                self.interrupted = True

    def count(self, text: str) -> int:
        return sum(text in part for part in self.printed)


@pytest.fixture
def terminal(tmp_path) -> _Chat:
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: fake/m\n", encoding="utf-8")
    (tmp_path / "wiki").mkdir()
    return _Chat(tmp_path)


async def _interrupted_work(*args, **kwargs) -> None:
    _press_ctrl_c()
    await asyncio.wait_for(asyncio.Event().wait(), timeout=5)


def _interrupted_answer(*args, **kwargs) -> SimpleNamespace:
    async def stream_events():
        await _interrupted_work()
        yield None

    return SimpleNamespace(stream_events=stream_events)


def test_ctrl_c_aborts_the_answer_and_the_chat_goes_on(terminal):
    prompt = _Prompt("first", "second")
    with patch("agents.Runner.run_streamed", new=_interrupted_answer):
        terminal.run(prompt)

    assert not terminal.interrupted
    assert terminal.count("[aborted]") == 2
    assert len(prompt.handlers) == 3  # the prompt came back after both answers
    assert len(set(prompt.handlers)) == 1  # and Ctrl-C works there as before
    assert terminal.session.turn_count == 2  # both stopped questions are kept (#865)


def test_ctrl_c_aborts_a_command_and_the_chat_goes_on(terminal):
    prompt = _Prompt("/lint", "/lint")
    with patch("openkb.cli.run_lint", new=_interrupted_work):
        terminal.run(prompt)

    assert not terminal.interrupted
    assert terminal.count("[aborted]") == 2
    assert len(prompt.handlers) == 3


def test_ctrl_c_during_add_says_that_the_open_document_is_finished(terminal, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    for name in ("a.md", "b.md"):
        (docs / name).write_text("# Doc", encoding="utf-8")
    added: list[str] = []
    aborted = threading.Event()

    def add(path: Path, kb_dir: Path) -> None:
        loop.call_soon_threadsafe(_press_ctrl_c)
        aborted.wait(timeout=5)
        added.append(path.name)

    class _AddPrompt(_Prompt):
        async def prompt_async(self) -> str:
            nonlocal loop
            loop = asyncio.get_running_loop()
            if not self.lines:
                assert added == []  # the prompt is back while the add still runs
                aborted.set()
            return await super().prompt_async()

    loop: asyncio.AbstractEventLoop
    with patch("openkb.cli.add_single_file", new=add):
        terminal.run(_AddPrompt(f"/add {docs}"))

    assert not terminal.interrupted
    assert terminal.count("[aborted]") == 1
    assert terminal.count("a.md is still being added in the background") == 1
    assert added == ["a.md"]  # finished, and the next document was not started


def test_a_second_ctrl_c_ends_the_program_if_the_command_does_not_stop(terminal):
    async def stubborn(*args) -> None:
        _press_ctrl_c()
        _press_ctrl_c()

    with patch("openkb.cli.run_lint", new=stubborn):
        terminal.run(_Prompt("/lint"))

    assert terminal.interrupted


def test_ctrl_c_twice_at_the_prompt_ends_the_chat(terminal):
    prompt = _Prompt("question", KeyboardInterrupt, KeyboardInterrupt, "not asked")
    with patch("agents.Runner.run_streamed", new=_interrupted_answer):
        terminal.run(prompt)

    assert terminal.count("[aborted]") == 1
    assert terminal.count("Press Ctrl-C again to exit") == 1
    assert terminal.count("Bye.") == 1
    assert prompt.lines == ["not asked"]
