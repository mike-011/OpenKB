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
"""

from __future__ import annotations

import logging
import os
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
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
