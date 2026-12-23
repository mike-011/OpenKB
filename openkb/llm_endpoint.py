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

One process, one order (#389). The two surfaces rank the same three layers
differently, and each keeps the order its users were promised:

* ``PROCESS_FIRST`` - the CLI: shell environment, then ``<kb>/.env``, then the
  global ``.env`` (README, ``examples/configuration/README.md``,
  ``cli._setup_llm_key``'s ``load_dotenv(override=False)``). A CLI process
  serves one KB, so exporting a variable in the shell overrides that KB's file.
* ``KB_FIRST`` - a REST request (``config.resolve_credential_bundle``):
  ``<kb>/.env``, then the server's environment, then the global ``.env``. The
  server process is shared by every KB, so the KB's own file is the specific
  layer and the server environment the default.

Every call site inside one process must pass the same order - mixing them is
what sent one ``openkb add`` to two servers.

``openkb.config`` and ``openkb.local_server`` are imported lazily (inside the
functions) to keep this module import-cycle free and monkeypatchable in tests.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

Precedence = Literal["process", "kb"]
PROCESS_FIRST: Precedence = "process"  # CLI: shell > <kb>/.env > global .env
KB_FIRST: Precedence = "kb"  # REST bundle: <kb>/.env > process env > global .env

# OPENAI_API_BASE is the documented name (README, examples). OLLAMA_API_BASE
# counts for Ollama models only (#243) and is consulted FIRST for them: it is
# the variable LiteLLM's own Ollama code reads, so an endpoint the resolver
# ranked below it would reach only some of the process's call sites (#389).
_GENERIC_VAR = "OPENAI_API_BASE"
_OLLAMA_VAR = "OLLAMA_API_BASE"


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


def resolve_env_value(
    key: str, kb_dir: Path | None = None, *, precedence: Precedence = KB_FIRST
) -> str | None:
    """Resolve one LLM env value from the three layers, in *precedence* order.

    ``KB_FIRST`` (default, the REST bundle): the KB's own ``.env``, then the
    process environment, then the global ``~/.config/openkb/.env``.
    ``PROCESS_FIRST`` (the CLI): the process environment, then the KB's
    ``.env``, then the global one. Empty values are treated as unset so they
    fall through to the next layer. Pure — nothing is written.
    """
    kb_values, global_values = _env_layers(kb_dir)
    if precedence == PROCESS_FIRST:
        return os.environ.get(key) or kb_values.get(key) or global_values.get(key) or None
    return kb_values.get(key) or os.environ.get(key) or global_values.get(key) or None


def configured_api_base(kb_dir: Path | None) -> str | None:
    """The upstream the KB's own ``config.yaml`` names in ``api_base`` (#423).

    It declares an OpenAI-compatible gateway in front of every model of that
    KB, so it wins over the environment and over the per-provider variables.
    """
    if kb_dir is None:
        return None
    from openkb.config import resolve_effective_config

    value = resolve_effective_config(kb_dir)[0].get("api_base")
    if value is None:
        return None
    if not isinstance(value, str):
        logger.warning("config: 'api_base' must be a URL string — ignoring it.")
        return None
    return value.strip() or None


def resolve_llm_endpoint(
    kb_dir: Path | None = None,
    *,
    model: str | None = None,
    precedence: Precedence = KB_FIRST,
) -> str | None:
    """Resolve the LLM endpoint (``api_base``) without touching global state.

    A KB with ``api_base`` in its config uses exactly that (see
    :func:`configured_api_base`). Otherwise:

    ``model`` defaults to the KB's effective model. For an Ollama model
    ``OLLAMA_API_BASE`` wins over ``OPENAI_API_BASE``; for every other model
    only ``OPENAI_API_BASE`` counts (#243: ``OLLAMA_API_BASE`` must never
    reroute another provider). Each is resolved with
    :func:`resolve_env_value` in *precedence* order - pass the one order of
    the calling process (see the module docstring). Last resort (#49): when
    neither a base nor an ``LLM_API_KEY`` is configured anywhere, probe once
    per process for a local LLM server, under the #238 gate
    (:func:`openkb.local_server.detect_local_api_base_if_allowed`).

    Returns ``None`` when no endpoint is configured and no local server
    answers — the caller then leaves the decision to LiteLLM's defaults.
    """
    from openkb.agent.ollama_adapter import is_ollama_backend
    from openkb.config import resolve_effective_config
    from openkb.local_server import detect_local_api_base_if_allowed

    configured = configured_api_base(kb_dir)
    if configured:
        return configured

    if model is None and kb_dir is not None:
        model = str(resolve_effective_config(kb_dir)[0].get("model") or "")

    ollama = is_ollama_backend(model or "")
    for var in (_OLLAMA_VAR, _GENERIC_VAR) if ollama else (_GENERIC_VAR,):
        value = resolve_env_value(var, kb_dir, precedence=precedence)
        if value:
            return value

    # Any key marks a deliberate cloud/gateway setup — never probe over it.
    if resolve_env_value("LLM_API_KEY", kb_dir, precedence=precedence):
        return None

    kb_values, global_values = _env_layers(kb_dir)
    return detect_local_api_base_if_allowed(
        model=model,
        autodetect=resolve_env_value("OPENKB_LOCAL_AUTODETECT", kb_dir, precedence=precedence),
        env_sources=(kb_values, os.environ, global_values),
    )
