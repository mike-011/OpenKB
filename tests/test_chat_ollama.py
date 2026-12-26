"""A turn of the terminal chat against a fake Ollama server (#558)."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from openkb.agent import chat
from openkb.agent.chat_session import ChatSession


@pytest.fixture
def ollama(monkeypatch):
    """A server that gives ``answers`` one after another and keeps the questions."""
    answers: list[dict] = []
    asked: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()
            if self.path != "/api/chat":  # LiteLLM asks what the model can do
                self.wfile.write(b'{"capabilities": ["tools"], "model_info": {}}')
                return
            asked.append(body)
            message = {"role": "assistant", "content": "", **answers.pop(0)}
            for part in (
                {"message": message, "done": False},
                {"message": {"role": "assistant", "content": ""}, "done": True},
            ):
                line = {"model": "x", "created_at": "2026-01-01T00:00:00Z", **part}
                self.wfile.write(json.dumps(line).encode() + b"\n")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("OLLAMA_API_BASE", base)
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    yield answers, asked
    server.shutdown()
    server.server_close()


def _ask(kb_dir, question: str) -> ChatSession:
    session = ChatSession.new(kb_dir, "ollama/x", "en")
    agent = chat.build_chat_agent(kb_dir, session.model)
    asyncio.run(chat._run_turn(agent, session, question, chat._build_style(False), config={}))
    return session


def test_a_question_is_answered(kb_dir, ollama, capsys):
    answers, _ = ollama
    answers.append({"content": "A wiki."})
    session = _ask(kb_dir, "What is this?")
    assert "A wiki." in capsys.readouterr().out
    assert session.assistant_texts == ["A wiki."]


def test_a_tool_that_does_not_exist_is_repeated(kb_dir, ollama, capsys):
    answers, asked = ollama
    call = {"function": {"name": "search_the_web", "arguments": {"q": "wiki"}}}
    answers += [{"content": "One moment.", "tool_calls": [call]}, {"content": "A wiki."}]
    session = _ask(kb_dir, "What is this?")
    assert len(asked) == 2
    assert "the partial text above is discarded" in capsys.readouterr().out
    assert session.assistant_texts == ["A wiki."]
