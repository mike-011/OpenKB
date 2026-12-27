"""What OpenKB CE sends to a local Ollama (#668).

A fake Ollama server on 127.0.0.1 records every request of ``add``, ``query``,
one REST chat turn and one REST query. An old ``generation:`` block must not
change a single request, and OpenKB CE sets no ``options`` of its own.

The terminal chat is left out: it does not reach Ollama at all yet (#558).
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.cli import cli

_ANSWER = json.dumps(
    {"description": "A note.", "content": "Green.", "create": [], "update": [], "related": []}
)
_OLD_SETTING = (
    "generation:\n  temperature: 0.2\n  top_p: 0.9\n  options: {seed: 42, num_predict: 500}\n"
)
_AGENT_KEYS = {"messages", "model", "options", "stream", "tools"}


@pytest.fixture
def ollama(monkeypatch):
    """A fake Ollama server; yields ``(url, requests)`` as ``(path, body)`` pairs."""
    requests: list[tuple[str, dict]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            end = {"model": "m", "done": True, "done_reason": "stop"}
            end |= {"prompt_eval_count": 1, "eval_count": 1}
            reply = {**end, "message": {"role": "assistant", "content": _ANSWER}}
            lines = [reply]
            if body.get("stream"):
                last = {**end, "message": {"role": "assistant", "content": ""}}
                lines = [{**reply, "done": False}, last]
            payload = "".join(json.dumps(line) + "\n" for line in lines).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("OLLAMA_API_BASE", url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1")
    yield url, requests
    server.shutdown()
    server.server_close()
    thread.join()


def _record(monkeypatch, root, ollama, model: str, setting: str) -> dict[str, list[dict]]:
    """Use a new KB in *root* and return the ``/api/chat`` bodies of each step."""
    url, requests = ollama
    kb = root / "kb"
    for folder in (".openkb", "raw", "wiki/sources/images", "wiki/summaries", "wiki/concepts"):
        (kb / folder).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text(f"model: {model}\n{setting}", encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    (kb / ".env").write_text(f"OLLAMA_API_BASE={url}\n", encoding="utf-8")
    (root / "lamp.md").write_text("# The lamp\n\nThe lamp is green.\n", encoding="utf-8")
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda name: kb)
    client = TestClient(create_app(), base_url="http://localhost")

    def command(*args):
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb), *args])
        assert result.exit_code == 0, result.output

    def post(endpoint, field):
        response = client.post(
            f"/api/v1/{endpoint}",
            json={"kb": "k", field: "What colour is the lamp?", "stream": False},
            headers={"Authorization": "Bearer secret"},
        )
        assert response.status_code == 200, response.text

    steps = {
        "add": lambda: command("add", str(root / "lamp.md")),
        "query": lambda: command("query", "What colour is the lamp?"),
        "chat": lambda: post("chat", "message"),
        "rest": lambda: post("query", "question"),
    }
    recorded = {}
    for step, run in steps.items():
        requests.clear()
        run()
        # The two runs differ only in their folder and in the time.
        text = json.dumps([body for path, body in requests if path == "/api/chat"])
        text = text.replace(str(root), "<root>")
        recorded[step] = json.loads(re.sub(r"\d{4}-\d\d-\d\d( \d\d:\d\d(:\d\d)?)?", "<t>", text))
    return recorded


@pytest.mark.parametrize("model", ["ollama/m", "ollama_chat/m"])
def test_old_generation_block_changes_no_request(monkeypatch, tmp_path, ollama, model):
    without = _record(monkeypatch, tmp_path / "without", ollama, model, "")
    old = _record(monkeypatch, tmp_path / "old", ollama, model, _OLD_SETTING)

    assert old == without
    for step, bodies in old.items():
        assert bodies, step
        for body in bodies:
            assert body["model"] == "m"
            assert body["options"] == {}
            if step == "add":
                assert set(body) == {"format", "messages", "model", "options", "stream"}
            else:
                assert set(body) == _AGENT_KEYS
