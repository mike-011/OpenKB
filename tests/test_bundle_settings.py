"""The model settings of one knowledge base reach the agent that answers its questions (#877)."""

from __future__ import annotations

import pytest

from openkb.agent.query import build_query_agent
from openkb.config import LlmCredentialBundle


@pytest.mark.parametrize(
    ("bundle", "expected"),
    [
        pytest.param(
            {"extra_headers": {"X-Team": "a"}}, {"extra_headers": {"X-Team": "a"}}, id="headers"
        ),
        pytest.param({"timeout": 42.0}, {"extra_args": {"timeout": 42.0}}, id="timeout"),
        pytest.param(
            {"parallel_tool_calls": True, "parallel_tool_calls_explicit": True},
            {"parallel_tool_calls": True},
            id="parallel-calls",
        ),
        pytest.param({"parallel_tool_calls": True}, {}, id="parallel-calls-not-set-by-the-user"),
    ],
)
def test_the_question_agent_uses_the_settings_of_its_bundle(tmp_path, bundle, expected):
    agent = build_query_agent(str(tmp_path), "gpt-4o-mini", bundle=LlmCredentialBundle(**bundle))
    settings = agent.model_settings
    usual = {"parallel_tool_calls": False, "extra_headers": None, "extra_args": None}
    assert {name: getattr(settings, name) for name in usual} == usual | expected
