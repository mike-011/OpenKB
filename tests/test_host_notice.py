"""Which address of a knowledge base is named in the notice, and which is not (#932)."""

import logging
import os

import litellm
import pytest

from openkb.cli import _setup_llm_key
from openkb.config import resolve_credential_bundle, resolve_model_settings
from openkb.llm_endpoint import use_gateway

HOST = "models.example.com"
URL = f"https://{HOST}/v1"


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


def _kb(tmp_path, config: str, *env: str):
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text(config)
    (kb / ".env").write_text("\n".join(["LLM_API_KEY=fake-key", *env, ""]))
    return kb


def _notices(caplog) -> list[str]:
    return [m for r in caplog.records if (m := r.getMessage()).startswith("LLM requests of")]


@pytest.mark.parametrize(
    "model,block,env,source",
    [
        ("openai/x", f"api_base: {URL}", "", "litellm: api_base in config.yaml"),
        ("anthropic/x", f"api_base: {URL}", "", "litellm: api_base in config.yaml"),
        ("ollama/x", f"api_base: {URL}", "", "litellm: api_base in config.yaml"),
        ("openai/x", "", f"OPENAI_API_BASE={URL}", "OPENAI_API_BASE in .env"),
        ("openai/x", "", f"OPENAI_BASE_URL={URL}", "OPENAI_BASE_URL in .env"),
        ("ollama/x", "", f"OLLAMA_API_BASE={URL}", "OLLAMA_API_BASE in .env"),
        ("ollama/x", "", f"OPENAI_API_BASE={URL}", "OPENAI_API_BASE in .env"),
        ("anthropic/x", "", f"ANTHROPIC_API_BASE={URL}", "ANTHROPIC_API_BASE in .env"),
        ("anthropic/x", "", f"ANTHROPIC_BASE_URL={URL}", "ANTHROPIC_BASE_URL in .env"),
        # LiteLLM has an address of its own for these, and the variable changes it.
        ("groq/x", "", f"GROQ_API_BASE={URL}", "GROQ_API_BASE in .env"),
        ("mistral/x", "", f"MISTRAL_AZURE_API_BASE={URL}", "MISTRAL_AZURE_API_BASE in .env"),
        ("chatgpt/x", "", f"CHATGPT_API_BASE={URL}", "CHATGPT_API_BASE in .env"),
        (
            "github_copilot/x",
            "",
            f"GITHUB_COPILOT_API_BASE={URL}",
            "GITHUB_COPILOT_API_BASE in .env, "
            "used at the first sign-in, or if GitHub names no address",
        ),
        # LiteLLM does not read litellm.api_base for these (#1075).
        ("groq/x", f"api_base: {URL}", "", "litellm: api_base in config.yaml"),
        ("mistral/x", f"api_base: {URL}", "", "litellm: api_base in config.yaml"),
        ("deepseek/x", f"api_base: http://{HOST}", "", "litellm: api_base in config.yaml"),
        ("fireworks_ai/x", f"api_base: {URL}", "", "litellm: api_base in config.yaml"),
        ("bedrock/x", f"api_base: {URL}", "", "litellm: api_base in config.yaml"),
        (
            "replicate/a/b",
            f"api_base: {URL}",
            "USE_LITELLM_PROXY=true",
            "litellm: api_base in config.yaml",
        ),
        (
            "bedrock/x",
            "api_base: http://block.example.com",
            f"AWS_BEDROCK_RUNTIME_ENDPOINT={URL}",
            "AWS_BEDROCK_RUNTIME_ENDPOINT in .env",
        ),
    ],
)
def test_the_command_line_names_the_host_once(tmp_path, caplog, model, block, env, source):
    kb = _kb(tmp_path, f"model: {model}\nlitellm: {{{block}}}\n", env)
    with caplog.at_level(logging.WARNING, logger="openkb"):
        _setup_llm_key(kb)
        _setup_llm_key(kb)
    assert _notices(caplog) == [f"LLM requests of {kb} go to {HOST} ({source})."]
    assert "fake-key" not in caplog.text


@pytest.mark.parametrize(
    "model,block,env",
    [
        ("openai/x", "drop_params: true", ""),
        # Set, but no request of this model goes there.
        ("anthropic/x", "", f"OPENAI_API_BASE={URL}"),
        ("openai/x", "", f"OLLAMA_API_BASE={URL}"),
        ("mistral/x", "", f"MISTRAL_API_BASE={URL}"),
        ("groq/x", "", "OPENAI_API_BASE=https://api.groq.com/openai/v1"),
        ("replicate/a/b", f"api_base: {URL}", ""),
    ],
)
def test_an_address_that_is_not_used_is_not_named(tmp_path, caplog, model, block, env):
    kb = _kb(tmp_path, f"model: {model}\nlitellm: {{{block}}}\n", env)
    with caplog.at_level(logging.WARNING, logger="openkb"):
        _setup_llm_key(kb)
    assert _notices(caplog) == []


