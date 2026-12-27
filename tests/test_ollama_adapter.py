"""Tests for the Ollama tool-call resilient adapter."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from agents.items import ToolCallItem

from openkb.agent.ollama_adapter import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_OLLAMA_TIMEOUT,
    _append_correction,
    _append_nudge,
    _build_correction_message,
    _build_nudge_message,
    _ensure_ollama_settings,
    _extract_bad_tool_name,
    _extract_tool_names,
    _has_tool_calls,
    _sanitize_ungrounded_output,
    arun_with_retry,
    is_ollama_backend,
    resolve_ollama_settings,
    rewrite_ollama_model,
)


class TestIsOllamaBackend:
    """Tests for is_ollama_backend()."""

    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            pytest.param("ollama/llama3.2:1b", True, id="ollama"),
            pytest.param("ollama_chat/gemma4:12b", True, id="ollama_chat"),
            pytest.param("litellm/ollama/llama3.2:1b", True, id="agent-layer-ollama"),
            pytest.param("litellm/ollama_chat/gemma4:12b", True, id="agent-layer-ollama_chat"),
            pytest.param("OLLAMA/Llama3.2:1b", True, id="upper-case"),
            pytest.param("openai/gpt-4o", False, id="other-provider"),
            pytest.param(None, False, id="no-model"),
        ],
    )
    def test_backend_is_told_by_the_model_prefix(self, model: Any, expected: bool) -> None:
        assert is_ollama_backend(model) is expected


class TestRewriteOllamaModel:
    """Tests for rewrite_ollama_model()."""

    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            pytest.param("ollama/gemma4:12b", "ollama_chat/gemma4:12b", id="ollama"),
            pytest.param("ollama_chat/gemma4:12b", "ollama_chat/gemma4:12b", id="already-chat"),
            pytest.param("litellm/ollama/gemma4:12b", "ollama_chat/gemma4:12b", id="agent-layer"),
            pytest.param(
                "litellm/ollama_chat/gemma4:12b", "ollama_chat/gemma4:12b", id="agent-layer-chat"
            ),
            pytest.param("openai/gpt-4o", "openai/gpt-4o", id="other-provider"),
            pytest.param("", "", id="empty"),
            pytest.param(None, None, id="no-model"),
        ],
    )
    def test_only_ollama_models_become_ollama_chat(self, model: Any, expected: Any) -> None:
        assert rewrite_ollama_model(model) == expected


class TestExtractToolNames:
    """Tests for _extract_tool_names()."""

    def test_with_function_tools(self) -> None:
        tool1 = MagicMock()
        tool1.name = "read_file"
        tool2 = MagicMock()
        tool2.name = "get_page_content"
        agent = MagicMock()
        agent.tools = [tool1, tool2]
        assert _extract_tool_names(agent) == ["read_file", "get_page_content"]

    def test_no_tools_attr(self) -> None:
        agent = MagicMock(spec=[])  # no tools attribute
        assert _extract_tool_names(agent) == []

    def test_raw_functions(self) -> None:
        def my_tool() -> str:
            """A tool."""

        agent = MagicMock()
        agent.tools = [my_tool]
        assert _extract_tool_names(agent) == ["my_tool"]


class TestExtractBadToolName:
    """Tests for _extract_bad_tool_name()."""

    @pytest.mark.parametrize(
        ("message", "expected"),
        [
            pytest.param(
                "Tool search_strategy not found in agent wiki-query", "search_strategy", id="named"
            ),
            pytest.param("Some other error message", "unknown", id="other-error"),
        ],
    )
    def test_name_is_taken_from_the_error(self, message: str, expected: str) -> None:
        assert _extract_bad_tool_name(Exception(message)) == expected  # type: ignore[arg-type]


class TestBuildCorrectionMessage:
    """Tests for _build_correction_message()."""

    def test_names_the_bad_tool_the_real_tools_and_the_attempt(self) -> None:
        msg = _build_correction_message("get_topics", ["read_file", "get_image"], 2)
        assert "get_topics" in msg
        assert "read_file, get_image" in msg
        assert "2" in msg

    def test_empty_tools(self) -> None:
        msg = _build_correction_message("bad_tool", [], 1)
        assert "(none)" in msg


@pytest.mark.parametrize("append", [_append_correction, _append_nudge])
class TestAppendMessage:
    """Tests for _append_correction() and _append_nudge()."""

    def test_string_input(self, append: Any) -> None:
        assert append("original question", "message") == [
            {"role": "user", "content": "original question"},
            {"role": "user", "content": "message"},
        ]

    def test_list_input_is_extended_in_a_copy(self, append: Any) -> None:
        original = [
            {"role": "user", "content": "question"},
            {"role": "assistant", "content": "answer"},
        ]
        result = append(original, "message")
        assert result == [*original, {"role": "user", "content": "message"}]
        assert len(original) == 2  # not modified in place


class TestEnsureOllamaTimeout:
    """Tests for _ensure_ollama_settings()."""

    @pytest.mark.parametrize(
        ("extra_args", "timeout", "expected"),
        [
            pytest.param({}, 300, {"timeout": 300}, id="set-when-missing"),
            pytest.param({"timeout": 600}, 300, {"timeout": 600}, id="existing-one-wins"),
            pytest.param({}, None, {}, id="no-timeout-given"),
        ],
    )
    def test_timeout_reaches_the_model_settings(
        self, extra_args: dict, timeout: float | None, expected: dict
    ) -> None:
        agent = MagicMock()
        agent.model_settings.extra_args = extra_args
        _ensure_ollama_settings(agent, timeout)
        assert agent.model_settings.extra_args == expected

    def test_no_model_settings(self) -> None:
        agent = MagicMock(spec=[])  # no model_settings
        _ensure_ollama_settings(agent, 300)  # should not raise


class TestArunWithRetry:
    """Tests for arun_with_retry()."""

    @pytest.mark.asyncio
    async def test_arun_correction_appended_to_input(self) -> None:
        """Verify that the correction message is added to the input on retry."""
        from agents.exceptions import ModelBehaviorError

        mock_result = MagicMock()
        mock_result.new_items = [MagicMock(spec=ToolCallItem)]  # has tool calls
        ms = MagicMock()
        ms.extra_args = {}
        tool = MagicMock()
        tool.name = "read_file"
        agent = MagicMock()
        agent.tools = [tool]
        agent.model_settings = ms

        captured_inputs: list[Any] = []

        async def mock_run(agent: Any, input_data: Any, **kwargs: Any) -> Any:
            captured_inputs.append(input_data)
            if len(captured_inputs) == 1:
                raise ModelBehaviorError("Tool hallucinated not found in agent wiki-query")
            return mock_result

        with patch("openkb.agent.ollama_adapter.Runner.run", side_effect=mock_run):
            result = await arun_with_retry(agent, "original question", max_turns=5, max_retries=3)

        assert result is mock_result
        assert len(captured_inputs) == 2
        # First call gets the string, second gets a list with correction
        assert captured_inputs[0] == "original question"
        assert isinstance(captured_inputs[1], list)
        assert len(captured_inputs[1]) == 2
        assert "hallucinated" in captured_inputs[1][1]["content"]
        assert "read_file" in captured_inputs[1][1]["content"]


class TestResolveOllamaSettings:
    """Tests for resolve_ollama_settings()."""

    @pytest.mark.parametrize(
        ("config", "retries", "timeout"),
        [
            pytest.param({}, DEFAULT_MAX_RETRIES, DEFAULT_OLLAMA_TIMEOUT, id="empty-config"),
            pytest.param(None, DEFAULT_MAX_RETRIES, DEFAULT_OLLAMA_TIMEOUT, id="no-config"),
            pytest.param(
                {"ollama": "not a dict"},
                DEFAULT_MAX_RETRIES,
                DEFAULT_OLLAMA_TIMEOUT,
                id="block-is-not-a-mapping",
            ),
            pytest.param({"ollama": {"timeout": 600}}, DEFAULT_MAX_RETRIES, 600.0, id="timeout"),
            pytest.param(
                {"ollama": {"tool_call_retries": 5}}, 5, DEFAULT_OLLAMA_TIMEOUT, id="retries"
            ),
            pytest.param(
                {"ollama": {"timeout": "600", "tool_call_retries": "5"}},
                5,
                600.0,
                id="both-as-text",
            ),
        ],
    )
    def test_settings_come_from_the_ollama_block(
        self, config: Any, retries: int, timeout: float
    ) -> None:
        assert resolve_ollama_settings(config) == (retries, timeout)

    @pytest.mark.parametrize("bad", [-1, 0, "not a number"])
    def test_unusable_timeout_falls_back_to_the_default(self, bad: Any) -> None:
        _, timeout = resolve_ollama_settings({"ollama": {"timeout": bad}})
        assert timeout == DEFAULT_OLLAMA_TIMEOUT

    @pytest.mark.parametrize("bad", [-3, "not a number"])
    def test_unusable_retries_fall_back_to_the_default(self, bad: Any) -> None:
        max_retries, _ = resolve_ollama_settings({"ollama": {"tool_call_retries": bad}})
        assert max_retries == DEFAULT_MAX_RETRIES

    @pytest.mark.parametrize(
        ("config", "expected"),
        [
            pytest.param({}, 1200.0, id="process-timeout-is-the-fallback"),
            pytest.param({"ollama": {"timeout": 600}}, 600.0, id="ollama-timeout-wins"),
        ],
    )
    def test_process_timeout(self, config: dict, expected: float) -> None:
        from openkb.config import set_timeout

        set_timeout(1200.0)
        try:
            _, timeout = resolve_ollama_settings(config)
            assert timeout == expected
        finally:
            set_timeout(None)


class TestConfigToBehaviour:
    """The ``ollama:`` block of the caller-supplied KB config must drive behaviour.

    Regression tests for the dead-config defect (issue #173): the wrappers used
    to call ``resolve_ollama_settings({})`` and silently ignored the documented
    ``ollama:`` config block. Each test passes a config dict and asserts the
    observable behaviour changes with it.
    """

    @staticmethod
    def _make_agent() -> Any:
        ms = MagicMock()
        ms.extra_args = {}
        tool = MagicMock()
        tool.name = "read_file"
        agent = MagicMock()
        agent.tools = [tool]
        agent.model_settings = ms
        return agent

    @pytest.mark.parametrize(
        "limit",
        [{"max_retries": 1}, {"config": {"ollama": {"tool_call_retries": 1}}}],
        ids=["argument", "config"],
    )
    @pytest.mark.asyncio
    async def test_one_retry_then_the_error_is_raised(self, limit: dict) -> None:
        from agents.exceptions import ModelBehaviorError

        agent = self._make_agent()
        with patch(
            "openkb.agent.ollama_adapter.Runner.run",
            new_callable=AsyncMock,
            side_effect=ModelBehaviorError("Tool bad not found in agent wiki-query"),
        ) as mock_run:
            with pytest.raises(ModelBehaviorError, match="Tool bad not found"):
                await arun_with_retry(agent, "question", max_turns=5, **limit)
        # 1 initial attempt + exactly the 1 allowed retry.
        assert mock_run.await_count == 2

    @pytest.mark.parametrize(
        "setting",
        [{"timeout": 600}, {"config": {"ollama": {"timeout": 600}}}],
        ids=["argument", "config"],
    )
    @pytest.mark.asyncio
    async def test_timeout_reaches_the_model_settings(self, setting: dict) -> None:
        mock_result = MagicMock()
        mock_result.new_items = [MagicMock(spec=ToolCallItem)]
        agent = self._make_agent()
        with patch(
            "openkb.agent.ollama_adapter.Runner.run",
            new_callable=AsyncMock,
            return_value=mock_result,
        ):
            await arun_with_retry(agent, "question", max_turns=5, **setting)
        assert agent.model_settings.extra_args["timeout"] == 600

    def test_streamed_config_timeout_injected(self) -> None:
        """Same for run_streamed_with_retry()."""
        from openkb.agent.ollama_adapter import run_streamed_with_retry

        agent = self._make_agent()
        mock_stream = MagicMock()
        with patch("openkb.agent.ollama_adapter.Runner.run_streamed", return_value=mock_stream):
            wrapper = run_streamed_with_retry(
                agent, "question", max_turns=5, config={"ollama": {"timeout": 700}}
            )
        assert wrapper is not None
        assert agent.model_settings.extra_args["timeout"] == 700


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param(
            SimpleNamespace(new_items=[MagicMock(spec=ToolCallItem)]), True, id="a-tool-call"
        ),
        pytest.param(SimpleNamespace(new_items=[MagicMock()]), False, id="only-a-message"),
        pytest.param(SimpleNamespace(), False, id="no-items"),
    ],
)
def test_has_tool_calls(result: Any, expected: bool) -> None:
    assert _has_tool_calls(result) is expected


@pytest.mark.parametrize(
    ("tools", "attempt", "parts"),
    [
        # #198: the catalog is wiki/index.md; there is no summaries/index.md.
        pytest.param(["read_file"], 1, ["read_file", "path 'index.md'"], id="first"),
        pytest.param(
            ["read_file", "search"],
            2,
            ["MUST", "Do NOT", "path='index.md'", "read_file, search"],
            id="second-is-more-forceful",
        ),
        pytest.param(
            ["read_file", "get_image"], 3, ["IMPORTANT", "read_file, get_image"], id="third"
        ),
        pytest.param([], 2, ["(none)"], id="no-tools"),
    ],
)
def test_nudge_message(tools: list[str], attempt: int, parts: list[str]) -> None:
    msg = _build_nudge_message(tools, attempt)
    assert [part for part in parts if part not in msg] == []


class TestNoToolsCalledRetry:
    """Tests for the no-tools-called retry mechanism in arun_with_retry."""

    @pytest.mark.asyncio
    async def test_nudges_when_no_tools_called(self) -> None:
        """If model returns answer without tool calls, retry with nudge."""
        # First result: no tool calls, has final_output
        result_no_tools = MagicMock()
        result_no_tools.new_items = []  # no ToolCallItem
        result_no_tools.final_output = "I cannot find relevant information"

        # Second result: has tool calls (recovered)
        result_with_tools = MagicMock()
        result_with_tools.new_items = [MagicMock(spec=ToolCallItem)]
        result_with_tools.final_output = "grounded answer"

        ms = MagicMock()
        ms.extra_args = {}
        tool = MagicMock()
        tool.name = "read_file"
        agent = MagicMock()
        agent.tools = [tool]
        agent.model_settings = ms

        call_count = [0]

        async def mock_run(*args: Any, **kwargs: Any) -> Any:
            call_count[0] += 1
            if call_count[0] == 1:
                return result_no_tools
            return result_with_tools

        with patch("openkb.agent.ollama_adapter.Runner.run", side_effect=mock_run):
            result = await arun_with_retry(agent, "question", max_turns=5, max_retries=3)

        assert call_count[0] == 2
        assert result == result_with_tools

    @pytest.mark.parametrize(
        ("tools", "new_items"),
        [
            pytest.param(["read_file"], [MagicMock(spec=ToolCallItem)], id="tool-was-called"),
            pytest.param([], [], id="agent-has-no-tools"),
        ],
    )
    @pytest.mark.asyncio
    async def test_no_nudge(self, tools: list[str], new_items: list[Any]) -> None:
        """A grounded answer, or an agent with nothing to nudge toward: one run."""
        run_result = MagicMock(new_items=new_items, final_output="answer")
        agent = MagicMock(tools=[SimpleNamespace(name=name) for name in tools])
        agent.model_settings.extra_args = {}

        with patch(
            "openkb.agent.ollama_adapter.Runner.run",
            new_callable=AsyncMock,
            return_value=run_result,
        ) as mock_run:
            result = await arun_with_retry(agent, "question", max_turns=5, max_retries=3)

        assert mock_run.await_count == 1
        assert result is run_result

    @pytest.mark.asyncio
    async def test_nudge_message_escalates(self) -> None:
        """Verify nudge messages get more forceful with each attempt."""
        result_no_tools = MagicMock()
        result_no_tools.new_items = []
        result_no_tools.final_output = "no info"

        ms = MagicMock()
        ms.extra_args = {}
        tool = MagicMock()
        tool.name = "read_file"
        agent = MagicMock()
        agent.tools = [tool]
        agent.model_settings = ms

        captured_inputs: list[Any] = []

        async def mock_run(agent: Any, input_data: Any, **kwargs: Any) -> Any:
            captured_inputs.append(input_data)
            return result_no_tools

        with patch("openkb.agent.ollama_adapter.Runner.run", side_effect=mock_run):
            await arun_with_retry(agent, "question", max_turns=5, max_retries=3)

        # Should have 4 calls: original + 3 nudges (max_retries=3, so 1+3=4)
        assert len(captured_inputs) == 4
        # Check that nudge messages escalate
        nudge1 = captured_inputs[1][-1]["content"]  # type: ignore[index]
        nudge2 = captured_inputs[2][-1]["content"]  # type: ignore[index]
        nudge3 = captured_inputs[3][-1]["content"]  # type: ignore[index]
        assert "path 'index.md'" in nudge1
        assert "MUST" in nudge2
        assert "IMPORTANT" in nudge3


class TestRunStreamedWithRetry:
    """Tests for run_streamed_with_retry() / _RetryableStreamResult.

    The streamed path retries only on ModelBehaviorError (hallucinated tool
    names). The no-tools-called nudge lives in arun_with_retry() only —
    matching docs/ollama_no_tools_retry.md "Files"
    ("no-tools retry loop in arun_with_retry()").
    """

    @staticmethod
    def _make_agent() -> Any:
        ms = MagicMock()
        ms.extra_args = {}
        tool = MagicMock()
        tool.name = "read_file"
        agent = MagicMock()
        agent.tools = [tool]
        agent.model_settings = ms
        return agent

    @staticmethod
    def _stream_result(
        events: list,
        error: Exception | None = None,
        *,
        final_output: str = "final answer",
        history: list[dict[str, Any]] | None = None,
    ) -> Any:
        result = MagicMock()
        result.final_output = final_output
        result.to_input_list.return_value = (
            history if history is not None else [{"role": "user", "content": "q"}]
        )

        async def _gen() -> Any:
            for event in events:
                yield event
            if error is not None:
                raise error

        result.stream_events = lambda: _gen()
        return result

    @pytest.mark.asyncio
    async def test_passes_events_through_without_retry(self) -> None:
        from openkb.agent.ollama_adapter import run_streamed_with_retry

        events = ["e1", "e2", "e3"]
        with patch(
            "openkb.agent.ollama_adapter.Runner.run_streamed",
            return_value=self._stream_result(events),
        ) as mock_streamed:
            wrapper = run_streamed_with_retry(self._make_agent(), "question", max_turns=5)
            collected = [event async for event in wrapper.stream_events()]

        assert collected == events
        assert mock_streamed.call_count == 1
        assert wrapper.final_output == "final answer"
        assert wrapper.to_input_list() == [{"role": "user", "content": "q"}]

    @pytest.mark.asyncio
    async def test_retries_on_stream_model_behavior_error(self) -> None:
        from agents.exceptions import ModelBehaviorError

        from openkb.agent.ollama_adapter import AttemptResetEvent, run_streamed_with_retry

        first = self._stream_result(
            ["partial"],
            error=ModelBehaviorError("Tool get_topics not found in agent wiki-query"),
            final_output="failed final",
        )
        second = self._stream_result(["r1", "r2"], final_output="retried final")
        captured_inputs: list[Any] = []

        def fake_run_streamed(agent: Any, input_data: Any, **kwargs: Any) -> Any:
            captured_inputs.append(input_data)
            return first if len(captured_inputs) == 1 else second

        with patch(
            "openkb.agent.ollama_adapter.Runner.run_streamed",
            side_effect=fake_run_streamed,
        ) as mock_streamed:
            wrapper = run_streamed_with_retry(
                self._make_agent(),
                "original question",
                max_turns=5,
                max_retries=3,
            )
            collected = [event async for event in wrapper.stream_events()]

        # The reset marker delimits the attempts: events before it belong to
        # the failed attempt (consumers discard their text on the marker),
        # the retried attempt's events follow. Regression test for #194 —
        # the boundary used to be invisible and the failed text silently
        # concatenated into the answer.
        assert collected == ["partial", AttemptResetEvent(attempt=2), "r1", "r2"]
        assert wrapper.final_output == "retried final"
        assert mock_streamed.call_count == 2
        retry_input = captured_inputs[1]
        assert isinstance(retry_input, list)
        assert "get_topics" in retry_input[-1]["content"]
        assert "read_file" in retry_input[-1]["content"]

    @pytest.mark.asyncio
    async def test_each_retry_emits_reset_and_tracks_latest_result(self) -> None:
        """Every retry re-points the wrapper and marks the attempt boundary.

        Two failures mean three runs: reset markers carrying attempt=2 and
        attempt=3, and result state from the third (successful) run.
        """
        from agents.exceptions import ModelBehaviorError

        from openkb.agent.ollama_adapter import AttemptResetEvent, run_streamed_with_retry

        runs = [
            self._stream_result(
                ["p1"],
                error=ModelBehaviorError("Tool alpha not found in agent wiki-query"),
                final_output="failed 1",
                history=[{"role": "user", "content": "h1"}],
            ),
            self._stream_result(
                ["p2"],
                error=ModelBehaviorError("Tool beta not found in agent wiki-query"),
                final_output="failed 2",
                history=[{"role": "user", "content": "h2"}],
            ),
            self._stream_result(
                ["ok"],
                final_output="final 3",
                history=[{"role": "user", "content": "h3"}],
            ),
        ]
        run_count = 0

        def fake_run_streamed(agent: Any, input_data: Any, **kwargs: Any) -> Any:
            nonlocal run_count
            result = runs[run_count]
            run_count += 1
            return result

        with patch(
            "openkb.agent.ollama_adapter.Runner.run_streamed",
            side_effect=fake_run_streamed,
        ) as mock_streamed:
            wrapper = run_streamed_with_retry(
                self._make_agent(),
                "q",
                max_turns=5,
                max_retries=3,
            )
            collected = [event async for event in wrapper.stream_events()]

        assert collected == [
            "p1",
            AttemptResetEvent(attempt=2),
            "p2",
            AttemptResetEvent(attempt=3),
            "ok",
        ]
        assert mock_streamed.call_count == 3
        assert wrapper.final_output == "final 3"
        assert wrapper.to_input_list() == [{"role": "user", "content": "h3"}]

    @pytest.mark.asyncio
    async def test_raises_after_stream_retries_exhausted(self) -> None:
        from agents.exceptions import ModelBehaviorError

        from openkb.agent.ollama_adapter import run_streamed_with_retry

        def fake_run_streamed(agent: Any, input_data: Any, **kwargs: Any) -> Any:
            return self._stream_result(
                [],
                error=ModelBehaviorError("Tool ghost not found in agent wiki-query"),
            )

        with patch(
            "openkb.agent.ollama_adapter.Runner.run_streamed",
            side_effect=fake_run_streamed,
        ) as mock_streamed:
            wrapper = run_streamed_with_retry(
                self._make_agent(),
                "q",
                max_turns=5,
                max_retries=1,
            )
            with pytest.raises(ModelBehaviorError, match="Tool ghost not found"):
                _ = [event async for event in wrapper.stream_events()]

        # max_retries=1: initial run + exactly one retry, then the error
        # propagates — no infinite stream loop.
        assert mock_streamed.call_count == 2

    @pytest.mark.asyncio
    async def test_no_nudge_on_stream_without_tool_calls(self) -> None:
        """Streamed runs get no no-tools nudge: only ModelBehaviorError is
        retried on this path (current, documented scope of the retry)."""
        from openkb.agent.ollama_adapter import run_streamed_with_retry

        with patch(
            "openkb.agent.ollama_adapter.Runner.run_streamed",
            return_value=self._stream_result(["text"]),
        ) as mock_streamed:
            wrapper = run_streamed_with_retry(self._make_agent(), "q", max_turns=5, max_retries=3)
            collected = [event async for event in wrapper.stream_events()]

        assert collected == ["text"]
        assert mock_streamed.call_count == 1


class TestSharedRetryBudget:
    """ModelBehaviorError retries and no-tools nudges share one budget
    (docs/ollama_no_tools_retry.md: 'Interaction with ModelBehaviorError retry')."""

    @pytest.mark.asyncio
    async def test_behavior_error_consumes_budget_before_no_tools(self) -> None:
        from agents.exceptions import ModelBehaviorError

        result_no_tools = MagicMock()
        result_no_tools.new_items = []
        result_no_tools.final_output = '{"name": "read_file", "arguments": {}}'

        ms = MagicMock()
        ms.extra_args = {}
        tool = MagicMock()
        tool.name = "read_file"
        agent = MagicMock()
        agent.tools = [tool]
        agent.model_settings = ms

        call_count = [0]

        async def mock_run(*args: Any, **kwargs: Any) -> Any:
            call_count[0] += 1
            if call_count[0] == 1:
                raise ModelBehaviorError("Tool get_topics not found in agent wiki-query")
            return result_no_tools

        with patch("openkb.agent.ollama_adapter.Runner.run", side_effect=mock_run):
            result = await arun_with_retry(agent, "question", max_turns=5, max_retries=1)

        # max_retries=1: the hallucination retry consumed the only retry in
        # the shared pool, so the no-tools answer is returned (sanitized)
        # without an extra nudge retry.
        assert call_count[0] == 2
        output = str(result.final_output)
        assert "{" not in output
        assert "could not find" in output.lower()


class TestEnsureOllamaSideEffects:
    """Process-wide side effects of _ensure_ollama_settings() (drop_params
    only — the endpoint is resolved by openkb.llm_endpoint and applied by
    cli._setup_llm_key since #222)."""

    def test_sets_litellm_drop_params(self) -> None:
        import litellm

        ms = MagicMock()
        ms.extra_args = {}
        agent = MagicMock()
        agent.model_settings = ms
        previous = getattr(litellm, "drop_params", None)
        try:
            _ensure_ollama_settings(agent, None)
            assert litellm.drop_params is True
        finally:
            litellm.drop_params = previous

    def test_makes_no_env_writes(self, monkeypatch: Any) -> None:
        """Endpoint propagation no longer happens here (#222): the resolver
        decides and cli._setup_llm_key applies. The adapter must not mutate
        os.environ — the old write was import-order dependent and unsafe for
        the multi-KB REST server. (The propagation intent itself is pinned at
        its new home in tests/test_llm_endpoint.py::TestCliAppliesEndpoint.)"""
        import os

        monkeypatch.setenv("OPENAI_API_BASE", "http://env-test:11434")
        monkeypatch.delenv("OLLAMA_API_BASE", raising=False)
        ms = MagicMock()
        ms.extra_args = {}
        agent = MagicMock()
        agent.model_settings = ms
        _ensure_ollama_settings(agent, None)
        assert "OLLAMA_API_BASE" not in os.environ


class TestSanitizeEdgeCases:
    """Edge cases of _sanitize_ungrounded_output() beyond the main paths."""

    def test_frozen_result_does_not_crash(self) -> None:
        """RunResult may reject attribute writes; sanitize must be
        best-effort and never raise."""

        class _Frozen:
            def __init__(self) -> None:
                self._fo = '{"name": "read_file", "arguments": {}}'

            @property
            def final_output(self) -> str:
                return self._fo

        frozen = _Frozen()
        returned = _sanitize_ungrounded_output(frozen)
        assert returned is frozen


class TestSanitizeRequiresToolCallShape:
    """#197 / #389: only tool-call-shaped output is replaced on the
    no-tools-called, retries-exhausted path. A JSON answer the user asked
    for is an answer; a leaked call is replaced in every form it leaks in."""

    TOOLS = ["read_file", "get_page_content"]

    @staticmethod
    def _result(final_output: Any) -> Any:
        result = MagicMock()
        result.final_output = final_output
        return result

    @pytest.mark.parametrize(
        "answer",
        [
            '{"capital": "Paris", "population": 2100000}',
            '[{"term": "widget", "year": 1900}]',
            '{"name": "Harry Kane", "club": "Gryffindor"}',
            '{"name": "read_file", "description": "reads a wiki file", "since": "0.4"}',
            '```json\n{"capital": "Paris"}\n```',
            '{"capital": "Paris"}\nParis has been the capital since 987.',
            "<tool_call> is the tag some models wrap their calls in.",
            '[{"name": "read_file", "arguments": {}}, {"term": "widget"}]',
            '{"tool": "hammer", "path": "garage/shelf"}',  # "tool" is data here
            "I cannot find relevant information about that topic.",
            # text that only starts like JSON, and JSON that holds no call
            "[[Infrastructure]] covers networking and storage.",
            "[1] The study shows improved throughput.",
            "[1, 2, 3]",
            "{see below} The timeout is 300 seconds.",
            None,
        ],
    )
    def test_keeps_an_answer(self, answer: str | None) -> None:
        sanitized = _sanitize_ungrounded_output(self._result(answer), self.TOOLS)
        assert sanitized.final_output == answer

    @pytest.mark.parametrize(
        "leak",
        [
            '{"name": "read_file", "arguments": {"path": "index.md"}}',
            '{"name": "read_file"}',  # registered tool, no arguments
            '{"name": "get_topics", "arguments": {}}',  # hallucinated tool
            '{"name": "read_file", "parameters": {"path": "index.md"}}',
            '{"function": "read_file", "arguments": {"path": "index.md"}}',
            '{"type": "function", "function": {"name": "read_file", "arguments": "{}"}}',
            # the OpenAI wrapper marks a call even without a known name or arguments
            '[{"type": "function", "function": {"name": "get_topics"}}]',
            '{"tool_calls": [{"name": "read_file", "arguments": {}}]}',
            '{"tool": "read_file", "path": "index.md"}',  # flat form, registered tool
            # the regression against the previous revision: a call, then prose
            '{"name": "read_file", "arguments": {}}\nLet me read that.',
            '```json\n{"name": "read_file", "arguments": {}}\n```',
            '```\n{"name": "read_file", "arguments": {}}\n```',
            '<tool_call>{"name":"read_file"}</tool_call>',
            '<tool_call>\n{"name": "get_topics", "arguments": {}}\n</tool_call>',
            '<tool_call>{"name": "read_file", "arguments": {}}',  # never closed
            "   \n\t  ",  # no answer at all
        ],
    )
    def test_replaces_a_leaked_tool_call_or_an_empty_answer(self, leak: str) -> None:
        sanitized = _sanitize_ungrounded_output(self._result(leak), self.TOOLS)
        assert "could not find" in str(sanitized.final_output).lower()

    @pytest.mark.parametrize(
        ("output", "shown"),
        [
            pytest.param('{"capital": "Paris"}', '{"capital": "Paris"}', id="json-answer-is-kept"),
            # told as a call only by the agent's own tool names
            pytest.param('{"tool": "read_file"}', "could not find", id="leaked-call-is-replaced"),
        ],
    )
    @pytest.mark.asyncio
    async def test_arun_output_when_retries_are_exhausted(self, output: str, shown: str) -> None:
        result = self._result(output)
        result.new_items = []
        agent = MagicMock(tools=[SimpleNamespace(name="read_file")])
        agent.model_settings.extra_args = {}
        with patch(
            "openkb.agent.ollama_adapter.Runner.run", new_callable=AsyncMock, return_value=result
        ):
            out = await arun_with_retry(agent, "q", max_retries=1, timeout=5)
        assert shown in out.final_output
