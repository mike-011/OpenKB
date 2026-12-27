"""One pure LLM-endpoint resolver shared by CLI and REST (#222).

Before #222 the endpoint (``api_base``) was decided in five places:
``cli._setup_llm_key``'s ``.env`` loading, ``config.resolve_credential_bundle``,
import-time code in ``agent.ollama_adapter``, the adapter's
``_ensure_ollama_settings``, and inline env reads in ``agent.compiler._llm_call``
/ ``_llm_call_async``. Two of them mutated ``os.environ`` / the ``litellm``
module — one of those at *import* time — so the answer depended on import
order and on which KB a concurrent request happened to touch first.

These tests pin the single-resolver contract at each former site: the resolver
itself (pure, layered precedence, local-server probe policy), the REST
credential bundle, the CLI apply step (``cli._setup_llm_key``), and bare LLM
calls in ``agent.compiler``.
"""

from __future__ import annotations

import logging
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from openkb.agent.ollama_adapter import is_ollama_backend
from openkb.llm_endpoint import GatewayConfigError, resolve_llm_endpoint
from openkb.local_server import CLOUD_CREDENTIAL_VARS


def _fake_response(text: str = "ok") -> MagicMock:
    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock()]
    mock_resp.choices[0].message.content = text
    mock_resp.usage = MagicMock(prompt_tokens=100, completion_tokens=50)
    mock_resp.usage.prompt_tokens_details = None
    return mock_resp


MESSAGES = [{"role": "user", "content": "hi"}]
OLLAMA_MODEL = "ollama_chat/gemma4:12b"  # OLLAMA_API_BASE and the probe are Ollama-only


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Drop every endpoint/key source and point the global ``.env`` layer at a
    missing directory so the dev machine's real config cannot leak in."""
    import openkb.config as config_mod

    monkeypatch.setattr(config_mod, "GLOBAL_CONFIG_DIR", tmp_path / "no-global")
    # The #238 probe gate reads every *_API_KEY and the named cloud
    # credentials (#389), so drop leaked ones too.
    keys = [k for k in os.environ if k.endswith("_API_KEY")]
    keys += sorted(CLOUD_CREDENTIAL_VARS)
    for key in ("LLM_API_KEY", "OPENAI_API_BASE", "OLLAMA_API_BASE", *keys):
        monkeypatch.delenv(key, raising=False)


def _make_kb(tmp_path, env_body: str = "", model: str = ""):
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    if model:
        (kb / ".openkb" / "config.yaml").write_text(f"model: {model}\n", encoding="utf-8")
    if env_body:
        (kb / ".env").write_text(env_body, encoding="utf-8")
    return kb


def _write_global_env(tmp_path, env_body: str):
    gdir = tmp_path / "global"
    gdir.mkdir()
    (gdir / ".env").write_text(env_body, encoding="utf-8")
    return gdir


