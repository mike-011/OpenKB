"""The ``generation:`` setting is removed (#668).

No request of OpenKB CE carries a sampling parameter, and a ``config.yaml``
that still has the key loads with one warning. A local HTTP server plays the
model and records the request bodies.
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from openkb.agent.chat import run_chat
from openkb.agent.chat_session import ChatSession
from openkb.agent.query import run_query
from openkb.api import create_app
from openkb.config import resolve_effective_config

_SAMPLING = {"temperature", "top_p", "top_k", "seed", "num_predict", "max_tokens"}
_OLD_SETTING = (
    "generation:\n  temperature: 0.2\n  top_p: 0.9\n"
    "  options: {seed: 42, temperature: 0, num_predict: 5}\n"
)


def _openai_reply(body: dict) -> tuple[str, str]:
    reply = {"id": "c1", "created": 1, "model": "m"}
    message = {"role": "assistant", "content": "the answer"}
    if not body.get("stream"):
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        full = {**reply, "object": "chat.completion", "choices": [choice], "usage": usage}
        return "application/json", json.dumps(full)
    first = {"index": 0, "delta": message, "finish_reason": None}
    last = {"index": 0, "delta": {}, "finish_reason": "stop"}
    frames = [
        json.dumps({**reply, "object": "chat.completion.chunk", "choices": [choice]})
        for choice in (first, last)
    ]
    return "text/event-stream", "".join(f"data: {frame}\n\n" for frame in [*frames, "[DONE]"])


def _ollama_reply() -> tuple[str, str]:
    return "application/json", json.dumps(
        {
            "model": "m",
            "message": {"role": "assistant", "content": "the answer"},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 1,
            "eval_count": 1,
        }
    )


@pytest.fixture
def model_server(monkeypatch):
    """A fake OpenAI-compatible and Ollama server; yields ``(url, bodies)``."""
    bodies: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/chat":
                bodies.append(body)
                kind, data = _ollama_reply()
            else:
                if self.path.endswith("/chat/completions"):
                    bodies.append(body)
                kind, data = _openai_reply(body)
            payload = data.encode()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("OLLAMA_API_BASE", url)
    monkeypatch.setenv("OPENAI_API_BASE", f"{url}/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1")
    yield url, bodies
    server.shutdown()
    server.server_close()
    thread.join()


def _configure(kb_dir, model: str, url: str) -> None:
    (kb_dir / ".openkb" / "config.yaml").write_text(
        f"model: {model}\nollama: {{tool_call_retries: 0}}\n{_OLD_SETTING}", encoding="utf-8"
    )
    (kb_dir / ".env").write_text(f"LLM_API_KEY=k\nOPENAI_API_BASE={url}/v1\n", encoding="utf-8")


def _assert_no_sampling(bodies: list[dict]) -> None:
    assert bodies
    for body in bodies:
        assert not _SAMPLING & body.keys()
        assert not _SAMPLING & set(body.get("options", {}))


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["openai/test-model", "ollama_chat/m"])
@pytest.mark.parametrize("stream", [False, True])
async def test_query_sends_no_sampling_parameter(kb_dir, model_server, model, stream):
    url, bodies = model_server
    _configure(kb_dir, model, url)

    await run_query("What is it?", kb_dir, model, stream=stream)

    _assert_no_sampling(bodies)


@pytest.mark.asyncio
async def test_terminal_chat_sends_no_sampling_parameter(kb_dir, model_server, monkeypatch):
    url, bodies = model_server
    _configure(kb_dir, "openai/test-model", url)
    lines = iter(["What is it?"])

    class Prompt:
        async def prompt_async(self):
            line = next(lines, None)
            if line is None:
                raise EOFError
            return line

    monkeypatch.setattr("openkb.agent.chat._make_prompt_session", lambda *args: Prompt())

    await run_chat(kb_dir, ChatSession.new(kb_dir, "openai/test-model", "en"), no_color=True)

    _assert_no_sampling(bodies)


@pytest.mark.parametrize("endpoint", ["query", "chat"])
@pytest.mark.parametrize("stream", [False, True])
def test_rest_api_sends_no_sampling_parameter(kb_dir, model_server, monkeypatch, endpoint, stream):
    url, bodies = model_server
    _configure(kb_dir, "openai/test-model", url)
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    field = "question" if endpoint == "query" else "message"

    response = TestClient(create_app(), base_url="http://localhost").post(
        f"/api/v1/{endpoint}",
        json={"kb": "test-kb", field: "What is it?", "stream": stream},
        headers={"Authorization": "Bearer secret"},
    )

    assert response.status_code == 200, response.text
    assert "the answer" in response.text
    _assert_no_sampling(bodies)


def test_old_config_loads_with_one_warning(kb_dir, caplog):
    path = kb_dir / ".openkb" / "config.yaml"
    path.write_text(f"model: gpt-5.4\n{_OLD_SETTING}", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="openkb"):
        first, _ = resolve_effective_config(kb_dir)
        second, _ = resolve_effective_config(kb_dir)

    assert first["model"] == second["model"] == "gpt-5.4"
    (message,) = [r.getMessage() for r in caplog.records if "generation" in r.getMessage()]
    assert "removed" in message and str(path) in message


def test_config_without_the_setting_has_no_warning(kb_dir, caplog):
    with caplog.at_level(logging.WARNING, logger="openkb"):
        resolve_effective_config(kb_dir)

    assert "generation" not in caplog.text
