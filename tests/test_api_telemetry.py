"""The telemetry of ``fastapi`` is off unless ``OPENKB_API_TELEMETRY`` asks for it (#945).

Two ways turned it on without a choice for OpenKB CE: a library that sets up an
OpenTelemetry provider in the process (LiteLLM with ``callbacks: [otel]``), and the
variable ``FASTAPI_OTEL_AUTO_CONFIGURE`` with the address of a collector. The
providers and the collector are stand-ins; the OpenTelemetry SDK is not needed.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import MagicMock

import pytest
from fastapi.telemetry import _asgi
from fastapi.testclient import TestClient

from openkb.api import create_app

SETTING = "OPENKB_API_TELEMETRY"
OFF = [None, "", "0", "false", "no"]
ON = ["1", "true", " YES ", "on"]


@pytest.fixture(autouse=True)
def _environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in (SETTING, "OPENKB_API_TOKEN", "OTEL_SDK_DISABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")


def _set(monkeypatch, value: str | None) -> None:
    if value is not None:
        monkeypatch.setenv(SETTING, value)


@pytest.fixture
def providers(monkeypatch) -> dict[str, MagicMock]:
    """What another library leaves behind when it sets up OpenTelemetry."""
    found = {"traces": MagicMock(), "metrics": MagicMock(), "logs": MagicMock()}
    monkeypatch.setattr(_asgi.trace, "get_tracer_provider", lambda: found["traces"])
    monkeypatch.setattr(_asgi.metrics, "get_meter_provider", lambda: found["metrics"])
    monkeypatch.setattr(_asgi, "get_logger_provider", lambda: found["logs"])
    return found


def _used(providers: dict[str, MagicMock]) -> set[str]:
    getters = {"traces": "get_tracer", "metrics": "get_meter", "logs": "get_logger"}
    return {name for name, method in getters.items() if getattr(providers[name], method).called}


def _request() -> None:
    client = TestClient(create_app(), base_url="http://localhost")
    assert client.get("/api/v1/kbs").status_code == 200


@pytest.mark.parametrize("value", OFF)
def test_a_provider_of_another_library_gets_nothing(monkeypatch, providers, value):
    _set(monkeypatch, value)
    _request()
    assert _used(providers) == set()


@pytest.mark.parametrize("value", ON)
def test_the_setting_turns_all_three_kinds_on(monkeypatch, providers, value):
    _set(monkeypatch, value)
    _request()
    assert _used(providers) == {"traces", "metrics", "logs"}
    spans = providers["traces"].get_tracer.return_value.start_span.call_args_list
    assert "/api/v1/kbs" in [call.kwargs["attributes"].get("url.path") for call in spans]


@pytest.fixture
def collector(monkeypatch):
    """The paths of the requests that reach a local collector."""
    received: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            received.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_ENDPOINT", f"http://127.0.0.1:{server.server_address[1]}"
    )
    yield received
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(("value", "tried"), [(None, False), ("1", True)])
def test_the_switch_of_fastapi_alone_does_nothing(monkeypatch, collector, caplog, value, tried):
    """A try is a request to the collector, or the message that the exporter is missing."""
    _set(monkeypatch, value)
    with TestClient(create_app(), base_url="http://localhost") as client:
        assert client.get("/api/v1/kbs").status_code == 200
    missing = "telemetry configuration failed" in caplog.text
    assert (bool(collector) or missing) is tried
