"""Providers that reach a fixed host although api_base names another one (#1034).

Every request is answered in the child process; nothing leaves this machine.
When LiteLLM changes where a provider goes, update PRIVACY.md with this test.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GATEWAY = "gateway.noname099.xyz"
MARKER = "SYNTHETIC-DOCUMENT-MARKER"

FIXED_TEXT = [
    ("replicate/some/model", "api.replicate.com"),
    ("bytez/some/model", "api.bytez.com"),
    ("sagemaker/test-endpoint", "runtime.sagemaker.us-west-2.amazonaws.com"),
    ("sagemaker_chat/test-endpoint", "runtime.sagemaker.us-east-1.amazonaws.com"),
    ("sagemaker_nova/test-endpoint", "runtime.sagemaker.us-east-1.amazonaws.com"),
    ("microsoft_365_copilot/test-model", "graph.microsoft.com"),
    (
        "bedrock/agentcore/arn:aws:bedrock-agentcore:us-west-2:000000000000:runtime/x",
        "bedrock-agentcore.us-west-2.amazonaws.com",
    ),
]

# name, model, kind of credentials, fixed hosts
SIGN_IN = [
    ("gigachat", "gigachat/GigaChat", "key", ["ngw.devices.sberbank.ru"]),
    ("github-copilot", "github_copilot/gpt-4o", "copilot", ["api.github.com"]),
    ("chatgpt", "chatgpt/gpt-4o", "none", ["auth.openai.com"]),
    ("watsonx", "watsonx/ibm/granite-3-8b-instruct", "key", ["iam.cloud.ibm.com"]),
    (
        "watsonx-text",
        "watsonx_text/ibm/granite-3-8b-instruct",
        "key",
        ["iam.cloud.ibm.com"],
    ),
    (
        "bedrock",
        "bedrock/anthropic.claude-3-haiku-20240307-v1:0",
        "none",
        ["169.254.169.254"],
    ),
    ("bedrock-mantle", "bedrock_mantle/openai.gpt-oss-20b", "none", ["169.254.169.254"]),
    ("sagemaker-no-aws", "sagemaker/test-endpoint", "none", ["169.254.169.254"]),
    ("sagemaker-chat-no-aws", "sagemaker_chat/test-endpoint", "none", ["169.254.169.254"]),
    ("sagemaker-nova-no-aws", "sagemaker_nova/test-endpoint", "none", ["169.254.169.254"]),
]

CONTROL = [
    ("openai", "openai/test-model", "key"),
    ("watsonx-token", "watsonx/ibm/granite-3-8b-instruct", "watsonx-token"),
    ("watsonx-text-token", "watsonx_text/ibm/granite-3-8b-instruct", "watsonx-token"),
    ("bedrock-key", "bedrock/anthropic.claude-3-haiku-20240307-v1:0", "key"),
    ("bedrock-mantle-key", "bedrock_mantle/openai.gpt-oss-20b", "key"),
]

# The litellm: block of the configuration: name, model, credentials, host that gets the text.
BLOCK = [
    ("openai", "openai/test-model", "key", GATEWAY),
    ("groq", "groq/x", "key", GATEWAY),
    ("deepseek", "deepseek/deepseek-chat", "key", GATEWAY),
    ("gigachat", "gigachat/GigaChat", "key", GATEWAY),
    ("github-copilot", "github_copilot/gpt-4o", "copilot", "api.githubcopilot.com"),
    ("chatgpt", "chatgpt/gpt-4o", "chatgpt-saved", "chatgpt.com"),
    ("chatgpt-key", "chatgpt/gpt-4o", "key", "chatgpt.com"),
    ("bedrock", "bedrock/anthropic.claude-3-haiku-20240307-v1:0", "key", GATEWAY),
    ("watsonx", "watsonx/ibm/granite-3-8b-instruct", "key", GATEWAY),
    ("replicate", "replicate/some/model", "key", "api.replicate.com"),
]

CHILD = r"""
import json, os, sys
from pathlib import Path
from urllib.parse import urlsplit

import openkb
import litellm
from openkb.agent import compiler
from openkb.config import LlmCredentialBundle
import aiohttp, httpx, requests
from botocore.httpsession import URLLib3Session

