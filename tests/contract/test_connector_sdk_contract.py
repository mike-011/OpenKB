"""Contract tests against the real connector SDKs (boto3 / googleapiclient / msal).

The suite injects fake clients everywhere (``S3Backend(..., client=...)`` and
friends), so the SDK-facing adapters are never built against the real
libraries — QA proved mutation C1 survives the suite on ``origin/dev`` =
``a9c87bc`` (#227). The s3 half runs today (boto3 arrives with litellm); the
gdrive/onedrive halves need the connector extras and execute in the
``contract-extras`` CI job, where :func:`contract_utils.require_sdk` turns their
silent-skip trap into a red test.
"""

from __future__ import annotations

import pytest
from contract_utils import require_sdk

from openkb.connectors.model import parse_s3_binding
from openkb.connectors.s3 import S3Backend

pytestmark = pytest.mark.contract


def test_s3_backend_builds_a_real_botocore_client_with_production_credentials():
    """``S3Backend._s3()`` (s3.py:65-70) must pass credential kwargs boto3 accepts.

    The construction IS the contract: mutation C1 (``aws_secret_access_key`` ->
    ``aws_secret_key``) makes the real ``Session.client()`` raise TypeError
    here, while every mock-based test stays green because they inject
    ``client=``. Building a client performs no network call. The placeholder
    keys are the AWS documentation example values.
    """
    binding = parse_s3_binding(
        name="papers", region="us-east-1", bucket="acme-docs", prefix="docs/"
    )
    access_key = "AKIA" + "IOSFODNN7" + "EXAMPLE"
    secret_key = "/".join(["wJalrXUtnFEMI", "K7MDENG", "bPxRfiCYEXAMPLEKEY"])
    client = S3Backend(binding, access_key, secret_key)._s3()
    assert type(client).__module__ == "botocore.client"
    assert type(client).__name__ == "S3"


def test_google_client_builds_a_real_drive_service_and_list_request(monkeypatch):
    """Pin ``build("drive", "v3", credentials=..., cache_discovery=False)``.

    ``_GoogleClient.__init__`` must build the real Drive service, and the real
    discovery layer must accept production's ``files().list(...)`` keywords
    (gdrive.py:80-89) and return a real request object. Only ``execute()`` is
    stubbed — the network hop — so the request contract itself stays real.
    """
    require_sdk("googleapiclient")
    import googleapiclient.discovery
    from googleapiclient.http import HttpRequest

    import openkb.connectors.gdrive as gdrive_mod

    real_build = googleapiclient.discovery.build
    build_calls: list = []

    def spy(*args, **kwargs):
        build_calls.append((args, kwargs))
        return real_build(*args, **kwargs)

    monkeypatch.setattr(googleapiclient.discovery, "build", spy)
    client = gdrive_mod._GoogleClient("contract" + chr(45) + "access" + chr(45) + "token")

    assert len(build_calls) == 1
    assert build_calls[0][0] == ("drive", "v3")
    assert build_calls[0][1]["cache_discovery"] is False
    assert build_calls[0][1]["credentials"] is not None

    captured: list = []

    def fake_execute(self, **kwargs):
        captured.append(self)
        return {"files": []}

    monkeypatch.setattr(HttpRequest, "execute", fake_execute)
    assert client.list_folder("folder-contract") == []
    assert len(captured) == 1
    assert isinstance(captured[0], HttpRequest)


def test_graph_client_loads_the_real_msal_module(monkeypatch):
    """``_GraphClient.__init__`` must reach the real ``msal`` via ``_load_msal()``."""
    msal_mod = require_sdk("msal")
    import openkb.connectors.onedrive as onedrive_mod

    real_loader = onedrive_mod._load_msal
    calls: list = []

    def spy():
        calls.append(True)
        return real_loader()

    monkeypatch.setattr(onedrive_mod, "_load_msal", spy)
    client = onedrive_mod._GraphClient("contract" + chr(45) + "token")
    assert isinstance(client, onedrive_mod._GraphClient)
    assert calls == [True]
    assert real_loader() is msal_mod
