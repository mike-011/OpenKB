"""``api_base`` of the ``litellm:`` block counts for every provider that takes an address (#1075).

LiteLLM reads ``litellm.api_base`` only for some providers. For others, such as Mistral or
Bedrock, it takes a variable of the provider or its public host, so texts that were meant
for a server of the user went out. So every request carries the address itself: over REST
in the credential bundle, on the command line from :func:`process_address`.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# LiteLLM signs in when it is asked for the address of these two, and has its own for them.
SIGN_IN_PROVIDERS = ("github_copilot", "chatgpt")
# LiteLLM sends the requests of these to its own host, also with an address in the request.
_SAGEMAKER = "SageMaker of your AWS region"
_FIXED_HOSTS = {
    "bytez": "api.bytez.com",
    "chatgpt": "ChatGPT, or to CHATGPT_API_BASE or OPENAI_CHATGPT_API_BASE if one is set",
    "github_copilot": "GitHub Copilot, at the address that GitHub names for your account "
    "(GITHUB_COPILOT_API_BASE counts only when it names none)",
    "microsoft_365_copilot": "graph.microsoft.com",
    "replicate": "api.replicate.com",
    "sagemaker": _SAGEMAKER,
    "sagemaker_chat": _SAGEMAKER,
    "sagemaker_nova": _SAGEMAKER,
}
# LiteLLM takes this variable before the address of a request to Bedrock.
BEDROCK_VAR = "AWS_BEDROCK_RUNTIME_ENDPOINT"

# The ways to Bedrock that do not ask for it.
_OWN_ADDRESS = ("mantle", "agentcore", "claude_platform")

# The address of this CLI process, which serves one knowledge base.
_process_address: str | None = None
_process_extra: dict[str, Any] = {}
_openai_var_is_unused = False
# LiteLLM moves models such as gpt-5.4-pro to its Responses API. With its proxy it looks up the
# address again there, without the one of the request. The chat path keeps the address (#1089).
KEEP_ADDRESS: dict[str, Any] = {"_skip_responses_api_bridge": True}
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
    if _fixed_host(provider, model):
        return None
    return None if reads_bedrock_var(provider, model) and os.environ.get(BEDROCK_VAR) else address


def reads_bedrock_var(provider: str, model: str) -> bool:
    """Whether LiteLLM asks ``BEDROCK_VAR`` for *model*."""
    return provider == "bedrock" and _bedrock_route(model) not in _OWN_ADDRESS


def _bedrock_route(model: str) -> str | None:
    """The way LiteLLM takes for a Bedrock model, from the part of the name after ``bedrock/``."""
    from litellm.llms.bedrock.common_utils import BedrockModelInfo

    return BedrockModelInfo.named_bedrock_route(model.partition("bedrock/")[2] or model, None)


def _fixed_host(provider: str, model: str) -> str | None:
    if provider == "bedrock" and _bedrock_route(model) == "agentcore":
        return "Bedrock AgentCore of the region in the model name"
    return _FIXED_HOSTS.get(provider)


def _proxied() -> bool:
    import litellm

    return litellm.LiteLLMProxyChatConfig.should_use_litellm_proxy_by_default()


def use_block_address(config: dict[str, Any] | None) -> None:
    """Send every request of this CLI process to the address in *config*.

    A running ``openkb watch`` comes here for each file, so the address can change or go
    away. ``None`` is for a gateway: it gets all requests.
    """
    global _process_address, _process_extra, _openai_var_is_unused
    _process_address = block_address(config or {})
    _process_extra = {}
    _openai_var_is_unused = False
    if config is not None and not _process_address and not _proxied():
        named = provider_of(str(config.get("model") or ""))
        _openai_var_is_unused = bool(named) and named not in _READS_OPENAI_VAR
    if _process_address and config:
        if _proxied() or provider_of(str(config.get("model") or "")) == "litellm_proxy":
            _process_extra = KEEP_ADDRESS
    if config is None:
        return
    import litellm

    # LiteLLM sends some requests there by itself. The value of a block that does not count
    # for the model, or that is gone from the config, must not stay.
    litellm.api_base = _process_address
    if _written(config) is None or _proxied():
        return
    model = str(config.get("model") or "")
    provider = provider_of(model)
    host = _fixed_host(provider, model)
    if host and provider not in _warned:
        _warned.add(provider)
        logger.warning(
            "litellm: api_base in config.yaml is not used for %s models. The requests go to "
            "%s. To send them to your own address, use gateway_api_base.",
            provider,
            host,
        )


# LiteLLM reads ``OPENAI_API_BASE`` for these; measured with all of its 199 providers. For
# Ollama models OpenKB CE passes it.
_READS_OPENAI_VAR = {
    "ollama",
    "ollama_chat",
    "ai21",
    "custom_openai",
    "litellm_proxy",
    "lm_studio",
    "openai",
    "text-completion-openai",
    "xinference",
}


def openai_var_is_unused() -> bool:
    """Whether this CLI process must not use ``OPENAI_API_BASE`` for its model (#1122).

    LiteLLM ignores it for most providers. PageIndex gets its address from OpenKB CE, so
    it asks here: else the key of the provider and the pages would go to another host. The
    API server uses the variable for every model.
    """
    return _openai_var_is_unused


def warn_unused_variable(kb_dir: Path, model: str) -> None:
    """Say that ``OPENAI_API_BASE`` in the ``.env`` of *kb_dir* does nothing for *model* (#1122).

    An address from the shell or the global ``.env`` can be meant for another knowledge
    base, so it is no reason for a warning.
    """
    from openkb.host_notice import is_own

    provider, name = provider_of(model), "OPENAI_API_BASE"
    if not (_openai_var_is_unused and os.environ.get(name) and is_own(kb_dir, name)):
        return
    if f"{provider} variable" not in _warned:
        _warned.add(f"{provider} variable")
        logger.warning(
            "OPENAI_API_BASE in %s is not used for %s models on the command line: no request "
            "goes to that address. To send all requests to your own address, set "
            "gateway_api_base in config.yaml.",
            kb_dir / ".env",
            provider,
        )


def process_address() -> str | None:
    """Where the requests of this CLI process go because of the ``litellm:`` block."""
    return _process_address


def process_extra() -> dict[str, Any]:
    """What each request needs besides :func:`process_address` to go there."""
    return dict(_process_extra)
