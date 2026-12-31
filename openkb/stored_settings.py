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


def is_empty(value: Any) -> bool:
    """Nothing is stored: ``key:``, ``null``, ``~``, ``""``, or only spaces."""
    return value is None or (isinstance(value, str) and not value.strip())


def without_empty(data: dict[str, Any]) -> dict[str, Any]:
    """``data`` without the keys that hold nothing: they mean "not set" (#977).

    An empty value is not a damaged one. Nobody chose a value that could be lost, so the
    layer below or the default is right, also for ``pageindex_threshold``.
    ``parallel_tool_calls`` stays as ``None``: there, ``null`` has a meaning of its own.
    """
    result = {key: value for key, value in data.items() if not is_empty(value)}
    if "parallel_tool_calls" in data:
        result.setdefault("parallel_tool_calls", None)
    return result


def check_text(value: str) -> str:
    """Refuse text that reading would call damaged (:func:`is_text`).

    Every setting is checked with this before it is stored, so that nothing gets into a
    file that is refused when it is read. The error does not show the value: it can be
    a secret.
    """
    if "\0" in value:
        raise ValueError("must not contain a null character")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # no file and no answer in UTF-8 can hold it
        raise ValueError("must not contain half of a character (a lone surrogate)") from None
    return value


def is_text(value: Any) -> bool:
    try:
        return isinstance(value, str) and check_text(value) is not None
    except ValueError:
        return False


# A language goes into prompts; the same limit as for `--language`.
_LANGUAGE_MAX_LEN = 50


def _is_language(value: str) -> bool:
    name = value.strip()
    return 0 < len(name) <= _LANGUAGE_MAX_LEN and name.splitlines() == [name] and "\t" not in name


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
    An empty value is not damaged but not set, see :func:`without_empty`.

    **What stands in for a value must never send more data away than the value itself:**

    - ``pageindex_threshold``: ``NEVER``, not the default. With a key of PageIndex, a
      document of that many pages is uploaded as a whole.
    - ``language``, ``languages`` and ``entity_types``: the layer below, and the other
      items of the list.
      They are only words in a prompt; who gets which document does not depend on them.
    - ``kb_root``: the default folder, for new knowledge bases. It is on this machine, in
      the folder of the settings, and nothing is sent.
    - ``model`` decides which provider gets the documents, so nothing stands in for it:
      :class:`openkb.config_files.UnusableModelError`.
    """
    data = without_empty(data)
    result = dict(data)
    damaged: dict[str, str] = {}  # key -> what happens now
    if "pageindex_threshold" in data:
        pages = _threshold(data["pageindex_threshold"])
        result["pageindex_threshold"] = NEVER if pages is None else pages
        if pages is None:
            damaged["pageindex_threshold"] = "PageIndex is not used for long PDFs"
    for key, usable in (("language", is_text), ("kb_root", _is_folder)):
        if key in data and not usable(data[key]):
            del result[key]
            damaged[key] = "ignoring it"
    if "entity_types" in data:
        types = data["entity_types"]
        kept = [item for item in types if is_text(item)] if isinstance(types, list) else []
        if isinstance(types, list) and all(map(is_empty, types)):
            del result["entity_types"]  # names no type: not set either
        elif kept != types:
            del result["entity_types"]
            if kept:
                result["entity_types"] = kept
            damaged["entity_types"] = "ignoring what is no text"
    if "languages" in data:
        listed = data["languages"] if isinstance(data["languages"], list) else []
        names = [name.strip() for name in listed if is_text(name) and _is_language(name)]
        if len(names) != len(listed) or not isinstance(data["languages"], list):
            damaged["languages"] = "ignoring what is no language"
        result["languages"] = list(dict.fromkeys(names))
        if names:  # the wiki is written in the first one, unless `language` says otherwise
            result.setdefault("language", names[0])
    for key, instead in damaged.items():
        _warn_damaged(path, path.stat().st_mtime_ns, key, instead)
    return result
