"""Regression tests for REST API request hardening (issue #247).

Two guards, proven red against the unguarded tree:

- the SPA fallback must serve ``index.html`` only for extensionless navigation
  paths — missing assets and ``api`` paths must stay ``404``;
- oversized uploads must be rejected on their declared ``Content-Length``
  before the multipart body is read (the streaming checks in
  ``openkb.api_helpers._write_upload`` run only after the body is spooled);
- a form body without a ``Content-Length`` (chunked) must be cut off at the
  limit while it streams (#389).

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
    """Chunked bodies declare no length: nothing can be rejected up front, so
    the inner app is called — the limit is then enforced as the body streams
    (see the streaming tests below)."""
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


# --- Streaming enforcement for bodies without a Content-Length (#389) -------
#
# A chunked upload declares no length, so the up-front check cannot fire. The
# middleware must count the body as the application reads it and stop at the
# limit — not let the whole body be spooled first.


def _run_streaming(
    chunks: list[bytes],
    *,
    max_request_bytes: int,
    content_type: str = "multipart/form-data; boundary=x",
    inner=None,
    tail: list[dict[str, Any]] | None = None,
):
    """Drive the middleware with a chunked body (no Content-Length).

    Returns ``(state, sent)``: ``state["delivered"]`` is what the inner app
    actually got, ``state["upstream_reads"]`` how often the server's
    ``receive`` was awaited.
    """
    from openkb.api_security import UploadBodyLimitMiddleware

    state: dict[str, Any] = {"delivered": 0, "upstream_reads": 0, "messages": []}
    sent: list[dict[str, Any]] = []
    queue: list[dict[str, Any]] = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]
    queue.extend(tail or [])

    async def receive():
        state["upstream_reads"] += 1
        if not queue:
            return {"type": "http.disconnect"}
        return queue.pop(0)

    async def send(message):
        sent.append(message)

    async def read_everything(scope, receive, send):  # noqa: ARG001
        while True:
            message = await receive()
            state["messages"].append(message["type"])
            if message["type"] != "http.request":
                break
            state["delivered"] += len(message.get("body", b""))
            if not message.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = UploadBodyLimitMiddleware(
        inner or read_everything, max_request_bytes=max_request_bytes
    )
    scope = _upload_scope(content_length=None, content_type=content_type)
    state["scope"] = scope
    state["receive"] = receive
    asyncio.run(middleware(scope, receive, send))
    return state, sent


def _response_starts(sent: list[dict[str, Any]]) -> list[int]:
    return [m["status"] for m in sent if m["type"] == "http.response.start"]


def test_chunked_upload_is_cut_off_at_the_limit_while_streaming():
    """100 chunks of 40 bytes against a 100-byte limit: reading stops at the
    chunk that crosses the limit; the other 97 are never pulled off the wire."""
    chunk = b"a" * 40
    state, sent = _run_streaming([chunk] * 100, max_request_bytes=100)

    _assert_rejected_413(sent)
    assert _response_starts(sent) == [413]
    assert state["delivered"] <= 100
    assert state["upstream_reads"] == 3  # 40 + 40 + the crossing chunk


def test_chunked_upload_within_the_limit_is_delivered_untouched():
    state, sent = _run_streaming([b"a" * 40, b"b" * 40, b"c" * 20], max_request_bytes=100)

    assert _response_starts(sent) == [200]
    assert state["delivered"] == 100  # exactly at the limit is allowed


def test_chunked_urlencoded_form_is_limited_like_multipart():
    """A form body is parsed (and held in memory) before any handler runs,
    whatever its encoding — the limit is not multipart-only."""
    state, sent = _run_streaming(
        [b"k=" + b"a" * 60, b"a" * 60, b"a" * 60],
        max_request_bytes=100,
        content_type="application/x-www-form-urlencoded",
    )

    _assert_rejected_413(sent)
    assert state["delivered"] <= 100
    assert state["upstream_reads"] == 2


def test_chunked_json_body_is_not_counted():
    """Unchanged scope: non-form bodies are not this guard's business."""
    state, sent = _run_streaming(
        [b"a" * 60] * 5, max_request_bytes=100, content_type="application/json"
    )

    assert _response_starts(sent) == [200]
    assert state["delivered"] == 300


def test_streaming_limit_does_not_start_a_second_response():
    """If the app already began answering when the limit trips, the guard
    cannot send a 413 on top — it ends the exchange without a second start."""

    async def answers_then_reads(scope, receive, send):  # noqa: ARG001
        await send({"type": "http.response.start", "status": 200, "headers": []})
        while True:
            message = await receive()
            if message["type"] != "http.request" or not message.get("more_body", False):
                break

    state, sent = _run_streaming([b"a" * 60] * 5, max_request_bytes=100, inner=answers_then_reads)

    assert _response_starts(sent) == [200]
    assert state["upstream_reads"] == 2


