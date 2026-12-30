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
- :class:`UploadBodyLimitMiddleware` — rejects oversized form uploads on
  their declared ``Content-Length`` before the body is read, and cuts off
  bodies without one (chunked) at the limit while they stream.
"""

from __future__ import annotations

import errno
import hmac
import logging
import os
import sysconfig
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Request
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from openkb import config
from openkb.config_files import ConfigError, UnusableModelError
from openkb.connectors.credentials import CONNECTOR_ENV_KEYS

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


def token_matches(sent: str, expected: str) -> bool:
    """Compare a header value with the configured token in constant time.

    As bytes, because ``compare_digest`` refuses text with non-ASCII letters.
    Header values arrive decoded as latin-1.
    """
    return hmac.compare_digest(sent.encode("latin-1"), expected.encode("utf-8", "surrogateescape"))


def configure_trusted_hosts(app: FastAPI) -> None:
    """Reject (400) requests whose ``Host`` header is not on the allow-list."""
    hosts = allowed_hosts()
    # The Host header writes an IPv6 address in brackets: ``[::1]:7566``.
    hosts += [f"[{host}]" for host in hosts if ":" in host and not host.startswith("[")]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)


def is_loopback_bind(host: str) -> bool:
    """True when ``host`` names a loopback interface (127.0.0.0/8, ::1, localhost)."""
    value = host.strip().lower()
    return value in LOOPBACK_BIND_HOSTS or value.startswith("127.")


# See ``llm_endpoint.resolve_env_value``.
_MODEL_VARS = ("LLM_API_KEY", "OPENKB_LOCAL_AUTODETECT")
# Read from the global file and from the one of a knowledge base.
_KB_VARS = (*_MODEL_VARS, *CONNECTOR_ENV_KEYS)


def _unread_settings() -> dict[Path, list[str]]:
    """``.env`` files that the server does not read, with the names of its settings in them.

    The server takes them from its environment and from the ``.env`` of the folder
    it is started in. Before #672 two libraries also loaded a ``.env`` above the installed
    packages or above the current folder, so a token there worked.
    """
    here = Path.cwd()
    folders = [*here.parents]
    for start in (Path(__file__), Path(sysconfig.get_path("purelib"))):
        folders += [folder for folder in start.absolute().parents if folder != here]
    folders.append(config.GLOBAL_CONFIG_DIR)
    found = {}
    for path in dict.fromkeys(folder / ".env" for folder in folders):
        try:
            values = dotenv_values(path)
        except (OSError, UnicodeDecodeError):
            continue  # not a file that could have been loaded before
        names = [
            n for n, v in values.items() if v and (n.startswith("OPENKB_") or n in _MODEL_VARS)
        ]
        # A home folder can have ``.openkb/skills`` and is no knowledge base.
        if path.parent == config.GLOBAL_CONFIG_DIR or config._is_kb_dir(path.parent):
            names = [name for name in names if name not in _KB_VARS]
        if names:
            found[path] = names
    return found


def unread_token_files() -> list[Path]:
    """``.env`` files with an ``OPENKB_API_TOKEN`` that the server does not read."""
    return [path for path, names in _unread_settings().items() if "OPENKB_API_TOKEN" in names]


def warn_unread_settings() -> None:
    """Name the settings, other than the token, that stand in a file nobody reads (#877)."""
    for path, names in _unread_settings().items():
        missing = [n for n in names if n != "OPENKB_API_TOKEN" and n not in os.environ]
        if missing:
            logger.warning(
                "%s has %s, but this file is NOT read. Put what the server needs into "
                "the environment or into %s.",
                path,
                ", ".join(missing),
                Path.cwd() / ".env",
            )


def unread_token_hint() -> str:
    """The end of a message about a missing token: a file that looks like it sets one."""
    return "".join(
        f"\n  {path} has OPENKB_API_TOKEN, but this file is NOT read. "
        f"Put the token into the environment or into {Path.cwd() / '.env'}."
        for path in unread_token_files()
    )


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
        "OPENKB_API_TOKEN, or bind a loopback address (e.g. 127.0.0.1).%s",
        host,
        unread_token_hint(),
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


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _split_origin(value: str) -> tuple[str, str, int | None] | None:
    """Parse a serialized origin into ``(scheme, host, port)``, lower-cased.

    The port is ``None`` when absent or equal to the scheme's default, so
    ``https://kb.noname099.xyz:443`` and ``https://kb.noname099.xyz`` compare
    equal. A lone trailing slash is tolerated. Anything that is not an origin
    — ``null``, userinfo (``http://localhost@other``), a path, a query —
    yields ``None`` and can therefore never be trusted.
    """
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return None
    if not parts.scheme or not parts.hostname or "@" in parts.netloc:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    scheme = parts.scheme.lower()
    if port == _DEFAULT_PORTS.get(scheme):
        port = None
    return scheme, parts.hostname.lower(), port


def normalize_origin(value: str) -> str:
    """Canonical form of a configured origin — the form browsers send.

    Lower-case scheme and host, no trailing slash, no default port. A value
    that is not an origin (``*``, a URL with a path) is returned stripped but
    otherwise untouched, so it keeps matching exactly what it matched before.
    """
    parsed = _split_origin(value)
    if parsed is None:
        return value.strip()
    scheme, host, port = parsed
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    return f"{scheme}://{host}" + (f":{port}" if port is not None else "")


def configured_cors_origins() -> tuple[list[str], bool]:
    """Return ``(origins, wildcard)`` parsed from ``OPENKB_CORS_ORIGINS``.

    Unset/empty falls back to the local dev frontends. ``*`` is reported as
    ``(["*"], True)``: a wildcard widens response reading (CORS) but grants
    NO state-changing trust — see ``is_trusted_origin`` below. Entries are
    normalised (:func:`normalize_origin`) so a trailing slash, letter case or
    an explicit default port cannot silently disable one — for the CORS
    middleware and the Origin guard alike.
    """
    raw = os.environ.get("OPENKB_CORS_ORIGINS", "")
    if raw.strip() == "*":
        return ["*"], True
    origins = [normalize_origin(o) for o in raw.split(",") if o.strip()]
    return origins or list(_DEFAULT_TRUSTED_ORIGINS), False


def _is_trusted_origin(origin: str, host: str | None) -> bool:
    """Whether a request ``Origin`` may perform state-changing requests.

    Trusted: an origin listed explicitly in ``OPENKB_CORS_ORIGINS`` (a
    configured ``*`` never matches a concrete origin, so it does not count),
    or the request's own origin (the ``Origin`` host and port equal the
    ``Host`` header). ``Origin: null`` (sandboxed frames, ``file://``) matches
    neither and is treated as foreign.

    The scheme cannot take part in the same-origin comparison: behind a
    TLS-terminating proxy the API only ever sees plain HTTP. It decides one
    thing — which port is the default: ``Host: kb.noname099.xyz:443`` is the
    same origin as ``https://kb.noname099.xyz``, and a ``Host`` without a
    port stands for the default port of the Origin's scheme.
    ``X-Forwarded-Host`` is deliberately not consulted.
    """
    parsed = _split_origin(origin)
    if parsed is None:
        return False
    origins, _wildcard = configured_cors_origins()
    if normalize_origin(origin) in origins:
        return True
    if not host:
        return False
    try:
        host_parts = urlsplit("//" + host.strip())
        host_port = host_parts.port
    except ValueError:
        return False
    if not host_parts.hostname or "@" in host_parts.netloc:
        return False
    scheme, origin_host, origin_port = parsed
    if host_port == _DEFAULT_PORTS.get(scheme):
        host_port = None
    return origin_host == host_parts.hostname.lower() and origin_port == host_port


def _guard_rejection(scope: Scope, status_code: int, detail: str) -> JSONResponse:
    """Build a guard's own error response, readable by an allowed front end.

    The guards answer outside ``CORSMiddleware``, so their responses would
    carry no CORS headers and an explicitly allowed cross-origin front end
    would see an opaque network error instead of the 413/403. This mirrors
    what the CORS middleware sends on an ordinary response: the request's
    ``Origin`` echoed (with ``Vary: Origin`` and credentials) only when it is
    on the configured list, a bare ``*`` in wildcard mode, and nothing at all
    for any other origin.
    """
    headers: dict[str, str] = {}
    origin = Headers(scope=scope).get("origin")
    if origin is not None:
        origins, wildcard = configured_cors_origins()
        if wildcard:
            headers["Access-Control-Allow-Origin"] = "*"
        elif origin in origins:
            headers["Access-Control-Allow-Origin"] = origin
            headers["Access-Control-Allow-Credentials"] = "true"
            headers["Vary"] = "Origin"
    return JSONResponse({"detail": detail}, status_code=status_code, headers=headers)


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
        response = _guard_rejection(
            scope, 403, "Foreign Origin is not allowed on state-changing routes."
        )
        await response(scope, receive, send)


async def _name_too_long(_request: Request, exc: Exception) -> JSONResponse:
    """A name the file system cannot hold is the client's mistake, not a crash."""
    if not isinstance(exc, OSError) or exc.errno != errno.ENAMETOOLONG:
        raise exc
    return JSONResponse({"detail": "A file or folder name is too long."}, status_code=400)


async def _unreadable_settings(_request: Request, exc: Exception) -> JSONResponse:
    """A broken settings file fails this request with its reason, not the server."""
    if not isinstance(exc, ConfigError):
        raise exc
    logger.error("%s", exc.message)  # the full path stays in the server log
    status = 409 if isinstance(exc, UnusableModelError) else 500
    return JSONResponse({"detail": exc.public_message}, status_code=status)


def add_request_guards(app: FastAPI, *, max_upload_bytes: int) -> None:
    """Install the request guards; the last one added is the outermost."""
    app.add_exception_handler(OSError, _name_too_long)
    app.add_exception_handler(ConfigError, _unreadable_settings)
    # Cap form uploads before the body is spooled: on Content-Length, else while streaming (#247).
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


# Form bodies are parsed in full — multipart parts spooled to disk, urlencoded
# fields held in memory — before any endpoint or dependency code runs.
_FORM_CONTENT_TYPES = frozenset({b"multipart/form-data", b"application/x-www-form-urlencoded"})


def _is_upload_request(scope: Scope) -> bool:
    for name, value in scope.get("headers", []):
        if name == b"content-type":
            return value.split(b";", 1)[0].strip().lower() in _FORM_CONTENT_TYPES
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


class _UploadTooLarge(HTTPException):
    """Raised from ``receive`` when a streamed form body crosses the limit.

    An ``HTTPException`` so that FastAPI, which reads the form before the
    handler runs, re-raises it as is and answers ``413`` through its normal
    exception handling (inside the CORS middleware).
    """

    def __init__(self, limit: int) -> None:
        super().__init__(status_code=413, detail=_upload_limit_detail(limit))


def _upload_limit_detail(limit: int) -> str:
    return f"Upload request exceeds limit of {limit} bytes."


class UploadBodyLimitMiddleware:
    """Cap the size of form uploads before they occupy spool disk or memory.

    FastAPI parses a form body (``multipart/form-data`` spooled to temp files,
    ``application/x-www-form-urlencoded`` held in memory) before any endpoint
    or dependency code runs, so the streaming checks in
    ``openkb.api_helpers._write_upload`` fire only after the whole body has
    been received (#247). This guard enforces ``max_request_bytes`` earlier,
    in two steps:

    * a declared ``Content-Length`` over the limit is rejected up front, with
      nothing read;
    * every other form body — chunked (no ``Content-Length``) or lying about
      its length — is counted as the application reads it. The chunk that
      crosses the limit is not delivered: reading stops and the request is
      answered ``413``. Nothing is buffered here.

    The limit covers the whole request body, multipart envelope included, and
    is fixed at application startup: ``create_app`` wires it from
    ``openkb.api_helpers.MAX_UPLOAD_REQUEST_BYTES``. The ``_write_upload``
    checks remain as the per-file cap and a last backstop.
    """

    def __init__(self, app: ASGIApp, max_request_bytes: int) -> None:
        self.app = app
        self.max_request_bytes = max_request_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _is_upload_request(scope):
            await self.app(scope, receive, send)
            return
        limit = self.max_request_bytes
        declared = _declared_content_length(scope)
        if declared is not None and declared > limit:
            await _guard_rejection(scope, 413, _upload_limit_detail(limit))(scope, receive, send)
            return

        received = 0
        exceeded = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            if exceeded:
                # Never pull more of an over-limit body off the wire.
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    raise _UploadTooLarge(limit)
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _UploadTooLarge:
            # The application did not turn the rejection into a response.
            if response_started:
                # A response may be started only once; ending here without
                # completing it makes the server drop the connection.
                logger.warning("Upload over %d bytes cut off after the response started.", limit)
                return
            await _guard_rejection(scope, 413, _upload_limit_detail(limit))(scope, receive, send)
