"""One pure resolver for the LLM endpoint (``api_base``) — #222.

Before this module the endpoint was decided in five places:
``cli._setup_llm_key``'s ``.env`` loading, ``config.resolve_credential_bundle``,
import-time code in ``agent.ollama_adapter``, the adapter's
``_ensure_ollama_settings``, and inline env reads in ``agent.compiler._llm_call``
/ ``_llm_call_async``. Each carried its own precedence, and two of them mutated
``os.environ`` / the ``litellm`` module — one at *import* time — so the answer
depended on import order and leaked across the multi-KB REST server's
concurrent requests.

:func:`resolve_llm_endpoint` is now the single decision point. It is pure —
``os.environ`` and ``litellm`` are never written — and callers apply the answer
explicitly where it belongs: the CLI (a single-KB process) in
``cli._setup_llm_key``, REST per request via ``config.LlmCredentialBundle``, and
bare LLM calls via the ``api_base`` kwarg in ``agent.compiler``.

``openkb.config`` and ``openkb.local_server`` are imported lazily (inside the
functions) to keep this module import-cycle free and monkeypatchable in tests.
"""

from __future__ import annotations

import os
from pathlib import Path

# Endpoint env vars consulted, in order of precedence. OPENAI_API_BASE is the
# documented name (README, examples); OLLAMA_API_BASE is honored as a fallback
# so an Ollama-only setup reaches every caller identically (#222).
_ENDPOINT_VARS = ("OPENAI_API_BASE", "OLLAMA_API_BASE")


def _env_layers(
    kb_dir: Path | None,
) -> tuple[dict[str, str | None], dict[str, str | None]]:
    """Load the KB-local and global ``.env`` layers (a missing file is empty)."""
    from dotenv import dotenv_values

    kb_values: dict[str, str | None] = {}
    if kb_dir is not None:
        kb_env = kb_dir / ".env"
        if kb_env.exists():
            kb_values = dict(dotenv_values(str(kb_env)))

    # GLOBAL_CONFIG_DIR is read through the module object (not imported by
    # name) because tests monkeypatch openkb.config.GLOBAL_CONFIG_DIR per test.
    from openkb import config as _config_module

    global_values: dict[str, str | None] = {}
    global_env = _config_module.GLOBAL_CONFIG_DIR / ".env"
    if global_env.exists():
        global_values = dict(dotenv_values(str(global_env)))
    return kb_values, global_values


def resolve_env_value(key: str, kb_dir: Path | None = None) -> str | None:
    """Resolve one LLM env value with the shared per-KB precedence.

    The KB's own ``.env`` first, then the process environment, then the global
    ``~/.config/openkb/.env``; empty values are treated as unset so they fall
    through to the next layer. Pure — nothing is written.
    """
    kb_values, global_values = _env_layers(kb_dir)
    return kb_values.get(key) or os.environ.get(key) or global_values.get(key) or None


def resolve_llm_endpoint(kb_dir: Path | None = None, *, model: str | None = None) -> str | None:
    """Resolve the LLM endpoint (``api_base``) without touching global state.

    ``model`` defaults to the KB's effective model. ``OPENAI_API_BASE`` wins
    over ``OLLAMA_API_BASE``, which counts for Ollama models only (#243: it must
    never reroute another provider). Each is resolved with
    :func:`resolve_env_value`'s layer precedence. Last resort (#49): when
    neither a base nor an ``LLM_API_KEY`` is configured anywhere, probe once
    per process for a local LLM server, under the #238 gate
    (:func:`openkb.local_server.detect_local_api_base_if_allowed`).

    Returns ``None`` when no endpoint is configured and no local server
    answers — the caller then leaves the decision to LiteLLM's defaults.
    """
    from openkb.agent.ollama_adapter import is_ollama_backend
    from openkb.config import resolve_effective_config
    from openkb.local_server import detect_local_api_base_if_allowed

    if model is None and kb_dir is not None:
        model = str(resolve_effective_config(kb_dir)[0].get("model") or "")

    for var in _ENDPOINT_VARS:
        if var == "OLLAMA_API_BASE" and not is_ollama_backend(model or ""):
            continue
        value = resolve_env_value(var, kb_dir)
        if value:
            return value

    # Any key marks a deliberate cloud/gateway setup — never probe over it.
    if resolve_env_value("LLM_API_KEY", kb_dir):
        return None

    kb_values, global_values = _env_layers(kb_dir)
    return detect_local_api_base_if_allowed(
        model=model,
        autodetect=resolve_env_value("OPENKB_LOCAL_AUTODETECT", kb_dir),
        env_sources=(kb_values, os.environ, global_values),
    )
