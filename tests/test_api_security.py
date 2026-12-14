"""Host validation (DNS rebinding) and non-loopback bind guard.

Regression tests for security finding #241: the REST API accepted requests
with any ``Host`` header (so a DNS-rebinding page got the whole API — read
wikis, delete a KB, init a KB at any absolute path), and ``openkb-api`` would
bind a non-loopback interface without ``OPENKB_API_TOKEN``, exposing the
unauthenticated API on a reachable interface.
"""

from __future__ import annotations

import sys

import pytest
import uvicorn
from fastapi.testclient import TestClient

from openkb.api import create_app, main

# Fictional-domain pool (docs/golden-principles.md data-hygiene rule).
FOREIGN_HOST = "noname099.xyz"


def _client(
    monkeypatch,
    token: str | None = "secret",
    allowed_hosts: str | None = None,
    base_url: str = "http://localhost",
) -> TestClient:
    if token is None:
        monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    else:
        monkeypatch.setenv("OPENKB_API_TOKEN", token)
    if allowed_hosts is None:
        monkeypatch.delenv("OPENKB_ALLOWED_HOSTS", raising=False)
    else:
        monkeypatch.setenv("OPENKB_ALLOWED_HOSTS", allowed_hosts)
    return TestClient(create_app(), base_url=base_url)


def _spy_uvicorn_run(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def _run(*args, **kwargs) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(uvicorn, "run", _run)
    return calls


def test_foreign_host_is_rejected_on_init(monkeypatch, tmp_path):
    """Reviewer repro (#241): POST /init with a foreign Host and an absolute
    path must be refused — no 200, and nothing created outside the KB root."""
    client = _client(monkeypatch, token=None, base_url=f"http://{FOREIGN_HOST}")
    root = tmp_path / "api-kbs"
    target = tmp_path / "outside-root"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENKB_KB_ROOT", str(root))
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", tmp_path / "global.yaml")
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", tmp_path)

    response = client.post(
        "/api/v1/init",
        json={"kb": "rebind-probe", "path": str(target)},
    )

    assert response.status_code == 400
    assert not target.exists()


def test_foreign_host_is_rejected_on_read_endpoint(monkeypatch):
    """A DNS-rebinding page must not read the KB list either."""
    client = _client(monkeypatch, token=None, base_url=f"http://{FOREIGN_HOST}")

    response = client.get("/api/v1/kbs")

    assert response.status_code == 400


def test_localhost_host_is_accepted_by_default(monkeypatch):
    """Loopback names pass Host validation with no configuration."""
    client = _client(monkeypatch, token=None)

    response = client.get("/api/v1/version")

    assert response.status_code == 200


def test_allowed_hosts_env_override_permits_named_host(monkeypatch):
    """OPENKB_ALLOWED_HOSTS widens the allow-list (reverse-proxy/remote use)."""
    client = _client(
        monkeypatch,
        token=None,
        allowed_hosts=FOREIGN_HOST,
        base_url=f"http://{FOREIGN_HOST}",
    )

    response = client.get("/api/v1/kbs")

    assert response.status_code == 200


def test_main_refuses_non_loopback_bind_without_token(monkeypatch):
    """`openkb-api --host 0.0.0.0` with no OPENKB_API_TOKEN must not start."""
    calls = _spy_uvicorn_run(monkeypatch)
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["openkb-api", "--host", "0.0.0.0"])

    with pytest.raises(SystemExit) as excinfo:
        main()

    assert excinfo.value.code == 2
    assert calls == []


def test_main_allows_non_loopback_bind_with_token(monkeypatch):
    """With a token configured the exposed bind is the deployer's choice."""
    calls = _spy_uvicorn_run(monkeypatch)
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr(sys, "argv", ["openkb-api", "--host", "0.0.0.0"])

    main()

    assert len(calls) == 1
    assert calls[0]["host"] == "0.0.0.0"


def test_main_allows_loopback_bind_without_token(monkeypatch):
    """Local-first default: loopback bind stays open with no token."""
    calls = _spy_uvicorn_run(monkeypatch)
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["openkb-api", "--host", "127.0.0.1"])

    main()

    assert len(calls) == 1
    assert calls[0]["host"] == "127.0.0.1"
