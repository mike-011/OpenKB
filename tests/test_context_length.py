"""The ``context_length`` option (#467)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import litellm
import pytest
import yaml
from agents import Runner

from openkb.agent import compiler
from openkb.agent.linter import build_lint_agent
from openkb.agent.query import build_query_agent, build_run_config_from_bundle
from openkb.cli import _setup_llm_key
from openkb.config import LlmCredentialBundle, resolve_credential_bundle, resolve_model_settings
from openkb.context_length import (
    MIN_CONTEXT_LENGTH,
    context_params,
    ensure_fits,
    get_context_length,
    resolve_context_length,
    set_context_length,
)
from openkb.indexer import _build_index_config

OLLAMA = "ollama_chat/some-local-model"
OTHER = "openai/some-local-model"
MESSAGES = [{"role": "user", "content": "hello"}]


@pytest.fixture(autouse=True)
def _reset():
    yield
    set_context_length(None)


def _configure(kb_dir, **config):
    path = kb_dir / ".openkb" / "config.yaml"
    path.write_text(yaml.safe_dump({"model": OLLAMA, **config}))


@pytest.mark.parametrize("value", [MIN_CONTEXT_LENGTH, 65536, 1_000_000])
def test_a_usable_value_is_taken(value):
    assert resolve_context_length({"context_length": value}) == value


@pytest.mark.parametrize("value", ["64k", "65536", 0, -1, 4096, True, 65536.5, [65536]])
def test_an_unusable_value_is_ignored_with_a_warning(value, caplog):
    assert resolve_context_length({"context_length": value}) is None
    assert "context_length" in caplog.text


def test_unset_is_silent_and_changes_nothing(caplog):
    assert resolve_context_length({}) is None
    assert resolve_context_length({"context_length": None}) is None
    assert not caplog.records
    assert context_params(OLLAMA) == {}
    ensure_fits(OLLAMA, [{"role": "user", "content": "word " * 50_000}])


def test_only_ollama_is_told_the_length():
    set_context_length(65536)
    assert context_params(OLLAMA) == {"num_ctx": 65536}
    assert context_params(OTHER) == {}
    assert resolve_model_settings(OLLAMA)["extra_args"] == {"num_ctx": 65536}
    assert resolve_model_settings(OTHER)["extra_args"] is None


def test_a_rest_request_uses_its_own_value_and_not_the_process_one():
    set_context_length(65536)
    assert context_params(OLLAMA, LlmCredentialBundle(context_length=131072)) == {"num_ctx": 131072}
    assert context_params(OLLAMA, LlmCredentialBundle()) == {}


def test_the_config_reaches_the_cli_and_the_bundle(kb_dir, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "")
    _configure(kb_dir, context_length=65536)
    _setup_llm_key(kb_dir)
    assert get_context_length() == 65536
    assert resolve_credential_bundle(kb_dir).context_length == 65536
    _configure(kb_dir)
    _setup_llm_key(kb_dir)
    assert get_context_length() is None


def test_pageindex_is_told_the_length():
    bundle = LlmCredentialBundle(context_length=65536)
    assert _build_index_config({"model": OLLAMA}, bundle).llm_params == {"num_ctx": 65536}
    assert _build_index_config({"model": OTHER}, bundle).llm_params is None


def test_a_request_that_cannot_fit_is_not_sent():
    set_context_length(MIN_CONTEXT_LENGTH)
    big = [{"role": "user", "content": "word " * 20_000}]
    with (
        patch("litellm.completion") as send,
        pytest.raises(litellm.ContextWindowExceededError) as e,
    ):
        compiler._llm_call(OTHER, big, "summary")
    send.assert_not_called()
    assert "context_length 8192 in config.yaml" in str(e.value)


@pytest.mark.parametrize("words", [20_000, 6_000])
@pytest.mark.asyncio
async def test_a_document_that_does_not_fit_names_the_option(kb_dir, words, caplog):
    """6000 words fit the context, but leave no room for the answer."""
    _configure(kb_dir, context_length=MIN_CONTEXT_LENGTH)
    source = kb_dir / "wiki" / "sources" / "big.md"
    source.write_text("word " * words)
    with patch("litellm.completion") as send:
        await compiler.compile_short_doc("big", source, kb_dir, OTHER)
    send.assert_not_called()
    page = (kb_dir / "wiki" / "summaries" / "big.md").read_text()
    assert "context_length 8192 in config.yaml" in page
    assert "context_length 8192 in config.yaml" in caplog.text
    assert ("kept for the answer" in page) == (words == 6_000)


@pytest.fixture
def ollama():
    """A server that records what an Ollama server would receive."""
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/chat":
                received.append(body)
            reply = {"model": "m", "message": {"role": "assistant", "content": "ok"}, "done": True}
            data = json.dumps(reply).encode() + b"\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", received
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("length", [65536, None])
@pytest.mark.asyncio
async def test_ollama_receives_the_length_over_the_wire(ollama, tmp_path, length, monkeypatch):
    url, received = ollama
    # ollama_adapter sets this for real runs; it must not drop num_ctx.
    monkeypatch.setattr(litellm, "drop_params", True)
    bundle = LlmCredentialBundle(base_url=url, context_length=length)
    compiler._llm_call(OLLAMA, MESSAGES, "summary", bundle=bundle)
    await compiler._llm_call_async(OLLAMA, MESSAGES, "concept", bundle=bundle)
    config = build_run_config_from_bundle(OLLAMA, bundle)
    for agent in (
        build_query_agent(str(tmp_path), OLLAMA, bundle=bundle),
        build_lint_agent(str(tmp_path), OLLAMA, bundle=bundle),
    ):
        await Runner.run(agent, "hello", run_config=config)
    assert [body.get("options", {}).get("num_ctx") for body in received] == [length] * 4
