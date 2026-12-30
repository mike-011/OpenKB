"""File-system watcher for the OpenKB raw/ directory.

Watches for new or modified files and debounces rapid bursts of events
before calling the user's callback with a sorted list of affected paths.
"""

from __future__ import annotations

import os
import threading
from logging import getLogger
from pathlib import Path
from typing import Callable

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from openkb.locks import kb_read_lock
from openkb.state import HashRegistry

logger = getLogger(__name__)


def is_hidden(path: Path, raw_dir: Path | None) -> bool:
    """A hidden file, or a file in a hidden folder of *raw_dir* (#739).

    Download and sync tools keep unfinished files there. The folders above
    *raw_dir* do not count: the default place of a knowledge base is hidden.
    """
    if raw_dir is not None:
        # Some systems report events under the resolved path of the folder.
        for root in (raw_dir, raw_dir.resolve()):
            if path.is_relative_to(root):
                return any(part.startswith(".") for part in path.relative_to(root).parts)
    return path.name.startswith(".")


def _files_in(raw_dir: Path) -> set[str]:
    """Supported files that are in *raw_dir* now, without hidden files and folders."""
    from openkb.cli import SUPPORTED_EXTENSIONS

    return {
        str(path)
        for path in raw_dir.rglob("*")
        if path.suffix.lower() in SUPPORTED_EXTENSIONS
        and not is_hidden(path, raw_dir)
        and path.is_file()
    }


def _already_added(paths: list[str], kb_dir: Path) -> set[str]:
    """Those of *paths* whose content is in the registry or earlier in *paths*."""
    from openkb.converter import _registry_path

    hashes: dict[str, str] = {}
    for path in paths:
        try:
            hashes[path] = HashRegistry.hash_file(Path(path))
        except OSError:
            continue  # not known as added: the add reports what is wrong
    # The lock waits for a document that is being added right now.
    with kb_read_lock(kb_dir / ".openkb"):
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    seen = set(registry.all_entries())
    known = set()
    for path, file_hash in hashes.items():
        if file_hash in seen or registry.is_old_original(
            _registry_path(Path(path), kb_dir), file_hash
        ):
            known.add(path)
        seen.add(file_hash)
    return known


