"""An update must not replace a copy in ``raw/`` that the user edited (#871).

The registry key of a document is the checksum of its file at the last add, and
the copy in ``raw/`` is a plain copy of that file. Another checksum means that
somebody has changed the copy since.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from openkb.add_failure import note_kept
from openkb.state import HashRegistry

_overwrite: ContextVar[bool] = ContextVar("openkb_overwrite_raw", default=False)


class RawEditedError(ValueError):
    """The copy in ``raw/`` has a content that no add has seen."""


@contextmanager
def overwriting_raw(allowed: bool) -> Iterator[None]:
    """Adds inside the block replace an edited copy when ``allowed``."""
    token = _overwrite.set(allowed)
    try:
        yield
    finally:
        _overwrite.reset(token)


def is_edited(path: Path, *known: str | None) -> bool:
    """True when the file ``path`` has none of the ``known`` checksums."""
    if _overwrite.get() or not path.is_file():
        return False
    return HashRegistry.hash_file(path) not in known


def refuse_if_edited(path: Path, kb_dir: Path, *known: str | None) -> None:
    """Raise ``RawEditedError`` when an update would lose the user's text in ``path``."""
    if not is_edited(path, *known):
        return
    shown = path.relative_to(kb_dir).as_posix()
    note_kept(f"Edited by hand: {shown}")
    raise RawEditedError(
        f"{shown} was edited by hand since the last add, so nothing was changed. "
        "Move that file out of raw/ to keep the edit, then add the document again. "
        "To replace the file, use `openkb add --overwrite-raw`."
    )
