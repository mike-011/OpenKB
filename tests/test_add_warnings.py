"""Warnings about added files reach the web interface, also after a sync (#964)."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient
from pageindex import PageIndexCloudClient

from openkb.agent.compiler import CompileOutcome
from openkb.api import create_app
from openkb.cli import _add_for_api
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.store import upsert_binding

PAGES = 25
MISSING = {3, 7, 8}
WEB_PAGE = b"<html><body><p>Luna</p></body></html>"


class Cloud(PageIndexCloudClient):
    """The real client; only the answers of the server are made up."""

    def submit_document(self, *args, **kwargs):
        return {"doc_id": "pi-x"}

    def wait_document(self, *args, **kwargs):
        return {}

    def get_document(self, doc_id):
        return {"id": doc_id, "name": "long.pdf", "description": "d", "pageNum": PAGES}

    def get_tree(self, doc_id, **kwargs):
        node = {"title": "All", "start_index": 1, "end_index": PAGES, "summary": "s"}
        return {"result": [node]}

    def get_ocr(self, doc_id, format="page"):
        numbers = [n for n in range(1, PAGES + 1) if n not in MISSING]
        return {"status": "completed", "result": [{"page": n, "text": f"t{n}"} for n in numbers]}


class Bucket:
    def __init__(self, files: dict[str, bytes]):
        self.files = files

    def list_objects(self):
        return [RemoteObject(f"s3:{name}", name, version="1") for name in self.files]

    def download(self, obj, dest: Path) -> None:
        dest.write_bytes(self.files[obj.name])


def _long_pdf() -> bytes:
    with pymupdf.open() as doc:
        for number in range(1, PAGES + 1):
            doc.new_page().insert_text((72, 72), f"Page {number}")
        return doc.tobytes()


@pytest.fixture(autouse=True)
def _cloud_and_no_model(monkeypatch):
    async def compiled(*args, **kwargs):
        return CompileOutcome(True, [], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compiled)
    monkeypatch.setattr("openkb.agent.compiler.compile_long_doc", compiled)
    monkeypatch.setattr("openkb.cli.compile_long_doc", compiled, raising=False)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    monkeypatch.setattr("openkb.indexer.PageIndexCloudClient", Cloud)
    monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-dummy")
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)


def test_an_add_names_the_missing_pages(kb_dir, tmp_path):
    path = tmp_path / "long.pdf"
    path.write_bytes(_long_pdf())
    result = _add_for_api(path, kb_dir)
    assert (result.status, result.warning_code) == ("added", "cloud_pages_missing")
    assert result.warning_details == {"pages": "3, 7-8"}
    assert "no text for these pages: 3, 7-8." in result.message


@pytest.fixture
def sync(kb_dir, monkeypatch):
    monkeypatch.setenv("OPENKB_S3_ACCESS_KEY_ID", "test-id")
    monkeypatch.setenv("OPENKB_S3_SECRET_ACCESS_KEY", "test-secret-value")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    upsert_binding(kb_dir, parse_s3_binding(name="docs", region="eu-west-1", bucket="docs-bucket"))
    client = TestClient(create_app(), base_url="http://localhost")

    def run(files: dict[str, bytes]) -> dict:
        monkeypatch.setattr("openkb.connectors.sync.S3Backend", lambda *args: Bucket(files))
        answer = client.post("/api/v1/connectors/sync", json={"kb": "k"})
        assert answer.status_code == 200, answer.text
        assert str(kb_dir) not in answer.text
        return answer.json()["results"][0]

    return run


def test_a_sync_returns_the_warnings(sync):
    result = sync({"a.xls": WEB_PAGE, "b.md": b"# Luna\n", "c.pdf": _long_pdf()})
    assert (result["added"], result["failed"]) == (3, 0), result
    xls, pdf = result["warnings"]
    assert (xls["name"], xls["warning_code"]) == ("a.xls", "xls_other_reader")
    assert "Check the result" in xls["message"] and "warning_details" not in xls
    assert (pdf["name"], pdf["warning_code"]) == ("c.pdf", "cloud_pages_missing")
    assert pdf["warning_details"] == {"pages": "3, 7-8"}


def test_a_sync_without_changes_repeats_no_warning(sync):
    files = {"a.xls": WEB_PAGE}
    assert len(sync(files)["warnings"]) == 1
    again = sync(files)
    assert (again["skipped"], again["warnings"]) == (1, [])


@pytest.mark.parametrize("language", ["en", "ru"])
def test_the_text_of_the_web_interface_names_the_pages(language):
    path = Path(__file__).parent.parent / "frontend" / "src" / "locales" / language / "kb.json"
    texts = json.loads(path.read_text(encoding="utf-8"))["upload"]["warning"]
    assert "{{pages}}" in texts["cloud_pages_missing"]
