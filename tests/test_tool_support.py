"""Tests for openkb.agent.tool_support (#1051, #1084)."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import openkb.agent.tool_support as ts


class TestRefuseWithoutTools(unittest.TestCase):
    def test_replicate_is_refused_by_provider(self):
        """Replicate is never allowed tools."""
        mock_settings = MagicMock()
        mock_settings.extra_args = {}
        with self.assertRaises(ts.ToolsNotSupported):
            ts.refuse_without_tools(
                "replicate/foo",
                mock_settings,
            )

    def test_custom_is_refused_by_provider(self):
        """Custom is never allowed tools."""
        mock_settings = MagicMock()
        mock_settings.extra_args = {}
        with self.assertRaises(ts.ToolsNotSupported):
            ts.refuse_without_tools(
                "custom/foo",
                mock_settings,
            )

    def test_ollama_is_not_refused(self):
        """Ollama has tools in the prompt, not as tools."""
        mock_settings = MagicMock()
        mock_settings.extra_args = {}
        # Should not raise
        ts.refuse_without_tools(
            "ollama/foo",
            mock_settings,
        )

    def test_unknown_model_does_not_raise(self):
        """An unknown model fails in the request itself."""
        mock_settings = MagicMock()
        mock_settings.extra_args = {}
        # Should not raise — unknown models are handled upstream
        ts.refuse_without_tools(
            "unknown-model-that-does-not-exist-xyz",
            mock_settings,
        )

    @patch.object(ts.litellm, "get_llm_provider", return_value=("gpt", "replicate", "", ""))
    def test_api_base_from_settings_is_used(self, mock_get):
        """When settings provide api_base, it is passed to get_llm_provider."""
        mock_settings = MagicMock()
        mock_settings.extra_args = {"api_base": "https://example.com"}
        with self.assertRaises(ts.ToolsNotSupported):
            ts.refuse_without_tools(
                "gpt",
                mock_settings,
            )
        mock_get.assert_called_once_with(
            model="gpt",
            custom_llm_provider=None,
            api_base="https://example.com",
        )

    @patch.object(ts.litellm, "get_llm_provider", return_value=("gpt", "replicate", "", ""))
    def test_api_base_from_model_object_is_used_when_settings_have_none(self, mock_get):
        """When settings have no api_base, the model's own base_url is used.

        This is the fix from #1084: refuse_without_tools now accepts a third
        argument (api_base) that comes from the model object itself.
        """
        mock_settings = MagicMock()
        mock_settings.extra_args = {}
        with self.assertRaises(ts.ToolsNotSupported):
            ts.refuse_without_tools(
                "gpt",
                mock_settings,
                "https://replicate.example.com",
            )
        mock_get.assert_called_once_with(
            model="gpt",
            custom_llm_provider=None,
            api_base="https://replicate.example.com",
        )

    @patch.object(ts.litellm, "get_llm_provider", return_value=("gpt", "openai", "", ""))
    def test_model_api_base_takes_precedence_over_settings_api_base(self, mock_get):
        """When both are present, settings api_base is preferred.

        The model's base_url is only used as a fallback.
        """
        mock_settings = MagicMock()
        mock_settings.extra_args = {
            "api_base": "https://ollama.example.com",
        }
        # Should not raise — openai is fine, but this tests the precedence
        ts.refuse_without_tools(
            "gpt",
            mock_settings,
            "https://replicate.example.com",
        )
        mock_get.assert_called_once_with(
            model="gpt",
            custom_llm_provider=None,
            api_base="https://ollama.example.com",
        )

    @patch.object(ts.litellm, "get_llm_provider", return_value=("gpt", "replicate", "", ""))
    def test_custom_llm_provider_is_passed(self, mock_get):
        """custom_llm_provider from settings is used for resolution."""
        mock_settings = MagicMock()
        mock_settings.extra_args = {
            "custom_llm_provider": "replicate",
        }
        with self.assertRaises(ts.ToolsNotSupported):
            ts.refuse_without_tools(
                "gpt",
                mock_settings,
            )
        mock_get.assert_called_once_with(
            model="gpt",
            custom_llm_provider="replicate",
            api_base=None,
        )

    @patch.object(
        ts.litellm,
        "get_llm_provider",
        return_value=("gpt", "openai", "", ""),
    )
    @patch.object(
        ts.litellm,
        "drops_unsupported_params",
        return_value=False,
    )
    def test_no_refusal_when_params_dropped_false(self, mock_drop, mock_get):
        """When drop_params is False, tools are sent and no refusal."""
        mock_settings = MagicMock()
        mock_settings.extra_args = {}
        # Should not raise — drop_params is False
        ts.refuse_without_tools(
            "gpt",
            mock_settings,
        )
        mock_get.assert_called_once()
