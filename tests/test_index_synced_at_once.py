"""The search index follows a delete, a re-add and a recompile at once (#794)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from openkb import fts
from openkb.api import create_app
from openkb.cli import cli

# Its first letter is in no other word: the FTS index stores it whole.
WORD = "zyqorvantex"


def _index_has_word(kb_dir: Path) -> bool:
    """Look at the bytes of the index as they are, without a search before."""
    files = sorted((kb_dir / ".openkb").glob("fts.db*"))
    return any(WORD.encode() in path.read_bytes().lower() for path in files)


def _secret_concept(kb_dir: Path) -> Path:
    page = kb_dir / "wiki" / "concepts" / "secret.md"
    page.write_text(f"# Secret\n\nThe code is {WORD}.\n", encoding="utf-8")
    (kb_dir / "wiki" / "summaries" / "other.md").write_text("Another page.\n", encoding="utf-8")
    fts.rebuild_index(kb_dir)
    assert _index_has_word(kb_dir)
    return page


def _api(monkeypatch, kb_dir: Path, method: str, url: str, body: dict):
    monkeypatch.setenv("OPENKB_API_TOKEN", "secret")
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setattr("openkb.api_helpers.resolve_kb_alias", lambda kb: kb_dir)
    client = TestClient(create_app(), base_url="http://localhost")
    response = client.request(
        method, url, headers={"Authorization": "Bearer secret"}, json={"kb": "test-kb", **body}
    )
    assert response.status_code == 200, response.text
    return response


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


def _compiled_note(kb_dir: Path) -> None:
    entry = {"name": "note.md", "doc_name": "note", "type": "md"}
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps({"h": entry}), encoding="utf-8")
    (kb_dir / "wiki" / "sources" / "note.md").write_text("Text.\n", encoding="utf-8")
    summary = kb_dir / "wiki" / "summaries" / "note.md"
    summary.write_text(f"# Note\n\nThe code is {WORD}.\n", encoding="utf-8")
    fts.rebuild_index(kb_dir)
    assert _index_has_word(kb_dir)


def test_a_page_delete(kb_dir, monkeypatch):
    _secret_concept(kb_dir)

    _api(monkeypatch, kb_dir, "POST", "/api/v1/page/delete", {"path": "concepts/secret"})

    assert not _index_has_word(kb_dir)


def test_a_page_edit(kb_dir, monkeypatch):
    _secret_concept(kb_dir)
    body = {"path": "concepts/secret", "content": "Rewritten."}

    _api(monkeypatch, kb_dir, "PUT", "/api/v1/page", body)

    assert not _index_has_word(kb_dir)


def test_a_changed_document_added_again(kb_dir, monkeypatch, tmp_path_factory):
    note = tmp_path_factory.mktemp("docs") / "note.md"
    note.write_text(f"# Note\n\nThe code is {WORD}.\n", encoding="utf-8")
    _compiler_that_writes(monkeypatch, f"About {WORD}.", "About nothing.")
    _openkb(kb_dir, "add", str(note))
    fts.rebuild_index(kb_dir)
    assert _index_has_word(kb_dir)

    note.write_text("# Note\n\nThe code was taken out.\n", encoding="utf-8")
    _openkb(kb_dir, "add", str(note))

    assert not _index_has_word(kb_dir)


def test_a_recompile(kb_dir, monkeypatch):
    _compiled_note(kb_dir)
    _compiler_that_writes(monkeypatch, "About nothing.")

    _openkb(kb_dir, "recompile", "note")

    assert not _index_has_word(kb_dir)


def test_a_recompile_through_the_api(kb_dir, monkeypatch):
    _compiled_note(kb_dir)
    _compiler_that_writes(monkeypatch, "About nothing.")

    _api(monkeypatch, kb_dir, "POST", "/api/v1/recompile", {"doc_name": "note", "stream": False})

    assert not _index_has_word(kb_dir)


def test_no_index_is_made_where_there_is_none(kb_dir, monkeypatch):
    page = kb_dir / "wiki" / "concepts" / "secret.md"
    page.write_text("# Secret\n", encoding="utf-8")

    _api(monkeypatch, kb_dir, "POST", "/api/v1/page/delete", {"path": "concepts/secret"})

    assert not fts.fts_db_path(kb_dir).exists()


@pytest.mark.parametrize("fault", ["busy", "damaged"])
def test_a_failed_sync_does_not_fail_the_delete(kb_dir, monkeypatch, fault):
    page = _secret_concept(kb_dir)
    reader = None
    if fault == "busy":
        reader = sqlite3.connect(fts.fts_db_path(kb_dir))
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM files").fetchone()
    else:
        fts.fts_db_path(kb_dir).write_bytes(b"not a database" * 100)

    try:
        _api(monkeypatch, kb_dir, "POST", "/api/v1/page/delete", {"path": "concepts/secret"})
    finally:
        if reader:
            reader.close()

    assert not page.exists()
    if fault == "busy":
        # The next search repairs the index.
        assert fts.search(kb_dir, WORD) == []
        assert not _index_has_word(kb_dir)
