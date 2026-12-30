"""Tests for openkb.agent.query (Task 11)."""

from __future__ import annotations

import io
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from openkb import config
from openkb.agent.query import _resolve_tool_call_id, build_query_agent, run_query
from openkb.schema import SCHEMA_MD


class TestBuildQueryAgent:
    def test_agent_has_its_name_model_and_tools(self, tmp_path):
        agent = build_query_agent(str(tmp_path), "my-model")
        assert agent.name == "wiki-query"
        assert agent.model == "litellm/my-model"
        # A list, not a set: a tool registered twice must be seen.
        assert sorted(t.name for t in agent.tools) == [
            "get_image",
            "get_page_content",
            "list_directory",
            "read_file",
            "read_files",
            "search",
        ]

    def test_instructions_have_the_schema_and_the_page_tool(self, tmp_path):
        agent = build_query_agent(str(tmp_path), "gpt-4o-mini")
        assert SCHEMA_MD in agent.instructions
        assert "get_page_content" in agent.instructions
        assert "pageindex_retrieve" not in agent.instructions


@pytest.mark.asyncio
async def test_run_query_sends_the_question_and_returns_the_answer(tmp_path):
    (tmp_path / "wiki").mkdir()
    (tmp_path / ".openkb").mkdir()

    with patch("openkb.agent.query.Runner.run", new_callable=AsyncMock) as mock_run:
        mock_run.return_value = MagicMock(final_output="The answer is 42.")
        answer = await run_query("How does attention work?", tmp_path, "gpt-4o-mini")

    assert "How does attention work?" in mock_run.await_args.args[1]
    assert answer == "The answer is 42."


def test_query_strategy_mentions_entities():
    """Task 10: query agent must direct who/what questions to entities/."""
    from openkb.agent import query as query_mod

    text = query_mod._QUERY_INSTRUCTIONS_TEMPLATE
    assert "entities/" in text


@pytest.mark.parametrize(
    ("raw_item", "expected"),
    [
        pytest.param(SimpleNamespace(call_id="c1", id="i1"), "c1", id="object"),
        # The LiteLLM path has only ``id``: an object on the call side, a dict on the
        # output side. Both must give the same key, or the artifact card never fires.
        pytest.param(SimpleNamespace(id="i1"), "i1", id="object-with-only-id"),
        pytest.param({"call_id": "c1", "id": "i1"}, "c1", id="dict"),
        pytest.param({"id": "i1"}, "i1", id="dict-with-only-id"),
        pytest.param({}, None, id="no-identifier"),
    ],
)
def test_resolve_tool_call_id(raw_item, expected):
    assert _resolve_tool_call_id(raw_item) == expected


class TestFmtFallback:
    """Regression tests for issue #34.

    `_fmt` must not invoke prompt_toolkit's `print_formatted_text` when the
    output stream cannot drive a console (non-TTY stdout, or `NO_COLOR=1`).
    On Windows, `print_formatted_text` constructs a `Win32Output` that
    requires a real console handle and crashes with `NoConsoleScreenBufferError`
    when stdout is a pipe, file, or captured subprocess stream.
    """

    @staticmethod
    def _boom(*_args, **_kwargs):
        raise AssertionError("print_formatted_text must not run when output is not a TTY")

    @pytest.mark.parametrize(
        ("is_tty", "no_color"),
        [pytest.param(False, "", id="not-a-tty"), pytest.param(True, "1", id="no-color")],
    )
    def test_fmt_writes_plain_text(self, monkeypatch, is_tty, no_color):
        from openkb.agent import chat

        monkeypatch.setattr(chat, "print_formatted_text", self._boom)
        out = io.StringIO()
        out.isatty = lambda: is_tty  # type: ignore[method-assign]
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setenv("NO_COLOR", no_color)

        style = chat._build_style(use_color=False)
        chat._fmt(style, ("class:tool", "hello"), ("class:tool", " world\n"))

        assert out.getvalue() == "hello world\n"

    def test_fmt_uses_prompt_toolkit_on_real_tty(self, monkeypatch):
        from openkb.agent import chat

        called = {"count": 0}

        def fake_print(*_args, **_kwargs):
            called["count"] += 1

        monkeypatch.setattr(chat, "print_formatted_text", fake_print)

        fake_tty = io.StringIO()
        fake_tty.isatty = lambda: True  # type: ignore[method-assign]
        monkeypatch.setattr(sys, "stdout", fake_tty)
        monkeypatch.delenv("NO_COLOR", raising=False)

        style = chat._build_style(use_color=True)
        chat._fmt(style, ("class:header", "hi\n"))

        assert called["count"] == 1
        assert fake_tty.getvalue() == ""


