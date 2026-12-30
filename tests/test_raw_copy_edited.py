"""An update never replaces a copy in raw/ that the user edited (#871).

Only the compile step (the model calls) is a stand-in.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

import openkb.add_coordinator
import openkb.cli
from openkb.agent.compiler import CompileOutcome
from openkb.api import create_app
from openkb.cli import add_single_file, cli
from openkb.connectors.backend import RemoteObject
from openkb.connectors.model import S3Binding
from openkb.connectors.sync import _remove_file, _sync_one
from openkb.state import HashRegistry


@pytest.fixture(autouse=True)
def compiled(monkeypatch) -> list[str]:
    names: list[str] = []

    async def compile_short_doc(doc_name, *args, **kwargs):
        names.append(doc_name)
        return CompileOutcome(True, [], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    return names


def _registry(kb_dir: Path) -> dict:
    return json.loads((kb_dir / ".openkb" / "hashes.json").read_text(encoding="utf-8"))


def _state(kb_dir: Path) -> tuple:
    """All that an update could change: the registry, raw/ and the text of the pages."""
    files = [p for part in ("raw", "wiki/sources") for p in (kb_dir / part).rglob("*")]
    return _registry(kb_dir), {p: p.read_bytes() for p in files if p.is_file()}


@pytest.fixture(params=[("notes.md", "notes.md"), ("мої нотатки.md", "мої-нотатки.md")])
def edited(request, kb_dir, tmp_path_factory, compiled):
    """A document that was added and changed since; its copy in raw/ was edited too."""
    name, copy_name = request.param
    source = tmp_path_factory.mktemp("docs") / name
    source.write_text("first", encoding="utf-8")
    assert add_single_file(source, kb_dir) == "added"
    source.write_text("second", encoding="utf-8")
    copy = kb_dir / "raw" / copy_name
    copy.write_text("EDIT OF THE USER", encoding="utf-8")
    compiled.clear()
    return source, copy


def _add(kb_dir: Path, *args: str):
    return CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "add", *args])


def test_the_edit_stops_the_update(kb_dir, edited, compiled):
    source, copy = edited
    before = _state(kb_dir)

    result = _add(kb_dir, str(source))

    assert result.exit_code == 1
    assert f"raw/{copy.name} was edited" in result.output
    assert "--overwrite-raw" in result.output
    assert _state(kb_dir) == before and compiled == []


def test_the_switch_replaces_the_edited_copy(kb_dir, edited):
    source, copy = edited

    result = _add(kb_dir, "--overwrite-raw", str(source))

    assert result.exit_code == 0, result.output
    assert copy.read_text(encoding="utf-8") == "second"
    assert list(_registry(kb_dir)) == [HashRegistry.hash_file(source)]


def test_the_switch_ends_with_the_command(kb_dir, edited):
    source, copy = edited
    assert _add(kb_dir, "--overwrite-raw", str(source)).exit_code == 0
    source.write_text("third", encoding="utf-8")
    copy.write_text("ANOTHER EDIT", encoding="utf-8")

    assert add_single_file(source, kb_dir) == "failed"
    assert copy.read_text(encoding="utf-8") == "ANOTHER EDIT"


def test_remove_keeps_the_edited_copy_and_says_so(kb_dir, edited):
    """The document goes, the text of the user stays (#877)."""
    _, copy = edited

    result = CliRunner().invoke(
        cli, ["--kb-dir", str(kb_dir), "remove", next(iter(_registry(kb_dir))), "--yes"]
    )

    assert result.exit_code == 0, result.output
    assert f"KEEP     raw/{copy.name}  (edited by hand" in result.output
    assert _registry(kb_dir) == {}
    assert copy.read_text(encoding="utf-8") == "EDIT OF THE USER"


def test_a_sync_that_deletes_the_document_keeps_the_edited_copy(kb_dir, edited):
    """Its object was deleted in the bucket (#1097)."""
    _, copy = edited
    entry = next(iter(_registry(kb_dir).values()))

    assert _remove_file(kb_dir, entry["path"]) == "removed"

    assert _registry(kb_dir) == {}
    assert copy.read_text(encoding="utf-8") == "EDIT OF THE USER"


def test_other_files_of_a_folder_are_added(kb_dir, edited):
    source, copy = edited
    (source.parent / "other.md").write_text("other", encoding="utf-8")

    result = _add(kb_dir, str(source.parent))

    assert result.exit_code == 1
    assert (kb_dir / "raw" / "other.md").read_text(encoding="utf-8") == "other"
    assert copy.read_text(encoding="utf-8") == "EDIT OF THE USER"


@pytest.mark.parametrize("text", [None, "first", "second"], ids=["gone", "as added", "same edit"])
def test_a_copy_without_an_edit_of_its_own_is_replaced(kb_dir, edited, text):
    source, copy = edited
    if text is None:
        copy.unlink()
    else:
        copy.write_text(text, encoding="utf-8")

    assert add_single_file(source, kb_dir) == "added"
    assert copy.read_text(encoding="utf-8") == "second"


def test_an_entry_of_an_older_release_is_checked_too(kb_dir, tmp_path_factory):
    source = tmp_path_factory.mktemp("docs") / "notes.md"
    source.write_text("second", encoding="utf-8")
    copy = kb_dir / "raw" / "notes.md"
    copy.write_text("first", encoding="utf-8")
    old = {HashRegistry.hash_file(copy): {"name": "notes.md", "type": "md"}}
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps(old), encoding="utf-8")
    copy.write_text("EDIT OF THE USER", encoding="utf-8")

    assert add_single_file(source, kb_dir) == "failed"
    assert copy.read_text(encoding="utf-8") == "EDIT OF THE USER"


