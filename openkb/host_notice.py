"""Say once where a knowledge base sends its model requests (#932, #937, decision in #903).

The settings of a knowledge base may name the host that gets the documents, the
questions and the key. That is by design: a gateway is a proxy for model
requests. So nothing here asks, waits or refuses. One line per run and
knowledge base names the host, and the request follows at once. On the command
line the same line names a proxy, a switched-off certificate check and the loggers
that get copies of the texts (``openkb.logger_notice``).

Only what the folder of the knowledge base brings is reported: ``config.yaml``
and its ``.env``. An address from the shell, from the global ``.env`` or from
the environment of the API server is the user's own setting.
"""

from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path
from threading import Lock
from typing import NamedTuple
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

logger = logging.getLogger(__name__)

# The level for an address on this computer. The console shows WARNING and above, so
# INFO would hide the line; the label WARNING is too strong for a local Ollama (#937).
NOTICE = logging.WARNING + 1
logging.addLevelName(NOTICE, "NOTICE")

_announced: set[tuple[Path, str]] = set()
_lock = Lock()
# What the ``.env`` of a knowledge base put into the environment of this CLI process.
_from_kb_env: dict[tuple[Path, str], str] = {}

_WEB = ("http", "https")
_PROXY = (*_WEB, "socks4", "socks5", "socks5h")
_LONGEST_HOST = 64


class _Target(NamedTuple):
    """An address of model requests; without *source* it is not from the knowledge base."""

    address: str
    source: str | None = None


class _Way(NamedTuple):
    """What the knowledge base changes on the way to an address, as parts of the line."""

    proxy: str = ""
    check: str = ""
    reader: str = ""  # who can read the requests because of it
    local: bool = True  # nothing here leaves this computer


def upstream_host(value: str, schemes: tuple[str, ...] = _WEB) -> str | None:
    """``host[:port]`` of an http(s) URL, or ``None`` when *value* is not one."""
    try:
        url = urlsplit(value)
        host, port = url.hostname, url.port
    except ValueError:  # an unclosed IPv6 bracket, a port that is no number
        return None
    if url.scheme not in schemes or not host:
        return None
    if ":" in host:
        host = f"[{host}]"
    return host if port is None else f"{host}:{port}"


def _shown_host(address: str, schemes: tuple[str, ...] = _WEB) -> str | None:
    """The host of *address* for a message; ``None`` when it could be a part of a login."""
    host = upstream_host(address, schemes)
    if host is None or not host.isprintable():
        return None
    # "/" in a password ends the host early: https://user:12/34@host names "user:12".
    url = urlsplit(address)
    rest = url.path + url.query + url.fragment
    return None if any(sign in rest for sign in "@\uff20\ufe6b") else host


def _shorten(host: str) -> str:
    """A long host with its middle left out; its end says who owns it."""
    return host if len(host) <= _LONGEST_HOST else f"{host[:16]}...{host[-45:]}"


def is_local(address: str) -> bool:
    """Whether *address* names this computer."""
    try:
        host = urlsplit(address).hostname or ""
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:  # a name, or no address at all
        return False


def shown_address(address: str) -> str:
    """The host of *address* as the line names it, never a login."""
    host = _shown_host(address)
    return _shorten(host) if host else "an address that is not a plain http(s) URL"


def _target_text(target: _Target) -> str:
    return f"{shown_address(target.address)} ({target.source})"


def _is_news(keys: list[tuple[Path, str]]) -> bool:
    """Whether one of *keys* was not said in this run; all of them count as said now."""
    with _lock:
        new = not _announced.issuperset(keys)
        _announced.update(keys)
    return new


def _host_key(kb_dir: Path, target: _Target) -> tuple[Path, str]:
    return kb_dir, _shown_host(target.address) or str(target.source)


def announce_host(kb_dir: Path, address: str, source: str) -> bool:
    """Log the host of *address* once per run and knowledge base; True when it was logged.

    The host only: a login, the path and the query part may hold a secret.
    """
    return _announce(kb_dir, [_Target(address.strip(), source)])


