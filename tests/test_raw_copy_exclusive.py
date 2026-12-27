"""A file that appears in raw/ while a document is converted is never lost (#712).

The add picks the name of its copy when the conversion starts and writes the
copy when it ends. Only the compile step (the model calls) is a stand-in.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

import openkb.add_coordinator
import openkb.cli
from openkb.agent.compiler import CompileOutcome
from openkb.cli import add_single_file
from openkb.mutation import publish_new_file
from openkb.state import HashRegistry

# (file that is added, name of its copy)
NAMES = [
    ("my paper.md", "my-paper.md"),
    ("мой отчёт.md", "мой-отчёт.md"),
    ("архів/мій звіт.md", "мій-звіт.md"),
]


@pytest.fixture(autouse=True)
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


@pytest.fixture(params=["after-conversion", "right-before-write"])
def drop(request, monkeypatch):
    """``drop(path, text)``: *path* appears once, between the choice of the name and the write."""
    module, name = {
        "after-conversion": (openkb.cli, "convert_document"),
        "right-before-write": (openkb.add_coordinator, "snapshot_paths"),
    }[request.param]
    real = getattr(module, name)
    waiting: list[tuple[Path, str]] = []

    def step(*args, **kwargs):
        result = real(*args, **kwargs)
        while waiting:
            path, text = waiting.pop()
            path.write_text(text, encoding="utf-8")
        return result

    monkeypatch.setattr(module, name, step)
    return lambda path, text: waiting.append((path, text))


@pytest.fixture(params=[True, False], ids=["hard-links", "no-hard-links"])
def hard_links(request, monkeypatch):
    if not request.param:

        def link(*args, **kwargs):
            raise OSError(errno.EPERM, "no hard links on this disk")

        monkeypatch.setattr(os, "link", link)


def _entries(kb_dir: Path) -> dict[str, dict]:
    return HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries()


def _raw_files(kb_dir: Path) -> dict[str, str]:
    raw = kb_dir / "raw"
    return {
        p.relative_to(raw).as_posix(): p.read_text(encoding="utf-8")
        for p in raw.rglob("*")
        if p.is_file()
    }


def _source(kb_dir: Path, name: str, text: str) -> Path:
    source = kb_dir / "raw" / name
    source.parent.mkdir(exist_ok=True)
    source.write_text(text, encoding="utf-8")
    return source


@pytest.mark.parametrize(("name", "copy_name"), NAMES)
def test_new_file_stays_and_the_copy_gets_a_suffix(
    kb_dir, drop, hard_links, capsys, name, copy_name
):
    source = _source(kb_dir, name, "first")
    drop(kb_dir / "raw" / copy_name, "SECOND")

    assert add_single_file(source, kb_dir) == "added"

    [entry] = _entries(kb_dir).values()
    copy = Path(entry["raw_path"]).name
    assert copy.startswith(f"{Path(copy_name).stem}-")
    assert _raw_files(kb_dir) == {name: "first", copy_name: "SECOND", copy: "first"}
    output = capsys.readouterr().out
    assert f"raw/{copy_name} stays as it is; the copy of {source.name} is raw/{copy}." in output

    # The dropped file is a document of its own.
    assert add_single_file(kb_dir / "raw" / copy_name, kb_dir) == "added"
    assert len(_entries(kb_dir)) == 2


@pytest.mark.parametrize(("name", "copy_name"), NAMES)
def test_failed_add_leaves_the_new_file_alone(kb_dir, drop, hard_links, name, copy_name):
    source = _source(kb_dir, name, "broken")
    drop(kb_dir / "raw" / copy_name, "SECOND")

    assert add_single_file(source, kb_dir) == "failed"

    assert _raw_files(kb_dir) == {name: "broken", copy_name: "SECOND"}
    assert _entries(kb_dir) == {}


def test_long_document(kb_dir, drop, monkeypatch):
    """The indexer gets the file that was written, not the one that appeared."""
    indexed: list[str] = []

    def index_long_script(raw_path, *args):
        indexed.append(raw_path.read_text(encoding="utf-8"))
        raise RuntimeError("stop here")

    monkeypatch.setattr("openkb.converter.is_long_script", lambda path: True)
    monkeypatch.setattr("openkb.cli.index_long_script", index_long_script)
    source = _source(kb_dir, "my tool.py", "print('first')")
    drop(kb_dir / "raw" / "my-tool.py", "SECOND")

    assert add_single_file(source, kb_dir) == "failed"

    assert indexed == ["print('first')"]
    assert _raw_files(kb_dir) == {"my tool.py": "print('first')", "my-tool.py": "SECOND"}


def test_deleted_copy_that_appears_again(kb_dir, drop, compiled):
    """The name is the document's own, but the file is a new one of the user."""
    source = _source(kb_dir, "my paper.md", "first")
    assert add_single_file(source, kb_dir) == "added"
    (kb_dir / "raw" / "my-paper.md").unlink()
    source.write_text("second version", encoding="utf-8")
    drop(kb_dir / "raw" / "my-paper.md", "SECOND")

    assert add_single_file(source, kb_dir) == "added"

    [entry] = _entries(kb_dir).values()
    copy = Path(entry["raw_path"]).name
    assert copy != "my-paper.md"
    assert _raw_files(kb_dir) == {
        "my paper.md": "second version",
        "my-paper.md": "SECOND",
        copy: "second version",
    }
    assert compiled == ["my-paper"] * 2


