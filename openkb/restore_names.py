"""Names of the folders that a rollback builds next to a path of the wiki.

``.<name>.restore-new-<tag>`` and ``.<name>.restore-old-<tag>`` are 22 bytes
longer than ``<name>``, and a file is written there under a temporary name that is
14 bytes longer still. Most file systems allow 255 bytes for one name, which is
only 127 Cyrillic letters, so the name of a long folder is shortened here.
"""

from __future__ import annotations

import glob
import hashlib
from pathlib import Path

_MAX_NAME_BYTES = 255
_ADDED_BYTES = 22 + 14


def _short(name: str) -> str:
    """``name``, or its start and a checksum when the longer names would not fit."""
    raw = name.encode("utf-8", "surrogateescape")
    if len(raw) + _ADDED_BYTES <= _MAX_NAME_BYTES:
        return name
    digest = hashlib.sha256(raw).hexdigest()[:16]
    room = _MAX_NAME_BYTES - _ADDED_BYTES - len(digest) - 1
    return f"{raw[:room].decode('utf-8', 'ignore')}~{digest}"


def restore_path(target: Path, kind: str, tag: str) -> Path:
    """The ``restore-old`` or ``restore-new`` path next to ``target``."""
    return target.with_name(f".{_short(target.name)}.restore-{kind}-{tag}")


def restore_paths(target: Path, kind: str) -> list[Path]:
    """All ``restore-old-*`` or ``restore-new-*`` paths next to ``target``.

    The name is escaped: ``Report [1]`` is a folder name, not a pattern.
    """
    return list(target.parent.glob(f".{glob.escape(_short(target.name))}.restore-{kind}-*"))
