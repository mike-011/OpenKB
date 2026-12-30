"""Transactional helpers for KB mutation paths."""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from openkb.locks import _fsync_directory, _target_mode, atomic_write_json
from openkb.restore_names import restore_path, restore_paths
from openkb.state import HashRegistry

logger = logging.getLogger(__name__)

# Cap how many times recover_pending_journals retries an active journal whose
# rollback keeps failing. Without a cap, a deterministically-failing rollback
# (e.g. persistent ENOSPC) is retried on every lock acquisition forever,
# re-doing the failed work and never releasing the backup dir + journal.
MAX_ROLLBACK_ATTEMPTS = 5


def _apply_mode(path: Path, mode: int) -> None:
    """Set ``path``'s permission bits (no-op where ``os.chmod`` is absent)."""
    if hasattr(os, "chmod"):
        os.chmod(path, mode)


def _fsync_file(path: Path) -> None:
    """Best-effort fsync of a file's data, for durability after a rename.

    Opens read+write so ``FlushFileBuffers`` works on Windows (a read-only
    handle can be denied). Best-effort: a failure here only weakens durability
    of already-written bytes (the OS write-back still flushes them); it must
    not fail the publish.
    """
    try:
        with open(path, "r+b") as fh:
            os.fsync(fh.fileno())
    except OSError:
        pass


def _hardlink_or_copy(src: str, dst: str) -> None:
    """``copytree`` copy_function that hardlinks (O(1), shares the inode).

    Only for what the caller of :func:`snapshot_paths` has marked as safe: the
    backup keeps the old inode while the live tree gets new ones. Falls back to
    a real copy on any error: which one a file system without hard links gives
    differs (#913). If the copy also fails it surfaces the real error. A symlink
    stays a symlink with the same text.
    """
    if os.path.islink(src):
        os.symlink(os.readlink(src), dst)
        return
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _rename_or_copy(src: Path, dest: Path) -> None:
    """Put ``src`` in the place of ``dest``, also when ``dest`` is in another mount."""
    try:
        os.replace(src, dest)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        if src.is_symlink():
            dest.unlink(missing_ok=True)
            os.symlink(os.readlink(src), dest)
        else:
            _copy_file_atomic(src, dest)


def _copy_file_atomic(src: Path, dest: Path) -> None:
    """Stream ``src`` to ``dest`` through a temp file, then atomically replace.

    Streams (never buffers the whole file) so copying a large raw PDF does
    not spike peak memory. The temp-file + ``os.replace`` means a torn
    intermediate state can never be observed at ``dest``. Used by snapshot
    backup creation, rollback restore, and the cross-filesystem fallback of
    :func:`_publish_staged_file` — so every byte copy in this module shares
    one atomic, streaming, durable semantic: the parent directory is fsynced
    and the result carries the umask mode (not ``mkstemp``'s 0600).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Capture the destination mode before the temp file shadows it: a brand-
    # new file gets the process umask mode (0o666 & ~umask), an existing file
    # keeps its current mode — the same rule ``atomic_write_bytes`` applies.
    mode = _target_mode(dest)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp_path, dest)
        _apply_mode(dest, mode)
        _fsync_directory(dest.parent)
    finally:
        tmp_path.unlink(missing_ok=True)


def _publish_staged_file(src: Path, dest: Path) -> None:
    """Publish one staged file into its live-KB location.

    Staging sits on the same filesystem as ``raw/`` and ``wiki/sources/``, so
    an O(1) atomic ``os.replace`` (rename) is used instead of streaming the
    bytes — a full copy + fsync per published file was the old per-file cost.
    Only on ``EXDEV`` (staging and the live KB genuinely on different devices)
    does it fall back to :func:`_copy_file_atomic`. Both branches leave the
    result durable (file data + parent dir fsynced) and at the umask mode.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    mode = _target_mode(dest)
    try:
        os.replace(src, dest)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        _copy_file_atomic(src, dest)  # already fsyncs data + dir + sets mode
        return
    _apply_mode(dest, mode)
    # Parity with _copy_file_atomic: the renamed inode's data may still be in
    # the page cache. Without this, a crash right after publish can leave a
    # 0-byte / stale raw or source file that committed metadata points at,
    # even though the directory entry (fsynced below) survived.
    _fsync_file(dest)
    _fsync_directory(dest.parent)


