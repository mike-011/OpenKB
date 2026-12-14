"""Cross-site request forgery defenses for the REST API.

A browser "simple" request (form POST, multipart upload) is sent cross-site
with no CORS preflight: any web page can fire one at a local OpenKB API and
the state change executes even though CORS hides the response. JSON
endpoints are preflight-gated in browsers, but the defense below is
content-type agnostic — it guards the state-changing methods on every route
(#244).
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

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
