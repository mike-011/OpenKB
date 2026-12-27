"""``remove`` and ``delete-kb`` clean the PageIndex Cloud account (#715).

Only documents that an add uploaded go; imported ones belong to the user. The
cloud client is a stand-in that keeps what the account holds.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from pageindex import PageIndexAPIError

from openkb.cli import cli, run_remove_for_api
from openkb.config import register_kb_alias

UPLOADED, IMPORTED = "pi-cmn3k8xq20001", "pi-cmn3k8xq20002"


class CloudAccount:
    def __init__(self, kb: Path) -> None:
        self.kb = kb
        self.documents = [UPLOADED, IMPORTED]
        self.keys: list[str] = []
        self.registered_at_delete: list[list[str]] = []
        self.error: Exception | None = None

    def __call__(self, api_key):
        if not api_key:
            raise PageIndexAPIError("PageIndexCloudClient requires a PageIndex API key")
        self.keys.append(api_key)
        return self

    def delete_document(self, doc_id):
        registry = self.kb / ".openkb" / "hashes.json"
        entries = json.loads(registry.read_text()) if registry.exists() else {}
        self.registered_at_delete.append([meta["doc_id"] for meta in entries.values()])
        if self.error:
            raise self.error
        self.documents.remove(doc_id)
        return {}


def _entry(name: str, doc_id: str, **fields) -> dict:
    return {"name": f"{name}.pdf", "doc_name": name, "doc_id": doc_id, **fields}


def _register(kb: Path, *entries: dict) -> None:
    data = {str(number) * 64: entry for number, entry in enumerate(entries)}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def kb(tmp_path, monkeypatch):
    home = tmp_path / "config"
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", home)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", home / "global.yaml")
    kb = tmp_path / "kb"
    for folder in ("raw", "wiki/sources", "wiki/summaries", "wiki/concepts", ".openkb"):
        (kb / folder).mkdir(parents=True)
    (kb / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    _register(
        kb,
        _entry("report", UPLOADED, type="long_pdf", pageindex="cloud"),
        _entry("mine", IMPORTED, type="pageindex_cloud", origin="cloud"),
    )
    register_kb_alias("papers", kb)
    return kb


@pytest.fixture
def cloud(kb, monkeypatch):
    account = CloudAccount(kb)
    monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-key")
    monkeypatch.setattr("openkb.indexer.PageIndexCloudClient", account)
    return account


def _remove(kb: Path, *args: str) -> str:
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "remove", *args])
    assert result.exit_code == 0, result.output
    return result.output


def _delete_kb(*args: str, answer: str = "") -> str:
    result = CliRunner().invoke(cli, ["delete-kb", "papers", *args], input=answer)
    assert result.exit_code == 0, result.output
    return result.output


def test_remove_deletes_the_uploaded_document_after_the_entry_is_gone(kb, cloud):
    output = _remove(kb, "report.pdf", "--yes")
    assert f"CLOUD    delete {UPLOADED} from PageIndex Cloud" in output
    assert "[WARN]" not in output
    assert cloud.documents == [IMPORTED]
    assert cloud.registered_at_delete == [[IMPORTED]]


def test_remove_in_the_web_interface_deletes_it_too(kb, cloud):
    assert run_remove_for_api(kb, "report.pdf")["status"] == "removed"
    assert cloud.documents == [IMPORTED]


def test_remove_leaves_an_imported_document(kb, cloud):
    assert "CLOUD" not in _remove(kb, "mine.pdf", "--yes")
    assert cloud.documents == [UPLOADED, IMPORTED]


@pytest.mark.parametrize("name", ["report.pdf", "mine.pdf"])
def test_remove_leaves_a_document_that_was_uploaded_and_imported(kb, cloud, name):
    _register(
        kb,
        _entry("report", UPLOADED, type="long_pdf", pageindex="cloud"),
        _entry("mine", UPLOADED, type="pageindex_cloud", origin="cloud"),
    )
    assert "CLOUD" not in _remove(kb, name, "--yes")
    assert UPLOADED in cloud.documents


def test_dry_run_and_a_no_delete_nothing(kb, cloud):
    assert "CLOUD" in _remove(kb, "report.pdf", "--dry-run")
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "remove", "report.pdf"], input="n\n")
    assert "Aborted" in result.output
    assert cloud.documents == [UPLOADED, IMPORTED]


def test_failed_delete_does_not_fail_the_remove(kb, cloud):
    cloud.error = PageIndexAPIError("Failed to delete document: oops", status_code=500)
    output = _remove(kb, "report.pdf", "--yes")
    (warning,) = [line for line in output.splitlines() if "[WARN]" in line]
    assert UPLOADED in warning
    assert "[OK] report.pdf removed" in output
    entries = json.loads((kb / ".openkb" / "hashes.json").read_text())
    assert [meta["doc_id"] for meta in entries.values()] == [IMPORTED]


def test_remove_uses_the_key_from_the_env_file_of_the_kb(kb, cloud, monkeypatch):
    monkeypatch.delenv("PAGEINDEX_API_KEY")
    (kb / ".env").write_text("PAGEINDEX_API_KEY=pi-from-file\n", encoding="utf-8")
    _remove(kb, "report.pdf", "--yes")
    assert cloud.keys == ["pi-from-file"]
    assert cloud.documents == [IMPORTED]


def test_delete_kb_lists_the_uploads_and_deletes_them_when_the_kb_is_gone(kb, cloud, monkeypatch):
    monkeypatch.delenv("PAGEINDEX_API_KEY")
    (kb / ".env").write_text("PAGEINDEX_API_KEY=pi-from-file\n", encoding="utf-8")

    output = _delete_kb(answer="papers\n")

    assert output.index(UPLOADED) < output.index("Type the KB name to confirm")
    assert IMPORTED not in output
    assert not kb.exists()
    assert cloud.documents == [IMPORTED]
    assert cloud.registered_at_delete == [[]]  # no registry any more


def test_delete_kb_with_another_answer_deletes_nothing(kb, cloud):
    assert "aborted" in _delete_kb(answer="no\n")
    assert kb.exists()
    assert cloud.documents == [UPLOADED, IMPORTED]


def test_failed_delete_kb_keeps_the_cloud_documents(kb, cloud, monkeypatch):
    def broken(path):
        raise OSError("busy")

    monkeypatch.setattr("openkb.kb_admin.shutil.rmtree", broken)
    result = CliRunner().invoke(cli, ["delete-kb", "papers", "--yes"])
    assert isinstance(result.exception, OSError)
    assert cloud.documents == [UPLOADED, IMPORTED]


def test_delete_kb_works_with_a_broken_registry(kb, cloud):
    (kb / ".openkb" / "hashes.json").write_text("{broken", encoding="utf-8")
    assert "[WARN] Could not read" in _delete_kb("--yes")
    assert not kb.exists()
