"""What the notice says about loggers is what a logger really gets (#951).

The command line runs as a process of its own with a stub as the gateway and another one
as the host of the logger. A logger that is named gets the texts there; when the line does
not name one, the stub got nothing. The API server never uses the loggers of a knowledge
base, so the texts of one do not reach the logger of another one either.
"""

from __future__ import annotations

import gzip
import ssl
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_host_notice_proxy import certificate  # noqa: F401
from test_llm_gateway_hosts import KEY, _make_kb, _openkb, servers  # noqa: F401
from test_llm_gateway_reroutes import COMMANDS
from test_server_credentials import ACTIONS, run_server

pytestmark = pytest.mark.contract

QUESTION = "What restarts?"
ANSWER = "Stub answer."  # in every answer of the gateway stub, also inside escaped JSON
# name: the variable with its address and the other lines of the .env it needs, or the host
# when that is fixed.
LOGGERS = {
    "athina": ("ATHINA_BASE_URL", "ATHINA_API_KEY=fake-logger-key"),
    "azure_sentinel": (
        "AZURE_SENTINEL_ENDPOINT",
        "AZURE_SENTINEL_DCR_IMMUTABLE_ID=d\nAZURE_SENTINEL_TENANT_ID=t\n"
        "AZURE_SENTINEL_CLIENT_ID=c\nAZURE_SENTINEL_CLIENT_SECRET=fake-logger-key",
    ),
    "braintrust": ("BRAINTRUST_API_BASE", "BRAINTRUST_API_KEY=fake-logger-key"),
    "datadog": ("DD_BASE_URL", "DD_API_KEY=fake-logger-key\nDD_SITE=dd.example.org"),
    "datadog_llm_observability": ("DD_BASE_URL", ""),
    "deepeval": ("api.confident-ai.com", "CONFIDENT_API_KEY=fake-logger-key"),
    "galileo": ("GALILEO_BASE_URL", "GALILEO_API_KEY=fake-logger-key\nGALILEO_PROJECT_ID=p"),
    "helicone": ("HELICONE_API_BASE", "HELICONE_API_KEY=fake-logger-key"),
    "langsmith": ("LANGSMITH_BASE_URL", "LANGSMITH_API_KEY=fake-logger-key"),
    "literalai": ("LITERAL_API_URL", "LITERAL_API_KEY=fake-logger-key\nLITERAL_BATCH_SIZE=1"),
    "opik": ("OPIK_URL_OVERRIDE", "OPIK_API_KEY=fake-logger-key"),
    "posthog": ("POSTHOG_API_URL", "POSTHOG_API_KEY=fake-logger-key"),
    "promptlayer": ("api.promptlayer.com", ""),
}
FAILED = {
    *("azure_sentinel", "datadog", "datadog_llm_observability", "deepeval", "langsmith"),
    "posthog",
}
# A real model needs seconds, a stub does not: the loggers that send in the background get
# the time to do it here, until the test has what it waits for.
LONGER = """
import asyncio, os
run = asyncio.run
def longer(main, **options):
    async def wait():
        try:
            return await main
        finally:
            for _ in range(30):
                if os.path.exists(os.environ["ALL_COPIES_ARE_HERE"]):
                    break
                await asyncio.sleep(0.1)
    return run(wait(), **options)
asyncio.run = longer
"""
SUPABASE = """
import os, httpx
class Client:
    def table(self, name): return self
    def insert(self, row): return self.write(row)
    def upsert(self, row, on_conflict): return self.write(row)
    def execute(self): return (None, 0)
    def write(self, row):
        httpx.post(os.environ["SUPABASE_URL"], json={"row": str(row)})
        return self
def create_client(url, key): return Client()
"""


@pytest.fixture(autouse=True)
def quick_loggers(monkeypatch):
    monkeypatch.setenv("LANGSMITH_BATCH_SIZE", "1")
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")


@pytest.fixture
def stand_ins(tmp_path, monkeypatch):
    folder = tmp_path / "stand-ins"
    folder.mkdir()
    (folder / "supabase.py").write_text(SUPABASE)
    monkeypatch.setenv("PYTHONPATH", str(folder))
    return folder


