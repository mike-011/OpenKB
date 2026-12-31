"""Queries with providers whose requests do not carry the tools of the agent (#1036)."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import litellm
import pytest
from click.testing import CliRunner

from openkb.add_failure import error_text
from openkb.agent.query import (
    build_query_agent,
    build_run_config_from_bundle,
    iter_agent_response_events,
)
from openkb.cli import cli
from openkb.config import LlmCredentialBundle
from openkb.llm_endpoint import use_gateway


@pytest.fixture
def model_server():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            if self.path.endswith("/predictions"):
                reply = {"id": "x", "status": "succeeded", "output": ["Answer from the stub."]}
            else:
                if body.get("tools") and not any(
                    m.get("role") == "tool" for m in body.get("messages", [])
                ):
                    message = {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": "list_directory",
                                    "arguments": json.dumps({"directory": "."}),
                                },
                            }
                        ],
                    }
                    finish = "tool_calls"
                else:
                    message = {"role": "assistant", "content": "Answer from the stub."}
                    finish = "stop"
                reply = {
                    "id": "x",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "m",
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            payload = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", requests
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def providers(model_server, monkeypatch):
    """Replicate always goes to its own host; send every outside request to the local stub."""
    url, requests = model_server
    original = httpx.AsyncClient.send

    async def send(self, request, **kwargs):
        if request.url.host not in ("127.0.0.1", "localhost"):
            path = "/predictions" if request.url.host == "api.replicate.com" else request.url.path
            request.url = httpx.URL(url + path)
            request.headers["Host"] = request.url.netloc.decode()
        return await original(self, request, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setenv("LLM_API_KEY", "made-up")
    monkeypatch.setenv("OPENAI_API_BASE", url)
    monkeypatch.setattr(litellm, "api_base", None)
    monkeypatch.setattr(litellm, "api_key", None)
    monkeypatch.setattr(litellm, "drop_params", False)
    return url, requests


def _query(kb_dir, model):
    (kb_dir / ".openkb" / "config.yaml").write_text(f"model: {model}\n", encoding="utf-8")
    return CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "query", "What colour is the lamp?"])


@pytest.mark.parametrize(
    ("model", "drop"),
    [
        ("replicate/some/model", False),
        ("replicate/some/model", True),
        ("perplexity/sonar-small-online", True),
    ],
)
def test_query_refuses_a_model_that_would_not_get_the_tools(
    kb_dir, providers, monkeypatch, model, drop
):
    _, requests = providers
    monkeypatch.setattr(litellm, "drop_params", drop)
    result = _query(kb_dir, model)
    assert result.exit_code == 1, result.output
    provider = model.split("/")[0]
    assert f"The provider {provider}/ does not pass the tools" in result.output
    assert requests == []


def test_streamed_query_with_its_own_credentials_is_refused(kb_dir, providers):
    url, requests = providers
    model = "replicate/some/model"
    bundle = LlmCredentialBundle(api_key="made-up", base_url=url)
    agent = build_query_agent(str(kb_dir / "wiki"), model, bundle=bundle)
    run_config = build_run_config_from_bundle(model, bundle)

    async def run():
        async for _ in iter_agent_response_events(
            agent, "What colour is the lamp?", run_config=run_config
        ):
            pass

    with pytest.raises(ValueError, match="does not pass the tools") as refused:
        asyncio.run(run())
    assert "The provider replicate/ does not pass the tools" in error_text("Query", refused.value)
    assert requests == []


@pytest.mark.parametrize("gateway", [False, True])
def test_query_with_tools_calls_them(kb_dir, providers, gateway):
    url, requests = providers
    model = "openai/some-model"
    if gateway:
        model = "replicate/some/model"
        (kb_dir / ".openkb" / "config.yaml").write_text(
            f"model: {model}\ngateway_api_base: {url}/v1\n", encoding="utf-8"
        )
        try:
            result = CliRunner().invoke(
                cli, ["--kb-dir", str(kb_dir), "query", "What colour is the lamp?"]
            )
        finally:
            use_gateway(None)
    else:
        result = _query(kb_dir, model)
    assert result.exit_code == 0, result.output
    assert "Answer from the stub." in result.output
    assert requests[0]["tools"]
    assert any(m.get("role") == "tool" for m in requests[-1]["messages"])
