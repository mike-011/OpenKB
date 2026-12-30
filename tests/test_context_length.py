"""The ``context_length`` option (#467)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.resources import files
from unittest.mock import patch

import litellm
import pytest
import yaml
from agents import Runner
from pageindex.utils import count_tokens

from openkb.agent import compiler
from openkb.agent.linter import build_lint_agent
from openkb.agent.query import build_query_agent, build_run_config_from_bundle
from openkb.cli import _setup_llm_key
from openkb.config import LlmCredentialBundle, resolve_credential_bundle
from openkb.context_length import (
    MIN_CONTEXT_LENGTH,
    context_guard,
    ensure_fits,
    get_context_length,
    resolve_context_length,
    set_context_length,
)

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
    assert context_guard(OLLAMA) is None
    ensure_fits(OLLAMA, [{"role": "user", "content": "word " * 50_000}])


def test_a_rest_request_uses_its_own_value_and_not_the_process_one():
    set_context_length(65536)
    assert get_context_length() == 65536
    assert get_context_length(LlmCredentialBundle(context_length=131072)) == 131072
    assert get_context_length(LlmCredentialBundle()) is None
    assert context_guard(OLLAMA, LlmCredentialBundle()) is None


def test_the_config_reaches_the_cli_and_the_bundle(kb_dir, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "")
    _configure(kb_dir, context_length=65536)
    _setup_llm_key(kb_dir)
    assert get_context_length() == 65536
    assert resolve_credential_bundle(kb_dir).context_length == 65536
    _configure(kb_dir)
    _setup_llm_key(kb_dir)
    assert get_context_length() is None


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


@pytest.mark.parametrize("model", ["openai/meta-llama/Llama-3.1-8B-Instruct", "openai/llama-2-7b"])
def test_counting_asks_no_other_machine_for_a_tokenizer(model):
    """The network guard of the tests fails this test at the first lookup (#984)."""
    set_context_length(MIN_CONTEXT_LENGTH)
    ensure_fits(model, MESSAGES)
    with pytest.raises(litellm.ContextWindowExceededError):
        ensure_fits(model, [{"role": "user", "content": "word " * 20_000}])
    assert count_tokens("hello", model=model) > 0  # PageIndex counts on its own


def _run(code, **env):
    """Run *code* in a new process that has no LiteLLM switch but those in *env*."""
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("LITELLM_")}
    run = subprocess.run(
        [sys.executable, "-c", code],
        env={**inherited, **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(run.stdout.splitlines()[-1])


@pytest.mark.parametrize(
    "module", ["openkb.cli", "openkb.api", "openkb.indexer", "openkb.context_length"]
)
def test_no_entry_point_fetches_a_tokenizer_or_the_price_list(module):
    # The network guard sees the tokenizer. The price list is loaded in compiled code,
    # which it does not see, so LiteLLM is asked which address it used.
    code = f"""
import json, {module}, litellm
from litellm.litellm_core_utils.get_model_cost_map import get_model_cost_map_source_info
litellm.token_counter(model="openai/llama-3-8b", text="hello")
litellm.token_counter(model="openai/llama-2-7b", text="hello")
print(json.dumps(get_model_cost_map_source_info()["url"]))
"""
    assert _run(code) is None


def test_the_users_own_offline_value_wins():
    code = """
import json, openkb.context_length, litellm, litellm.utils
asked = []
def fetch(name, **options):
    asked.append(name)
    raise OSError("no network in this test")
litellm.utils.tokenizer_dispatch.from_pretrained = fetch
litellm.token_counter(model="openai/llama-3-8b", text="hello")
print(json.dumps(asked))
"""
    local = {"LITELLM_LOCAL_MODEL_COST_MAP": "True"}
    assert _run(code, LITELLM_OFFLINE_MODE="false", **local) == ["Xenova/llama-3-tokenizer"]


@pytest.mark.parametrize(
    "text",
    [
        "Груша растёт в саду, и осенью её плоды собирают в большие корзины. ",
        "Груша росте в саду, і восени її плоди збирають у великі кошики. ",
    ],
    ids=["ru", "uk"],
)
def test_deepseek_is_counted_with_its_own_tokenizer(text):
    """The general estimate is much higher here, and documents that fit would be refused."""
    packed = files("litellm.litellm_core_utils.tokenizers") / "deepseek_tokenizer.json"
    own = litellm.create_tokenizer(packed.read_text(encoding="utf-8"))
    text *= 100
    count = litellm.token_counter(model="deepseek/deepseek-chat", text=text)
    assert count == litellm.token_counter(custom_tokenizer=own, text=text)
    assert count < litellm.token_counter(model=OTHER, text=text)


@pytest.mark.parametrize(
    "model",
    [
        "openai/llama-2-7b-32k",
        "ollama_chat/llama2:7b",
        "openai/codellama-7b",
        "fireworks_ai/llama-v2-7b-chat",
    ],
)
def test_llama_2_gets_a_larger_margin(model):
    """It needs more tokens for the same text than the estimate says."""
    set_context_length(MIN_CONTEXT_LENGTH)
    messages = [{"role": "user", "content": "word " * 5_000}]
    ensure_fits("ollama_chat/llama3.2:3b", messages)
    with pytest.raises(litellm.ContextWindowExceededError):
        ensure_fits(model, messages)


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
    # The default looks for the stop signal every 0.5 s, and shutdown() waits for that.
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", received
    server.shutdown()
    server.server_close()


def _agents(root, bundle):
    return (
        build_query_agent(str(root), OLLAMA, bundle=bundle),
        build_lint_agent(str(root), OLLAMA, bundle=bundle),
    )


@pytest.mark.parametrize("length", [65536, None])
@pytest.mark.asyncio
async def test_the_length_is_never_sent_to_the_server(ollama, tmp_path, length, monkeypatch):
    url, received = ollama
    monkeypatch.setattr(litellm, "drop_params", True)  # as ollama_adapter does
    bundle = LlmCredentialBundle(base_url=url, context_length=length)
    compiler._llm_call(OLLAMA, MESSAGES, "summary", bundle=bundle)
    await compiler._llm_call_async(OLLAMA, MESSAGES, "concept", bundle=bundle)
    config = build_run_config_from_bundle(OLLAMA, bundle)
    for agent in _agents(tmp_path, bundle):
        await Runner.run(agent, "hello", run_config=config)
    assert len(received) == 4
    assert "num_ctx" not in json.dumps(received)
    assert "65536" not in json.dumps(received)


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.asyncio
async def test_a_question_or_chat_that_is_too_long_is_not_sent(
    ollama, tmp_path, streamed, monkeypatch
):
    url, received = ollama
    monkeypatch.setattr(litellm, "drop_params", True)
    bundle = LlmCredentialBundle(base_url=url, context_length=MIN_CONTEXT_LENGTH)
    config = build_run_config_from_bundle(OLLAMA, bundle)
    history = [
        {"role": "user", "content": "word " * 20_000},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "and now?"},
    ]
    for agent in _agents(tmp_path, bundle):
        with pytest.raises(litellm.ContextWindowExceededError, match="start a new chat"):
            if streamed:
                async for _ in Runner.run_streamed(
                    agent, history, run_config=config
                ).stream_events():
                    pass
            else:
                await Runner.run(agent, history, run_config=config)
    assert received == []


@pytest.mark.asyncio
async def test_an_embedded_image_does_not_count_as_text():
    guard = context_guard(OLLAMA, LlmCredentialBundle(context_length=MIN_CONTEXT_LENGTH))
    image = {"type": "input_image", "image_url": "data:image/png;base64," + "A1b2" * 50_000}
    await guard.on_llm_start(None, None, "Answer.", [{"role": "user", "content": [image]}])
