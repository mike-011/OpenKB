"""A cloud delete that fails during a watch or a source sync reaches the API (#867)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pageindex import PageIndexAPIError

from openkb import watch_service
from openkb.api import create_app
from openkb.cli import AddFileResult
from openkb.config import register_kb_alias
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.store import upsert_binding
from openkb.indexer import failed_cloud_deletes, release_cloud_documents

OLD, NEW = "pi-cmn3k8xq20001", "pi-cmn3k8xq20002"
REMOTE = "s3://bucket/report.pdf"


class _Refusing:
    def __init__(self, api_key):
        pass

    def delete_document(self, doc_id):
        raise PageIndexAPIError("Failed to delete document: oops", status_code=500)


@pytest.fixture
def kb(tmp_path, monkeypatch):
    home = tmp_path / "config"
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", home)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", home / "global.yaml")
    monkeypatch.setattr("openkb.indexer.PageIndexCloudClient", _Refusing)
    monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-test")
    kb = tmp_path / "kb"
    for folder in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / folder).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    register_kb_alias("papers", kb)
    return kb


def _watched(kb: Path, monkeypatch, add) -> watch_service.WatcherState:
    """Run the watcher's handling of one new file with ``add`` as the add."""
    monkeypatch.setattr("openkb.watch_service._add_for_api", add)
    state = watch_service.WatcherState(
        kb="papers", kb_dir=kb, raw_dir=kb / "raw", debounce=1.0, started_at=0.0
    )
    watch_service._process_file(state, str(kb / "raw" / "report.pdf"))
    return state


def _result(cloud_failed: list[str]) -> AddFileResult:
    return AddFileResult(
        original_name="report.pdf",
        saved_path=None,
        status="added",
        message="Added: report.pdf",
        cloud_failed=cloud_failed,
    )


def test_the_watcher_event_names_the_documents(kb, monkeypatch):
    def add(path, kb_dir, **kwargs):
        with failed_cloud_deletes() as failed:
            release_cloud_documents(kb_dir, {OLD})
        return _result(failed)

    state = _watched(kb, monkeypatch, add)

    assert state.events[-1]["event"] == "file_done"
    assert state.events[-1]["data"]["cloud_failed"] == [OLD]


def test_an_add_that_raises_still_names_the_documents(kb, monkeypatch):
    def add(path, kb_dir, **kwargs):
        with failed_cloud_deletes():
            release_cloud_documents(kb_dir, {NEW})
            raise RuntimeError("boom")

    state = _watched(kb, monkeypatch, add)

    assert state.events[-1]["event"] == "error"
    assert state.events[-1]["data"]["cloud_failed"] == [NEW]


def test_an_event_without_a_failed_delete_has_no_field(kb, monkeypatch):
    state = _watched(kb, monkeypatch, lambda *a, **k: _result([]))

    assert "cloud_failed" not in state.events[-1]["data"]


class _Bucket:
    objects: list[RemoteObject] = []

    def __init__(self, *args) -> None:
        pass

    def list_objects(self) -> list[RemoteObject]:
        return list(self.objects)

    def download(self, obj: RemoteObject, dest: Path) -> None:
        dest.write_bytes(b"%PDF")


@pytest.fixture
def sync(kb, monkeypatch):
    """A client of the REST API with one S3 source over a stand-in bucket."""
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setenv("OPENKB_S3_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("OPENKB_S3_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setattr("openkb.connectors.sync.S3Backend", _Bucket)
    monkeypatch.setattr(_Bucket, "objects", [RemoteObject(REMOTE, "report.pdf", "v1")])
    upsert_binding(
        kb, parse_s3_binding(name="docs", region="eu-central-1", bucket="bucket", prefix="")
    )
    client = TestClient(
        create_app(), base_url="http://localhost", headers={"Authorization": "Bearer secret"}
    )

    def run() -> dict:
        response = client.post("/api/v1/connectors/sync", json={"kb": "papers"})
        assert response.status_code == 200, response.text
        return response.json()["results"][0]

    return run


def _register_upload(kb: Path) -> None:
    entry = {
        "name": "report.pdf",
        "doc_name": "report",
        "doc_id": OLD,
        "type": "long_pdf",
        "pageindex": "cloud",
        "path": REMOTE,
    }
    (kb / ".openkb" / "hashes.json").write_text(json.dumps({"a" * 64: entry}), encoding="utf-8")


def test_the_sync_result_names_the_document_of_a_remote_delete(kb, sync, monkeypatch):
    def add(path, kb_dir, **kwargs):
        _register_upload(kb_dir)
        return "added"

    monkeypatch.setattr("openkb.cli.add_single_file", add)
    first = sync()
    assert first["added"] == 1
    assert "cloud_failed" not in first

    _Bucket.objects = []  # deleted in the bucket
    second = sync()

    assert second["removed"] == 1
    assert second["cloud_failed"] == [OLD]


def test_the_sync_result_names_the_documents_of_an_add(kb, sync, monkeypatch):
    def add(path, kb_dir, **kwargs):
        release_cloud_documents(kb_dir, {NEW})
        return "failed"

    monkeypatch.setattr("openkb.cli.add_single_file", add)

    result = sync()

    assert result["failed"] == 1
    assert result["cloud_failed"] == [NEW]
