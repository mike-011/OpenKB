"""Regression tests for REST API request hardening (issue #247).

Two guards, proven red against the unguarded tree:

- the SPA fallback must serve ``index.html`` only for extensionless navigation
  paths — missing assets and ``api`` paths must stay ``404``;
- oversized uploads must be rejected on their declared ``Content-Length``
  before the multipart body is read (the streaming checks in
  ``openkb.api_helpers._write_upload`` run only after the body is spooled).

Every ``openkb.api_security`` name is imported lazily, inside the test that
needs it, so each test goes red individually against a tree without the module.
"""

from __future__ import annotations

import asyncio
from typing import Any


def _spa_client(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openkb.api_security import SpaStaticFiles

    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<html>spa-shell</html>", encoding="utf-8")
    (web / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    app = FastAPI()
    app.mount("/", SpaStaticFiles(directory=str(web), html=True), name="web-ui")
    return TestClient(app)


def test_spa_deep_links_still_serve_the_shell(tmp_path):
    """Preserved contract (#57): extensionless SPA routes fall back to the shell."""
    client = _spa_client(tmp_path)

    response = client.get("/wiki/some-page")

    assert response.status_code == 200
    assert "spa-shell" in response.text


def test_spa_existing_assets_are_served(tmp_path):
    """Preserved contract: real files are served as themselves."""
    client = _spa_client(tmp_path)

    response = client.get("/assets/app.js")

    assert response.status_code == 200
    assert response.text == "console.log(1)"


def test_spa_missing_assets_return_404(tmp_path):
    """A missing asset must 404, never silently answer with the HTML shell."""
    client = _spa_client(tmp_path)

    for path in ("/assets/missing.js", "/favicon.ico", "/styles/site.css"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert "spa-shell" not in response.text, path


def test_spa_api_paths_never_resolve_to_the_shell(tmp_path):
    """A missing endpoint must surface as an error, not an HTML 200."""
    client = _spa_client(tmp_path)

    for path in ("/api", "/api/", "/api/v1/unknown"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert "spa-shell" not in response.text, path


def test_spa_root_serves_the_index_page(tmp_path):
    client = _spa_client(tmp_path)

    response = client.get("/")

    assert response.status_code == 200
    assert "spa-shell" in response.text


def test_spa_fallback_policy_table():
    """The fallback is narrow: navigation only, asset and api lookalikes never."""
    from openkb.api_security import spa_fallback_allowed

    assert spa_fallback_allowed("wiki/some-page") is True
    assert spa_fallback_allowed("v1.2/release-notes") is True  # dot outside the last segment
    assert spa_fallback_allowed("") is True  # root
    assert spa_fallback_allowed("assets/missing.js") is False
    assert spa_fallback_allowed("favicon.ico") is False
    assert spa_fallback_allowed("api") is False
    assert spa_fallback_allowed("api/v1/unknown") is False


def _upload_scope(
    *,
    content_length: str | None = None,
    content_type: str = "multipart/form-data; boundary=x",
) -> dict[str, Any]:
    headers = [(b"content-type", content_type.encode())]
    if content_length is not None:
        headers.append((b"content-length", content_length.encode()))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/add",
        "raw_path": b"/api/v1/add",
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 7566),
    }


def _drain_middleware(scope, *, max_request_bytes: int):
    """Run the middleware over ``scope`` with a spy inner app and body.

    Returns ``(inner_calls, sent)``. ``receive`` raises if touched, so a
    ``413`` proves the rejection happened before the body was read.
    """
    from openkb.api_security import UploadBodyLimitMiddleware

    inner_calls: list[str] = []
    sent: list[dict[str, Any]] = []

    async def inner(scope, receive, send):  # noqa: ARG001
        inner_calls.append("inner")

    async def receive():
        raise AssertionError("the request body must not be read")

    async def send(message):
        sent.append(message)

    middleware = UploadBodyLimitMiddleware(inner, max_request_bytes=max_request_bytes)
    asyncio.run(middleware(scope, receive, send))
    return inner_calls, sent


def _assert_rejected_413(sent: list[dict[str, Any]]) -> None:
    assert sent, "no response was sent"
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 413
    body = b"".join(message.get("body", b"") for message in sent)
    assert b"Upload request exceeds limit" in body


def test_upload_limit_rejects_on_content_length_before_the_body_is_read():
    """The declared size alone must reject — with the body never consumed."""
    inner_calls, sent = _drain_middleware(
        _upload_scope(content_length="5000"), max_request_bytes=100
    )

    assert inner_calls == []
    _assert_rejected_413(sent)


def test_upload_limit_passes_through_within_limit():
    inner_calls, sent = _drain_middleware(_upload_scope(content_length="50"), max_request_bytes=100)

    assert inner_calls == ["inner"]


def test_upload_limit_passes_through_without_content_length():
    """Chunked bodies declare no length: the _write_upload checks stay the backstop."""
    inner_calls, sent = _drain_middleware(_upload_scope(content_length=None), max_request_bytes=100)

    assert inner_calls == ["inner"]


def test_upload_limit_ignores_non_multipart_requests():
    """The guard is about uploads; JSON bodies are validated elsewhere."""
    inner_calls, sent = _drain_middleware(
        _upload_scope(content_length="5000", content_type="application/json"),
        max_request_bytes=100,
    )

    assert inner_calls == ["inner"]


def test_add_endpoint_rejects_oversized_content_length(monkeypatch, kb_dir):
    """End to end: /api/v1/add answers 413 before anything is written down."""
    # create_app wires the middleware from openkb.api's own binding (copied
    # from openkb.api_helpers at import), so patch both bindings: the early
    # guard reads the former, the _write_upload backstop the latter. Patching
    # only api_helpers passes in isolation (fresh import copies the patched
    # value) but not in the full suite (openkb.api is already imported).
    monkeypatch.setattr("openkb.api.MAX_UPLOAD_REQUEST_BYTES", 100)
    monkeypatch.setattr("openkb.api_helpers.MAX_UPLOAD_REQUEST_BYTES", 100)
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)

    added: list[str] = []

    def fake_add(path, target_kb, **kwargs):
        added.append(path.name)
        from openkb.cli import AddFileResult

        return AddFileResult(path.name, str(path), "added", "ok")

    monkeypatch.setattr("openkb.api_helpers._add_for_api", fake_add)

    from fastapi.testclient import TestClient

    from openkb.api import create_app

    client = TestClient(create_app(), base_url="http://localhost")
    response = client.post(
        "/api/v1/add",
        data={"kb": "test-kb", "stream": "false"},
        files=[("files", ("paper.md", b"# Paper", "text/markdown"))],
        headers={"Authorization": "Bearer secret"},
    )

    assert response.status_code == 413
    assert "Upload request exceeds limit" in response.json()["detail"]
    assert added == []
    assert not (kb_dir / "raw" / "paper.md").exists()