class TestQueryAgentModelSettings:
    """The settings of the running process reach the agents-SDK model settings.

    ``parallel_tool_calls`` defaults to False (one call at a time). A config value of
    null becomes None, which the SDK leaves out of the request: Claude models on Amazon
    Bedrock reject a request that has the parameter at all (issue #175).

    ModelSettings has no ``timeout`` field, so it goes through ``extra_args``.
    """

    @pytest.mark.parametrize(
        ("setter", "values", "field", "expected"),
        [
            pytest.param(
                config.set_extra_headers,
                ({"Editor-Version": "vscode/1.95.0"},),
                "extra_headers",
                {"Editor-Version": "vscode/1.95.0"},
                id="headers",
            ),
            pytest.param(config.set_extra_headers, ({},), "extra_headers", None, id="no-headers"),
            pytest.param(
                config.set_timeout, (1200.0,), "extra_args", {"timeout": 1200.0}, id="timeout"
            ),
            pytest.param(config.set_timeout, (None,), "extra_args", None, id="no-timeout"),
            pytest.param(
                config.set_parallel_tool_calls,
                (None, False),
                "parallel_tool_calls",
                False,
                id="parallel-calls-not-configured",
            ),
            pytest.param(
                config.set_parallel_tool_calls,
                (None, True),
                "parallel_tool_calls",
                None,
                id="parallel-calls-null-is-left-out",
            ),
            pytest.param(
                config.set_parallel_tool_calls,
                (True, True),
                "parallel_tool_calls",
                True,
                id="parallel-calls-allowed",
            ),
        ],
    )
    def test_process_setting_reaches_the_agent(self, tmp_path, setter, values, field, expected):
        setter(*values)
        agent = build_query_agent(str(tmp_path), "gpt-4o-mini")
        assert getattr(agent.model_settings, field) == expected

    def test_bundle_does_not_read_process_global_settings(self, tmp_path):
        """REST requests use the bundle instead of another KB's global settings."""
        config.set_parallel_tool_calls(True, True)
        bundle = config.LlmCredentialBundle(
            parallel_tool_calls=False, parallel_tool_calls_explicit=True
        )
        agent = build_query_agent(str(tmp_path), "gpt-4o-mini", bundle=bundle)
        assert agent.model_settings.parallel_tool_calls is False


class TestBuildRunConfigFromBundle:
    """The per-KB RunConfig must pass the model string to litellm verbatim.

    Regression: build_run_config_from_bundle prefixed the model with
    litellm/ (an Agent-layer convention to select the LiteLLM backend),
    producing litellm/openai/deepseek-v4-flash -- which litellm.acompletion
    rejects with BadRequestError("LLM Provider NOT provided"). LitellmModel
    feeds its model straight to litellm.acompletion, so it must be the
    raw litellm provider/model string, with no prefix.
    """

    def test_none_bundle_returns_none(self):
        """CLI path (bundle=None) returns None so the SDK uses the agent model."""
        from openkb.agent.query import build_run_config_from_bundle

        assert build_run_config_from_bundle("openai/gpt-4o", None) is None

    def test_bundle_model_has_no_litellm_prefix(self):
        from openkb.agent.query import build_run_config_from_bundle
        from openkb.config import LlmCredentialBundle

        bundle = LlmCredentialBundle(api_key="k", base_url=None)
        run_config = build_run_config_from_bundle("openai/deepseek-v4-flash", bundle)
        assert run_config is not None
        # The model reaches litellm.acompletion as-is; the agent-layer prefix
        # must not leak in.
        assert run_config.model.model == "openai/deepseek-v4-flash"
        assert not run_config.model.model.startswith("litellm/")


def test_chat_session_agent_has_write_file(tmp_path):
    from openkb.agent.chat import build_chat_session_agent
    from openkb.agent.chat_session import ChatSession

    kb_dir = tmp_path / "kb"
    (kb_dir / "wiki").mkdir(parents=True)
    (kb_dir / ".openkb").mkdir(parents=True)
    (kb_dir / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")

    session = ChatSession.new(kb_dir, model="openai/gpt-4o", language="en")
    agent = build_chat_session_agent(kb_dir, session)

    tool_names = {getattr(t, "name", "") for t in agent.tools}
    assert "write_file" in tool_names
    assert "read_file" in tool_names  # still a superset of the query agent
