"""The next lock for writing clears what a killed ``openkb add`` left (#790)."""

from __future__ import annotations

import json
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from openkb.locks import kb_ingest_lock

pytestmark = pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")

WORD = "zyqorvantex"

# Run in a process of its own: ``openkb add`` that is killed hard at a given step.
_KILLED_ADD = """
import os, signal, sys

import openkb.indexer

openkb.indexer._check_model = lambda *args, **kwargs: None

def die(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)

kb, document, step = sys.argv[1:4]
if step == "indexing":
    import pageindex.backend.local
    pageindex.backend.local.build_index = die
else:
    import openkb.cli
    openkb.cli.publish_staged_tree = die
from openkb.cli import cli
cli(["--kb-dir", kb, "add", document])
"""


def _killed_add(kb_dir: Path, document: Path, step: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _KILLED_ADD, str(kb_dir), str(document), step],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == -signal.SIGKILL, result.stdout + result.stderr


def _next_writer(kb_dir: Path) -> None:
    with kb_ingest_lock(kb_dir / ".openkb"):
        pass


def _left(kb_dir: Path, folder: str) -> list[str]:
    root = kb_dir / ".openkb" / folder
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def test_killed_after_the_conversion(kb_dir, tmp_path_factory):
    note = tmp_path_factory.mktemp("docs") / "note.md"
    note.write_text(f"# Note\n\nThe code is {WORD}.\n", encoding="utf-8")
    _killed_add(kb_dir, note, "converted")
    assert any(name.endswith("note.md") for name in _left(kb_dir, "staging"))

    _next_writer(kb_dir)

    assert _left(kb_dir, "staging") == []


def test_killed_while_pageindex_indexes(kb_dir, tmp_path_factory, monkeypatch):
    pytest.importorskip("pageindex.backend.local")  # PageIndex 0.3 keeps a copy of the PDF
    import pymupdf

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    (kb_dir / ".openkb" / "config.yaml").write_text(
        "model: gpt-4o-mini\npageindex_threshold: 2\n", encoding="utf-8"
    )
    manual = tmp_path_factory.mktemp("docs") / "manual.pdf"
    with pymupdf.open() as doc:
        for number in range(3):
            doc.new_page().insert_text((72, 72), f"Page {number}: {WORD}")
        doc.save(manual)
    _killed_add(kb_dir, manual, "indexing")
    assert _left(kb_dir, "files")

    _next_writer(kb_dir)

    assert _left(kb_dir, "files") == []
    assert _left(kb_dir, "staging") == []


def test_the_folder_of_a_newer_pageindex_is_removed(kb_dir):
    # PageIndex 0.8 (#630) indexes into a temporary folder here.
    store = kb_dir / ".openkb" / "staging" / "pageindex-abc123" / "docs" / "pi-1"
    store.mkdir(parents=True)
    (store / "pages.json").write_text(json.dumps([{"markdown": WORD}]), encoding="utf-8")

    _next_writer(kb_dir)

    assert _left(kb_dir, "staging") == []


def _empty_database(openkb_dir: Path) -> None:
    con = sqlite3.connect(openkb_dir / "pageindex.db")
    con.execute("CREATE TABLE documents (doc_id TEXT PRIMARY KEY)")
    con.commit()
    con.close()


def test_the_files_of_known_documents_stay(kb_dir):
    openkb_dir = kb_dir / ".openkb"
    registered = "0b1f7a52-5f0e-4a53-9d55-3f8f1a0c2b11"
    orphan = "5c9e2d10-77aa-4b3c-8f21-9d0e6a4b1c22"
    entry = {"name": "a.pdf", "doc_name": "a", "type": "long_pdf", "doc_id": registered}
    (openkb_dir / "hashes.json").write_text(json.dumps({"h": entry}), encoding="utf-8")
    files = openkb_dir / "files" / "default"
    for name in (f"{registered}.pdf", f"{orphan}.pdf", f"{orphan}/images/p1.png", "own-note.txt"):
        (files / name).parent.mkdir(parents=True, exist_ok=True)
        (files / name).write_bytes(b"x")

    _next_writer(kb_dir)

    # No database and no interrupted add: nothing tells which copy is an orphan.
    assert len(_left(kb_dir, "files")) == 4
    _empty_database(openkb_dir)

    _next_writer(kb_dir)

    assert _left(kb_dir, "files") == [f"default/{registered}.pdf", "default/own-note.txt"]


def test_nothing_is_removed_when_the_database_cannot_be_read(kb_dir):
    openkb_dir = kb_dir / ".openkb"
    orphan = openkb_dir / "files" / "default" / "5c9e2d10-77aa-4b3c-8f21-9d0e6a4b1c22.pdf"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"x")
    (openkb_dir / "pageindex.db").write_bytes(b"not a database" * 100)

    _next_writer(kb_dir)

    assert orphan.exists()
