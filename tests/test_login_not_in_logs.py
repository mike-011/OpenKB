"""A login in a link of the question does not reach a log line (#888)."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from agents import Agent, Runner
from agents.exceptions import ModelBehaviorError

from openkb.add_failure import error_text
from openkb.agent import ollama_adapter
from openkb.agent.skill_runner import SkillRunResult
from openkb.deck import creator
from openkb.skill.generator import Generator

LINK = "https://alice:hunter2@example.com/a.pdf"


@pytest.fixture
def log(caplog):
    caplog.set_level(logging.DEBUG, logger="openkb")
    return caplog


def _check(log, kept="example.com") -> None:
    assert kept in log.text  # the line itself is there
    assert "alice" not in log.text and "hunter2" not in log.text


# With the "x" the line of 80 characters ends inside the link.
@pytest.mark.parametrize("before", ["", "x" * 17])
def test_tool_call_written_as_text(log, before):
    call = {"name": "search", "arguments": {"query": f"{before} {LINK}"}}
    result = SimpleNamespace(final_output=json.dumps(call))
    ollama_adapter._sanitize_ungrounded_output(result, ["search"])
    assert "could not find" in result.final_output
    _check(log, "https://")


@pytest.fixture
def failing_model(monkeypatch):
    def fail(*args, **kwargs):
        raise ModelBehaviorError(f"Tool search {LINK} not found in agent wiki-query")

    async def run(*args, **kwargs):
        fail()

    async def events():
        fail()
        yield

    monkeypatch.setattr(Runner, "run", run)
    streamed = SimpleNamespace(stream_events=events, to_input_list=lambda: [])
    monkeypatch.setattr(Runner, "run_streamed", lambda *a, **k: streamed)


def test_name_of_a_tool_that_does_not_exist(log, failing_model):
    with pytest.raises(ModelBehaviorError):
        asyncio.run(ollama_adapter.arun_with_retry(Agent(name="x"), "q", max_retries=1))
    _check(log)


def test_name_of_a_tool_that_does_not_exist_streamed(log, failing_model):
    async def ask():
        result = ollama_adapter.run_streamed_with_retry(Agent(name="x"), "q", max_retries=1)
        async for _ in result.stream_events():
            pass

    with pytest.raises(ModelBehaviorError):
        asyncio.run(ask())
    _check(log)


def test_error_of_the_provider(log):
    """The server log keeps the traceback, also of the first cause (#689)."""
    try:
        try:
            raise ValueError(f"400: refused the text: {LINK}")
        except ValueError as cause:
            raise RuntimeError("the call failed") from cause
    except RuntimeError as exc:
        assert "hunter2" not in error_text("Query", exc)
    assert "Traceback" in log.text and "ValueError: 400" in log.text
    _check(log)


def test_failed_skill_run(log, kb_dir, monkeypatch):
    async def fail(*args, **kwargs):
        raise ValueError(f"refused: {LINK}")

    monkeypatch.setattr("openkb.skill.generator.run_skill_create", fail)
    with pytest.raises(RuntimeError):
        asyncio.run(
            Generator(target_type="skill", name="pump", intent=LINK, kb_dir=kb_dir, model="x").run()
        )
    _check(log)


def test_failed_critic(log, tmp_path, monkeypatch):
    async def fail(*args, **kwargs):
        raise ValueError(f"refused: {LINK}")

    monkeypatch.setattr(creator, "run_skill", fail)
    index = tmp_path / "index.html"
    index.write_text("<html></html>", encoding="utf-8")
    result = SkillRunResult(skill_name="x")
    asyncio.run(creator._critique(index, LINK, tmp_path, "x", result, None))
    _check(log)