def test_streaming_limit_stops_reading_even_if_the_app_keeps_asking():
    """An app that swallows the rejection and calls receive() again gets a
    disconnect — the server's receive is not awaited for more body."""
    seen: list[str] = []

    async def stubborn(scope, receive, send):
        for _ in range(4):
            try:
                message = await receive()
            except Exception as exc:  # noqa: BLE001 - the app swallows it
                seen.append(type(exc).__name__)
                continue
            seen.append(message["type"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    state, sent = _run_streaming([b"a" * 60] * 50, max_request_bytes=100, inner=stubborn)

    assert state["upstream_reads"] == 2
    assert seen[0] == "http.request"
    assert seen[2:] == ["http.disconnect", "http.disconnect"]
    assert _response_starts(sent) == [200]  # the app's own; never two


def test_streaming_passes_a_client_disconnect_through():
    state, sent = _run_streaming([], max_request_bytes=100, tail=[{"type": "http.disconnect"}])

    assert state["messages"] == ["http.disconnect"]


async def _post_streamed(app, path: str, chunks: list[bytes], headers: dict[str, str]):
    import httpx

    async def body():
        for chunk in chunks:
            yield chunk

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        return await client.post(path, content=body(), headers=headers)


def _multipart_file_body(size: int, boundary: str = "XB") -> bytes:
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="kb"\r\n\r\ntest-kb\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="stream"\r\n\r\nfalse\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="p.md"\r\n'
        "Content-Type: text/markdown\r\n\r\n"
    ).encode()
    return head + b"a" * size + f"\r\n--{boundary}--\r\n".encode()


def _limited_app(monkeypatch, kb_dir, *, request_limit: int, added: list[str]):
    monkeypatch.setattr("openkb.api.MAX_UPLOAD_REQUEST_BYTES", request_limit)
    monkeypatch.setattr("openkb.api_helpers.MAX_UPLOAD_REQUEST_BYTES", request_limit)
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)

    def fake_add(path, target_kb, **kwargs):
        added.append(path.name)
        from openkb.cli import AddFileResult

        return AddFileResult(path.name, str(path), "added", "ok")

    monkeypatch.setattr("openkb.api_helpers._add_for_api", fake_add)

    from openkb.api import create_app

    return create_app()


def _spy_on_spool(monkeypatch) -> dict[str, int]:
    """Count the bytes the multipart parser writes to its spool files."""
    import starlette.datastructures as datastructures

    spooled = {"bytes": 0}
    original = datastructures.UploadFile.write

    async def spy(self, data):
        spooled["bytes"] += len(data)
        return await original(self, data)

    monkeypatch.setattr(datastructures.UploadFile, "write", spy)
    return spooled


def test_add_endpoint_stops_a_chunked_upload_at_the_limit(monkeypatch, kb_dir):
    """End to end, the #387 repro scaled down: a 2 MB multipart upload sent
    chunked (no Content-Length) against a 2000-byte limit is refused with 413
    after at most limit + one chunk — not after the whole body was spooled."""
    chunk_size = 4096
    added: list[str] = []
    app = _limited_app(monkeypatch, kb_dir, request_limit=2000, added=added)
    spooled = _spy_on_spool(monkeypatch)
    data = _multipart_file_body(2_000_000)
    chunks = [data[i : i + chunk_size] for i in range(0, len(data), chunk_size)]

    response = asyncio.run(
        _post_streamed(
            app, "/api/v1/add", chunks, {"Content-Type": "multipart/form-data; boundary=XB"}
        )
    )

    # The client really sent it without a declared length.
    assert "content-length" not in response.request.headers
    assert response.request.headers.get("transfer-encoding") == "chunked"
    assert response.status_code == 413
    assert "Upload request exceeds limit of 2000 bytes" in response.json()["detail"]
    assert spooled["bytes"] <= 2000 + chunk_size
    assert added == []
    assert list((kb_dir / "raw").iterdir()) == []


def test_add_endpoint_chunked_413_is_readable_cross_origin(monkeypatch, kb_dir):
    """The streaming 413 carries CORS headers for a configured front end too."""
    origin = "https://denegv2030.net"
    monkeypatch.setenv("OPENKB_CORS_ORIGINS", origin)
    app = _limited_app(monkeypatch, kb_dir, request_limit=2000, added=[])
    data = _multipart_file_body(50_000)
    chunks = [data[i : i + 4096] for i in range(0, len(data), 4096)]

    response = asyncio.run(
        _post_streamed(
            app,
            "/api/v1/add",
            chunks,
            {"Content-Type": "multipart/form-data; boundary=XB", "Origin": origin},
        )
    )

    assert response.status_code == 413
    assert response.headers.get("access-control-allow-origin") == origin


def test_add_endpoint_stops_a_chunked_urlencoded_body_at_the_limit(monkeypatch, kb_dir):
    """Review note: a large urlencoded POST to the upload route was read in
    full. It is a form body like any other and hits the same limit."""
    added: list[str] = []
    app = _limited_app(monkeypatch, kb_dir, request_limit=2000, added=added)
    chunks = [b"kb=test-kb&x="] + [b"a" * 4096] * 200

    response = asyncio.run(
        _post_streamed(
            app, "/api/v1/add", chunks, {"Content-Type": "application/x-www-form-urlencoded"}
        )
    )

    assert "content-length" not in response.request.headers
    assert response.status_code == 413
    assert added == []


def test_add_endpoint_rejects_oversized_urlencoded_content_length(monkeypatch, kb_dir):
    """Declared length, urlencoded: rejected up front like multipart."""
    app = _limited_app(monkeypatch, kb_dir, request_limit=2000, added=[])

    from fastapi.testclient import TestClient

    response = TestClient(app, base_url="http://localhost").post(
        "/api/v1/add",
        content=b"kb=test-kb&x=" + b"a" * 5000,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    assert response.status_code == 413
    assert "Upload request exceeds limit" in response.json()["detail"]


def test_add_endpoint_accepts_a_chunked_upload_within_the_limit(monkeypatch, kb_dir):
    """The streaming counter must not disturb a legitimate chunked upload."""
    added: list[str] = []
    app = _limited_app(monkeypatch, kb_dir, request_limit=20_000, added=added)
    data = _multipart_file_body(5_000)
    chunks = [data[i : i + 1024] for i in range(0, len(data), 1024)]

    response = asyncio.run(
        _post_streamed(
            app, "/api/v1/add", chunks, {"Content-Type": "multipart/form-data; boundary=XB"}
        )
    )

    assert "content-length" not in response.request.headers
    assert response.status_code == 200, response.text
    assert added == ["p.md"]
