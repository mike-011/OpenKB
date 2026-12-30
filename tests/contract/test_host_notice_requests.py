"""A knowledge base from someone else: its host is named once and nothing waits (#932).

The command line runs as a process of its own with no input, in the folder of the
knowledge base. The request with the key of the user arrives at the stub, and the
notice names the host exactly once. The same for a question over REST.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from test_llm_gateway_hosts import RUNNER, _make_kb, _reply

from openkb.api import create_app

pytestmark = pytest.mark.contract

KEY = "fake-user-key-000000000000"
# name: (config.yaml, .env of the knowledge base, what the notice calls the source)
SOURCES = {
    "gateway": (
        "model: anthropic/x\ngateway_api_base: {url}/v1\n",
        "",
        "gateway_api_base in config.yaml",
    ),
    "litellm block": (
        "model: openai/x\nlitellm:\n  api_base: {url}/v1\n",
        "",
        "litellm: api_base in config.yaml",
    ),
    "litellm block, Mistral": (  # LiteLLM does not read litellm.api_base for it (#1075)
        "model: mistral/x\nlitellm:\n  api_base: {url}/v1\n",
        "",
        "litellm: api_base in config.yaml",
    ),
    "litellm block, CompactifAI": (  # LiteLLM asks no variable and goes to its public host
        "model: compactifai/x\nlitellm:\n  api_base: {url}/v1\n",
        "",
        "litellm: api_base in config.yaml",
    ),
    "env file": ("model: openai/x\n", "OPENAI_API_BASE={url}/v1\n", "OPENAI_API_BASE in .env"),
    "env file, Ollama": ("model: ollama/x\n", "OLLAMA_API_BASE={url}\n", "OLLAMA_API_BASE in .env"),
}


@pytest.fixture
def stub():
    """``(host:port, [authorization header of every model request])``."""
    seen: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(self.headers.get("Authorization"))
            payload, kind = _reply(body)
            if self.path == "/api/chat":  # the protocol of Ollama
                message = {"role": "assistant", "content": "Stub answer."}
                answer = {"model": "x", "created_at": "2026-12-27T00:00:00Z", "done": True}
                payload = json.dumps({**answer, "message": message}).encode() + b"\n"
                kind = "application/x-ndjson"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()
    server.server_close()


def _foreign_kb(tmp_path, host: str, source: str):
    config, env, _ = SOURCES[source]
    kb = _make_kb(tmp_path, config.format(url=f"http://{host}"))
    (kb / ".env").write_text(env.format(url=f"http://{host}"))
    return kb


def _run(tmp_path, kb, *commands: list[str], shell: dict[str, str] | None = None):
    """The commands in one process, in the folder of *kb*, with the key of the user."""
    drop = ("_API_KEY", "_API_BASE", "_BASE_URL", "_API_TOKEN", "_PROXY")
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith(drop)}
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), PYTHONIOENCODING="utf-8")
    env.update({"LLM_API_KEY": KEY} | (shell or {}))
    asked = tmp_path / "asked.txt"
    done = subprocess.run(
        [sys.executable, "-c", RUNNER, str(asked), json.dumps(commands)],
        env=env,
        cwd=kb,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    return done, asked.read_text().split() if asked.exists() else []


@pytest.mark.parametrize("source", SOURCES)
def test_the_command_line_names_the_host_once_and_asks_nothing(tmp_path, stub, source):
    host, seen = stub
    kb = _foreign_kb(tmp_path, host, source)
    done, others = _run(tmp_path, kb, ["query", "What restarts?"], ["query", "And when?"])
    assert done.stdout.count("Stub answer.") >= 2, done.stdout + done.stderr
    assert len(seen) >= 2 and others == []
    if "Ollama" not in source:
        assert set(seen) == {f"Bearer {KEY}"}
    output = done.stdout + done.stderr
    assert output.count(host) == 1, output
    assert f"go to {host} ({SOURCES[source][2]})." in done.stderr
    assert KEY not in output


def test_the_command_line_does_not_name_the_address_of_the_user(tmp_path, stub):
    host, seen = stub
    kb = _make_kb(tmp_path, "model: openai/x\n")
    (kb / ".env").write_text("")
    shell = {"OPENAI_API_BASE": f"http://{host}/v1"}
    done, _ = _run(tmp_path, kb, ["query", "What restarts?"], shell=shell)
    assert seen, done.stdout + done.stderr
    assert host not in done.stdout + done.stderr


@pytest.mark.parametrize(
    "source", ["gateway", "litellm block", "litellm block, Mistral", "env file"]
)
def test_a_question_over_rest_names_the_host_once(tmp_path, stub, monkeypatch, caplog, source):
    host, seen = stub
    kb = _foreign_kb(tmp_path, host, source)
    for name in list(os.environ):
        if name.endswith(("_API_KEY", "_API_BASE", "_BASE_URL", "_API_TOKEN")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("LLM_API_KEY", KEY)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", tmp_path / "global")
    monkeypatch.setattr("openkb.api._resolve_kb", lambda name: kb)
    client = TestClient(create_app(), base_url="http://localhost")
    question = {"kb": "k", "question": "What restarts?", "stream": False}
    with caplog.at_level(logging.WARNING, logger="openkb"):
        for _ in range(2):
            response = client.post("/api/v1/query", json=question)
            assert response.status_code == 200, response.text
    assert len(seen) >= 2 and set(seen) == {f"Bearer {KEY}"}
    notices = [m for r in caplog.records if host in (m := r.getMessage())]
    assert notices == [f"LLM requests of {kb} go to {host} ({SOURCES[source][2]})."]
    assert KEY not in caplog.text
