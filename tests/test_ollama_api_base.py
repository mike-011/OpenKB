"""Tests for Ollama api_base propagation (commit 9f1e1013, re-scoped by #243).

The ``ollama_chat`` LiteLLM provider does not read ``OPENAI_API_BASE``, so
``compiler._llm_call`` / ``_llm_call_async`` pass ``api_base`` explicitly
from the environment when no credential bundle is set — but only for Ollama
models (``is_ollama_backend``): every other provider must keep its own
endpoint resolution even when ``OPENAI_API_BASE`` / ``OLLAMA_API_BASE`` are
exported.  Importing ``openkb.agent.ollama_adapter`` still propagates
``OPENAI_API_BASE`` to ``OLLAMA_API_BASE`` as a module-level side effect, but
must never set the process-global ``litellm.api_base``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _fake_response(text: str = "ok") -> MagicMock:
    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock()]
    mock_resp.choices[0].message.content = text
    mock_resp.usage = MagicMock(prompt_tokens=100, completion_tokens=50)
    mock_resp.usage.prompt_tokens_details = None
    return mock_resp


MESSAGES = [{"role": "user", "content": "hi"}]


class TestLlmCallApiBase:
    def test_api_base_from_openai_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call

        monkeypatch.setenv("OPENAI_API_BASE", "http://ollama-env:11434")
        monkeypatch.delenv("OLLAMA_API_BASE", raising=False)
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            out = _llm_call("ollama_chat/gemma4:12b", MESSAGES, "summary")

        assert out == "ok"
        kwargs = mock_litellm.completion.call_args.kwargs
        assert kwargs["api_base"] == "http://ollama-env:11434"

    def test_api_base_falls_back_to_ollama_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call

        monkeypatch.delenv("OPENAI_API_BASE", raising=False)
        monkeypatch.setenv("OLLAMA_API_BASE", "http://ollama-only:11434")
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            _llm_call("ollama_chat/gemma4:12b", MESSAGES, "summary")

        kwargs = mock_litellm.completion.call_args.kwargs
        assert kwargs["api_base"] == "http://ollama-only:11434"

    def test_no_env_no_api_base(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call

        monkeypatch.delenv("OPENAI_API_BASE", raising=False)
        monkeypatch.delenv("OLLAMA_API_BASE", raising=False)
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            _llm_call("ollama_chat/gemma4:12b", MESSAGES, "summary")

        assert "api_base" not in mock_litellm.completion.call_args.kwargs

    def test_explicit_api_base_not_overridden(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call

        monkeypatch.setenv("OPENAI_API_BASE", "http://env:1")
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            _llm_call("ollama_chat/gemma4:12b", MESSAGES, "summary", api_base="http://explicit:2")

        kwargs = mock_litellm.completion.call_args.kwargs
        assert kwargs["api_base"] == "http://explicit:2"

    def test_bundle_wins_over_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call

        monkeypatch.setenv("OPENAI_API_BASE", "http://env:1")
        bundle = MagicMock()
        bundle.api_key = "kb-key"
        bundle.base_url = "http://kb-llm:9000"
        bundle.extra_headers = {}
        bundle.timeout = None
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            _llm_call("ollama_chat/gemma4:12b", MESSAGES, "summary", bundle=bundle)

        kwargs = mock_litellm.completion.call_args.kwargs
        assert kwargs["base_url"] == "http://kb-llm:9000"
        assert kwargs["api_key"] == "kb-key"
        assert "api_base" not in kwargs

    @pytest.mark.asyncio
    async def test_async_api_base_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call_async

        monkeypatch.setenv("OPENAI_API_BASE", "http://ollama-env:11434")
        monkeypatch.delenv("OLLAMA_API_BASE", raising=False)
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.acompletion = AsyncMock(return_value=[_fake_response()])
            out = await _llm_call_async("ollama_chat/gemma4:12b", MESSAGES, "summary")

        assert out == "ok"
        kwargs = mock_litellm.acompletion.call_args.kwargs
        assert kwargs["api_base"] == "http://ollama-env:11434"

    @pytest.mark.asyncio
    async def test_async_bundle_wins_over_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call_async

        monkeypatch.setenv("OPENAI_API_BASE", "http://env:1")
        bundle = MagicMock()
        bundle.api_key = "kb-key"
        bundle.base_url = "http://kb-llm:9000"
        bundle.extra_headers = {}
        bundle.timeout = None
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.acompletion = AsyncMock(return_value=[_fake_response()])
            await _llm_call_async("ollama_chat/gemma4:12b", MESSAGES, "summary", bundle=bundle)

        kwargs = mock_litellm.acompletion.call_args.kwargs
        assert kwargs["base_url"] == "http://kb-llm:9000"
        assert "api_base" not in kwargs


class TestNonOllamaModelsKeepOwnRouting:
    """The env api_base fallback is an Ollama-only workaround (#243).

    With ``OPENAI_API_BASE`` / ``OLLAMA_API_BASE`` exported, non-Ollama
    models must NOT have ``api_base`` forced onto their requests — that
    misroutes compile traffic to the wrong host.  The providers resolve
    their own endpoints from their own env vars."""

    def test_anthropic_model_gets_no_env_api_base(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call

        monkeypatch.setenv("OPENAI_API_BASE", "http://ollama-env:11434")
        monkeypatch.delenv("OLLAMA_API_BASE", raising=False)
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            _llm_call("anthropic/claude-sonnet-4-5", MESSAGES, "summary")

        assert "api_base" not in mock_litellm.completion.call_args.kwargs

    def test_openai_model_not_rerouted_by_ollama_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call

        monkeypatch.delenv("OPENAI_API_BASE", raising=False)
        monkeypatch.setenv("OLLAMA_API_BASE", "http://ollama-only:11434")
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            _llm_call("openai/gpt-4o", MESSAGES, "summary")

        assert "api_base" not in mock_litellm.completion.call_args.kwargs

    def test_gemini_model_gets_no_env_api_base(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from openkb.agent.compiler import _llm_call

        monkeypatch.setenv("OPENAI_API_BASE", "http://ollama-env:11434")
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.completion = MagicMock(return_value=[_fake_response()])
            _llm_call("gemini/gemini-2.5-pro", MESSAGES, "summary")

        assert "api_base" not in mock_litellm.completion.call_args.kwargs

    @pytest.mark.asyncio
    async def test_async_non_ollama_model_gets_no_env_api_base(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from openkb.agent.compiler import _llm_call_async

        monkeypatch.setenv("OPENAI_API_BASE", "http://ollama-env:11434")
        monkeypatch.delenv("OLLAMA_API_BASE", raising=False)
        with patch("openkb.agent.compiler.litellm") as mock_litellm:
            mock_litellm.acompletion = AsyncMock(return_value=[_fake_response()])
            await _llm_call_async("anthropic/claude-sonnet-4-5", MESSAGES, "summary")

        assert "api_base" not in mock_litellm.acompletion.call_args.kwargs


class TestModuleImportSideEffect:
    """Importing the adapter propagates OPENAI_API_BASE -> OLLAMA_API_BASE
    (the add path relies on this) but must NOT set the process-global
    ``litellm.api_base``, which would reroute every provider's requests
    (#243).  Verified in a clean subprocess so module-level state can't
    leak between tests."""

    @staticmethod
    def _import_probe() -> dict:
        repo_root = Path(__file__).resolve().parents[1]
        code = (
            "import json, litellm, os; "
            "import openkb.agent.ollama_adapter; "
            "print(json.dumps({'ollama': os.environ.get('OLLAMA_API_BASE'), "
            "'litellm': getattr(litellm, 'api_base', None)}))"
        )
        env = dict(os.environ)
        env["OPENAI_API_BASE"] = "http://import-test:11434"
        env.pop("OLLAMA_API_BASE", None)
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=180,
            cwd=repo_root,
            env=env,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_import_propagates_openai_api_base_to_env(self) -> None:
        data = self._import_probe()
        assert data["ollama"] == "http://import-test:11434"

    def test_import_does_not_set_litellm_global(self) -> None:
        data = self._import_probe()
        assert not data["litellm"]
