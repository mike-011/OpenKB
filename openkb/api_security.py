"""Security-hardening helpers for the REST API server surface.

Kept out of :mod:`openkb.api` / :mod:`openkb.api_helpers` on purpose: both sit
at the 800-line gate (docs/golden-principles.md#file-size), and these guards
are cohesive on their own. Wired in by ``api_helpers._mount_web_ui``.

Guards (issue #247):

- :class:`SpaStaticFiles` — the Knowledge Workbench static mount whose SPA
  fallback serves ``index.html`` for extensionless navigation paths only.
"""

from __future__ import annotations

from typing import Any

from starlette.staticfiles import StaticFiles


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
