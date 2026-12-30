"""``api_base`` of the ``litellm:`` block counts for every provider that takes an address (#1075).

LiteLLM reads ``litellm.api_base`` only for some providers. For others, such as Mistral or
DeepSeek, it takes a variable of the provider or its public host, so texts that were meant
for a server of the user went out. On the command line the variable is set here. A REST
request carries the address itself, see :func:`openkb.llm_endpoint.resolve_llm_endpoint`.
"""

from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

# LiteLLM signs in when it is asked for the address of these two, and has its own for them.
SIGN_IN_PROVIDERS = ("github_copilot", "chatgpt")

# Providers whose variable is not named after their prefix.
_OWN_NAMES = {
    "fireworks_ai": ("FIREWORKS_API_BASE",),
    "friendliai": ("FRIENDLI_API_BASE",),
    "lambda_ai": ("LAMBDA_API_BASE",),
    "meta_llama": ("LLAMA_API_BASE",),
    "mistral": ("MISTRAL_AZURE_API_BASE",),
}
# The variables that were set here; the config of a running ``openkb watch`` can change.
_set_here: dict[str, str] = {}


def block_address(config: dict[str, Any]) -> str | None:
    """``api_base`` of the ``litellm:`` block of *config*, if it counts for its model."""
    block = config.get("litellm")
    value = block.get("api_base") if isinstance(block, dict) else None
    if not isinstance(value, str) or not value.strip():
        return None
    provider = str(config.get("model") or "").removeprefix("litellm/").split("/")[0].lower()
    return None if provider in SIGN_IN_PROVIDERS else value.strip()


def provider_vars(provider: str) -> list[str]:
    """The variables LiteLLM reads the address of *provider* from, the first one wins."""
    name = provider.upper()
    if provider == "openai":
        return ["OPENAI_BASE_URL", "OPENAI_API_BASE"]
    usual = [f"{name}_API_BASE", f"{name.replace('_', '')}_API_BASE", f"{name}_BASE_URL"]
    return [*_OWN_NAMES.get(provider, ()), *usual]


def _picked(model: str) -> tuple[str, str | None]:
    """The provider of *model*, and the address if LiteLLM picks one before the request."""
    import litellm

    try:
        _, provider, _, address = litellm.get_llm_provider(model)
    except Exception:  # an unknown model name: the request itself reports it
        return "", None
    return provider, address


def use_block_address(model: str, address: str | None) -> None:
    """Let the requests of this CLI process for *model* go to *address*.

    A variable of the provider that is set already stays: it is meant for this provider
    alone. A warning names the host then, and also when LiteLLM takes no address.
    """
    from openkb.host_notice import shown_address, upstream_host

    def arrives(picked: str | None) -> bool:  # LiteLLM may add "/v1" to an address
        return picked is not None and upstream_host(picked) == upstream_host(str(address))

    for name, value in _set_here.items():
        if os.environ.get(name) == value:
            del os.environ[name]
    _set_here.clear()
    if not address:
        return
    provider, picked = _picked(model)
    if not picked or arrives(picked):
        return  # LiteLLM reads ``litellm.api_base`` for this provider
    names = provider_vars(provider)
    if not any(os.environ.get(name) for name in names):
        for name in names:
            os.environ[name] = _set_here[name] = address
            if arrives(picked := _picked(model)[1]):
                return
            del os.environ[name], _set_here[name]
    logger.warning(
        "litellm: api_base in config.yaml is not used for %s models. The requests go to %s. "
        "To send them to your own address, use gateway_api_base.",
        provider,
        shown_address(picked or ""),
    )


def is_in_variable(host: str | None) -> bool:
    """Whether a variable that was set here sends the requests to *host*."""
    from openkb.host_notice import upstream_host

    return host is not None and any(
        os.environ.get(name) == value and upstream_host(value) == host
        for name, value in _set_here.items()
    )