@pytest.mark.parametrize(
    "model,switch",
    [("gpt-5.4-pro", "USE_LITELLM_PROXY=true"), ("litellm_proxy/gpt-5.4-pro", "")],
)
def test_the_proxy_gets_nothing_next_to_the_block(tmp_path, caplog, model, switch):
    """LiteLLM would send models with the Responses API there; ``KEEP_ADDRESS`` prevents it."""
    env = ("LITELLM_PROXY_API_BASE=http://hidden.example.com", switch)
    kb = _kb(tmp_path, f"model: {model}\nlitellm: {{api_base: {URL}}}\n", *env)
    with caplog.at_level(logging.WARNING, logger="openkb"):
        _setup_llm_key(kb)
    (line,) = _notices(caplog)
    assert HOST in line and "hidden.example.com" not in line
    assert resolve_model_settings()["extra_args"]["_skip_responses_api_bridge"] is True


@pytest.mark.parametrize("own", ["", f"OPENAI_API_BASE={URL}"])
def test_the_address_of_the_user_is_not_named(tmp_path, caplog, monkeypatch, own):
    """From the shell, also when the .env of the knowledge base has one that does not win."""
    monkeypatch.setenv("OPENAI_API_BASE", "http://mine.example.com/v1")
    kb = _kb(tmp_path, "model: openai/x\n", own)
    with caplog.at_level(logging.WARNING, logger="openkb"):
        _setup_llm_key(kb)
        _setup_llm_key(kb)
    assert _notices(caplog) == []


@pytest.mark.parametrize("use", [_setup_llm_key, resolve_credential_bundle])
def test_the_global_env_file_is_not_named(tmp_path, caplog, use):
    (tmp_path / "global").mkdir()
    (tmp_path / "global" / ".env").write_text(f"OPENAI_API_BASE={URL}\n")
    kb = _kb(tmp_path, "model: openai/x\n")
    with caplog.at_level(logging.WARNING, logger="openkb"):
        use(kb)
    assert _notices(caplog) == []


def test_a_rest_request_goes_to_the_address_of_the_block(tmp_path, caplog, monkeypatch):
    monkeypatch.setenv("OPENAI_API_BASE", "http://server.example.com/v1")
    kb = _kb(
        tmp_path,
        f"model: mistral/x\nlitellm: {{api_base: {URL}}}\n",
        "OPENAI_API_BASE=http://file.example.com/v1",
    )
    with caplog.at_level(logging.WARNING, logger="openkb"):
        for _ in range(2):
            assert resolve_credential_bundle(kb).base_url == URL
    source = "litellm: api_base in config.yaml"
    assert _notices(caplog) == [f"LLM requests of {kb} go to {HOST} ({source})."]


def test_a_rest_request_names_the_env_file_and_not_the_server(tmp_path, caplog, monkeypatch):
    """Over REST the ``.env`` of the knowledge base wins over the server."""
    monkeypatch.setenv("OPENAI_API_BASE", "http://server.example.com/v1")
    kb = _kb(tmp_path, "model: openai/x\n")
    with caplog.at_level(logging.WARNING, logger="openkb"):
        assert resolve_credential_bundle(kb).base_url == "http://server.example.com/v1"
        assert _notices(caplog) == []
        (kb / ".env").write_text(f"OPENAI_API_BASE={URL}\n")
        for _ in range(2):
            assert resolve_credential_bundle(kb).base_url == URL
    assert _notices(caplog) == [f"LLM requests of {kb} go to {HOST} (OPENAI_API_BASE in .env)."]


@pytest.mark.parametrize(
    "address,shown",
    [
        (f"https://user:s3cret@{HOST}/v1?token=s3cret", HOST),
        # "/" in a password ends the host early: the "host" is a part of the login.
        (f"https://s3cret:12/34@{HOST}/v1", "an address that is not a plain http(s) URL"),
        ("s3cret-without-scheme", "an address that is not a plain http(s) URL"),
    ],
)
def test_no_login_in_the_notice(tmp_path, caplog, address, shown):
    kb = _kb(tmp_path, f'model: openai/x\nlitellm: {{api_base: "{address}"}}\n')
    with caplog.at_level(logging.WARNING, logger="openkb"):
        _setup_llm_key(kb)
    (message,) = _notices(caplog)
    assert f"go to {shown} (" in message
    assert "s3cret" not in caplog.text


def test_a_sign_in_provider_is_not_asked_for_its_address(tmp_path, caplog, monkeypatch):
    """LiteLLM starts the device sign-in when it is asked for the address of Copilot."""
    monkeypatch.setattr(litellm, "get_llm_provider", lambda model: pytest.fail("asked"))
    kb = _kb(tmp_path, f"model: github_copilot/x\nlitellm: {{api_base: {URL}}}\n")
    with caplog.at_level(logging.WARNING, logger="openkb"):
        _setup_llm_key(kb)
    assert _notices(caplog) == []