def publish_new_file(src: Path, dest: Path) -> None:
    """Publish a staged file under a name that is still free (#712).

    Raises ``FileExistsError`` and leaves both files alone when something is at
    ``dest``. The check and the write are one step: users put files into
    ``raw/`` without any lock.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        _apply_mode(src, _target_mode(dest))
        os.link(src, dest)
    except FileExistsError:
        raise
    except OSError:
        # No hard links here (exFAT, some network drives, another device):
        # take the name with an empty file, then replace that one.
        dest.open("xb").close()
        try:
            _publish_staged_file(src, dest)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        src.unlink(missing_ok=True)  # still there after a copy to another device
        return
    src.unlink()
    _fsync_file(dest)
    _fsync_directory(dest.parent)


@dataclass
class MutationSnapshot:
    """Snapshot of final KB paths touched by a mutation attempt."""

    kb_dir: Path
    backup_dir: Path
    journal_path: Path
    operation: str
    details: dict = field(default_factory=dict)
    entries: dict[Path, Path | None] = field(default_factory=dict)
    attempts: int = 0
    # Dirs (and files) whose backup was hardlinked (in-process only; not persisted, so a
    # crash-rebuilt snapshot leaves this empty and rollback falls back to the
    # safe full-copy path). Drives O(touched) rollback via inode-diff restore.
    hardlinked_dirs: set[Path] = field(default_factory=set)
    # Files of the user that the last rollback left alone, see note_written().
    kept: list[Path] = field(default_factory=list)

    def _journal_data(self, status: str) -> dict:
        # Paths are stored relative to the KB folder (#613): a journal must
        # mean the same after the folder was copied or moved.
        return {
            "version": 2,
            "operation": self.operation,
            "status": status,
            "details": self.details,
            "attempts": self.attempts,
            "entries": [
                {
                    "target": target.relative_to(self.kb_dir).as_posix(),
                    "backup": (
                        backup.relative_to(self.kb_dir).as_posix() if backup is not None else None
                    ),
                }
                for target, backup in self.entries.items()
            ],
        }

    def write_journal(self, status: str) -> None:
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.journal_path, self._journal_data(status))

    def mark_committed(self) -> None:
        """Mark the journal committed without removing the backup.

        Call this the instant the mutation is durably applied (e.g. the
        registry write has landed) so a subsequent
        :func:`recover_pending_journals` discards the journal instead of
        rolling it back. This is the commit signal; :meth:`discard` is the
        post-commit cleanup that also removes the backup dir and journal
        file and must itself be best-effort — it runs *after* the commit
        point and its failure must never trigger a rollback.
        """
        self.write_journal("committed")

    def track_new(self, paths: list[Path]) -> None:
        """Register paths created *after* the snapshot for removal on rollback.

        Some artifacts get their final name only once the mutation runs — the
        PageIndex ``{doc_id}`` blob under ``.openkb/files`` is named by indexing,
        which happens after :func:`snapshot_paths`. Rather than eagerly
        snapshotting the whole append-only blob store up front (an ``os.link``
        per existing blob on *every* add — O(total blobs), not O(this doc)),
        the caller invokes this once the new artifacts exist. Each is recorded
        with no backup, so both :meth:`rollback` and a crash-recovery replay
        delete exactly the new paths and nothing else. The active journal is
        rewritten so a crash after the artifacts land but before commit still
        cleans them up. Paths already tracked are ignored; missing paths are a
        no-op (nothing was created).
        """
        changed = False
        for path in paths:
            target = path.resolve()
            if target not in self.entries:
                self.entries[target] = None
                changed = True
        if changed:
            self.write_journal("active")

    def note_written(self, path: Path, file_hash: str) -> None:
        """Say which content the mutation gives a file that the user may replace (#741).

        A rollback then deletes or restores the file only while it has this
        content. The checksum is part of the journal's ``details``, so this
        holds for the recovery after a crash too.
        """
        target = path.resolve()
        self.entries.setdefault(target, None)
        key = target.relative_to(self.kb_dir).as_posix()
        self.details.setdefault("written", {})[key] = file_hash
        self.write_journal("active")

    def _keep_foreign_file(self, target: Path, backup: Path | None) -> bool:
        """True when ``target`` is not the file that the mutation wrote."""
        written = {self.kb_dir / k: v for k, v in self.details.get("written", {}).items()}
        if target not in written or not os.path.lexists(target):
            return False
        content = None
        if target.is_file() and not target.is_symlink():
            content = HashRegistry.hash_file(target)
        if content == written[target]:
            return False
        # The old version itself is there when the mutation stopped before the write.
        if backup is None or content != HashRegistry.hash_file(backup):
            self.kept.append(target)
        return True

    def kept_note(self) -> str | None:
        """Name the files that the rollback left alone, without the path of the KB."""
        if not self.kept:
            return None
        names = ", ".join(path.relative_to(self.kb_dir).as_posix() for path in self.kept)
        return f"Changed by someone else during the {self.operation}, so it stays: {names}"

    def rollback(self) -> None:
        self.kept.clear()
        # Restore children before parents so directory deletes cannot remove
        # paths that still need to be restored from a more specific backup.
        for target, backup in sorted(
            self.entries.items(),
            key=lambda item: len(item[0].parts),
            reverse=True,
        ):
            if self._keep_foreign_file(target, backup):
                continue
            # A hardlinked dir backup supports an O(touched) inode-diff restore
            # (leave untouched shared-inode files, only touch changed ones) —
            # do NOT rmtree it first, which would discard those shared inodes.
            hardlinked = target.is_dir() and target in self.hardlinked_dirs
            is_real_dir = target.is_dir() and not target.is_symlink()
            if is_real_dir and backup is not None and backup.is_file():
                _restore_file_over_dir(backup, target)
                continue
            if hardlinked:
                if backup is not None and backup.is_dir():
                    _restore_hardlinked_dir(backup, target)
                else:
                    shutil.rmtree(target, ignore_errors=True)  # new dir, no backup
                continue
            # Non-hardlinked (file, or copied dir). The live path is replaced
            # only once the restored copy is complete (#605): a copy that
            # fails must not leave an empty place where the content was.
            if backup is None:
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    target.unlink(missing_ok=True)
                continue
            if target.is_file() and backup.is_file() and os.path.samefile(target, backup):
                continue  # a hard link: the file was not replaced
            target.parent.mkdir(parents=True, exist_ok=True)
            if backup.is_dir():
                _restore_dir_by_swap(backup, target, link=target in self.hardlinked_dirs)
            elif target in self.hardlinked_dirs and not target.is_dir():
                _restore_linked_file(backup, target)
            else:
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                _copy_file_atomic(backup, target)
        self.write_journal("rolled_back")

    def rollback_best_effort(self) -> Exception | None:
        try:
            self.rollback()
        except Exception as exc:
            logger.warning("Mutation rollback failed: %s", exc)
            return exc
        return None

    def discard(self) -> None:
        # Best-effort post-commit/post-rollback cleanup: callers have already
        # written a terminal status (mark_committed or rollback), so there is
        # nothing to re-write here — doing so would be dead work and would
        # silently downgrade a "rolled_back" journal to "committed" moments
        # before it is deleted.
        shutil.rmtree(self.backup_dir, ignore_errors=True)
        self.journal_path.unlink(missing_ok=True)

    def discard_best_effort(self) -> Exception | None:
        try:
            self.discard()
        except Exception as exc:
            logger.warning("Mutation journal cleanup failed: %s", exc)
            return exc
        return None


def _finish_stopped_swap(target: Path) -> None:
    """Repair what a killed :func:`_restore_dir_by_swap` left behind.

    ``restore-new-<tag>`` is a copy of the backup and can be made again.
    ``restore-old-<tag>`` was the live folder. Its swap is finished when the
    "new" folder of the same tag is gone (renamed to ``target``): then "old" is
    a leftover. When both are there and ``target`` is missing, "old" is the
    only copy of the live folder and goes back. In any doubt both stay, and
    only the next finished swap deletes them.
    """

    def new_of(old: Path) -> Path:
        return old.with_name(old.name.replace(".restore-old-", ".restore-new-"))

    olds = restore_paths(target, "old")
    stopped = [old for old in olds if new_of(old).exists()]
    if olds and not os.path.lexists(target):
        os.replace((stopped or olds)[0], target)
        _fsync_directory(target.parent)
        if not stopped:
            return
        del stopped[0]
    keep = {new_of(old) for old in stopped}
    for stale in [*restore_paths(target, "old"), *restore_paths(target, "new")]:
        if stale not in stopped and stale not in keep:
            shutil.rmtree(stale, ignore_errors=True)


def _restore_linked_file(backup: Path, target: Path) -> None:
    """Put ``target`` back as a hard link: that works on a full disk too (#894)."""
    fresh = restore_path(target, "new", uuid.uuid4().hex[:8])
    try:
        _hardlink_or_copy(str(backup), str(fresh))
        os.replace(fresh, target)
        _fsync_directory(target.parent)
    finally:
        fresh.unlink(missing_ok=True)


def _restore_dir_by_swap(backup: Path, target: Path, *, link: bool = False) -> None:
    """Replace ``target`` with a copy of ``backup``, complete or not at all.

    With ``link`` the files are hard links where that works, as in the backup.

    The copy is built next to ``target`` and renamed into place. If the copy
    fails (a full disk), ``target`` is left as it was. A process killed at any
    step leaves the live content in ``target`` or in ``restore-old-<tag>``;
    :func:`_finish_stopped_swap` repairs that before the next try. A folder that
    is a mount of its own cannot be renamed: its files are restored one by one.
    """
    tag = uuid.uuid4().hex[:8]
    fresh = restore_path(target, "new", tag)
    try:
        copy = _hardlink_or_copy if link else shutil.copy2
        shutil.copytree(backup, fresh, symlinks=True, copy_function=copy)
    except BaseException:
        shutil.rmtree(fresh, ignore_errors=True)
        raise
    if target.is_dir() and not target.is_symlink():
        old = restore_path(target, "old", tag)
        try:
            os.replace(target, old)
        except OSError as exc:
            if exc.errno != errno.EBUSY:
                raise
            shutil.rmtree(fresh, ignore_errors=True)
            _restore_hardlinked_dir(backup, target)
            return
        try:
            os.replace(fresh, target)
        except BaseException:
            os.replace(old, target)
            raise
    else:
        target.unlink(missing_ok=True)
        os.replace(fresh, target)
    _fsync_directory(target.parent)  # both renames are on disk before "old" goes
    for stale in [*restore_paths(target, "old"), *restore_paths(target, "new")]:
        shutil.rmtree(stale, ignore_errors=True)


def _restore_hardlinked_dir(backup: Path, target: Path) -> None:
    """O(touched) restore for a hardlinked directory backup.

    The backup was built with ``os.link``, so live files the mutation never
    touched still share the backup's inode — leave them. Only files the
    mutation changed need work: new files (no backup counterpart) are removed,
    modified files (atomic temp+replace → new inode) and deleted files are
    restored from the backup's pre-mutation bytes. This avoids recopying the
    whole tree on rollback — the cost that bit ``.openkb/files`` (the blob
    store) and large concept/entity trees on every failed add. If the backup
    holds copies, every file counts as modified and is copied again.

    The old files are put into a folder next to ``target`` first. If that
    fails, ``target`` is left as it was (#840). They are hard links to the
    backup, so a full disk does not stop the rollback; only where links do not
    work are they copies. Sharing the inode is safe for the same reason as in
    :func:`snapshot_paths`: every writer into these folders replaces the file.
    """

    def _file_key(path: Path) -> object:
        if path.is_symlink():
            return os.readlink(path)
        st = path.stat()
        return (st.st_dev, st.st_ino)

    def _files(folder: Path) -> list[Path]:
        """All files and links; what a link points to is not part of the folder."""
        return [p for p in folder.rglob("*") if p.is_symlink() or p.is_file()]

    backup_files = {p.relative_to(backup): p for p in _files(backup)}

    fresh = restore_path(target, "new", uuid.uuid4().hex[:8])
    try:
        # Pass 1: link the modified + deleted files; ``target`` is not touched.
        changed: list[Path] = []
        for rel, src in backup_files.items():
            dest = target / rel
            if not os.path.lexists(dest) or _file_key(dest) != _file_key(src):
                old_version = fresh / rel
                old_version.parent.mkdir(parents=True, exist_ok=True)
                _hardlink_or_copy(str(src), str(old_version))
                if not old_version.is_symlink():
                    _fsync_file(old_version)
                changed.append(rel)

        # Pass 2: every old version is there. Remove the new files, then rename the
        # old ones into place; files with a shared inode stay as they are.
        for live in _files(target):
            if live.relative_to(target) not in backup_files:
                live.unlink()
        for rel in changed:
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_dir() and not dest.is_symlink():
                shutil.rmtree(dest)  # a folder in the place of a page; its files are gone
            _rename_or_copy(fresh / rel, dest)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)

    # Pass 3: prune directories the mutation created that are now empty.
    if target.exists():
        folders = [p for p in target.rglob("*") if p.is_dir() and not p.is_symlink()]
        for d in sorted(folders, key=lambda p: len(p.parts), reverse=True):
            if not (backup / d.relative_to(target)).exists() and not any(d.iterdir()):
                d.rmdir()


def _restore_file_over_dir(backup: Path, target: Path) -> None:
    """Put the file ``backup`` where the folder ``target`` stands now (#840).

    The copy is built next to ``target`` first, and the folder is deleted only
    when the file is in its place. If a step fails, the folder is still there.
    This is a real copy, not a hard link: single files such as ``log.md`` are
    also written in place, and that would change the backup.
    """
    tag = uuid.uuid4().hex[:8]
    fresh = restore_path(target, "new", tag)
    old = restore_path(target, "old", tag)
    try:
        _copy_file_atomic(backup, fresh)
        os.replace(target, old)
        try:
            os.replace(fresh, target)
        except BaseException:
            os.replace(old, target)
            raise
    finally:
        fresh.unlink(missing_ok=True)
    _fsync_directory(target.parent)  # both renames are on disk before "old" goes
    shutil.rmtree(old, ignore_errors=True)


def _remove_restore_leftovers(snapshot: MutationSnapshot) -> None:
    """Delete ``restore-new-*`` and ``restore-old-*`` of an earlier, killed try.

    Call it only after a complete rollback: then every target has its old
    content, and nothing next to it is needed any more.
    """
    for target, backup in snapshot.entries.items():
        if backup is None:
            continue
        for kind in ("new", "old"):
            for stale in restore_paths(target, kind):
                if stale.is_dir() and not stale.is_symlink():
                    shutil.rmtree(stale, ignore_errors=True)
                else:
                    with contextlib.suppress(OSError):
                        stale.unlink()


def snapshot_paths(
    kb_dir: Path,
    paths: list[Path],
    *,
    operation: str,
    details: dict | None = None,
    hardlink_dirs: set[Path] | None = None,
) -> MutationSnapshot:
    """Snapshot final KB paths before a mutation starts.

    ``hardlink_dirs`` marks directories (or files) whose backup may be hardlinks instead
    of copies (O(1), no per-file byte copy). A directory is only safe to list
    here if every writer into it is either atomic temp+replace (new inode, so
    the hardlink backup keeps the old bytes) or append-only. This is the
    required caller contract for hardlinked dirs; any in-place writer into one
    of those trees would silently corrupt the backup and make rollback a no-op
    for that file.
    """
    kb_dir = kb_dir.resolve()
    hardlink_resolved = {p.resolve() for p in (hardlink_dirs or ())}
    journal_id = uuid.uuid4().hex
    backup_dir = kb_dir / ".openkb" / "staging" / f"rollback-{journal_id}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    snapshot = MutationSnapshot(
        kb_dir=kb_dir,
        backup_dir=backup_dir,
        journal_path=kb_dir / ".openkb" / "journal" / f"{journal_id}.json",
        operation=operation,
        details=details or {},
    )
    try:
        for path in paths:
            target = path.resolve()
            if target in snapshot.entries:
                continue
            if not target.exists():
                snapshot.entries[target] = None
                continue
            rel = target.relative_to(kb_dir)
            backup = backup_dir / rel
            backup.parent.mkdir(parents=True, exist_ok=True)
            if target.is_dir():
                linked = target in hardlink_resolved
                copy = _hardlink_or_copy if linked else shutil.copy2
                shutil.copytree(target, backup, symlinks=True, copy_function=copy)
                if linked:
                    snapshot.hardlinked_dirs.add(target)
            elif target in hardlink_resolved:
                _hardlink_or_copy(str(target), str(backup))
                snapshot.hardlinked_dirs.add(target)
            else:
                _copy_file_atomic(target, backup)
            snapshot.entries[target] = backup
        # The active journal is the recovery signal: once this exists, a future
        # process can restore every recorded target even if the current one exits.
        snapshot.write_journal("active")
    except Exception:
        # Nothing is changed yet, so both can go. The journal may be there: its
        # file is in place when the last step of the write fails. It goes first,
        # because an active journal without its backup makes the next command
        # delete what it cannot restore (#904). If a step fails, the backup stays;
        # remove_stale_staging deletes it once no journal names it.
        with contextlib.suppress(OSError):
            if snapshot.journal_path.exists():
                snapshot.journal_path.unlink()
                _fsync_directory(snapshot.journal_path.parent)
            shutil.rmtree(backup_dir, ignore_errors=True)
        raise
    return snapshot


