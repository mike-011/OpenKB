"""Keep the tests on this machine and away from its keys (#957).

``tests/conftest.py`` starts the guard for the test process; processes that a test
starts get it from a ``sitecustomize.py`` in the folder of the record, so a process
that loads the guard always knows its record. Every attempt is refused and written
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
import shutil
import socket
import sys
import tempfile
from collections.abc import MutableMapping
from pathlib import Path

# Python runs this at the start of a process that a test has started. A pytest-xdist
# worker imports the guard again: it must get this one, not a second copy.
_CHILD = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("network_guard", {guard!r})
guard = sys.modules["network_guard"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
guard.guard_this_process({log!r})
"""
_THIS_MACHINE = ("localhost", "ip6-localhost", "ip6-loopback")
_HOSTS_FILE = Path("/etc/hosts")
# Methods that look a name up in C, before the audit hook; and the place of the address.
_METHODS = {"bind": 0, "connect": 0, "connect_ex": 0, "sendto": -1, "sendmsg": 3}
_log: str | None = None
_folder: str | None = None  # set only in the process that made it
_read = 0  # the part of the record that is done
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
            if _is_outside(host, sock.family):
                _note(host)
                raise ConnectionRefusedError(f"Tests must not connect to {host}")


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
        log = os.open(_log, os.O_WRONLY | os.O_APPEND)  # an error if the file is gone
        os.write(log, f"{host}\n".encode(errors="replace"))
        os.close(log)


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
    """Guard this process and the Python processes it starts; False if it is done already."""
    global _folder, _read
    if _folder:
        return False
    place = os.path.abspath(tempfile.gettempdir())
    if os.pathsep in place:  # a child process could not find it in PYTHONPATH
        raise ValueError(f"The tests cannot run with {os.pathsep!r} in the path {place}")
    _folder = tempfile.mkdtemp(prefix="network-guard-", dir=place)
    _read = 0
    log = Path(_folder, "log")
    log.touch()
    child = _CHILD.format(guard=os.path.abspath(__file__), log=str(log))
    Path(_folder, "sitecustomize.py").write_text(child, encoding="utf-8")
    before = os.environ.get("PYTHONPATH")
    os.environ["PYTHONPATH"] = os.pathsep.join([_folder, before] if before else [_folder])
    guard_this_process(str(log))
    return True


def guard_this_process(log: str) -> None:
    global _log, _hooked
    _log = log
    if not _hooked:  # a hook cannot be removed, and one is enough
        sys.addaudithook(_refuse_outside)
        for method, position in _METHODS.items():
            if hasattr(socket.socket, method):  # Windows has no sendmsg
                _check_names_first(method, position)
        _hooked = True


def refused_hosts() -> list[str]:
    """The hosts that were refused since the last call, each once.

    Only the run that made the record reads it. A missing file is an error.
    """
    global _read
    if not _folder:
        return []
    with open(os.path.join(_folder, "log"), "rb") as log:  # no Path: a test may act as Windows
        log.seek(_read)
        new = log.read()
    _read += len(new)
    return sorted(set(new.decode().splitlines()))


def stop() -> None:
    """Remove the folder. The hook itself stays until the process ends."""
    global _folder, _log
    if _folder:
        shutil.rmtree(_folder, ignore_errors=True)
        _folder = _log = None
