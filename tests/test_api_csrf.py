"""CSRF regression tests: foreign-Origin rejection on state-changing routes.

A ``multipart/form-data`` POST is a browser *simple* request: a foreign web
page can send one with no CORS preflight, so the request executes on an
unauthenticated local API and can plant a document / trigger an LLM compile
even though the response is unreadable (GitHub #244). State-changing requests
whose ``Origin`` is foreign must be rejected with 403; reads, same-origin
requests and requests without an ``Origin`` (curl, scripts) keep working.
"""

from __future__ import annotations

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
