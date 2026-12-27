"""One process talks to ONE LLM endpoint (#222 follow-up, re-review #387 D2).

The resolver (``openkb.llm_endpoint``), the CLI apply step
(``cli._setup_llm_key``), the bare LLM calls in ``agent.compiler`` and the
Agents-SDK path (``agent.query``) each used to carry their own order of the
shell environment and the KB ``.env``. With an ``ollama_chat/*`` model, the KB
``.env`` pointing at server B and the shell at server A, one ``openkb add``
sent ``/api/chat`` to A and ``/api/show`` to B, and ``query`` went to B.

These tests drive the real pinned ``litellm`` and the real Agents SDK against
two in-process fake servers and assert that every request of one process lands
on the same server, for every (model family) x (where the base is set):

* CLI process - the documented order: shell environment, then ``<kb>/.env``,
  then the global ``.env`` (README, examples/configuration/README.md).
* REST request - the per-KB order of the credential bundle: ``<kb>/.env``,
  then the server's process environment, then the global ``.env``.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator

import pytest

MESSAGES = [{"role": "user", "content": "hi"}]
OLLAMA = "ollama_chat/fake-model"
OPENAI = "openai/fake-model"
ANSWER = "The answer is 42."


class _FakeLlm(BaseHTTPRequestHandler):
    """Minimal Ollama-native + OpenAI-compatible server that records its hits."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        pass

    def _send(self, body: Any, ctype: str = "application/json") -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self.server.hits.append(self.path)  # type: ignore[attr-defined]
        self._send({"models": [], "data": [], "version": "0.0.0-fake"})

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        self.server.hits.append(self.path)  # type: ignore[attr-defined]
        if self.path.startswith("/api/show"):
            self._send({"template": "", "capabilities": ["completion", "tools"], "model_info": {}})
        elif self.path.startswith("/api/chat"):
            msg = {
                "model": body.get("model"),
                "created_at": "2026-01-01T00:00:00Z",
                "message": {"role": "assistant", "content": ANSWER},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 5,
                "eval_count": 5,
            }
            if body.get("stream"):
                first = dict(msg, done=False)
                first.pop("done_reason")
                last = dict(msg, message={"role": "assistant", "content": ""})
                lines = json.dumps(first) + "\n" + json.dumps(last) + "\n"
                self._send(lines.encode(), "application/x-ndjson")
            else:
                self._send(msg)
        else:  # OpenAI-compatible /chat/completions
            base = {"id": "chatcmpl-fake", "created": 1, "model": body.get("model") or "fake"}
            usage = {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}
            if body.get("stream"):
                kind = "chat.completion.chunk"
                delta = {"role": "assistant", "content": ANSWER}
                chunks = [
                    dict(base, object=kind, choices=[{"index": 0, "delta": delta}]),
                    dict(
                        base,
                        object=kind,
                        choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    ),
                    dict(base, object=kind, choices=[], usage=usage),
                ]
                data = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks)
                self._send((data + "data: [DONE]\n\n").encode(), "text/event-stream")
            else:
                message = {"role": "assistant", "content": ANSWER}
                choice = {"index": 0, "message": message, "finish_reason": "stop"}
                self._send(dict(base, object="chat.completion", choices=[choice], usage=usage))


class _Server:
    def __init__(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLlm)
        self.httpd.hits = []  # type: ignore[attr-defined]
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        # The default looks for the stop signal every 0.5 s, and close() waits for that.
        threading.Thread(target=self.httpd.serve_forever, args=(0.01,), daemon=True).start()

    @property
    def hits(self) -> list[str]:
        return self.httpd.hits  # type: ignore[attr-defined]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servers(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, _Server]]:
    """Two fake servers plus a process environment that holds no endpoint, key
    or proxy. ``_setup_llm_key`` writes ``os.environ`` and ``litellm.api_key``
    directly, so both are snapshotted and restored here."""
    import litellm
    from agents import set_tracing_disabled

    import openkb.config as config_mod
    import openkb.local_server as local_server

    env_before = dict(os.environ)
    key_before = litellm.api_key
    set_tracing_disabled(True)
    monkeypatch.setattr(config_mod, "GLOBAL_CONFIG_DIR", tmp_path / "no-global")
    monkeypatch.setattr(local_server, "detect_local_api_base", lambda **_: None)
    for name in list(os.environ):
        if name.endswith(("_API_KEY", "_API_BASE")) or name.lower().endswith("_proxy"):
            del os.environ[name]
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    pair = {"A": _Server(), "B": _Server()}
    try:
        yield pair
    finally:
        for server in pair.values():
            server.close()
        os.environ.clear()
        os.environ.update(env_before)
        litellm.api_key = key_before


def _make_kb(tmp_path: Any, model: str, env: dict[str, str]) -> Any:
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / "wiki").mkdir()
    (kb / ".openkb" / "config.yaml").write_text(f"model: {model}\n", encoding="utf-8")
    body = "".join(f"{k}={v}\n" for k, v in env.items())
    (kb / ".env").write_text(body, encoding="utf-8")
    return kb


