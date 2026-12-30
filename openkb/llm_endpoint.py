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
``cli._setup_llm_key``, REST per request via ``config.LlmCredentialBundle``.
:func:`llm_route` turns it into the model name, address and key of a call.

One process, one order (#389). The two surfaces rank the same three layers
differently, and each keeps the order its users were promised:

* ``PROCESS_FIRST`` - the CLI: shell environment, then ``<kb>/.env``, then the
  global ``.env`` (README, ``examples/configuration/README.md``,
  ``cli._setup_llm_key``'s ``load_env_file``). A CLI process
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
from typing import TYPE_CHECKING, Any, Literal, NamedTuple
from urllib.parse import urlsplit

import click

from openkb.host_notice import announce_host, upstream_host

if TYPE_CHECKING:
    from openkb.config import LlmCredentialBundle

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


def env_layers(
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
    kb_values, global_values = env_layers(kb_dir)
    if precedence == PROCESS_FIRST:
        return os.environ.get(key) or kb_values.get(key) or global_values.get(key) or None
    return kb_values.get(key) or os.environ.get(key) or global_values.get(key) or None


class GatewayConfigError(click.ClickException):
    """``gateway_api_base`` in a KB's config cannot be used as written."""


def configured_gateway_api_base(kb_dir: Path | None, *, announce: bool = True) -> str | None:
    """The upstream the KB's own ``config.yaml`` names in ``gateway_api_base`` (#423).

    It declares an OpenAI-compatible gateway in front of every model of that
    KB, so it wins over the environment and over the per-provider variables.
    A value that cannot work raises :class:`GatewayConfigError`: falling back
    would send the gateway's key to the default provider. The host is logged
    once per process, because the key goes there; with *announce* off the caller does it.
    """
    if kb_dir is None:
        return None
    from openkb.config import resolve_effective_config

    config = resolve_effective_config(kb_dir)[0]
    value = config.get("gateway_api_base")
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    from openkb.url_ingest import has_login

    # REST shows these texts too, so they name no folder of the server.
    if isinstance(value, str) and has_login(value):
        raise GatewayConfigError(
            "gateway_api_base in .openkb/config.yaml must not hold a user name or a password "
            "(https://user:password@host/...). Write the address without them and put "
            "the key of the gateway into LLM_API_KEY in the .env file."
        )
    host = upstream_host(value.strip()) if isinstance(value, str) else None
    if host is None:
        raise GatewayConfigError(
            "gateway_api_base in .openkb/config.yaml must be an http:// or https:// URL."
        )
    base = value.strip()
    if announce and announce_host(kb_dir, base, "gateway_api_base in config.yaml"):
        warn_ignored_addresses(kb_dir, base)
    return base


def warn_ignored_addresses(kb_dir: Path, gateway: str) -> None:
    """Name the address variables that *gateway* takes the place of."""
    for name in (_GENERIC_VAR, _OLLAMA_VAR):
        other = resolve_env_value(name, kb_dir)
        if other and other != gateway:
            logger.warning("%s is ignored: gateway_api_base in config.yaml takes its place.", name)


def address_vars(model: str) -> tuple[str, ...]:
    """The variables that name the address of *model*, the first one wins.

    ``OLLAMA_API_BASE`` must never reroute another provider (#243).
    """
    from openkb.agent.ollama_adapter import is_ollama_backend

    return (_OLLAMA_VAR, _GENERIC_VAR) if is_ollama_backend(model) else (_GENERIC_VAR,)


def resolve_llm_endpoint(
    kb_dir: Path | None = None,
    *,
    model: str | None = None,
    precedence: Precedence = KB_FIRST,
) -> str | None:
    """Resolve the LLM endpoint (``api_base``) without touching global state.

    A KB with ``gateway_api_base`` in its config uses exactly that (see
    :func:`configured_gateway_api_base`). Otherwise:

    ``api_base`` in the ``litellm:`` block of the KB comes next (#1075).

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
    from openkb.block_address import block_address
    from openkb.config import resolve_effective_config
    from openkb.local_server import detect_local_api_base_if_allowed

    configured = configured_gateway_api_base(kb_dir)
    if configured:
        return configured

    if kb_dir is not None:
        config = resolve_effective_config(kb_dir)[0]
        if address := block_address(config):
            return address
        model = model or str(config.get("model") or "")

    for var in address_vars(model or ""):
        value = resolve_env_value(var, kb_dir, precedence=precedence)
        if value:
            return value

    # Any key marks a deliberate cloud/gateway setup — never probe over it.
    if resolve_env_value("LLM_API_KEY", kb_dir, precedence=precedence):
        return None

    kb_values, global_values = env_layers(kb_dir)
    return detect_local_api_base_if_allowed(
        model=model,
        autodetect=resolve_env_value("OPENKB_LOCAL_AUTODETECT", kb_dir, precedence=precedence),
        env_sources=(kb_values, os.environ, global_values),
    )


# --- Where one request goes (#423) ---
#
# The settings above become the arguments of a call here. Every place that calls
# a model asks ``llm_route`` (or ``request_model`` for the name alone): compile,
# query, chat, lint, skills and decks, the watcher and the PageIndex calls, on
# the command line and over REST.
#
# A knowledge base with ``gateway_api_base`` in its ``config.yaml`` is behind a gateway
# that speaks the OpenAI protocol. LiteLLM picks the protocol, and for some
# providers also the host, from the prefix of the model name. So a request for a
# gateway always gets the prefix ``openai/``; any other prefix is a part of the
# name the gateway routes on.

_OPENAI = "openai/"


class LlmRoute(NamedTuple):
    model: str
    api_base: str | None = None
    api_key: str | None = None
    # More arguments the request must have, see ``pinned_args``.
    extra: dict[str, Any] | None = None


# The gateway of a CLI process, which serves one knowledge base. REST requests
# carry theirs in the credential bundle.
_process_gateway: str | None = None
_GATEWAY_VARS = ("OPENAI_BASE_URL", "OPENAI_API_BASE", "OLLAMA_API_BASE")
# What the gateway took the place of; the key ``None`` holds ``litellm.api_base``.
_replaced: dict[str | None, str | None] = {}

# LiteLLM can send a request elsewhere than to the address it was given (#944):
# this switch sends all of them to LITELLM_PROXY_API_BASE, whatever the model.
_PROXY_SWITCH = "USE_LITELLM_PROXY"
# The keys of the ``litellm:`` block that do such a thing, with the value for "off":
# the same switch, other models to try after an error, other models for a name.
_REROUTES: dict[str, Any] = {
    "use_litellm_proxy": False,
    "model_fallbacks": None,
    "model_alias_map": {},
}
# Their values, and the switch, from before the gateway.
_reroutes_before: dict[str, Any] = {}
_ignored: set[tuple[Path | None, str]] = set()


def _say_ignored(kb_dir: Path | None, name: str) -> None:
    """Log once per run and knowledge base that the gateway wins over *name*."""
    if (kb_dir, name) not in _ignored:
        _ignored.add((kb_dir, name))
        logger.warning("%s is ignored: gateway_api_base in config.yaml takes its place.", name)


def _proxy_switch_is_on() -> bool:
    import litellm

    return litellm.LiteLLMProxyChatConfig.should_use_litellm_proxy_by_default()


def switch_off_reroutes(kb_dir: Path | None, settings: dict[str, Any]) -> None:
    """Let nothing in LiteLLM lead past the gateway of this CLI process.

    *settings* is the ``litellm:`` block of the config, before it is applied: what
    would send a request to another host is taken out of it. ``use_gateway(None)``
    puts back what the process had. The API server must never get here, see there.
    """
    import litellm

    settings.pop("api_base", None)
    for key in _REROUTES:
        if settings.pop(key, None):
            _say_ignored(kb_dir, f"litellm: {key}")
    if not _reroutes_before:
        if _proxy_switch_is_on() and not litellm.use_litellm_proxy:
            _say_ignored(kb_dir, _PROXY_SWITCH)
        _reroutes_before.update({key: getattr(litellm, key) for key in _REROUTES})
        _reroutes_before[_PROXY_SWITCH] = os.environ.get(_PROXY_SWITCH)
    for key, off in _REROUTES.items():
        setattr(litellm, key, off)
    # Not deleted: the next look into the .env file would bring it back.
    os.environ[_PROXY_SWITCH] = "false"


def _restore_reroutes() -> None:
    import litellm

    if _reroutes_before:
        switch = _reroutes_before.pop(_PROXY_SWITCH)
        if switch is None:
            os.environ.pop(_PROXY_SWITCH, None)
        else:
            os.environ[_PROXY_SWITCH] = switch
        for key, value in _reroutes_before.items():
            setattr(litellm, key, value)
        _reroutes_before.clear()


def say_switch_ignored(kb_dir: Path) -> None:
    """The notice of a REST request, whose gateway wins over the switch of the server."""
    if _proxy_switch_is_on():
        _say_ignored(kb_dir, _PROXY_SWITCH)


def pinned_args(bundle: LlmCredentialBundle | None, model: str = "") -> dict[str, Any]:
    """What keeps a REST request at its address while the proxy switch of the server is on.

    The switch counts for all knowledge bases of the server, so it stays on, and each
    request to a gateway needs these arguments besides its address and the name of
    :func:`sent_model`. The same for another address that the knowledge base brings,
    in its ``litellm:`` block or its ``.env`` (#1089), and then also without the switch
    for a *model* with ``litellm_proxy/``. For all others they are empty.

    - ``api_key``: a request without a key would carry LITELLM_PROXY_API_KEY, which is
      for another host.
    - ``_skip_responses_api_bridge``: LiteLLM moves some models (``gpt-5.4-pro``) to its
      Responses API. There it looks up the address again, without the one of the request,
      and takes LITELLM_PROXY_API_BASE. The chat path keeps the address.
    """
    from openkb.block_address import KEEP_ADDRESS, provider_of

    if bundle is None:
        return {}
    if not _proxy_switch_is_on():
        if bundle.gateway is True or provider_of(model) != "litellm_proxy":
            return {}
    if bundle.gateway is True:
        api_key = bundle.api_key or os.environ.get("OPENAI_API_KEY") or "no-key"
        return {"api_key": api_key, **KEEP_ADDRESS}
    if not bundle.base_url or _server_part(bundle.base_url) in _addresses_of_the_server():
        return {}
    return {**KEEP_ADDRESS, **({} if bundle.api_key else {"api_key": "no-key"})}


def _server_part(address: str) -> tuple[str, str | None, int | None]:
    """Scheme, host and port: a key for one path of a server may go to all of them."""
    try:
        url = urlsplit(address.strip())
        port = url.port or {"http": 80, "https": 443}.get(url.scheme)
        return url.scheme, url.hostname, port
    except ValueError:
        return address, None, None


def _addresses_of_the_server() -> set[tuple[str, str | None, int | None]]:
    """The addresses its owner has set. The keys of the server may go there."""
    names = ("LITELLM_PROXY_API_BASE", _GENERIC_VAR, _OLLAMA_VAR)
    global_values = env_layers(None)[1]
    values = [source.get(name) for name in names for source in (os.environ, global_values)]
    return {_server_part(value) for value in values if value}


def use_gateway(api_base: str | None) -> None:
    """Make *api_base* the only LLM host of this CLI process.

    ``None`` puts back what was there before. A running ``openkb watch`` reads
    the config for every file, so ``gateway_api_base`` can go away or change.

    Agents name their model by a string, so LiteLLM finds the address in the
    process state. ``litellm.api_base`` comes before every variable, and before
    a value from the ``litellm:`` block of the config. The API server must never
    get here: it serves many knowledge bases, and a request carries its gateway
    in the credential bundle (#909).
    """
    global _process_gateway
    import litellm

    if not api_base:
        _restore_reroutes()
    if api_base:
        # No moment without a gateway in between: a chat asks questions while a
        # document is being added, and each added document comes here again.
        if _process_gateway is None:
            _replaced[None] = litellm.api_base
            _replaced.update({name: os.environ.get(name) for name in _GATEWAY_VARS})
        litellm.api_base = _process_gateway = api_base
        os.environ.update(dict.fromkeys(_GATEWAY_VARS, api_base))
    elif _process_gateway is not None:
        if litellm.api_base == _process_gateway:
            litellm.api_base = _replaced[None]
        for name in _GATEWAY_VARS:
            if os.environ.get(name) != _process_gateway:
                continue  # set by somebody else since
            before = _replaced[name]
            if before is None:
                del os.environ[name]
            else:
                os.environ[name] = before
        _process_gateway = None


def gateway_model(model: str) -> str:
    """*model* as LiteLLM needs it to send the name to a gateway unchanged.

    ``openai/<name>`` sends ``<name>``. Any other name is sent in full, also a
    bare one and one that starts with a provider. ``ollama_chat/`` is only
    LiteLLM's second spelling of ``ollama/`` and the CLI writes it itself, so
    both reach the gateway as ``ollama/``.
    """
    name = model.strip().removeprefix("litellm/")
    if name.startswith(_OPENAI):
        return name
    if name.startswith("ollama_chat/"):
        name = "ollama/" + name.removeprefix("ollama_chat/")
    return _OPENAI + name


def request_model(model: str, bundle: LlmCredentialBundle | None = None) -> str:
    """The model name of :func:`llm_route`, for places that need only the name."""
    behind_gateway = _process_gateway is not None if bundle is None else bundle.gateway is True
    return gateway_model(model) if behind_gateway else model


def sent_model(model: str, bundle: LlmCredentialBundle | None = None) -> str:
    """:func:`request_model` for a request that carries :func:`pinned_args`.

    With the proxy switch LiteLLM sends ``openai/`` as a part of the name.
    ``litellm_proxy/`` in front is the one prefix that it removes then, and the
    protocol is the same (#944).
    """
    model = request_model(model, bundle)
    if bundle is not None and bundle.gateway is True and pinned_args(bundle):
        return "litellm_proxy/" + model.removeprefix(_OPENAI)
    return model


def llm_route(model: str, bundle: LlmCredentialBundle | None = None) -> LlmRoute:
    """The one decision where a request for *model* goes and with which key.

    *bundle* is the one of a REST request; without it this is a CLI process.
    An ``api_base`` or ``api_key`` of ``None`` leaves the choice to LiteLLM. The
    key of a CLI process is always left to it: ``cli._setup_llm_key`` has set it.
    """
    model = sent_model(model, bundle)
    if bundle is not None:
        extra = pinned_args(bundle, model)
        api_key = extra.pop("api_key", bundle.api_key)
        return LlmRoute(model, bundle.base_url, api_key, extra or None)
    if _process_gateway is not None:
        return LlmRoute(model, _process_gateway)

    from openkb.agent.ollama_adapter import is_ollama_backend
    from openkb.block_address import process_address, process_extra

    if address := process_address():
        return LlmRoute(model, address, extra=process_extra() or None)
    if not is_ollama_backend(model):
        return LlmRoute(model)
    # The ollama_chat provider of LiteLLM does not read OPENAI_API_BASE, so the
    # endpoint is passed explicitly, for Ollama models only: another provider
    # would be sent to the wrong host (#243). The order is the one of the CLI,
    # over the environment that ``cli._setup_llm_key`` has filled (#389).
    return LlmRoute(model, resolve_llm_endpoint(model=model, precedence=PROCESS_FIRST))
