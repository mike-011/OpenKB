"""Leave no text on disk of a document that is not in the KB any more.

What ``openkb remove`` leaves in the SQLite files is overwritten (#780), and
the copies that a killed add left in ``.openkb/files`` (#790) and the uploads
of a killed server (#794) are removed.

A deleted row stays in the bytes of its database until that space is written
again. ``VACUUM`` builds the file anew from the live rows only. The full-text
index needs ``optimize`` before that: a delete there only marks the words.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO

import click
import portalocker

from openkb import fts
from openkb.mutation import snapshot_paths
from openkb.state import HashRegistry

logger = logging.getLogger(__name__)

# The upload folders of this process, each with the lock file it holds open.
_OWNED: dict[Path, TextIO] = {}


def _owner_file(folder: Path) -> Path:
    return folder.with_name(folder.name + ".lock")


def _lock_owner_file(path: Path) -> TextIO:
    """Open and lock *path*, and make sure that it is still the file of that name.

    A clean-up may delete it between the two steps: a lock on a deleted file
    protects nothing, so it is made again.
    """
    while True:
        handle = path.open("a")
        portalocker.lock(handle, portalocker.LOCK_EX)  # only a clean-up can hold it
        try:
            if os.path.samestat(os.fstat(handle.fileno()), path.stat()):
                return handle
        except FileNotFoundError:
            pass
        handle.close()


def own_upload_folder(folder: Path) -> None:
    """Say that a request of this process uses *folder*, until it is released.

    Call it before the folder is made, so that no folder is ever without its
    owner. The operating system frees the lock when the process dies.
    """
    folder.parent.mkdir(parents=True, exist_ok=True)
    _OWNED[folder] = _lock_owner_file(_owner_file(folder))


def release_upload_folder(folder: Path) -> None:
    """Give up *folder*; does nothing for a folder that is not owned."""
    handle = _OWNED.pop(folder, None)
    if handle is None:
        return
    handle.close()
    if not folder.exists():
        _owner_file(folder).unlink(missing_ok=True)


def remove_abandoned_uploads(kb_dir: Path) -> list[str]:
    """Remove the upload folders that no running request owns, in any process.

    A lock file without a folder goes too, when nobody holds it.
    """
    staging = kb_dir / ".openkb" / "staging"
    found = [*staging.glob("upload-*"), *staging.glob("unsupported-*")]
    removed = []
    for folder in sorted({path.with_name(path.name.removesuffix(".lock")) for path in found}):
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            continue
        owner = _owner_file(folder)
        try:
            with owner.open("a") as handle:
                portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
                had_folder = folder.is_dir()
                if had_folder:
                    shutil.rmtree(folder, ignore_errors=True)
                # While it is locked, so that _lock_owner_file sees that it went.
                try:
                    owner.unlink()
                    unlinked = True
                except OSError:
                    unlinked = False  # Windows does not delete an open file
            if not unlinked:
                owner.unlink(missing_ok=True)
        except (OSError, portalocker.LockException):
            continue  # in use
        if had_folder:
            removed.append(folder.name)
    return removed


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
    except (OSError, sqlite3.Error):
        _warn(db_path.name)


class RemovalFailedError(Exception):
    """A step of a removal failed; the text says in what state the KB is."""


@contextmanager
def all_or_nothing(kb_dir: Path, name: str, wiki_paths: list[Path], raw: list[Path]):
    """Undo the changes to these paths when a step of the removal of ``name`` fails (#894).

    After a crash the next command undoes them, as for an add. What was deleted
    from PageIndex does not come back; removing the document again finishes that.
    """
    # The writers replace or delete these, so a hard link is a safe backup: it
    # takes no space, for a removal that is to free a full disk. A raw file that
    # is a link, or is in a linked folder, may be outside of the KB: no backup.
    root = kb_dir.resolve() / "raw"
    linked = [*wiki_paths, *(path for path in raw if path.resolve() == root / path.name)]
    snapshot = snapshot_paths(
        kb_dir,
        [kb_dir / ".openkb" / "hashes.json", kb_dir / "wiki" / "log.md", *linked],
        operation="remove",
        details={"name": name},
        hardlink_dirs=set(linked),
    )
    try:
        yield
        snapshot.mark_committed()
    except BaseException as exc:
        state = "Nothing was removed."
        if snapshot.rollback_best_effort() is None:
            snapshot.discard_best_effort()
            sync_search_index(kb_dir)
        else:
            state = "The next command restores what was removed already."
        if not isinstance(exc, Exception):
            raise
        reason = f"{type(exc).__name__}: {exc}"
        raise RemovalFailedError(f"Could not remove {name}: {reason}. {state}") from exc
    snapshot.discard_best_effort()


def sync_search_index(kb_dir: Path) -> None:
    """Bring an existing index up to date, so old text leaves it at once (#794).

    Call it after a change of the wiki, with the KB lock held. It never raises:
    the change is done, and the next search syncs the index again.
    """
    if not fts.fts_db_path(kb_dir).exists():
        return
    try:
        fts.ensure_index(kb_dir)
    except Exception:
        logger.warning(
            "Could not update the search index; the next search does it. "
            "Until then .openkb/fts.db holds the old text."
        )
        logger.debug("Sync of the search index failed", exc_info=True)


def _is_doc_id(name: str) -> bool:
    try:
        return str(uuid.UUID(name)) == name
    except ValueError:
        return False


def _known_doc_ids(openkb_dir: Path) -> set[str]:
    """The documents of the registry and of ``pageindex.db``."""
    entries = HashRegistry(openkb_dir / "hashes.json").all_entries()
    known = {meta["doc_id"] for meta in entries.values() if meta.get("doc_id")}
    db_path = openkb_dir / "pageindex.db"
    if db_path.exists():
        con = sqlite3.connect(db_path)
        try:
            known.update(row[0] for row in con.execute("SELECT doc_id FROM documents"))
        finally:
            con.close()
    return known


def remove_orphaned_pageindex_files(kb_dir: Path, *, interrupted: bool) -> list[str]:
    """Remove the copies in ``.openkb/files`` that belong to no document.

    PageIndex 0.3 copies a PDF to ``files/<collection>/<doc_id>.pdf`` before it
    indexes it. An add that is killed meanwhile leaves the copy, and nothing
    else knows its name. Call it with the exclusive lock held and after the
    journals are recovered: then no add is running.

    Without ``pageindex.db`` nothing is removed, unless a journal was left
    (``interrupted``): rolling back the first long document removes the database.
    """
    openkb_dir = kb_dir / ".openkb"
    # Only names that PageIndex gives: a doc_id, with or without an ending.
    made = [p for p in (openkb_dir / "files").glob("*/*") if _is_doc_id(p.name.split(".")[0])]
    if not made or not (interrupted or (openkb_dir / "pageindex.db").exists()):
        return []
    try:
        known = _known_doc_ids(openkb_dir)
    except (OSError, ValueError, sqlite3.Error):
        logger.debug("Could not list the documents; %s is kept", openkb_dir, exc_info=True)
        return []
    removed = []
    for path in sorted(made):
        if path.name.split(".")[0] in known or path.is_symlink():
            continue
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
        removed.append(path.name)
    return removed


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
