"""No test uses the keys of the environment or reaches another machine (#957)."""

from __future__ import annotations

import _socket
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import network_guard
import pytest

TESTS = Path(__file__).parent


def test_keys_and_addresses_are_removed_and_the_rest_stays():
    private = [
        "OPENAI_API_KEY",
        "LLM_API_KEY",
        "WATSONX_APIKEY",
        "HF_TOKEN",
        "AWS_PROFILE",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "OPENKB_S3_SECRET_ACCESS_KEY",
        "OPENAI_API_BASE",
        "ANTHROPIC_BASE_URL",
        "OLLAMA_HOST",
        "https_proxy",
    ]
    kept = ["PATH", "HOME", "SSL_CERT_FILE", "OPENKB_CONTRACT_EXTRAS_REQUIRED", "PR_TITLE"]
    environment = dict.fromkeys([*private, *kept], "x")

    network_guard.remove_private_names(environment)

    assert list(environment) == kept


@pytest.mark.parametrize(
    ("host", "reach"),
    [
        ("8.8.8.8", lambda: socket.create_connection(("8.8.8.8", 443), timeout=1)),
        ("noname099.xyz", lambda: socket.create_connection(("noname099.xyz", 443), timeout=1)),
        ("1.1.1.1", lambda: socket.socket(type=socket.SOCK_DGRAM).sendto(b"x", ("1.1.1.1", 53))),
        ("8.8.4.4", lambda: socket.gethostbyaddr("8.8.4.4")),
        ("8.8.4.4", lambda: socket.getnameinfo(("8.8.4.4", 53), 0)),
        ("8.8.8.8", lambda: socket.socket().connect((b"8.8.8.8", 443))),
    ],
    ids=["address", "name", "datagram", "name of an address", "getnameinfo", "bytes"],
)
def test_another_machine_is_refused(host, reach):
    with pytest.raises(OSError, match=f"Tests must not .* {host}"):
        reach()
    assert network_guard.refused_hosts() == [host]


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST", "127.0.0.1", "127.1", "2130706433"])
def test_this_machine_can_be_reached(host):
    with socket.create_server(("127.0.0.1", 0)) as server:
        socket.create_connection((host, server.getsockname()[1]), timeout=5).close()
    assert network_guard.refused_hosts() == []


def test_this_machine_can_be_reached_by_a_host_in_bytes():
    with socket.create_server(("127.0.0.1", 0)) as server, socket.socket() as client:
        client.connect((b"127.0.0.1", server.getsockname()[1]))
    assert network_guard.refused_hosts() == []


_NAMES = "::1 localhost ip6-localhost # ip6-loopback"


@pytest.mark.parametrize(
    ("hosts", "name", "family", "outside"),
    [
        (_NAMES, "ip6-localhost", socket.AF_UNSPEC, False),
        (_NAMES, "IP6-Localhost", socket.AF_INET6, False),
        (_NAMES, "ip6-localhost", socket.AF_INET, True),
        (_NAMES, "ip6-loopback", socket.AF_UNSPEC, True),
        ("203.0.113.7 ip6-localhost", "ip6-localhost", socket.AF_UNSPEC, True),
        ("127.0.0.1 localhost", "LOCALHOST", socket.AF_INET, False),
        ("", "LOCALHOST", socket.AF_UNSPEC, True),
        ("127.0.0.1 localhost", "localhost", socket.AF_UNSPEC, False),
        ("127.0.0.1 localhost", "localhost", socket.AF_INET6, True),
        (None, "localhost", socket.AF_UNSPEC, False),
        (None, "ip6-localhost", socket.AF_UNSPEC, True),
    ],
)
def test_a_name_of_this_machine_must_be_in_the_hosts_file(
    tmp_path, monkeypatch, hosts, name, family, outside
):
    """Otherwise the lookup goes to a DNS server, which may answer with any address."""
    file = tmp_path / "hosts"
    if hosts is not None:
        file.write_text(hosts, encoding="utf-8")
    monkeypatch.setattr(network_guard, "_HOSTS_FILE", str(file))

    assert network_guard._is_outside(name, family) is outside


@pytest.mark.parametrize(
    "use",
    [
        lambda sock, target: sock.bind(target),
        lambda sock, target: sock.connect(target),
        lambda sock, target: sock.connect_ex(target),
        lambda sock, target: sock.sendto(b"x", target),
        lambda sock, target: sock.sendto(b"x", 0, target),
        lambda sock, target: sock.sendmsg([b"x"], [], 0, target),
    ],
    ids=["bind", "connect", "connect_ex", "sendto", "sendto with flags", "sendmsg"],
)
def test_a_socket_does_not_look_up_a_name(use):
    """Python looks the name up in C, before it calls the audit hook."""
    with socket.socket(type=socket.SOCK_DGRAM) as sock:
        with pytest.raises(OSError, match="Tests must not look up noname099.xyz"):
            use(sock, ("noname099.xyz", 443))
    assert network_guard.refused_hosts() == ["noname099.xyz"]


