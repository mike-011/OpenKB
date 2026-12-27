"""Read a settings file (``config.yaml``, ``global.yaml``) or say why not.

Every loader of the two files goes through :func:`read_settings`, so a broken
file ends a command with one line instead of a traceback. The file is only
read here, never rewritten.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click
import yaml


class ConfigFileError(click.ClickException):
    """A settings file cannot be read.

    Click prints it as ``Error: ...`` with exit code 1. The REST API answers
    with :attr:`public_message`, which names the file but not its folder. Not
    a ``ValueError``: handlers for wrong input must not take it for a mistake
    of the request.
    """

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"Cannot read {path}: {reason}")
        self.public_message = f"Cannot read {path.name}: {reason}"


def read_settings(path: Path) -> Any:
    """Return the document in *path*; :class:`ConfigFileError` if it cannot be read."""
    try:
        with path.open("r", encoding="utf-8") as fh:
            return yaml.safe_load(fh)
    except Exception as exc:  # the loader raises more than YAMLError, e.g. for 2026-02-30
        raise ConfigFileError(path, _reason(exc)) from exc


def _reason(exc: Exception) -> str:
    """The reason in one line, with line and column when the loader gives them."""
    mark = getattr(exc, "problem_mark", None)
    if mark is not None:
        problem = getattr(exc, "problem", None) or "invalid YAML"
        text = f"{problem} (line {mark.line + 1}, column {mark.column + 1})"
    elif isinstance(exc, yaml.reader.ReaderError):  # its own text holds the full path
        text = f"{exc.reason} (position {exc.position})"
    elif isinstance(exc, OSError):
        text = exc.strerror or type(exc).__name__
    else:
        text = str(exc) or type(exc).__name__
    return " ".join(text.split())
