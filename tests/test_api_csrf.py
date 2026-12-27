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
# The public name of an API behind a reverse proxy.
PUBLIC = "kb.noname099.xyz"


def _client(monkeypatch, token: str | None = None) -> TestClient:
    if token is None:
        monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("OPENKB_API_TOKEN", token)
    return TestClient(create_app(), base_url="http://localhost")


def _set_guards(monkeypatch, *, allowed_hosts: str | None = None, cors: str | None = None):
    """Set both variables that the guards read; None means unset."""
    for name, value in (("OPENKB_ALLOWED_HOSTS", allowed_hosts), ("OPENKB_CORS_ORIGINS", cors)):
        monkeypatch.delenv(name, raising=False)
        if value is not None:
            monkeypatch.setenv(name, value)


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


@pytest.mark.parametrize(
    ("token", "cors", "headers"),
    [
        # Any website can post a multipart form: it needs no preflight.
        pytest.param(None, None, {"Origin": FOREIGN_ORIGIN}, id="foreign"),
        # Sandboxed frames and file:// pages send "null".
        pytest.param(None, None, {"Origin": "null"}, id="null"),
        # A valid token does not excuse a cross-site request.
        pytest.param(
            "secret",
            None,
            {"Origin": FOREIGN_ORIGIN, "Authorization": "Bearer secret"},
            id="with-token",
        ),
        # "*" only lets pages read responses; writing needs an exact origin.
        pytest.param(None, "*", {"Origin": FOREIGN_ORIGIN}, id="wildcard-cors"),
    ],
)
def test_add_from_a_foreign_origin_is_rejected(monkeypatch, tmp_path, token, cors, headers):
    """Refused before any handler work: 403, not the endpoint's own 4xx."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    _set_guards(monkeypatch, cors=cors)
    client = _client(monkeypatch, token=token)

    response = client.post(
        "/api/v1/add", files=_multipart("ghost-kb", with_file=True), headers=headers
    )

    assert response.status_code == 403
    assert "Origin" in response.json()["detail"]


@pytest.mark.parametrize(
    ("cors", "headers"),
    [
        pytest.param(None, {"Origin": "http://localhost"}, id="same-origin"),
        # curl, scripts and servers send no Origin: a browser has nothing to forge.
        pytest.param(None, {}, id="no-origin"),
        pytest.param(CONFIGURED_ORIGIN, {"Origin": CONFIGURED_ORIGIN}, id="configured"),
    ],
)
def test_add_from_a_trusted_origin_reaches_the_handler(monkeypatch, kb_dir, cors, headers):
    """The handler's own "No files uploaded." proves that no guard stopped it."""
    _set_guards(monkeypatch, cors=cors)
    client = _client(monkeypatch)
    kb = _use_named_kb(monkeypatch, kb_dir)

    response = client.post("/api/v1/add", files=_multipart(kb), headers=headers)

    assert response.status_code == 400
    assert response.json()["detail"] == "No files uploaded."


def test_read_only_get_foreign_origin_is_allowed(monkeypatch, tmp_path):
    """Reads are not state-changing and stay reachable cross-origin (CORS
    still gates who can read the response in a browser)."""
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    client = _client(monkeypatch)

    response = client.get("/api/v1/kbs", headers={"Origin": FOREIGN_ORIGIN})

    assert response.status_code == 200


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


@pytest.mark.parametrize(
    ("allowed_hosts", "host", "origin"),
    [
        # ``changeOrigin: false``: both headers name the dev server, on any port.
        pytest.param(None, "localhost:5174", "http://localhost:5174", id="dev-server"),
        pytest.param(None, "127.0.0.1:5174", "http://127.0.0.1:5174", id="dev-server-by-ip"),
        # ``changeOrigin: true``: only an origin on the default trusted list passes.
        pytest.param(None, "127.0.0.1:7566", "http://localhost:5173", id="listed-dev-origin"),
        # nginx ``proxy_set_header Host $host;`` + the public host allow-listed
        pytest.param(PUBLIC, PUBLIC, f"https://{PUBLIC}", id="reverse-proxy"),
        # The default port of the Origin's scheme is implied on either side (#389).
        pytest.param(PUBLIC, f"{PUBLIC}:443", f"https://{PUBLIC}", id="https-port-in-host"),
        pytest.param(PUBLIC, PUBLIC, f"https://{PUBLIC}:443", id="https-port-in-origin"),
        pytest.param(PUBLIC, f"{PUBLIC}:80", f"http://{PUBLIC}", id="http-port-in-host"),
    ],
)
def test_same_or_listed_origin_reaches_the_handler(
    monkeypatch, tmp_path, allowed_hosts, host, origin
):
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    _set_guards(monkeypatch, allowed_hosts=allowed_hosts)
    client = _client(monkeypatch)

    response = _query_as(client, host=host, origin=origin)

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
    ("cors", "host", "origin"),
    [
        # A proxy that rewrites Host (``changeOrigin: true``) hides the dev server:
        # the API cannot tell it from any other local app. The rule is not widened;
        # the dev proxy stops rewriting.
        pytest.param(None, "127.0.0.1:7566", "http://localhost:5174", id="rewritten-host"),
        # Another machine in the private network is as foreign as any other.
        pytest.param(None, "127.0.0.1:7566", f"http://{LAN_HOST}:5173", id="rewritten-host-lan"),
        # OPENKB_CORS_ORIGINS replaces the built-in dev origins, it does not extend them.
        pytest.param(
            CONFIGURED_ORIGIN, "127.0.0.1:7566", "http://localhost:5173", id="dev-list-replaced"
        ),
        # Only a bare trailing slash is forgiven in the setting.
        pytest.param(
            f"{CONFIGURED_ORIGIN}/app", "localhost", CONFIGURED_ORIGIN, id="setting-with-a-path"
        ),
        pytest.param(None, f"{PUBLIC}:80", f"https://{PUBLIC}", id="port-80-is-not-https"),
        pytest.param(None, f"{PUBLIC}:443", f"http://{PUBLIC}", id="port-443-is-not-http"),
        pytest.param(None, f"{PUBLIC}:8443", f"https://{PUBLIC}", id="other-port-in-host"),
        pytest.param(None, PUBLIC, f"https://{PUBLIC}:8443", id="other-port-in-origin"),
        pytest.param(None, PUBLIC, f"https://{PUBLIC}@denegv2030.net", id="userinfo-trick"),
        pytest.param(None, PUBLIC, f"https://{PUBLIC}/path", id="origin-with-a-path"),
    ],
)
def test_other_origin_is_rejected(monkeypatch, tmp_path, cors, host, origin):
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    _set_guards(monkeypatch, allowed_hosts=f"localhost,127.0.0.1,{PUBLIC}", cors=cors)
    client = _client(monkeypatch)

    response = _query_as(client, host=host, origin=origin)

    assert response.status_code == 403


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


# --- Origin normalisation (#389) --------------------------------------------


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
