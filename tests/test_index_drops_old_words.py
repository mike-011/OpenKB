"""A page that changes or goes leaves no words in the bytes of the index (#790)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb import fts
from openkb.api import create_app
from openkb.cli import cli

# Its first letter is in no other word: the FTS index stores it whole.
WORD = "zyqorvantex"


@pytest.fixture
def indexed_kb(kb_dir):
    for number in range(30):
        page = kb_dir / "wiki" / "summaries" / f"other-{number}.md"
        page.write_text(f"Other page {number}.\n", encoding="utf-8")
    return kb_dir


def _index_has_word(kb_dir: Path) -> bool:
    """Search, which syncs the index; then look at the bytes of its files."""
    fts.search(kb_dir, "other page")
    files = sorted((kb_dir / ".openkb").glob("fts.db*"))
    return any(WORD.encode() in path.read_bytes().lower() for path in files)


def _openkb(kb_dir: Path, *args: str) -> None:
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), *args])
    assert result.exit_code == 0, result.output
    assert "[ERROR]" not in result.output, result.output


def _compiler_that_writes(monkeypatch, *texts: str) -> None:
    """Stand in for the model: each compile writes the next text as the summary."""
    remaining = list(texts)

    async def compile_short_doc(doc_name, source_path, kb_dir, *args, **kwargs):
        summary = kb_dir / "wiki" / "summaries" / f"{doc_name}.md"
        summary.write_text(f"# Note\n\n{remaining.pop(0)}\n", encoding="utf-8")
        return True

    monkeypatch.setattr("openkb.agent.compiler.compile_short_doc", compile_short_doc)
    monkeypatch.setenv("LLM_API_KEY", "sk-test")


def test_a_changed_document_added_again(indexed_kb, monkeypatch, tmp_path_factory):
    note = tmp_path_factory.mktemp("docs") / "note.md"
    note.write_text(f"# Note\n\nThe code is {WORD}.\n", encoding="utf-8")
    _compiler_that_writes(monkeypatch, f"About {WORD}.", "About nothing.")
    _openkb(indexed_kb, "add", str(note))
    assert _index_has_word(indexed_kb)

    note.write_text("# Note\n\nThe code was taken out.\n", encoding="utf-8")
    _openkb(indexed_kb, "add", str(note))

    assert not _index_has_word(indexed_kb)


def test_a_page_deleted_through_the_api(indexed_kb, monkeypatch):
    page = indexed_kb / "wiki" / "concepts" / "secret.md"
    page.write_text(f"# Secret\n\nThe code is {WORD}.\n", encoding="utf-8")
    assert _index_has_word(indexed_kb)
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: indexed_kb)

    response = TestClient(create_app(), base_url="http://localhost").post(
        "/api/v1/page/delete",
        headers={"Authorization": "Bearer secret"},
        json={"kb": "test-kb", "path": "concepts/secret"},
    )

    assert response.status_code == 200, response.text
    assert not page.exists()
    assert not _index_has_word(indexed_kb)


def test_a_recompiled_document(indexed_kb, monkeypatch):
    entry = {"name": "note.md", "doc_name": "note", "type": "md"}
    (indexed_kb / ".openkb" / "hashes.json").write_text(json.dumps({"h": entry}), encoding="utf-8")
    (indexed_kb / "wiki" / "sources" / "note.md").write_text("Text.\n", encoding="utf-8")
    summary = indexed_kb / "wiki" / "summaries" / "note.md"
    summary.write_text(f"# Note\n\nThe code is {WORD}.\n", encoding="utf-8")
    assert _index_has_word(indexed_kb)
    _compiler_that_writes(monkeypatch, "About nothing.")

    _openkb(indexed_kb, "recompile", "note")

    assert WORD not in summary.read_text(encoding="utf-8")
    assert not _index_has_word(indexed_kb)
