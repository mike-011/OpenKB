"""The ``context_length:`` option: how much OpenKB may send in one request.

A limit inside OpenKB only. It is never sent to the model server: the
administrator sets the length there and writes the same number, or a smaller
one, here. A request that would be longer is refused before it is sent.
"""

from __future__ import annotations

import logging
from typing import Any, Iterator

import litellm
from agents import AgentHooks

logger = logging.getLogger(__name__)

# The compiler keeps 4096 tokens free for the answer; with less than twice that
# there is no room left for a document.
MIN_CONTEXT_LENGTH = 8192


def resolve_context_length(config: dict) -> int | None:
    """Resolve ``context_length:``; ``None`` when it is unset or unusable."""
    value = config.get("context_length")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < MIN_CONTEXT_LENGTH:
        logger.warning(
            "config: 'context_length' must be a whole number of tokens, at least %d "
            "(for example 65536), got %r — ignoring it.",
            MIN_CONTEXT_LENGTH,
            value,
        )
        return None
    return value


# Set from the config by the CLI (cli._setup_llm_key), like the timeout. REST
# requests carry their own value in the credential bundle instead.
_runtime_context_length: int | None = None


def set_context_length(value: int | None) -> None:
    """Set the process-wide context length; ``None`` clears it."""
    global _runtime_context_length
    _runtime_context_length = value


def get_context_length(bundle=None) -> int | None:
    """The configured context length of this request, or ``None``."""
    return bundle.context_length if bundle is not None else _runtime_context_length


def limit_text(length: int) -> str:
    """Name the limit and where to change it."""
    return f"context_length {length} in config.yaml"


def _refuse_if_longer(tokens: int, length: int, model: str, advice: str = "") -> None:
    if tokens > length:
        raise litellm.ContextWindowExceededError(
            message=f"about {tokens} tokens > {limit_text(length)}{advice}",
            model=model,
            llm_provider="",
        )


def ensure_fits(model: str, messages: list[dict], bundle=None) -> None:
    """Raise ``ContextWindowExceededError`` when *messages* are too long.

    Does nothing unless ``context_length`` is set. The token count is an
    estimate: the model's own tokenizer is usually not available here.
    """
    length = get_context_length(bundle)
    if length is not None:
        _refuse_if_longer(litellm.token_counter(model=model, messages=messages), length, model)


def _texts(value: Any) -> Iterator[str]:
    """Every string in agent input items, except embedded images."""
    if isinstance(value, str):
        if not value.startswith("data:"):
            yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)


class _ContextGuard(AgentHooks):
    """Checks every request of an agent: question, history and pages read."""

    def __init__(self, model: str, length: int) -> None:
        self.model = model
        self.length = length

    async def on_llm_start(self, context, agent, system_prompt, input_items) -> None:
        text = "\n".join(_texts([system_prompt or "", input_items]))
        tokens = litellm.token_counter(model=self.model, text=text)
        advice = "; ask a narrower question or start a new chat"
        _refuse_if_longer(tokens, self.length, self.model, advice)


def context_guard(model: str, bundle=None) -> AgentHooks | None:
    """Agent hooks that enforce ``context_length``; ``None`` when it is unset."""
    length = get_context_length(bundle)
    return None if length is None else _ContextGuard(model, length)
