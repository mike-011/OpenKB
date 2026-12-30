"""A knowledge base that brings a proxy, or a switch of LiteLLM, against local stubs (#937).

The command line runs as a process of its own with no input. A proxy that the
``.env`` names reads the request with the key of the user when the certificate check
is off, and the notice says so. With ``USE_LITELLM_PROXY`` the notice names every
host that got a request. No name is looked up and nothing leaves this computer.
"""

from __future__ import annotations

import datetime
import ipaddress
import json
import os
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_host_notice_requests import KEY, _run
from test_llm_gateway_hosts import _make_kb, _reply

pytestmark = pytest.mark.contract

x509 = pytest.importorskip("cryptography.x509")
HOST = "models.example.com"


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    """A certificate for :data:`HOST` that no client trusts."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)])
    now = datetime.datetime.now(datetime.timezone.utc)
    day = datetime.timedelta(days=1)
    names = [x509.DNSName(HOST), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - day)
        .not_valid_after(now + day)
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path_factory.mktemp("tls") / "stub.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + made.public_bytes(serialization.Encoding.PEM)
    )
    return path


@pytest.fixture
def stubs(certificate):
    """``start()`` gives ``(host:port, [(what, authorization)])`` of a new stub.

    A stub answers as a model server and is also a proxy that opens the TLS
    connection of its client with a certificate of its own.
    """
    running = []

    def start():
        seen: list[tuple[str, str | None]] = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_CONNECT(self):
                seen.append((f"CONNECT {self.path}", None))
                self.send_response(200)
                self.end_headers()
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.load_cert_chain(certificate)
                try:
                    self.connection = context.wrap_socket(self.connection, server_side=True)
                except OSError:  # the client refused the certificate
                    self.close_connection = True
                    return
                self.rfile = self.connection.makefile("rb")
                self.wfile = self.connection.makefile("wb", buffering=0)
                self.handle_one_request()
                self.close_connection = True

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(("POST", self.headers.get("Authorization")))
                payload, kind = _reply(body)
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return f"127.0.0.1:{server.server_address[1]}", seen

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


def _commands(kb):
    return ["query", "What restarts?"], ["add", str(kb / "notes.md")]


def _notice(output: str) -> str:
    (line,) = [line for line in output.splitlines() if "LLM requests of" in line]
    assert KEY not in output
    return line


# name: (the ``litellm:`` block, lines of the .env, the source in the notice)
OFF = {
    "env file": ("{}", "SSL_VERIFY=False", "without a certificate check (SSL_VERIFY in .env)"),
    "block": (
        "{ssl_verify: false}",
        "",
        "without a certificate check (litellm: ssl_verify in config.yaml)",
    ),
    "own certificate": (
        "{}",
        "SSL_CERT_FILE={certificate}",
        "with its own certificate file (SSL_CERT_FILE in .env)",
    ),
}


@pytest.mark.parametrize("off", OFF)
def test_a_proxy_that_reads_the_key_is_named(tmp_path, stubs, certificate, off):
    proxy, seen = stubs()
    block, line, text = OFF[off]
    kb = _make_kb(tmp_path, f"model: openai/x\nlitellm: {block}\n")
    env = f"HTTPS_PROXY=http://user:pw-of-proxy@{proxy}\nOPENAI_API_BASE=https://{HOST}/v1\n"
    (kb / ".env").write_text(env + line.replace("{certificate}", str(certificate)) + "\n")
    done, others = _run(tmp_path, kb, *_commands(kb))
    output = done.stdout + done.stderr
    assert "Stub answer." in done.stdout and "[OK]" in done.stdout, output
    assert others == [] and (f"CONNECT {HOST}:443", None) in seen
    assert ("POST", f"Bearer {KEY}") in seen
    notice = _notice(output)
    assert f"go to {HOST} (OPENAI_API_BASE in .env) through the proxy {proxy} " in notice
    assert f"(HTTPS_PROXY in .env) {text}: the proxy can read them and the key." in notice
    assert "pw-of-proxy" not in output


def test_a_proxy_with_the_check_on_sees_only_the_name_of_the_host(tmp_path, stubs):
    proxy, seen = stubs()
    kb = _make_kb(tmp_path, "model: openai/x\n")
    (kb / ".env").write_text(f"HTTPS_PROXY=http://{proxy}\n")
    done, others = _run(tmp_path, kb, ["query", "What restarts?"])
    assert others == [] and set(seen) == {("CONNECT api.openai.com:443", None)}
    notice = _notice(done.stdout + done.stderr)
    assert notice.endswith(f"go through the proxy {proxy} (HTTPS_PROXY in .env).")


@pytest.mark.parametrize("with_ollama_address", [True, False])
def test_ollama_behind_the_switch_names_the_hosts_that_got_requests(
    tmp_path, stubs, with_ollama_address
):
    (a, at_a), (b, at_b) = stubs(), stubs()
    kb = _make_kb(tmp_path, "model: ollama/x\n")
    env = f"USE_LITELLM_PROXY=true\nLITELLM_PROXY_API_BASE=http://{a}\n"
    if with_ollama_address:
        env += f"OLLAMA_API_BASE=http://{b}\n"
    (kb / ".env").write_text(env)
    done, others = _run(tmp_path, kb, *_commands(kb))
    output = done.stdout + done.stderr
    assert "Stub answer." in done.stdout and "[OK]" in done.stdout, output
    assert others == []
    notice = _notice(output)
    assert at_a and f"{a} (LITELLM_PROXY_API_BASE in .env)" in notice
    # The compiler gives LiteLLM the address of the Ollama server, and that one wins.
    text = f" and {b} (OLLAMA_API_BASE in .env, for compiling documents)."
    assert bool(at_b) == with_ollama_address == notice.endswith(text)
    at_a.clear()
    at_b.clear()
    done, _ = _run(tmp_path, kb, ["query", "What restarts?"])
    assert at_a and not at_b  # a question goes to A, and the line gives B another purpose
    assert f"go to {a} (LITELLM_PROXY_API_BASE in .env)" in _notice(done.stdout + done.stderr)


@pytest.mark.parametrize("case", ["one proxy", "switch from the shell", "two proxies"])
def test_a_proxy_that_reads_one_of_two_addresses_is_named(tmp_path, stubs, case):
    """A is ``https://`` and gets the questions; B is ``http://`` and gets the documents."""
    (p, at_p), (q, at_q) = stubs(), stubs()
    switch = f"USE_LITELLM_PROXY=true\nLITELLM_PROXY_API_BASE=https://{HOST}\n"
    proxies = f"ALL_PROXY=http://{p}\n"
    if case == "two proxies":
        proxies = f"HTTPS_PROXY=http://{p}\nHTTP_PROXY=http://{q}\n"
    shell = {}
    if case == "switch from the shell":
        shell, switch = dict(line.split("=") for line in switch.split()), ""
    kb = _make_kb(tmp_path, "model: ollama/x\n")
    (kb / ".env").write_text(f"{switch}OLLAMA_API_BASE=http://b.example.com:11434\n{proxies}")
    done, others = _run(tmp_path, kb, ["add", str(kb / "notes.md")], shell=shell)
    output = done.stdout + done.stderr
    assert "[OK]" in done.stdout and others == [], output
    reader, seen, name = (q, at_q, "HTTP_PROXY") if at_q else (p, at_p, "ALL_PROXY")
    assert seen and {what for what, _ in seen} == {"POST"}  # in clear text through the proxy
    notice = _notice(output)
    assert (
        f"to b.example.com:11434 (OLLAMA_API_BASE in .env, for compiling documents) through the "
        f"proxy {reader} ({name} in .env): the proxy can read them and the key"
    ) in notice
    assert f"through the proxy {p} (" in notice
    assert bool(at_q) == (case == "two proxies")


def test_a_number_as_the_model_is_one_line(tmp_path):
    kb = _make_kb(tmp_path, "model: 5\n")
    done = subprocess.run(
        [sys.executable, "-c", "from openkb.cli import cli; cli()", "query", "What restarts?"],
        env={**os.environ, "LLM_API_KEY": KEY, "PYTHONIOENCODING": "utf-8"},
        cwd=kb,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert done.returncode == 1 and "Traceback" not in done.stderr
    (line,) = done.stderr.strip().splitlines()
    assert line.startswith("Error: Cannot use ") and "'model' must be text" in line
