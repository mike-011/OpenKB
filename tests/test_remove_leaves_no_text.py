"""After ``openkb remove`` no file of the KB holds the removed text (#780)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pymupdf
import pytest
from click.testing import CliRunner

from openkb import fts
from openkb.cli import cli

# Its first letter is in no other word: the FTS index stores it whole.
WORD = "zyqorvantex"


def _files_with_word(kb_dir: Path) -> list[str]:
    """The files that hold WORD in their raw bytes, as UTF-8 or UTF-16."""
    needles = [WORD.encode(codec) for codec in ("utf-8", "utf-16-le", "utf-16-be")]
    return sorted(
        path.relative_to(kb_dir).as_posix()
        for path in kb_dir.rglob("*")
        if path.is_file() and any(n in path.read_bytes().lower() for n in needles)
    )


def _page(path: Path, text: str, *, source: str | None = None) -> None:
    head = f"---\nsources: [summaries/{source}.md]\n---\n" if source else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{head}{text}\n", encoding="utf-8")


def _seed(kb_dir: Path, *, secret_meta: dict, keep_meta_name: str = "keep.md") -> None:
    """A document to remove, ``secret``, next to one that stays."""
    entries = {
        "h_secret": {"name": "secret.md", "doc_name": "secret", "type": "md", **secret_meta},
        "h_keep": {"name": keep_meta_name, "doc_name": "keep", "type": "md"},
    }
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps(entries), encoding="utf-8")
    wiki = kb_dir / "wiki"
    _page(wiki / "summaries" / "keep.md", "# Keep\n\nAn ordinary document that stays.")
    _page(wiki / "summaries" / "secret.md", f"# Secret\n\nThe code is {WORD}.")
    _page(wiki / "concepts" / "only.md", f"# Only\n\n{WORD}", source="secret")
    _page(wiki / "index.md", "## Documents\n- [[summaries/secret]] (short)\n")


def _remove(kb_dir: Path, name: str = "secret.md"):
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "remove", name, "--yes"])
    assert result.exit_code == 0, result.output
    return result


@pytest.fixture
def short_doc(kb_dir):
    _seed(kb_dir, secret_meta={})
    _page(kb_dir / "wiki" / "sources" / "secret.md", f"The full text with {WORD}.")
    for number in range(30):
        _page(kb_dir / "wiki" / "summaries" / f"other-{number}.md", f"Other page {number}.")
    fts.rebuild_index(kb_dir)
    assert ".openkb/fts.db" in _files_with_word(kb_dir)
    return kb_dir


def test_remove_clears_the_search_index(short_doc):
    _remove(short_doc)

    assert _files_with_word(short_doc) == []
    assert fts.search(short_doc, "ordinary document")


def test_remove_clears_text_that_an_earlier_sync_left_in_the_index(short_doc):
    # A page that was rewritten before the remove: only the old bytes have WORD.
    con = sqlite3.connect(fts.fts_db_path(short_doc))
    con.execute("PRAGMA secure_delete=OFF")
    con.execute("DELETE FROM fts WHERE instr(content, ?)", (WORD,))
    con.execute("DELETE FROM files")
    con.commit()
    con.close()

    _remove(short_doc)

    assert _files_with_word(short_doc) == []


def test_a_search_after_an_edit_overwrites_the_old_page_text(short_doc):
    page = short_doc / "wiki" / "sources" / "secret.md"
    page.write_text("Rewritten.\n", encoding="utf-8")

    con = fts._connect(fts.fts_db_path(short_doc))
    try:
        assert con.execute("PRAGMA secure_delete").fetchone()[0] == 1
    finally:
        con.close()


def test_remove_says_so_when_the_index_cannot_be_cleared(short_doc):
    reader = sqlite3.connect(fts.fts_db_path(short_doc))
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM files").fetchone()
    try:
        result = _remove(short_doc)
    finally:
        reader.close()

    assert "Could not clear .openkb/fts.db" in result.output


def test_remove_of_a_long_pdf_clears_the_pageindex_files(kb_dir, monkeypatch):
    from openkb.indexer import PageIndexClient

    async def build_index_of(*_args, **_kwargs):
        return {}

    def build_index(parsed, **_kwargs):
        text = " ".join(node.content for node in parsed.nodes)
        node = {"title": text[:80], "node_id": "0000", "summary": text, "nodes": []}
        return {"structure": [node], "doc_description": text[:80]}

    monkeypatch.setattr("pageindex.backend.local.build_index", build_index)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    pdf = kb_dir / "raw" / "secret.pdf"
    with pymupdf.open() as doc:
        for number in range(3):
            doc.new_page().insert_text((72, 72), f"Page {number}: {WORD}. " * 3)
        doc.save(pdf)
    openkb_dir = kb_dir / ".openkb"
    client = PageIndexClient(model="gpt-4o-mini", storage_path=str(openkb_dir))
    doc_id = client.collection().add(str(pdf))
    client._backend._storage.close()
    meta = {
        "name": "secret.pdf",
        "type": "long_pdf",
        "doc_id": doc_id,
        "raw_path": "raw/secret.pdf",
    }
    _seed(kb_dir, secret_meta=meta)
    pages = [{"page": 1, "content": WORD}]
    (kb_dir / "wiki" / "sources" / "secret.json").write_text(json.dumps(pages), encoding="utf-8")
    fts.rebuild_index(kb_dir)
    assert ".openkb/pageindex.db" in _files_with_word(kb_dir)

    _remove(kb_dir, "secret.pdf")

    assert _files_with_word(kb_dir) == []
