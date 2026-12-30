"""The telemetry of ``fastapi``: off, unless the operator asks for it (#945).

Without this, ``fastapi`` reports each request, with its path and query, as soon as
any library in the process sets up an OpenTelemetry provider. LiteLLM does that with
``callbacks: [otel]``. Paths and queries can hold names of knowledge bases and pages.

``OPENKB_API_TELEMETRY=1`` turns it on. See ``docs/dependency-pins.md``.
"""

from __future__ import annotations

import os

from fastapi.telemetry import TelemetryConfig

TELEMETRY_ENV = "OPENKB_API_TELEMETRY"


def telemetry_config() -> TelemetryConfig:
    """The ``telemetry`` argument for ``FastAPI()``.

    Every key is given: a missing one falls back to "on", and ``auto_configure`` to
    the variable ``FASTAPI_OTEL_AUTO_CONFIGURE``.
    """
    on = os.environ.get(TELEMETRY_ENV, "").strip().lower() in ("1", "true", "yes", "on")
    return {
        "tracing": on,
        "metrics": on,
        "logs": on,
        "operation_spans": on,
        "auto_configure": on,
    }
