"""Context-window handling seam of the wiki compiler.

Knows where to look a model's input window up and how much headroom to
reserve, and decides — before a request is ever sent — whether a prompt is
already doomed to fail with ``ContextWindowExceededError``. Extracted from
``openkb/agent/compiler.py`` (issue #225).
"""

from __future__ import annotations

import litellm

# Reserved headroom (completion + rough token-counting slack) subtracted from
# a model's context window before comparing it to the prompt's token count —
# a prompt that just barely fits leaves no room for the model to respond.
_CONTEXT_WINDOW_HEADROOM_TOKENS = 4096


def _max_input_tokens(model: str) -> int | None:
    """Best-effort context-window lookup for ``model``; ``None`` if unknown.

    Used only to skip a call that's already known to be doomed before it's
    even sent — never to second-guess a model litellm/the provider doesn't
    also recognize, so an unmapped model just disables the preflight check.
    """
    try:
        max_input_tokens = litellm.get_model_info(model).get("max_input_tokens")
    except Exception:
        return None
    return int(max_input_tokens) if isinstance(max_input_tokens, int | float) else None


def prompt_exceeds_context_window(model: str, messages: list[dict]) -> str | None:
    """Return the skip reason when ``messages`` cannot fit ``model``; else None.

    Best-effort preflight: an unrecognized model yields ``None`` (the check is
    disabled, never a guess — see :func:`_max_input_tokens`), and the
    comparison keeps the completion headroom reserved. The returned string is
    the human-readable reason callers log and write into the "unprocessable"
    stub, so the wording lives in one place.
    """
    max_input_tokens = _max_input_tokens(model)
    if max_input_tokens is None:
        return None
    prompt_tokens = litellm.token_counter(model=model, messages=messages)
    if prompt_tokens > max_input_tokens - _CONTEXT_WINDOW_HEADROOM_TOKENS:
        return f"{prompt_tokens} tokens > {model}'s {max_input_tokens}-token context window"
    return None
