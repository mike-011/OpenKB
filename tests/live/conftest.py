"""Keep the endpoint of the live tests out of a public log (#750).

GitHub masks a secret as it is stored. The code drops a trailing slash from the
endpoint, and a failing test could print that form, so it is masked as well.
"""

from __future__ import annotations

import os

from openkb.connectors.model import parse_s3_endpoint


def pytest_configure() -> None:
    endpoint = os.environ.get("OPENKB_S3_ENDPOINT_URL", "")
    if endpoint and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{parse_s3_endpoint(endpoint)}", flush=True)
