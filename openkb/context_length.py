"""The ``context_length:`` option: how many tokens the model server accepts.

Providers rarely report it, and LiteLLM's model table does not know most local
models, so the administrator states it. OpenKB then refuses a request that
cannot fit before sending it, and asks Ollama for exactly this length. Without
it Ollama uses its own default and silently cuts off what does not fit.
"""

from __future__ import annotations

import logging
from typing import Any

import litellm

from openkb.config import get_timeout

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


def context_params(model: str, bundle=None) -> dict[str, int]:
    """Request parameters that set the context length.

    Only Ollama lets the client choose it. Other servers fix it when they
    start, and some reject the unknown parameter.
    """
    from openkb.agent.ollama_adapter import is_ollama_backend

    length = get_context_length(bundle)
    return {"num_ctx": length} if length is not None and is_ollama_backend(model) else {}


def llm_extra_args(model: str, bundle=None) -> dict[str, Any] | None:
    """Agents-SDK ``ModelSettings.extra_args``: the timeout and the context length."""
    timeout = bundle.timeout if bundle is not None else get_timeout()
    args: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
    return {**args, **context_params(model, bundle)} or None


def ensure_fits(model: str, messages: list[dict], bundle=None) -> None:
    """Raise ``ContextWindowExceededError`` when *messages* cannot fit.

    Does nothing unless ``context_length`` is set. The token count is an
    estimate: the model's own tokenizer is usually not available here.
    """
    length = get_context_length(bundle)
    if length is None:
        return
    tokens = litellm.token_counter(model=model, messages=messages)
    if tokens > length:
        raise litellm.ContextWindowExceededError(
            message=f"about {tokens} tokens > {limit_text(length)}",
            model=model,
            llm_provider="",
        )


def limit_text(length: int) -> str:
    """Name the limit and where to change it."""
    return (
        f"context_length {length} in config.yaml "
        "(raise it if your model server was started with more)"
    )
