"""Artifact HTML is model output and must never run as the app (#236).

``Content-Security-Policy: sandbox`` gives a directly opened response an opaque
origin, so its scripts cannot read the API token the Workbench stores.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app


@pytest.fixture
def client(monkeypatch, tmp_path):
    kb = tmp_path / "kb"
    (kb / ".openkb").mkdir(parents=True)
    (kb / "wiki").mkdir()
    (kb / "output").mkdir()
    (kb / "output" / "page.html").write_text("<p>artifact</p>", encoding="utf-8")
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    for module in ("openkb.api_output", "openkb.api_graph"):
        monkeypatch.setattr(f"{module}._resolve_kb", lambda name: kb)
    return TestClient(create_app(), base_url="http://localhost")


@pytest.mark.parametrize(
    "url", ["/api/v1/output?kb=k&path=output/page.html", "/api/v1/graph/html?kb=k"]
)
def test_html_artifacts_are_served_sandboxed(client, url):
    response = client.get(url)
    assert response.status_code == 200, response.text
    policy = response.headers["content-security-policy"]
    assert "sandbox" in policy
    assert "allow-same-origin" not in policy
    assert response.headers["x-content-type-options"] == "nosniff"
