"""No test uses the keys of the environment or reaches another machine (#957)."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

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
    monkeypatch.setattr(network_guard, "_HOSTS_FILE", file)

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

def test_child_with_an_environment_of_its_own_hides_the_error():
    env = {"PYTHONPATH": os.environ["PYTHONPATH"]}
    subprocess.run([sys.executable, "-c", REACH], stderr=subprocess.DEVNULL, env=env)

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

    assert "3 failed, 8 passed" in output, output
    assert "test_hides_the_error" in output
    assert "test_child_hides_the_error" in output
    assert "test_child_with_an_environment_of_its_own_hides_the_error" in output
    assert output.count("The test tried to reach 8.8.8.8. Tests must stay") == 3


def test_live_tests_keep_their_keys(tmp_path):
    source = """
import os, pytest

@pytest.mark.live
def test_sees_the_key():
    assert os.environ["OPENAI_API_KEY"] == "sk-fake"
"""
    output = _run_pytest(tmp_path, source, [TESTS], "-m", "live and not contract")

    assert "1 passed" in output, output


def test_a_temporary_folder_that_a_child_cannot_find_stops_the_run(tmp_path):
    folder = tmp_path / f"a{os.pathsep}b"
    try:
        folder.mkdir()
    except OSError:
        pytest.skip("this system does not allow such a name")

    output = _run_pytest(tmp_path, _INNER, [TESTS], TMPDIR=str(folder))

    assert "ERROR: The tests cannot run with" in output, output
    assert " passed" not in output, output