class DebouncedHandler(FileSystemEventHandler):
    """Debounced file-system event handler.

    Collects file creation, modification and rename events and waits *debounce_seconds*
    after the last event before calling *callback* with all pending paths.
    Directories, hidden files and files in hidden folders are ignored.

    Args:
        callback: Called with a sorted list of path strings when the debounce
            timer fires.
        debounce_seconds: How long to wait after the last event before
            flushing. Defaults to 2.0 seconds.
        raw_dir: The watched folder. Without it only the name of a file decides
            whether it is hidden.
    """

    def __init__(
        self,
        callback: Callable[[list[str]], None],
        debounce_seconds: float = 2.0,
        raw_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self._raw_dir = raw_dir
        self._real_dir = raw_dir.resolve() if raw_dir is not None else None
        self._callback = callback
        self._debounce_seconds = debounce_seconds
        self._pending: set[str] = set()
        self._kb_dir: Path | None = None
        self._timer: threading.Timer | None = None
        self._events_lost = False
        self._lock = threading.Lock()

    def add_existing(self, raw_dir: Path) -> None:
        """Report the files already in *raw_dir* that were never added (#654).

        They wait for the debounce like any other file, so a file that is still
        being copied is not read half-written.
        """
        if (raw_dir.parent / ".openkb").is_dir():
            self._kb_dir = raw_dir.parent
        found = _files_in(raw_dir)
        if not found:
            return
        with self._lock:
            self._pending |= found
        self._schedule_flush()

    def on_events_lost(self, event) -> None:
        """The system dropped events (too many at once): look through the folder again.

        The next flush does it, so a burst of losses costs one look (#947).
        """
        with self._lock:
            self._events_lost = True
        self._schedule_flush()

    def _schedule_flush(self) -> None:
        """Cancel any existing timer and start a fresh debounce timer."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self._debounce_seconds, self._flush)
            self._timer.daemon = True
            self._timer.start()

    def _flush(self) -> None:
        """Call the callback with all collected pending paths, then clear.

        Without the files whose content is already added and without files that
        are gone: an add writes to raw/ too, and must not start another one (#687).
        """
        with self._lock:
            pending = set(self._pending)
            self._pending.clear()
            self._timer = None
            look_again, self._events_lost = self._events_lost, False
        if look_again and self._raw_dir is not None:
            logger.warning(
                "The system lost file events of %s. Looking through the folder again for "
                "files that were not added.",
                self._raw_dir,
            )
            pending |= _files_in(self._raw_dir)
        paths = sorted(pending)
        if paths and self._kb_dir is not None:
            known = _already_added(paths, self._kb_dir)
            paths = [path for path in paths if path not in known and Path(path).exists()]
        if paths:
            self._callback(paths)

    def _as_given(self, path: str | bytes) -> Path:
        """The path of an event below the folder as the caller named it.

        The observer watches the real folder, and *raw_dir* may be a link to it.
        """
        found = Path(os.fsdecode(path))
        if self._raw_dir is not None and self._real_dir is not None:
            if found.is_relative_to(self._real_dir):
                return self._raw_dir / found.relative_to(self._real_dir)
        return found

    def _handle_event(self, event) -> None:
        """Add the path of a created or modified file to pending."""
        if not event.is_directory:
            self._add(self._as_given(event.src_path))

    def _add(self, path: Path) -> None:
        if is_hidden(path, self._raw_dir):
            return
        with self._lock:
            self._pending.add(str(path))
        self._schedule_flush()

    def on_created(self, event) -> None:
        """Handle file creation events."""
        self._handle_event(event)

    def on_modified(self, event) -> None:
        """Handle file modification events."""
        self._handle_event(event)

    def on_moved(self, event) -> None:
        """Handle renames: browsers, rsync and Syncthing write a temporary file
        and give it the final name when it is complete."""
        if event.is_directory:
            return
        with self._lock:
            self._pending.discard(str(self._as_given(event.src_path)))
        if event.dest_path:
            self._add(self._as_given(event.dest_path))


def watch_directory(
    raw_dir: Path,
    callback: Callable[[list[str]], None],
    debounce: float = 2.0,
) -> None:
    """Start watching *raw_dir* and block until Ctrl+C.

    Thin blocking wrapper around :func:`start_watch`; kept so the CLI
    ``openkb watch`` command is unchanged. The REST layer uses
    :func:`start_watch` directly so it can own the Observer's lifecycle.

    Args:
        raw_dir: Directory to watch for file changes.
        callback: Called with sorted list of new/modified file paths.
        debounce: Debounce delay in seconds. Defaults to 2.0.
    """
    observer = start_watch(raw_dir, callback, debounce)
    try:
        while observer.is_alive():
            observer.join(timeout=1.0)
    except KeyboardInterrupt:
        observer.stop()
    observer.join()


def start_watch(
    raw_dir: Path,
    callback: Callable[[list[str]], None],
    debounce: float = 2.0,
) -> Observer:
    """Start a non-blocking watcher on *raw_dir* and return its Observer.

    The caller owns the Observer's lifecycle: call ``observer.stop()`` then
    ``observer.join()`` to tear it down. Debounce/filter behavior is identical
    to :func:`watch_directory`. Files that are already in *raw_dir* and were
    never added are reported too, after the first debounce.

    Args:
        raw_dir: Directory to watch for file changes.
        callback: Called with sorted list of new/modified file paths.
        debounce: Debounce delay in seconds. Defaults to 2.0.

    Returns:
        The started watchdog Observer.
    """
    handler = DebouncedHandler(callback, debounce_seconds=debounce, raw_dir=raw_dir)
    observer = Observer()
    # The real folder: below a link, new subfolders are not watched (#877).
    observer.schedule(handler, str(raw_dir.resolve()), recursive=True)
    observer.start()
    # After the start of the observer, so no file falls between the two.
    handler.add_existing(raw_dir)
    return observer
