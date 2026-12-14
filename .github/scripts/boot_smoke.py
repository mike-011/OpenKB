"""Packaging boot smoke (CI: container-smoke job).

Runs inside a clean python:3.11-slim container where openkb was installed
from the built wheel with all extras. Boots the REST app with no LLM
calls. Catches broken wheels, missing deps, missing extras (#46 class),
API import/boot regressions and unstamped wheels (#202 class).
"""

from fastapi.testclient import TestClient

from openkb.api import create_app
from openkb.version import is_release_stamp, version_info

client = TestClient(create_app())
resp = client.get("/")
assert resp.status_code < 500, f"GET / -> {resp.status_code}"

# The wheel must carry the baked build stamp (#202): without it every wheel
# reports the `dev` fallback, silently losing build identity in production.
info = version_info()
assert is_release_stamp(info["build"]), f"wheel is unstamped: {info}"
print("boot smoke ok:", resp.status_code)
