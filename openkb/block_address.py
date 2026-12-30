"""``api_base`` of the ``litellm:`` block counts for every provider that takes an address (#1075).

LiteLLM reads ``litellm.api_base`` only for some providers. For others, such as Mistral or
Bedrock, it takes a variable of the provider or its public host, so texts that were meant
for a server of the user went out. So every request carries the address itself: over REST
in the credential bundle, on the command line from :func:`process_address`.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

# LiteLLM signs in when it is asked for the address of these two, and has its own for them.
SIGN_IN_PROVIDERS = ("github_copilot", "chatgpt")
# LiteLLM sends the requests of these to a fixed host, also with an address.
_FIXED_PROVIDERS = (
    "bytez",
    "microsoft_365_copilot",
    "replicate",
    "sagemaker",
    "sagemaker_chat",
    "sagemaker_nova",
)

# The address of this CLI process, which serves one knowledge base.
_process_address: str | None = None


def _provider(config: dict[str, Any]) -> str:
    return str(config.get("model") or "").removeprefix("litellm/").split("/")[0].lower()


def _written(config: dict[str, Any]) -> str | None:
    block = config.get("litellm")
    value = block.get("api_base") if isinstance(block, dict) else None
    return value.strip() or None if isinstance(value, str) else None


def block_address(config: dict[str, Any]) -> str | None:
    """``api_base`` of the ``litellm:`` block of *config*, if it counts for its model."""
    return None if _provider(config) in SIGN_IN_PROVIDERS + _FIXED_PROVIDERS else _written(config)


def use_block_address(config: dict[str, Any] | None) -> None:
    """Send every request of this CLI process to the address in *config*.

    A running ``openkb watch`` comes here for each file, so the address can change or go
    away. ``None`` is for a gateway: it gets all requests.
    """
    global _process_address
    import litellm

    before, _process_address = _process_address, block_address(config or {})
    if config is None:
        return
    if before and litellm.api_base == before and _written(config) != before:
        litellm.api_base = None  # nobody else takes it back
    if _written(config) and _provider(config) in _FIXED_PROVIDERS:
        logger.warning(
            "litellm: api_base in config.yaml is not used: %s models have a fixed address. "
            "To send the requests to your own address, use gateway_api_base.",
            _provider(config),
        )


def process_address() -> str | None:
    """Where the requests of this CLI process go because of the ``litellm:`` block."""
    return _process_address
