"""Building a request fetches no chat template from huggingface.co (#1030).

The network guard of the tests fails a test at the first lookup.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import litellm
import pytest
from litellm.litellm_core_utils.prompt_templates import factory

from openkb.agent.compiler import _cached_text, _llm_call, _llm_call_async
from openkb.config import LlmCredentialBundle

# A document goes out as a text in parts, see ``_cached_text``.
MESSAGES = [
    {"role": "system", "content": "Be short."},
    {"role": "user", "content": _cached_text("The document.")},
]
PLAIN = "Be short. The document."
# Codestral, Petals and Bedrock each read their own part of it.
ANSWER = {
    "ok": True,
    "outputs": "fine",
    "generation": "fine",
    "id": "x",
    "object": "text_completion",
    "created": 1,
    "model": "m",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "fine"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


@pytest.fixture
def server(monkeypatch):
    """A model server of the user on this machine; gives its address and what it was sent."""
    bodies = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
            data = json.dumps(ANSWER).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    made_up = {
        "AWS_ACCESS_KEY_ID": "made-up",
        "AWS_SECRET_ACCESS_KEY": "made-up",
        "AWS_REGION_NAME": "us-east-1",
        "WATSONX_PROJECT_ID": "made-up",
        "WATSONX_TOKEN": "made-up",
        "PREDIBASE_TENANT_ID": "made-up",
    }
    for name, value in made_up.items():
        monkeypatch.setenv(name, value)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", bodies
    server.shutdown()
    server.server_close()


# Each of them asked huggingface.co before. LiteLLM remembers a template, so the
# tests need a name of their own.
MODELS = {
    "text-completion-codestral/some/codestral-{}": "prompt",
    "predibase/some/predibase-{}": "inputs",
    "watsonx_text/openai/gpt-oss-{}": "input",
}


@pytest.mark.parametrize("way", ["sync", "async"])
@pytest.mark.parametrize("model", MODELS)
def test_a_request_goes_to_the_configured_server_only(server, model, way):
    """The path of ``openkb add``: the text arrives, and nothing else is asked."""
    url, bodies = server
    bundle = LlmCredentialBundle(api_key="made-up", base_url=url)
    name = model.format(way)
    # The answer is not looked at: it is no stream, as the compiler asks for.
    if way == "sync":
        _llm_call(name, MESSAGES, "summary", bundle=bundle)
    else:
        asyncio.run(_llm_call_async(name, MESSAGES, "summary", bundle=bundle))
    assert [json.loads(body)[MODELS[model]] for body in bodies] == [PLAIN]


@pytest.mark.parametrize(
    "model,way",
    [
        ("watsonx_text/google/flan-ul2", "sync"),
        ("watsonx_text/ibm/granite-13b-chat-v2", "async"),
    ],
)
def test_watsonx_text_gets_the_text_of_the_messages(server, model, way):
    """LiteLLM itself builds no prompt for most models of this provider (#1035)."""
    url, bodies = server
    bundle = LlmCredentialBundle(api_key="made-up", base_url=url)
    if way == "sync":
        _llm_call(model, MESSAGES, "summary", bundle=bundle)
    else:
        asyncio.run(_llm_call_async(model, MESSAGES, "summary", bundle=bundle))
    assert [json.loads(body)["input"] for body in bodies] == [PLAIN]


def test_petals_asks_the_configured_server_only(server):
    url, bodies = server
    # LiteLLM counts the tokens of the prompt in a way that fails for a text in parts.
    messages = [{"role": "user", "content": "Hello"}]
    litellm.completion("petals/some/petals-model", messages, api_base=url)
    assert "inputs=Hello" in bodies[0]


def test_a_bedrock_model_that_litellm_does_not_know(server):
    url, bodies = server
    litellm.completion("bedrock/invoke/meta.unknown", MESSAGES, api_base=url)
    assert json.loads(bodies[0])["prompt"] == PLAIN


@pytest.mark.parametrize("config", ["ReplicateConfig", "SagemakerConfig"])
def test_a_provider_with_a_fixed_address_gets_the_plain_text(config):
    """LiteLLM ignores ``api_base`` for these two, so only the request is built here."""
    messages = [dict(message) for message in MESSAGES]
    request = getattr(litellm, config)().transform_request(
        model=f"some/{config}", messages=messages, optional_params={}, litellm_params={}, headers={}
    )
    assert PLAIN in json.dumps(request)


def test_the_plain_text_is_the_default_of_litellm():
    messages = [{"role": role, "content": f"{role} <&>\n"} for role in ("system", "user")]
    assert factory.prompt_factory("some/default-model", messages) == factory.default_pt(messages)
    picture = [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    with pytest.raises(TypeError):  # not dropped, and not sent as text
        factory.prompt_factory("some/picture-model", [{"role": "user", "content": picture}])


@pytest.mark.parametrize("model", ["meta.llama3-8b-instruct-v1:0", "meta.llama4-scout-instruct"])
def test_the_templates_inside_litellm_are_still_used(model):
    messages = [{"role": "user", "content": "Hello"}]
    prompt = factory.prompt_factory(model, messages, custom_llm_provider="bedrock")
    assert prompt.startswith("<|begin_of_text|><|start_header_id|>user")


def test_the_users_own_offline_value_brings_the_template_back():
    code = """
import asyncio, json, openkb.context_length
from litellm.litellm_core_utils.prompt_templates import factory, huggingface_template_handler as h
asked = []
class Answer:
    def __init__(self, url):
        asked.append(url)
        self.status_code = 200 if url.endswith(".jinja") else 404
        self.content = b"own template: {{ messages[0]['content'] }}"
class Client:
    def get(self, url):
        return Answer(url)
class AsyncClient:
    async def get(self, url):
        return Answer(url)
h.get_httpx_client = Client
h.get_async_httpx_client = lambda **options: AsyncClient()
messages = [{"role": "user", "content": "hi"}]
texts = [factory.prompt_factory("some/a", messages),
         asyncio.run(factory.ahf_chat_template("some/b", messages))]
print(json.dumps([texts, asked]))
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("LITELLM_")}
    env |= {"LITELLM_OFFLINE_MODE": "false", "LITELLM_LOCAL_MODEL_COST_MAP": "True"}
    run = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    texts, asked = json.loads(run.stdout.splitlines()[-1])
    assert texts == ["own template: hi"] * 2
    files = ["tokenizer_config.json", "chat_template.jinja"]
    names = [f"some/{model}/raw/main/{file}" for model in "ab" for file in files]
    assert asked == [f"https://huggingface.co/{name}" for name in names]


def test_litellm_has_no_other_place_that_fetches_a_file_of_a_model():
    """A new or renamed one needs a look at ``openkb/model_lookup.py``."""
    package = Path(litellm.__file__).parent
    found: dict[str, int] = {}
    for path in package.rglob("*.py"):
        name = path.relative_to(package).as_posix()
        text = path.read_text(encoding="utf-8")
        if not name.startswith("proxy/") and (
            count := len(re.findall(r"https://huggingface\.co/\{", text))
        ):
            found[name] = count
    assert found == {
        "utils.py": 2,
        "litellm_core_utils/prompt_templates/huggingface_template_handler.py": 4,
    }