cases = json.load(sys.stdin)
marker, gateway = sys.argv[1], sys.argv[2]
events = []
WATSONX_OR_GIGA = ("iam.cloud.ibm.com", "ngw.devices.sberbank.ru")

def answer(url, body):
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    elif body is not None and not isinstance(body, str):
        body = json.dumps(body, default=str)
    parts = urlsplit(str(url))
    events.append([parts.hostname, marker in (body or "")])
    host = parts.hostname
    if host in WATSONX_OR_GIGA or (host == gateway and parts.path == "/oauth"):
        return 200, {"access_token": "made-up-token", "expires_in": 3600,
                     "expires_at": 4102444800000}
    if host == "graph.microsoft.com" and parts.path.endswith("/copilot/conversations"):
        return 200, {"id": "made-up-conversation"}
    if host == "api.github.com":
        return 200, {}
    return 400, {"error": "stub"}

def http(self, request):
    status, data = answer(request.url, request.read())
    return httpx.Response(status, json=data, request=request)

async def ahttp(self, request):
    status, data = answer(request.url, await request.aread())
    return httpx.Response(status, json=data, request=request)

def req(self, request, **kw):
    status, data = answer(request.url, request.body)
    r = requests.Response()
    r.status_code = status
    r._content = json.dumps(data).encode()
    r.url = request.url
    r.request = request
    return r

async def aio(self, method, url, *args, **kw):
    answer(url, kw.get("json", kw.get("data")))
    raise aiohttp.ClientConnectionError("stub")

def aws(self, request):
    answer(request.url, request.body)
    raise OSError("stub")

httpx.HTTPTransport.handle_request = http
httpx.AsyncHTTPTransport.handle_async_request = ahttp
requests.adapters.HTTPAdapter.send = req
aiohttp.ClientSession._request = aio
URLLib3Session.send = aws

# Some stubs fail like a lost connection, which OpenKB CE retries; skip the pauses here.
compiler.time.sleep = lambda seconds: None
base_env = dict(os.environ)
results = {}
for case in cases:
    os.environ.clear()
    os.environ.update(base_env)
    events.clear()
    kind = case["credentials"]
    key = None
    if kind != "none":
        # A key of its own for each case: LiteLLM keeps the tokens it got for a key.
        key = "made-up-key-" + case["name"].replace("/", "-")
        os.environ.update({"AWS_ACCESS_KEY_ID": "made-up", "AWS_SECRET_ACCESS_KEY": "made-up"})
    if kind == "watsonx-token":
        os.environ["WATSONX_TOKEN"] = "made-up-token"
    if kind == "copilot":
        folder = Path(os.environ["HOME"]) / ".config" / "litellm" / "github_copilot"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "access-token").write_text("made-up-token")
    if kind == "gigachat-own-auth":
        key = "made-up-own-key"
        os.environ.update({"AWS_ACCESS_KEY_ID": "made-up", "AWS_SECRET_ACCESS_KEY": "made-up"})
        os.environ["GIGACHAT_AUTH_URL"] = "https://" + gateway + "/oauth"
    bundle = LlmCredentialBundle(
        api_key=key, base_url="https://" + gateway + "/v1", gateway=case.get("gateway", False)
    )
    saved = Path(os.environ["HOME"]) / ".config" / "litellm" / "chatgpt" / "auth.json"
    saved.unlink(missing_ok=True)
    if kind == "chatgpt-saved":
        key = None
        folder = Path(os.environ["HOME"]) / ".config" / "litellm" / "chatgpt"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "auth.json").write_text(json.dumps({
            "access_token": "made-up-token",
            "expires_at": 4102444800,
            "account_id": "made-up-account",
        }))
        bundle = LlmCredentialBundle(base_url=bundle.base_url, gateway=bundle.gateway)
    litellm.api_base = None
    if case.get("block"):
        from openkb import config
        from openkb.cli import _apply_litellm_settings

        kb = Path(os.environ["HOME"]) / "kb"
        (kb / ".openkb").mkdir(parents=True, exist_ok=True)
        settings = {"model": case["model"], "litellm": {"api_base": "https://" + gateway + "/v1"}}
        if case.get("gateway"):
            settings["gateway_api_base"] = "https://" + gateway + "/v1"
        (kb / ".openkb" / "config.yaml").write_text(json.dumps(settings))
        loaded = config.load_config(kb / ".openkb" / "config.yaml")
        _apply_litellm_settings(config.resolve_litellm_settings(loaded))
        if key:
            os.environ["LLM_API_KEY"] = key
        bundle = config.resolve_credential_bundle(kb)
    if case.get("env"):
        from openkb import config
        from openkb.cli import _setup_llm_key

        kb = Path(os.environ["HOME"]) / ("env-" + case["name"])
        (kb / ".openkb").mkdir(parents=True, exist_ok=True)
        (kb / ".openkb" / "config.yaml").write_text(json.dumps({"model": case["model"]}))
        (kb / ".env").write_text(
            "OPENAI_API_BASE=https://" + gateway + "/v1\nLLM_API_KEY=" + key + "\n"
        )
        if case["env"] == "cli":
            _setup_llm_key(kb)
            bundle = None
        else:
            bundle = config.resolve_credential_bundle(kb)
    try:
        messages = [{"role": "user", "content": marker}]
        if case["model"].startswith("bytez/"):
            # Bytez refuses the streamed request of the compiler; other callers send no stream.
            litellm.completion(
                model=case["model"],
                messages=messages,
                api_key=key,
                api_base=bundle.base_url,
                num_retries=0,
            )
        else:
            compiler._llm_call(case["model"], messages, "summary", bundle=bundle)
        error = None
    except Exception as exc:
        error = type(exc).__name__
    results[case["name"]] = {"events": list(events), "error": error}
