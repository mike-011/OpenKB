"""Uploading a file again: after a failure, and as a new version (#577)."""

from __future__ import annotations

import json
import shutil

import pytest
from fastapi.testclient import TestClient

from openkb.agent.compiler import CompileOutcome
from openkb.api import create_app
from openkb.cli import add_single_file


@pytest.fixture
def model(monkeypatch):
    """Stands in for the model; set ``model["up"]`` to False to break it."""
    state = {"up": True}

    async def compile_short_doc(*args, **kwargs):
        if not state["up"]:
            raise RuntimeError("the model cannot be reached")
        return CompileOutcome(True, [], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    return state


@pytest.fixture
def upload(monkeypatch, kb_dir, model):
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    client = TestClient(create_app(), base_url="http://localhost")

    def send(*files, **fields):
        return client.post(
            "/api/v1/add",
            data={"kb": "test-kb", "stream": "false", **fields},
            files=[("files", (name, text.encode(), "text/markdown")) for name, text in files],
        )

    return send


def _statuses(response):
    assert response.status_code == 200, response.text
    return [item["status"] for item in response.json()["files"]]


def _raw(kb_dir):
    return {p.name: p.read_text() for p in (kb_dir / "raw").iterdir()}


def _entries(kb_dir):
    return list(json.loads((kb_dir / ".openkb" / "hashes.json").read_text()).values())


def _names(kb_dir):
    return sorted(entry["name"] for entry in _entries(kb_dir))


def _source(kb_dir, doc_name):
    return (kb_dir / "wiki" / "sources" / f"{doc_name}.md").read_text()


def _staging_is_empty(kb_dir):
    staging = kb_dir / ".openkb" / "staging"
    return not staging.exists() or not list(staging.iterdir())


# --- the same file again after a failure ---------------------------------


def test_a_repeated_upload_after_a_failure_keeps_its_name(upload, model, kb_dir):
    model["up"] = False
    assert _statuses(upload(("paper.md", "# One"))) == ["failed"]
    assert _statuses(upload(("paper.md", "# One"))) == ["failed"]
    model["up"] = True
    response = upload(("paper.md", "# One"))

    assert _statuses(response) == ["added"]
    assert response.json()["files"][0]["saved_path"] == str(kb_dir / "raw" / "paper.md")
    assert _raw(kb_dir) == {"paper.md": "# One"}
    assert _names(kb_dir) == ["paper.md"]


def test_a_repeated_second_version_keeps_its_name(upload, model, kb_dir):
    upload(("paper.md", "# One"))
    model["up"] = False
    assert _statuses(upload(("paper.md", "# Two"))) == ["failed"]
    model["up"] = True

    assert _statuses(upload(("paper.md", "# Two"))) == ["added"]
    assert _raw(kb_dir) == {"paper.md": "# One", "paper-1.md": "# Two"}


def test_a_waiting_file_with_other_content_is_not_overwritten(upload, kb_dir):
    (kb_dir / "raw" / "paper.md").write_text("# Not added yet")

    assert _statuses(upload(("paper.md", "# One"), on_conflict="replace")) == ["added"]
    assert _raw(kb_dir) == {"paper.md": "# Not added yet", "paper-1.md": "# One"}


def test_a_refused_request_keeps_a_file_another_upload_has_added(kb_dir, model):
    from openkb.api_uploads import discard_upload, settle_upload

    first = kb_dir / "raw" / "paper.md"  # its request still receives other files
    second = kb_dir / "raw" / "paper-1.md"
    first.write_text("# One")
    second.write_text("# One")
    assert settle_upload(second, "paper.md", kb_dir) == first
    assert add_single_file(first, kb_dir) == "added"

    discard_upload(first, kb_dir)

    assert _raw(kb_dir) == {"paper.md": "# One"}


# --- a changed file: replace or keep both --------------------------------


def test_replace_updates_the_document(upload, kb_dir):
    upload(("paper.md", "# One"))
    response = upload(("paper.md", "# Two"), on_conflict="replace")

    assert _statuses(response) == ["added"]
    assert response.json()["files"][0]["saved_path"] == str(kb_dir / "raw" / "paper.md")
    assert _raw(kb_dir) == {"paper.md": "# Two"}
    assert _names(kb_dir) == ["paper.md"]
    assert _source(kb_dir, "paper") == "# Two"
    assert _staging_is_empty(kb_dir)


def test_both_are_kept_without_a_choice(upload, kb_dir):
    upload(("paper.md", "# One"))

    assert _statuses(upload(("paper.md", "# Two"))) == ["added"]
    assert _statuses(upload(("paper.md", "# Three"), on_conflict="keep_both")) == ["added"]
    assert _names(kb_dir) == ["paper-1.md", "paper-2.md", "paper.md"]
    assert _source(kb_dir, "paper") == "# One"


def test_a_failed_replacement_keeps_the_old_version(upload, model, kb_dir):
    upload(("paper.md", "# One"))
    before = _entries(kb_dir)
    model["up"] = False

    assert _statuses(upload(("paper.md", "# Two"), on_conflict="replace")) == ["failed"]
    assert _raw(kb_dir) == {"paper.md": "# One"}
    assert _entries(kb_dir) == before
    assert _source(kb_dir, "paper") == "# One"
    assert _staging_is_empty(kb_dir)


def test_replace_with_the_same_content_changes_nothing(upload, kb_dir):
    upload(("paper.md", "# One"))

    assert _statuses(upload(("paper.md", "# One"), on_conflict="replace")) == ["skipped"]
    assert _raw(kb_dir) == {"paper.md": "# One"}
    assert _staging_is_empty(kb_dir)


def test_replace_adds_a_file_that_is_not_known(upload, kb_dir):
    assert _statuses(upload(("paper.md", "# One"), on_conflict="replace")) == ["added"]
    assert _raw(kb_dir) == {"paper.md": "# One"}


def test_two_files_of_one_request_do_not_replace_each_other(upload, kb_dir):
    upload(("paper.md", "# One"))
    response = upload(("paper.md", "# Two"), ("paper.md", "# Three"), on_conflict="replace")

    assert _statuses(response) == ["added", "added"]
    assert _raw(kb_dir) == {"paper.md": "# Two", "paper-1.md": "# Three"}


def test_replace_updates_every_copy_of_a_name_with_spaces(upload, kb_dir):
    upload(("My paper.md", "# One"))
    assert set(_raw(kb_dir)) == {"My paper.md", "My-paper.md"}

    assert _statuses(upload(("My paper.md", "# Two"), on_conflict="replace")) == ["added"]
    assert _raw(kb_dir) == {"My paper.md": "# Two", "My-paper.md": "# Two"}
    assert _names(kb_dir) == ["My paper.md"]


def test_replace_updates_a_document_added_on_the_command_line(upload, kb_dir, tmp_path_factory):
    original = tmp_path_factory.mktemp("elsewhere") / "paper.md"
    original.write_text("# One")
    assert add_single_file(original, kb_dir) == "added"

    assert _statuses(upload(("paper.md", "# Two"), on_conflict="replace")) == ["added"]
    assert original.read_text() == "# One"
    assert _raw(kb_dir) == {"paper.md": "# Two"}
    assert [entry["path"] for entry in _entries(kb_dir)] == [original.resolve().as_posix()]


def test_replace_updates_an_entry_without_a_path(upload, kb_dir):
    registry = kb_dir / ".openkb" / "hashes.json"
    registry.write_text(json.dumps({"old": {"name": "paper.md", "type": "md"}}))

    assert _statuses(upload(("paper.md", "# Two"), on_conflict="replace")) == ["added"]
    assert [(e["name"], e["doc_name"]) for e in _entries(kb_dir)] == [("paper.md", "paper")]


def test_a_document_of_a_connected_source_is_not_replaced(upload, kb_dir, tmp_path):
    copy = tmp_path / "paper.md"
    copy.write_text("# One")
    assert add_single_file(copy, kb_dir, identity="s3://bucket/paper.md") == "added"
    response = upload(("paper.md", "# Two"), on_conflict="replace")

    assert _statuses(response) == ["failed"]
    assert "connected source" in response.json()["files"][0]["message"]
    assert _raw(kb_dir) == {"paper.md": "# One"}
    assert _staging_is_empty(kb_dir)


def test_replace_does_not_guess_between_documents_of_one_name(upload, kb_dir, tmp_path):
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "paper.md").write_text(f"# {folder}")
        assert add_single_file(tmp_path / folder / "paper.md", kb_dir) == "added"
        shutil.rmtree(tmp_path / folder)
    before = _entries(kb_dir)
    response = upload(("paper.md", "# Two"), on_conflict="replace")

    assert _statuses(response) == ["failed"]
    assert "2 documents have this name" in response.json()["files"][0]["message"]
    assert _entries(kb_dir) == before


def test_a_refused_replacement_leaves_nothing(upload, kb_dir, monkeypatch):
    upload(("paper.md", "# One"))
    monkeypatch.setattr("openkb.api_helpers.MAX_UPLOAD_FILE_BYTES", 3)

    assert upload(("paper.md", "# Two"), on_conflict="replace").status_code == 413
    assert _raw(kb_dir) == {"paper.md": "# One"}
    assert _staging_is_empty(kb_dir)


def test_an_unknown_choice_is_refused(upload, kb_dir):
    assert upload(("paper.md", "# One"), on_conflict="delete").status_code == 422
    assert _raw(kb_dir) == {}
