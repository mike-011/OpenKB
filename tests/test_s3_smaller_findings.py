"""Warnings, limits and error texts of the S3 source (Refs #745, #746, #750)."""

from __future__ import annotations

import os

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient
from s3_test_server import S3TestServer, add_document, make_kb, remove_document

from openkb.api import create_app
from openkb.cli import cli
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.store import load_bindings, upsert_binding
from openkb.connectors.sync import sync_bindings

pytest.importorskip("boto3")


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("AWS_", "OPENKB_S3_")) or name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    monkeypatch.setattr("boto3.DEFAULT_SESSION", None)


@pytest.fixture
def server():
    made: list[S3TestServer] = []

    def start(objects=None) -> S3TestServer:
        made.append(S3TestServer(objects))
        return made[-1]

    yield start
    for item in made:
        item.close()


def _bind(kb, endpoint, *, bucket="docs"):
    upsert_binding(kb, parse_s3_binding(name="n", region="", bucket=bucket, endpoint_url=endpoint))


def _sync(kb, name=None):
    return sync_bindings(kb, name=name, add=add_document, remove=remove_document).reports


def _cli(kb, *args):
    return CliRunner().invoke(cli, ["--kb-dir", str(kb), "source", *args])


def _cli_add(kb, endpoint):
    return _cli(kb, "add", "s3", "--name", "n", "--bucket", "docs", "--endpoint-url", endpoint)


# --- #745: plain http to a public host ----------------------------------------


@pytest.mark.parametrize(
    ("endpoint", "warned"),
    [
        ("http://s3.noname099.xyz", True),
        ("http://8.8.8.8:9000", True),
        ("https://s3.noname099.xyz", False),
        ("http://127.0.0.1:9000", False),
        ("http://2130706433:9000", False),
        ("http://[::1]:9000", False),
        ("http://192.168.0.17:9000", False),
        ("http://localhost:9000", False),
        ("http://minio:9000", False),
        ("http://nas.local:9000", False),
    ],
)
def test_plain_http_to_a_public_host_is_warned_about(tmp_path, monkeypatch, endpoint, warned):
    kb = make_kb(tmp_path)
    added = _cli_add(kb, endpoint)
    assert added.exit_code == 0, added.output
    assert ("Warning" in added.output and "not encrypted" in added.output) is warned
    assert len(load_bindings(kb)) == 1

    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda _: kb)
    answer = TestClient(create_app(), base_url="http://localhost").post(
        "/api/v1/connectors",
        headers={"Authorization": "Bearer secret"},
        json={"kb": "test-kb", "name": "n", "bucket": "docs", "endpoint_url": endpoint},
    )
    assert answer.status_code == 200
    assert ("not encrypted" in answer.json()["message"]) is warned