def _place(
    servers: dict[str, _Server], kb_env: dict[str, str], where: str, shell_var: str, kb_var: str
) -> None:
    """Shell points at server A, the KB ``.env`` at server B."""
    if where in ("shell", "both"):
        os.environ[shell_var] = servers["A"].base
    if where in ("kb", "both"):
        kb_env[kb_var] = servers["B"].base


def _run_cli_process(kb: Any, model: str) -> None:
    """Every LLM call site a CLI command can reach, in one process."""
    from openkb.agent.compiler import _llm_call, _llm_call_async
    from openkb.agent.query import run_query
    from openkb.cli import _setup_llm_key

    _setup_llm_key(kb)
    assert _llm_call(model, MESSAGES, "sync") == ANSWER  # `add`: bare sync call
    assert asyncio.run(_llm_call_async(model, MESSAGES, "async")) == ANSWER  # `add`: async
    asyncio.run(run_query("q", kb, model))  # `query` / `chat` / `lint`: Agents SDK


def _run_rest_request(kb: Any, model: str) -> None:
    """Every LLM call site one REST request can reach, with its bundle."""
    from openkb.agent.compiler import _llm_call, _llm_call_async
    from openkb.agent.query import build_run_config_from_bundle, run_query
    from openkb.config import resolve_credential_bundle

    bundle = resolve_credential_bundle(kb)
    run_config = build_run_config_from_bundle(model, bundle)
    assert _llm_call(model, MESSAGES, "sync", bundle=bundle) == ANSWER
    assert asyncio.run(_llm_call_async(model, MESSAGES, "async", bundle=bundle)) == ANSWER
    asyncio.run(run_query("q", kb, model, run_config=run_config, bundle=bundle))


def _assert_single_endpoint(servers: dict[str, _Server], expected: str, model: str) -> None:
    other = "B" if expected == "A" else "A"
    chat_path = "/api/chat" if model == OLLAMA else "/chat/completions"
    assert servers[other].hits == [], f"server {other} must see nothing: {servers[other].hits}"
    # sync + async bare calls and at least one Agents-SDK call
    assert sum(path.startswith(chat_path) for path in servers[expected].hits) >= 3


# The CLI order is the documented user contract: the shell wins over <kb>/.env.
CLI_EXPECTED = {"shell": "A", "kb": "B", "both": "A"}
# The REST bundle is per-KB: <kb>/.env wins over the server's own environment.
REST_EXPECTED = {"shell": "A", "kb": "B", "both": "B"}


@pytest.mark.parametrize("model", [OLLAMA, OPENAI])
@pytest.mark.parametrize("where", ["shell", "kb", "both"])
def test_cli_process_uses_one_endpoint(
    servers: dict[str, _Server], tmp_path: Any, model: str, where: str
) -> None:
    kb_env = {"LLM_API_KEY": "dummy"}
    _place(servers, kb_env, where, "OPENAI_API_BASE", "OPENAI_API_BASE")
    kb = _make_kb(tmp_path, model, kb_env)

    _run_cli_process(kb, model)

    _assert_single_endpoint(servers, CLI_EXPECTED[where], model)


@pytest.mark.parametrize("model", [OLLAMA, OPENAI])
@pytest.mark.parametrize("where", ["shell", "kb", "both"])
def test_rest_request_uses_one_endpoint(
    servers: dict[str, _Server], tmp_path: Any, model: str, where: str
) -> None:
    kb_env = {"LLM_API_KEY": "dummy"}
    _place(servers, kb_env, where, "OPENAI_API_BASE", "OPENAI_API_BASE")
    kb = _make_kb(tmp_path, model, kb_env)

    _run_rest_request(kb, model)

    _assert_single_endpoint(servers, REST_EXPECTED[where], model)


@pytest.mark.parametrize(
    ("shell_var", "kb_var", "expected"),
    [
        # The provider's own variable beats the generic one for Ollama models,
        # whichever layer it sits in - it is the one LiteLLM itself reads.
        ("OLLAMA_API_BASE", "OPENAI_API_BASE", "A"),
        ("OPENAI_API_BASE", "OLLAMA_API_BASE", "B"),
        ("OLLAMA_API_BASE", "OLLAMA_API_BASE", "A"),
    ],
)
def test_cli_process_uses_one_endpoint_with_mixed_variables(
    servers: dict[str, _Server], tmp_path: Any, shell_var: str, kb_var: str, expected: str
) -> None:
    kb_env = {"LLM_API_KEY": "dummy"}
    _place(servers, kb_env, "both", shell_var, kb_var)
    kb = _make_kb(tmp_path, OLLAMA, kb_env)

    _run_cli_process(kb, OLLAMA)

    _assert_single_endpoint(servers, expected, OLLAMA)


def test_ollama_api_base_never_reroutes_another_provider(
    servers: dict[str, _Server], tmp_path: Any
) -> None:
    """#243 stays true under the new order: OLLAMA_API_BASE is Ollama-only."""
    os.environ["OLLAMA_API_BASE"] = servers["A"].base
    kb = _make_kb(tmp_path, OPENAI, {"LLM_API_KEY": "dummy", "OPENAI_API_BASE": servers["B"].base})

    _run_cli_process(kb, OPENAI)

    _assert_single_endpoint(servers, "B", OPENAI)
