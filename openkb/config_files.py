"""Read the values of a settings file: ``config.yaml`` and ``global.yaml``."""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

import click
import yaml

logger = logging.getLogger(__name__)


class ConfigError(click.ClickException):
    """A settings file that cannot be read; the CLI prints it without a traceback."""


@lru_cache
def _warn_not_mapping(path: Path, mtime_ns: int) -> None:
    """Say it once per version of the file: one command reads it several times."""
    logger.warning("config: %s is not 'key: value' lines — ignoring the file.", path)


def _read_yaml(path: Path) -> Any:
    """Parse a settings file; a typing mistake names the file and the line."""
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        if data is None or isinstance(data, dict):
            return data
        _warn_not_mapping(path, path.stat().st_mtime_ns)
        return None
    except yaml.MarkedYAMLError as exc:
        line = f", line {exc.problem_mark.line + 1}" if exc.problem_mark else ""
        raise ConfigError(f"Cannot read {path}{line}: {exc.problem}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc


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
