"""Say once where a knowledge base sends its model requests (#932, decision in #903).

The settings of a knowledge base may name the host that gets the documents, the
questions and the key. That is by design: a gateway is a proxy for model
requests. So nothing here asks, waits or refuses. One warning per run and
knowledge base names the host, and the request follows at once.

Only what the folder of the knowledge base brings is reported: ``config.yaml``
and its ``.env``. An address from the shell, from the global ``.env`` or from
the environment of the API server is the user's own setting.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_announced: set[tuple[Path, str]] = set()
_lock = Lock()
# What the ``.env`` of a knowledge base put into the environment of this CLI process.
_from_kb_env: dict[tuple[Path, str], str] = {}

# LiteLLM asks these two for a sign-in when it is asked for their address, and it
# does not use ``litellm.api_base`` for them.
_SIGN_IN_PROVIDERS = ("github_copilot", "chatgpt")


def upstream_host(value: str) -> str | None:
    """``host[:port]`` of an http(s) URL, or ``None`` when *value* is not one."""
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:  # an unclosed IPv6 bracket, a port that is no number
        return None
    if url.scheme not in ("http", "https") or not host:
        return None
    return host if port is None else f"{host}:{port}"


def _shown_host(address: str) -> str | None:
    """The host of *address* for a message; ``None`` when it could be a part of a login."""
    host = upstream_host(address)
    if host is None or not host.isprintable():
        return None
    # "/" in a password ends the host early: https://user:12/34@host names "user:12".
    url = urlsplit(address)
    rest = url.path + url.query + url.fragment
    return None if any(sign in rest for sign in "@\uff20\ufe6b") else host


def announce_host(kb_dir: Path, address: str, source: str) -> bool:
    """Log the host of *address* once per run and knowledge base; True when it was logged.

    The host only: a login, the path and the query part may hold a secret.
    """
    host = _shown_host(address.strip())
    key = (kb_dir, host or source)
    with _lock:
        if key in _announced:
            return False
        _announced.add(key)
    shown = host or "an address that is not a plain http(s) URL"
    logger.warning("LLM requests of %s go to %s (%s).", kb_dir, shown, source)
    return True


def remember_kb_env(kb_dir: Path, before: set[str]) -> None:
    """Note what the ``.env`` of *kb_dir* has added to the environment names *before*."""
    for name in set(os.environ) - before:
        _from_kb_env[kb_dir, name] = os.environ[name]


def announce_process_host(kb_dir: Path, model: str) -> None:
    """The notice of a CLI process, after ``cli._setup_llm_key`` has applied the settings.

    A gateway (``gateway_api_base``) has its own notice, see ``llm_endpoint``.
    """
    found = _process_address(kb_dir, model)
    if found is not None:
        announce_host(kb_dir, *found)


def _process_address(kb_dir: Path, model: str) -> tuple[str, str] | None:
    """The address LiteLLM will use and its source, when the knowledge base brought it."""
    import litellm

    from openkb.agent.ollama_adapter import is_ollama_backend
    from openkb.llm_endpoint import address_vars

    provider, picked = model.split("/")[0].lower(), None
    if is_ollama_backend(model):
        names = list(address_vars(model))
    elif provider in _SIGN_IN_PROVIDERS:
        names = [f"{provider.upper()}_API_BASE"]
    else:
        try:
            _, provider, _, picked = litellm.get_llm_provider(model)
        except Exception:  # an unknown model name: the request itself reports it
            return None
        names = _provider_vars(provider)

    if picked:
        # For some providers (Mistral, Groq) LiteLLM has picked the address by now, from
        # a variable or its own default, and ``litellm.api_base`` is not used.
        host, prefix = upstream_host(picked), f"{provider.upper()}_"
        same = [n for n in sorted(os.environ) if n.startswith(prefix)]
        same = [n for n in same if host and upstream_host(os.environ[n]) == host]
        names = sorted(same, key=lambda name: _is_own(kb_dir, name))
    elif provider not in _SIGN_IN_PROVIDERS:
        for key in (f"{provider}_api_base", "api_base"):
            value = getattr(litellm, key, None)
            if isinstance(value, str) and value.strip():  # only the config sets it
                return value, f"litellm: {key} in config.yaml"
    for name in names:
        value = os.environ.get(name)
        if value:
            # A variable of the user wins over the file and is no news to them.
            return (value, f"{name} in .env") if _is_own(kb_dir, name) else None
    return None


def _is_own(kb_dir: Path, name: str) -> bool:
    """Whether the variable has its value from the ``.env`` of *kb_dir*."""
    value = os.environ.get(name)
    return value is not None and _from_kb_env.get((kb_dir, name)) == value


def _provider_vars(provider: str) -> list[str]:
    """The variables LiteLLM reads the address of *provider* from, the first one wins."""
    name = provider.upper()
    if provider == "openai":
        return ["OPENAI_BASE_URL", "OPENAI_API_BASE"]
    return [f"{name}_API_BASE", f"{name.replace('_', '')}_API_BASE", f"{name}_BASE_URL"]


def announce_request_host(kb_dir: Path) -> None:
    """The notice for a request that carries its address (REST, and PageIndex on the CLI).

    The ``.env`` of the knowledge base comes first there. The ``litellm:`` block
    is not used for such a request, so it is not reported.
    """
    from openkb.config import resolve_effective_config
    from openkb.llm_endpoint import address_vars, env_layers, resolve_env_value

    own = env_layers(kb_dir)[0]
    model = str(resolve_effective_config(kb_dir)[0].get("model") or "")
    for name in address_vars(model):
        value = own.get(name)
        if value:
            announce_host(kb_dir, value, f"{name} in .env")
            return
        if resolve_env_value(name, kb_dir):
            return
