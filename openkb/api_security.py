"""Request-level and bind-level defenses for the REST API.

Host allow-list and bind exposure (#241):

* :func:`configure_trusted_hosts` — Host-header validation (Starlette's
  ``TrustedHostMiddleware``) so a DNS-rebinding page cannot reach the API with
  a foreign ``Host`` header.
* :func:`ensure_safe_bind` — ``openkb-api`` refuses to bind a non-loopback
  interface unless ``OPENKB_API_TOKEN`` is set, so an unauthenticated API can
  never be exposed on a reachable interface.

Cross-site request forgery (#244):

A browser "simple" request (form POST, multipart upload) is sent cross-site
with no CORS preflight: any web page can fire one at a local OpenKB API and
the state change executes even though CORS hides the response. JSON
endpoints are preflight-gated in browsers, but the defense below is
content-type agnostic — it guards the state-changing methods on every route
(#244).

Static mount and upload limits (#247), wired in by ``api_helpers``/``create_app``:

- :class:`SpaStaticFiles` — the Knowledge Workbench static mount whose SPA
  fallback serves ``index.html`` for extensionless navigation paths only.
- :class:`UploadBodyLimitMiddleware` — rejects oversized ``multipart``
  uploads on their declared ``Content-Length``, before the body is read.
"""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

DEFAULT_ALLOWED_HOSTS = ("localhost", "127.0.0.1", "::1")
LOOPBACK_BIND_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})


def allowed_hosts() -> list[str]:
    """Host patterns accepted by Host-header validation.

    ``OPENKB_ALLOWED_HOSTS`` (comma-separated; ``*`` disables the check)
    overrides the loopback-only default. Deployers serving a real DNS name or
    a reverse-proxied host list it there (same contract as Django's
    ``ALLOWED_HOSTS``).
    """
    raw = os.environ.get("OPENKB_ALLOWED_HOSTS", "").strip()
    if not raw:
        return list(DEFAULT_ALLOWED_HOSTS)
    return [part.strip() for part in raw.split(",") if part.strip()]


def configure_trusted_hosts(app: FastAPI) -> None:
    """Reject (400) requests whose ``Host`` header is not on the allow-list."""
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts())


def is_loopback_bind(host: str) -> bool:
    """True when ``host`` names a loopback interface (127.0.0.0/8, ::1, localhost)."""
    value = host.strip().lower()
    return value in LOOPBACK_BIND_HOSTS or value.startswith("127.")


def ensure_safe_bind(host: str) -> None:
    """Refuse a non-loopback bind when the API would be unauthenticated.

    Exits with code 2 when ``host`` is not loopback and ``OPENKB_API_TOKEN`` is
    unset — the unauthenticated (local-first) API must never listen on a
    reachable interface.
    """
    if is_loopback_bind(host) or os.environ.get("OPENKB_API_TOKEN"):
        return
    logger.error(
        "Refusing to bind non-loopback host %r without OPENKB_API_TOKEN: the "
        "REST API would be unauthenticated on a reachable interface. Set "
        "OPENKB_API_TOKEN, or bind a loopback address (e.g. 127.0.0.1).",
        host,
    )
    raise SystemExit(2)


_STATE_CHANGING_METHODS = frozenset({"DELETE", "PATCH", "POST", "PUT"})

# Local dev frontends trusted when OPENKB_CORS_ORIGINS is unset — the same
# default _configure_cors has always allowed, kept in one place so the CORS
# stack and this guard can never disagree on who is trusted.
_DEFAULT_TRUSTED_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:7566",
    "http://127.0.0.1:7566",
)


def configured_cors_origins() -> tuple[list[str], bool]:
    """Return ``(origins, wildcard)`` parsed from ``OPENKB_CORS_ORIGINS``.

    Unset/empty falls back to the local dev frontends. ``*`` is reported as
    ``(["*"], True)``: a wildcard widens response reading (CORS) but grants
    NO state-changing trust — see ``is_trusted_origin`` below.
    """
    raw = os.environ.get("OPENKB_CORS_ORIGINS", "")
    if raw.strip() == "*":
        return ["*"], True
    origins = [o.strip() for o in raw.split(",") if o.strip()]
    return origins or list(_DEFAULT_TRUSTED_ORIGINS), False


def _is_trusted_origin(origin: str, host: str | None) -> bool:
    """Whether a request ``Origin`` may perform state-changing requests.

    Trusted: an origin listed explicitly in ``OPENKB_CORS_ORIGINS`` (a
    configured ``*`` never matches a concrete origin, so it does not count),
    or the request's own origin (the ``Origin`` host equals the ``Host``
    header). ``Origin: null`` (sandboxed frames, ``file://``) matches
    neither and is treated as foreign.
    """
    origins, _wildcard = configured_cors_origins()
    if origin in origins:
        return True
    if not host:
        return False
    return urlsplit(origin).netloc.lower() == host.lower()


class RejectForeignOriginMiddleware:
    """Reject state-changing requests whose ``Origin`` header is foreign.

    Requests without an ``Origin`` header (curl, scripts, server-to-server —
    nothing ambient for a browser to forge) and same-origin or explicitly
    configured browser requests pass through untouched. Runs as pure ASGI so
    a rejection short-circuits before the body is parsed and streaming
    responses are never wrapped.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in _STATE_CHANGING_METHODS:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin is None or _is_trusted_origin(origin, headers.get("host")):
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            {"detail": "Foreign Origin is not allowed on state-changing routes."},
            status_code=403,
        )
        await response(scope, receive, send)


def add_request_guards(app: FastAPI, *, max_upload_bytes: int) -> None:
    """Install the request guards; the last one added is the outermost."""
    # Reject oversized uploads on Content-Length before the multipart body is spooled (#247).
    app.add_middleware(UploadBodyLimitMiddleware, max_request_bytes=max_upload_bytes)
    # CSRF guard (#244): refuses foreign-Origin mutations early.
    app.add_middleware(RejectForeignOriginMiddleware)
    # Outermost: the Host allow-list (#241) is checked before the CSRF guard
    # compares Origin against that Host.
    configure_trusted_hosts(app)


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
