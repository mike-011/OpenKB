"""Leave out stored settings that nothing can work with (#968)."""

from __future__ import annotations

import logging
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@lru_cache
def _warn_damaged(path: Path, mtime_ns: int, key: str) -> None:
    logger.warning(
        "config: %r in %s holds a value that cannot be used — ignoring it. Set it again in the "
        "settings, or correct or delete it in the file.",
        key,
        path,
    )


def is_text(value: Any) -> bool:
    if not isinstance(value, str) or "\0" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # half of a character; no file and no answer can hold it
        return False
    return True


def usable_settings(data: dict[str, Any], path: Path) -> dict[str, Any]:
    """``data`` of the file *path* without values that nothing can work with (#968).

    One such value, stored by an older version or by hand, must not make the rest of the
    settings unreadable. The layer below stands in for it, and of ``entity_types`` the
    other items stay. A warning names the key, once per version of the file. The file is
    not changed. Use this for reading only: what is written back must hold every key.

    ``model`` is not among them: it decides which provider gets the documents, so another
    model must never stand in for it in silence.
    """
    result = dict(data)
    for key in ("language", "kb_root", "pageindex_threshold", "entity_types"):
        value = data.get(key)
        if value is None:
            continue
        usable: Any = value
        if key == "pageindex_threshold":
            if isinstance(value, float):
                usable = math.ceil(value) if math.isfinite(value) else None
        elif key == "entity_types":
            usable = [v for v in value if is_text(v)] if isinstance(value, list) else None
        elif not is_text(value):
            usable = None
        if usable == value:
            continue
        if usable is None:
            del result[key]
        else:
            result[key] = usable
        if key != "pageindex_threshold" or usable is None:
            _warn_damaged(path, path.stat().st_mtime_ns, key)
    return result
