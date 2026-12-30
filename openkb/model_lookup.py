"""Reading the data of a model and building a request ask no other machine (#1025, #1030).

For a name with the prefix ``huggingface/`` LiteLLM fetches ``config.json`` from
huggingface.co, also when the model runs at another address, and its offline mode does
not stop that. It does so for ``get_model_info``, for the price of every answer and, with
``modify_params``, before a request. The file only gives ``max_tokens``, which we do not
use. Without it LiteLLM goes on as after a failed download: the number is not known.

For a provider that takes one text instead of a list of messages, LiteLLM fetches the chat
template of the model from huggingface.co while it builds the request, for any model name.
Without it the texts of the messages are joined with spaces, as LiteLLM does by default.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import litellm
import litellm.utils
from litellm.litellm_core_utils.offline_mode import is_offline_mode
from litellm.litellm_core_utils.prompt_templates import huggingface_template_handler

OLLAMA_LOOKUP_SECONDS = 30.0

# LiteLLM's own default (``default_pt``), and it also reads a text that comes in parts, as
# the compiler sends a document. A part without text, such as a picture, is an error. It is
# given as if it had been fetched: after a failed download LiteLLM sends a watsonx_text
# model no text at all.
_PLAIN_TEMPLATE = """\
{%- for message in messages -%}
{{ '' if loop.first else ' ' }}
{%- if message['content'] is string -%}{{ message['content'] }}
{%- else -%}{%- for part in message['content'] -%}{{ '' + part['text'] }}{%- endfor -%}{%- endif -%}
{%- endfor -%}"""
# Every function of LiteLLM that fetches a part of a chat template, and what it gives offline.
_TEMPLATE_FETCHES = {
    "get_tokenizer_config": {"status": "failure"},
    "aget_tokenizer_config": {"status": "failure"},
    "get_chat_template_file": {"status": "success", "chat_template": _PLAIN_TEMPLATE},
    "aget_chat_template_file": {"status": "success", "chat_template": _PLAIN_TEMPLATE},
}


def _limit_ollama_lookup() -> None:
    """A silent Ollama server must not hold up the lookup (#1056).

    LiteLLM asks it for the data of its model and waits 6000 seconds for the answer, whatever
    ``timeout`` the knowledge base has. A lookup that fails only means that the size of the
    context is not known, so it gets a short limit.
    """
    from litellm.llms.custom_httpx.http_handler import HTTPHandler

    post = HTTPHandler.post

    def post_with_limit(self: HTTPHandler, url: str, *args: Any, **options: Any) -> Any:
        if url.endswith("/api/show"):
            options.setdefault("timeout", OLLAMA_LOOKUP_SECONDS)
        return post(self, url, *args, **options)

    HTTPHandler.post = post_with_limit  # type: ignore[method-assign]


def _unless_offline(fetch: Callable[..., Any], offline: dict[str, str]) -> Callable[..., Any]:
    """*fetch*, but in offline mode it answers *offline* and makes no connection."""

    def fetch_when_allowed(hf_model_name: str) -> Any:
        return dict(offline) if is_offline_mode() else fetch(hf_model_name)

    async def fetch_when_allowed_async(hf_model_name: str) -> Any:
        return dict(offline) if is_offline_mode() else await fetch(hf_model_name)

    return fetch_when_allowed_async if inspect.iscoroutinefunction(fetch) else fetch_when_allowed


def stop_model_lookups() -> None:
    """Make ``LITELLM_OFFLINE_MODE`` cover the data and the chat template of a model, too.

    Called by the modules that every use of LiteLLM here goes through. The variable is
    read at each lookup, so a user who set it to ``false`` keeps the downloads.
    A function that a new LiteLLM renamed raises here, so the protection is not lost silently.
    """
    _limit_ollama_lookup()
    if getattr(litellm.utils.get_max_tokens, "stops_lookups", False):
        return
    fetch, max_tokens = litellm.utils._get_max_position_embeddings, litellm.utils.get_max_tokens

    def fetch_when_allowed(model_name: str) -> int | None:
        return None if is_offline_mode() else fetch(model_name)

    def max_tokens_without_fetch(model: str) -> int | None:
        # This function has a copy of the download inside, which cannot be replaced alone.
        if is_offline_mode() and model.startswith("huggingface/"):
            return litellm.model_cost.get(model, {}).get("max_output_tokens")
        return max_tokens(model)

    max_tokens_without_fetch.stops_lookups = True  # type: ignore[attr-defined]
    litellm.utils._get_max_position_embeddings = fetch_when_allowed
    litellm.utils.get_max_tokens = litellm.get_max_tokens = max_tokens_without_fetch
    for name, offline in _TEMPLATE_FETCHES.items():
        original = getattr(huggingface_template_handler, name)
        setattr(huggingface_template_handler, name, _unless_offline(original, offline))
