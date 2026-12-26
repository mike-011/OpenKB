"""Links in raw/ and further files with the same content (#710).

Only the compile step (the model calls) is a stand-in.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb.agent.compiler import CompileOutcome
from openkb.cli import add_single_file, cli
from openkb.state import HashRegistry
from openkb.watcher import DebouncedHandler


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


@pytest.fixture(params=["paper.md", "мой отчёт.md", "папка/звіт.md"])
def link(request, kb_dir, compiled, tmp_path_factory) -> Path:
    """A link in raw/ to a file outside the knowledge base."""
    target = tmp_path_factory.mktemp("home") / "оригінал.md"
    target.write_text("first", encoding="utf-8")
    path = kb_dir / "raw" / request.param
    path.parent.mkdir(exist_ok=True)
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("no symlinks here")
    return path


def _registry(kb_dir: Path) -> HashRegistry:
    return HashRegistry(kb_dir / ".openkb" / "hashes.json")


def _names(kb_dir: Path) -> list[str]:
    return [meta["doc_name"] for meta in _registry(kb_dir).all_entries().values()]


def _raw_files(kb_dir: Path) -> set[str]:
    raw = kb_dir / "raw"
    return {p.relative_to(raw).as_posix() for p in raw.rglob("*") if p.is_file() or p.is_symlink()}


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


@both_ways
def test_link_is_added_updated_and_removed(kb_dir, link, compiled, look_through_raw):
    target = link.resolve()
    look_through_raw(kb_dir)
    target.write_text("second", encoding="utf-8")
    look_through_raw(kb_dir)
    look_through_raw(kb_dir)

    assert len(compiled) == 2
    assert _names(kb_dir) == [compiled[0]] == [compiled[1]]
    (entry,) = _registry(kb_dir).all_entries().values()
    copy = kb_dir / entry["raw_path"]
    assert not copy.is_symlink()
    assert copy.read_text(encoding="utf-8") == "second"
    assert link.is_symlink()

    output = _run(kb_dir, "remove", compiled[0], "--yes")
    assert f"DELETE   {link.relative_to(kb_dir).as_posix()}\n" in output
    assert str(target) not in output
    assert target.read_text(encoding="utf-8") == "second"
    look_through_raw(kb_dir)
    assert _names(kb_dir) == []
    assert _raw_files(kb_dir) == set()


def test_failed_add_of_a_link_leaves_everything(kb_dir, link):
    target = link.resolve()
    target.write_text("broken", encoding="utf-8")
    before = _raw_files(kb_dir)
    assert add_single_file(link, kb_dir) == "failed"
    assert _raw_files(kb_dir) == before
    assert link.is_symlink()
    assert target.read_text(encoding="utf-8") == "broken"


def test_link_registered_by_an_older_release_stays_the_same_document(kb_dir, link, compiled):
    """Such an entry has the path of the target, not of the link."""
    target = link.resolve()
    assert add_single_file(target, kb_dir) == "added"
    target.write_text("second", encoding="utf-8")
    assert add_single_file(link, kb_dir) == "added"
    assert _names(kb_dir) == ["оригінал"]

    _run(kb_dir, "remove", "оригінал", "--yes")
    assert _raw_files(kb_dir) == set()
    assert target.is_file()


@both_ways
@pytest.mark.parametrize(
    "files",
    [
        ["paper.md", "copy of paper.md"],
        ["мой отчёт.md", "архив/мой отчёт.md", "старая копия.md"],
        ["звіт.md", "папка/копія звіту.md"],
    ],
    ids=["en", "ru", "uk"],
)
def test_further_files_with_the_same_content_go_too(kb_dir, compiled, look_through_raw, files):
    for name in files:
        path = kb_dir / "raw" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("same", encoding="utf-8")
    (kb_dir / "raw" / "other.md").write_text("other", encoding="utf-8")
    look_through_raw(kb_dir)
    (name,) = [name for name in _names(kb_dir) if name != "other"]
    everything = _raw_files(kb_dir)
    compiled.clear()

    assert "DELETE" in _run(kb_dir, "remove", name, "--dry-run")
    assert _raw_files(kb_dir) == everything

    output = _run(kb_dir, "remove", name, "--yes")
    for file in everything - {"other.md"}:
        assert output.count(f"DELETE   raw/{file}") == 1
    assert _raw_files(kb_dir) == {"other.md"}
    look_through_raw(kb_dir)
    assert compiled == []
    assert _names(kb_dir) == ["other"]


def test_file_of_another_document_is_kept(kb_dir, compiled):
    """It has the same content now, but that change was not added yet."""
    for name in ("one.md", "два.md"):
        (kb_dir / "raw" / name).write_text(name, encoding="utf-8")
        assert add_single_file(kb_dir / "raw" / name, kb_dir) == "added"
    (kb_dir / "raw" / "два.md").write_text("one.md", encoding="utf-8")
    _run(kb_dir, "remove", "one", "--yes")
    assert _raw_files(kb_dir) == {"два.md"}


def test_keep_raw_keeps_every_file(kb_dir, compiled):
    for name in ("paper.md", "копія.md"):
        (kb_dir / "raw" / name).write_text("same", encoding="utf-8")
    _add_everything(kb_dir)
    _run(kb_dir, "remove", _names(kb_dir)[0], "--yes", "--keep-raw")
    assert _raw_files(kb_dir) == {"paper.md", "копія.md"}
