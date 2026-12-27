"""No model name takes a request past the gateway of a knowledge base (#423).

The command line runs as a process of its own. Two HTTP stubs stand for the
gateway and for a provider; the shell points the address variables of all
providers at the second one. The process writes down every other host it asks
for and gets no answer from it, so a request that LiteLLM builds for
``api.anthropic.com`` shows here too.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = pytest.mark.contract

KEY = "fake-gateway-key-000000000000"

# ``model`` in config.yaml -> the name the gateway must receive.
NAMES = {
    "openai/local/qwen3-8b": "local/qwen3-8b",
    "anthropic/claude-sonnet-4-5": "anthropic/claude-sonnet-4-5",
    "mistral/mistral-large-latest": "mistral/mistral-large-latest",
    "gemini/gemini-2.5-pro": "gemini/gemini-2.5-pro",
    "ollama/llama3": "ollama/llama3",
    "openrouter/anthropic/claude-sonnet": "openrouter/anthropic/claude-sonnet",
    "qwen3-8b": "qwen3-8b",
}
PROVIDER_VARS = (
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "ANTHROPIC_API_BASE",
    "ANTHROPIC_BASE_URL",
    "MISTRAL_API_BASE",
    "GEMINI_API_BASE",
    "OLLAMA_API_BASE",
    "OPENROUTER_API_BASE",
)
ANSWER = json.dumps(
    {"description": "d", "content": "Stub answer.", "create": [], "update": [], "related": []}
)

# Runs ``openkb`` once per argument list. No host but 127.0.0.1 is reachable.
RUNNER = """
import json, socket, sys
real = socket.getaddrinfo
def getaddrinfo(host, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if name in (None, "127.0.0.1", "localhost"):
        return real(host, *args, **kwargs)
    with open(sys.argv[1], "a") as asked:
        asked.write(f"{name}\\n")
    raise socket.gaierror("blocked by the test")
socket.getaddrinfo = getaddrinfo
from openkb.cli import cli
for args in json.loads(sys.argv[2]):
    try:
        cli(args, standalone_mode=False)
    except SystemExit:
        pass
"""


def _reply(body: dict) -> tuple[bytes, str]:
    base = {"id": "x", "created": 0, "model": body.get("model")}
    if body.get("stream"):
        head = {**base, "object": "chat.completion.chunk"}
        chunks = [
            {"index": 0, "delta": {"role": "assistant", "content": ANSWER}},
            {"index": 0, "delta": {}, "finish_reason": "stop"},
        ]
        data = "".join(f"data: {json.dumps({**head, 'choices': [c]})}\n\n" for c in chunks)
        return (data + "data: [DONE]\n\n").encode(), "text/event-stream"
    message = {"role": "assistant", "content": ANSWER}
    choice = {"index": 0, "message": message, "finish_reason": "stop"}
    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
    full = {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
    return json.dumps(full).encode(), "application/json"


@pytest.fixture
def servers():
    """Three stubs: ``{name: (address, [(path, model, headers), ...])}``.

    They do not have the model ``missing``.
    """
    running, result = [], {}
    for name in ("gateway", "provider", "proxy"):
        seen: list[tuple[str, str, dict]] = []

        class Handler(BaseHTTPRequestHandler):
            requests = seen
            timeout = 30  # a client that sends no request does not hold the test

            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                headers = {name.lower(): value for name, value in self.headers.items()}
                self.requests.append((self.path, body.get("model"), headers))
                payload, kind = _reply(body)
                self.send_response(404 if body.get("model") == "missing" else 200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        result[name] = (f"http://127.0.0.1:{server.server_address[1]}", seen)
    yield result
    for server in running:
        server.shutdown()
        server.server_close()


def _make_kb(tmp_path, config: str):
    kb = tmp_path / "kb"
    for part in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / part).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text(config)
    (kb / ".openkb" / "hashes.json").write_text("{}")
    (kb / "wiki" / "index.md").write_text("# Index\n\n## Documents\n\n## Concepts\n")
    (kb / ".env").write_text(f"LLM_API_KEY={KEY}\n")
    (kb / "notes.md").write_text("# Notes\n\nThe sample device restarts every night.\n")
    return kb


def _openkb(tmp_path, kb, provider: str, *commands: list[str], stdin: str = ""):
    """Run the commands in one new process; returns it and the other hosts it asked for."""
    drop = ("_API_KEY", "_API_BASE", "_BASE_URL", "_API_TOKEN")
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith((*drop, "_PROXY"))}
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), PYTHONIOENCODING="utf-8")
    env.update(dict.fromkeys(PROVIDER_VARS, provider))
    asked = tmp_path / "asked.txt"
    args = json.dumps([["--kb-dir", str(kb), *command] for command in commands])
    done = subprocess.run(
        [sys.executable, "-c", RUNNER, str(asked), args],
        env=env,
        cwd=tmp_path,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    return done, asked.read_text().split() if asked.exists() else []


def _assert_only_the_gateway(servers, others: list[str], name: str) -> None:
    assert others == []
    assert servers["provider"][1] == servers["proxy"][1] == []
    seen = servers["gateway"][1]
    assert seen, "nothing reached the gateway"
    assert {(path, model) for path, model, _ in seen} == {("/v1/chat/completions", name)}
    assert {headers.get("authorization") for _, _, headers in seen} == {f"Bearer {KEY}"}


@pytest.mark.parametrize("model,name", NAMES.items())
def test_add_and_query_ask_only_the_gateway(tmp_path, servers, model, name):
    kb = _make_kb(tmp_path, f"model: {model}\ngateway_api_base: {servers['gateway'][0]}/v1\n")
    done, others = _openkb(
        tmp_path,
        kb,
        servers["provider"][0],
        ["add", str(kb / "notes.md")],
        ["query", "What restarts?"],
    )
    assert "[OK]" in done.stdout and "Stub answer." in done.stdout, done.stdout + done.stderr
    _assert_only_the_gateway(servers, others, name)


def _pdf(path, pages: int) -> None:
    import pymupdf

    with pymupdf.open() as doc:
        for number in range(1, pages + 1):
            page = doc.new_page()
            page.insert_text((72, 72), f"Chapter {number}", fontsize=20)
            page.insert_text((72, 110), "The sample device restarts every night.")
        doc.save(path)


def test_every_other_command_asks_only_the_gateway(tmp_path, servers):
    """Chat, lint, recompile, skills, decks and the PageIndex calls for a long PDF."""
    model = "anthropic/claude-sonnet-4-5"
    kb = _make_kb(tmp_path, f"model: {model}\ngateway_api_base: {servers['gateway'][0]}/v1\n")
    _pdf(kb / "long.pdf", 25)
    skill = kb / "output" / "skills" / "ready-skill"
    skill.mkdir(parents=True)
    head = "---\nname: ready-skill\ndescription: Explains the sample device.\n---\n"
    (skill / "SKILL.md").write_text(f"{head}\n# Ready skill\n\nIt restarts every night.\n")
    notes = ["add", str(kb / "notes.md")]
    for command in (
        ["add", str(kb / "long.pdf")],
        ["recompile", "--all", "--yes"],
        ["lint"],
        ["skill", "new", "sample-skill", "Explain the sample device"],
        ["skill", "eval", "ready-skill"],
        ["deck", "new", "sample-deck", "Show the sample device"],
        ["chat"],
    ):
        before = len(servers["gateway"][1])
        first = [notes] if before == 0 else []
        stdin = "What restarts?\n" if command == ["chat"] else ""
        done, others = _openkb(tmp_path, kb, servers["provider"][0], *first, command, stdin=stdin)
        assert len(servers["gateway"][1]) > before, (command, done.stdout, done.stderr)
        _assert_only_the_gateway(servers, others, model)
