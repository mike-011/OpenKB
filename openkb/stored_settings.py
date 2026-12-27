"""Leave out stored settings that nothing can work with (#968)."""

from __future__ import annotations

import logging
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# Pages that no PDF has: "never use PageIndex", as a number that JSON can hold.
NEVER = 1_000_000_000


@lru_cache
def _warn_damaged(path: Path, mtime_ns: int, key: str, instead: str) -> None:
    logger.warning(
        "config: %r in %s holds a value that cannot be used — %s. Set it again in the "
        "settings, or correct or delete it in the file.",
        key,
        path,
        instead,
    )


def is_text(value: Any) -> bool:
    if not isinstance(value, str) or "\0" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # half of a character; no file and no answer can hold it
        return False
    return True


def _is_folder(value: Any) -> bool:
    try:
        return is_text(value) and Path(value).expanduser().resolve() is not None
    except (OSError, RuntimeError):  # an unknown home folder, or links in a circle
        return False


def _threshold(value: Any) -> int | None:
    """A number of pages, also as text; ``.inf`` is never. ``None`` if it is no number."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return NEVER if isinstance(value, int) and value > 0 else None
    if math.isnan(number):
        return None
    return math.ceil(max(min(number, NEVER), 0))


def usable_settings(data: dict[str, Any], path: Path) -> dict[str, Any]:
    """``data`` of the file *path* without values that nothing can work with (#968).

    One such value, stored by an older version or by hand, must not make the rest of the
    settings unreadable. A warning names the key, once per version of the file. The file
    is not changed. Use this for reading only: what is written back must hold every key.

    **What stands in for a value must never send more data away than the value itself:**

    - ``pageindex_threshold``: ``NEVER``, not the default. With a key of PageIndex, a
      document of that many pages is uploaded as a whole.
    - ``language`` and ``entity_types``: the layer below, and the other items of the list.
      Both are only words in a prompt; who gets which document does not depend on them.
    - ``kb_root``: the default folder, for new knowledge bases. It is on this machine, in
      the folder of the settings, and nothing is sent.
    - ``model`` decides which provider gets the documents, so nothing stands in for it:
      :class:`openkb.config_files.UnusableModelError`.
    """
    result = dict(data)
    damaged: dict[str, str] = {}  # key -> what happens now
    if data.get("pageindex_threshold") is not None:
        pages = _threshold(data["pageindex_threshold"])
        result["pageindex_threshold"] = NEVER if pages is None else pages
        if pages is None:
            damaged["pageindex_threshold"] = "PageIndex is not used for long PDFs"
    for key, usable in (("language", is_text), ("kb_root", _is_folder)):
        if data.get(key) is not None and not usable(data[key]):
            del result[key]
            damaged[key] = "ignoring it"
    types = data.get("entity_types")
    if types is not None:
        kept = [item for item in types if is_text(item)] if isinstance(types, list) else None
        if kept != types:
            result["entity_types"] = kept
            damaged["entity_types"] = "ignoring what is no text"
    for key, instead in damaged.items():
        _warn_damaged(path, path.stat().st_mtime_ns, key, instead)
    return result
