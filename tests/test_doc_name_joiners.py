"""A zero-width joiner or non-joiner in a document name is not a hyphen (#643).

A document that was registered before the fix has a hyphen in its name, in the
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

ZWNJ = "\u200c"
ZWJ = "\u200d"
PERSIAN = f"می{ZWNJ}شود"
SINHALA = f"ශ්{ZWJ}රී"
FILE_NAME = f"{PERSIAN}.md"
OLD_NAME = "می-شود"  # what the code before the fix made of PERSIAN


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        (PERSIAN, PERSIAN),
        # The joiner follows a vowel killer, which is a mark.
        (SINHALA, SINHALA),
        (f"{PERSIAN} {SINHALA}", f"{PERSIAN}-{SINHALA}"),
        # Two in a row: one stays.
        (f"می{ZWNJ}{ZWNJ}شود", PERSIAN),
    ],
)
def test_a_joiner_between_letters_stays(stem, expected):
    assert _sanitize_stem(stem) == expected


@pytest.mark.parametrize(
    ("stem", "expected"),
    [
        (f"{ZWNJ}notes", "notes"),
        (f"notes{ZWJ}", "notes"),
        (f"my{ZWJ} notes", "my-notes"),
        (f"my {ZWJ}notes", "my-notes"),
        (f"my{ZWNJ}-notes", "my-notes"),
        # An emoji made of several emojis.
        (f"a \U0001f469{ZWJ}\U0001f4bb b", "a-b"),
        (ZWJ, "document"),
    ],
)
def test_a_joiner_elsewhere_is_removed(stem, expected):
    assert _sanitize_stem(stem) == expected


def test_a_cut_name_does_not_end_with_a_joiner():
    name = _sanitize_stem("a" * 39 + ZWNJ + "b" * 10)

    assert name.startswith("a" * 39 + "-")
    assert ZWNJ not in name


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

    assert [meta["doc_name"] for meta in _registry(kb_dir)] == [PERSIAN]
    assert _pages(kb_dir) == [f"raw/{PERSIAN}.md", f"wiki/sources/{PERSIAN}.md"]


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
