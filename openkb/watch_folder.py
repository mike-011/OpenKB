"""Notice that a watched folder was deleted, even if a new one has its name."""

from __future__ import annotations

import os
import weakref
from pathlib import Path


class WatchedFolder:
    """The folder that was at a path when watching started."""

    def __init__(self, path: Path) -> None:
        try:
            # While it is open, the file system cannot give its inode number to a
            # new folder. Windows cannot open folders; it keeps the numbers apart.
            descriptor = os.open(path, os.O_RDONLY)
        except OSError:
            pass
        else:
            weakref.finalize(self, os.close, descriptor)
        self._stat = os.stat(path)

    def is_at(self, path: Path) -> bool:
        """Whether ``path`` still leads to this folder."""
        try:
            return os.path.samestat(self._stat, os.stat(path))
        except OSError:
            return False
