"""An add never overwrites another file of the user in raw/ (#709).

``raw/my paper.md`` gets a copy with a clean name. If the user has another file
``raw/my-paper.md``, that file stays, and the copy gets a suffix. Only the
compile step (the model calls) is a stand-in.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb.agent.compiler import CompileOutcome
from openkb.cli import add_single_file, cli
from openkb.state import HashRegistry
from openkb.watcher import DebouncedHandler

# (file that is added, unrelated file with the name of its copy)
CASES = [
    ("my paper.md", "my-paper.md"),
    ("мой отчёт за май.md", "мой-отчёт-за-май.md"),
    ("мій звіт.md", "мій-звіт.md"),
    ("архив/заметки.md", "заметки.md"),
]


@pytest.fixture
def compiled(monkeypatch) -> list[str]:
    names: list[str] = []

    async def compile_short_doc(doc_name, source_path, *args, **kwargs):
        names.append(doc_name)
        if "broken" in source_path.read_text(encoding="utf-8"):
            raise RuntimeError("no model")
        return CompileOutcome(True, [], [])

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setattr("openkb.cli._setup_llm_key", lambda *args, **kwargs: None)
    monkeypatch.setattr("openkb.cli.time.sleep", lambda seconds: None)
    return names


@pytest.fixture(params=CASES, ids=[other for _, other in CASES])
def case(request, kb_dir, compiled) -> tuple[Path, Path]:
    """The path of the file to add (not written yet) and the unrelated file."""
    name, other_name = request.param
    other = kb_dir / "raw" / other_name
    other.write_text("SECOND", encoding="utf-8")
    source = kb_dir / "raw" / name
    source.parent.mkdir(exist_ok=True)
    return source, other


def _entries(kb_dir: Path) -> dict[str, dict]:
    return HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries()


def _copy_of(kb_dir: Path, file: Path) -> Path:
    return kb_dir / _entries(kb_dir)[HashRegistry.hash_file(file)]["raw_path"]


def _run(kb_dir: Path, *args: str) -> str:
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), *args])
    assert result.exit_code == 0, result.output
    return result.output


def _start_of_watching(kb_dir: Path) -> None:
    handler = DebouncedHandler(
        lambda paths: [add_single_file(Path(path), kb_dir) for path in paths], debounce_seconds=3600
    )
    handler.add_existing(kb_dir / "raw")
    if handler._timer is not None:
        handler._timer.cancel()
        handler._flush()


def _assert_nothing_lost(kb_dir: Path, source: Path, other: Path, output: str) -> None:
    assert other.read_text(encoding="utf-8") == "SECOND"
    copy = _copy_of(kb_dir, source)
    assert copy != other
    assert copy.read_text(encoding="utf-8") == "first"
    assert f"raw/{other.name} stays as it is" in output
    assert f"raw/{copy.name}" in output


@pytest.mark.parametrize("entry_point", ["add", "watch"])
def test_both_files_in_raw_become_documents(kb_dir, case, compiled, capsys, entry_point):
    source, other = case
    source.write_text("first", encoding="utf-8")
    if entry_point == "add":
        output = _run(kb_dir, "add")
    else:
        _start_of_watching(kb_dir)
        output = capsys.readouterr().out

    _assert_nothing_lost(kb_dir, source, other, output)
    assert len(compiled) == len(_entries(kb_dir)) == 2
    before = _entries(kb_dir)
    _start_of_watching(kb_dir)
    assert len(compiled) == 2
    assert _entries(kb_dir) == before


@pytest.mark.parametrize("inside", [True, False], ids=["file-in-raw", "file-elsewhere"])
def test_add_of_one_file(kb_dir, case, tmp_path_factory, inside):
    source, other = case
    if not inside:
        source = tmp_path_factory.mktemp("home") / source.name
    source.write_text("first", encoding="utf-8")
    _assert_nothing_lost(kb_dir, source, other, _run(kb_dir, "add", str(source)))


def test_upload(kb_dir, case, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from openkb.api import create_app

    _, other = case
    monkeypatch.setenv("OPENKB_API_TOKEN", "test-token")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda name: kb_dir)
    # A browser sends no folder; a space is enough for a renamed copy.
    name = f"{other.stem.replace('-', ' ')} .md"
    response = TestClient(create_app(), base_url="http://localhost").post(
        "/api/v1/add",
        data={"kb": "kb", "stream": "false"},
        files=[("files", (name, b"first", "text/markdown"))],
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 200, response.text
    item = response.json()["files"][0]
    assert item["status"] == "added"
    _assert_nothing_lost(kb_dir, kb_dir / "raw" / name, other, item["message"])


def test_new_versions_stay_in_the_same_copy(kb_dir, case, compiled):
    source, other = case
    source.write_text("first", encoding="utf-8")
    assert add_single_file(source, kb_dir) == "added"
    copy = _copy_of(kb_dir, source)
    other.unlink()  # the clean name is free now; the document keeps its file

    source.write_text("second version", encoding="utf-8")
    assert add_single_file(source, kb_dir) == "added"
    copy.write_text("third version", encoding="utf-8")
    assert add_single_file(copy, kb_dir) == "added"

    assert compiled == [compiled[0]] * 3
    assert len(_entries(kb_dir)) == 1
    assert {p for p in (kb_dir / "raw").rglob("*") if p.is_file()} == {source, copy}


def test_remove_deletes_only_the_files_of_the_document(kb_dir, case, compiled):
    source, other = case
    source.write_text("first", encoding="utf-8")
    add_single_file(source, kb_dir)
    _run(kb_dir, "remove", compiled[0], "--yes")
    assert [p for p in (kb_dir / "raw").rglob("*") if p.is_file()] == [other]


def test_failed_add_leaves_raw_as_it_was(kb_dir, case):
    source, other = case
    source.write_text("broken", encoding="utf-8")
    assert add_single_file(source, kb_dir) == "failed"
    files = {p: p.read_text("utf-8") for p in (kb_dir / "raw").rglob("*") if p.is_file()}
    assert files == {source: "broken", other: "SECOND"}


def test_same_content_needs_no_suffix(kb_dir, case):
    source, other = case
    source.write_text("SECOND", encoding="utf-8")
    assert "stays as it is" not in _run(kb_dir, "add")
    assert _copy_of(kb_dir, source) == other


def test_file_of_another_document_is_not_overwritten(kb_dir, compiled, tmp_path_factory):
    """raw/my-paper.md is the user's file of a document whose copy has a suffix."""
    raw = kb_dir / "raw"
    (raw / "my paper.md").write_text("first", encoding="utf-8")
    (raw / "my-paper.md").write_text("SECOND", encoding="utf-8")
    _run(kb_dir, "add")
    _run(kb_dir, "remove", compiled[0], "--yes")

    outside = tmp_path_factory.mktemp("home") / "my paper.md"
    outside.write_text("third", encoding="utf-8")
    assert add_single_file(outside, kb_dir) == "added"

    assert (raw / "my-paper.md").read_text(encoding="utf-8") == "SECOND"


@pytest.mark.parametrize("path", [{}, {"path": "raw/звіт.md"}], ids=["no-path", "path"])
def test_document_of_an_older_release_keeps_its_file(kb_dir, compiled, path):
    """Its entry has no ``raw_path``; a new version must not get a second file."""
    paper = kb_dir / "raw" / "звіт.md"
    paper.write_text("first", encoding="utf-8")
    entry = {"name": "звіт.md", "doc_name": "звіт", "type": "md", **path}
    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    registry.add(HashRegistry.hash_file(paper), entry)

    paper.write_text("second", encoding="utf-8")
    assert add_single_file(paper, kb_dir) == "added"

    assert [p.name for p in (kb_dir / "raw").iterdir()] == ["звіт.md"]
    assert [meta["doc_name"] for meta in _entries(kb_dir).values()] == ["звіт"]
