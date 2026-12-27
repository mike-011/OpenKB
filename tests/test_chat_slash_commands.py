"""Tests for slash commands in the chat REPL."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from prompt_toolkit.styles import Style

from openkb.agent.chat import _handle_slash, _run_add, run_chat
from openkb.agent.chat_session import ChatSession


def _setup_kb(tmp_path: Path) -> Path:
    """Create a minimal KB structure and return kb_dir."""
    kb_dir = tmp_path
    (kb_dir / "raw").mkdir()
    (kb_dir / "wiki" / "sources" / "images").mkdir(parents=True)
    (kb_dir / "wiki" / "summaries").mkdir(parents=True)
    (kb_dir / "wiki" / "concepts").mkdir(parents=True)
    (kb_dir / "wiki" / "reports").mkdir(parents=True)
    openkb_dir = kb_dir / ".openkb"
    openkb_dir.mkdir()
    (openkb_dir / "config.yaml").write_text("model: gpt-4o-mini\n")
    (openkb_dir / "hashes.json").write_text(json.dumps({}))
    return kb_dir


def _make_session(kb_dir: Path) -> ChatSession:
    return ChatSession.new(kb_dir, "gpt-4o-mini", "en")


_STYLE = Style.from_dict({})


def _collect_fmt():
    """Return (patch, collected) where collected is a list of printed strings."""
    collected: list[str] = []

    def _fake_fmt(_style, *fragments):
        for _cls, text in fragments:
            collected.append(text)

    return patch("openkb.agent.chat._fmt", _fake_fmt), collected


# --- /status and /list use click.echo, captured by capsys ---


@pytest.mark.asyncio
async def test_slash_status(tmp_path, capsys):
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    result = await _handle_slash("/status", kb_dir, session, _STYLE)
    assert result is None
    output = capsys.readouterr().out
    assert "Knowledge Base Status" in output


@pytest.mark.asyncio
async def test_slash_list_empty(tmp_path, capsys):
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    result = await _handle_slash("/list", kb_dir, session, _STYLE)
    assert result is None
    output = capsys.readouterr().out
    assert "No documents indexed yet" in output


@pytest.mark.asyncio
async def test_slash_list_with_docs(tmp_path, capsys):
    kb_dir = _setup_kb(tmp_path)
    hashes = {"abc": {"name": "paper.pdf", "type": "pdf"}}
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps(hashes))
    session = _make_session(kb_dir)
    result = await _handle_slash("/list", kb_dir, session, _STYLE)
    assert result is None
    output = capsys.readouterr().out
    assert "paper.pdf" in output


# --- /add, /exit, /clear, /help, /unknown use _fmt → need patching ---


@pytest.mark.asyncio
async def test_slash_add_missing_arg(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    p, collected = _collect_fmt()
    with p:
        result = await _handle_slash("/add", kb_dir, session, _STYLE)
    assert result is None
    assert any("Usage: /add <path>" in s for s in collected)


@pytest.mark.asyncio
async def test_slash_add_nonexistent_path(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    p, collected = _collect_fmt()
    with p:
        result = await _handle_slash("/add /no/such/path", kb_dir, session, _STYLE)
    assert result is None
    assert any("Path does not exist" in s for s in collected)


@pytest.mark.asyncio
async def test_slash_add_unsupported_type(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    bad_file = tmp_path / "file.xyz"
    bad_file.write_text("data")
    session = _make_session(kb_dir)
    p, collected = _collect_fmt()
    with p:
        result = await _handle_slash(f"/add {bad_file}", kb_dir, session, _STYLE)
    assert result is None
    assert any("Unsupported file type" in s for s in collected)


@pytest.mark.asyncio
async def test_slash_add_single_file(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    doc = tmp_path / "test.md"
    doc.write_text("# Hello")
    p, _collected = _collect_fmt()
    with p, patch("openkb.cli.add_single_file") as mock_add:
        await _run_add(str(doc), kb_dir, _STYLE)
        mock_add.assert_called_once_with(doc, kb_dir)


@pytest.mark.asyncio
async def test_slash_add_does_not_show_the_login_of_a_link(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    p, collected = _collect_fmt()
    with p:
        added = await _run_add("https://harry:s3cret@noname099.xyz/a.pdf", kb_dir, _STYLE)
    assert added is False
    output = "".join(collected)
    assert "A login in a link" in output
    assert "s3cret" not in output


@pytest.mark.asyncio
async def test_slash_add_directory_with_progress(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "a.md").write_text("# A")
    (docs_dir / "b.txt").write_text("B")
    (docs_dir / "skip.xyz").write_text("skip")
    p, collected = _collect_fmt()
    with p, patch("openkb.cli.add_single_file") as mock_add:
        await _run_add(str(docs_dir), kb_dir, _STYLE)
        assert mock_add.call_count == 2
    output = "".join(collected)
    assert "Found 2 supported file(s)" in output
    assert "[1/2]" in output
    assert "[2/2]" in output


@pytest.mark.asyncio
async def test_slash_lint(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    with patch("openkb.cli.run_lint", new_callable=AsyncMock, return_value=tmp_path / "report.md"):
        result = await _handle_slash("/lint", kb_dir, session, _STYLE)
    assert result is None


@pytest.mark.asyncio
async def test_run_chat_handles_ctrl_c_during_slash_command(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)

    class _FakePromptSession:
        def __init__(self) -> None:
            self.calls = 0

        async def prompt_async(self) -> str:
            self.calls += 1
            if self.calls == 1:
                return "/lint"
            raise EOFError

    prompt = _FakePromptSession()
    p, collected = _collect_fmt()
    with (
        p,
        patch("openkb.agent.chat.build_chat_agent", return_value=object()),
        patch("openkb.agent.chat._print_header"),
        patch("openkb.agent.chat._make_prompt_session", return_value=prompt),
        patch(
            "openkb.agent.chat._handle_slash", new_callable=AsyncMock, side_effect=KeyboardInterrupt
        ),
    ):
        await run_chat(kb_dir, session, no_color=True)

    assert prompt.calls == 2
    assert any("[aborted]" in s for s in collected)


@pytest.mark.asyncio
async def test_slash_unknown(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    p, collected = _collect_fmt()
    with p:
        result = await _handle_slash("/foobar", kb_dir, session, _STYLE)
    assert result is None
    assert any("Unknown command" in s for s in collected)


@pytest.mark.asyncio
async def test_slash_exit(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    p, _collected = _collect_fmt()
    with p:
        result = await _handle_slash("/exit", kb_dir, session, _STYLE)
    assert result == "exit"


@pytest.mark.asyncio
async def test_slash_clear(tmp_path):
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    p, _collected = _collect_fmt()
    with p:
        result = await _handle_slash("/clear", kb_dir, session, _STYLE)
    assert result == "new_session"


# --- /add must refresh the agent's pre-loaded catalog (#199) ---


@pytest.mark.asyncio
async def test_slash_add_success_requests_agent_rebuild(tmp_path):
    """Regression (#199): after a successful /add the REPL must rebuild the
    chat agent so its pre-loaded index.md catalog reflects the new document."""
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    doc = tmp_path / "test.md"
    doc.write_text("# Hello")
    p, _collected = _collect_fmt()
    with p, patch("openkb.cli.add_single_file"):
        result = await _handle_slash(f"/add {doc}", kb_dir, session, _STYLE)
    assert result == "rebuild_agent"


@pytest.mark.asyncio
async def test_run_chat_rebuilds_agent_after_add(tmp_path):
    """Regression (#199): the REPL's long-lived agent carried a stale catalog
    after an in-chat /add. The agent must be rebuilt right after the add."""
    kb_dir = _setup_kb(tmp_path)
    session = _make_session(kb_dir)
    doc = tmp_path / "doc.md"
    doc.write_text("# Doc")

    class _FakePromptSession:
        def __init__(self) -> None:
            self.calls = 0

        async def prompt_async(self) -> str:
            self.calls += 1
            if self.calls == 1:
                return f"/add {doc}"
            raise EOFError

    prompt = _FakePromptSession()
    p, _collected = _collect_fmt()
    with (
        p,
        patch("openkb.agent.chat.build_chat_agent", return_value=object()) as mock_build,
        patch("openkb.agent.chat._print_header"),
        patch("openkb.agent.chat._make_prompt_session", return_value=prompt),
        patch("openkb.cli.add_single_file"),
    ):
        await run_chat(kb_dir, session, no_color=True)

    # Initial build + one rebuild after the successful /add.
    assert mock_build.call_count == 2


def test_save_transcript_strips_ghost_wikilinks(tmp_path):
    """`/save` writes the chat transcript to wiki/explorations/. Assistant
    responses may contain [[wikilinks]] to pages that don't exist on disk
    (the agent's instructions encourage wikilinks but its view of which
    pages exist can drift). The save path strips them before writing so
    `openkb lint` doesn't surface them as broken links on the next run.
    """
    from openkb.agent.chat import _save_transcript

    kb_dir = _setup_kb(tmp_path)
    # A real concept page on disk → valid wikilink target.
    (kb_dir / "wiki" / "concepts" / "attention.md").write_text(
        "# Attention\n",
        encoding="utf-8",
    )

    session = _make_session(kb_dir)
    session.user_turns = ["What is a transformer?"]
    session.assistant_texts = [
        "A transformer uses [[concepts/attention]] to model relationships. "
        "Unlike [[concepts/rnn]], it processes tokens in parallel and relies "
        "on [[concepts/positional-encoding]] for order."
    ]
    session.title = "transformer-q"

    path = _save_transcript(kb_dir, session, name=None)

    text = path.read_text(encoding="utf-8")
    # Valid link preserved
    assert "[[concepts/attention]]" in text
    # Ghost links stripped to plain text
    assert "[[concepts/rnn]]" not in text
    assert "rnn" in text
    assert "[[concepts/positional-encoding]]" not in text
    assert "positional encoding" in text
    # User turn preserved verbatim (not stripped)
    assert "What is a transformer?" in text


def _chat_saying(kb_dir, text):
    session = _make_session(kb_dir)
    session.user_turns = [text]
    session.assistant_texts = ["an answer"]
    session.title = text
    return session


def test_save_transcript_never_overwrites_another_chat(tmp_path):
    """(#562) Two chats of one day that start the same way get their own files."""
    from openkb.agent.chat import _save_transcript

    kb_dir = _setup_kb(tmp_path)
    first, second = _chat_saying(kb_dir, "hello"), _chat_saying(kb_dir, "hello")
    second.id = first.id + "-other"
    first_path = _save_transcript(kb_dir, first, name=None)
    first_text = first_path.read_text(encoding="utf-8")
    second_path = _save_transcript(kb_dir, second, name=None)

    assert second_path != first_path
    assert first_path.read_text(encoding="utf-8") == first_text

    # Saving a chat again updates its own file.
    second.user_turns.append("one more question")
    second.assistant_texts.append("one more answer")
    assert _save_transcript(kb_dir, second, name=None) == second_path
    assert "one more answer" in second_path.read_text(encoding="utf-8")
    assert len(list(first_path.parent.iterdir())) == 2


def test_save_transcript_keeps_letters_of_all_scripts(tmp_path):
    from openkb.agent.chat import _save_transcript

    kb_dir = _setup_kb(tmp_path)
    path = _save_transcript(kb_dir, _chat_saying(kb_dir, "x"), name="Привіт, 世界!")
    assert path.name.startswith("привіт-世界-")
