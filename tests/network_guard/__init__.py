"""Keep the tests on this machine and away from its keys (#957).

``tests/conftest.py`` starts the guard for the test process; processes that a test
starts get it from ``child/sitecustomize.py``. Every attempt is refused and written
to a file, because the code under test may handle the error: then the test would
pass and nobody would notice. The guard sees what Python opens, also when a test
replaces a function of ``socket``. ``CONTRIBUTING.md`` lists what it does not see.
"""

from __future__ import annotations

import contextlib
import functools
import importlib.util
import ipaddress
import os
import re
import shutil
import socket
import sys
import tempfile
from collections.abc import MutableMapping
from pathlib import Path

_FOLDER = "network-guard-"  # holds the file; a child process finds it in PYTHONPATH
_THIS_MACHINE = ("localhost", "ip6-localhost", "ip6-loopback")
_HOSTS_FILE = Path("/etc/hosts")
# Methods that look a name up in C, before the audit hook; and the place of the address.
_METHODS = {"bind": 0, "connect": 0, "connect_ex": 0, "sendto": -1, "sendmsg": 3}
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


def only_live_tests(expression: str) -> bool:
    """Whether ``-m`` selects live tests only: "live", also joined to others with "and"."""
    parts = re.split(r"\s+and\s+", expression.strip())
    return "live" in parts and all(re.fullmatch(r"(not\s+)?\w+", part) for part in parts)


def _text(host: str | bytes | bytearray) -> str:
    return host if isinstance(host, str) else host.decode(errors="replace")


def _in_hosts_file(name: str, family: int) -> bool:
    """Whether the lookup of a name of this machine ends at the hosts file, without DNS."""
    try:
        lines = _HOSTS_FILE.read_text(encoding="utf-8", errors="replace").lower().splitlines()
    except OSError:
        return False
    loopback = {socket.AF_INET: ("127.0.0.1",), socket.AF_INET6: ("::1",)}
    wanted = loopback.get(family, ("127.0.0.1", "::1"))
    entries = [line.partition("#")[0].split() for line in lines]
    return any(name in entry[1:] and entry[0] in wanted for entry in entries)


def _is_outside(host: str, family: int = socket.AF_UNSPEC) -> bool:
    if not host or host in ("localhost", socket.gethostname()):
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
            _note(host)
            raise socket.gaierror(socket.EAI_NONAME, f"Tests must not look up {host}")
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
            if _is_outside(host):
                _note(host)
                raise ConnectionRefusedError(f"Tests must not connect to {host}")


def _check_names_first(method: str, position: int) -> None:
    """Refuse a name before ``method`` of a socket looks it up; answer for this machine."""
    original = getattr(socket.socket, method)

    @functools.wraps(original)
    def checked(self, *args):
        target = args[position] if len(args) > max(position, 0) else None
        if self.family in (socket.AF_INET, socket.AF_INET6) and target and type(target) is tuple:
            host = _text(target[0]) if isinstance(target[0], (str, bytes, bytearray)) else ""
            if host and host != "<broadcast>" and _address(host) is None:
                if _is_outside(host, self.family):
                    _note(host)
                    raise socket.gaierror(socket.EAI_NONAME, f"Tests must not look up {host}")
                if host.lower() in _THIS_MACHINE:
                    address = "127.0.0.1" if self.family == socket.AF_INET else "::1"
                    args = list(args)
                    args[position] = (address, *target[1:])
        return original(self, *args)

    setattr(socket.socket, method, checked)


def _note(host: str) -> None:
    if _log:
        # A child that outlives the run finds no folder; it is refused all the same.
        with contextlib.suppress(FileNotFoundError), open(_log, "a", encoding="utf-8") as log:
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


def start() -> None:
    """Guard this process and the Python processes it starts."""
    global _log
    child = str(Path(__file__).parent / "child")
    for path in (child, tempfile.gettempdir()):
        if os.pathsep in path:  # a child process could not find it in PYTHONPATH
            raise ValueError(f"The tests cannot run with {os.pathsep!r} in the path {path}")
    folder = tempfile.mkdtemp(prefix=_FOLDER)
    before = os.environ.get("PYTHONPATH")
    paths = [child, folder, before] if before else [child, folder]
    os.environ["PYTHONPATH"] = os.pathsep.join(paths)
    guard_this_process()
    _log = str(Path(folder) / "log")


def guard_this_process() -> None:
    global _log, _hooked
    paths = map(Path, os.environ.get("PYTHONPATH", "").split(os.pathsep))
    _log = next((str(path / "log") for path in paths if path.name.startswith(_FOLDER)), None)
    if not _hooked:  # a hook cannot be removed, and one is enough
        sys.addaudithook(_refuse_outside)
        for method, position in _METHODS.items():
            if hasattr(socket.socket, method):  # Windows has no sendmsg
                _check_names_first(method, position)
        _hooked = True


def refused_hosts() -> list[str]:
    """The hosts that were refused since the last call, each once."""
    if not _log or not os.path.exists(_log) or not os.path.getsize(_log):
        return []
    with open(_log, "r+", encoding="utf-8") as log:
        hosts = log.read().split("\n")
        log.truncate(0)
    return sorted(filter(None, set(hosts)))


def stop() -> None:
    """Remove the folder. The hook itself stays until the process ends."""
    global _log
    if _log:
        shutil.rmtree(Path(_log).parent, ignore_errors=True)
        _log = None
