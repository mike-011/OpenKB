"""Packaging boot smoke (CI: container-smoke job).

Runs inside a clean python:3.11-slim container where openkb was installed
from the built wheel with all extras. Boots the REST app with no LLM
calls. Catches broken wheels, missing deps, missing extras (#46 class),
API import/boot regressions and unstamped wheels (#202 class).
"""

from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.version import is_release_stamp, version_info

# The test client calls itself `testserver`, and the host filter answers that name
# with 400 before any route is reached (#930). So each request names its host and
# has one expected status. `GET /` is not here: this wheel has no web bundle, the
# web-e2e job checks it.
HOST = "127.0.0.1:8000"
# Only the context manager makes the test client run startup and shutdown (#1069).
with TestClient(create_app()) as client:
    for path, host, expected in (
        ("/api/v1/kbs", HOST, 200),
        ("/openapi.json", HOST, 200),
        ("/api/v1/kbs", "other.example", 400),
    ):
        resp = client.get(path, headers={"host": host})
        assert resp.status_code == expected, (
            f"GET {path} for {host}: expected {expected}, got {resp.status_code}: {resp.text[:500]}"
        )
        print(f"GET {path} for {host}: {resp.status_code}")

# The wheel must carry the baked build stamp (#202): without it every wheel
# reports the `dev` fallback, silently losing build identity in production.
info = version_info()
assert is_release_stamp(info["build"]), f"wheel is unstamped: {info}"
print("boot smoke ok")
