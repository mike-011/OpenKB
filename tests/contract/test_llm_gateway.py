"""OpenKB behind one OpenAI-compatible LLM gateway (#423).

A real HTTP stub stands for the gateway, so the real ``litellm`` and Agents SDK
decide where each request goes and which model id it carries. Two routing
names stand for a local and a cloud backend behind it.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.cli import cli
from openkb.llm_endpoint import use_gateway

pytestmark = pytest.mark.contract

# What the KB config says -> the routing name the gateway must receive.
MODELS = {
    "openai/local/qwen3-8b": "local/qwen3-8b",
    "openai/cloud/claude-sonnet": "cloud/claude-sonnet",
    # A category that looks like a provider must not reroute anything.
    "openai/ollama/llama3": "ollama/llama3",
}
# REST must agree with the command line (see test_llm_gateway_hosts.py).
OTHER_PREFIXES = {
    name: name
    for name in (
        "anthropic/claude-sonnet-4-5",
        "mistral/mistral-large-latest",
        "gemini/gemini-2.5-pro",
        "ollama/llama3",
        "openrouter/anthropic/claude-sonnet",
        "local/qwen3-8b",
        "qwen3-8b",
    )
}
KEY = "fake-gateway-key-000000000000"
ANSWER = json.dumps(
    {"description": "d", "content": "Stub answer.", "create": [], "update": [], "related": []}
)


class _Gateway(BaseHTTPRequestHandler):
    seen: list[tuple[str, str, str]] = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append((self.path, body.get("model"), self.headers.get("Authorization")))
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        base = {"id": "x", "created": 0, "model": body.get("model")}
        if body.get("stream"):
            chunks = [
                {"index": 0, "delta": {"role": "assistant", "content": ANSWER}},
                {"index": 0, "delta": {}, "finish_reason": "stop"},
            ]
            head = {**base, "object": "chat.completion.chunk"}
            data = "".join(f"data: {json.dumps({**head, 'choices': [c]})}\n\n" for c in chunks)
            payload, kind = (data + "data: [DONE]\n\n").encode(), "text/event-stream"
        else:
            message = {"role": "assistant", "content": ANSWER}
            payload = json.dumps(
                {
                    **base,
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    "usage": usage,
                }
            ).encode()
            kind = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def gateway():
    _Gateway.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    saved = dict(os.environ)
    for name in list(os.environ):
        if name.endswith(("_API_KEY", "_API_BASE", "_BASE_URL", "_API_TOKEN")):
            monkeypatch.delenv(name)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", tmp_path / "global")
    import litellm

    monkeypatch.setattr(litellm, "api_key", None)
    yield
    use_gateway(None)
    os.environ.clear()
    os.environ.update(saved)


def _make_kb(tmp_path, model: str, base: str):
    kb = tmp_path / "kb"
    for part in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / part).mkdir(parents=True, exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text(f"model: {model}\ngateway_api_base: {base}\n")
    (kb / ".openkb" / "hashes.json").write_text("{}")
    (kb / "wiki" / "index.md").write_text("# Index\n\n## Documents\n\n## Concepts\n")
    (kb / ".env").write_text(f"LLM_API_KEY={KEY}\n")
    (kb / "notes.md").write_text("# Notes\n\nThe sample device restarts every night.\n")
    return kb


def _assert_all_through_gateway(sent: str) -> None:
    assert _Gateway.seen, "nothing reached the gateway"
    assert set(_Gateway.seen) == {("/v1/chat/completions", sent, f"Bearer {KEY}")}


@pytest.mark.parametrize("model,sent", MODELS.items())
def test_cli_add_and_query_go_through_the_kb_gateway(tmp_path, gateway, model, sent):
    kb = _make_kb(tmp_path, model, gateway)
    runner = CliRunner()
    added = runner.invoke(cli, ["--kb-dir", str(kb), "add", str(kb / "notes.md")])
    assert "[OK]" in added.output, added.output
    compiled = len(_Gateway.seen)
    asked = runner.invoke(cli, ["--kb-dir", str(kb), "query", "What restarts?"])
    assert "Stub answer." in asked.output, asked.output
    assert len(_Gateway.seen) > compiled
    _assert_all_through_gateway(sent)


@pytest.mark.parametrize("model,sent", (MODELS | OTHER_PREFIXES).items())
def test_rest_add_query_and_chat_go_through_the_kb_gateway(
    tmp_path, gateway, monkeypatch, model, sent
):
    kb = _make_kb(tmp_path, model, gateway)
    for module in ("openkb.api", "openkb.api_helpers"):
        monkeypatch.setattr(f"{module}._resolve_kb", lambda name: kb, raising=False)
    client = TestClient(create_app(), base_url="http://localhost")

    added = client.post(
        "/api/v1/add",
        data={"kb": "k", "stream": "false"},
        files={"files": ("notes.md", (kb / "notes.md").read_bytes())},
    )
    assert added.status_code == 200, added.text
    for url, payload in (
        ("/api/v1/query", {"kb": "k", "question": "What restarts?", "stream": False}),
        ("/api/v1/chat", {"kb": "k", "message": "What restarts?", "stream": False}),
    ):
        before = len(_Gateway.seen)
        response = client.post(url, json=payload)
        assert response.status_code == 200, response.text
        assert len(_Gateway.seen) > before
    _assert_all_through_gateway(sent)


@pytest.mark.parametrize(
    "base,reason",
    [
        ("gateway.example.com", "must be an http:// or https:// URL"),
        ("https://user:s3cret-pass@gateway.example.com/v1", "user name or a password"),
    ],
)
def test_an_unusable_gateway_api_base_is_reported_to_cli_and_rest(
    tmp_path, monkeypatch, base, reason
):
    """No text names the password or a folder of the server."""
    kb = _make_kb(tmp_path, "openai/local/qwen3-8b", base)
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "query", "What restarts?"])
    assert result.exit_code != 0
    assert "gateway_api_base" in result.output and reason in result.output
    assert "s3cret" not in result.output

    for module in ("openkb.api", "openkb.api_connectors_router"):
        monkeypatch.setattr(f"{module}._resolve_kb", lambda name: kb)
    client = TestClient(create_app(), base_url="http://localhost")
    question = {"kb": "k", "question": "?", "stream": False}
    for url, payload in (("query", question), ("connectors/sync", {"kb": "k"})):
        response = client.post(f"/api/v1/{url}", json=payload)
        assert response.status_code == 400, response.text
        assert (
            "gateway_api_base" in response.json()["detail"] and reason in response.json()["detail"]
        )
        assert "s3cret" not in response.text and str(tmp_path) not in response.text
