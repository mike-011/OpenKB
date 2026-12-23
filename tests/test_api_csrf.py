"""CSRF regression tests: foreign-Origin rejection on state-changing routes.

A ``multipart/form-data`` POST is a browser *simple* request: a foreign web
page can send one with no CORS preflight, so the request executes on an
unauthenticated local API and can plant a document / trigger an LLM compile
even though the response is unreadable (GitHub #244). State-changing requests
whose ``Origin`` is foreign must be rejected with 403; reads, same-origin
requests and requests without an ``Origin`` (curl, scripts) keep working.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app

# Fictional domain from the approved fake pool (docs/golden-principles.md).
FOREIGN_ORIGIN = "https://noname099.xyz"
# Another fake-pool domain standing in for a configured front end.
CONFIGURED_ORIGIN = "https://denegv2030.net"


def _client(monkeypatch, token: str | None = None) -> TestClient:
    if token is None:
        monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("OPENKB_API_TOKEN", token)
    return TestClient(create_app(), base_url="http://localhost")


def _use_named_kb(monkeypatch, kb_dir, name: str = "test-kb") -> str:
    def resolve(kb):
        assert kb == name
        return kb_dir

    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", resolve)
    return name


def _multipart(kb: str, with_file: bool = False) -> dict:
    data: dict = {"kb": (None, kb)}
    if with_file:
        data["files"] = ("notes.txt", b"planted by a foreign page\n", "text/plain")
    return data


def test_add_multipart_foreign_origin_is_rejected(monkeypatch, tmp_path):
    """Reviewer repro: any website can POST a document to /api/v1/add — a
    multipart form needs no preflight. Must be refused before any handler
    work (403, not the endpoint's own 4xx)."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    client = _client(monkeypatch)

    response = client.post(
        "/api/v1/add",
        files=_multipart("ghost-kb", with_file=True),
        headers={"Origin": FOREIGN_ORIGIN},
    )

    assert response.status_code == 403
    assert "Origin" in response.json()["detail"]


def test_add_multipart_null_origin_is_rejected(monkeypatch, tmp_path):
    """``Origin: null`` (sandboxed frames, file://) is the classic CSRF origin
    and must not pass as same-origin."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    client = _client(monkeypatch)

    response = client.post(
        "/api/v1/add",
        files=_multipart("ghost-kb", with_file=True),
        headers={"Origin": "null"},
    )

    assert response.status_code == 403


def test_add_multipart_same_origin_passes_guard(monkeypatch, kb_dir):
    """The bundled Workbench calls the API same-origin; the guard must let it
    through to the handler (whose own "No files uploaded." 400 proves the
    request was not stopped)."""
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post(
        "/api/v1/add",
        files=_multipart(kb),
        headers={"Origin": "http://localhost"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "No files uploaded."


def test_add_multipart_no_origin_passes_guard(monkeypatch, kb_dir):
    """curl/scripts/server-to-server send no Origin header — nothing ambient
    for a browser to forge, so these keep working unchanged."""
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post("/api/v1/add", files=_multipart(kb))

    assert response.status_code == 400
    assert response.json()["detail"] == "No files uploaded."


def test_add_foreign_origin_rejected_even_with_bearer(monkeypatch, tmp_path):
    """A valid bearer token does not excuse a foreign Origin: a cross-site
    request must not mutate state regardless of what credentials it carries."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    client = _client(monkeypatch, token="secret")

    response = client.post(
        "/api/v1/add",
        files=_multipart("ghost-kb", with_file=True),
        headers={"Authorization": "Bearer secret", "Origin": FOREIGN_ORIGIN},
    )

    assert response.status_code == 403


def test_json_state_changing_foreign_origin_is_rejected(monkeypatch, tmp_path):
    """The guard is per-route-method, not per-content-type: JSON POSTs are
    additionally preflight-protected in browsers, but a foreign Origin is
    refused all the same."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    client = _client(monkeypatch)

    response = client.post(
        "/api/v1/query",
        json={"kb": "ghost-kb", "question": "What is OpenKB?"},
        headers={"Origin": FOREIGN_ORIGIN},
    )

    assert response.status_code == 403


def test_read_only_get_foreign_origin_is_allowed(monkeypatch, tmp_path):
    """Reads are not state-changing and stay reachable cross-origin (CORS
    still gates who can read the response in a browser)."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    client = _client(monkeypatch)

    response = client.get("/api/v1/kbs", headers={"Origin": FOREIGN_ORIGIN})

    assert response.status_code == 200


def test_configured_cors_origin_is_trusted(monkeypatch, kb_dir):
    """An operator listing a remote front end in OPENKB_CORS_ORIGINS keeps
    that front end working on state-changing routes."""
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", CONFIGURED_ORIGIN)
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post(
        "/api/v1/add",
        files=_multipart(kb),
        headers={"Origin": CONFIGURED_ORIGIN},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "No files uploaded."


def test_wildcard_cors_does_not_trust_foreign_origin(monkeypatch, tmp_path):
    """``OPENKB_CORS_ORIGINS=*`` widens response reading only (CORS); it must
    not grant state-changing trust, or the wildcard re-opens this exact hole.
    Deployments needing cross-origin writes list exact origins instead."""
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", "*")
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    client = _client(monkeypatch)

    response = client.post(
        "/api/v1/add",
        files=_multipart("ghost-kb", with_file=True),
        headers={"Origin": FOREIGN_ORIGIN},
    )

    assert response.status_code == 403


# --- Dev server and reverse proxy header pairs (#389) -----------------------
#
# The guard trusts a request whose ``Origin`` host:port equals its ``Host``
# header. A proxy in front of the API decides what ``Host`` the API sees:
#
# - Vite's dev proxy with ``changeOrigin: false`` forwards the browser's own
#   ``Host`` (``localhost:<dev port>``), so the request is same-origin;
# - with ``changeOrigin: true`` it rewrites ``Host`` to the proxy target
#   (``127.0.0.1:7566``) while the browser's ``Origin`` stays — same-origin
#   only by luck of the default trusted list (port 5173).
#
# The tests below send exactly the header pairs each mode produces.

_VITE_CONFIG = Path(__file__).resolve().parent.parent / "frontend" / "vite.config.ts"
LAN_HOST = "192.168.0.17"  # fake-pool LAN address


def _query_as(client: TestClient, host: str, origin: str):
    return client.post(
        "/api/v1/query",
        json={"kb": "ghost-kb", "question": "What is OpenKB?"},
        headers={"Host": host, "Origin": origin},
    )


def _reached_handler(response) -> bool:
    """The handler's own answer for an unknown KB proves no guard stopped it."""
    return response.status_code == 400 and "Not a knowledge base" in response.text


def test_dev_proxy_config_keeps_the_original_host_header():
    """The dev proxy must not rewrite ``Host``: with ``changeOrigin: true``
    every state-changing request from a dev server on a non-default port or a
    LAN address is foreign to the Origin guard (403)."""
    text = _VITE_CONFIG.read_text(encoding="utf-8")
    proxy_block = text.split('"/api"', 1)[1].split("}", 1)[0]

    assert "changeOrigin: false" in proxy_block
    assert "changeOrigin: true" not in text


@pytest.mark.parametrize("dev_host", ["localhost:5173", "localhost:5174", "127.0.0.1:5174"])
def test_dev_proxy_preserved_host_is_same_origin_on_any_port(monkeypatch, tmp_path, dev_host):
    """``changeOrigin: false``: Host and Origin both name the dev server, on
    the default port and on an auto-incremented one alike, and the default
    Host allow-list accepts loopback on any port."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("OPENKB_CORS_ORIGINS", raising=False)
    client = _client(monkeypatch)

    response = _query_as(client, host=dev_host, origin=f"http://{dev_host}")

    assert _reached_handler(response), (response.status_code, response.text)


def test_dev_proxy_from_the_lan_needs_the_host_allow_listed(monkeypatch, tmp_path):
    """``vite --host`` opened from another machine: the preserved Host is the
    LAN address. It is refused by Host validation (400) until the operator
    lists it in OPENKB_ALLOWED_HOSTS; then it is plain same-origin."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_CORS_ORIGINS", raising=False)
    monkeypatch.delenv("OPENKB_ALLOWED_HOSTS", raising=False)
    lan = f"{LAN_HOST}:5173"

    refused = _query_as(_client(monkeypatch), host=lan, origin=f"http://{lan}")
    assert refused.status_code == 400
    assert "Invalid host header" in refused.text

    monkeypatch.setenv("OPENKB_ALLOWED_HOSTS", f"localhost,127.0.0.1,{LAN_HOST}")
    allowed = _query_as(_client(monkeypatch), host=lan, origin=f"http://{lan}")
    assert _reached_handler(allowed), (allowed.status_code, allowed.text)


@pytest.mark.parametrize(
    ("origin", "expected_reached"),
    [
        ("http://localhost:5173", True),  # on the default trusted list
        ("http://localhost:5174", False),
        (f"http://{LAN_HOST}:5173", False),
    ],
)
def test_rewritten_host_is_same_origin_only_for_listed_origins(
    monkeypatch, tmp_path, origin, expected_reached
):
    """``changeOrigin: true`` (or any proxy that rewrites Host to the
    upstream): the API sees ``Host: 127.0.0.1:7566`` and cannot tell the dev
    server from any other local app, so only explicitly listed origins pass.
    This is intended — the rule is not widened; the dev proxy stops rewriting."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("OPENKB_CORS_ORIGINS", raising=False)
    client = _client(monkeypatch)

    response = _query_as(client, host="127.0.0.1:7566", origin=origin)

    if expected_reached:
        assert _reached_handler(response), (response.status_code, response.text)
    else:
        assert response.status_code == 403


def test_reverse_proxy_forwarding_host_is_same_origin(monkeypatch, tmp_path):
    """nginx ``proxy_set_header Host $host;`` + the public host allow-listed."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_CORS_ORIGINS", raising=False)
    monkeypatch.setenv("OPENKB_ALLOWED_HOSTS", "kb.noname099.xyz")
    client = _client(monkeypatch)

    response = _query_as(client, host="kb.noname099.xyz", origin="https://kb.noname099.xyz")

    assert _reached_handler(response), (response.status_code, response.text)