def test_file_with_the_same_content_changes_meanwhile(kb_dir, drop):
    """It could serve as the copy when the conversion started, not any more."""
    source = _source(kb_dir, "my paper.md", "first")
    _source(kb_dir, "my-paper.md", "first")
    drop(kb_dir / "raw" / "my-paper.md", "SECOND")

    assert add_single_file(source, kb_dir) == "added"

    assert _raw_files(kb_dir)["my-paper.md"] == "SECOND"
    [entry] = _entries(kb_dir).values()
    assert (kb_dir / entry["raw_path"]).read_text(encoding="utf-8") == "first"


@pytest.mark.parametrize("text", ["first", "broken"])
def test_new_file_with_the_same_content_is_the_copy(kb_dir, drop, text):
    """No third file; a failed add does not delete it either."""
    source = _source(kb_dir, "my paper.md", text)
    drop(kb_dir / "raw" / "my-paper.md", text)

    assert add_single_file(source, kb_dir) == ("added" if text == "first" else "failed")

    assert _raw_files(kb_dir) == {"my paper.md": text, "my-paper.md": text}


def test_link_that_appears_is_not_followed(kb_dir, monkeypatch, tmp_path_factory):
    target = tmp_path_factory.mktemp("home") / "notes.md"
    target.write_text("first", encoding="utf-8")
    source = _source(kb_dir, "my paper.md", "first")
    real = openkb.cli.convert_document

    def convert(*args, **kwargs):
        result = real(*args, **kwargs)
        (kb_dir / "raw" / "my-paper.md").symlink_to(target)
        return result

    monkeypatch.setattr(openkb.cli, "convert_document", convert)
    assert add_single_file(source, kb_dir) == "added"

    assert (kb_dir / "raw" / "my-paper.md").is_symlink()
    [entry] = _entries(kb_dir).values()
    assert entry["raw_path"] != "raw/my-paper.md"


def test_edit_of_the_own_copy_during_an_update_is_overwritten(kb_dir, drop):
    """PRESENT BEHAVIOUR, NOT A REQUIREMENT: the owner has not decided yet.

    The user edits the copy that belongs to the document while a new version of
    the first file is converted. The edit is lost without a word. Change this
    test when the decision is made, see pull request #740.
    """
    source = _source(kb_dir, "my paper.md", "first")
    assert add_single_file(source, kb_dir) == "added"
    source.write_text("second version", encoding="utf-8")
    drop(kb_dir / "raw" / "my-paper.md", "EDIT OF THE USER")

    assert add_single_file(source, kb_dir) == "added"

    assert _raw_files(kb_dir) == {"my paper.md": "second version", "my-paper.md": "second version"}


def test_publish_new_file(tmp_path, hard_links):
    staged, dest = tmp_path / "staged.md", tmp_path / "raw" / "paper.md"
    staged.write_text("first", encoding="utf-8")
    staged.chmod(0o600)
    publish_new_file(staged, dest)
    assert dest.read_text(encoding="utf-8") == "first"
    assert not staged.exists()

    plain = tmp_path / "plain.md"
    plain.touch()
    assert dest.stat().st_mode == plain.stat().st_mode

    staged.write_text("second", encoding="utf-8")
    with pytest.raises(FileExistsError):
        publish_new_file(staged, dest)
    assert dest.read_text(encoding="utf-8") == "first"
    assert staged.exists()
