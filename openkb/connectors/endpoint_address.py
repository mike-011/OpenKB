"""Which addresses an S3 endpoint may use (#749).

Link-local addresses (``169.254.0.0/16``, ``fe80::/10``) and a few single ones
(``_METADATA``) answer cloud metadata, never S3, so an endpoint must not reach them.
The host is checked when a binding is saved, in every spelling a resolver takes
for an address, and again when a connection is made, because only then the
addresses of a name are known.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Any

from openkb.connectors.backend import ProviderError

Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def literal_address(host: str) -> Address | None:
    """The address that ``host`` spells, or ``None`` when it is a name.

    Resolvers also take ``2852039166``, ``0xa9fea9fe``, ``0251.0376.0251.0376``
    and ``169.254.43518`` for ``169.254.169.254``, and full-width digits.
    """
    try:
        text = host.encode("idna").decode("ascii")
    except UnicodeError:
        text = host
    text = text.rstrip(".")
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(text))
    except (OSError, ValueError):
        return None


# Metadata services outside the link-local ranges (#1052, #1082).
_METADATA = frozenset(
    map(
        ipaddress.ip_address,
        (
            "fd00:ec2::254",  # AWS
            "fd20:ce::254",  # Google Cloud
            "100.100.100.200",  # Alibaba Cloud
            "fd00:c1::a9fe:a9fe",  # Oracle Cloud
            "fd00:42::42",  # Scaleway
        ),
    )
)


def is_metadata_address(address: Address) -> bool:
    """Whether cloud metadata can answer at ``address``: link-local or a known one."""
    if isinstance(address, ipaddress.IPv6Address):
        # Without the zone: `fd00:ec2::254%eth0` is the same address.
        address = address.ipv4_mapped or ipaddress.IPv6Address(int(address))
    return address.is_link_local or address in _METADATA


# Ends of names that a public name server never answers.
_LOCAL_NAMES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


def is_public_host(host: str) -> bool:
    """Whether traffic to ``host`` can leave the local network, judged by its text."""
    address = literal_address(host)
    if address is not None:
        return address.is_global
    name = host.rstrip(".").lower()
    return "." in name and not name.endswith(_LOCAL_NAMES)


class _CheckedConnection:
    """urllib3 connection that resolves its host once and connects to a checked address."""

    _dns_host: str
    host: str
    port: int

    def _new_conn(self) -> socket.socket:
        # The urllib3 errors as botocore names them; urllib3 is no dependency of ours.
        from botocore.httpsession import (  # type: ignore[import-not-found]
            NewConnectionError,
            URLLib3ConnectTimeoutError,
        )

        name = self._dns_host
        try:
            found = socket.getaddrinfo(name, self.port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise NewConnectionError(self, "the host name could not be resolved") from exc
        # A local name often has an fe80:: address next to its usable ones.
        usable = [
            address
            for address in dict.fromkeys(str(info[4][0]) for info in found)
            if not is_metadata_address(ipaddress.ip_address(address))
        ]
        if not usable:
            raise ProviderError(
                "S3 endpoint host resolves to a link-local or cloud metadata address, "
                "which is refused."
            )
        try:
            for address in usable[:-1]:
                self._dns_host = address
                try:
                    return super()._new_conn()  # type: ignore[misc]
                except (NewConnectionError, URLLib3ConnectTimeoutError):
                    continue
            self._dns_host = usable[-1]
            return super()._new_conn()  # type: ignore[misc]
        finally:
            # TLS and the Host header need the name again.
            self._dns_host = name


def connect_to_checked_addresses(client: Any) -> None:
    """Make every direct connection of this botocore client a checked one.

    botocore has no setting for the connection class. A proxy from the
    environment is left alone: it resolves the endpoint itself.
    """
    from botocore import awsrequest  # type: ignore[import-not-found]

    class Http(_CheckedConnection, awsrequest.AWSHTTPConnection):
        pass

    class Https(_CheckedConnection, awsrequest.AWSHTTPSConnection):
        pass

    class HttpPool(awsrequest.AWSHTTPConnectionPool):
        ConnectionCls = Http

    class HttpsPool(awsrequest.AWSHTTPSConnectionPool):
        ConnectionCls = Https

    manager = client._endpoint.http_session._manager
    manager.pool_classes_by_scheme = {"http": HttpPool, "https": HttpsPool}