print("RESULT" + json.dumps(results), flush=True)
os._exit(0)
"""


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    cases = []

    def add(name, model, credentials="key", gateway=False):
        cases.append({"name": name, "model": model, "credentials": credentials, "gateway": gateway})

    for model, _ in FIXED_TEXT:
        add(model, model)
    for name, model, credentials, _ in SIGN_IN:
        add(name, model, credentials)
    for name, model, credentials in CONTROL:
        add(name, model, credentials)
    add("gigachat-own-auth", "gigachat/GigaChat", "gigachat-own-auth")
    add("unified-gateway", "replicate/some/model", gateway=True)
    for name, model, credentials, _ in BLOCK:
        cases.append(
            {
                "name": "block-" + name,
                "model": model,
                "credentials": credentials,
                "block": True,
            }
        )
    for name in ("chatgpt-saved", "chatgpt-key"):
        cases.append(
            {
                "name": name,
                "model": "chatgpt/gpt-4o",
                "credentials": "chatgpt-saved" if name == "chatgpt-saved" else "key",
            }
        )
    for name, model, credentials, _ in BLOCK:
        if name in ("groq", "gigachat", "bedrock"):
            cases.append(
                {
                    "name": "gateway-" + name,
                    "model": model,
                    "credentials": credentials,
                    "gateway": True,
                    "block": True,
                }
            )

    for surface, model in (
        ("cli", "openai/test-model"),
        ("cli", "gigachat/GigaChat"),
        ("api", "gigachat/GigaChat"),
    ):
        cases.append(
            {
                "name": f"env-{surface}-" + model.split("/")[0],
                "model": model,
                "credentials": "key",
                "env": surface,
            }
        )

    keep = (
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "PYTHONPATH",
        "NETWORK_GUARD_LOG",
        "TIKTOKEN_CACHE_DIR",
    )
    env = {k: v for k, v in os.environ.items() if k in keep}
    home = str(tmp_path_factory.mktemp("providers"))
    env.update(
        {
            "HOME": home,
            "USERPROFILE": home,
            "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT), env.get("PYTHONPATH")])),
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            "AWS_DEFAULT_REGION": "us-east-1",
            "WATSONX_PROJECT_ID": "made-up",
        }
    )
    run = subprocess.run(
        [sys.executable, "-c", CHILD, MARKER, GATEWAY],
        input=json.dumps(cases),
        env=env,
        cwd=home,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-4000:]
    lines = [line for line in run.stdout.splitlines() if line.startswith("RESULT")]
    assert lines, run.stdout[-2000:] + run.stderr[-4000:]
    return json.loads(lines[-1][len("RESULT") :])


@pytest.mark.parametrize(("model", "host"), FIXED_TEXT)
def test_some_providers_send_the_text_to_their_fixed_host(recorded, model, host):
    events = recorded[model]["events"]
    assert {h for h, _ in events} == {host}, recorded[model]
    assert [h for h, text in events if text] == [host]


@pytest.mark.parametrize(
    ("name", "model", "credentials", "hosts"), SIGN_IN, ids=[row[0] for row in SIGN_IN]
)
def test_some_sign_ins_go_to_a_fixed_host_without_the_text(
    recorded, name, model, credentials, hosts
):
    events = recorded[name]["events"]
    assert [h for h, text in events if h != GATEWAY and text] == [], recorded[name]
    assert list(dict.fromkeys(h for h, _ in events if h != GATEWAY)) == hosts, recorded[name]
    if name.startswith(("gigachat", "github-copilot", "watsonx")):
        assert events[-1][0] == GATEWAY, recorded[name]
        if not model.startswith("watsonx_text/"):
            assert events[-1][1], recorded[name]


@pytest.mark.parametrize(
    "name", [row[0] for row in CONTROL] + ["gigachat-own-auth", "unified-gateway"]
)
def test_other_routes_send_everything_to_the_configured_address(recorded, name):
    events = recorded[name]["events"]
    assert {h for h, _ in events} == {GATEWAY}, recorded[name]
    # The text of watsonx_text/ is a matter of its own (#1035); here only the address counts.
    assert any(text for _, text in events) or name == "watsonx-text-token"


@pytest.mark.parametrize(
    ("name", "model", "credentials", "host"), BLOCK, ids=[row[0] for row in BLOCK]
)
def test_api_base_of_the_litellm_block(recorded, name, model, credentials, host):
    events = recorded["block-" + name]["events"]
    assert [h for h, text in events if text] == ([host] if host else []), recorded["block-" + name]


@pytest.mark.parametrize(
    ("name", "host"),
    [
        ("chatgpt-saved", "chatgpt.com"),
        ("chatgpt-key", GATEWAY),
        ("gateway-groq", GATEWAY),
        ("gateway-gigachat", GATEWAY),
        ("gateway-bedrock", GATEWAY),
    ],
)
def test_where_chatgpt_and_gateway_requests_send_the_text(recorded, name, host):
    events = recorded[name]["events"]
    assert [h for h, text in events if text] == [host], recorded[name]


@pytest.mark.parametrize(
    ("name", "host"),
    [
        ("env-cli-openai", GATEWAY),
        ("env-cli-gigachat", "gigachat.devices.sberbank.ru"),
        ("env-api-gigachat", GATEWAY),
    ],
)
def test_openai_api_base_differs_between_command_line_and_api_server(recorded, name, host):
    events = recorded[name]["events"]
    assert [h for h, text in events if text] == [host], recorded[name]


def test_privacy_names_the_providers_with_a_fixed_host():
    models = (
        [model for model, _ in FIXED_TEXT]
        + [row[1] for row in SIGN_IN]
        + [model for _, model, _, host in BLOCK if host != GATEWAY]
    )

    def _prefix(model: str) -> str:
        """The provider prefix of *model* for PRIVACY.md."""
        parts = model.split("/")
        if len(parts) > 1 and parts[0] == "bedrock" and parts[1] == "agentcore":
            return parts[0] + "/" + parts[1] + "/"
        return parts[0] + "/"

    prefixes = {_prefix(model) for model in models}
    guide = (ROOT / "examples/configuration/README.md").read_text(encoding="utf-8")
    assert "../../PRIVACY.md#providers-that-do-not-use-only-api_base" in guide
    for file in ("PRIVACY.md",):
        text = (ROOT / file).read_text(encoding="utf-8")
        lines = text.splitlines()
        starts = [
            i
            for i, line in enumerate(lines)
            if line.lstrip("#").strip() == "Providers that do not use only api_base"
            and line.startswith("#")
        ]
        assert len(starts) == 1, f"{file} does not name the providers with a fixed host"
        body = []
        for line in lines[starts[0] + 1 :]:
            if line.startswith("#"):
                break
            body.append(line)
        listed = "\n".join(body)
        missing = [f"`{prefix}`" for prefix in sorted(prefixes) if f"`{prefix}`" not in listed]
        assert not missing, f"{file} does not name {missing}"
