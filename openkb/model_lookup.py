"""Reading the data of a model asks no other machine (#1025).

For a name with the prefix ``huggingface/`` LiteLLM fetches ``config.json`` from
huggingface.co, also when the model runs at another address, and its offline mode does
not stop that. It does so for ``get_model_info``, for the price of every answer and, with
``modify_params``, before a request. The file only gives ``max_tokens``, which we do not
use. Without it LiteLLM goes on as after a failed download: the number is not known.
"""

from __future__ import annotations

import litellm
import litellm.utils
from litellm.litellm_core_utils.offline_mode import is_offline_mode


def stop_model_lookups() -> None:
    """Make ``LITELLM_OFFLINE_MODE`` cover the data of ``huggingface/`` models, too.

    Called by the modules that every use of LiteLLM here goes through. The variable is
    read at each lookup, so a user who set it to ``false`` keeps the download.
    """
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