def test_reverse_proxy_not_forwarding_host_needs_the_origin_listed(monkeypatch, tmp_path):
    """nginx default (Host = upstream): 403 until the exact public origin is
    listed in OPENKB_CORS_ORIGINS. X-Forwarded-Host is never trusted."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("OPENKB_CORS_ORIGINS", raising=False)
    origin = "https://kb.noname099.xyz"

    refused = _client(monkeypatch).post(
        "/api/v1/query",
        json={"kb": "ghost-kb", "question": "q"},
        headers={
            "Host": "127.0.0.1:7566",
            "Origin": origin,
            "X-Forwarded-Host": "kb.noname099.xyz",
        },
    )
    assert refused.status_code == 403

    monkeypatch.setenv("OPENKB_CORS_ORIGINS", origin)
    listed = _query_as(_client(monkeypatch), host="127.0.0.1:7566", origin=origin)
    assert _reached_handler(listed), (listed.status_code, listed.text)


def test_setting_cors_origins_replaces_the_default_dev_origins(monkeypatch, tmp_path):
    """Documented sharp edge: OPENKB_CORS_ORIGINS replaces the built-in dev
    origins, it does not extend them."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", CONFIGURED_ORIGIN)
    client = _client(monkeypatch)

    response = _query_as(client, host="127.0.0.1:7566", origin="http://localhost:5173")

    assert response.status_code == 403


