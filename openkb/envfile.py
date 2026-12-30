"""Read a ``.env`` file into the environment, and merge values into one.

One implementation of the mode ``0600`` write. :mod:`openkb.api_config` calls
it for the REST config patch. ``openkb init``, its REST counterpart and the
sign-in of a connector call it too, so the CLI does not import FastAPI.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from dotenv.main import DotEnv

from openkb.locks import atomic_write_text

_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def load_env_file(path: Path) -> None:
    """Put the values of this one file into the environment; a set variable stays.

    The same as ``dotenv.load_dotenv(path, override=False)``, which cannot be used:
    ``openkb/__init__.py`` turns it off for the libraries (#672). A missing file is
    no error.
    """
    DotEnv(path, encoding="utf-8", override=False).set_as_environment_variables()


def _has_line_separator(value: str) -> bool:
    """Whether ``value`` contains ANY character ``str.splitlines()`` treats as
    a line boundary — the exact splitter :func:`merge_env_file` uses to parse
    ``.env``.

    This is a strict superset of ``\\r``/``\\n``: ``str.splitlines()`` also
    breaks on ``\\v \\f \\x1c \\x1d \\x1e \\x85 \\u2028 \\u2029``. Guarding only
    CR/LF would let one of those smuggle a second ``KEY=VALUE`` line past the
    guard and into ``.env`` (the parser splits on it even though the naive guard
    doesn't see it). ``value != "".join(value.splitlines())`` is true iff at
    least one such separator is present.
    """
    return value != "".join(value.splitlines())


_PLAIN_VALUE_RE = re.compile(r"[A-Za-z0-9_./:@%+=,-]*")


def _has_expansion(value: str) -> bool:
    """Whether python-dotenv would expand a ``${NAME}`` in ``value``.

    A plain string search on purpose: it stays fast on a value made of many
    ``${``, where a regular expression does not.
    """
    start = value.find("${")
    return start != -1 and "}" in value[start + 2 :]


def _assignment(key: str, value: str) -> str:
    """``KEY=value`` in a form python-dotenv reads back unchanged (#607).

    A value with anything but plain characters is put in single quotes:
    unquoted, a `` #`` would start a comment, spaces at the ends would be
    lost and a leading quote would make the line unreadable.
    """
    if _PLAIN_VALUE_RE.fullmatch(value):
        return f"{key}={value}"
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"{key}='{escaped}'"


def _assignment_key(raw: str) -> str | None:
    """The env key a line assigns, or ``None`` for comments/blank/other lines."""
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    if line.startswith("export ") or line.startswith("export\t"):
        line = line[len("export") :].lstrip()
    if "=" not in line:
        return None
    key, _eq, _stored = line.partition("=")
    return key.strip() or None


def check_env_value(key: str, value: str) -> None:
    """Refuse with ``ValueError`` what a reader of ``.env`` would not get back.

    The text never holds the value. Call it before anything else is written.
    """
    if _has_line_separator(value):
        raise ValueError(f"env value for {key} must not contain a line separator")
    if _has_expansion(value):
        # python-dotenv expands ${NAME} in every value, quoted or not.
        raise ValueError(f"env value for {key} must not contain ${{...}}")
    if "\0" in value:  # the environment of a process cannot hold it
        raise ValueError(f"env value for {key} must not contain a null character")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # its text shows the value
        raise ValueError(f"env value for {key} must be valid text") from None


def merge_env_file(env_path: Path, updates: Mapping[str, str | None]) -> None:
    """Merge ``updates`` into ``env_path`` and leave the file at mode ``0600``.

    A ``None`` value removes the key. A leading ``export `` is stripped so the
    key matches what python-dotenv reads back. Callers hold the KB lock: this
    is a read-modify-write. Credential values are never logged.

    Lines that are not assignments (comments, blanks) and assignment lines
    whose key is not being updated are preserved verbatim and in order; an
    update rewrites every line assigning its key in place, and new keys are
    appended at the end.

    A key that is not a bare env identifier, or a key/value containing a line
    separator (see :func:`_has_line_separator`), is refused with ``ValueError``
    before the file is touched: ``.env`` is line-oriented, so such a value
    would inject extra ``KEY=VALUE`` lines.

    A value is written so that python-dotenv reads back exactly what was
    given (see :func:`_assignment`). A value that cannot be written that way is
    refused too (see :func:`check_env_value`).

    The file is tightened to ``0o600`` before the replace. ``atomic_write_text``
    copies the target's current mode onto its temp file, so the renamed result
    is already ``0600``.
    """
    for key, value in updates.items():
        if not _KEY_RE.fullmatch(key):
            raise ValueError(f"invalid .env key: {key!r}")
        if value is not None:
            check_env_value(key, value)
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    kept: list[str] = []
    written: set[str] = set()
    for raw in lines:
        line_key = _assignment_key(raw)
        if line_key is not None and line_key in updates:
            written.add(line_key)
            updated = updates[line_key]
            if updated is not None:
                kept.append(_assignment(line_key, updated))
            continue
        kept.append(raw)
    for key, value in updates.items():
        if value is not None and key not in written:
            kept.append(_assignment(key, value))
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.touch(mode=0o600, exist_ok=True)
    env_path.chmod(0o600)
    atomic_write_text(env_path, "".join(f"{line}\n" for line in kept))
