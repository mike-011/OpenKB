"""Keep ``openkb add <URL>`` away from addresses that are not public (#684).

A link can point at this computer or at the local network, directly or
through a redirect of a public server. The address is checked when the
connection is made, after name resolution, so it cannot change in between.
``OPENKB_ALLOW_PRIVATE_URLS=1`` turns the check off.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import unquote

ALLOW_PRIVATE_ENV = "OPENKB_ALLOW_PRIVATE_URLS"

# An IPv6 address that ends in an IPv4 address: a NAT64 gateway, a translator or
# an old "compatible" route connects to that one. The other forms with an IPv4
# address inside (6to4, Teredo, local NAT64) are not global for ``ipaddress``.
_IPV4_INSIDE = tuple(
    ipaddress.IPv6Network(network) for network in ("64:ff9b::/96", "::ffff:0:0:0/96", "::/96")
)

# Endings that no public name has. A name with one of them, or without a dot,
# belongs to the local network, also when only the proxy can resolve it.
_LOCAL_ENDINGS = frozenset(
    "arpa corp home internal intranet invalid lan local localdomain localhost private test".split()
)


def private_urls_allowed() -> bool:
    return os.environ.get(ALLOW_PRIVATE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip.is_site_local:
            return False
        elif any(ip in network for network in _IPV4_INSIDE):
            inside = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            return ip.is_global and inside.is_global and not inside.is_multicast
    return ip.is_global and not ip.is_multicast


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


def _plain_host(netloc: str) -> tuple[str, str]:
    """Host and port (``":8080"`` or empty) of a link in the one spelling to check.

    A proxy may read a host in its own way: percent signs, full-width digits,
    ``0177.0.0.1``. So a host that is not a plain name or address after decoding
    is refused. The message does not quote it, it could hold a password.
    """
    refused = urllib.error.URLError(
        "the host in the link is not a plain name or address, so it cannot be checked "
        f"behind a proxy. Set {ALLOW_PRIVATE_ENV}=1 to turn the check off."
    )
    match = re.fullmatch(r"(\[[0-9a-fA-F:.]+\]|[^\[\]:]+)(:[0-9]*)?", unquote(netloc))
    if match is None:
        raise refused
    host, port = match[1], match[2] or ""
    try:
        if host.startswith("["):
            return f"[{ipaddress.IPv6Address(host[1:-1])}]", port
        # As http.client does it: full-width digits and dots become plain ones.
        host = host.encode("idna").decode("ascii").lower().removesuffix(".")
        if re.fullmatch(r"[a-z0-9._-]+", host) is None:
            raise refused
        # "2130706433", "0x7f.1" and "0177.0.0.1" are addresses for some readers only.
        if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", host.rpartition(".")[2]):
            ipaddress.IPv4Address(host)
    except ValueError as exc:
        raise refused from exc
    return host, port


def _check_name(host: str) -> None:
    """For a request through a proxy, which connects in our place."""
    try:
        try:
            found = socket.getaddrinfo(host.strip("[]"), None, type=socket.SOCK_STREAM)
        except OSError as exc:
            if "." not in host or host.rpartition(".")[2] in _LOCAL_ENDINGS:
                raise OSError(
                    f"{host} is not a public name. "
                    f"Set {ALLOW_PRIVATE_ENV}=1 to add links of your own network."
                ) from exc
            # Only the proxy can resolve this name. Behind some proxies that is
            # so for every public name, so it cannot be refused.
            return
        for entry in found:
            _require_public(host, str(entry[4][0]))
    except OSError as exc:
        raise urllib.error.URLError(exc) from exc


def _check_proxied(req: urllib.request.Request) -> None:
    """Check the host, and give the proxy exactly the spelling that was checked."""
    match = re.match(r"([^:/]+://)([^/?#]*)", req.full_url)
    host, port = _plain_host(match[2] if match else "")
    _check_name(host)
    if getattr(req, "_tunnel_host", None):
        req._tunnel_host = host + port  # type: ignore[attr-defined]
    elif match:
        req.selector = match[1] + host + port + req.full_url[match.end() :]
        req.add_unredirected_header("Host", host + port)


class _PublicOnly(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    """Runs for the first request and for every redirect."""

    def do_open(self, http_class: Any, req: urllib.request.Request, **conn_args: Any) -> Any:
        if req.has_proxy() or getattr(req, "_tunnel_host", None):
            _check_proxied(req)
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