class JournalOutsideKbError(ValueError):
    """A journal names a path that is not inside the KB it was found in."""


def _path_in_kb(raw: str, kb_dir: Path, old_kb_dir: Path | None, below: Path) -> Path:
    """Map a journal path into ``kb_dir`` and require it to lie under ``below``.

    Journals of version 1 hold absolute paths under the folder the KB had when
    the journal was written (``old_kb_dir``); they are mapped into the current
    folder. Symlinked parent folders are followed before the check.
    """
    path = Path(raw)
    if path.is_absolute():
        if old_kb_dir is None or not path.is_relative_to(old_kb_dir):
            raise JournalOutsideKbError(f"path outside the knowledge base: {raw}")
        path = path.relative_to(old_kb_dir)
    located = kb_dir / path
    if ".." in path.parts or not located.parent.resolve().is_relative_to(below):
        raise JournalOutsideKbError(f"path outside the knowledge base: {raw}")
    return located.parent.resolve() / located.name


def _snapshot_from_journal(path: Path, data: dict, kb_dir: Path) -> MutationSnapshot:
    """Rebuild a snapshot for the KB the journal was found in (#613).

    Every path is taken relative to ``kb_dir``, never from where the journal
    says the KB was: a rollback must not touch another folder.
    """
    kb_dir = kb_dir.resolve()
    old_kb_dir = Path(data["kb_dir"]) if data.get("kb_dir") else None
    staging = kb_dir / ".openkb" / "staging"
    snapshot = MutationSnapshot(
        kb_dir=kb_dir,
        backup_dir=staging / f"rollback-{path.stem}",
        journal_path=path,
        operation=data.get("operation", "mutation"),
        details=data.get("details") or {},
    )
    # A journal without entries is not one: KeyError, handled as unreadable.
    for item in data["entries"]:
        target = _path_in_kb(item["target"], kb_dir, old_kb_dir, kb_dir)
        backup = (
            _path_in_kb(item["backup"], kb_dir, old_kb_dir, staging) if item.get("backup") else None
        )
        if target == kb_dir:
            raise JournalOutsideKbError("the knowledge base folder itself is not a target")
        snapshot.entries[target] = backup
    snapshot.attempts = int(data.get("attempts", 0) or 0)
    return snapshot


