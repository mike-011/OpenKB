"""The gateway setting is called ``gateway_api_base``; ``api_base`` is not one (#931)."""

import logging
import os

import litellm
import pytest

from openkb.cli import _setup_llm_key
from openkb.config import resolve_credential_bundle
from openkb.llm_endpoint import use_gateway

GATEWAY = "http://gateway.example.com/v1"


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
    (tmp_path / "kb" / ".env").write_text("LLM_API_KEY=fake-key\n")
    return tmp_path / "kb"


def _messages(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "'api_base'" in r.getMessage()]


def test_gateway_api_base_is_the_setting(tmp_path, caplog):
    bundle = resolve_credential_bundle(
        _kb(tmp_path, f"model: openai/x\ngateway_api_base: {GATEWAY}\n")
    )
    assert (bundle.base_url, bundle.gateway) == (GATEWAY, True)
    assert _messages(caplog) == []


@pytest.mark.parametrize("use", [_setup_llm_key, resolve_credential_bundle])
def test_a_top_level_api_base_is_named_once_and_does_nothing(tmp_path, caplog, use):
    """The warning names the right key, and no part of the value: it may hold a password."""
    kb = _kb(tmp_path, "model: openai/x\napi_base: http://user:s3cret@old.example.com/v1\n")
    with caplog.at_level(logging.WARNING, logger="openkb"):
        use(kb)
        use(kb)
    (message,) = _messages(caplog)
    assert "'gateway_api_base'" in message and str(kb / ".openkb" / "config.yaml") in message
    assert "s3cret" not in caplog.text and "old.example.com" not in caplog.text
    bundle = resolve_credential_bundle(kb)
    assert (bundle.base_url, bundle.gateway, litellm.api_base) == (None, False, None)


def test_api_base_in_the_litellm_block_keeps_its_name(tmp_path, caplog):
    kb = _kb(tmp_path, f"model: openai/x\nlitellm:\n  api_base: {GATEWAY}\n")
    with caplog.at_level(logging.WARNING, logger="openkb"):
        _setup_llm_key(kb)
    assert litellm.api_base == GATEWAY
    assert _messages(caplog) == []
