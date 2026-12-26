"""The REST API sends ``generation:`` from config.yaml to the model (#564).

A local HTTP server plays the model and records the request bodies, so the
tests look at what really leaves the process.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app

_AUTH = {"Authorization": "Bearer secret"}


@pytest.fixture
def model_server():
    """An OpenAI-compatible server; yields ``(base_url, recorded_bodies)``."""
    bodies: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            bodies.append(body)
            reply = {"id": "c1", "created": 1, "model": "m"}
            message = {"role": "assistant", "content": "the answer"}
            if body.get("stream"):
                kind = "text/event-stream"
                choice = {"index": 0, "delta": message, "finish_reason": None}
                last = {"index": 0, "delta": {}, "finish_reason": "stop"}
                frames = [
                    json.dumps({**reply, "object": "chat.completion.chunk", "choices": [c]})
                    for c in (choice, last)
                ]
                data = "".join(f"data: {f}\n\n" for f in [*frames, "[DONE]"])
            else:
                kind = "application/json"
                choice = {"index": 0, "message": message, "finish_reason": "stop"}
                usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
                data = json.dumps(
                    {**reply, "object": "chat.completion", "choices": [choice], "usage": usage}
                )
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
    yield f"http://127.0.0.1:{server.server_port}/v1", bodies
    server.shutdown()
    server.server_close()
    thread.join()


def _ask(monkeypatch, kb_dir, base_url: str, endpoint: str, stream: bool, generation: str) -> None:
    """Send one question to *endpoint* of a KB whose model is *base_url*."""
    (kb_dir / ".openkb" / "config.yaml").write_text(
        f"model: openai/test-model\n{generation}", encoding="utf-8"
    )
    (kb_dir / ".env").write_text(f"LLM_API_KEY=k\nOPENAI_API_BASE={base_url}\n", encoding="utf-8")
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    field = "question" if endpoint == "query" else "message"
    client = TestClient(create_app(), base_url="http://localhost")

    response = client.post(
        f"/api/v1/{endpoint}",
        json={"kb": "test-kb", field: "What is it?", "stream": stream},
        headers=_AUTH,
    )

    assert response.status_code == 200, response.text
    assert "the answer" in response.text


_REQUESTS = pytest.mark.parametrize(
    ("endpoint", "stream"),
    [("query", False), ("query", True), ("chat", False), ("chat", True)],
)


@_REQUESTS
def test_generation_values_reach_the_model(monkeypatch, kb_dir, model_server, endpoint, stream):
    base_url, bodies = model_server
    generation = "generation:\n  temperature: 0.2\n  top_p: 0.9\n"

    _ask(monkeypatch, kb_dir, base_url, endpoint, stream, generation)

    assert [(b.get("temperature"), b.get("top_p")) for b in bodies] == [(0.2, 0.9)]


@_REQUESTS
def test_nothing_is_sent_without_the_setting(monkeypatch, kb_dir, model_server, endpoint, stream):
    base_url, bodies = model_server

    _ask(monkeypatch, kb_dir, base_url, endpoint, stream, "")

    assert len(bodies) == 1
    assert not {"temperature", "top_p"} & bodies[0].keys()