def _announce(kb_dir: Path, targets: list[_Target], copies: tuple[str, bool] = ("", True)) -> bool:
    """One line for all *targets*, each with its own way; True when it was logged.

    An address of the user is not named, only what the knowledge base changes on the
    way to it. *copies* is what :func:`openkb.logger_notice.copies` says about loggers.
    A line that would say nothing new in this run is left out.
    """
    hosts: dict[_Way, dict[tuple[Path, str], str]] = {}  # the same way: said once
    of_user: set[_Way] = set()
    for target in targets:
        way = _way(kb_dir, target.address)
        named = hosts.setdefault(way, {})
        if target.source:
            named.setdefault(_host_key(kb_dir, target), _target_text(target))
        else:
            of_user.add(way)
    keys = [key for named in hosts.values() for key in named]
    keys += [(kb_dir, f"way: {way}") for way in hosts if way.proxy or way.check]
    if copies[0]:
        keys.append((kb_dir, copies[0]))
    if not keys or not _is_news(keys):
        return False
    parts, others = [], []
    for way, named in hosts.items():
        if named:
            parts.append(f"to {' and '.join(named.values())}{way.proxy}{way.check}{way.reader}")
            if way in of_user and (way.proxy or way.check):
                others.append("the same way")
        elif way.proxy or way.check:
            others.append(f"{way.proxy.strip() or 'out'}{way.check}{way.reader}")
    line = "; all others go ".join(["; ".join(parts), *others] if parts else others)
    line = f" go {line}" if line else ""
    if copies[0]:
        line += f"{';' if line else ':'} {copies[0]}"
    local = all(way.local for way in hosts) and copies[1]
    local = local and all(is_local(t.address) for t in targets if t.source)
    logger.log(NOTICE if local else logging.WARNING, "LLM requests of %s%s.", kb_dir, line)
    return True


def remember_kb_env(kb_dir: Path, before: set[str]) -> None:
    """Note what the ``.env`` of *kb_dir* has added to the environment names *before*."""
    for name in set(os.environ) - before:
        _from_kb_env[kb_dir, name] = os.environ[name]


def announce_process_host(kb_dir: Path, model: str, gateway: str | None = None) -> bool:
    """The line of a CLI process, once ``cli._setup_llm_key`` has applied the settings.

    It names the hosts, a proxy, a certificate check that is not the usual one and
    loggers that get copies, as far as the knowledge base brought them. True when it
    was logged.
    """
    from openkb.logger_notice import copies

    return _announce(kb_dir, _process_targets(kb_dir, model, gateway), copies(kb_dir))


def _process_targets(kb_dir: Path, model: str, gateway: str | None) -> list[_Target]:
    """Where the requests of this CLI process go, as LiteLLM routes them.

    A gateway gets all of them. Otherwise there is more than one address only with
    LiteLLM's switch ``USE_LITELLM_PROXY``: it sends each request without an address of
    its own to ``LITELLM_PROXY_API_BASE``. Those are the questions, the chat and the
    other agents. ``llm_route`` gives the compiler the address of an Ollama server, and
    that one stays.
    """
    if gateway:
        return [_Target(gateway, "gateway_api_base in config.yaml")]
    import litellm

    from openkb.agent.ollama_adapter import is_ollama_backend
    from openkb.block_address import process_address
    from openkb.llm_endpoint import address_vars

    switch = litellm.LiteLLMProxyChatConfig.should_use_litellm_proxy_by_default()
    proxy = _env_target(kb_dir, ["LITELLM_PROXY_API_BASE"])
    if address := process_address():
        # All of them, see ``KEEP_ADDRESS``.
        block = _Target(address, "litellm: api_base in config.yaml")
        return [block]
    if not switch:
        return [_direct_target(kb_dir, model)]
    switched = (
        proxy
        # Without it LiteLLM goes on as for an OpenAI model.
        or _env_target(kb_dir, _provider_vars("openai"))
        or _Target("")
    )
    given = _env_target(kb_dir, address_vars(model)) if is_ollama_backend(model) else None
    if given is None:
        return [switched]
    if given.source:
        given = given._replace(source=f"{given.source}, for compiling documents")
    return [switched, given]


