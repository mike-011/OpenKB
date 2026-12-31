"""Cooperative filesystem locks and atomic writes for OpenKB.

The lock protocol is advisory and intended for local filesystem access by
OpenKB processes. It does not guarantee cross-host coordination on networked
or synced filesystems where the underlying OS lock may be unavailable or
inconsistent.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import IO, Iterator

import portalocker

logger = logging.getLogger(__name__)


def flock(fh: IO, *, exclusive: bool, timeout: float | None = None) -> None:
    """Acquire an advisory lock on an open file handle (cross-platform).

    Delegates to :mod:`portalocker`:

    - **POSIX** — ``fcntl.flock``; the call blocks indefinitely until acquired.
    - **Windows** — shared locks use the Win32 ``LockFileEx`` API (``pywin32``,
      which the ``portalocker[win32]`` dependency pulls in), so concurrent
      readers are honoured; exclusive locks use ``msvcrt.locking``, which
      retries for ~10s and then raises rather than blocking indefinitely.

    ``timeout`` bounds the wait. ``None`` keeps the historical blocking
    acquire used by ``add``. On failure portalocker raises
    :class:`portalocker.LockException` — note this is *not* an ``OSError``
    (e.g. on filesystems without working lock support, or a timed-out wait).
    """
    flags = portalocker.LOCK_EX if exclusive else portalocker.LOCK_SH
    if timeout is None:
        portalocker.lock(fh, flags)
        return
    # portalocker.lock() has no timeout argument. Poll the non-blocking
    # flag until the deadline, then raise the same LockException a contended
    # non-blocking acquire raises.
    deadline = time.monotonic() + timeout
    nonblocking = flags | portalocker.LOCK_NB
    while True:
        try:
            portalocker.lock(fh, nonblocking)
            return
        except portalocker.LockException:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.05, remaining))


def funlock(fh: IO) -> None:
    """Release a lock previously acquired with :func:`flock`."""
    portalocker.unlock(fh)


_LOCKS_GUARD = threading.Lock()
_LOCAL_LOCKS: dict[Path, "_LocalRwLock"] = {}
_HELD_LOCKS = threading.local()


class _LocalRwLock:
    def __init__(self) -> None:
        self._condition = threading.Condition(threading.Lock())
        self._readers = 0
        self._writer = False

    @contextlib.contextmanager
    def read(self) -> Iterator[None]:
        with self._condition:
            while self._writer:
                self._condition.wait()
            self._readers += 1
        try:
            yield
        finally:
            with self._condition:
                self._readers -= 1
                if self._readers == 0:
                    self._condition.notify_all()

    @contextlib.contextmanager
    def write(self, timeout: float | None = None) -> Iterator[None]:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while self._writer or self._readers:
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._condition.wait(timeout=remaining):
                    raise TimeoutError("timed out waiting for the knowledge base lock")
            self._writer = True
        try:
            yield
        finally:
            with self._condition:
                self._writer = False
                self._condition.notify_all()


def _held_locks() -> dict[Path, tuple[int, int]]:
    held = getattr(_HELD_LOCKS, "counts", None)
    if held is None:
        held = {}
        _HELD_LOCKS.counts = held
    return held


def _local_lock(lock_path: Path) -> _LocalRwLock:
    resolved = lock_path.resolve()
    with _LOCKS_GUARD:
        lock = _LOCAL_LOCKS.get(resolved)
        if lock is None:
            lock = _LocalRwLock()
            _LOCAL_LOCKS[resolved] = lock
        return lock


def _drain_pending_journals(openkb_dir: Path) -> None:
    """Roll back any mutation journals an interrupted process left behind.

    Draining recovery is part of *taking* the mutation lock, not part of any
    one command: a process that acquires the exclusive lock must restore the
    KB to a known state before mutating it. Wiring this into ``kb_lock`` means
    every exclusive-lock holder — ``add``, ``remove``, ``recompile``, ``lint``,
    ``chat`` — drains on first acquisition, so an ``add`` that crashed mid-
    commit cannot leave an active journal on disk that a later ``add`` rolls
    back over the top of an intervening ``remove``/``recompile`` (clobbering
    those edits). ``openkb_dir`` is the ``kb_dir/.openkb`` directory callers
    pass to ``kb_lock``; the journal lives at ``openkb_dir/journal``, so the
    KB root is ``openkb_dir.parent``.

    The delayed import breaks the ``locks`` ↔ ``mutation`` cycle (``mutation``
    imports atomic-write helpers from this module at top level). Called only
    on first OS-lock acquisition (the reentrant branch above returns early),
    never on a read lock, so queries pay nothing.
    """
    from openkb.mutation import recover_pending_journals, remove_stale_staging
    from openkb.removed_text import remove_abandoned_uploads, remove_orphaned_pageindex_files

    log = logging.getLogger(__name__)
    interrupted = any((openkb_dir / "journal").glob("*.json"))
    for message in recover_pending_journals(openkb_dir.parent):
        log.warning(message)
    for name in remove_stale_staging(openkb_dir.parent):
        log.warning("Removed leftover staging folder %s.", name)
    for name in remove_orphaned_pageindex_files(openkb_dir.parent, interrupted=interrupted):
        log.warning("Removed leftover PageIndex file %s.", name)
    for name in remove_abandoned_uploads(openkb_dir.parent):
        log.warning("Removed abandoned upload %s.", name)
    _remove_unfinished_writes(openkb_dir.parent)


@contextlib.contextmanager
def kb_lock(openkb_dir: Path, *, exclusive: bool, timeout: float | None = None) -> Iterator[None]:
    """Hold a KB-level advisory lock.

    ``timeout`` applies only to a fresh exclusive acquire. ``None`` blocks, which
    is what ``add`` uses. A thread that already holds the lock reenters without
    waiting.
    """
    lock_path = openkb_dir / "ingest.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    resolved = lock_path.resolve()
    held = _held_locks()
    exclusive_depth, shared_depth = held.get(resolved, (0, 0))

    if exclusive_depth or shared_depth:
        if exclusive and not exclusive_depth:
            raise RuntimeError("Cannot upgrade an existing KB read lock to a write lock")
        held[resolved] = (
            exclusive_depth + (1 if exclusive else 0),
            shared_depth + (0 if exclusive else 1),
        )
        try:
            yield
        finally:
            current_exclusive, current_shared = held[resolved]
            next_counts = (
                current_exclusive - (1 if exclusive else 0),
                current_shared - (0 if exclusive else 1),
            )
            if next_counts == (0, 0):
                del held[resolved]
            else:
                held[resolved] = next_counts
        return

    local_lock = _local_lock(lock_path)
    local_context = local_lock.write(timeout=timeout) if exclusive else local_lock.read()
    with local_context:
        with lock_path.open("a+", encoding="utf-8") as fh:
            flock(fh, exclusive=exclusive, timeout=timeout)
            held[resolved] = (1, 0) if exclusive else (0, 1)
            try:
                if exclusive:
                    _drain_pending_journals(openkb_dir)
                yield
            finally:
                held.pop(resolved, None)
                funlock(fh)


def kb_ingest_lock(openkb_dir: Path):
    """Hold an exclusive KB mutation lock."""
    return kb_lock(openkb_dir, exclusive=True)


def kb_read_lock(openkb_dir: Path):
    """Hold a shared KB read lock."""
    return kb_lock(openkb_dir, exclusive=False)


def kb_ingest_lock_held(openkb_dir: Path) -> bool:
    """Return True iff the *current thread* holds the exclusive ingest lock.

    Reentrancy is tracked per-thread (``threading.local``), so a worker thread
    returns ``False`` even when the main thread holds the lock. Mutation
    primitives use this to assert they run on the lock-owning thread rather
    than silently deadlocking on a worker's separate OS ``flock`` acquire.
    """
    held = _held_locks()
    resolved = (openkb_dir / "ingest.lock").resolve()
    exclusive_depth, _ = held.get(resolved, (0, 0))
    return exclusive_depth > 0


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        # Windows cannot open a directory handle to fsync it. os.replace is
        # atomic on NTFS (no torn/partial state), though without the dir flush
        # the rename's durability across a crash is weaker than on POSIX.
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _default_file_mode() -> int:
    current_umask = os.umask(0)
    os.umask(current_umask)
    return 0o666 & ~current_umask


def _target_mode(path: Path) -> int:
    try:
        return path.stat().st_mode & 0o777
    except FileNotFoundError:
        return _default_file_mode()


_REPLACE_RETRY_ATTEMPTS = 5
_REPLACE_RETRY_BASE_DELAY = 0.05  # seconds, doubles each attempt


def _replace_with_retry(tmp_path: Path, path: Path) -> None:
    """Rename *tmp_path* onto *path*, retrying a transient Windows file lock.

    A freshly written temp file can be briefly opened by another process
    (real-time antivirus scanning, the search indexer, backup/sync agents)
    right before the rename, which makes ``os.replace()`` raise
    ``PermissionError`` (Windows ``WinError 5``) even though nothing in this
    process holds the file open and the lock typically clears within
    milliseconds. Only ``PermissionError`` is retried; any other ``OSError``
    (e.g. a real permissions problem) is raised immediately.
    """
    delay = _REPLACE_RETRY_BASE_DELAY
    for attempt in range(_REPLACE_RETRY_ATTEMPTS):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError:
            if attempt == _REPLACE_RETRY_ATTEMPTS - 1:
                raise
            logger.debug(
                "os.replace(%s, %s) hit a transient PermissionError, retrying (attempt %d/%d)",
                tmp_path,
                path,
                attempt + 1,
                _REPLACE_RETRY_ATTEMPTS,
            )
            time.sleep(delay)
            delay *= 2


# In front of the file that an atomic write fills. It does not hold the name of the target:
# with it a long name would be too long. No file of a user is called like this.
_UNFINISHED = ".openkb-write-"
_UNFINISHED_SECONDS = 60


def unfinished_file(path: Path) -> tuple[int, Path]:
    """Open a new file next to *path*, to be renamed onto it once it is written."""
    fd, name = tempfile.mkstemp(prefix=_UNFINISHED, suffix=".tmp", dir=path.parent)
    return fd, Path(name)


def _remove_unfinished_writes(kb_dir: Path) -> None:
    """Delete the files of atomic writes that a killed process left (#1085).

    A file that was written to in the last minute stays: a writer without the lock could
    still need it. A folder of the knowledge base behind a link is not searched. The folder
    of the settings for all knowledge bases is searched too: its ``.env`` holds keys.
    """
    from openkb.config import GLOBAL_CONFIG_DIR

    folders = [kb_dir, kb_dir / ".openkb", kb_dir / ".openkb" / "journal"]  # .env is in the first
    folders.append(GLOBAL_CONFIG_DIR)
    for top in (kb_dir / "wiki", kb_dir / "raw", kb_dir / "output"):
        if not top.is_symlink():
            folders += [Path(folder) for folder, _, _ in os.walk(top)]
    for folder in folders:
        # Python 3.11 raises for a folder that is gone meanwhile.
        with contextlib.suppress(OSError):
            for path in list(folder.glob(f"{_UNFINISHED}*.tmp")):
                with contextlib.suppress(OSError):
                    if time.time() - path.stat().st_mtime > _UNFINISHED_SECONDS:
                        path.unlink()


def atomic_write_bytes(path: Path, content: bytes) -> None:
    """Atomically replace *path* with binary *content*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = unfinished_file(path)
    try:
        with os.fdopen(fd, "wb") as fh:
            if hasattr(os, "fchmod"):  # not available on Windows
                os.fchmod(fh.fileno(), _target_mode(path))
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp_path, path)
        _fsync_directory(path.parent)
    finally:
        tmp_path.unlink(missing_ok=True)


def atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Atomically replace *path* with text *content*."""
    atomic_write_bytes(path, content.encode(encoding))


def atomic_write_json(
    path: Path,
    data: object,
    *,
    ensure_ascii: bool = True,
    default=None,
) -> None:
    """Atomically replace *path* with formatted JSON."""
    atomic_write_text(
        path,
        json.dumps(data, indent=2, ensure_ascii=ensure_ascii, default=default) + "\n",
    )
