"""What the notice says about loggers is what a logger really gets (#951).

The command line runs as a process of its own with a stub as the gateway and another one
as the host of the logger. A logger that is named gets the texts there; when the line does
not name one, the stub got nothing. The API server never uses the loggers of a knowledge
base, so the texts of one do not reach the logger of another one either.
"""

from __future__ import annotations

import gzip
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_llm_gateway_hosts import KEY, _make_kb, _openkb, servers  # noqa: F401
from test_llm_gateway_reroutes import COMMANDS
from test_server_credentials import ACTIONS, run_server

pytestmark = pytest.mark.contract

QUESTION = "What restarts?"
ANSWER = "Stub answer."  # in every answer of the gateway stub, also inside escaped JSON
# Not braintrust: it needs two requests, and the process may end before the second one.
# name: the variable with its address, and the other lines of the .env it needs.
LOGGERS = {
    "athina": ("ATHINA_BASE_URL", "ATHINA_API_KEY=fake-logger-key"),
    "galileo": ("GALILEO_BASE_URL", "GALILEO_API_KEY=fake-logger-key\nGALILEO_PROJECT_ID=p"),
    "helicone": ("HELICONE_API_BASE", "HELICONE_API_KEY=fake-logger-key"),
    # A batch of one: a run against a stub is over before the first full batch.
    "langsmith": (
        "LANGSMITH_BASE_URL",
        "LANGSMITH_API_KEY=fake-logger-key\nLANGSMITH_BATCH_SIZE=1",
    ),
    "posthog": ("POSTHOG_API_URL", "POSTHOG_API_KEY=fake-logger-key"),
}


@pytest.fixture
def logger_stub():
    """``(address, [text of every request])`` of the host of a logger."""
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *args):
            pass

        def do_POST(self):
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            for unpack in (gzip.decompress, zlib.decompress):
                try:
                    data = unpack(data)
                    break
                except (OSError, zlib.error):
                    pass
            seen.append(f"{self.headers}\n{data.decode('utf-8', 'replace')}")
            payload = b'{"id": "x"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()
    server.server_close()


def _kb(tmp_path, servers, block: str, env: str):  # noqa: F811
    gateway = servers["gateway"][0]
    kb = _make_kb(tmp_path, f"model: openai/x\ngateway_api_base: {gateway}/v1\nlitellm: {block}\n")
    with (kb / ".env").open("a") as file:
        file.write(f"{env}\n")
    return kb


def _notice(stderr: str, kb) -> str:
    lines = [line for line in stderr.splitlines() if f"LLM requests of {kb}" in line]
    assert len(lines) == 1, stderr
    assert KEY not in lines[0] and "fake-logger-key" not in lines[0]
    return lines[0]


@pytest.mark.parametrize("name", LOGGERS)
def test_a_logger_that_the_line_names_gets_the_texts(tmp_path, servers, logger_stub, name):  # noqa: F811
    address, seen = logger_stub
    variable, needs = LOGGERS[name]
    env = f"{variable}={address}\n{needs}"
    kb = _kb(tmp_path, servers, f"{{success_callback: [{name}]}}", env)
    done, others = _openkb(tmp_path, kb, servers["provider"][0], ["query", QUESTION])

    host = address.removeprefix("http://")
    key = ", with the key," if name == "athina" else ""
    assert _notice(done.stderr, kb).endswith(
        f"; copies of requests and answers{key} go to {host} "
        f"({name}, litellm: success_callback in config.yaml, {variable} in .env)."
    )
    assert others == [] and len(servers["gateway"][1]) == 1  # the request itself is the same
    text = "".join(seen)
    assert QUESTION in text and ANSWER in text
    assert (KEY in text) == (name == "athina")


@pytest.mark.parametrize(
    "block,needs",
    [
        ("{}", ""),
        ("{success_callback: [langsmith], turn_off_message_logging: true}", "LANGSMITH_API_KEY=k"),
        ("{success_callback: [langsmith]}", ""),  # without its key it sends nothing
        ("{failure_callback: [langsmith]}", "LANGSMITH_API_KEY=k"),  # nothing failed
        ("{input_callback: [langsmith], service_callback: [langsmith]}", "LANGSMITH_API_KEY=k"),
    ],
    ids=["no logger", "texts off", "no key", "failures only", "other lists"],
)
def test_no_text_is_copied_when_the_line_does_not_say_so(
    tmp_path,
    servers,  # noqa: F811
    logger_stub,
    block,
    needs,
):
    address, seen = logger_stub
    env = f"LANGSMITH_BASE_URL={address}\nLANGSMITH_BATCH_SIZE=1\n{needs}"
    kb = _kb(tmp_path, servers, block, env)
    done, _ = _openkb(tmp_path, kb, servers["provider"][0], ["query", QUESTION])

    assert "copies of requests" not in _notice(done.stderr, kb)
    assert servers["gateway"][1]
    assert QUESTION not in "".join(seen) and ANSWER not in "".join(seen)


def test_every_command_copies_its_texts_and_says_it_once(tmp_path, servers, logger_stub):  # noqa: F811
    address, seen = logger_stub
    variable, needs = LOGGERS["langsmith"]
    kb = _kb(tmp_path, servers, "{callbacks: [langsmith]}", f"{variable}={address}\n{needs}")
    wrong = {}
    for name in ("add short", "query", "chat", "lint", "recompile", "skill", "deck"):
        seen.clear()
        args = [part.format(kb=kb) for part in COMMANDS[name]]
        stdin = f"{QUESTION}\n" if name == "chat" else ""
        done, _ = _openkb(tmp_path, kb, servers["provider"][0], args, stdin=stdin)
        if ANSWER not in "".join(seen) or "copies of requests" not in _notice(done.stderr, kb):
            wrong[name] = (len(seen), done.stderr[-500:])
    assert wrong == {}


def test_over_rest_no_logger_of_a_knowledge_base_is_used(tmp_path, logger_stub):
    """Not for its own texts, and not for those of the next knowledge base."""
    address, seen = logger_stub
    env = [
        line for name, needs in LOGGERS.values() for line in (f"{name}={address}", *needs.split())
    ]
    names = f"[{', '.join(LOGGERS)}]"
    block = f"{{success_callback: {names}, failure_callback: {names}, callbacks: {names}}}"
    kbs = {
        "a": {
            "config": f"{{model: openai/model-a, gateway_api_base: '{{a}}/v1', litellm: {block}}}",
            "env": ["LLM_API_KEY=fake-key-a", *env],
        },
        "b": {
            "config": "{model: openai/model-b, gateway_api_base: '{b}/v1'}",
            "env": ["LLM_API_KEY=fake-key-b"],
        },
    }
    steps = [[action, kb] for action in ACTIONS for kb in "ab"]
    # Also with the addresses in the environment of the server itself.
    reports = run_server(tmp_path, kbs, steps, dict(line.split("=", 1) for line in env))
    wrong = {str(r["step"]): r for r in reports if r["error"] or r["changed"] or not r["requests"]}
    assert wrong == {} and seen == []
