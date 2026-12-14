"""Security-hardening helpers for the REST API server surface.

Kept out of :mod:`openkb.api` / :mod:`openkb.api_helpers` on purpose: both sit
at the 800-line gate (docs/golden-principles.md#file-size), and these guards
are cohesive on their own. Wired in by ``api_helpers._mount_web_ui``.

Guards (issue #247):

- :class:`SpaStaticFiles` — the Knowledge Workbench static mount whose SPA
  fallback serves ``index.html`` for extensionless navigation paths only.
- :class:`UploadBodyLimitMiddleware` — rejects oversized ``multipart``
  uploads on their declared ``Content-Length``, before the body is read.
"""

from __future__ import annotations

from typing import Any

from starlette.responses import JSONResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send


def spa_fallback_allowed(path: str) -> bool:
    """Whether a missing static ``path`` may fall back to the SPA shell.

    Narrowed in #247: the fallback exists so SPA deep links survive a refresh
    or paste (#57), so only extensionless navigation paths may use it. A final
    segment with a file extension is an asset reference and must 404 when
    missing, and ``api`` paths must never resolve to the shell — a missing
    endpoint has to surface as an error, not an HTML 200.
    """
    normalized = path.strip("/")
    if normalized == "api" or normalized.startswith("api/"):
        return False
    return "." not in normalized.rsplit("/", 1)[-1]


class SpaStaticFiles(StaticFiles):
    """StaticFiles with a narrowed SPA fallback (issue #247).

    Plain ``StaticFiles(html=True)`` 404s unknown deep links (#57); the
    Knowledge Workbench is a single-page app and must answer with index.html
    so refresh/deep links work. The fallback is narrow (see
    :func:`spa_fallback_allowed`): missing assets and ``api`` paths stay 404.
    """

    def lookup_path(self, path: str) -> tuple[str, Any]:
        found = super().lookup_path(path)
        if found[0]:
            return found
        if not spa_fallback_allowed(path):
            return found
        return super().lookup_path("index.html")


def _is_upload_request(scope: Scope) -> bool:
    for name, value in scope.get("headers", []):
        if name == b"content-type":
            return value.split(b";", 1)[0].strip().lower() == b"multipart/form-data"
    return False


def _declared_content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            try:
                size = int(value)
            except ValueError:
                return None
            return size if size >= 0 else None
    return None


class UploadBodyLimitMiddleware:
    """Reject oversized uploads on ``Content-Length``, before the body is read.

    FastAPI parses ``multipart/form-data`` (spooling every part to a temp file)
    before any endpoint or dependency code runs, so the streaming checks in
    ``openkb.api_helpers._write_upload`` fire only after the whole body has been
    received (#247). This guard rejects up front when the declared
    ``Content-Length`` already exceeds ``max_request_bytes``, so an oversized
    upload never occupies spool disk or memory.

    The declared length covers the whole request body, multipart envelope
    included. Requests without a ``Content-Length`` (chunked) and bodies that
    lie about their length fall through to the ``_write_upload`` streaming
    checks, which remain the enforcement backstop. The limit is fixed at
    application startup: ``create_app`` wires it from
    ``openkb.api_helpers.MAX_UPLOAD_REQUEST_BYTES``.
    """

    def __init__(self, app: ASGIApp, max_request_bytes: int) -> None:
        self.app = app
        self.max_request_bytes = max_request_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _is_upload_request(scope):
            await self.app(scope, receive, send)
            return
        declared = _declared_content_length(scope)
        if declared is None or declared <= self.max_request_bytes:
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            {"detail": f"Upload request exceeds limit of {self.max_request_bytes} bytes."},
            status_code=413,
        )
        await response(scope, receive, send)