@pytest.fixture
def longer_command(tmp_path, monkeypatch, stand_ins):
    (stand_ins / "sitecustomize.py").write_text(LONGER)
    monkeypatch.setenv("ALL_COPIES_ARE_HERE", str(tmp_path / "all-copies-are-here"))
    monkeypatch.setenv("DEFAULT_BATCH_SIZE", "1")
    monkeypatch.setenv("DEFAULT_FLUSH_INTERVAL_SECONDS", "1")


@pytest.fixture
def logger_stub(certificate):  # noqa: F811
    """``(address, [text of every request])`` of the host of a logger.

    It is also a proxy that opens the TLS connection, for a logger with a fixed host.
    """
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *args):
            pass

        def do_CONNECT(self):
            self.host = self.path.partition(":")[0]
            self.send_response(200)
            self.end_headers()
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(certificate)
            self.connection = context.wrap_socket(self.connection, server_side=True)
            self.rfile = self.connection.makefile("rb")
            self.wfile = self.connection.makefile("wb", buffering=0)
            self.handle_one_request()
            self.close_connection = True

        def do_POST(self):
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            for unpack in (gzip.decompress, zlib.decompress):
                try:
                    data = unpack(data)
                    break
                except (OSError, zlib.error):
                    pass
            host = getattr(self, "host", "")
            text = f"{host}{self.path}\n{self.headers}\n{data.decode('utf-8', 'replace')}"
            seen.append(text)
            payload = b'{"id": "x", "access_token": "t", "expires_in": 3600}'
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


def _kb(tmp_path, servers, block: str, env: str, model: str = "x"):  # noqa: F811
    gateway = servers["gateway"][0]
    kb = _make_kb(
        tmp_path, f"model: openai/{model}\ngateway_api_base: {gateway}/v1\nlitellm: {block}\n"
    )
    with (kb / ".env").open("a") as file:
        file.write(f"{env}\n")
    return kb


def _tell(tmp_path, enough) -> None:
    """Let the command end as soon as every copy has arrived."""
    for _ in range(600):
        if enough():
            break
        time.sleep(0.1)
    (tmp_path / "all-copies-are-here").touch()


def _notice(stderr: str, kb) -> str:
    lines = [line for line in stderr.splitlines() if f"LLM requests of {kb}" in line]
    assert len(lines) == 1, stderr
    assert KEY not in lines[0] and "fake-logger-key" not in lines[0]
    return lines[0]


@pytest.mark.parametrize("setting", ["success_callback", "failure_callback"])
def test_the_loggers_that_the_line_names_get_the_texts(
    tmp_path,
    servers,  # noqa: F811
    logger_stub,
    longer_command,
    setting,
):
    """All loggers at once: each address has a path of its own at the stub."""
    address, seen = logger_stub
    failed = setting == "failure_callback"
    names = [name for name in LOGGERS if name in FAILED or not failed]
    env = [f"HTTPS_PROXY={address}", "SSL_VERIFY=False", f"AZURE_SENTINEL_AUTHORITY_HOST={address}"]
    for variable, needs in (LOGGERS[name] for name in names):
        env += [needs] if "." in variable else [f"{variable}={address}/{variable}", needs]
    model = "missing" if failed else "x"  # the gateway stub refuses it
    block = f"{{{setting}: [{', '.join(names)}]}}"
    kb = _kb(tmp_path, servers, block, "\n".join(env), model)

    def texts() -> dict[str, tuple[bool, ...]]:
        """What each logger got: the question, the answer, the key of the gateway."""
        got = {}
        for name in names:
            variable = LOGGERS[name][0]
            path = variable if "." in variable else f"/{variable}/"
            own = [text for text in list(seen) if text.startswith(path)]
            if variable == "DD_BASE_URL":  # two loggers with one address
                own = [text for text in own if ("llm-obs" in text[:80]) == (name != "datadog")]
            got[name] = tuple(part in "".join(own) for part in (QUESTION, ANSWER, KEY))
        return got

    expected = {name: (True, not failed, name == "athina") for name in names}
    enough = threading.Thread(target=_tell, args=(tmp_path, lambda: texts() == expected))
    enough.start()
    # LiteLLM sets up only every second new logger of a list with each request.
    done, others = _openkb(tmp_path, kb, servers["provider"][0], *[["query", QUESTION]] * 5)
    enough.join()

    line = _notice(done.stderr, kb)
    assert others == []
    assert f"copies of {'failed requests' if failed else 'requests and answers'}" in line
    for name in names:
        variable = LOGGERS[name][0]
        fixed = "." in variable
        host = variable if fixed else address.removeprefix("http://")
        own = "" if fixed else f", {variable} in .env"
        assert f"{host} ({name}, litellm: {setting} in config.yaml{own})" in line
    assert texts() == expected
    assert (", with the key, go to" in line) == (not failed)


