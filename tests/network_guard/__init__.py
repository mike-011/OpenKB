"""Keep the tests on this machine and away from its keys (#957).

``tests/conftest.py`` starts the guard for the test process; processes that a test
starts get it from ``child/sitecustomize.py``. Every attempt is refused and written
to a file, because the code under test may handle the error: then the test would
pass and nobody would notice. The guard sees what Python opens, also when a test
replaces a function of ``socket``. It does not see a library that opens connections
in compiled code.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import os
import re
import socket
import sys
import tempfile
from collections.abc import MutableMapping
from pathlib import Path

_LOG = "NETWORK_GUARD_LOG"  # tells a child process the file
_log: str | None = None
_hooked = False

# A name with one of these words holds a key or an address of a provider or a proxy.
_PRIVATE_NAME = re.compile(
    r"(?:^|_)(?:\w*KEY|TOKEN|SECRET|PASSWORD|PAT|JWT|CREDENTIALS?|API_BASE|URL|ENDPOINT|HOST|\w*PROXY)"
    r"(?:_|$)|^(?:AWS|AZURE|GOOGLE|VERTEX)",
    re.IGNORECASE,
)


def remove_private_names(environment: MutableMapping[str, str]) -> None:
    """Remove the keys and addresses of the person or machine that runs the tests."""
    for name in list(environment):
        if _PRIVATE_NAME.search(name):
            del environment[name]


def _is_outside(host: str) -> bool:
    if not host or host in ("localhost", socket.gethostname()):
        return False
    address = _address(host)
    return address is None or not (address.is_loopback or address.is_unspecified)


def _address(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        try:
            address = ipaddress.ip_address(socket.inet_aton(host))  # "127.1", "2130706433"
        except OSError:
            return None
    return getattr(address, "ipv4_mapped", None) or address


def _refuse_outside(event: str, args: tuple) -> None:
    """An audit hook: ``socket`` calls it before every lookup, connection and datagram."""
    if event in ("socket.getaddrinfo", "socket.gethostbyname"):
        host = args[0].decode() if isinstance(args[0], bytes) else args[0]
        if host and _address(host) is None and _is_outside(host):  # an address needs no lookup
            _note(host)
            raise socket.gaierror(socket.EAI_NONAME, f"Tests must not look up {host}")
    elif event == "socket.gethostbyaddr":  # only these two are in the hosts file
        if args[0] not in ("127.0.0.1", "::1") and args[0] != socket.gethostname():
            _note(args[0])
            raise socket.gaierror(socket.EAI_NONAME, f"Tests must not look up {args[0]}")
    elif event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        sock, target = args[0], args[1]
        if sock.family in (socket.AF_INET, socket.AF_INET6) and target and _is_outside(target[0]):
            _note(target[0])
            raise ConnectionRefusedError(f"Tests must not connect to {target[0]}")


def _note(host: str) -> None:
    if _log:
        with open(_log, "a", encoding="utf-8") as log:
            log.write(f"{host}\n")


def use_packaged_token_files() -> None:
    """Count tokens with the files inside LiteLLM, never with a download.

    LiteLLM sets this variable once, when it first counts. A test that puts the whole
    environment back removes it again; tiktoken then downloads the file, or finds it
    in the temporary folder of a developer.
    """
    package = importlib.util.find_spec("litellm")
    if package and package.origin:
        folder = Path(package.origin).parent / "litellm_core_utils" / "tokenizers"
        os.environ["TIKTOKEN_CACHE_DIR"] = str(folder)


def start() -> None:
    """Guard this process and the Python processes it starts."""
    handle, path = tempfile.mkstemp(prefix="network-guard-")
    os.close(handle)
    os.environ[_LOG] = path
    child = str(Path(__file__).parent / "child")
    before = os.environ.get("PYTHONPATH")
    os.environ["PYTHONPATH"] = os.pathsep.join([child, before] if before else [child])
    guard_this_process()


def guard_this_process() -> None:
    global _log, _hooked
    _log = os.environ.get(_LOG)
    if not _hooked:  # a hook cannot be removed, and one is enough
        sys.addaudithook(_refuse_outside)
        _hooked = True


def refused_hosts() -> list[str]:
    """The hosts that were refused since the last call, each once."""
    if not _log or not os.path.getsize(_log):
        return []
    with open(_log, "r+", encoding="utf-8") as log:
        hosts = log.read().split("\n")
        log.truncate(0)
    return sorted(filter(None, set(hosts)))


def stop() -> None:
    """Remove the file. The hook itself stays until the process ends."""
    global _log
    if _log:
        os.unlink(_log)
        _log = None
