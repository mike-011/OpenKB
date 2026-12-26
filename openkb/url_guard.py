"""Keep ``openkb add <URL>`` away from addresses that are not public (#684).

A link can point at this computer or at the local network, directly or
through a redirect of a public server. The address is checked when the
connection is made, after name resolution, so it cannot change in between.
``OPENKB_ALLOW_PRIVATE_URLS=1`` turns the check off.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

ALLOW_PRIVATE_ENV = "OPENKB_ALLOW_PRIVATE_URLS"


def private_urls_allowed() -> bool:
    return os.environ.get(ALLOW_PRIVATE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    return (getattr(ip, "ipv4_mapped", None) or ip).is_global


def _require_public(host: str, address: str) -> None:
    if not _is_public(address):
        raise OSError(
            f"{host} is not a public address ({address}). "
            f"Set {ALLOW_PRIVATE_ENV}=1 to add links of your own network."
        )


def _connect_public(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
    """``socket.create_connection`` that drops a connection to a non-public peer."""
    sock = socket.create_connection(address, *args, **kwargs)
    try:
        _require_public(address[0], sock.getpeername()[0])
    except OSError:
        sock.close()
        raise
    return sock


def _check_name(host: str) -> None:
    """For a request through a proxy, which connects in our place."""
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return  # only the proxy can resolve this name
    try:
        for entry in found:
            _require_public(host, str(entry[4][0]))
    except OSError as exc:
        raise urllib.error.URLError(exc) from exc


class _PublicOnly(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    """Runs for the first request and for every redirect."""

    def do_open(self, http_class: Any, req: urllib.request.Request, **conn_args: Any) -> Any:
        if req.has_proxy() or getattr(req, "_tunnel_host", None):
            _check_name(urlsplit(req.full_url).hostname or "")
            return super().do_open(http_class, req, **conn_args)

        def connection(host: str, **kwargs: Any) -> Any:
            conn = http_class(host, **kwargs)
            conn._create_connection = _connect_public
            return conn

        return super().do_open(connection, req, **conn_args)


def open_url(request: urllib.request.Request, *, timeout: float) -> Any:
    """``urllib.request.urlopen`` for HTTP and HTTPS links of public servers."""
    if private_urls_allowed():
        return urllib.request.urlopen(request, timeout=timeout)
    # Built by hand: no FTP handler, a redirect must not leave HTTP(S).
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        _PublicOnly(),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener.open(request, timeout=timeout)


def trafilatura_options() -> dict[str, Any]:
    """Arguments for ``trafilatura.fetch_url``, which refuses private addresses itself."""
    if not private_urls_allowed():
        return {}
    from trafilatura.settings import use_config

    config = use_config()
    config.set("DEFAULT", "SSRF_PROTECTION", "off")
    return {"config": config}