class TestResolveLlmEndpoint:
    """The pure resolver: layered precedence and probe policy (#222)."""

    def test_kb_env_wins_over_process_env(self, monkeypatch, tmp_path):
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OPENAI_API_BASE", "http://process-layer:2")
        kb = _make_kb(tmp_path, "OPENAI_API_BASE=http://kb-layer:1\n")
        assert resolve_llm_endpoint(kb) == "http://kb-layer:1"

    def test_process_env_wins_over_global_env(self, monkeypatch, tmp_path):
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        import openkb.config as config_mod

        monkeypatch.setattr(
            config_mod,
            "GLOBAL_CONFIG_DIR",
            _write_global_env(tmp_path, "OPENAI_API_BASE=http://global-layer:3\n"),
        )
        monkeypatch.setenv("OPENAI_API_BASE", "http://process-layer:2")
        kb = _make_kb(tmp_path)
        assert resolve_llm_endpoint(kb) == "http://process-layer:2"

    def test_global_env_is_the_last_layer(self, monkeypatch, tmp_path):
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        import openkb.config as config_mod

        monkeypatch.setattr(
            config_mod,
            "GLOBAL_CONFIG_DIR",
            _write_global_env(tmp_path, "OPENAI_API_BASE=http://global-layer:3\n"),
        )
        kb = _make_kb(tmp_path)
        assert resolve_llm_endpoint(kb) == "http://global-layer:3"

    def test_empty_value_falls_through_to_next_layer(self, monkeypatch, tmp_path):
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OPENAI_API_BASE", "http://process-layer:2")
        kb = _make_kb(tmp_path, "OPENAI_API_BASE=\n")
        assert resolve_llm_endpoint(kb) == "http://process-layer:2"

    def test_process_first_order_is_shell_then_kb_then_global(self, monkeypatch, tmp_path):
        """The CLI order (#389): the documented user contract."""
        from openkb.llm_endpoint import PROCESS_FIRST, resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        import openkb.config as config_mod

        monkeypatch.setattr(
            config_mod,
            "GLOBAL_CONFIG_DIR",
            _write_global_env(tmp_path, "OPENAI_API_BASE=http://global-layer:3\n"),
        )
        kb = _make_kb(tmp_path, "OPENAI_API_BASE=http://kb-layer:1\n")
        assert resolve_llm_endpoint(kb, precedence=PROCESS_FIRST) == "http://kb-layer:1"
        monkeypatch.setenv("OPENAI_API_BASE", "http://process-layer:2")
        assert resolve_llm_endpoint(kb, precedence=PROCESS_FIRST) == "http://process-layer:2"
        (kb / ".env").write_text("", encoding="utf-8")
        monkeypatch.delenv("OPENAI_API_BASE")
        assert resolve_llm_endpoint(kb, precedence=PROCESS_FIRST) == "http://global-layer:3"

    def test_ollama_model_prefers_its_own_variable(self, monkeypatch, tmp_path):
        """OLLAMA_API_BASE is what LiteLLM's Ollama code reads from the
        environment; ranking it below OPENAI_API_BASE split one process
        across two servers (#389)."""
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OPENAI_API_BASE", "http://openai-var:1")
        monkeypatch.setenv("OLLAMA_API_BASE", "http://ollama-var:2")
        kb = _make_kb(tmp_path, model=OLLAMA_MODEL)
        assert resolve_llm_endpoint(kb) == "http://ollama-var:2"

    def test_openai_api_base_preferred_over_ollama_api_base(self, monkeypatch, tmp_path):
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OPENAI_API_BASE", "http://openai-var:1")
        monkeypatch.setenv("OLLAMA_API_BASE", "http://ollama-var:2")
        assert resolve_llm_endpoint(_make_kb(tmp_path)) == "http://openai-var:1"

    def test_ollama_api_base_is_fallback_source(self, monkeypatch, tmp_path):
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OLLAMA_API_BASE", "http://ollama-var:2")

        def explode():
            raise AssertionError("probe must not run when a base is set")

        monkeypatch.setattr("openkb.local_server.detect_local_api_base", explode)
        assert resolve_llm_endpoint(_make_kb(tmp_path, model=OLLAMA_MODEL)) == "http://ollama-var:2"

    def test_probe_result_used_when_nothing_configured(self, monkeypatch, tmp_path):
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setattr(
            "openkb.local_server.detect_local_api_base",
            lambda **_: "http://127.0.0.1:11434",
        )
        assert (
            resolve_llm_endpoint(_make_kb(tmp_path, model=OLLAMA_MODEL)) == "http://127.0.0.1:11434"
        )

    def test_no_probe_when_key_configured(self, monkeypatch, tmp_path):
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("LLM_API_KEY", "sk-test")

        def explode():
            raise AssertionError("probe must not run when a key is set")

        monkeypatch.setattr("openkb.local_server.detect_local_api_base", explode)
        assert resolve_llm_endpoint(_make_kb(tmp_path)) is None

    def test_resolver_is_pure(self, monkeypatch, tmp_path):
        """The resolver decides, callers apply: it must not create
        OLLAMA_API_BASE or touch litellm.api_base (the old adapter
        import-time side effect)."""
        import litellm

        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OPENAI_API_BASE", "http://process-layer:2")
        monkeypatch.setattr(litellm, "api_base", None)
        assert resolve_llm_endpoint(_make_kb(tmp_path)) == "http://process-layer:2"
        assert "OLLAMA_API_BASE" not in os.environ
        assert getattr(litellm, "api_base", None) is None