class _Address(NamedTuple):
    host: str
    port: int


@pytest.mark.parametrize("name", ["LOCALHOST", "ip6-localhost"])
@pytest.mark.parametrize("kind", [socket.socket, _socket.socket])
def test_a_name_for_the_other_family_is_refused(tmp_path, monkeypatch, name, kind):
    file = tmp_path / "hosts"
    file.write_text(f"127.0.0.1 {name}", encoding="utf-8")
    monkeypatch.setattr(network_guard, "_HOSTS_FILE", str(file))
    sock = kind(socket.AF_INET6, socket.SOCK_STREAM)
    # What the hook gets from ``_socket``, after a lookup; no test may cause that lookup.
    with pytest.raises(OSError, match=f"Tests must not .* {name}"):
        if kind is _socket.socket:
            network_guard._refuse_outside("socket.connect", (sock, (name, 9)))
        else:
            sock.connect(_Address(name, 9))
    sock.close()
    reason = "" if kind is _socket.socket else f" (not in {file} for this kind of address)"
    assert network_guard.refused_hosts() == [name + reason]


def test_a_socket_reaches_this_machine_by_name_without_a_lookup():
    with socket.create_server(("127.0.0.1", 0)) as server, socket.socket() as client:
        client.connect(("localhost", server.getsockname()[1]))
        assert client.getpeername() == server.getsockname()
    assert network_guard.refused_hosts() == []


@pytest.mark.parametrize(
    ("expression", "only_live"),
    [
        ("live", True),
        ("live and not contract", True),
        ("not contract and live", True),
        ("", False),
        ("not live", False),
        ("live or contract", False),
        ("live and contract or slow", False),
        ("not (contract and live and slow)", False),
    ],
)
def test_only_an_expression_for_live_tests_alone_is_exempt(expression, only_live):
    assert network_guard.only_live_tests(expression) is only_live


def test_litellm_itself_counts_tokens_with_its_packaged_files(tmp_path):
    """The guard sets this folder too, which would hide a download by the product."""
    code = "import litellm, os; litellm.token_counter(model='gpt-4', text='one two')"
    code += "; print(os.environ.get('TIKTOKEN_CACHE_DIR'))"
    env = {**os.environ, "TMPDIR": str(tmp_path)}  # no token files from earlier downloads
    guarded = env.pop("TIKTOKEN_CACHE_DIR")

    used = subprocess.check_output([sys.executable, "-c", code], env=env, text=True, timeout=120)

    assert used.strip() == guarded


_INNER = """
import os, socket, subprocess, sys
from unittest import mock

import litellm

REACH = "import socket; socket.create_connection(('8.8.8.8', 443), timeout=1)"

KEY_AT_IMPORT = os.environ.get("OPENAI_API_KEY")

def test_module_saw_no_key_at_import():
    assert KEY_AT_IMPORT is None

def test_sees_no_key():
    assert "OPENAI_API_KEY" not in os.environ

def test_child_sees_no_key():
    code = "import os; print(os.environ.get('OPENAI_API_KEY'))"
    assert subprocess.check_output([sys.executable, "-c", code], text=True).strip() == "None"

def test_may_set_a_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "made-up")
    assert os.environ["OPENAI_API_KEY"] == "made-up"

def test_leaves_a_key():
    os.environ["OPENAI_API_KEY"] = "made-up"

def test_after_a_left_key():
    assert "OPENAI_API_KEY" not in os.environ

def test_hides_the_error():
    try:
        exec(REACH)
    except OSError:
        pass

def test_child_hides_the_error():
    subprocess.run([sys.executable, "-c", REACH], stderr=subprocess.DEVNULL)

def test_child_without_the_name_of_the_file_is_refused():
    env = {"PYTHONPATH": os.environ["PYTHONPATH"]}
    child = subprocess.run([sys.executable, "-c", REACH], capture_output=True, env=env)
    assert b"Tests must not connect to 8.8.8.8" in child.stderr

def test_counts_tokens_and_puts_the_environment_back():
    with mock.patch.dict(os.environ):
        litellm.token_counter(model="gpt-4", text="one two")

def test_counts_tokens_with_another_file():
    assert litellm.token_counter(model="gpt-4o-mini", text="one two") == 2
"""


