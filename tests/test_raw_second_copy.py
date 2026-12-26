"""A file in raw/ and its renamed copy are one document (#686).

The add of ``raw/my paper.md`` or ``raw/folder/paper.md`` makes a second file
with a clean name directly in ``raw/``. A removed document must not come back
from the first file, and its old version must not become a new document.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb.agent.compiler import CompileOutcome
from openkb.cli import add_single_file, cli, run_remove_for_api
from openkb.state import HashRegistry
from openkb.watcher import DebouncedHandler

PAIRS = [
    ("my paper.md", "my-paper"),
    ("мой отчёт за май.md", "мой-отчёт-за-май"),
    ("мій звіт.md", "мій-звіт"),
    ("папка звітів/їжак.md", "їжак"),
]


@pytest.fixture
def compiled(monkeypatch) -> list[str]:
    """Stand-in for the model calls; a text with "broken" fails."""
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


@pytest.fixture(params=PAIRS, ids=[doc_name for _, doc_name in PAIRS])
def pair(request, kb_dir, compiled) -> tuple[Path, Path, str]:
    """A document with two files in raw/: the user's file, the copy, the name."""
    file_name, doc_name = request.param
    original = kb_dir / "raw" / file_name
    original.parent.mkdir(exist_ok=True)
    original.write_text("first version", encoding="utf-8")
    assert add_single_file(original, kb_dir) == "added"
    copy = kb_dir / "raw" / f"{doc_name}.md"
    assert copy.is_file()
    compiled.clear()
    return original, copy, doc_name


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


def _add_everything(kb_dir: Path) -> None:
    _run(kb_dir, "add")


both_ways = pytest.mark.parametrize("look_through_raw", [_start_of_watching, _add_everything])


def _registry(kb_dir: Path) -> HashRegistry:
    return HashRegistry(kb_dir / ".openkb" / "hashes.json")


def _doc_names(kb_dir: Path) -> list[str]:
    return [meta["doc_name"] for meta in _registry(kb_dir).all_entries().values()]


def _raw_files(kb_dir: Path) -> dict[Path, str]:
    return {p: p.read_text("utf-8") for p in (kb_dir / "raw").rglob("*") if p.is_file()}


@both_ways
def test_removed_document_does_not_come_back(kb_dir, pair, compiled, look_through_raw):
    original, copy, doc_name = pair
    output = _run(kb_dir, "remove", doc_name, "--yes")

    for path in (original, copy):
        assert f"DELETE   {path.relative_to(kb_dir).as_posix()}\n" in output
    look_through_raw(kb_dir)
    assert compiled == []
    assert _doc_names(kb_dir) == []
    assert _raw_files(kb_dir) == {}


@both_ways
def test_old_version_does_not_become_a_document(kb_dir, pair, compiled, look_through_raw):
    original, copy, doc_name = pair
    for text in ("second version", "third version"):
        copy.write_text(text, encoding="utf-8")
        look_through_raw(kb_dir)
    look_through_raw(kb_dir)

    assert compiled == [doc_name, doc_name]
    assert _doc_names(kb_dir) == [doc_name]
    assert _raw_files(kb_dir) == {original: "first version", copy: "third version"}

    _run(kb_dir, "remove", doc_name, "--yes")
    assert _raw_files(kb_dir) == {}


def test_edited_original_updates_the_document_and_the_copy(kb_dir, pair, compiled):
    original, copy, doc_name = pair
    copy.write_text("second version", encoding="utf-8")
    _start_of_watching(kb_dir)
    original.write_text("third version", encoding="utf-8")
    _start_of_watching(kb_dir)

    assert compiled == [doc_name, doc_name]
    assert _doc_names(kb_dir) == [doc_name]
    assert _raw_files(kb_dir) == {original: "third version", copy: "third version"}


def test_remove_keeps_and_names_a_version_that_was_never_added(kb_dir, pair):
    original, _, doc_name = pair
    original.write_text("not added yet", encoding="utf-8")

    output = _run(kb_dir, "remove", doc_name, "--yes")

    assert f"KEEP     {original.relative_to(kb_dir).as_posix()}  (changed" in output
    assert _raw_files(kb_dir) == {original: "not added yet"}


def test_dry_run_and_keep_raw_delete_nothing(kb_dir, pair):
    original, copy, doc_name = pair
    before = _raw_files(kb_dir)
    preview = run_remove_for_api(kb_dir, doc_name, dry_run=True)
    named = {action["target"] for action in preview["actions"] if action["tag"] == "DELETE"}
    assert {p.relative_to(kb_dir).as_posix() for p in (original, copy)} <= named
    assert _raw_files(kb_dir) == before

    _run(kb_dir, "remove", doc_name, "--yes", "--keep-raw")
    assert _raw_files(kb_dir) == before


@pytest.mark.parametrize("edited", [0, 1], ids=["original", "copy"])
def test_failed_update_leaves_raw_and_registry_alone(kb_dir, pair, edited):
    pair[edited].write_text("broken", encoding="utf-8")
    files, entries = _raw_files(kb_dir), _registry(kb_dir).all_entries()

    assert add_single_file(pair[edited], kb_dir) == "failed"

    assert _raw_files(kb_dir) == files
    assert _registry(kb_dir).all_entries() == entries


def test_file_outside_raw_is_never_deleted(kb_dir, tmp_path_factory, compiled):
    outside = tmp_path_factory.mktemp("home") / "мой отчёт.md"
    outside.write_text("text", encoding="utf-8")
    assert add_single_file(outside, kb_dir) == "added"

    output = _run(kb_dir, "remove", "мой-отчёт", "--yes")

    assert str(outside) not in output
    assert outside.is_file()
    assert _raw_files(kb_dir) == {}


def test_pair_of_an_older_release_is_recognised(kb_dir, compiled):
    """Registry entry and files as a release without this fix left them."""
    original, copy = kb_dir / "raw" / "my paper.md", kb_dir / "raw" / "my-paper.md"
    for path in (original, copy):
        path.write_text("first version", encoding="utf-8")
    entry = {
        "name": "my paper.md",
        "doc_name": "my-paper",
        "type": "md",
        "path": "raw/my paper.md",
        "raw_path": "raw/my-paper.md",
        "source_path": "wiki/sources/my-paper.md",
    }
    registry_file = kb_dir / ".openkb" / "hashes.json"
    registry_file.write_text(json.dumps({HashRegistry.hash_file(copy): entry}), "utf-8")

    _start_of_watching(kb_dir)
    assert compiled == []
    copy.write_text("second version", encoding="utf-8")
    _start_of_watching(kb_dir)
    _start_of_watching(kb_dir)
    assert compiled == ["my-paper"]
    assert _doc_names(kb_dir) == ["my-paper"]
    _run(kb_dir, "remove", "my-paper", "--yes")
    assert _raw_files(kb_dir) == {}
