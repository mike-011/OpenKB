"""Refuse agent requests whose tools would not reach the model (#1036).

Questions, chat and the semantic lint read the wiki through tools. LiteLLM drops
the tools for some providers when drop_params is on, and always for replicate/
and custom/. The model would then answer without the wiki.
"""

from __future__ import annotations

import functools
from typing import Any

import litellm
from agents.extensions.models.litellm_model import LitellmModel
from litellm.litellm_core_utils.core_helpers import drops_unsupported_params

# These providers list tools as supported, but their requests never carry them.
_NEVER_SEND_TOOLS = {"replicate", "custom"}
# LiteLLM writes the tools of this legacy provider into the prompt.
_TOOLS_IN_PROMPT = {"ollama"}


class ToolsNotSupported(ValueError):
    """A refusal whose fixed text is safe to show to an API client."""

    def __init__(self, provider: str) -> None:
        self.public_text = (
            f"The provider {provider}/ does not pass the tools of OpenKB CE to this model, "
            "so the model could not read the wiki. Choose a model that supports tools. "
            "Adding documents still works with this model."
        )
        super().__init__(self.public_text)


def refuse_without_tools(model: str, model_settings: Any) -> None:
    extra = getattr(model_settings, "extra_args", None) or {}
    try:
        aliases = litellm.model_alias_map or {}
        if model in aliases:
            model = aliases[model]
        name, provider, _, _ = litellm.get_llm_provider(
            model=model,
            custom_llm_provider=extra.get("custom_llm_provider"),
            api_base=extra.get("api_base", extra.get("base_url")),
            address=getattr(model_settings, "model_address", None),
        )
        if provider in _TOOLS_IN_PROMPT:
            return
        refused = provider in _NEVER_SEND_TOOLS
        if not refused and drops_unsupported_params(extra.get("drop_params")):
            if extra.get("base_model"):
                supported = litellm.get_supported_openai_params(
                    model=name, custom_llm_provider=provider, base_model=extra["base_model"]
                )
            else:
                supported = litellm.get_supported_openai_params(
                    model=name, custom_llm_provider=provider
                )
            refused = supported is not None and "tools" not in supported
    except Exception:
        # An unknown model fails in the request itself, with the message of LiteLLM.
        return
    if refused:
        raise ToolsNotSupported(provider)


def install_tool_guard() -> None:
    original = LitellmModel._fetch_response
    if getattr(original, "refuses_missing_tools", False):
        return

    @functools.wraps(original)
    async def fetch_response(
        self: Any,
        system_instructions: Any,
        input: Any,
        model_settings: Any,
        tools: Any,
        output_schema: Any,
        handoffs: Any,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        if tools or handoffs:
            refuse_without_tools(self.model, model_settings)
        return await original(
            self,
            system_instructions,
            input,
            model_settings,
            tools,
            output_schema,
            handoffs,
            *args,
            **kwargs,
        )

    fetch_response.refuses_missing_tools = True  # type: ignore[attr-defined]
    LitellmModel._fetch_response = fetch_response  # type: ignore[method-assign]


install_tool_guard()
