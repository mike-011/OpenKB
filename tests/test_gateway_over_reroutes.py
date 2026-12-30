"""Settings of LiteLLM that a gateway switches off, in one process (#944)."""

import logging
import os

import litellm
import pytest

import openkb.cli
from openkb import llm_endpoint
from openkb.api_config import read_kb_config
from openkb.config import resolve_credential_bundle

GATEWAY = "gateway_api_base: http://gateway.example.com/v1\n"
IGNORED = "USE_LITELLM_PROXY is ignored: gateway_api_base in config.yaml takes its place."
switch_is_on = litellm.LiteLLMProxyChatConfig.should_use_litellm_proxy_by_default


@pytest.fixture(autouse=True)
def clean_process(monkeypatch):
    saved = dict(os.environ)
    for name in list(os.environ):
        if name.endswith(("_API_KEY", "_API_BASE", "_BASE_URL")):
            del os.environ[name]
    values = {"use_litellm_proxy": False, "model_fallbacks": None, "model_alias_map": {}}
    for name, value in {"api_key": None, "api_base": None, **values}.items():
        monkeypatch.setattr(litellm, name, value)
    monkeypatch.setattr(llm_endpoint, "_ignored", set())
    yield
    llm_endpoint.use_gateway(None)
    os.environ.clear()
    os.environ.update(saved)


def _kb(tmp_path, config: str, env: str = "USE_LITELLM_PROXY=true\n"):
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True, exist_ok=True)
    (kb / ".openkb" / "config.yaml").write_text(f"model: openai/x\n{config}")
    (kb / ".env").write_text(f"LLM_API_KEY=fake-key\n{env}")
    return kb


@pytest.mark.parametrize("use", [openkb.cli._setup_llm_key, resolve_credential_bundle])
def test_the_ignored_switch_is_named_once(tmp_path, monkeypatch, caplog, use):
    monkeypatch.setenv("USE_LITELLM_PROXY", "true")
    kb = _kb(tmp_path, GATEWAY)
    with caplog.at_level(logging.WARNING, logger="openkb"):
        use(kb)
        use(kb)
    assert [r.getMessage() for r in caplog.records].count(IGNORED) == 1


def test_the_switch_is_never_on_while_documents_are_added(tmp_path, monkeypatch):
    """A chat asks questions while ``_setup_llm_key`` runs again for an added file."""
    block = "litellm: {use_litellm_proxy: true, model_alias_map: {openai/x: mistral/y}}\n"
    kb = _kb(tmp_path, GATEWAY + block)
    openkb.cli._setup_llm_key(kb)
    states = []
    apply, load = openkb.cli._apply_litellm_settings, openkb.cli.load_env_file

    def watched(function):
        def call(*args):
            function(*args)
            states.append((switch_is_on(), litellm.model_alias_map))

        return call

    monkeypatch.setattr(openkb.cli, "_apply_litellm_settings", watched(apply))
    monkeypatch.setattr(openkb.cli, "load_env_file", watched(load))
    openkb.cli._setup_llm_key(kb)
    assert states == [(False, {})] * 2


@pytest.mark.parametrize("key", ["", "LLM_API_KEY=fake-key\n"])
def test_the_settings_say_whether_the_knowledge_base_has_a_key(tmp_path, monkeypatch, key):
    monkeypatch.setenv("USE_LITELLM_PROXY", "true")
    kb = _kb(tmp_path, GATEWAY)
    (kb / ".env").write_text(key)
    assert read_kb_config(kb).has_api_key is bool(key)


@pytest.mark.parametrize("place", ["env file", "shell", "block"])
def test_the_switch_works_again_without_the_gateway(tmp_path, monkeypatch, place):
    """``openkb watch`` reads the config for every file."""
    block = "litellm: {use_litellm_proxy: true}\n" if place == "block" else ""
    env = "USE_LITELLM_PROXY=true\n" if place == "env file" else ""
    if place == "shell":
        monkeypatch.setenv("USE_LITELLM_PROXY", "true")
    openkb.cli._setup_llm_key(_kb(tmp_path, GATEWAY + block, env))
    assert not switch_is_on()
    openkb.cli._setup_llm_key(_kb(tmp_path, block, env))
    assert switch_is_on()


@pytest.mark.parametrize(
    "model", ["x", "openai/x", "ollama/x", "litellm_proxy/x", "openai/openai/x"]
)
def test_the_gateway_gets_the_same_name_with_and_without_the_switch(tmp_path, monkeypatch, model):
    bundle = resolve_credential_bundle(_kb(tmp_path, GATEWAY, ""))
    names = []
    for value in ("false", "true"):
        monkeypatch.setenv("USE_LITELLM_PROXY", value)
        # An agent resolves its name before the request does so again.
        route = llm_endpoint.llm_route(llm_endpoint.request_model(model, bundle), bundle)
        names.append(litellm.get_llm_provider(route.model, api_base=route.api_base)[0])
    assert names[0] == names[1]
