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
from urllib.parse import urlsplit

import click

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


class GatewayConfigError(click.ClickException):
    """``api_base`` in a KB's config cannot be used as written."""


_announced: set[tuple[Path, str]] = set()


def configured_api_base(kb_dir: Path | None) -> str | None:
    """The upstream the KB's own ``config.yaml`` names in ``api_base`` (#423).

    It declares an OpenAI-compatible gateway in front of every model of that
    KB, so it wins over the environment and over the per-provider variables.
    A value that cannot work raises :class:`GatewayConfigError`: falling back
    would send the gateway's key to the default provider. The host is logged
    once per process, because the key goes there.
    """
    if kb_dir is None:
        return None
    from openkb.config import resolve_effective_config

    config = resolve_effective_config(kb_dir)[0]
    value = config.get("api_base")
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    host = _upstream_host(value.strip()) if isinstance(value, str) else None
    if host is None:
        raise GatewayConfigError(
            f"api_base in {kb_dir / '.openkb' / 'config.yaml'} must be an http:// or https:// URL."
        )
    _check_model_name(str(config.get("model") or ""))
    base = value.strip()
    if (kb_dir, base) not in _announced:
        _announced.add((kb_dir, base))
        # Host only: the URL may carry credentials.
        logger.warning("LLM requests of %s go to %s (api_base in config.yaml).", kb_dir, host)
        for name in (_GENERIC_VAR, _OLLAMA_VAR):
            other = resolve_env_value(name, kb_dir)
            if other and other != base:
                logger.warning("%s is ignored: api_base in config.yaml takes its place.", name)
    return base


def _upstream_host(value: str) -> str | None:
    """``host[:port]`` of an http(s) URL, or ``None`` when *value* is not one."""
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:  # an unclosed IPv6 bracket, a port that is no number
        return None
    if url.scheme not in ("http", "https") or not host:
        return None
    return host if port is None else f"{host}:{port}"


def _check_model_name(model: str) -> None:
    """Explain a bare gateway name before LiteLLM fails on it obscurely."""
    prefix, slash, _ = model.removeprefix("litellm/").partition("/")
    if not slash:
        return
    import litellm

    if prefix not in {str(getattr(p, "value", p)) for p in litellm.provider_list}:
        raise GatewayConfigError(
            f"Model '{model}' names no provider. Behind api_base write it as 'openai/{model}'."
        )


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