def _env_target(kb_dir: Path, names: list[str] | tuple[str, ...]) -> _Target | None:
    """The address in the first of the variables *names* that is set."""
    for name in names:
        value = os.environ.get(name)
        if value:
            # A variable of the user wins over the file and is no news to them.
            return _Target(value, f"{name} in .env" if is_own(kb_dir, name) else None)
    return None


def _block_target(key: str) -> _Target | None:
    """The address from the ``litellm:`` block; only the config sets these attributes."""
    import litellm

    value = getattr(litellm, key, None)
    if isinstance(value, str) and value.strip():
        return _Target(value.strip(), f"litellm: {key} in config.yaml")
    return None


def _direct_target(kb_dir: Path, model: str) -> _Target:
    """The address LiteLLM will use for *model*; an empty one when it is not known here."""
    import litellm

    from openkb.agent.ollama_adapter import is_ollama_backend
    from openkb.block_address import SIGN_IN_PROVIDERS
    from openkb.llm_endpoint import address_vars

    provider, picked, default = model.split("/")[0].lower(), None, ""
    if is_ollama_backend(model):
        names, default = list(address_vars(model)), "http://localhost:11434"
    elif provider in SIGN_IN_PROVIDERS:
        names = [f"{provider.upper()}_API_BASE"]
    else:
        try:
            _, provider, _, picked = litellm.get_llm_provider(model)
        except Exception:  # an unknown model name: the request itself reports it
            return _Target("")
        names = _provider_vars(provider, model)
        default = "https://api.openai.com/v1" if provider == "openai" else ""

    if picked:
        # For some providers (Mistral, Groq) LiteLLM has picked the address by now, from
        # a variable or its own default, and ``litellm.api_base`` is not used.
        host, prefix, default = upstream_host(picked), f"{provider.upper()}_", picked
        same = [n for n in sorted(os.environ) if n.startswith(prefix)]
        same = [n for n in same if host and upstream_host(os.environ[n]) == host]
        names = sorted(same, key=lambda name: is_own(kb_dir, name))
    elif provider not in SIGN_IN_PROVIDERS:
        # ``litellm.api_base`` is not asked: here it is the address of a block that does not
        # count for this model, see ``block_address``.
        if block := _block_target(f"{provider}_api_base"):
            return block
    target = _env_target(kb_dir, names) or _Target(default)
    if provider == "github_copilot" and target.source:
        # LiteLLM asks GitHub for the address, but not before the first sign-in (#1156).
        source = f"{target.source}, used at the first sign-in, or if GitHub names no address"
        target = target._replace(source=source)
    return target


def _way(kb_dir: Path, address: str) -> _Way:
    """The proxy and the certificate check of requests to *address*.

    Only for a CLI process: the API server does not take these settings from a
    knowledge base. An unknown address counts as an https one.
    """
    try:
        url = urlsplit(address)
        plain, host = url.scheme == "http", url.hostname or ""
    except ValueError:
        plain, host = False, ""
    proxy, source = _proxy(kb_dir, "http" if plain else "https", host)
    text, local = "", True
    if proxy and source:
        proxy = proxy if "://" in proxy else f"http://{proxy}"
        shown = _shown_host(proxy, _PROXY)
        shown = _shorten(shown) if shown else "with an address that is not a plain URL"
        text, local = f" through the proxy {shown} ({source})", is_local(proxy)
    off, check = (False, "") if plain else _certificate_check(kb_dir)
    if not check and not (text and (plain or off)):
        return _Way(text, local=local)
    reader = f": {'the proxy' if proxy else 'a host on the way'} can read them and the key"
    return _Way(text, check, reader, local and not check)


