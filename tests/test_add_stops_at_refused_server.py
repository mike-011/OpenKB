"""A folder add stops when nothing listens at the address of the model (#1045)."""

from __future__ import annotations

import asyncio
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
import yaml
from click.testing import CliRunner
from prompt_toolkit.styles import Style

from openkb.add_failure import forget_failure, note_failure, refused_server, skip_code
from openkb.agent import retry_policy
from openkb.agent.chat import _run_add
from openkb.cli import cli


@pytest.fixture
def dead_port():
    """A port that is ours but not listened on: a connection is refused."""
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        yield taken.getsockname()[1]


@pytest.fixture
def papers(tmp_path_factory):
    folder = tmp_path_factory.mktemp("papers")
    for name in ("a", "b", "c"):
        (folder / f"{name}.md").write_text(f"# {name}\n\nRemus keeps the minutes.\n")
    return folder


@pytest.fixture
def kb(kb_dir, monkeypatch):
    monkeypatch.setattr(retry_policy, "backoff_seconds", lambda _attempt: 0)
    monkeypatch.setenv("LLM_API_KEY", "sk-test-0000")
    return kb_dir


def _use(kb, monkeypatch, address: str, model: str = "openai/test-model") -> None:
    config = kb / ".openkb" / "config.yaml"
    settings = yaml.safe_load(config.read_text()) or {}
    config.write_text(yaml.safe_dump({**settings, "model": model}))
    monkeypatch.setenv("OPENAI_API_BASE", address)
    monkeypatch.setenv("OLLAMA_API_BASE", address)


def _add(kb, target) -> tuple[int, str]:
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "add", str(target)])
    return result.exit_code, result.output


@pytest.mark.parametrize("model", ["openai/test-model", "ollama_chat/test-model"])
def test_the_first_refused_document_ends_the_folder(kb, papers, monkeypatch, dead_port, model):
    _use(kb, monkeypatch, f"http://user:secret@127.0.0.1:{dead_port}/v1", model)
    code, output = _add(kb, papers)
    assert code == 1
    assert re.findall(r"Adding: (\S+)", output) == ["a.md"], output
    assert "Failed: 1," in output
    assert f"the model server at http://127.0.0.1:{dead_port} refuses connections" in output
    assert "2 more file(s) were not tried" in output
    assert "secret" not in output


def test_the_chat_stops_too(kb, papers, monkeypatch, dead_port, capsys):
    _use(kb, monkeypatch, f"http://127.0.0.1:{dead_port}/v1")
    asyncio.run(_run_add(str(papers), kb, Style.from_dict({})))
    output = capsys.readouterr().out
    assert re.findall(r"Adding: (\S+)", output) == ["a.md"], output
    assert "2 more file(s) were not tried" in output


def test_a_server_that_answers_with_an_error_stops_nothing(kb, papers, monkeypatch):
    class Broken(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_error(502)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Broken) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        _use(kb, monkeypatch, f"http://127.0.0.1:{server.server_port}/v1")
        code, output = _add(kb, papers)
        server.shutdown()
    assert code == 1
    assert re.findall(r"Adding: (\S+)", output) == ["a.md", "b.md", "c.md"], output
    assert "not tried" not in output


def test_a_single_file_and_the_last_one_leave_nothing_out(kb, papers, monkeypatch, dead_port):
    _use(kb, monkeypatch, f"http://127.0.0.1:{dead_port}/v1")
    for name in ("b.md", "c.md"):
        (papers / name).unlink()
    for target in (papers / "a.md", papers):
        code, output = _add(kb, target)
        assert code == 1
        assert "not tried" not in output


def _error(cause: BaseException, request: httpx.Request | None) -> httpx.ConnectError:
    error = httpx.ConnectError("no", request=request)
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("error", "address"),
    [
        (
            _error(ConnectionRefusedError(), httpx.Request("POST", "http://me:pw@[::1]:9/v1?k=1")),
            "the model server at http://[::1]:9",
        ),
        (_error(socket.gaierror(), httpx.Request("POST", "http://gpu.noname099.xyz/v1")), None),
        (_error(TimeoutError(), httpx.Request("POST", "http://127.0.0.1:9/v1")), None),
        (_error(ConnectionRefusedError(), None), None),
        (ConnectionRefusedError(), None),
    ],
    ids=["refused", "unknown name", "timeout", "no request", "not the model server"],
)
def test_only_a_refused_connection_to_the_model_counts(error, address):
    note_failure(error)
    assert refused_server() == address
    note_failure("partial")
    assert refused_server() is None


@pytest.fixture(scope="module")
def outcome_of_an_earlier_add():
    """A module fixture runs before the autouse fixtures of the test."""
    note_failure("empty")
    yield
    forget_failure()


def test_a_test_starts_without_the_outcome_of_the_last_add(outcome_of_an_earlier_add):
    assert skip_code() is None
