"""Tests for openkb.agent.tool_support (#1084)."""

from __future__ import annotations

import pytest

from openkb.agent.tool_support import (
    ToolsNotSupported,
    refuse_without_tools,
)


def _settings(extra: dict | None = None) -> object:
    """A mock model_settings with an optional extra_args dict."""

    class Settings:
        pass

    s = Settings()
    if extra is not None:
        s.extra_args = extra
    else:
        s.extra_args = {}
    return s


def test_refuse_without_tools_does_not_raise_for_openai():
    """OpenAI is a supported provider; no refusal."""
    refuse_without_tools(
        "openai/gpt-4o",
        _settings(),
    )


def test_model_own_api_base_takes_precedence():
    """When the model's own address is set, it is checked for the provider.

    LiteLLM detects providers like perplexity from the api_base URL. When
    extra_args also sets an api_base, the model's own address wins.
    """
    # extra_args points to mistral; the model's own address points to
    # perplexity. With drop_params on, perplexity would be refused (no tools).
    # The model's own address should determine the provider.
    with pytest.raises(ToolsNotSupported) as exc_info:
        refuse_without_tools(
            "my-model",
            _settings(
                {
                    "api_base": "https://api.mistral.ai/v1",
                    "drop_params": True,
                }
            ),
            api_base="https://api.perplexity.ai",
        )
    assert "perplexity" in str(exc_info.value.public_text)
