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
    ],
    ids=["address", "name", "datagram", "name of an address"],
)
def test_another_machine_is_refused(host, reach):
    with pytest.raises(OSError, match=f"Tests must not .* {host}"):
        reach()
    assert network_guard.refused_hosts() == [host]


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "127.1", "2130706433"])
def test_this_machine_can_be_reached(host):
    with socket.create_server(("127.0.0.1", 0)) as server:
        socket.create_connection((host, server.getsockname()[1]), timeout=5).close()
    assert network_guard.refused_hosts() == []


_INNER = """
import os, socket, subprocess, sys
from unittest import mock

import litellm

REACH = "import socket; socket.create_connection(('8.8.8.8', 443), timeout=1)"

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

def test_counts_tokens_and_puts_the_environment_back():
    with mock.patch.dict(os.environ):
        litellm.token_counter(model="gpt-4", text="one two")

def test_counts_tokens_with_another_file():
    assert litellm.token_counter(model="gpt-4o-mini", text="one two") == 2
"""


# pytest-xdist starts its workers from a process that has the guard already.
@pytest.mark.parametrize(
    "path",
    [[TESTS], [TESTS / "network_guard" / "child", TESTS]],
    ids=["first process", "xdist worker"],
)
def test_a_test_that_hides_the_refusal_fails(tmp_path, path):
    inner = tmp_path / "test_inner.py"
    inner.write_text(_INNER, encoding="utf-8")
    env = {**os.environ, "OPENAI_API_KEY": "sk-fake"}
    env["PYTHONPATH"] = os.pathsep.join(map(str, path))
    env["TMPDIR"] = str(tmp_path)  # no token files from earlier downloads
    env.pop("TIKTOKEN_CACHE_DIR", None)
    command = [sys.executable, "-m", "pytest", "-p", "conftest", "-rN", "-p", "no:cacheprovider"]

    result = subprocess.run(
        [*command, str(inner)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300
    )

    assert "2 failed, 7 passed" in result.stdout, result.stdout
    assert "test_hides_the_error" in result.stdout
    assert "test_child_hides_the_error" in result.stdout
    assert result.stdout.count("The test tried to reach 8.8.8.8. Tests must stay") == 2
