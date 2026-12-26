"""Document names keep the vowel signs of Hindi, Tamil and similar scripts (#631).

A document that was registered before the fix has the broken name in the
registry and on disk. It must keep that name: adding, recompiling and removing
it must find it and must not create a second document.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.cli import cli
from openkb.converter import _sanitize_stem

FILE_NAME = "हिन्दी.md"
OLD_NAME = "ह-न-द"  # what the code before the fix made of "हिन्दी"


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        ("हिन्दी-भाषा", "हिन्दी-भाषा"),
        ("தமிழ்", "தமிழ்"),
        ("বাংলা ভাষা", "বাংলা-ভাষা"),
        ("हिन्दी (भाषा).v2", "हिन्दी-भाषा-v2"),
    ],
)
def test_vowel_signs_stay_in_the_name(stem, expected):
    assert _sanitize_stem(stem) == expected


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        # The variation selector of an emoji is a mark, too. It goes with the emoji.
        ("love \u2764\ufe0f notes", "love-notes"),
        ("\u0940 notes", "notes"),
        ("\u2764\ufe0f", "document"),
    ],
)
def test_a_mark_without_a_letter_is_dropped(stem, expected):
    assert _sanitize_stem(stem) == expected


def _run(kb_dir: Path, *args: str):
    with patch("openkb.agent.compiler.compile_short_doc") as compile_doc:
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), *args])
    assert result.exit_code == 0, result.output
    return result, compile_doc


def _registry(kb_dir: Path) -> list[dict]:
    return list(json.loads((kb_dir / ".openkb" / "hashes.json").read_text("utf-8")).values())


def _pages(kb_dir: Path) -> list[str]:
    """Every raw, source and summary file of the KB."""
    folders = ("raw", "wiki/sources", "wiki/summaries")
    return sorted(
        f"{folder}/{path.name}"
        for folder in folders
        for path in (kb_dir / folder).iterdir()
        if path.is_file()
    )


def test_a_new_document_keeps_its_name(kb_dir, tmp_path):
    source = tmp_path / FILE_NAME
    source.write_text("# Notes\n", encoding="utf-8")

    _run(kb_dir, "add", str(source))

    assert [meta["doc_name"] for meta in _registry(kb_dir)] == ["हिन्दी"]
    assert _pages(kb_dir) == ["raw/हिन्दी.md", "wiki/sources/हिन्दी.md"]


@pytest.fixture
def old_document(kb_dir, tmp_path):
    """A document as the code before the fix registered it. Returns its source file."""
    source = tmp_path / FILE_NAME
    source.write_text("# Notes\n", encoding="utf-8")
    _run(kb_dir, "add", str(source))
    registry_file = kb_dir / ".openkb" / "hashes.json"
    name = _registry(kb_dir)[0]["doc_name"]
    for folder in ("raw", "wiki/sources"):
        (kb_dir / folder / f"{name}.md").rename(kb_dir / folder / f"{OLD_NAME}.md")
    (kb_dir / "wiki" / "summaries" / f"{OLD_NAME}.md").write_text("# Summary\n", "utf-8")
    entries = json.loads(registry_file.read_text("utf-8"))
    for meta in entries.values():
        meta["doc_name"] = OLD_NAME
        meta["raw_path"] = f"raw/{OLD_NAME}.md"
        meta["source_path"] = f"wiki/sources/{OLD_NAME}.md"
    registry_file.write_text(json.dumps(entries), "utf-8")
    assert [meta["doc_name"] for meta in _registry(kb_dir)] == [OLD_NAME]
    return source


OLD_PAGES = [f"raw/{OLD_NAME}.md", f"wiki/sources/{OLD_NAME}.md", f"wiki/summaries/{OLD_NAME}.md"]


def test_old_document_is_skipped_when_added_again(kb_dir, old_document):
    result, compile_doc = _run(kb_dir, "add", str(old_document))

    assert "[SKIP]" in result.output
    compile_doc.assert_not_called()
    assert len(_registry(kb_dir)) == 1
    assert _pages(kb_dir) == OLD_PAGES


def test_changed_old_document_keeps_its_name(kb_dir, old_document):
    old_document.write_text("# Notes, second version\n", encoding="utf-8")

    _, compile_doc = _run(kb_dir, "add", str(old_document))

    assert compile_doc.call_args.args[0] == OLD_NAME
    assert [meta["doc_name"] for meta in _registry(kb_dir)] == [OLD_NAME]
    assert _pages(kb_dir) == OLD_PAGES
    source_page = kb_dir / "wiki" / "sources" / f"{OLD_NAME}.md"
    assert "second version" in source_page.read_text("utf-8")


@pytest.mark.parametrize("identifier", [FILE_NAME, OLD_NAME])
def test_old_document_can_be_recompiled(kb_dir, old_document, identifier):
    _, compile_doc = _run(kb_dir, "recompile", identifier)

    assert compile_doc.call_args.args[0] == OLD_NAME
    assert len(_registry(kb_dir)) == 1


@pytest.mark.parametrize("identifier", [FILE_NAME, OLD_NAME])
def test_old_document_can_be_removed(kb_dir, old_document, identifier):
    _run(kb_dir, "remove", identifier, "--yes")

    assert _registry(kb_dir) == []
    assert _pages(kb_dir) == []