class TestOllamaBaseStaysOllamaOnly:
    def test_ollama_api_base_never_reroutes_other_providers(self, monkeypatch, tmp_path):
        """#243: OLLAMA_API_BASE must not become a cloud model's endpoint."""
        from openkb.llm_endpoint import resolve_llm_endpoint

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OLLAMA_API_BASE", "http://ollama-var:2")
        monkeypatch.setenv("LLM_API_KEY", "sk-test")
        kb = _make_kb(tmp_path, model="anthropic/claude-sonnet-4-5")
        assert resolve_llm_endpoint(kb) is None


class TestBundleUsesResolver:
    """REST: the credential bundle carries the resolver's decision."""

    def test_bundle_base_url_honors_ollama_api_base(self, monkeypatch, tmp_path):
        """An endpoint set only as OLLAMA_API_BASE is the configured base —
        it must reach the bundle verbatim and suppress the local probe."""
        from openkb.config import resolve_credential_bundle

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setenv("OLLAMA_API_BASE", "http://ollama-var:2")

        def explode():
            raise AssertionError("probe must not run when a base is set")

        monkeypatch.setattr("openkb.local_server.detect_local_api_base", explode)
        bundle = resolve_credential_bundle(_make_kb(tmp_path, model=OLLAMA_MODEL))
        assert bundle.base_url == "http://ollama-var:2"


class TestCliAppliesEndpoint:
    """CLI: ``_setup_llm_key`` applies the resolver's decision process-wide."""

    def test_setup_llm_key_applies_resolved_endpoint(self, monkeypatch, tmp_path):
        """The resolved endpoint lands in OLLAMA_API_BASE (for the
        ``ollama_chat`` LiteLLM provider) and never in the process-global
        ``litellm.api_base`` (#243).

        Regression for the old import-time propagation in
        ``agent.ollama_adapter``: that only fired when the adapter happened to
        be imported AFTER the env was set. ``openkb.cli`` (and with it the
        adapter) is imported at collection time, long before this test's
        ``.env`` exists — the apply step must not depend on import order.
        """
        import litellm

        from openkb.cli import _setup_llm_key

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setattr(litellm, "api_base", None)
        kb = _make_kb(tmp_path, "OPENAI_API_BASE=http://kb-layer:1\n")
        _setup_llm_key(kb)
        assert os.environ["OLLAMA_API_BASE"] == "http://kb-layer:1"
        assert litellm.api_base is None  # never written: it reroutes all providers (#243)

    def test_setup_llm_key_keeps_existing_ollama_api_base(self, monkeypatch, tmp_path):
        """An explicit OLLAMA_API_BASE is never overwritten (intent carried
        over from the old adapter-propagation contract)."""
        import litellm

        from openkb.cli import _setup_llm_key

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setattr(litellm, "api_base", None)
        monkeypatch.setenv("OLLAMA_API_BASE", "http://existing:1")
        kb = _make_kb(tmp_path, "OPENAI_API_BASE=http://other:2\n")
        _setup_llm_key(kb)
        assert os.environ["OLLAMA_API_BASE"] == "http://existing:1"


class TestLlmCallUsesResolver:
    """Bare LLM calls (no bundle): the api_base kwarg carries the resolver's
    decision instead of inline env reads."""

    def test_llm_call_endpoint_from_global_env_layer(self, monkeypatch, tmp_path):
        from openkb.agent.compiler import _llm_call

        _isolate(monkeypatch, tmp_path)
        import openkb.config as config_mod

        monkeypatch.setattr(
            config_mod,
            "GLOBAL_CONFIG_DIR",
            _write_global_env(tmp_path, "OPENAI_API_BASE=http://global-layer:3\n"),
        )
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            out = _llm_call("ollama_chat/gemma4:12b", MESSAGES, "summary")
        assert out == "ok"
        assert mock_litellm.completion.call_args.kwargs["api_base"] == "http://global-layer:3"

    @pytest.mark.asyncio
    async def test_llm_call_async_endpoint_from_global_env_layer(self, monkeypatch, tmp_path):
        from openkb.agent.compiler import _llm_call_async

        _isolate(monkeypatch, tmp_path)
        import openkb.config as config_mod

        monkeypatch.setattr(
            config_mod,
            "GLOBAL_CONFIG_DIR",
            _write_global_env(tmp_path, "OPENAI_API_BASE=http://global-layer:3\n"),
        )
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.acompletion = AsyncMock(return_value=[_fake_response()])
            out = await _llm_call_async("ollama_chat/gemma4:12b", MESSAGES, "summary")
        assert out == "ok"
        assert mock_litellm.acompletion.call_args.kwargs["api_base"] == "http://global-layer:3"

    def test_llm_call_uses_probe_when_nothing_configured(self, monkeypatch, tmp_path):
        from openkb.agent.compiler import _llm_call

        _isolate(monkeypatch, tmp_path)
        monkeypatch.setattr(
            "openkb.local_server.detect_local_api_base",
            lambda **_: "http://127.0.0.1:11434",
        )
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            _llm_call("ollama_chat/gemma4:12b", MESSAGES, "summary")
        assert mock_litellm.completion.call_args.kwargs["api_base"] == "http://127.0.0.1:11434"


