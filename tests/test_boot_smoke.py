"""The boot check of the CI job `container-smoke` reaches real routes (#930)."""

from __future__ import annotations

import runpy
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI

import openkb.api
import openkb.version
from openkb.api_security import configure_trusted_hosts

_SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "boot_smoke.py"


@pytest.fixture(autouse=True)
def _environment(monkeypatch):
    monkeypatch.setattr(openkb.version, "is_release_stamp", lambda build: True)
    for name in ("OPENKB_ALLOWED_HOSTS", "OPENKB_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def _app(status: int, *, host_filter: bool = True) -> FastAPI:
    app = FastAPI()
    app.get("/api/v1/kbs", status_code=status)(lambda: {})
    if host_filter:
        configure_trusted_hosts(app)
    return app


def test_the_real_server_passes(capsys):
    runpy.run_path(str(_SCRIPT))
    assert "GET /api/v1/kbs for 127.0.0.1:8000: 200" in capsys.readouterr().out


# Built inside the test, after the fixture has cleared the variables of the developer (#1069).
@pytest.mark.parametrize(
    ("status", "host_filter", "message"),
    [
        (404, True, "expected 200, got 404"),
        (503, True, "expected 200, got 503"),
        (200, False, "expected 400, got 200"),
    ],
    ids=["missing route", "server error", "no host filter"],
)
def test_an_unexpected_status_fails(monkeypatch, status, host_filter, message):
    app = _app(status, host_filter=host_filter)
    monkeypatch.setattr(openkb.api, "create_app", lambda: app)
    with pytest.raises(AssertionError, match=message):
        runpy.run_path(str(_SCRIPT))


@pytest.mark.parametrize("fails", [False, True], ids=["starts", "startup fails"])
def test_the_check_runs_the_lifetime_of_the_server(monkeypatch, capsys, fails):
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if fails:
            raise RuntimeError("startup failed")
        events.append("startup")
        yield
        events.append("shutdown")

    app = _app(200)
    app.router.lifespan_context = lifespan
    monkeypatch.setattr(openkb.api, "create_app", lambda: app)
    if fails:
        with pytest.raises(RuntimeError, match="startup failed"):
            runpy.run_path(str(_SCRIPT))
        assert "boot smoke ok" not in capsys.readouterr().out
    else:
        runpy.run_path(str(_SCRIPT))
        assert events == ["startup", "shutdown"]
