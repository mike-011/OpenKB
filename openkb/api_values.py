"""Checks of request values that would fail later, in a file or in an answer (#958).

Every function raises ``ValueError`` with a text about the request alone: it holds
no path of the server and no secret, so it can be the ``detail`` of a refusal.
"""

from __future__ import annotations

import errno
import os
import re
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, ValidationError

from openkb.config import resolve_init_kb_dir
from openkb.envfile import _has_expansion, _has_line_separator
from openkb.stored_settings import check_text

# One limit for the names in every refusal of the REST API. It makes an accident harmless:
# a key of a provider, pasted into a field for a name, does not come back. It is no
# protection for short secrets, such as the password of a gateway. What stands in a field
# that is refused as such is therefore never repeated (``openkb/api_unwritable.py``).
MAX_SHOWN = 16
_START = 8


def shown(value: str) -> str:
    """How a refusal names ``value``: in full, or by its start and its length (#968)."""
    if len(value) <= MAX_SHOWN:
        return value
    return f"{value[:_START]}… ({len(value)} characters)"


# The host, up to the first "/", "?" or "#". Full-width signs are read as a plain "@".
_AT_RE = re.compile("[@\uff20\ufe6b]")
_ADDRESS_RE = re.compile(
    r"(\s*(?:[a-z][a-z0-9+.-]*:/+)?)([^/?#]*)([^?#]*)(.*)", re.IGNORECASE | re.DOTALL
)
_HOST_RE = re.compile(r"(\[[^\]]*\]|[^:\\\s]*)(:\d*)?")


def shown_address(address: str) -> str:
    """An address to look at only: ``***`` for a login and for all values after "?" (#1133).

    All but the scheme is hidden when an "@" follows further on: a password may hold
    "/" or "?", and then nobody can say where it ends.
    """
    match = _ADDRESS_RE.fullmatch(address)
    assert match is not None  # every part may be empty
    scheme, host, path, query = match.groups()
    *login, host = _AT_RE.split(host)
    if (
        _AT_RE.search(path + query)
        or not _HOST_RE.fullmatch(host)
        or (login and not scheme.strip())
    ):
        return f"{scheme}***"
    shown = f"{scheme}{'***@' if login else ''}{host}{path}"
    if not query:
        return shown
    values = (part.partition("=") for part in re.split("[&#;]", query[1:]))
    # "c2VjcmV0==" is a value without a name.
    hidden = (f"{name}=***" if value.strip("=") else "***" for name, _, value in values)
    return f"{shown}?{'&'.join(hidden)}"


def invalid_setting(exc: ValidationError) -> str:
    """Why a setting is refused. The text of ``exc`` itself holds the value (#968)."""
    first = exc.errors(include_input=False)[0]
    field = ".".join(str(part) for part in first["loc"]) or "config"
    return f"Invalid value for config field '{field}': {first['msg']}"


# For a field whose value an answer repeats. Not for a secret: a 422 shows the value.
WritableText = Annotated[str, AfterValidator(check_text)]

_IN_A_CIRCLE = "its links lead in a circle"


def _check_characters(name: str, value: str) -> None:
    try:
        check_text(value)
    except ValueError as exc:
        raise ValueError(f"{name} {exc}") from None


def check_credential(name: str, value: str) -> None:
    """Refuse what ``.env`` cannot hold or would read back as something else."""
    if _has_line_separator(value):
        raise ValueError(f"{name} must not contain newline characters")
    if _has_expansion(value):
        raise ValueError(f"{name} must not contain ${{...}}")
    _check_characters(name, value)


def init_dir(kb_name: str, path: str | None) -> Path:
    """The folder of a new knowledge base."""
    kb_dir = _resolved(kb_name, path, "KB path")
    if path is None:
        folder = "The folder for new knowledge bases"
        _check_on_disk(folder, kb_dir.parent)
        _check_on_disk("KB name", kb_dir)
    else:
        folder = "KB path"
        _check_on_disk(folder, kb_dir)
    _check_can_create(folder, kb_dir)
    return kb_dir


def check_kb_root(value: str) -> None:
    """Refuse a folder for new knowledge bases that could never hold one.

    Not one that the server may not write to now: that can change, and init says so.
    """
    _check_on_disk("kb_root", _resolved("", value, "kb_root"))


def _resolved(kb_name: str, path: str | None, name: str) -> Path:
    if path is not None:
        _check_characters(name, path)
    try:
        return resolve_init_kb_dir(kb_name, path)
    except ValueError:  # its only one, with the name of the init field
        raise ValueError(f"{name} must be an absolute directory") from None
    except RuntimeError as exc:  # links in a circle, up to Python 3.12
        text = _IN_A_CIRCLE if "loop" in str(exc) else "the home folder after '~' is not known"
        raise ValueError(f"{name} cannot be used: {text}") from None


def _check_on_disk(name: str, path: Path) -> None:
    """Ask the file system. A knowledge base needs some room for its own files."""
    try:
        os.lstat(path / ".openkb" / "config.yaml")
    except OSError as exc:  # the folder need not exist
        if exc.errno == errno.ENAMETOOLONG:
            raise ValueError(f"{name} is too long for the file system of the server") from None
        if exc.errno == errno.ELOOP:  # from Python 3.13 on, ``resolve`` leaves it to us
            raise ValueError(f"{name} cannot be used: {_IN_A_CIRCLE}") from None
        if exc.errno == errno.ENOTDIR:
            raise ValueError(f"{name} cannot be used: a part of its path is a file") from None


def _check_can_create(name: str, path: Path) -> None:
    """Refuse a folder that the server may not create, before a part of it is there."""
    nearest = next(folder for folder in (path, *path.parents) if os.path.isdir(folder))
    if not os.access(nearest, os.W_OK | os.X_OK):
        raise ValueError(f"{name} cannot be used: the server may not write there")
