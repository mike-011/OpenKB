"""Resilient wrapper for Ollama models that handles tool-call issues.

When using Ollama models via LiteLLM, two problems cause the openai-agents
SDK tool-calling loop to fail:

1. **LiteLLM prompt injection fallback** — when the model is addressed as
   ``ollama/<model>``, LiteLLM treats it as a "legacy" Ollama endpoint that
   does not support native tool calling.  It strips the ``tools`` parameter,
   sets ``format: json``, and injects the tool definitions into the prompt
   text.  The model then returns tool-call JSON in the ``content`` field
   instead of the ``tool_calls`` field, and the SDK cannot execute the tool.

   **Fix**: rewrite ``ollama/<model>`` to ``ollama_chat/<model>`` so LiteLLM
   uses the native Ollama Chat API endpoint, which supports ``tools``
   natively (Ollama >= 0.4).

2. **Tool-name hallucination** — small models may call non-existent tools
   (e.g. ``get_topics`` instead of ``read_file``), causing
   ``ModelBehaviorError: Tool X not found in agent …``.

   **Fix**: wrap ``Runner.run`` / ``Runner.run_streamed`` in a retry loop
   that catches ``ModelBehaviorError`` and retries with a corrective message
   listing the actual available tools.

3. **Timeouts** — local models on modest hardware can take minutes per
   tool-calling turn.  The adapter passes a configurable timeout (default
   300 s) to LiteLLM so the loop does not abort prematurely.

Only Ollama backends use the rewrite + retry path; all other providers keep
the original bare-Runner behaviour unchanged.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable

from agents import Runner
from agents.exceptions import ModelBehaviorError
from agents.items import ToolCallItem

from openkb.login_links import without_logins

logger = logging.getLogger(__name__)

# Maximum retry attempts for tool-call hallucination errors.
DEFAULT_MAX_RETRIES = 3

# Default per-request timeout for Ollama models (seconds).
# Local models on modest hardware can take 60-120s per tool-calling turn.
DEFAULT_OLLAMA_TIMEOUT = 300


def resolve_ollama_settings(config: dict) -> tuple[int, float | None]:
    """Resolve Ollama-specific timeout and retry settings from config.

    Reads the optional ``ollama:`` block from ``config.yaml``::

        ollama:
          timeout: 600            # per-request timeout (s), default 300
          tool_call_retries: 5     # max retries on hallucinated tool names, default 3

    Falls back to process-wide ``get_timeout()`` (from ``litellm.timeout``
    or top-level ``timeout:``) when ``ollama.timeout`` is not set, then to
    ``DEFAULT_OLLAMA_TIMEOUT``.

    Returns ``(max_retries, timeout)``.
    """
    ollama_cfg = config.get("ollama") if config else None
    if not isinstance(ollama_cfg, dict):
        ollama_cfg = {}

    # Resolve timeout
    timeout: float | None = None
    raw_timeout = ollama_cfg.get("timeout")
    if raw_timeout is not None:
        try:
            timeout = float(raw_timeout)
            if timeout <= 0:
                timeout = None
        except (TypeError, ValueError):
            timeout = None

    if timeout is None:
        # Fall back to process-wide timeout (from litellm.timeout or top-level timeout)
        try:
            from openkb.config import get_timeout

            timeout = get_timeout()
        except ImportError:
            pass

    if timeout is None:
        timeout = DEFAULT_OLLAMA_TIMEOUT

    # Resolve max_retries
    max_retries = DEFAULT_MAX_RETRIES
    raw_retries = ollama_cfg.get("tool_call_retries")
    if raw_retries is not None:
        try:
            max_retries = int(raw_retries)
            if max_retries < 0:
                max_retries = DEFAULT_MAX_RETRIES
        except (TypeError, ValueError):
            pass

    return max_retries, timeout


def is_ollama_backend(model: str) -> bool:
    """Return *True* if *model* targets an Ollama backend.

    Accepts ``ollama/...``, ``ollama_chat/...``, and ``litellm/ollama/...``
    (the Agent-layer prefix used by OpenKB).
    """
    if not model:
        return False
    # The provider is the leading segment: ``openai/ollama/x`` is a routing
    # name on an OpenAI-compatible gateway, not an Ollama server (#423).
    return model.lower().removeprefix("litellm/").startswith(("ollama/", "ollama_chat/"))


def rewrite_ollama_model(model: str) -> str:
    """Rewrite ``ollama/<model>`` to ``ollama_chat/<model>`` for native tools.

    LiteLLM treats ``ollama/`` as a legacy endpoint and falls back to prompt
    injection for tool calls.  ``ollama_chat/`` uses the native Ollama Chat
    API which supports ``tools`` natively (Ollama >= 0.4).

    If *model* already uses ``ollama_chat/`` or is not an Ollama model, it is
    returned unchanged.
    """
    if not model:
        return model
    # Strip "litellm/" prefix first (Agent-layer convention)
    stripped = model
    if stripped.startswith("litellm/"):
        stripped = stripped[len("litellm/") :]

    if stripped.startswith("ollama/") and not stripped.startswith("ollama_chat/"):
        return "ollama_chat/" + stripped[len("ollama/") :]
    if stripped.startswith("ollama_chat/"):
        return stripped  # already correct
    return model


def _extract_tool_names(agent: Any) -> list[str]:
    """Extract the list of registered tool names from an Agent instance."""
    names: list[str] = []
    for tool in getattr(agent, "tools", []) or []:
        # function_tool objects expose ``name``; raw functions expose ``__name__``
        name = getattr(tool, "name", None) or getattr(tool, "__name__", None)
        if name:
            names.append(name)
    return names


def _has_tool_calls(result: Any) -> bool:
    """Return True if the RunResult contains any ToolCallItem.

    Used to detect when a model returned a final answer without calling
    any tools — a common failure mode for small local Ollama models that
    answer "I cannot find relevant information" without reading wiki files.
    """
    new_items = getattr(result, "new_items", []) or []
    return any(isinstance(item, ToolCallItem) for item in new_items)


def _build_nudge_message(
    available_tools: list[str],
    attempt: int,
) -> str:
    """Build an escalating nudge message for a no-tools-called retry.

    The message gets more forceful with each attempt to push the model
    to call a tool before answering.
    """
    tool_list = ", ".join(available_tools) if available_tools else "(none)"

    if attempt <= 1:
        return (
            "You answered without reading any wiki files. You have tools "
            "available. Call read_file with path 'index.md' first "
            "to see what documents exist, then answer the question."
        )
    if attempt == 2:
        return (
            "You MUST use the read_file tool. Do NOT answer without reading "
            "files first. Start with read_file(path='index.md'). "
            f"Available tools: {tool_list}."
        )
    # Attempt 3+
    return (
        f"IMPORTANT: Your previous answer was not grounded in the wiki. "
        f"Call read_file now. The available tools are: {tool_list}. "
        f"Do not answer until you have called a tool."
    )


def _append_nudge(
    input_data: str | list[dict[str, Any]],
    nudge: str,
) -> str | list[dict[str, Any]]:
    """Append a nudge message to the input data."""
    if isinstance(input_data, str):
        return [
            {"role": "user", "content": input_data},
            {"role": "user", "content": nudge},
        ]
    if isinstance(input_data, list):
        return [*input_data, {"role": "user", "content": nudge}]
    return input_data


# Keys a leaked tool call is made of. An object carrying anything else is
# data the user asked for, not a call (#197).
_TOOL_CALL_KEYS = frozenset(
    {"name", "function", "arguments", "parameters", "type", "id", "call_id", "index", "tool_calls"}
)
_TOOL_CALL_TAG = "<tool_call>"
_FENCE_RE = re.compile(r"\A```[A-Za-z_]*[ \t]*\n(.*?)\n?```\Z", re.DOTALL)


def _is_tool_call(obj: Any, tool_names: frozenset[str], *, wrapped: bool = False) -> bool:
    """Return True if a parsed JSON value has the shape of a tool call.

    Shapes local models leak into ``content``: ``{"name": T, "arguments":
    {...}}`` (LiteLLM's prompt-injection fallback), ``{"name": T,
    "parameters": {...}}``, ``{"function": T, "arguments": ...}``, the OpenAI
    form ``{"type": "function", "function": {"name": T, ...}}``, and
    ``{"tool_calls": [...]}``. A call names its tool with a string and either
    that tool is registered or the object carries ``arguments`` /
    ``parameters`` (a hallucinated tool name is still a call). Inside an
    explicit wrapper -- a ``<tool_call>`` tag (*wrapped*) or the OpenAI
    ``function`` object -- the name alone is enough. The flat form ``{"tool":
    T, "path": ...}`` counts only when ``T`` is a registered tool.
    """
    if not isinstance(obj, dict) or not obj:
        return False
    flat = obj.get("tool", obj.get("tool_name"))
    if isinstance(flat, str) and flat in tool_names:
        return True
    if not set(obj) <= _TOOL_CALL_KEYS:
        return False
    calls = obj.get("tool_calls")
    if calls is not None:
        return _all_tool_calls(calls, tool_names, wrapped=wrapped)
    function = obj.get("function")
    if isinstance(function, dict):
        return _is_tool_call(function, tool_names, wrapped=True)
    name = obj.get("name") if isinstance(obj.get("name"), str) else function
    if not isinstance(name, str) or not name:
        return False
    return wrapped or name in tool_names or "arguments" in obj or "parameters" in obj


def _all_tool_calls(parsed: Any, tool_names: frozenset[str], *, wrapped: bool = False) -> bool:
    """True for one tool-call object or a non-empty list of nothing else."""
    if isinstance(parsed, list):
        return bool(parsed) and all(_is_tool_call(i, tool_names, wrapped=wrapped) for i in parsed)
    return _is_tool_call(parsed, tool_names, wrapped=wrapped)


def _looks_like_tool_call_json(text: str, tool_names: Iterable[str] = ()) -> bool:
    """Return True if *text* is a tool call leaked into the answer (#197).

    Recognised, and nothing else: the whole text is tool-call JSON (see
    :func:`_is_tool_call`); the same inside one fenced code block; a
    ``<tool_call>`` wrapper around it (closed or not); or a leading tool-call
    JSON value followed by prose (``{"name": "read_file", "arguments": {}}``
    then "Let me read that."). Any other JSON -- ``{"capital": "Paris"}``,
    a list of records -- and prose that merely starts with ``[`` or ``{``
    (a ``[[wikilink]]``, a ``[1]`` citation) is a real answer.
    """
    names = frozenset(tool_names)
    text = text.strip()
    wrapped = text.startswith(_TOOL_CALL_TAG)
    if wrapped:
        text = text[len(_TOOL_CALL_TAG) :].lstrip()
    else:
        fenced = _FENCE_RE.match(text)
        if fenced:
            text = fenced.group(1).strip()
    try:
        # raw_decode stops at the end of the first JSON value, so a call
        # followed by prose (or by a closing tag) is still recognised.
        parsed, _end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return False
    return _all_tool_calls(parsed, names, wrapped=wrapped)


def _sanitize_ungrounded_output(result: Any, tool_names: Iterable[str] = ()) -> Any:
    """When retries are exhausted and the model never called tools, wrap
    its raw output in a clear message so the user sees an explanation
    instead of raw tool-call JSON or an unhelpful empty string.

    *tool_names* are the agent's registered tools: an object that names one
    of them is a call even without arguments. Returns the result with a
    modified final_output; any other output -- prose or JSON the user asked
    for -- is returned unchanged.
    """
    raw = getattr(result, "final_output", None)
    if raw is None:
        return result

    text = str(raw).strip() if raw is not None else ""

    # If output is empty or is a leaked tool call, replace with a clear
    # message.  Any other JSON, and text that merely starts with { or [
    # (a [[wikilink]], a [1] citation), is a real answer and is kept (#197).
    if not text or _looks_like_tool_call_json(text, tool_names):
        logger.warning(
            "Ollama no-tools-called: sanitizing ungrounded output (raw=%r, len=%d)",
            without_logins(text)[:80],  # a link of the question may be in it (#888)
            len(text),
        )
        # Try to set final_output — RunResult may be frozen, so we
        # use object.__setattr__ if direct assignment fails.
        message = (
            "I could not find relevant information in the knowledge base. "
            "The available tools were not used successfully. "
            "Try rephrasing your question or adding more documents."
        )
        try:
            result.final_output = message  # type: ignore[misc]
        except (AttributeError, TypeError):
            try:
                object.__setattr__(result, "final_output", message)
            except (AttributeError, TypeError):
                pass  # best-effort; caller will see the original
    return result


def _build_correction_message(
    bad_tool_name: str,
    available_tools: list[str],
    attempt: int,
) -> str:
    """Build a corrective user message for a hallucinated tool call.

    Parameters
    ----------
    bad_tool_name:
        The tool name the model tried to use (extracted from the error).
    available_tools:
        The list of tool names actually registered on the agent.
    attempt:
        The retry attempt number (1-based), for escalation messaging.
    """
    tool_list = ", ".join(available_tools) if available_tools else "(none)"
    return (
        f"[SYSTEM CORRECTION {attempt}] You tried to call a tool named "
        f"'{bad_tool_name}', but that tool does not exist. "
        f"The only available tools are: {tool_list}. "
        f"Please answer the original question using ONLY these tools. "
        f"Do not invent tool names."
    )


def _extract_bad_tool_name(error: ModelBehaviorError) -> str:
    """Extract the hallucinated tool name from a ModelBehaviorError message.

    The SDK raises errors like::

        Tool search_strategy not found in agent wiki-query

    We extract ``search_strategy`` from that pattern.
    """
    msg = str(error)
    # Pattern: "Tool <name> not found in agent <agent_name>"
    prefix = "Tool "
    suffix = " not found in agent"
    if prefix in msg and suffix in msg:
        start = msg.index(prefix) + len(prefix)
        end = msg.index(suffix, start)
        return msg[start:end].strip()
    return "unknown"


def _ensure_ollama_settings(
    agent: Any,
    timeout: float | None,
) -> None:
    """Ensure the agent's model settings include Ollama-appropriate defaults.

    - If *timeout* is provided and the agent's ``model_settings`` does not
      already carry one, inject it into ``extra_args["timeout"]``.
    - Set ``litellm.drop_params = True`` process-wide so LiteLLM drops
      unsupported params (e.g. ``parallel_tool_calls`` for ``ollama_chat``)
      instead of raising ``UnsupportedParamsError``.

    The endpoint is NOT decided here (#222): it comes from the one pure
    resolver ``openkb.llm_endpoint.resolve_llm_endpoint`` — applied by
    ``cli._setup_llm_key`` (CLI) or threaded through the credential bundle
    (REST) — so this adapter never mutates ``os.environ``.
    """
    # drop_params is critical for ollama_chat — it rejects parallel_tool_calls
    try:
        import litellm

        litellm.drop_params = True
    except ImportError:
        pass

    if timeout is None:
        return
    ms = getattr(agent, "model_settings", None)
    if ms is None:
        return
    extra_args = getattr(ms, "extra_args", None) or {}
    if "timeout" not in extra_args:
        extra_args["timeout"] = timeout
        ms.extra_args = extra_args


async def arun_with_retry(
    agent: Any,
    input_data: str | list[dict[str, Any]],
    *,
    max_turns: int = 50,
    run_config: Any = None,
    max_retries: int | None = None,
    timeout: float | None = None,
    config: dict | None = None,
) -> Any:
    """Run ``Runner.run`` with retry on ``ModelBehaviorError`` for Ollama.

    If *max_retries* or *timeout* are ``None``, they are resolved from the
    ``ollama:`` block of *config* (the KB config passed by the caller; or
    process-wide / default fallbacks).
    """
    if max_retries is None or timeout is None:
        try:
            cfg_max_retries, cfg_timeout = resolve_ollama_settings(config or {})
        except Exception:
            cfg_max_retries, cfg_timeout = DEFAULT_MAX_RETRIES, DEFAULT_OLLAMA_TIMEOUT
        if max_retries is None:
            max_retries = cfg_max_retries
        if timeout is None:
            timeout = cfg_timeout
    _ensure_ollama_settings(agent, timeout)
    available_tools = _extract_tool_names(agent)
    current_input: str | list[dict[str, Any]] = input_data

    # Two retry loops: one for ModelBehaviorError (hallucinated tool names),
    # one for no-tools-called (model answered without calling any tools).
    # Both bounded by max_retries — no infinite loops.
    for attempt in range(1, max_retries + 2):
        try:
            if run_config:
                result = await Runner.run(
                    agent,
                    current_input,
                    max_turns=max_turns,
                    run_config=run_config,
                )
            else:
                result = await Runner.run(agent, current_input, max_turns=max_turns)
        except ModelBehaviorError as exc:
            if attempt > max_retries:
                raise
            bad_name = _extract_bad_tool_name(exc)
            logger.warning(
                "Ollama tool-call retry %d/%d: model called '%s', available: %s",
                attempt,
                max_retries,
                without_logins(bad_name),
                available_tools,
            )
            correction = _build_correction_message(bad_name, available_tools, attempt)
            current_input = _append_correction(current_input, correction)
            continue

        # Run succeeded — check if tools were actually called.
        if available_tools and not _has_tool_calls(result):
            if attempt > max_retries:
                logger.warning(
                    "Ollama no-tools-called: retries exhausted (%d), returning ungrounded answer",
                    max_retries,
                )
                return _sanitize_ungrounded_output(result, available_tools)
            logger.warning(
                "Ollama no-tools-called retry %d/%d: model answered without "
                "calling any tools, nudging",
                attempt,
                max_retries,
            )
            nudge = _build_nudge_message(available_tools, attempt)
            current_input = _append_nudge(current_input, nudge)
            continue

        return result

    # Should not reach here, but return last result if we do
    return _sanitize_ungrounded_output(result, available_tools)  # type: ignore[possibly-undefined]


def run_streamed_with_retry(
    agent: Any,
    input_data: str | list[dict[str, Any]],
    *,
    max_turns: int = 50,
    run_config: Any = None,
    max_retries: int | None = None,
    timeout: float | None = None,
    config: dict | None = None,
) -> Any:
    """Run ``Runner.run_streamed`` with retry on ``ModelBehaviorError``.

    If *max_retries* or *timeout* are ``None``, they are resolved from the
    ``ollama:`` block of *config* (the KB config passed by the caller; or
    process-wide / default fallbacks).
    """
    if max_retries is None or timeout is None:
        try:
            cfg_max_retries, cfg_timeout = resolve_ollama_settings(config or {})
        except Exception:
            cfg_max_retries, cfg_timeout = DEFAULT_MAX_RETRIES, DEFAULT_OLLAMA_TIMEOUT
        if max_retries is None:
            max_retries = cfg_max_retries
        if timeout is None:
            timeout = cfg_timeout
    _ensure_ollama_settings(agent, timeout)
    available_tools = _extract_tool_names(agent)
    current_input: str | list[dict[str, Any]] = input_data
    last_error: ModelBehaviorError | None = None

    for attempt in range(1, max_retries + 2):
        if run_config:
            result = Runner.run_streamed(
                agent,
                current_input,
                max_turns=max_turns,
                run_config=run_config,
            )
        else:
            result = Runner.run_streamed(agent, current_input, max_turns=max_turns)

        return _RetryableStreamResult(
            result,
            agent=agent,
            available_tools=available_tools,
            current_input=current_input,
            max_turns=max_turns,
            run_config=run_config,
            max_retries=max_retries,
            attempt=attempt,
        )

    if last_error:
        raise last_error
    return result  # type: ignore[possibly-undefined]


@dataclass(frozen=True)
class AttemptResetEvent:
    """Marker yielded by ``_RetryableStreamResult.stream_events()`` on retry.

    Events yielded before this marker belong to a failed attempt whose text
    must not survive into the answer: consumers accumulating streamed text
    discard their accumulation when the marker arrives. ``attempt`` is the
    number of the fresh attempt that follows the boundary.
    """

    attempt: int


class _RetryableStreamResult:
    """Wrapper around a streamed RunResult that retries on ModelBehaviorError.

    On every retry the wrapper re-points at the fresh run, so ``final_output``
    and ``to_input_list()`` always come from the attempt that actually
    finished. The stream itself carries an :class:`AttemptResetEvent` at each
    retry boundary: events before the marker belong to a failed attempt whose
    text consumers must discard.
    """

    def __init__(
        self,
        initial_result: Any,
        *,
        agent: Any,
        available_tools: list[str],
        current_input: str | list[dict[str, Any]],
        max_turns: int,
        run_config: Any,
        max_retries: int,
        attempt: int,
    ) -> None:
        self._result = initial_result
        self._agent = agent
        self._available_tools = available_tools
        self._current_input = current_input
        self._max_turns = max_turns
        self._run_config = run_config
        self._max_retries = max_retries
        self._attempt = attempt

    @property
    def final_output(self) -> Any:
        return self._result.final_output

    def to_input_list(self) -> list[dict[str, Any]]:
        return self._result.to_input_list()

    async def stream_events(self) -> Any:
        """Yield events, retrying on ModelBehaviorError.

        Before each retried attempt's events, yield an
        :class:`AttemptResetEvent` marking where the failed attempt's events
        end; the wrapper state is reassigned to the fresh run so
        ``final_output`` / ``to_input_list()`` never report a failed attempt.
        """
        result = self._result
        current_input = self._current_input

        for attempt in range(self._attempt, self._max_retries + 2):
            try:
                async for event in result.stream_events():
                    yield event
                return  # success — stop retrying
            except ModelBehaviorError as exc:
                if attempt > self._max_retries:
                    raise
                bad_name = _extract_bad_tool_name(exc)
                logger.warning(
                    "Ollama streamed retry %d/%d: model called '%s'",
                    attempt,
                    self._max_retries,
                    without_logins(bad_name),
                )
                correction = _build_correction_message(
                    bad_name,
                    self._available_tools,
                    attempt,
                )
                current_input = _append_correction(current_input, correction)
                if self._run_config:
                    result = Runner.run_streamed(
                        self._agent,
                        current_input,
                        max_turns=self._max_turns,
                        run_config=self._run_config,
                    )
                else:
                    result = Runner.run_streamed(
                        self._agent,
                        current_input,
                        max_turns=self._max_turns,
                    )
                # Reassign so final_output / to_input_list() track the run
                # that actually finishes (#194), and mark the boundary so
                # consumers can drop the failed attempt's text.
                self._result = result
                self._current_input = current_input
                yield AttemptResetEvent(attempt=attempt + 1)


def _append_correction(
    input_data: str | list[dict[str, Any]],
    correction: str,
) -> str | list[dict[str, Any]]:
    """Append a correction message to the input data.

    If *input_data* is a string, return ``[original, correction]`` as a
    list. If it's already a list, append a user message dict.
    """
    if isinstance(input_data, str):
        return [
            {"role": "user", "content": input_data},
            {"role": "user", "content": correction},
        ]
    if isinstance(input_data, list):
        return [*input_data, {"role": "user", "content": correction}]
    return input_data