def recover_pending_journals(kb_dir: Path) -> list[str]:
    """Rollback active journals left by an interrupted process."""
    from openkb.removed_text import finish_after_crash  # it imports this module

    journal_dir = kb_dir / ".openkb" / "journal"
    if not journal_dir.is_dir():
        return []
    messages: list[str] = []
    for journal_path in sorted(journal_dir.glob("*.json")):
        snapshot: MutationSnapshot | None = None
        try:
            data = json.loads(journal_path.read_text(encoding="utf-8"))
            snapshot = _snapshot_from_journal(journal_path, data, kb_dir)
            status = data.get("status", "active")
            if status in {"committed", "rolled_back"}:
                if status == "committed":
                    messages.extend(finish_after_crash(snapshot))
                # Never an exception from here: below, it makes the journal active again.
                left = snapshot.discard_best_effort()
                done = f"Could not delete ({left})" if left else "Cleaned"
                messages.append(f"{done} terminal mutation journal {journal_path.name}.")
                continue
            # Before the rollback: a page restored first would create an empty
            # folder in the place of one that a stopped swap has moved away.
            for target, backup in snapshot.entries.items():
                if backup is not None and backup.is_dir():
                    _finish_stopped_swap(target)
            snapshot.rollback()
            messages.extend(filter(None, [snapshot.kept_note()]))
            snapshot.discard()
            messages.append(
                f"Rolled back interrupted {snapshot.operation} journal {journal_path.name}."
            )
            _remove_restore_leftovers(snapshot)
        except JournalOutsideKbError as exc:
            # Never act on it, and keep it for a look: it is either damaged or
            # was written to make a rollback change files elsewhere (#613).
            refused = journal_path.with_suffix(".refused")
            os.replace(journal_path, refused)
            messages.append(
                f"Refused mutation journal {journal_path.name} ({exc}); nothing was "
                f"changed. It is kept as {refused.name}."
            )
        except Exception as exc:
            if snapshot is None:
                # The journal couldn't be read or reconstructed (corrupt/empty/
                # stray .json, or missing the kb_dir/backup_dir keys recovery
                # needs). There is nothing to roll back or retry — and leaving
                # it in place would re-trigger this failure on every future lock
                # acquisition (draining runs on first exclusive acquisition),
                # bricking add/remove/recompile/chat for the whole KB. Best-effort
                # remove the unrecoverable journal and log loudly; any backup_dir
                # it referenced is unreachable now and may leak.
                journal_path.unlink(missing_ok=True)
                messages.append(
                    f"Unrecoverable mutation journal {journal_path.name} "
                    f"({type(exc).__name__}: {exc}); removed so it can't block "
                    f"recovery. The KB may need manual review."
                )
                continue
            # Rollback failed. Retry a bounded number of times across recovery
            # runs (a later attempt may succeed once the cause clears, e.g. disk
            # space freed), then stop trying and say so: the same failing work
            # must not be done again on every command.
            snapshot.attempts += 1
            if snapshot.attempts >= MAX_ROLLBACK_ATTEMPTS:
                # Stop trying, but never delete the backup (#605): it may be
                # the only copy of what the rollback could not restore. The
                # journal is renamed so that no later command picks it up.
                kept = journal_path.with_suffix(".gave-up")
                os.replace(journal_path, kept)
                messages.append(
                    f"GAVE UP on {snapshot.operation} journal {journal_path.name} after "
                    f"{snapshot.attempts} failed rollback(s): {type(exc).__name__}: {exc}. "
                    f"The KB may be in a partially-rolled-back state — manual review needed. "
                    f"The backup is kept in {snapshot.backup_dir}, the journal as {kept}; "
                    f"nothing removes them later, delete both when the KB is in order."
                )
            else:
                snapshot.write_journal("active")  # persist incremented attempts
                messages.append(
                    f"Rollback of {snapshot.operation} journal {journal_path.name} failed "
                    f"(attempt {snapshot.attempts}/{MAX_ROLLBACK_ATTEMPTS}): "
                    f"{type(exc).__name__}: {exc}; retained for retry."
                )
    return messages


