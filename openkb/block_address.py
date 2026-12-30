"""``api_base`` of the ``litellm:`` block counts for every provider that takes an address (#1075).

LiteLLM reads ``litellm.api_base`` only for some providers. For others, such as Mistral or
Bedrock, it takes a variable of the provider or its public host, so texts that were meant
for a server of the user went out. So every request carries the address itself: over REST
in the credential bundle, on the command line from :func:`process_address`.
"""

from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

# LiteLLM signs in when it is asked for the address of these two, and has its own for them.
SIGN_IN_PROVIDERS = ("github_copilot", "chatgpt")
# LiteLLM sends the requests of these to a fixed host, also with an address.
_SAGEMAKER = "SageMaker of your AWS region"
_FIXED_HOSTS = {
    "bytez": "api.bytez.com",
    "microsoft_365_copilot": "graph.microsoft.com",
    "replicate": "api.replicate.com",
    "sagemaker": _SAGEMAKER,
    "sagemaker_chat": _SAGEMAKER,
    "sagemaker_nova": _SAGEMAKER,
}
# LiteLLM takes this variable before the address of a request to Bedrock.
BEDROCK_VAR = "AWS_BEDROCK_RUNTIME_ENDPOINT"

# The address of this CLI process, which serves one knowledge base.
_process_address: str | None = None
_warned: set[str] = set()


def provider_of(model: str) -> str:
    """The provider of *model*; LiteLLM knows it for a name without a prefix."""
    prefix, slash, _ = model.removeprefix("litellm/").partition("/")
    if slash:
        return prefix.lower()
    import litellm

    try:
        return litellm.get_llm_provider(model)[1]
    except Exception:  # an unknown model name: the request itself reports it
        return ""


def _written(config: dict[str, Any]) -> str | None:
    block = config.get("litellm")
    value = block.get("api_base") if isinstance(block, dict) else None
    return value.strip() or None if isinstance(value, str) else None


def block_address(config: dict[str, Any]) -> str | None:
    """``api_base`` of the ``litellm:`` block of *config*, if it counts for its model."""
    address = _written(config)
    if address is None:
        return None
    if _proxied():
        return address  # LiteLLM sends the models of every provider to its proxy then
    model = str(config.get("model") or "")
    provider = provider_of(model)
    if provider in SIGN_IN_PROVIDERS or provider in _FIXED_HOSTS:
        return None
    return None if reads_bedrock_var(provider, model) and os.environ.get(BEDROCK_VAR) else address


def reads_bedrock_var(provider: str, model: str) -> bool:
    """Whether LiteLLM asks ``BEDROCK_VAR`` for *model*; for Bedrock Mantle it does not."""
    return provider == "bedrock" and "mantle" not in model.split("/")[:-1]


def _proxied() -> bool:
    import litellm

    return litellm.LiteLLMProxyChatConfig.should_use_litellm_proxy_by_default()


def use_block_address(config: dict[str, Any] | None) -> None:
    """Send every request of this CLI process to the address in *config*.

    A running ``openkb watch`` comes here for each file, so the address can change or go
    away. ``None`` is for a gateway: it gets all requests.
    """
    global _process_address
    _process_address = block_address(config or {})
    if config is None:
        return
    import litellm

    # LiteLLM sends some requests there by itself. The value of a block that does not count
    # for the model, or that is gone from the config, must not stay.
    litellm.api_base = _process_address
    if _written(config) is None or _proxied():
        return
    provider = provider_of(str(config.get("model") or ""))
    if provider in _FIXED_HOSTS and provider not in _warned:
        _warned.add(provider)
        logger.warning(
            "litellm: api_base in config.yaml is not used for %s models. The requests go to "
            "%s. To send them to your own address, use gateway_api_base.",
            provider,
            _FIXED_HOSTS[provider],
        )


def process_address() -> str | None:
    """Where the requests of this CLI process go because of the ``litellm:`` block."""
    return _process_address