def _kb_with_config(tmp_path, text: str):
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text(text, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("model", ["openai/x", "ollama/x", "anthropic/x"])
def test_config_gateway_api_base_wins_over_every_env_var(tmp_path, monkeypatch, model):
    """#423: the KB names one upstream; the prefix rule does not reroute."""
    kb = _kb_with_config(
        tmp_path, f"model: {model}\ngateway_api_base: http://gateway.example.com/v1\n"
    )
    monkeypatch.setenv("OPENAI_API_BASE", "http://env.example.com/v1")
    monkeypatch.setenv("OLLAMA_API_BASE", "http://ollama.example.com")
    for precedence in ("kb", "process"):
        assert resolve_llm_endpoint(kb, precedence=precedence) == "http://gateway.example.com/v1"


@pytest.mark.parametrize("value", ["", "   "])
def test_an_unusable_config_gateway_api_base_is_ignored(tmp_path, monkeypatch, value):
    kb = _kb_with_config(tmp_path, f"model: openai/x\ngateway_api_base: {value}\n")
    monkeypatch.setenv("OPENAI_API_BASE", "http://env.example.com/v1")
    assert resolve_llm_endpoint(kb) == "http://env.example.com/v1"


def test_a_routing_name_is_not_an_ollama_backend():
    assert not is_ollama_backend("openai/ollama/llama3")
    assert not is_ollama_backend("litellm/openai/ollama/llama3")
    assert is_ollama_backend("litellm/ollama_chat/llama3")


@pytest.mark.parametrize(
    "value",
    [
        "foo",
        "gateway.example.com/v1",
        "ftp://x/v1",
        "42",
        "[a]",
        # urllib raises ValueError on these instead of returning no hostname.
        "http://[::1/v1",
        "http://h:abc/v1",
        "http://h:99999/v1",
    ],
)
def test_a_config_gateway_api_base_that_is_not_an_http_url_is_an_error(tmp_path, value):
    """Falling back would send the gateway key to the default provider."""
    kb = _kb_with_config(tmp_path, f"model: openai/x\ngateway_api_base: {value}\n")
    with pytest.raises(GatewayConfigError, match="http"):
        resolve_llm_endpoint(kb)


@pytest.mark.parametrize(
    "value",
    [
        "https://user:s3cret-pass@g.example.com/v1",
        "https://s3cret-pass@g.example.com/v1",
        "https://user:s3cret/pass@g.example.com/v1",
        " HTTP://user:s3cret-pass@g.example.com/v1 ",
    ],
)
def test_a_login_in_the_config_gateway_api_base_is_refused_and_not_shown(tmp_path, caplog, value):
    kb = _kb_with_config(tmp_path, f'model: openai/x\ngateway_api_base: "{value}"\n')
    with pytest.raises(GatewayConfigError, match="LLM_API_KEY") as error:
        resolve_llm_endpoint(kb)
    assert "s3cret" not in error.value.message + caplog.text


def test_the_upstream_is_logged_once_and_only_its_host(tmp_path, monkeypatch, caplog):
    kb = _kb_with_config(
        tmp_path, "model: openai/x\ngateway_api_base: http://once.example.com/v1?token=s3cret\n"
    )
    monkeypatch.setenv("OPENAI_API_BASE", "http://saved.example.com/v1")
    with caplog.at_level(logging.WARNING, logger="openkb"):
        resolve_llm_endpoint(kb)
        resolve_llm_endpoint(kb)
    text = caplog.text
    assert text.count("once.example.com") == 1
    assert "OPENAI_API_BASE is ignored" in text
    assert "s3cret" not in text and "saved.example.com" not in text
