"""Read a settings file: ``config.yaml`` and ``global.yaml``.

Every loader of the two files goes through this module, so a file that cannot
be read ends a command with one line instead of a traceback. A file is only
read here, never rewritten.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

import click
import yaml

logger = logging.getLogger(__name__)


class ConfigError(click.ClickException):
    """A settings file that cannot be read.

    Click prints it as ``Error: ...`` with exit code 1. The REST API answers
    with :attr:`public_message`, which names the file but not its folder. Not
    a ``ValueError``: handlers for wrong input must not take it for a mistake
    of the request.
    """

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"Cannot read {path}: {reason}")
        self.public_message = f"Cannot read {path.name}: {reason}"


@lru_cache
def _warn_not_mapping(path: Path, mtime_ns: int) -> None:
    """Say it once per version of the file: one command reads it several times."""
    logger.warning("config: %s is not 'key: value' lines — ignoring the file.", path)


def parse_settings(path: Path) -> Any:
    """Return the document in *path* as it is; :class:`ConfigError` if it cannot be read."""
    try:
        with path.open("r", encoding="utf-8") as fh:
            return yaml.safe_load(fh)
    except Exception as exc:  # the loader raises more than YAMLError, e.g. for 2026-02-30
        raise ConfigError(path, _reason(exc)) from exc


def read_mapping(path: Path) -> dict[str, Any]:
    """The settings of a file that is about to be changed or listed.

    A file without ``key: value`` lines is an error here: taking it as empty
    would let the next write replace it.
    """
    data = parse_settings(path)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(path, "the file is not 'key: value' lines")
    return data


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


def _read_yaml(path: Path) -> Any:
    """Parse a settings file; one that holds no ``key: value`` lines counts as empty."""
    data = parse_settings(path)
    if data is None or isinstance(data, dict):
        return data
    _warn_not_mapping(path, path.stat().st_mtime_ns)
    return None


def _as_threshold(value: Any) -> int | float | None:
    """``pageindex_threshold`` as a number; ``'20'`` counts, other text does not."""
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            pass
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    if value is not None:
        logger.warning(
            "config: 'pageindex_threshold' must be a number, got %r — ignoring it.", value
        )
    return None