@pytest.mark.parametrize("form", ["{langsmith: true, posthog: null}", "!!set {langsmith}"])
def test_callbacks_as_a_mapping_or_a_set_is_named(tmp_path, servers, logger_stub, form):  # noqa: F811
    address, seen = logger_stub
    env = f"LANGSMITH_BASE_URL={address}\nLANGSMITH_API_KEY=k"
    kb = _kb(tmp_path, servers, f"{{callbacks: {form}}}", env)
    done, _ = _openkb(tmp_path, kb, servers["provider"][0], ["query", QUESTION])
    assert QUESTION in "".join(seen) and ANSWER in "".join(seen)
    assert "; copies of requests and answers go to 127.0.0.1" in _notice(done.stderr, kb)


def test_a_logger_that_ignores_the_setting_for_texts_is_named(
    tmp_path,
    servers,  # noqa: F811
    logger_stub,
    stand_ins,
):
    """``supabase`` gets the request before LiteLLM takes the texts out."""
    address, seen = logger_stub
    block = "{input_callback: [supabase], turn_off_message_logging: true}"
    kb = _kb(tmp_path, servers, block, f"SUPABASE_URL={address}\nSUPABASE_KEY=k")
    done, _ = _openkb(tmp_path, kb, servers["provider"][0], ["query", QUESTION])
    assert QUESTION in "".join(seen)
    assert _notice(done.stderr, kb).endswith(
        "can go to the logger supabase (litellm: input_callback in config.yaml)."
    )


def test_a_logger_with_an_address_in_callback_settings_is_named(
    tmp_path,
    servers,  # noqa: F811
    logger_stub,
    longer_command,
):
    address, seen = logger_stub
    own = f"{{callback_type: generic_api, endpoint: '{address}', headers: {{a: b}}}}"
    block = f"{{success_callback: [openmeter], callback_settings: {{openmeter: {own}}}}}"
    kb = _kb(tmp_path, servers, block, "OPENMETER_API_KEY=k")
    enough = threading.Thread(target=_tell, args=(tmp_path, lambda: ANSWER in "".join(seen)))
    enough.start()
    done, _ = _openkb(tmp_path, kb, servers["provider"][0], ["query", QUESTION])
    enough.join()
    assert QUESTION in "".join(seen) and ANSWER in "".join(seen)
    assert _notice(done.stderr, kb).endswith(
        "can go to the logger openmeter (litellm: success_callback in config.yaml)."
    )


@pytest.mark.parametrize(
    "block,needs",
    [
        ("{}", ""),
        ("{success_callback: [langsmith], turn_off_message_logging: true}", "LANGSMITH_API_KEY=k"),
        ("{success_callback: [langsmith]}", ""),  # without its key it sends nothing
        (  # nothing failed, and the other lists do nothing for it
            "{failure_callback: [langsmith], input_callback: [langsmith], "
            "service_callback: [langsmith], _async_success_callback: [langsmith]}",
            "LANGSMITH_API_KEY=k",
        ),
    ],
    ids=["no logger", "texts off", "no key", "other lists"],
)
def test_no_text_is_copied_when_the_line_does_not_say_so(
    tmp_path,
    servers,  # noqa: F811
    logger_stub,
    block,
    needs,
):
    address, seen = logger_stub
    env = f"LANGSMITH_BASE_URL={address}\n{needs}"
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
    addresses = [f"{name}={address}" for name, _ in LOGGERS.values() if "." not in name]
    env = addresses + [line for _, needs in LOGGERS.values() for line in needs.split()]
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
