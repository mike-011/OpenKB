"""``api_base`` of the ``litellm:`` block counts for every provider that takes one (#1075)."""

from __future__ import annotations

import logging
import os

import litellm
import pytest

from openkb import block_address
from openkb.block_address import use_block_address
from openkb.config import resolve_credential_bundle
from openkb.llm_endpoint import llm_route

URL = "http://models.example.com/v1"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    saved = dict(os.environ)
    for name in saved:
        if name.endswith(("_API_BASE", "_BASE_URL")):
            del os.environ[name]
    monkeypatch.setattr(block_address, "_set_here", {})
    yield
    os.environ.clear()
    os.environ.update(saved)


def _address(model: str) -> str | None:
    return litellm.get_llm_provider(model)[3]


@pytest.mark.parametrize(
    "provider", ["mistral", "deepseek", "groq", "xai", "together_ai", "zai", "fireworks_ai"]
)
def test_the_request_goes_to_the_block_until_it_is_gone(provider):
    before = _address(f"{provider}/x")
    assert before is not None and "models.example.com" not in before
    use_block_address(f"{provider}/x", URL)
    assert _address(f"{provider}/x") == URL
    use_block_address("deepseek/y", "http://other.example.com/v1")  # a running watch
    assert _address("deepseek/y") == "http://other.example.com/v1"
    use_block_address("deepseek/y", None)
    assert _address(f"{provider}/x") == before


@pytest.mark.parametrize("model", ["openai/x", "anthropic/x", "gemini/x", "ollama_chat/x", "?"])
def test_nothing_is_set_where_litellm_reads_the_block(model, caplog):
    before = dict(os.environ)
    use_block_address(model, URL)
    assert dict(os.environ) == before and caplog.text == ""


def test_an_address_that_cannot_be_used_is_named(caplog):
    use_block_address("poe/x", URL)
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "not used for poe models. The requests go to api.poe.com." in record.getMessage()
    assert not block_address._set_here


def test_the_variable_of_the_provider_stays(caplog, monkeypatch):
    monkeypatch.setenv("GROQ_API_BASE", "http://mine.example.com/v1")
    use_block_address("groq/x", URL)
    assert _address("groq/x") == "http://mine.example.com/v1"
    assert "The requests go to mine.example.com." in caplog.text


def test_ollama_compiles_where_it_answers(monkeypatch):
    """The questions went to the block and the documents to the variable."""
    monkeypatch.setenv("OLLAMA_API_BASE", "http://127.0.0.1:11434")
    monkeypatch.setattr(litellm, "api_base", URL)
    assert llm_route("ollama_chat/x").api_base == URL


@pytest.mark.parametrize("model", ["github_copilot/x", "chatgpt/x"])
def test_a_provider_with_a_sign_in_keeps_its_own_address(tmp_path, model):
    (tmp_path / ".openkb").mkdir()
    config = f"model: {model}\nlitellm: {{api_base: {URL}}}\n"
    (tmp_path / ".openkb" / "config.yaml").write_text(config, encoding="utf-8")
    (tmp_path / ".env").write_text("LLM_API_KEY=fake-key\n", encoding="utf-8")
    assert resolve_credential_bundle(tmp_path).base_url is None


@pytest.mark.parametrize("block", ["[]", "{api_base: }", "{api_base: 5}", "{api_base: ' '}"])
def test_an_empty_or_damaged_block_names_no_address(block):
    import yaml

    config = {"model": "openai/x", "litellm": yaml.safe_load(block)}
    assert block_address.block_address(config) is None