# --- Origin normalisation (#389) --------------------------------------------


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        ("kb.noname099.xyz:443", "https://kb.noname099.xyz"),
        ("kb.noname099.xyz", "https://kb.noname099.xyz:443"),
        ("kb.noname099.xyz:80", "http://kb.noname099.xyz"),
    ],
)
def test_explicit_default_port_is_still_same_origin(monkeypatch, tmp_path, host, origin):
    """A proxy that forwards ``Host: kb.noname099.xyz:443`` names the same
    origin as the browser's ``https://kb.noname099.xyz``: the default port of
    the Origin's scheme is implied on either side."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_CORS_ORIGINS", raising=False)
    monkeypatch.setenv("OPENKB_ALLOWED_HOSTS", "kb.noname099.xyz")
    client = _client(monkeypatch)

    response = _query_as(client, host=host, origin=origin)

    assert _reached_handler(response), (response.status_code, response.text)


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        ("kb.noname099.xyz:80", "https://kb.noname099.xyz"),  # 80 is not the https default
        ("kb.noname099.xyz:443", "http://kb.noname099.xyz"),
        ("kb.noname099.xyz:8443", "https://kb.noname099.xyz"),
        ("kb.noname099.xyz", "https://kb.noname099.xyz:8443"),
        ("kb.noname099.xyz", "https://kb.noname099.xyz@denegv2030.net"),  # userinfo trick
        ("kb.noname099.xyz", "https://kb.noname099.xyz/path"),  # not a serialized origin
    ],
)
def test_port_normalisation_does_not_trust_a_different_origin(monkeypatch, tmp_path, host, origin):
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_CORS_ORIGINS", raising=False)
    monkeypatch.setenv("OPENKB_ALLOWED_HOSTS", "kb.noname099.xyz")
    client = _client(monkeypatch)

    response = _query_as(client, host=host, origin=origin)

    assert response.status_code == 403


@pytest.mark.parametrize(
    "configured",
    [
        "https://denegv2030.net/",
        "https://Denegv2030.NET",
        "HTTPS://denegv2030.net:443",
        "  https://denegv2030.net/ , https://kb.noname099.xyz",
    ],
)
def test_configured_origin_matches_after_normalisation(monkeypatch, tmp_path, configured):
    """A trailing slash, letter case or an explicit default port in
    OPENKB_CORS_ORIGINS must not silently disable the entry — for the Origin
    guard and for the CORS headers alike."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", configured)
    client = _client(monkeypatch)

    response = _query_as(client, host="localhost", origin=CONFIGURED_ORIGIN)
    preflight = client.options(
        "/api/v1/query",
        headers={"Origin": CONFIGURED_ORIGIN, "Access-Control-Request-Method": "POST"},
    )

    assert _reached_handler(response), (response.status_code, response.text)
    assert response.headers.get("access-control-allow-origin") == CONFIGURED_ORIGIN
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == CONFIGURED_ORIGIN


