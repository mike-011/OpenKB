"""Keep the tests on this machine and away from its keys (#957).

``tests/conftest.py`` starts the guard for the test process; processes that a test
starts get it from ``child/sitecustomize.py``. Every attempt is refused and written
to a file, because the code under test may handle the error: then the test would
pass and nobody would notice. The guard sees what Python opens, also when a test
replaces a function of ``socket``. ``CONTRIBUTING.md`` lists what it does not see.
"""

from __future__ import annotations

import functools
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
_THIS_MACHINE = ("localhost", "ip6-localhost", "ip6-loopback")
_HOSTS_FILE = "/etc/hosts"
# Methods that look a name up in C, before the audit hook; and the place of the address.
_METHODS = {"bind": 0, "connect": 0, "connect_ex": 0, "sendto": -1, "sendmsg": 3}
_log: str | None = None
_owner: int | None = None  # the process that made the file; a forked one is another
_open, _getpid = open, os.getpid  # a test may replace them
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


def only_live_tests(expression: str) -> bool:
    """Whether ``-m`` selects live tests only: "live", also joined to others with "and"."""
    parts = re.split(r"\s+and\s+", expression.strip())
    return "live" in parts and all(re.fullmatch(r"(not\s+)?\w+", part) for part in parts)


def _text(host: str | bytes | bytearray) -> str:
    return host if isinstance(host, str) else host.decode(errors="replace")


def _in_hosts_file(name: str, family: int) -> bool:
    """Whether the lookup of a name of this machine ends at the hosts file, without DNS."""
    try:
        with _open(_HOSTS_FILE, encoding="utf-8", errors="replace") as file:
            lines = file.read().lower().splitlines()
    except OSError:
        return name == "localhost"  # Windows answers it without the file
    loopback = {socket.AF_INET: ("127.0.0.1",), socket.AF_INET6: ("::1",)}
    wanted = loopback.get(family, ("127.0.0.1", "::1"))
    entries = [line.partition("#")[0].split() for line in lines]
    return any(name in entry[1:] and entry[0] in wanted for entry in entries)


def _is_outside(host: str, family: int = socket.AF_UNSPEC) -> bool:
    if not host or host == socket.gethostname():
        return False
    if host.lower() in _THIS_MACHINE:
        return not _in_hosts_file(host.lower(), family)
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
        host = _text(args[0] or "")
        family = args[2] if event == "socket.getaddrinfo" else socket.AF_INET
        if _address(host) is None and _is_outside(host, family):  # an address needs no lookup
            _refuse_lookup(host)
    elif event in ("socket.gethostbyaddr", "socket.getnameinfo"):
        host = _text(args[0][0] if event == "socket.getnameinfo" else args[0])
        # only these two are in the hosts file
        if host not in ("127.0.0.1", "::1") and host != socket.gethostname():
            _note(host)
            raise socket.gaierror(socket.EAI_NONAME, f"Tests must not look up {host}")
    elif event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        sock, target = args[0], args[1]
        if sock.family in (socket.AF_INET, socket.AF_INET6) and target:
            host = _text(target[0])
            # Of the names that ``_check_names_first`` did not see, only these two may pass.
            known = host in ("", "localhost", socket.gethostname()) or _address(host) is not None
            if not known or _is_outside(host, sock.family):
                _note(host)
                raise ConnectionRefusedError(f"Tests must not connect to {host}")


def _refuse_lookup(host: str) -> None:
    if host.lower() in _THIS_MACHINE:
        host += f" (not in {_HOSTS_FILE} for this kind of address)"
    _note(host)
    raise socket.gaierror(socket.EAI_NONAME, f"Tests must not look up {host}")


def _check_names_first(method: str, position: int) -> None:
    """Refuse a name before ``method`` of a socket looks it up; answer for this machine."""
    original = getattr(socket.socket, method)

    @functools.wraps(original)
    def checked(self, *args):
        target = args[position] if len(args) > max(position, 0) else None
        internet = self.family in (socket.AF_INET, socket.AF_INET6)
        if internet and isinstance(target, tuple) and target:
            host = _text(target[0]) if isinstance(target[0], (str, bytes, bytearray)) else ""
            if host and host != "<broadcast>" and _address(host) is None:
                if _is_outside(host, self.family):
                    _refuse_lookup(host)
                if host.lower() in _THIS_MACHINE:
                    address = "127.0.0.1" if self.family == socket.AF_INET else "::1"
                    args = list(args)
                    args[position] = (address, *target[1:])
        return original(self, *args)

    setattr(socket.socket, method, checked)


def _note(host: str) -> None:
    if _log:
        with _open(_log, "a", encoding="utf-8") as log:
            log.write(f"{host}\n")


def use_packaged_token_files() -> None:
    """Count tokens with the files inside LiteLLM, never with a download.

    LiteLLM sets this variable once, when it first counts. A test that puts the whole
    environment back removes it again; tiktoken then downloads the file, or finds it
    in the temporary folder of a developer.
    """
    os.environ.pop("CUSTOM_TIKTOKEN_CACHE_DIR", None)  # LiteLLM prefers this one
    package = importlib.util.find_spec("litellm")
    if package and package.origin:
        folder = Path(package.origin).parent / "litellm_core_utils" / "tokenizers"
        os.environ["TIKTOKEN_CACHE_DIR"] = str(folder)


def start() -> bool:
    """Guard this process and the Python processes it starts.

    False if this process has a record already: a run inside a test keeps it. The
    variables are set all the same, because the test may have changed them.
    """
    global _log, _owner
    first = _owner != _getpid()
    if first:
        handle, _log = tempfile.mkstemp(prefix="network-guard-")
        os.close(handle)
        _owner = _getpid()
    os.environ[_LOG] = _log
    child = str(Path(__file__).parent / "child")
    before = os.environ.get("PYTHONPATH")
    if not before or before.split(os.pathsep)[0] != child:
        os.environ["PYTHONPATH"] = os.pathsep.join([child, before] if before else [child])
    guard_this_process()
    return first


def guard_this_process() -> None:
    global _log, _hooked
    _log = os.environ.get(_LOG)
    if not _hooked:  # a hook cannot be removed, and one is enough
        sys.addaudithook(_refuse_outside)
        for method, position in _METHODS.items():
            if hasattr(socket.socket, method):  # Windows has no sendmsg
                _check_names_first(method, position)
        _hooked = True


def refused_hosts() -> list[str]:
    """The hosts that were refused since the last call, each once.

    A missing file is an error. A live run inside a test, in a process of its own, reads
    the file of the outer run, but leaves it as it is. So one refusal fails every later
    test of that live run too.
    """
    if not _log:
        return []
    with _open(_log, "r+", encoding="utf-8") as log:
        hosts = log.read().split("\n")
        if _owner == _getpid():
            log.truncate(0)
    return sorted(filter(None, set(hosts)))


def stop() -> None:
    """Remove the file. The hook itself stays until the process ends."""
    global _log, _owner
    if _owner == _getpid():
        os.unlink(_log)
        _log = _owner = None
