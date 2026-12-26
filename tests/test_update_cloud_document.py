"""What an add leaves in the PageIndex Cloud account (#685).

The cloud client and the model are stand-ins; the conversion, the indexer and
the add pipeline are real.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from pageindex import PageIndexAPIError, PageIndexCloudClient

from openkb.cli import add_single_file, import_from_pageindex_cloud

SHORT, LONG = 4, 26


class CloudAccount:
    """Stands in for ``PageIndexCloudClient``; keeps what the account holds."""

    def __init__(self) -> None:
        self.documents: list[str] = []
        self.uploads: list[str] = []
        self.deletes: list[str] = []
        self.delete_error: Exception | None = None
        self.wait_error: Exception | None = None
        self.no_pages = False

    def __call__(self, api_key: str | None = None) -> CloudAccount:
        if not api_key:
            raise PageIndexAPIError("PageIndexCloudClient needs a PageIndex API key")
        return self

    def submit_document(self, file_path, mode=None, wait=False):
        doc_id = f"pi-cloud{len(self.uploads) + 1}"
        self.uploads.append(doc_id)
        self.documents.append(doc_id)
        result = {"doc_id": doc_id, "name": Path(file_path).name, "status": "queued"}
        return {**result, **self.wait_document(doc_id)} if wait else result

    def wait_document(self, doc_id):
        if self.wait_error:
            raise self.wait_error
        return self.get_document(doc_id)

    def get_document(self, doc_id):
        if doc_id not in self.documents:
            raise PageIndexAPIError("Failed to get document: not found", status_code=404)
        return {"id": doc_id, "name": "report.pdf", "description": "", "status": "completed"}

    def get_tree(self, doc_id, node_summary=False):
        node = {"title": "Chapter", "start_index": 1, "end_index": LONG, "summary": "All of it."}
        return {"doc_id": doc_id, "status": "completed", "result": [node]}

    def get_page_content(self, doc_id, pages):
        if self.no_pages:
            raise PageIndexAPIError(f"Document '{doc_id}' is not ready (status: failed)")
        return [{"page": 1, "text": f"Text of {doc_id}."}]

    def delete_document(self, doc_id):
        self.deletes.append(doc_id)
        if self.delete_error:
            raise self.delete_error
        if doc_id not in self.documents:
            raise PageIndexAPIError("Failed to delete document: not found", status_code=404)
        self.documents.remove(doc_id)
        return {"message": "Document deleted successfully."}


@pytest.fixture
def cloud(monkeypatch):
    account = CloudAccount()
    monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-key")
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", Path("/nonexistent"))
    monkeypatch.setattr("openkb.indexer.PageIndexCloudClient", account)
    return account


@pytest.fixture(autouse=True)
def compiles():
    with (
        patch("openkb.cli.compile_long_doc", return_value=None),  # for an import
        patch("openkb.agent.compiler.compile_long_doc", return_value=None) as long_compile,
        patch("openkb.agent.compiler.compile_short_doc", return_value=None) as short_compile,
        patch("openkb.cli._setup_llm_key"),
        patch("openkb.cli.time.sleep"),
    ):
        yield long_compile, short_compile


@pytest.fixture
def kb(tmp_path):
    kb = tmp_path / "kb"
    for folder in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / folder).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    return kb


def _add(kb: Path, pages: int, version: str) -> str:
    """Add ``report.pdf`` with a new content: an update from the second call on."""
    pdf = kb.parent / "report.pdf"
    with pymupdf.open() as doc:
        for number in range(1, pages + 1):
            doc.new_page().insert_text((72, 72), f"{version} page {number}")
        doc.save(str(pdf))
    return add_single_file(pdf, kb)


def _entries(kb: Path) -> dict[str, dict]:
    return json.loads((kb / ".openkb" / "hashes.json").read_text(encoding="utf-8"))


def _registered(kb: Path) -> list[str | None]:
    return [meta.get("doc_id") for meta in _entries(kb).values()]


def _edit_entry(kb: Path, **fields) -> None:
    """Change the only entry; ``None`` removes a field."""
    ((file_hash, meta),) = _entries(kb).items()
    meta = {k: v for k, v in {**meta, **fields}.items() if v is not None}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps({file_hash: meta}), encoding="utf-8")


def _warnings(output: str) -> list[str]:
    return [line for line in output.splitlines() if "[WARN]" in line]


def test_the_stand_in_has_the_methods_of_the_real_client():
    for name in (
        "submit_document",
        "wait_document",
        "get_document",
        "get_tree",
        "get_page_content",
        "delete_document",
    ):
        real = inspect.signature(getattr(PageIndexCloudClient, name)).parameters
        fake = inspect.signature(getattr(CloudAccount, name)).parameters
        assert set(fake) <= set(real), name


def test_update_deletes_the_previous_cloud_document(kb, cloud):
    assert _add(kb, LONG, "old") == "added"
    assert cloud.deletes == []

    assert _add(kb, LONG, "new") == "added"

    assert cloud.documents == _registered(kb) == ["pi-cloud2"]


def test_the_old_document_goes_only_after_the_new_version_is_registered(kb, cloud, monkeypatch):
    _add(kb, LONG, "old")
    seen = []
    real_delete = cloud.delete_document

    def delete(doc_id):
        journals = (kb / ".openkb" / "journal").glob("*.json")
        states = [json.loads(j.read_text(encoding="utf-8"))["status"] for j in journals]
        seen.append((doc_id, _registered(kb), states))
        return real_delete(doc_id)

    monkeypatch.setattr(cloud, "delete_document", delete)
    _add(kb, LONG, "new")

    assert seen == [("pi-cloud1", ["pi-cloud2"], ["committed"])]


def test_update_to_a_short_document_deletes_the_cloud_document(kb, cloud):
    _add(kb, LONG, "old")
    assert _add(kb, SHORT, "new") == "added"
    assert cloud.documents == []
    assert _registered(kb) == [None]


@pytest.mark.parametrize("error", [RuntimeError("boom"), KeyboardInterrupt()])
def test_failed_update_keeps_the_old_document_and_deletes_the_upload(kb, cloud, compiles, error):
    _add(kb, LONG, "old")
    compiles[0].side_effect = error

    if isinstance(error, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            _add(kb, LONG, "new")
    else:
        assert _add(kb, LONG, "new") == "failed"

    assert cloud.uploads == ["pi-cloud1", "pi-cloud2"]
    assert cloud.documents == _registered(kb) == ["pi-cloud1"]


def test_failed_rollback_keeps_the_old_document_for_the_next_run(kb, cloud, monkeypatch):
    """The registry already names the new version when the commit fails."""
    from openkb.add_coordinator import DirtyRollbackError
    from openkb.mutation import MutationSnapshot

    _add(kb, LONG, "old")

    def broken(self, *args):
        raise OSError("disk full")

    monkeypatch.setattr(MutationSnapshot, "mark_committed", broken)
    monkeypatch.setattr(MutationSnapshot, "rollback", broken)
    with pytest.raises(DirtyRollbackError):
        _add(kb, LONG, "new")

    assert "pi-cloud1" in cloud.documents
    assert cloud.deletes == []


def test_failed_commit_deletes_the_upload(kb, cloud, monkeypatch):
    from openkb.mutation import MutationSnapshot

    _add(kb, LONG, "old")

    def broken(self):
        raise OSError("disk full")

    monkeypatch.setattr(MutationSnapshot, "mark_committed", broken)
    assert _add(kb, LONG, "new") == "failed"
    assert cloud.documents == _registered(kb) == ["pi-cloud1"]


def test_failed_update_to_a_short_document_keeps_the_cloud_document(kb, cloud, compiles):
    _add(kb, LONG, "old")
    compiles[1].side_effect = RuntimeError("boom")
    assert _add(kb, SHORT, "new") == "failed"
    assert cloud.documents == _registered(kb) == ["pi-cloud1"]
    assert cloud.deletes == []


def test_upload_is_deleted_when_the_cloud_cannot_process_it(kb, cloud):
    _add(kb, LONG, "old")
    cloud.wait_error = PageIndexAPIError("Document processing failed (doc_id: pi-cloud2).")
    assert _add(kb, LONG, "new") == "failed"
    assert cloud.documents == ["pi-cloud1"]


def test_upload_is_deleted_when_no_page_text_is_found(kb, cloud):
    _add(kb, LONG, "old")
    cloud.no_pages = True
    with patch("openkb.indexer._convert_pdf_to_pages", return_value=[]):
        assert _add(kb, LONG, "new") == "failed"
    assert cloud.documents == ["pi-cloud1"]


def test_failed_delete_gives_one_warning_with_the_document_id(kb, cloud, capsys):
    _add(kb, LONG, "old")
    cloud.delete_error = PageIndexAPIError("Failed to delete document: oops", status_code=500)
    capsys.readouterr()

    assert _add(kb, LONG, "new") == "added"

    (warning,) = _warnings(capsys.readouterr().out)
    assert "pi-cloud1" in warning
    assert _registered(kb) == ["pi-cloud2"]


def test_missing_key_gives_one_warning_with_the_document_id(kb, cloud, capsys, monkeypatch):
    _add(kb, LONG, "old")
    monkeypatch.delenv("PAGEINDEX_API_KEY")
    capsys.readouterr()

    assert _add(kb, SHORT, "new") == "added"

    (warning,) = _warnings(capsys.readouterr().out)
    assert "pi-cloud1" in warning


def test_document_that_is_gone_already_gives_no_warning(kb, cloud, capsys):
    _add(kb, LONG, "old")
    cloud.documents.clear()
    capsys.readouterr()
    assert _add(kb, LONG, "new") == "added"
    assert _warnings(capsys.readouterr().out) == []


@pytest.mark.parametrize(
    ("doc_id", "deletes"),
    [
        pytest.param("pi-cmn3k8xq20001", ["pi-cmn3k8xq20001"], id="cloud"),
        pytest.param("pi-" + "0f" * 16, [], id="local"),
        pytest.param("6f1f0c9e-3a2b-4c5d-8e9f-001122334455", [], id="local-before-0.8"),
    ],
)
def test_entry_of_an_older_version_is_told_by_the_form_of_its_id(kb, cloud, doc_id, deletes):
    _add(kb, LONG, "old")
    cloud.documents = [doc_id]
    _edit_entry(kb, doc_id=doc_id, pageindex=None)

    assert _add(kb, LONG, "new") == "added"

    assert cloud.deletes == deletes


def test_document_that_was_also_imported_stays(kb, cloud):
    """An import belongs to the user: OpenKB CE never deletes it from the cloud."""
    _add(kb, LONG, "old")
    assert import_from_pageindex_cloud("pi-cloud1", kb) == "added"

    assert _add(kb, LONG, "new") == "added"

    assert cloud.documents == ["pi-cloud1", "pi-cloud2"]
    assert cloud.deletes == []


def test_partial_update_replaces_the_cloud_document_too(kb, cloud, compiles):
    from openkb.agent.compiler import CompileOutcome

    _add(kb, LONG, "old")
    compiles[0].return_value = CompileOutcome(False, ["attention"], [])
    assert _add(kb, LONG, "new") == "added_partial"
    assert cloud.documents == _registered(kb) == ["pi-cloud2"]
