"""Host allow-list and bind-exposure guard for the REST API.

Two independent controls from the security review (#241):

* :func:`configure_trusted_hosts` — Host-header validation (Starlette's
  ``TrustedHostMiddleware``) so a DNS-rebinding page cannot reach the API with
  a foreign ``Host`` header.
* :func:`ensure_safe_bind` — ``openkb-api`` refuses to bind a non-loopback
  interface unless ``OPENKB_API_TOKEN`` is set, so an unauthenticated API can
  never be exposed on a reachable interface.
"""

from __future__ import annotations

import logging
import os

from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware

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