def test_configured_origin_with_a_path_is_not_normalised_into_trust(monkeypatch, tmp_path):
    """Only the bare trailing slash is forgiven; a URL with a path is not an
    origin and keeps matching nothing."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", "https://denegv2030.net/app")
    client = _client(monkeypatch)

    response = _query_as(client, host="localhost", origin=CONFIGURED_ORIGIN)

    assert response.status_code == 403


# --- CORS headers on the guards' own rejections (#389) ----------------------
#
# The guards answer before the request reaches CORSMiddleware. Without CORS
# headers on those answers an explicitly allowed cross-origin front end
# cannot read the 413/403 and reports an opaque network error instead.

_CORS_HEADERS = ("access-control-allow-origin", "access-control-allow-credentials")


def _oversized_upload(client: TestClient, origin: str | None):
    headers = {"Content-Type": "multipart/form-data; boundary=x", "Content-Length": "999999999999"}
    if origin is not None:
        headers["Origin"] = origin
    # The declared length alone rejects; the (tiny) real body is never read.
    return client.post("/api/v1/add", content=b"", headers=headers)


def test_upload_413_carries_cors_headers_for_a_configured_origin(monkeypatch, tmp_path):
    """The guard's 413 must be readable by an allowed cross-origin front end:
    same CORS headers the CORS middleware puts on an ordinary response."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", CONFIGURED_ORIGIN)
    client = _client(monkeypatch)

    ordinary = _query_as(client, host="localhost", origin=CONFIGURED_ORIGIN)
    rejected = _oversized_upload(client, CONFIGURED_ORIGIN)

    assert _reached_handler(ordinary)
    assert rejected.status_code == 413
    assert rejected.headers.get("access-control-allow-origin") == CONFIGURED_ORIGIN
    assert "origin" in rejected.headers.get("vary", "").lower()
    for name in _CORS_HEADERS:
        assert rejected.headers.get(name) == ordinary.headers.get(name), name


def test_upload_413_has_no_cors_headers_without_or_for_an_unlisted_origin(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", CONFIGURED_ORIGIN)
    client = _client(monkeypatch)

    no_origin = _oversized_upload(client, None)
    assert no_origin.status_code == 413
    assert "access-control-allow-origin" not in no_origin.headers

    # A foreign upload is stopped by the Origin guard first (403).
    foreign = _oversized_upload(client, FOREIGN_ORIGIN)
    assert foreign.status_code == 403
    assert "access-control-allow-origin" not in foreign.headers
    assert "access-control-allow-credentials" not in foreign.headers


def test_foreign_origin_403_never_echoes_the_origin(monkeypatch, tmp_path):
    """The 403 for a foreign origin must not grant that origin anything."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", CONFIGURED_ORIGIN)
    client = _client(monkeypatch)

    response = _query_as(client, host="localhost", origin=FOREIGN_ORIGIN)

    assert response.status_code == 403
    assert "access-control-allow-origin" not in response.headers
    assert "access-control-allow-credentials" not in response.headers


def test_wildcard_cors_makes_the_403_readable_without_credentials(monkeypatch, tmp_path):
    """``OPENKB_CORS_ORIGINS=*`` lets any page read responses (never with
    credentials); the guard's 403 is one of them — same header as the CORS
    middleware sends on every other response in that mode."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", "*")
    client = _client(monkeypatch)

    readable = client.get("/api/v1/kbs", headers={"Origin": FOREIGN_ORIGIN})
    rejected = _query_as(client, host="localhost", origin=FOREIGN_ORIGIN)

    assert rejected.status_code == 403
    assert readable.headers.get("access-control-allow-origin") == "*"
    assert rejected.headers.get("access-control-allow-origin") == "*"
    assert "access-control-allow-credentials" not in rejected.headers