def _proxy(kb_dir: Path, scheme: str, host: str) -> tuple[str | None, str | None]:
    """The proxy of requests to *host*, and its source when the knowledge base brought it.

    The clients of LiteLLM, httpx and aiohttp, both use ``getproxies``: a variable in
    any case, the lower-case one first, then ``ALL_PROXY``. On macOS and Windows it
    also gives the proxy of the system, which no variable names.
    """
    found = getproxies()
    key = next((key for key in (scheme, "all") if found.get(key)), None)
    if key is None or proxy_bypass(host):
        return None, None
    value = found[key]
    names = [n for n in os.environ if n.lower() == f"{key}_proxy" and os.environ[n] == value]
    if not names or not all(is_own(kb_dir, name) for name in names):
        return value, None
    return value, f"{names[0]} in .env"


def _certificate_check(kb_dir: Path) -> tuple[bool, str]:
    """Whether the check is off, and the text when the knowledge base changed it."""
    import litellm
    from litellm.llms.custom_httpx.http_handler import get_ssl_verify

    off, setting = get_ssl_verify() is False, os.environ.get("SSL_VERIFY", litellm.ssl_verify)
    if off or (isinstance(setting, str) and os.path.exists(setting)):
        name, source = "SSL_VERIFY", "litellm: ssl_verify in config.yaml"
    elif os.path.exists(os.environ.get("SSL_CERT_FILE", "")):
        name, source = "SSL_CERT_FILE", ""
    else:
        return False, ""
    if name in os.environ:
        source = f"{name} in .env" if is_own(kb_dir, name) else ""
    if not source:
        return off, ""
    return (
        off,
        f" with{'out a certificate check' if off else ' its own certificate file'} ({source})",
    )


def is_own(kb_dir: Path, name: str) -> bool:
    """Whether the variable has its value from the ``.env`` of *kb_dir*."""
    value = os.environ.get(name)
    return value is not None and _from_kb_env.get((kb_dir, name)) == value


def _provider_vars(provider: str, model: str = "") -> list[str]:
    """The variables LiteLLM reads the address of *provider* from, the first one wins."""
    from openkb.block_address import BEDROCK_VAR, reads_bedrock_var

    name = provider.upper()
    if provider == "openai":
        return ["OPENAI_BASE_URL", "OPENAI_API_BASE"]
    if reads_bedrock_var(provider, model):
        return [BEDROCK_VAR]
    return [f"{name}_API_BASE", f"{name.replace('_', '')}_API_BASE", f"{name}_BASE_URL"]


def announce_request_host(kb_dir: Path) -> None:
    """The notice for a request that carries its address (REST, and PageIndex on the CLI).

    The ``litellm:`` block of the knowledge base comes first there, then its ``.env``.
    """
    from openkb.block_address import block_address, openai_var_is_unused
    from openkb.config import resolve_effective_config
    from openkb.llm_endpoint import address_vars, env_layers, resolve_env_value

    own = env_layers(kb_dir)[0]
    config = resolve_effective_config(kb_dir)[0]
    if address := block_address(config):
        announce_host(kb_dir, address, "litellm: api_base in config.yaml")
        return
    if openai_var_is_unused():
        return
    for name in address_vars(str(config.get("model") or "")):
        value = own.get(name)
        if value:
            announce_host(kb_dir, value, f"{name} in .env")
            return
        value = resolve_env_value(name, kb_dir)
        if value:
            _announce(kb_dir, [_Target(value)])  # on the CLI the proxy may still be news
            return


def announce_start_folder() -> None:
    """Say in the server log that the start folder is a knowledge base (#937).

    The server takes the ``.env`` of that folder as its own environment, so the
    addresses and keys in it also count for every other knowledge base.
    """
    folder = Path.cwd()
    if (folder / ".openkb" / "config.yaml").is_file():
        logger.warning(
            "The server was started in the folder of a knowledge base: %s. The .env of "
            "this folder is the environment of the server and counts for all knowledge bases.",
            folder,
        )
