"""The web interface and PageIndex Cloud documents (#720).

The delete dialog names the uploaded documents, deleting a knowledge base
deletes them, and a delete the cloud refuses reaches the web user. The cloud
client is a stand-in that keeps what the account holds.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pageindex import PageIndexAPIError

from openkb.api import create_app
from openkb.config import register_kb_alias
from openkb.indexer import release_cloud_documents

UPLOADED, IMPORTED, SECOND = "pi-cmn3k8xq20001", "pi-cmn3k8xq20002", "pi-cmn3k8xq20003"
LATE = "pi-cmn3k8xq20004"


class CloudAccount:
    def __init__(self, kb: Path) -> None:
        self.kb = kb
        self.documents = [UPLOADED, IMPORTED, SECOND, LATE]
        self.keys: list[str] = []
        self.kb_existed_at_delete: list[bool] = []
        self.error: Exception | None = None

    def __call__(self, api_key):
        if not api_key:
            raise PageIndexAPIError("PageIndexCloudClient requires a PageIndex API key")
        self.keys.append(api_key)
        return self

    def delete_document(self, doc_id):
        self.kb_existed_at_delete.append(self.kb.exists())
        if self.error:
            raise self.error
        self.documents.remove(doc_id)
        return {}


def _entry(name: str, doc_id: str, **fields) -> dict:
    return {"name": f"{name}.pdf", "doc_name": name, "doc_id": doc_id, **fields}


def _register(kb: Path, *entries: dict) -> None:
    data = {str(number) * 64: entry for number, entry in enumerate(entries)}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(data), encoding="utf-8")


ENTRIES = (
    _entry("report", UPLOADED, type="long_pdf", pageindex="cloud"),
    _entry("mine", IMPORTED, type="pageindex_cloud", origin="cloud"),
    _entry("annex", SECOND, type="long_pdf", pageindex="cloud"),
)


@pytest.fixture
def kb(tmp_path, monkeypatch):
    home = tmp_path / "config"
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", home)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", home / "global.yaml")
    kb = tmp_path / "kb"
    for folder in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / folder).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    # The key lives only in the .env of the knowledge base, which is deleted with it.
    monkeypatch.delenv("PAGEINDEX_API_KEY", raising=False)
    (kb / ".env").write_text("PAGEINDEX_API_KEY=pi-from-file\n", encoding="utf-8")
    _register(kb, *ENTRIES)
    register_kb_alias("papers", kb)
    return kb


@pytest.fixture
def cloud(kb, monkeypatch):
    account = CloudAccount(kb)
    monkeypatch.setattr("openkb.indexer.PageIndexCloudClient", account)
    return account


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    return TestClient(
        create_app(), base_url="http://localhost", headers={"Authorization": "Bearer secret"}
    )


def _refuse(cloud: CloudAccount) -> None:
    cloud.error = PageIndexAPIError("Failed to delete document: oops", status_code=500)


def _cloud_documents(client, kb: str = "papers"):
    return client.get("/api/v1/kb/cloud-documents", params={"kb": kb})


def _delete(client):
    return client.post("/api/v1/kb/delete", json={"kb": "papers", "confirm_name": "papers"})


def test_the_dialog_gets_the_uploaded_documents(kb, cloud, client):
    response = _cloud_documents(client)
    assert response.status_code == 200, response.text
    assert response.json() == {"doc_ids": [UPLOADED, SECOND], "readable": True}
    assert cloud.documents == [UPLOADED, IMPORTED, SECOND, LATE]


def test_the_list_needs_the_token(kb, client):
    response = client.get(
        "/api/v1/kb/cloud-documents", params={"kb": "papers"}, headers={"Authorization": ""}
    )
    assert response.status_code == 401


def test_the_list_says_when_it_cannot_be_read(kb, client):
    (kb / ".openkb" / "hashes.json").write_text("{broken", encoding="utf-8")
    assert _cloud_documents(client).json() == {"doc_ids": [], "readable": False}


def test_the_list_of_a_folder_that_is_no_knowledge_base_is_empty(kb, client, tmp_path):
    register_kb_alias("gone", tmp_path / "gone")
    assert _cloud_documents(client, "gone").json() == {"doc_ids": [], "readable": True}


def test_deleting_the_kb_deletes_the_uploads_when_it_is_gone(kb, cloud, client):
    response = _delete(client)

    assert response.status_code == 200, response.text
    assert response.json()["cloud_failed"] == []
    assert not kb.exists()
    assert cloud.documents == [IMPORTED, LATE]
    assert cloud.keys == ["pi-from-file", "pi-from-file"]
    assert cloud.kb_existed_at_delete == [False, False]


def test_deleting_the_kb_names_the_documents_that_stay(kb, cloud, client):
    _refuse(cloud)
    response = _delete(client)
    assert response.status_code == 200, response.text
    assert response.json()["cloud_failed"] == [UPLOADED, SECOND]
    assert not kb.exists()


def test_a_failed_kb_delete_keeps_the_cloud_documents(kb, cloud, client, monkeypatch):
    def broken(path):
        raise OSError("busy")

    monkeypatch.setattr("openkb.kb_admin.shutil.rmtree", broken)
    assert _delete(client).status_code == 500
    assert cloud.documents == [UPLOADED, IMPORTED, SECOND, LATE]


def test_an_add_that_ends_while_the_delete_waits_is_deleted_too(kb, cloud, client, monkeypatch):
    @contextlib.contextmanager
    def lock_after_an_add(openkb_dir):
        _register(kb, *ENTRIES, _entry("late", LATE, type="long_pdf", pageindex="cloud"))
        yield

    monkeypatch.setattr("openkb.kb_admin.kb_ingest_lock", lock_after_an_add)
    assert _delete(client).status_code == 200
    assert cloud.documents == [IMPORTED]


def test_removing_a_document_names_it_when_the_cloud_refuses(kb, cloud, client):
    _refuse(cloud)
    response = client.post("/api/v1/remove", json={"kb": "papers", "identifier": "report.pdf"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "removed"
    assert response.json()["cloud_failed"] == [UPLOADED]


def test_a_removed_document_has_nothing_to_report(kb, cloud, client):
    response = client.post("/api/v1/remove", json={"kb": "papers", "identifier": "report.pdf"})
    assert response.json()["cloud_failed"] == []
    assert UPLOADED not in cloud.documents


def test_an_add_that_ends_with_an_error_names_the_documents_too(kb, cloud, client, monkeypatch):
    def update(file_path, kb_dir, **kwargs):
        release_cloud_documents(kb_dir, {LATE})
        raise RuntimeError(f"broken in {kb_dir}")

    monkeypatch.setattr("openkb.cli.add_single_file", update)
    _refuse(cloud)
    response = client.post(
        "/api/v1/add",
        data={"kb": "papers", "stream": "false"},
        files={"files": ("notes.txt", b"text", "text/plain")},
    )
    assert response.status_code == 200, response.text
    (item,) = response.json()["files"]
    assert (item["status"], item["cloud_failed"]) == ("failed", [LATE])
    assert str(kb) not in response.text


@pytest.mark.parametrize("refused", [True, False])
def test_an_add_names_the_documents_the_cloud_keeps(kb, cloud, client, monkeypatch, refused):
    """An update deletes the old cloud document inside ``add_single_file``."""

    def update(file_path, kb_dir, **kwargs):
        release_cloud_documents(kb_dir, {LATE})
        return "added"

    monkeypatch.setattr("openkb.cli.add_single_file", update)
    if refused:
        _refuse(cloud)
    response = client.post(
        "/api/v1/add",
        data={"kb": "papers", "stream": "false"},
        files={"files": ("notes.txt", b"text", "text/plain")},
    )
    assert response.status_code == 200, response.text
    (item,) = response.json()["files"]
    assert item.get("cloud_failed") == ([LATE] if refused else None)
