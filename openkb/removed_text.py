"""Overwrite what ``openkb remove`` leaves in the SQLite files of a KB (#780).

A deleted row stays in the bytes of its database until that space is written
again. ``VACUUM`` builds the file anew from the live rows only. The full-text
index needs ``optimize`` before that: a delete there only marks the words.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import click

from openkb import fts

logger = logging.getLogger(__name__)


def _warn(name: str) -> None:
    click.echo(
        f"  [WARN] Could not clear .openkb/{name}: text of the removed document may still be "
        "readable in it. Stop other OpenKB CE processes of this knowledge base and delete "
        f"{'the file, it is built again' if name == 'fts.db' else 'its free space with VACUUM'}."
    )
    logger.debug("Could not clear %s", name, exc_info=True)


def purge_search_index(kb_dir: Path) -> None:
    """Take removed pages out of the search index, also out of its bytes."""
    db_path = fts.fts_db_path(kb_dir)
    if not db_path.exists():
        return
    try:
        con = fts._connect(db_path)
        try:
            fts._sync(con, kb_dir / "wiki")
            con.execute("INSERT INTO fts(fts) VALUES('optimize')")
            con.commit()
            con.execute("VACUUM")
        finally:
            con.close()
    except sqlite3.Error:
        _warn(db_path.name)


def scrub_pageindex_db(openkb_dir: Path, doc_id: str | None) -> None:
    """Leave no bytes of the document ``doc_id`` in ``pageindex.db`` and its log."""
    db_path = openkb_dir / "pageindex.db"
    if not db_path.exists():
        return
    try:
        con = sqlite3.connect(db_path, isolation_level=None)
        try:
            con.execute("PRAGMA secure_delete=ON")
            # The pinned PageIndex has deleted the row already; a newer one leaves it.
            con.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
            con.execute("VACUUM")
            # The write-ahead log still has the old pages; empty it.
            if con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise sqlite3.OperationalError("the database is in use")
        finally:
            con.close()
    except sqlite3.Error:
        _warn(db_path.name)
