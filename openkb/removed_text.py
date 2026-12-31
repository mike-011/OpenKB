"""Leave no text on disk of a document that is not in the KB any more.

What ``openkb remove`` leaves in the SQLite files is overwritten (#780), and
the copies that a killed add left in ``.openkb/files`` (#790) and the uploads
of a killed server (#794) are removed.

A deleted row stays in the bytes of its database until that space is written
again. ``VACUUM`` builds the file anew from the live rows only. The full-text
index needs ``optimize`` before that: a delete there only marks the words.
"""

from __future__ import annotations

import errno
import json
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
from openkb.log import append_log
from openkb.mutation import MutationSnapshot, snapshot_paths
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
    from openkb.page_languages import drop_stale_translations

    drop_stale_translations(kb_dir)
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
    """A removal failed; the text says in what state the KB is."""

    def __init__(self, name: str, cause: BaseException | str, state: str, *, no_space=False):
        reason = cause if isinstance(cause, str) else f"{type(cause).__name__}: {cause}"
        super().__init__(f"Could not remove {name}: {reason}. {state}")
        self.no_space = no_space  # undone, and it may work without a backup
        # Our own reason and no exception: safe to show to a client of the API.
        self.is_refusal = isinstance(cause, str)


NOTHING_REMOVED = "Nothing was removed."
# Kept free for the rollback and the commit, which write a few small files.
_SPARE_BYTES = 1024 * 1024


def refuse_linked_wiki(kb_dir: Path, name: str) -> None:
    """Stop when a part of the KB that is rewritten is a link to another place.

    A rollback never writes outside of the KB. ``add`` stops there as well, also
    for ``index.md``: its writer would put a file in the place of the link.
    ``log.md`` may be a link: it is only appended to, after the removal.
    """
    wiki = ["", "/summaries", "/sources", "/sources/images", "/concepts", "/entities", "/index.md"]
    for part in [".openkb", *(f"wiki{path}" for path in wiki)]:
        if not (kb_dir / part).resolve().is_relative_to(kb_dir.resolve()):
            cause = f"{part} is a link to a place outside of the knowledge base"
            raise RemovalFailedError(name, cause, NOTHING_REMOVED)


def _shown(path: Path, kb_dir: Path) -> str:
    """*path* without the folder of the knowledge base, which an API client must not see."""
    return path.relative_to(kb_dir).as_posix() if path.is_relative_to(kb_dir) else str(path)


_FOLDERS = ("raw", "wiki/summaries", "wiki/sources")


def refuse_other_places(
    kb_dir: Path, name: str, paths: list[Path], folders: tuple[str, ...] = _FOLDERS
) -> None:
    """Stop when a file to delete is none of the document.

    The paths come from the registry, and that can come from somebody else (#1093). A link
    in ``raw/`` is fine: only the link is deleted. ``raw/`` itself can be a link too, but
    not a folder in ``.openkb``: no user puts one there (#1111).
    """
    roots = [(kb_dir / folder).resolve() for folder in folders]
    stored = kb_dir / ".openkb" / "files"
    for path in paths:
        parent = path.parent.resolve()
        if path.is_relative_to(stored):
            own = parent.parent == kb_dir.resolve() / ".openkb" / "files"
        else:
            own = any(parent.is_relative_to(root) for root in roots)
        if path.name in ("", "..") or not own:
            cause = f"{_shown(path, kb_dir)} is in none of the folders with files of documents"
            # Name only what is a link: a folder behind it holds files of the user.
            if link := next(
                (p for p in (stored, stored / path.parent.name) if p.is_symlink()), None
            ):
                cause = (
                    f"{_shown(link, kb_dir)} is a link to another place. Delete only this "
                    "link, not the folder it leads to, and remove the document again"
                )
            raise RemovalFailedError(name, cause, NOTHING_REMOVED)


