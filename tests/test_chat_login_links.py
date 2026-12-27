"""A password in a link typed in the terminal chat is not written to disk (#843)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from openkb.agent.chat import run_chat
from openkb.agent.chat_session import ChatSession
from openkb.cli import cli
from openkb.login_links import without_logins

SECRET = "hunter2secret"
LINK = f"https://alice:{SECRET}@example.com/a.pdf"
CLEAN = "https://example.com/a.pdf"


def _kb(tmp_path: Path) -> Path:
    (tmp_path / "wiki").mkdir()
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: test/model\n", encoding="utf-8")
    return tmp_path


def _chat(kb_dir: Path, *lines: str) -> tuple[ChatSession, list]:
    """Type ``lines`` into a real prompt; the model repeats each question."""
    session = ChatSession.new(kb_dir, "test/model", "en")
    seen: list = []

    async def events(agent, new_input, **kwargs):
        question = new_input[-1]["content"]
        seen.append(question)
        answer = f"You asked: {question}"
        history = [*new_input, {"role": "assistant", "content": answer}]
        yield {"event": "final", "data": {"answer": answer, "history": history}}

    with (
        patch("openkb.agent.chat.build_chat_agent", return_value=object()),
        patch("openkb.agent.chat._print_header"),
        patch("openkb.agent.chat.iter_agent_response_events", events),
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text("".join(f"{line}\r" for line in (*lines, "/exit")))
        asyncio.run(asyncio.wait_for(run_chat(kb_dir, session, no_color=True), 30))
    return session, seen


def test_a_long_run_of_colons_is_kept():
    # Took minutes with a pattern that went back at every colon.
    text = "ab://" + ":" * 200_000
    assert without_logins(text) == text
    assert without_logins(f"{text}{SECRET}@host.org/x") == "ab://host.org/x"


def _read(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    assert "example.com/a.pdf" in text  # the line itself is kept
    return text


def test_history_file_holds_the_link_without_the_login(tmp_path):
    kb_dir = _kb(tmp_path)
    _chat(kb_dir, f"/add {LINK}")
    text = _read(kb_dir / ".openkb" / "chat_history")
    assert SECRET not in text
    assert f"+/add {CLEAN}" in text


def test_session_file_holds_no_password(tmp_path):
    kb_dir = _kb(tmp_path)
    session, seen = _chat(kb_dir, f"what is in {LINK}")
    assert SECRET not in _read(session.path)
    assert seen == [f"what is in {LINK}"]  # the model gets the line as typed


def test_operations_log_holds_no_password(tmp_path):
    kb_dir = _kb(tmp_path)
    _chat(kb_dir, f"what is in {LINK}")
    assert SECRET not in _read(kb_dir / "wiki" / "log.md")


def test_saved_transcript_holds_no_password(tmp_path):
    kb_dir = _kb(tmp_path)
    _chat(kb_dir, f"what is in {LINK}", "/save")
    (transcript,) = (kb_dir / "wiki" / "explorations").glob("*.md")
    assert SECRET not in _read(transcript)
    assert SECRET not in transcript.name


def test_transcript_name_holds_no_password(tmp_path):
    kb_dir = _kb(tmp_path)
    _chat(kb_dir, "hello", f"/save about {LINK}")
    (transcript,) = (kb_dir / "wiki" / "explorations").glob("*.md")
    assert SECRET not in transcript.name and "example-com-a-pdf" in transcript.name


def _check_exploration(kb_dir: Path) -> None:
    (page,) = (kb_dir / "wiki" / "explorations").glob("[!.]*.md")
    assert page.name == "https-example-com-a-pdf.md"
    assert page.read_text(encoding="utf-8") == (
        f'---\nquery: "что в {CLEAN}"\n---\n\nYou asked: что в {CLEAN}\n'
    )


def test_saved_answer_holds_no_password(tmp_path):
    """``openkb query --save`` (#888)."""
    kb_dir = _kb(tmp_path)
    question = f"что в {LINK}"
    with (
        patch("openkb.cli._stream_to_tty", return_value=False),
        patch("openkb.cli._setup_llm_key"),
        patch("openkb.agent.query.run_query", return_value=f"You asked: {question}") as asked,
    ):
        args = ["--kb-dir", str(kb_dir), "query", question, "--save"]
        assert CliRunner().invoke(cli, args).exit_code == 0
    assert asked.call_args.args[0] == question  # the model gets it as typed
    _check_exploration(kb_dir)


@pytest.mark.parametrize("stream", [True, False])
def test_saved_answer_of_the_api_holds_no_password(tmp_path, monkeypatch, stream):
    """The REST ``save`` option, with and without streaming (#888)."""
    from fastapi.testclient import TestClient

    from openkb import api

    kb_dir = _kb(tmp_path)
    question = f"что в {LINK}"

    async def run_query(*args, **kwargs):
        return f"You asked: {question}"

    async def events(*args, **kwargs):
        yield {"event": "final", "data": {"answer": f"You asked: {question}", "history": []}}

    monkeypatch.setenv("OPENKB_API_TOKEN", "t")
    monkeypatch.setattr(api, "_resolve_kb", lambda name: kb_dir)
    monkeypatch.setattr("openkb.api.run_query", run_query)
    monkeypatch.setattr("openkb.api_helpers.build_query_agent", lambda *a, **k: None)
    monkeypatch.setattr("openkb.api_helpers.iter_agent_response_events", events)
    with TestClient(api.create_app(), base_url="http://127.0.0.1") as client:
        reply = client.post(
            "/api/v1/query",
            json={"kb": "kb", "question": question, "save": True, "stream": stream},
            headers={"Authorization": "Bearer t"},
        )
    assert reply.status_code == 200, reply.text
    _check_exploration(kb_dir)


@pytest.mark.parametrize(
    "typed, kept",
    [
        ("HTTPS://bob:pa/ss@host.org/x", "HTTPS://host.org/x"),
        ("https://u:p@ss@host.org/x", "https://host.org/x"),
        (f"https://a.org/b,https://u:{SECRET}@host.org", "https://a.org/b,https://host.org"),
        ('{"url":"https://a.org","mail":"me@b.org"}', '{"url":"https://a.org","mail":"me@b.org"}'),
        ("https://medium.com/@who/post me@b.org", "https://medium.com/@who/post me@b.org"),
        # Mistyped links and other schemes, as in the message of /add (#839).
        (f"/add https:/u:{SECRET}@host.org/x", "/add https:/host.org/x"),
        (f"/add https:u:{SECRET}@host.org/x", "/add https:host.org/x"),
        (f"/add https:\\\\u:{SECRET}@host.org/x", "/add https:\\\\host.org/x"),
        (f'/add "https://u:{SECRET}@host.org/x"', '/add "https://host.org/x"'),
        (f"/add \u200bhttps://u:{SECRET}@host.org/x", "/add \u200bhttps://host.org/x"),
        (f"/add https://https:/u:{SECRET}@host.org/x", "/add https://https:/host.org/x"),
        (f"/add ftp://u:{SECRET}@host.org/x", "/add ftp://host.org/x"),
        (f"/add https://u:{SECRET}\uff20host.org/x", "/add https://host.org/x"),
        ("ssh://git@host.org/x file:///home/me@b/x", "ssh://git@host.org/x file:///home/me@b/x"),
        ("C:\\Users\\me@b\\x note: me@b.org", "C:\\Users\\me@b\\x note: me@b.org"),
        # A mail address right after a link is not a login of it.
        ("|https://a.org|me@b.org|", "|https://a.org|me@b.org|"),
        ("[x](https://a.org),me@b.org", "[x](https://a.org),me@b.org"),
        ("'ftp://кіт.укр','me@b.org'", "'ftp://кіт.укр','me@b.org'"),
        (
            f"|https://a.org|me@b.org|https://u:{SECRET}@host.org|",
            "|https://a.org|me@b.org|https://host.org|",
        ),
        (f"https://john.doe,x:{SECRET}@host.org/x", "https://host.org/x"),
        (f"https://john.doe:1|{SECRET}@host.org/x", "https://host.org/x"),
        ("http: me@b.org, see s3://b/a:1@2", "http: me@b.org, see s3://b/a:1@2"),
    ],
)
def test_only_the_login_is_cut(tmp_path, typed, kept):
    kb_dir = _kb(tmp_path)
    _chat(kb_dir, typed)
    assert f"+{kept}\n" in (kb_dir / ".openkb" / "chat_history").read_text(encoding="utf-8")
