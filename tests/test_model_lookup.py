"""Reading the data of a model asks no other machine (#1025).

The network guard of the tests fails a test at the first lookup, also one in a process
that the test starts.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import litellm
import pytest
from litellm.llms.custom_httpx.http_handler import HTTPHandler
from pageindex.utils import _effort_flags

from openkb import model_lookup
from openkb.agent.compiler import _max_input_tokens


def _run(code, *args, **env):
    """Run *code* in a new process that has no LiteLLM switch but those in *env*."""
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("LITELLM_")}
    run = subprocess.run(
        [sys.executable, "-c", code, *args],
        env={**inherited, **env},
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout.splitlines()[-1])


# Each test has its own model name: LiteLLM remembers the data of a model.
def test_the_data_of_a_huggingface_model_is_read_without_a_download():
    assert _max_input_tokens("huggingface/some/compiler-model") is None
    data = litellm.get_model_info("huggingface/some/data-model")
    assert (data["litellm_provider"], data["max_tokens"]) == ("huggingface", None)
    assert litellm.get_max_tokens("huggingface/some/limit-model") is None
    assert not any(_effort_flags("huggingface/some/pageindex-model").values())


def test_the_data_of_other_models_stays():
    assert litellm.get_max_tokens("gpt-4o") == litellm.model_cost["gpt-4o"]["max_output_tokens"]
    with pytest.raises(Exception, match="isn't mapped yet"):
        litellm.get_max_tokens("some-unknown-model")


@pytest.fixture
def server():
    """A model server of the user, which speaks the OpenAI format."""
    answers = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            answers.append(self.path)
            reply = {"id": "x", "created": 1, "model": "m"}
            message = {"role": "assistant", "content": "ok"}
            if body.get("stream"):
                kind, field = "text/event-stream", "delta"
                reply["object"] = "chat.completion.chunk"
            else:
                kind, field = "application/json", "message"
                reply["object"] = "chat.completion"
                reply["usage"] = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
            reply["choices"] = [{"index": 0, field: message, "finish_reason": "stop"}]
            text = json.dumps(reply)
            data = (f"data: {text}\n\ndata: [DONE]\n\n" if body.get("stream") else text).encode()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1", answers
    server.shutdown()
    server.server_close()


_COMPILER = """
import sys, litellm
from openkb.agent import compiler
from openkb.config import LlmCredentialBundle
bundle = LlmCredentialBundle(api_key="made-up", base_url=sys.argv[1])
compiler._llm_call(MODEL, MESSAGES, "summary", bundle=bundle)
"""
_AGENT = """
import asyncio, sys, litellm
from agents import Runner
from openkb.agent.query import build_query_agent, build_run_config_from_bundle
from openkb.config import LlmCredentialBundle
bundle = LlmCredentialBundle(api_key="made-up", base_url=sys.argv[1])
agent = build_query_agent(sys.argv[2], MODEL, bundle=bundle)
asyncio.run(Runner.run(agent, "hello", run_config=build_run_config_from_bundle(MODEL, bundle)))
"""
_INDEXER = """
import sys, litellm, openkb.indexer
litellm.modify_params = True
litellm.completion(MODEL, MESSAGES, api_base=sys.argv[1], api_key="made-up", max_tokens=50)
"""


@pytest.mark.parametrize("code", [_COMPILER, _AGENT, _INDEXER], ids=["compiler", "agent", "limit"])
def test_a_request_goes_to_the_configured_server_only(server, tmp_path, code):
    """LiteLLM reads the data again for the price of an answer."""
    url, answers = server
    names = 'MODEL = "huggingface/some/model"\nMESSAGES = [{"role": "user", "content": "hi"}]\n'
    assert _run(f"{names}{code}\nprint(1)", url, str(tmp_path)) == 1
    assert answers


def test_the_users_own_offline_value_brings_the_download_back():
    code = """
import json, openkb.context_length, litellm
asked = []
def fetch(url, **options):
    asked.append(url.split("/")[2])
    raise OSError("no network in this test")
litellm.module_level_client.get = fetch
litellm.get_model_info("huggingface/some/model")
litellm.get_max_tokens("huggingface/some/model")
print(json.dumps(asked))
"""
    assert _run(code, LITELLM_OFFLINE_MODE="false") == ["huggingface.co"] * 2


def test_pageindex_does_not_download_the_table_of_models():
    """``openkb.indexer`` imported by a program of the user, without the command line."""
    code = """
import json, openkb.indexer, pageindex.utils
model = "huggingface/some/model"  # not in the table, so PageIndex would look for a newer one
print(json.dumps(pageindex.utils.start_learning_if_effort_dropped(model)))
"""
    assert _run(code) is False


def test_a_silent_ollama_server_does_not_hold_up_the_lookup(monkeypatch):
    """LiteLLM waits 6000 seconds there, and ``timeout:`` does not reach it (#1056)."""
    monkeypatch.setattr(model_lookup, "OLLAMA_LOOKUP_SECONDS", 0.2)
    with socket.create_server(("127.0.0.1", 0)) as silent:  # takes the request, says nothing
        monkeypatch.setenv("OLLAMA_API_BASE", f"http://127.0.0.1:{silent.getsockname()[1]}")
        found = []
        lookup = threading.Thread(
            target=lambda: found.append(_max_input_tokens("ollama_chat/silent-model")), daemon=True
        )
        lookup.start()
        lookup.join(20)
        assert found == [None], "the lookup still waits"


@pytest.mark.parametrize(
    ("path", "given", "limit"),
    [
        ("/api/show", {}, model_lookup.OLLAMA_LOOKUP_SECONDS),
        ("/api/show", {"timeout": 5.0}, 5.0),
        ("/api/chat", {}, 77.0),
        ("/api/chat", {"timeout": 1200.0}, 1200.0),
    ],
)
def test_only_the_lookup_gets_the_short_limit(path, given, limit):
    limits = []

    def answer(request):
        limits.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={})

    client = httpx.Client(transport=httpx.MockTransport(answer), timeout=77.0)
    HTTPHandler(client=client).post(url=f"http://127.0.0.1:1{path}", json={}, **given)
    assert limits == [limit]
