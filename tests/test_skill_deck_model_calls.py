"""Skill and deck runs reach the model the same way as a query does (#761)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import litellm
import pytest
from agents.items import ToolCallItem
from agents.tool_context import ToolContext

from openkb.agent.skill_runner import run_skill
from openkb.config import LlmCredentialBundle
from openkb.skill.creator import build_skill_create_agent, run_skill_create


@pytest.fixture
def kb(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(litellm, "drop_params", False)
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("ollama:\n  timeout: 77\n", encoding="utf-8")
    (tmp_path / "wiki").mkdir()
    skill = tmp_path / "skills" / "plain"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: plain\ndescription: A plain skill.\n---\nDo it.\n", encoding="utf-8"
    )
    return tmp_path


def _agent(kb: Path, model: str, bundle: LlmCredentialBundle | None = None):
    return build_skill_create_agent(
        wiki_root=str(kb / "wiki"),
        skill_root=str(kb / "output" / "skills" / "s"),
        skill_name="s",
        intent="i",
        model=model,
        bundle=bundle,
    )


@pytest.mark.parametrize(
    ("model", "used"),
    [
        ("ollama/x", "litellm/ollama_chat/x"),
        ("ollama_chat/x", "litellm/ollama_chat/x"),
        ("openai/x", "litellm/openai/x"),
    ],
)
def test_skill_agent_rewrites_the_ollama_name(kb: Path, model: str, used: str):
    assert _agent(kb, model).model == used


@pytest.mark.asyncio
async def test_nested_query_uses_the_credentials_of_the_request(kb: Path):
    bundle = LlmCredentialBundle(api_key="kb-key", base_url="https://llm.example/v1")
    tool = next(t for t in _agent(kb, "openai/x", bundle).tools if t.name == "query_wiki")
    text = json.dumps({"question": "q"})
    context = ToolContext(None, tool_name="query_wiki", tool_call_id="1", tool_arguments=text)

    with patch("openkb.agent.query.run_query", new=AsyncMock(return_value="a")) as query:
        assert await tool.on_invoke_tool(context, text) == "a"

    assert query.await_args.kwargs["bundle"] is bundle
    assert query.await_args.kwargs["run_config"].model.api_key == "kb-key"
    assert query.await_args.kwargs["run_config"].model.base_url == "https://llm.example/v1"


async def _run(kind: str, kb: Path, model: str) -> list:
    """Run a skill or the skill agent, return the agents the SDK got."""
    agents = []

    async def run(agent, seed, **kwargs):
        agents.append(agent)
        (kb / "output" / "skills" / "s").mkdir(parents=True, exist_ok=True)
        (kb / "output" / "skills" / "s" / "SKILL.md").write_text("x", encoding="utf-8")
        return SimpleNamespace(new_items=[ToolCallItem(agent=agent, raw_item={})], final_output="")

    with patch("agents.Runner.run", new=run):
        if kind == "skill new":
            await run_skill_create(kb_dir=kb, skill_name="s", intent="i", model=model)
        else:
            await run_skill(skill_name="plain", intent="i", kb_dir=kb, model=model)
    return agents


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["skill new", "deck new"])
async def test_ollama_run_gets_the_ollama_settings(kb: Path, kind: str):
    """Without them LiteLLM refuses ``parallel_tool_calls`` and the run ends at once."""
    (agent,) = await _run(kind, kb, "ollama_chat/x")

    assert litellm.drop_params is True
    assert agent.model_settings.extra_args["timeout"] == 77


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["skill new", "deck new"])
async def test_other_providers_run_as_before(kb: Path, kind: str):
    (agent,) = await _run(kind, kb, "openai/x")

    assert litellm.drop_params is False
    assert "timeout" not in (agent.model_settings.extra_args or {})