def _run_pytest(tmp_path, source, path, *options, **variables):
    """Run ``source`` in a pytest of its own, as somebody who has a key."""
    inner = tmp_path / "test_inner.py"
    inner.write_text(source, encoding="utf-8")
    env = {**os.environ, "OPENAI_API_KEY": "sk-fake"}
    env["PYTHONPATH"] = os.pathsep.join(map(str, path))
    env["TMPDIR"] = str(tmp_path)  # no token files from earlier downloads
    env.pop("TIKTOKEN_CACHE_DIR", None)
    env.update(variables)
    command = [sys.executable, "-m", "pytest", "-p", "conftest", "-rN", "-p", "no:cacheprovider"]
    result = subprocess.run(
        [*command, *options, str(inner)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    return result.stdout + result.stderr


# pytest-xdist starts its workers from a process that has the guard already.
@pytest.mark.parametrize(
    "path",
    [[TESTS], [TESTS / "network_guard" / "child", TESTS]],
    ids=["first process", "xdist worker"],
)
def test_a_test_that_hides_the_refusal_fails(tmp_path, path):
    # LiteLLM prefers this folder, if the person who runs the tests has set it.
    output = _run_pytest(tmp_path, _INNER, path, CUSTOM_TIKTOKEN_CACHE_DIR=str(tmp_path / "own"))

    assert "2 failed, 9 passed" in output, output
    assert "test_hides_the_error" in output
    assert "test_child_hides_the_error" in output
    assert output.count("The test tried to reach 8.8.8.8. Tests must stay") == 2


def test_live_tests_keep_their_keys(tmp_path):
    source = """
import os, pytest

@pytest.mark.live
def test_sees_the_key():
    assert os.environ["OPENAI_API_KEY"] == "sk-fake"
"""
    output = _run_pytest(tmp_path, source, [TESTS], "-m", "live and not contract")

    assert "1 passed" in output, output


_HIDES = """
import os, socket, subprocess, sys
REACH = "import socket; socket.create_connection(('8.8.8.8', 443), timeout=1)"

def child(**options):
    subprocess.run([sys.executable, "-c", REACH], stderr=subprocess.DEVNULL, **options)

def test_hides_the_error():
    try:
        exec(REACH)
    except OSError:
        pass

def test_child_hides_the_error():
    child()
"""


@pytest.mark.parametrize("options", [["-m", "live"], []], ids=["live", "guarded"])
@pytest.mark.parametrize("in_process", [False, True], ids=["child", "same process"])
def test_a_run_inside_a_test_leaves_the_record_alone(tmp_path, options, in_process):
    (tmp_path / "inner.py").write_text(
        "import pytest\n@pytest.mark.live\ndef test_inner(): pass\n", encoding="utf-8"
    )
    arguments = ["-p", "conftest", "-p", "no:cacheprovider", *options, "inner.py"]
    run = (
        f"import pytest; assert pytest.main({arguments}) == 0"
        if in_process
        else f"subprocess.run([sys.executable, '-m', 'pytest', *{arguments}], check=True)"
    )
    source = _HIDES.replace("def child", f"def test_0():\n    {run}\n\ndef child")

    output = _run_pytest(tmp_path, source, [TESTS])

    assert "2 failed, 1 passed" in output, output


@pytest.mark.parametrize(
    "change",
    [
        "patch.setenv('PYTHONPATH', '/nowhere')",
        "patch.delenv('PYTHONPATH')",
        "[patch.delenv(name) for name in list(os.environ) if name != 'PATH']",
        "patch.delenv('NETWORK_GUARD_LOG')",
    ],
    ids=["other path", "no path", "empty environment", "no record"],
)
def test_a_run_inside_a_test_that_changed_the_environment_guards_its_children(tmp_path, change):
    """The inner run is in the same process, and the test ignores its result."""
    (tmp_path / "inner.py").write_text(
        """
import subprocess, sys
REACH = "import socket; socket.create_connection(('8.8.8.8', 443), timeout=1)"

def test_child_hides_the_error():
    child = subprocess.run([sys.executable, "-c", REACH], capture_output=True)
    assert b"Tests must not connect to 8.8.8.8" in child.stderr
""",
        encoding="utf-8",
    )
    source = f"""
import os, pytest

def test_outer(monkeypatch):
    with monkeypatch.context() as patch:
        {change}
        pytest.main(["-p", "conftest", "-p", "no:cacheprovider", "inner.py"])
"""
    output = _run_pytest(tmp_path, source, [TESTS], "-s")

    assert "The test tried to reach 8.8.8.8. Tests must stay" in output, output
    assert "AssertionError" not in output, output


@pytest.mark.skipif(not hasattr(os, "fork"), reason="this system has no fork")
@pytest.mark.parametrize("options", [["-m", "live"], []], ids=["live", "guarded"])
@pytest.mark.parametrize("way", ["multiprocessing", "os.fork"])
def test_a_run_in_a_forked_process_leaves_the_record_alone(tmp_path, options, way):
    """A fork copies the variables of the guard, but it does not own the record."""
    (tmp_path / "inner.py").write_text(
        "import pytest\n@pytest.mark.live\ndef test_inner(): pass\n", encoding="utf-8"
    )
    arguments = ["-p", "conftest", "-p", "no:cacheprovider", *options, "inner.py"]
    fork = {
        "multiprocessing": f"""
    process = multiprocessing.get_context("fork").Process(target=pytest.main, args=({arguments},))
    process.start()
    process.join()
""",
        "os.fork": f"""
    process = os.fork()
    if not process:
        try:
            pytest.main({arguments})
        finally:
            os._exit(0)
    os.waitpid(process, 0)
""",
    }[way]
    source = (
        _HIDES
        + f"""
import multiprocessing, pytest

def test_hides_the_error_before_the_fork():
    test_hides_the_error()
{fork}
def test_reaches_nothing():
    pass
"""
    )
    output = _run_pytest(tmp_path, source, [TESTS])

    assert "3 failed, 1 passed" in output, output


def test_a_folder_with_a_similar_name_does_not_get_the_record(tmp_path):
    (tmp_path / "network-guard-gaps").mkdir()
    source = (
        _HIDES
        + """
def test_child_with_a_longer_path():
    path = os.pathsep.join([os.path.abspath("network-guard-gaps"), os.environ["PYTHONPATH"]])
    child(env={**os.environ, "PYTHONPATH": path})
"""
    )
    output = _run_pytest(tmp_path, source, [TESTS])

    assert "3 failed" in output, output
    assert list((tmp_path / "network-guard-gaps").iterdir()) == []


def test_a_missing_record_is_an_error(tmp_path):
    lose = """def test_0():
    import network_guard
    os.unlink(network_guard._log)

def child"""
    output = _run_pytest(tmp_path, _HIDES.replace("def child", lose), [TESTS])

    assert "FileNotFoundError" in output, output
    assert "3 passed" not in output, output


def test_a_relative_temporary_folder_keeps_the_record(tmp_path):
    """Python 3.11 gives a relative path then."""
    source = (
        _HIDES
        + """
def test_child_elsewhere():
    child(cwd="/")

def test_after_a_change_of_the_folder(monkeypatch):
    monkeypatch.chdir("/")
    test_hides_the_error()
"""
    )
    output = _run_pytest(tmp_path, source, [TESTS], TMPDIR=".")

    assert "4 failed" in output, output


def test_a_temporary_folder_with_a_colon_keeps_the_record(tmp_path):
    folder = tmp_path / "a:b"
    try:
        folder.mkdir()
    except OSError:
        pytest.skip("this system does not allow such a name")

    output = _run_pytest(tmp_path, _HIDES, [TESTS], TMPDIR=str(folder))

    assert "2 failed" in output, output


def test_a_process_that_starts_after_the_run_is_refused(tmp_path):
    source = """
import json, os
def test_leaves_its_environment():
    with open("environment.json", "w") as file:
        json.dump(dict(os.environ), file)
"""
    assert "1 passed" in _run_pytest(tmp_path, source, [TESTS])
    env = json.loads((tmp_path / "environment.json").read_text(encoding="utf-8"))
    code = "import socket; socket.create_connection(('8.8.8.8', 443), timeout=1)"

    late = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)

    assert "Tests must not connect to 8.8.8.8" in late.stderr


def test_a_test_that_replaces_file_functions_keeps_the_record(tmp_path):
    source = (
        _HIDES
        + """
import builtins, pytest

def full(*args, **kwargs):
    raise OSError(28, "No space left on device")

@pytest.mark.parametrize("owner, name", [(os, "open"), (os, "write"), (builtins, "open")])
def test_replaced(monkeypatch, owner, name):
    with monkeypatch.context() as patch:
        patch.setattr(owner, name, full)
        test_hides_the_error()

def test_replaced_write_does_nothing(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(os, "write", lambda file, data: len(data))
        test_hides_the_error()
"""
    )
    output = _run_pytest(tmp_path, source, [TESTS])

    assert "6 failed" in output, output
