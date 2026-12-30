"""A removal that fails leaves the knowledge base as it was (#894)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb import cli as cli_module
from openkb import removed_text
from openkb.agent import compiler
from openkb.frontmatter import kv_line, list_line, load_yaml
from openkb.locks import kb_ingest_lock
from openkb.state import HashRegistry

HALF = "\ud800"  # half of a character pair: a str can hold it, UTF-8 cannot


@pytest.fixture
def kb(kb_dir: Path) -> Path:
    wiki = kb_dir / "wiki"
    entry = {"name": "paper.md", "doc_name": "paper", "type": "short", "path": "raw/paper.md"}
    pages = {
        "summaries/paper": '---\nsources: ["raw/paper.md"]\n---\n# Paper\n',
        "sources/paper": "Text\n",
        "concepts/alone": '---\nsources: ["summaries/paper.md"]\n---\n# Alone\n',
        "concepts/both": '---\nsources: ["summaries/paper.md", "summaries/b.md"]\n---\n# Both\n',
        "entities/half": '---\nsources: ["summaries/paper.md", "\\ud800"]\n---\n# Half\n',
        "index": "# Index\n\n## Documents\n- [[summaries/paper]] (short) - x\n\n## Concepts\n",
        "log": "# Log\n",
    }
    for name, text in pages.items():
        (wiki / f"{name}.md").parent.mkdir(parents=True, exist_ok=True)
        (wiki / f"{name}.md").write_text(text, encoding="utf-8")
    images = wiki / "sources" / "images" / "paper"
    images.mkdir(parents=True)
    (images / "p1.png").write_bytes(b"png")
    raw = kb_dir / "raw" / "paper.md"
    raw.write_text("Text\n", encoding="utf-8")
    registry = {HashRegistry.hash_file(raw): entry}
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps(registry), encoding="utf-8")
    return kb_dir


@pytest.fixture
def outside_kb(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("outside")


def _files(kb: Path) -> dict[str, bytes]:
    found = {p.relative_to(kb).as_posix(): p.read_bytes() for p in kb.rglob("*") if p.is_file()}
    return {name: data for name, data in found.items() if not name.endswith(".lock")}


def _remove(kb: Path):
    return CliRunner().invoke(cli_module.cli, ["--kb-dir", str(kb), "remove", "paper.md", "--yes"])


def _is_removed(kb: Path) -> bool:
    names = _files(kb)
    assert not [name for name in names if "paper" in name or name.endswith("alone.md")]
    assert not [name for name in names if "/staging/" in name or "/journal/" in name]
    return json.loads(names[".openkb/hashes.json"]) == {}


def _check_half_page(kb: Path) -> None:
    text = (kb / "wiki" / "entities" / "half.md").read_text(encoding="utf-8")
    assert 'sources: ["\\ud800"]' in text


def test_half_a_character_does_not_stop_the_removal(kb):
    result = _remove(kb)
    assert result.exit_code == 0, result.output
    assert _is_removed(kb)
    _check_half_page(kb)


def test_half_a_character_does_not_stop_the_rest_removal(kb):
    assert cli_module.run_remove_for_api(kb, "paper.md")["status"] == "removed"
    assert _is_removed(kb)
    _check_half_page(kb)


@pytest.mark.parametrize("value", [HALF, "a\ud83d\ude00b", 'back\\slash "\udfff"', "кіт 😀"])
def test_a_written_value_is_read_back(value):
    for line, expected in ((kv_line("k", value), value), (list_line("k", [value]), [value])):
        line.encode("utf-8")
        assert load_yaml(line) == {"k": expected}


# Each names the function that fails: the last page, the index, the registry, the raw file.
def _fail_page(monkeypatch, error):
    real = compiler.atomic_write_text

    def write(path, *args, **kwargs):
        if path.name == "half.md":
            raise error
        real(path, *args, **kwargs)

    monkeypatch.setattr(compiler, "atomic_write_text", write)


def _fail_index(monkeypatch, error):
    monkeypatch.setattr(compiler, "remove_doc_from_index", _raiser(error))


def _fail_registry(monkeypatch, error):
    monkeypatch.setattr("openkb.state.HashRegistry._persist", _raiser(error))


def _fail_raw(monkeypatch, error):
    real = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.parent.name == "raw":
            raise error
        real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)


def _raiser(error):
    def fail(*args, **kwargs):
        raise error

    return fail


STEPS = [_fail_page, _fail_index, _fail_registry, _fail_raw]


@pytest.mark.parametrize("fail", STEPS)
def test_failed_step_changes_nothing(kb, monkeypatch, fail):
    before = _files(kb)
    with monkeypatch.context() as patch:
        fail(patch, OSError(5, "Input/output error"))
        result = _remove(kb)
    assert result.exit_code == 1
    assert "Input/output error. Nothing was removed." in " ".join(result.output.split())
    assert _files(kb) == before
    assert _remove(kb).exit_code == 0
    assert _is_removed(kb)


@pytest.mark.parametrize("fail", STEPS)
def test_stopped_removal_changes_nothing(kb, monkeypatch, fail):
    before = _files(kb)
    with monkeypatch.context() as patch:
        fail(patch, KeyboardInterrupt())
        assert _remove(kb).exit_code == 1
    assert _files(kb) == before


def test_next_command_restores_after_a_crash(kb, monkeypatch):
    """Without a rollback, as when the process is killed."""
    before = _files(kb)
    with monkeypatch.context() as patch:
        _fail_page(patch, OSError(5, "Input/output error"))
        patch.setattr("openkb.mutation.MutationSnapshot.rollback", _raiser(OSError("killed")))
        result = _remove(kb)
    assert "The next command restores what was removed already." in " ".join(result.output.split())
    assert _files(kb) != before
    with kb_ingest_lock(kb / ".openkb"):
        pass
    assert _files(kb) == before


def test_raw_file_in_a_linked_folder_is_removed(kb, outside_kb):
    outside = outside_kb / "raw"
    (kb / "raw").rename(outside)
    (kb / "raw").symlink_to(outside, target_is_directory=True)
    assert _remove(kb).exit_code == 0
    assert not list(outside.iterdir())


@pytest.mark.parametrize("fail", STEPS[:3])
def test_raw_file_without_a_backup_is_deleted_last(kb, outside_kb, monkeypatch, fail):
    """A rollback cannot write outside of the KB, so such a file must still be there."""
    outside = outside_kb / "raw"
    (kb / "raw").rename(outside)
    (kb / "raw").symlink_to(outside, target_is_directory=True)
    with monkeypatch.context() as patch:
        fail(patch, OSError(5, "Input/output error"))
        assert "Nothing was removed." in " ".join(_remove(kb).output.split())
    assert (outside / "paper.md").read_text(encoding="utf-8") == "Text\n"


def test_raw_link_that_cannot_be_deleted_is_named(kb, outside_kb, monkeypatch):
    outside = outside_kb / "paper.md"
    (kb / "raw" / "paper.md").rename(outside)
    (kb / "raw" / "paper.md").symlink_to(outside)
    with monkeypatch.context() as patch:
        _fail_raw(patch, OSError(5, "Input/output error"))
        result = _remove(kb)
    assert result.exit_code == 0
    assert "The document is removed, but" in result.output and "is still there" in result.output
    assert "Nothing was removed" not in result.output
    assert outside.exists()


@pytest.mark.parametrize(
    "part", ["wiki", "wiki/concepts", "wiki/sources", "wiki/summaries", "wiki/index.md"]
)
def test_linked_wiki_is_refused(kb, outside_kb, part):
    outside = outside_kb / "raw"
    (kb / part).rename(outside)
    (kb / part).symlink_to(outside, target_is_directory=outside.is_dir())
    before = _files(kb), {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}
    result = _remove(kb)
    assert result.exit_code == 1
    text = " ".join(result.output.split())
    assert f"{part} is a link to a place outside of the knowledge base. Nothing was" in text
    assert (_files(kb), {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}) == before


def test_linked_log_is_written_through_the_link(kb, outside_kb):
    log, outside = kb / "wiki" / "log.md", outside_kb / "log.md"
    log.rename(outside)
    log.symlink_to(outside)
    assert _remove(kb).exit_code == 0
    assert log.is_symlink() and "remove | paper.md" in outside.read_text(encoding="utf-8")


def test_failed_log_does_not_undo_a_finished_removal(kb, monkeypatch):
    monkeypatch.setattr(removed_text, "append_log", _raiser(OSError(28, "No space left on device")))
    result = _remove(kb)
    assert result.exit_code == 0
    assert "wiki/log.md has no entry" in result.output
    assert _is_removed(kb)