def test_an_older_release_left_an_entry_for_each_version(kb_dir, tmp_path_factory):
    source = tmp_path_factory.mktemp("docs") / "notes.md"
    copy = kb_dir / "raw" / "notes.md"
    entries = {}
    for text in ("first", "second"):
        copy.write_text(text, encoding="utf-8")
        entries[HashRegistry.hash_file(copy)] = {"name": "notes.md", "type": "md"}
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")

    for text in ("third", "fourth"):
        source.write_text(text, encoding="utf-8")
        assert add_single_file(source, kb_dir) == "added"
        assert copy.read_text(encoding="utf-8") == text

    source.write_text("fifth", encoding="utf-8")
    copy.write_text("EDIT OF THE USER", encoding="utf-8")
    assert add_single_file(source, kb_dir) == "failed"
    assert copy.read_text(encoding="utf-8") == "EDIT OF THE USER"


@pytest.mark.parametrize(
    ("module", "step"),
    [(openkb.cli, "convert_document"), (openkb.add_coordinator, "snapshot_paths")],
    ids=["conversion", "right before the write"],
)
def test_an_edit_during_the_update_stops_it(
    kb_dir, tmp_path_factory, monkeypatch, capsys, compiled, module, step
):
    source = tmp_path_factory.mktemp("docs") / "notes.md"
    source.write_text("first", encoding="utf-8")
    assert add_single_file(source, kb_dir) == "added"
    source.write_text("second", encoding="utf-8")
    copy = kb_dir / "raw" / "notes.md"
    registry = _registry(kb_dir)
    compiled.clear()
    real = getattr(module, step)

    def then_edit(*args, **kwargs):
        result = real(*args, **kwargs)
        copy.write_text("EDIT OF THE USER", encoding="utf-8")
        return result

    monkeypatch.setattr(module, step, then_edit)

    assert add_single_file(source, kb_dir) == "failed"
    assert copy.read_text(encoding="utf-8") == "EDIT OF THE USER"
    assert (kb_dir / "wiki" / "sources" / "notes.md").read_text(encoding="utf-8") == "first"
    assert _registry(kb_dir) == registry and compiled == []
    assert "raw/notes.md was edited" in capsys.readouterr().out


# --- REST ------------------------------------------------------------------


@pytest.fixture
def upload(monkeypatch, kb_dir):
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    client = TestClient(create_app(), base_url="http://localhost")

    def send(name, text, **fields):
        response = client.post(
            "/api/v1/add",
            data={"kb": "test-kb", "stream": "false", "on_conflict": "replace", **fields},
            files=[("files", (name, text.encode(), "text/markdown"))],
        )
        assert response.status_code == 200, response.text
        return response.json()["files"][0]

    return send


@pytest.mark.parametrize("edited_name", ["notes.md", "my notes.md", "my-notes.md"])
def test_an_uploaded_version_does_not_replace_an_edit(kb_dir, upload, edited_name):
    """``my notes.md`` is kept twice in raw/: as uploaded, and as ``my-notes.md``."""
    name = "notes.md" if edited_name == "notes.md" else "my notes.md"
    assert upload(name, "first")["status"] == "added"
    (kb_dir / "raw" / edited_name).write_text("EDIT OF THE USER", encoding="utf-8")
    before = _state(kb_dir)

    item = upload(name, "second")

    assert (item["status"], item["reason_code"]) == ("failed", "raw_edited")
    assert f"raw/{edited_name}" in item["message"] and str(kb_dir) not in item["message"]
    assert _state(kb_dir) == before

    assert upload(name, "second", overwrite_raw="true")["status"] == "added"
    assert {p.read_text() for p in (kb_dir / "raw").iterdir()} == {"second"}


# --- cloud sources ----------------------------------------------------------


def test_a_cloud_source_does_not_replace_an_edit(kb_dir, monkeypatch):
    from openkb.connectors.sync import _add_file, _remove_file

    remote = {"text": "first"}

    class Backend:
        def list_objects(self):
            return [RemoteObject("s3://bucket/notes.md", "notes.md", remote["text"])]

        def download(self, obj, dest):
            dest.write_text(remote["text"], encoding="utf-8")

    binding = S3Binding(name="docs", region="", bucket="bucket", prefix="")

    def sync():
        return _sync_one(kb_dir, binding, Backend(), _add_file, _remove_file)

    assert sync().added == 1
    copy = kb_dir / "raw" / "notes.md"
    copy.write_text("EDIT OF THE USER", encoding="utf-8")
    remote["text"] = "second"

    for _ in range(2):  # the next sync tries it again
        report = sync()
        assert report.failed == 1 and "raw/notes.md" in report.error
        assert copy.read_text(encoding="utf-8") == "EDIT OF THE USER"

    copy.unlink()
    assert sync().updated == 1
    assert copy.read_text(encoding="utf-8") == "second"