def delete_path(path: Path) -> None:
    """Delete a file or folder; of a link only the link, not its target."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def finish_removal(kb_dir: Path, name: str, late: list[Path]) -> None:
    """Do what comes after the commit: delete ``late`` and write the line in ``log.md``."""
    for path in late:
        try:
            delete_path(path)
        except OSError as exc:
            click.echo(f"  [WARN] The document is removed, but {path} is still there: {exc}")
    try:
        append_log(kb_dir / "wiki", "remove", name)
    except OSError as exc:
        click.echo(f"  [WARN] The document is removed, but wiki/log.md has no entry: {exc}")


def note_finish(snapshot: MutationSnapshot, kb_dir: Path, late: list[Path]) -> None:
    """Say in the journal what ``finish_removal`` has to do, for the case of a crash (#913)."""
    log = kb_dir / "wiki" / "log.md"
    snapshot.details["finish"] = {
        "late": {
            path.relative_to(kb_dir).as_posix(): os.readlink(path) if path.is_symlink() else None
            for path in late
        },
        # Tells the same file or link from a new one with its name.
        "changed": {
            path.relative_to(kb_dir).as_posix(): path.lstat().st_mtime_ns
            for path in late
            if os.path.lexists(path)
        },
        "log_size": log.stat().st_size if log.exists() else 0,
    }


def finish_after_crash(snapshot: MutationSnapshot) -> list[str]:
    """Finish a removal that was stopped after its commit; it never raises.

    Only a link that is still the same is deleted, not one that the user made again.
    What lies in a linked folder may be outside of the KB, and no journal may delete
    there (#613): it is named.
    """
    finish, name = snapshot.details.get("finish"), str(snapshot.details.get("name"))
    if not finish:
        return []
    messages = []
    try:
        for rel, link in finish["late"].items():
            path = snapshot.kb_dir / rel
            if not os.path.lexists(path):
                continue
            same = path.lstat().st_mtime_ns == finish.get("changed", {}).get(rel)
            inside = path.parent.resolve().is_relative_to(snapshot.kb_dir)
            if same and inside and path.is_symlink() and os.readlink(path) == link:
                path.unlink()
            elif same:
                messages.append(f"{name} is removed, but {rel} is still there: delete it.")
            else:
                messages.append(
                    f"{name} is removed, but there is a file {rel}. Look at it first: "
                    "it can be a new one. Delete it if it is the removed one."
                )
        log = snapshot.kb_dir / "wiki" / "log.md"
        written = log.read_bytes()[finish["log_size"] :] if log.exists() else b""
        if b"] remove | " not in written:
            append_log(log.parent, "remove", name)
        messages.append(f"Finished the stopped removal of {name}.")
    except Exception as exc:
        messages.append(f"{name} is removed, but the last steps failed: {exc}")
    return messages


def without_backup(paths: list[Path], kb_dir: Path) -> list[Path]:
    """The paths that are a link or lie in a linked folder: they may be outside of the KB."""
    root = kb_dir.resolve()
    return [path for path in paths if path.resolve() != root / path.relative_to(kb_dir)]


def _is_committed(journal: Path) -> bool:
    try:
        return json.loads(journal.read_text(encoding="utf-8")).get("status") == "committed"
    except (OSError, ValueError):
        return False


@contextmanager
def all_or_nothing(kb_dir: Path, name: str, paths: list[Path], late: list[Path]):
    """Undo the changes to these paths when a step of the removal of ``name`` fails (#894).

    After a crash the next command undoes them, as for an add. All writers of
    these paths replace or delete files, so hard links are a safe backup. They
    take almost no space; the user may be removing a document to free some.

    After the commit it does ``finish_removal``, if the caller called
    ``note_finish`` with the snapshot. The journal goes last, so the next command
    can finish what a crash stops.
    """
    staging, journals = kb_dir / ".openkb" / "staging", kb_dir / ".openkb" / "journal"
    # remove_stale_staging deletes a folder of this name after a crash.
    spare = staging / f"rollback-spare-{uuid.uuid4().hex}"
    old_journals = set(journals.glob("*.json"))
    snapshot = None
    try:
        spare.mkdir(parents=True)
        (spare / "spare").write_bytes(b"\0" * _SPARE_BYTES)
        snapshot = snapshot_paths(
            kb_dir, paths, operation="remove", details={"name": name}, hardlink_dirs=set(paths)
        )
        yield snapshot
        shutil.rmtree(spare, ignore_errors=True)
        snapshot.mark_committed()
    except BaseException as exc:
        shutil.rmtree(spare, ignore_errors=True)
        # The last step of the commit can fail when the journal is in place already.
        if snapshot is None or not _is_committed(snapshot.journal_path):
            if snapshot is None:
                undone = old_journals >= set(journals.glob("*.json"))
            elif undone := snapshot.rollback_best_effort() is None:
                snapshot.discard_best_effort()
                sync_search_index(kb_dir)
            if not isinstance(exc, Exception):
                raise
            changed = snapshot is not None and not undone
            state = "The next command restores what was removed already."
            no_space = isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT)
            raise RemovalFailedError(
                name, exc, state if changed else NOTHING_REMOVED, no_space=no_space and undone
            ) from exc
        if not isinstance(exc, Exception):
            raise
        logger.warning("The removal of %s is done, but its journal: %s", name, exc)
    if "finish" in snapshot.details:
        finish_removal(kb_dir, name, late)
    snapshot.discard_best_effort()


def sync_search_index(kb_dir: Path) -> None:
    """Bring an existing index up to date, so old text leaves it at once (#794).

    Call it after a change of the wiki, with the KB lock held. It never raises:
    the change is done, and the next search syncs the index again.
    """
    from openkb.page_languages import drop_stale_translations

    drop_stale_translations(kb_dir)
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