def publish_staged_tree(staging_dir: Path | None, kb_dir: Path) -> None:
    """Move staged raw/source artifacts into their final KB locations."""
    if staging_dir is None or not staging_dir.exists():
        return
    for rel in ("raw", "wiki/sources"):
        src_root = staging_dir / rel
        if not src_root.exists():
            continue
        for src in src_root.rglob("*"):
            if not src.is_file():
                continue
            _publish_staged_file(src, kb_dir / rel / src.relative_to(src_root))


def remove_stale_staging(kb_dir: Path) -> list[str]:
    """Remove folders in ``.openkb/staging`` that a stopped process left (#607).

    Call it with the exclusive lock held and after
    :func:`recover_pending_journals`. Then nothing can still be in use:

    - ``add-*`` is created and removed by an add while it holds the lock, and
      so is ``pageindex-*``, the folder a newer PageIndex indexes into (#790);
    - ``rollback-<id>`` belongs to the journal ``<id>``. It stays as long as
      any file of that name is in the journal folder, whatever its ending.
    """
    staging = kb_dir / ".openkb" / "staging"
    if not staging.is_dir():
        return []
    journal_dir = kb_dir / ".openkb" / "journal"
    journals = {p.stem for p in journal_dir.iterdir()} if journal_dir.is_dir() else set()
    removed: list[str] = []
    for path in sorted(staging.iterdir()):
        stale = path.name.startswith(("add-", "pageindex-")) or (
            path.name.startswith("rollback-") and path.name[len("rollback-") :] not in journals
        )
        if stale and path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
            removed.append(path.name)
    return removed
