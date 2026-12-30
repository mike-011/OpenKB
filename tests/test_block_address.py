"""``api_base`` of the ``litellm:`` block counts for every provider that takes one (#1075)."""

from __future__ import annotations

import logging

import litellm
import pytest
import yaml
from pageindex import PageIndexAPIError

from openkb import block_address, indexer
from openkb.block_address import process_address, use_block_address
from openkb.cli import _setup_llm_key
from openkb.config import (
    LlmCredentialBundle,
    resolve_credential_bundle,
    resolve_model_settings,
)
from openkb.indexer import _index_backend
from openkb.llm_endpoint import llm_route, pinned_args

URL = "http://models.example.com/v1"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(block_address, "_process_address", None)
    monkeypatch.setattr(block_address, "_warned", set())
    monkeypatch.setattr(litellm, "api_base", None)
    monkeypatch.delenv("AWS_BEDROCK_RUNTIME_ENDPOINT", raising=False)
    for name in ("OLLAMA_API_BASE", "OPENAI_API_BASE", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


def _config(model: str, url: str | None = URL) -> dict:
    return {"model": model, "litellm": {"api_base": url} if url else {}}


def _addresses(model: str) -> set[str | None]:
    """Where compiling, the agents and PageIndex send their requests."""
    agents = resolve_model_settings()["extra_args"] or {}
    index = _index_backend(None) or {}
    return {llm_route(model).api_base, agents.get("api_base"), index.get("api_base")}


@pytest.mark.parametrize(
    "model", ["mistral/x", "bedrock/x", "huggingface/x", "groq/x", "openai/x", "ollama_chat/x", "x"]
)
def test_each_request_carries_the_address(model, monkeypatch):
    monkeypatch.setenv("GROQ_API_BASE", "http://other.example.com/v1")
    monkeypatch.setenv("OLLAMA_API_BASE", "http://127.0.0.1:11434")
    use_block_address(_config(model))
    assert _addresses(model) == {URL}


def test_a_running_watch_follows_the_config(tmp_path):
    folder = tmp_path / ".openkb"
    folder.mkdir()
    (tmp_path / ".env").write_text("LLM_API_KEY=fake-key\n", encoding="utf-8")

    def after(text: str) -> set[str | None]:
        (folder / "config.yaml").write_text(text, encoding="utf-8")
        _setup_llm_key(tmp_path)
        return _addresses(yaml.safe_load(text)["model"])

    assert after(f"model: mistral/x\nlitellm: {{api_base: {URL}}}\n") == {URL}
    other = "http://other.example.com/v1"
    assert after(f"model: ollama/x\nlitellm: {{api_base: {other}}}\n") == {other}
    assert after("model: ollama/x\n") == {None}
    assert litellm.api_base is None


def test_a_gateway_gets_all_requests():
    use_block_address(_config("mistral/x"))
    use_block_address(None)
    assert process_address() is None


@pytest.mark.parametrize("provider", block_address._FIXED_HOSTS)
def test_a_provider_with_a_fixed_host_is_named(provider, caplog):
    use_block_address(_config(f"{provider}/x"))
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert f"not used for {provider} models. The requests go to " in record.getMessage()
    assert process_address() is None


@pytest.mark.parametrize("model", ["github_copilot/x", "chatgpt/x"])
def test_a_provider_with_a_sign_in_keeps_its_own_address(tmp_path, model):
    (tmp_path / ".openkb").mkdir()
    config = f"model: {model}\nlitellm: {{api_base: {URL}}}\n"
    (tmp_path / ".openkb" / "config.yaml").write_text(config, encoding="utf-8")
    (tmp_path / ".env").write_text("LLM_API_KEY=fake-key\n", encoding="utf-8")
    assert resolve_credential_bundle(tmp_path).base_url is None


@pytest.mark.parametrize(
    ("model", "service"),
    [
        ("github_copilot/x", "GitHub Copilot, at the address that GitHub names"),
        ("chatgpt/x", "ChatGPT, or to CHATGPT_API_BASE or OPENAI_CHATGPT_API_BASE if"),
    ],
)
def test_a_provider_with_a_sign_in_is_named(caplog, model, service):
    """With the variables that LiteLLM reads for it: they can change the address."""
    use_block_address({"model": model})
    assert not caplog.records
    use_block_address(_config(model))
    use_block_address(_config(model))
    (record,) = caplog.records
    assert f"The requests go to {service}" in record.getMessage()


@pytest.mark.parametrize("block", ["[]", "{api_base: }", "{api_base: 5}", "{api_base: ' '}"])
def test_an_empty_or_damaged_block_names_no_address(block):
    config = {"model": "openai/x", "litellm": yaml.safe_load(block)}
    assert block_address.block_address(config) is None


@pytest.mark.parametrize("model", ["bedrock/x", "bedrock/converse/x", "anthropic.claude-v2"])
def test_the_variable_of_bedrock_comes_first(model, monkeypatch):
    assert block_address.block_address(_config(model)) == URL
    monkeypatch.setenv("AWS_BEDROCK_RUNTIME_ENDPOINT", "http://mine.example.com")
    assert block_address.block_address(_config(model)) is None


@pytest.mark.parametrize(
    "model", ["bedrock_mantle/x", "bedrock/mantle/x", "bedrock/claude_platform/x"]
)
def test_other_ways_to_bedrock_do_not_read_that_variable(model, monkeypatch):
    monkeypatch.setenv("AWS_BEDROCK_RUNTIME_ENDPOINT", "http://mine.example.com")
    assert block_address.block_address(_config(model)) == URL


def test_a_model_name_with_mantle_is_not_bedrock_mantle(monkeypatch):
    monkeypatch.setenv("AWS_BEDROCK_RUNTIME_ENDPOINT", "http://mine.example.com")
    model = "bedrock/converse/anthropic.mantle-v1:0"
    assert block_address.block_address(_config(model)) is None


@pytest.mark.parametrize("model", ["replicate/a/b", "github_copilot/x", "sagemaker/x"])
def test_with_the_proxy_switch_the_block_counts_for_every_model(model, monkeypatch, caplog):
    """The address of a LiteLLM proxy can stand in the block."""
    use_block_address(_config(model))
    assert litellm.api_base is None
    caplog.clear()
    monkeypatch.setenv("USE_LITELLM_PROXY", "true")
    use_block_address(_config(model))
    assert (block_address.process_address(), litellm.api_base) == (URL, URL)
    assert caplog.text == ""


def test_a_later_mantle_in_the_name_is_not_the_route(monkeypatch):
    """LiteLLM takes ``converse`` here and asks the variable (#1089)."""
    monkeypatch.setenv("AWS_BEDROCK_RUNTIME_ENDPOINT", "http://mine.example.com")
    assert block_address.block_address(_config("bedrock/converse/mantle/x")) is None


def test_agentcore_goes_to_its_own_host(caplog):
    arn = "arn:aws:bedrock-agentcore:us-west-2:000000000000:runtime/x"
    use_block_address(_config(f"bedrock/agentcore/{arn}"))
    assert process_address() is None
    assert "The requests go to Bedrock AgentCore" in caplog.text


def test_a_request_keeps_the_address_only_where_the_proxy_could_take_it(monkeypatch):
    use_block_address(_config("openai/gpt-5.4-pro"))
    assert block_address.process_extra() == {}
    monkeypatch.setenv("USE_LITELLM_PROXY", "true")
    use_block_address(_config("openai/gpt-5.4-pro"))
    kept = {"_skip_responses_api_bridge": True}
    assert llm_route("openai/gpt-5.4-pro").extra == kept
    assert _index_backend(None) == {"api_base": URL, **kept}
    use_block_address(None)
    assert block_address.process_extra() == {}


def test_an_address_of_the_server_may_get_the_keys_of_the_server(monkeypatch):
    monkeypatch.setenv("USE_LITELLM_PROXY", "true")
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", "http://Models.example.com:80")
    assert pinned_args(LlmCredentialBundle(base_url=URL)) == {}
    other = pinned_args(LlmCredentialBundle(base_url="http://other.example.com"))
    assert other["api_key"] == "no-key"


@pytest.mark.parametrize("model,key", [("litellm_proxy/x", "no-key"), ("openai/x", None)])
def test_without_the_switch_only_a_model_of_the_proxy_could_take_its_key(monkeypatch, model, key):
    monkeypatch.delenv("USE_LITELLM_PROXY", raising=False)
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", "http://proxy.example.com")
    bundle = LlmCredentialBundle(base_url=URL)
    assert llm_route(model, bundle).api_key == key
    assert (_index_backend(bundle, model) or {}).get("api_key") == key


@pytest.mark.parametrize(
    ("model", "said"),
    [
        ("groq/llama-3.3-70b", "groq"),
        ("gigachat/GigaChat", "gigachat"),
        ("claude-sonnet-4-5", "anthropic"),
        ("gpt-5-mini", None),
        ("lm_studio/qwen", None),
        ("ollama_chat/gemma3", None),
    ],
)
def test_an_openai_address_that_does_nothing_is_named(tmp_path, caplog, model, said):
    """The documents go to the provider, not to the address of the user (#1122)."""
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text(f"model: {model}\n", encoding="utf-8")
    (tmp_path / ".env").write_text(f"OPENAI_API_BASE={URL}\nLLM_API_KEY=k\n", encoding="utf-8")
    for _ in range(2):  # ``openkb watch`` comes here for every file
        _setup_llm_key(tmp_path)
    lines = [r.getMessage() for r in caplog.records if "is not used for" in r.getMessage()]
    assert [line.split(" is not used for ")[1].split()[0] for line in lines] == [said] * bool(said)
    assert "models.example.com" not in "".join(lines)


@pytest.mark.parametrize("setting", ["gateway_api_base: URL", "litellm: {api_base: URL}"])
def test_another_setting_makes_the_openai_address_no_news(tmp_path, caplog, setting):
    (tmp_path / ".openkb").mkdir()
    text = f"model: groq/x\n{setting.replace('URL', URL)}\n"
    (tmp_path / ".openkb" / "config.yaml").write_text(text, encoding="utf-8")
    (tmp_path / ".env").write_text(f"OPENAI_API_BASE={URL}\nLLM_API_KEY=k\n", encoding="utf-8")
    _setup_llm_key(tmp_path)
    assert "OPENAI_API_BASE in" not in caplog.text


def test_an_openai_address_of_the_shell_is_no_news(tmp_path, caplog, monkeypatch):
    monkeypatch.setenv("OPENAI_API_BASE", URL)
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: groq/x\n", encoding="utf-8")
    _setup_llm_key(tmp_path)
    assert "is not used for" not in caplog.text


@pytest.mark.parametrize("place", ["shell", ".env"])
@pytest.mark.parametrize(
    ("model", "address"), [("groq/x", None), ("gpt-5-mini", URL), ("ollama_chat/gemma3", URL)]
)
def test_the_index_of_a_long_pdf_follows_the_same_rule(
    tmp_path, monkeypatch, caplog, place, model, address
):
    """PageIndex got the address, and with it the key and the pages (#1122)."""
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text(f"model: {model}\n", encoding="utf-8")
    lines = "LLM_API_KEY=k\n"
    if place == "shell":
        monkeypatch.setenv("OPENAI_API_BASE", URL)
    else:
        lines += f"OPENAI_API_BASE={URL}\n"
    (tmp_path / ".env").write_text(lines, encoding="utf-8")
    seen = []

    def client(config, bundle, store, mode):
        seen.append(bundle)
        raise PageIndexAPIError("stop")

    monkeypatch.setattr(indexer, "_local_client", client)
    monkeypatch.setattr(indexer, "_check_model", lambda *args: None)
    monkeypatch.setattr(indexer, "_local_modes", lambda path: ["standard"])
    _setup_llm_key(tmp_path)
    with pytest.raises(RuntimeError, match="Failed to index"):
        indexer._index_locally(tmp_path / "a.pdf", tmp_path)

    (bundle,) = seen
    assert (bundle.base_url, bundle.api_key) == (address, "k")
    assert address or "models.example.com" not in caplog.text


def test_the_api_server_uses_the_openai_address_for_every_model(tmp_path):
    """It never calls ``_setup_llm_key``."""
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: groq/x\n", encoding="utf-8")
    (tmp_path / ".env").write_text(f"OPENAI_API_BASE={URL}\n", encoding="utf-8")
    assert not block_address.openai_var_is_unused()
    assert resolve_credential_bundle(tmp_path).base_url == URL
