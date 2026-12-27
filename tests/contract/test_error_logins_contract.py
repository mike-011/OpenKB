"""A failed request does not show the login of the address in its error (#950).

The command line runs as a process of its own. The address has a "/" in its password,
so the HTTP client of LiteLLM reads a part of the password as the port and names it.
Nothing is sent: the address cannot be read.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from test_llm_gateway_hosts import RUNNER, _make_kb, _pdf

from openkb.api import create_app

pytestmark = pytest.mark.contract

ADDRESS = "http://u:s3cretpw/zz9q@127.0.0.1:9"
# name: (config.yaml, .env of the knowledge base)
PLACES = {
    "proxy": ("model: openai/x\n", f"HTTPS_PROXY={ADDRESS}\n"),
    "OPENAI_API_BASE": ("model: openai/x\n", f"OPENAI_API_BASE={ADDRESS}/v1\n"),
    "OLLAMA_API_BASE": ("model: ollama/x\n", f"OLLAMA_API_BASE={ADDRESS}\n"),
    "litellm block": (f"model: openai/x\nlitellm:\n  api_base: {ADDRESS}/v1\n", ""),
    "gateway": (f"model: x\ngateway_api_base: {ADDRESS}/v1\n", ""),
}
FAST = "from openkb.agent import retry_policy\nretry_policy.backoff_seconds = lambda attempt: 0\n"


def _clean(text: str) -> bool:
    return "s3cretpw" not in text and "zz9q" not in text


@pytest.mark.parametrize("place", PLACES)
def test_no_command_and_no_file_shows_the_login(tmp_path, place):
    config, env_file = PLACES[place]
    kb = _make_kb(tmp_path, config)
    (kb / ".env").write_text(env_file)
    _pdf(kb / "long.pdf", 25)
    (kb / "wiki" / "concepts" / "restart.md").write_text(
        "# Restart\n\nEvery night.\n"
    )  # for the skill
    drop = ("_API_KEY", "_API_BASE", "_BASE_URL", "_API_TOKEN", "_PROXY")
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith(drop)}
    env.update(LLM_API_KEY="fake-key-0000", PYTHONIOENCODING="utf-8")
    commands = [
        ["-v", "add", str(kb / "notes.md")],
        ["-v", "add", str(kb / "long.pdf")],
        ["query", "What restarts?"],
        ["skill", "new", "steps", "Explain the restart"],
        ["chat"],
    ]
    asked = tmp_path / "asked.txt"
    # A process for each command: an error of the settings ends it.
    for command in commands:
        done = subprocess.run(
            [sys.executable, "-c", FAST + RUNNER, str(asked), json.dumps([command])],
            env=env,
            cwd=kb,
            input="What restarts?\n/exit\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        output = done.stdout + done.stderr
        assert "error" in output.lower(), output  # it did fail
        assert _clean(output), output
    for path in kb.rglob("*"):
        if path.is_file() and path.name not in (".env", "config.yaml"):
            assert _clean(path.read_bytes().decode("latin-1")), path


def test_the_server_log_and_the_answer_are_clean(tmp_path, monkeypatch, caplog):
    """The address is only in the ``.env`` of the knowledge base, not in the server's."""
    config, env_file = PLACES["OPENAI_API_BASE"]
    kb = _make_kb(tmp_path, config)
    (kb / ".env").write_text(f"LLM_API_KEY=fake-key-0000\n{env_file}")
    for name in list(os.environ):
        if name.upper().endswith(("_API_BASE", "_BASE_URL", "_API_TOKEN", "_PROXY")):
            monkeypatch.delenv(name)
    monkeypatch.setattr("openkb.api._resolve_kb", lambda name: kb)
    monkeypatch.setattr("openkb.agent.retry_policy.backoff_seconds", lambda attempt: 0)
    factory = logging.getLogRecordFactory()
    try:
        client = TestClient(create_app(), base_url="http://localhost")
        with caplog.at_level(logging.DEBUG, logger="openkb"):
            question = {"kb": "k", "question": "What restarts?", "stream": False}
            response = client.post("/api/v1/query", json=question)
    finally:
        logging.setLogRecordFactory(factory)
    assert response.status_code == 500 and _clean(response.text)
    assert "Invalid port: '***'" in caplog.text and _clean(caplog.text)
