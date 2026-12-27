"""Where a request goes, under which name and with which key (#423).

What LiteLLM does with the answer: ``tests/contract/test_llm_gateway_hosts.py``.
"""

from __future__ import annotations

import os

import litellm
import pytest

from openkb import cli
from openkb.cli import _KNOWN_PROVIDER_KEYS, _setup_llm_key
from openkb.config import LlmCredentialBundle, resolve_credential_bundle
from openkb.llm_endpoint import (
    GatewayConfigError,
    LlmRoute,
    gateway_model,
    llm_route,
    use_gateway,
)

GATEWAY = "http://gateway.example.com/v1"
KEY = "fake-gateway-key"


@pytest.fixture(autouse=True)
def clean_process(monkeypatch, tmp_path):
    saved = dict(os.environ)
    for name in list(os.environ):
        if name.endswith(("_API_KEY", "_API_BASE", "_BASE_URL")):
            del os.environ[name]
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", tmp_path / "global")
    monkeypatch.setattr(litellm, "api_key", None)
    monkeypatch.setattr(litellm, "api_base", None)
    yield
    use_gateway(None)
    os.environ.clear()
    os.environ.update(saved)


def _kb(tmp_path, config: str):
    (tmp_path / "kb" / ".openkb").mkdir(parents=True)
    (tmp_path / "kb" / ".openkb" / "config.yaml").write_text(config)
    (tmp_path / "kb" / ".env").write_text(f"LLM_API_KEY={KEY}\n")
    return tmp_path / "kb"


@pytest.mark.parametrize(
    "model,sent",
    [
        ("openai/local/x", "local/x"),
        ("openai/openai/x", "openai/x"),
        ("litellm/openai/x", "x"),
        ("anthropic/x", "anthropic/x"),
        ("ollama/x", "ollama/x"),
        ("ollama_chat/x", "ollama/x"),
        ("litellm/ollama_chat/x", "ollama/x"),
        ("openai/ollama_chat/x", "ollama_chat/x"),
        ("local/x", "local/x"),
        ("x", "x"),
    ],
)
def test_the_name_a_gateway_receives(model, sent):
    routed = gateway_model(model)
    assert litellm.get_llm_provider(routed, api_base=GATEWAY)[:2] == (sent, "openai")
    assert gateway_model(routed) == routed


def test_cli_and_rest_make_the_same_decision(tmp_path):
    kb = _kb(tmp_path, f"model: anthropic/x\ngateway_api_base: {GATEWAY}\n")
    route = llm_route("anthropic/x", resolve_credential_bundle(kb))
    assert route == LlmRoute("openai/anthropic/x", GATEWAY, KEY)
    _setup_llm_key(kb)
    assert llm_route("anthropic/x") == LlmRoute(route.model, route.api_base)
    assert litellm.api_key == route.api_key  # LiteLLM takes the key from here


def test_the_gateway_key_is_not_given_to_the_providers(tmp_path):
    _setup_llm_key(_kb(tmp_path, f"model: anthropic/x\ngateway_api_base: {GATEWAY}\n"))
    holders = {name for name in _KNOWN_PROVIDER_KEYS if os.environ.get(name)}
    assert holders == {"OPENAI_API_KEY"}
    assert os.environ["OPENAI_BASE_URL"] == litellm.api_base == GATEWAY


def test_the_litellm_block_does_not_move_the_requests(tmp_path):
    other = "http://other.example.com/v1"
    config = f"model: openai/x\ngateway_api_base: {GATEWAY}\nlitellm:\n  api_base: {other}\n"
    _setup_llm_key(_kb(tmp_path, config))
    assert litellm.api_base == GATEWAY


@pytest.mark.parametrize("model", ["anthropic/x", "gpt-5.4", "ollama/x"])
def test_without_a_gateway_the_model_name_stays(model):
    bundle = LlmCredentialBundle(api_key=KEY, base_url="http://env.example.com")
    assert llm_route(model, bundle) == LlmRoute(model, "http://env.example.com", KEY)
    os.environ["LLM_API_KEY"] = KEY  # no search for a local server
    assert llm_route(model) == LlmRoute(model)


VARS = ("OPENAI_BASE_URL", "OPENAI_API_BASE", "OLLAMA_API_BASE")


def _addresses() -> list[str | None]:
    return [litellm.api_base, *(os.environ.get(name) for name in VARS)]


def test_without_gateway_api_base_the_old_addresses_come_back(tmp_path):
    """``openkb watch`` reads the config for every file, so ``gateway_api_base`` can go away."""
    old = "http://shell.example.com/v1"
    os.environ["OPENAI_API_BASE"] = old
    os.environ["OLLAMA_API_BASE"] = old
    kb = _kb(tmp_path, f"model: anthropic/x\ngateway_api_base: {GATEWAY}\n")
    config = kb / ".openkb" / "config.yaml"
    before = _addresses()

    _setup_llm_key(kb)
    _setup_llm_key(kb)  # the next file: the old values are not forgotten
    assert _addresses() == [GATEWAY] * 4
    second = "http://second.example.com/v1"
    config.write_text(f"model: anthropic/x\ngateway_api_base: {second}\n")
    _setup_llm_key(kb)
    assert _addresses() == [second] * 4
    config.write_text("model: anthropic/x\n")
    _setup_llm_key(kb)

    assert _addresses() == before
    assert llm_route("anthropic/x") == LlmRoute("anthropic/x")


def test_an_address_in_the_env_file_takes_over_from_a_removed_gateway(tmp_path):
    kb = _kb(tmp_path, f"model: openai/x\ngateway_api_base: {GATEWAY}\n")
    _setup_llm_key(kb)
    new = "http://new.example.com/v1"
    (kb / ".env").write_text(f"LLM_API_KEY={KEY}\nOPENAI_API_BASE={new}\n")
    (kb / ".openkb" / "config.yaml").write_text("model: openai/x\n")
    _setup_llm_key(kb)
    assert os.environ["OPENAI_API_BASE"] == new
    assert litellm.api_base is None and "OPENAI_BASE_URL" not in os.environ


def test_a_wrong_gateway_api_base_leaves_the_gateway_in_place(tmp_path):
    """A chat goes on after a failed ``/add``; its key must not go to a provider."""
    kb = _kb(tmp_path, f"model: anthropic/x\ngateway_api_base: {GATEWAY}\n")
    _setup_llm_key(kb)
    (kb / ".openkb" / "config.yaml").write_text("model: anthropic/x\ngateway_api_base: gateway\n")
    with pytest.raises(GatewayConfigError):
        _setup_llm_key(kb)
    assert _addresses() == [GATEWAY] * 4


def test_the_gateway_is_never_off_while_a_document_is_added(tmp_path, monkeypatch):
    """A chat asks questions meanwhile (#620); their key must not go to a provider."""
    config = (
        "model: anthropic/x\ngateway_api_base: {}\nlitellm:\n  api_base: http://other.example.com\n"
    )
    kb = _kb(tmp_path, config.format(GATEWAY))
    _setup_llm_key(kb)
    seen = []
    for name in ("load_env_file", "set_timeout", "_apply_litellm_settings"):

        def watched(*args, _real=getattr(cli, name), **kwargs):
            result = _real(*args, **kwargs)
            seen.append((llm_route("anthropic/x"), *_addresses()))
            return result

        monkeypatch.setattr(cli, name, watched)
    _setup_llm_key(kb)
    assert len(seen) >= 3
    assert set(seen) == {(LlmRoute("openai/anthropic/x", GATEWAY), *[GATEWAY] * 4)}
