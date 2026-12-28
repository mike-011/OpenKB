"""No test uses the keys of the environment or reaches another machine (#957)."""

from __future__ import annotations

import contextlib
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


@pytest.mark.parametrize("name", ["ip6-localhost", "IP6-Loopback"])
def test_a_name_of_this_machine_can_be_looked_up(name):
    with contextlib.suppress(socket.gaierror):  # not every hosts file has it
        socket.getaddrinfo(name, 80)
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


def _run_pytest(tmp_path, source, path, *options):
    """Run ``source`` in a pytest of its own, as somebody who has a key."""
    inner = tmp_path / "test_inner.py"
    inner.write_text(source, encoding="utf-8")
    env = {**os.environ, "OPENAI_API_KEY": "sk-fake"}
    env["PYTHONPATH"] = os.pathsep.join(map(str, path))
    env["TMPDIR"] = str(tmp_path)  # no token files from earlier downloads
    env.pop("TIKTOKEN_CACHE_DIR", None)
    command = [sys.executable, "-m", "pytest", "-p", "conftest", "-rN", "-p", "no:cacheprovider"]
    return subprocess.run(
        [*command, *options, str(inner)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    ).stdout


# pytest-xdist starts its workers from a process that has the guard already.
@pytest.mark.parametrize(
    "path",
    [[TESTS], [TESTS / "network_guard" / "child", TESTS]],
    ids=["first process", "xdist worker"],
)
def test_a_test_that_hides_the_refusal_fails(tmp_path, path):
    output = _run_pytest(tmp_path, _INNER, path)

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
