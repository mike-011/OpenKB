"""Per-file DEBUG capture for the ``add`` pipeline, safe for parallel adds."""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from contextvars import ContextVar
from pathlib import Path

from openkb.log_redaction import SecretRedactingFilter

# Per-KB directory holding per-file ``add`` debug logs, a sibling of raw/,
# sources/, wiki/.
DEBUG_LOGS_DIRNAME = "logs"

_capture: ContextVar[object | None] = ContextVar("openkb_debug_capture", default=None)

# The ``openkb`` logger's level is process-wide: the first capture raises it and
# the last one to finish puts it back, in whatever order they end.
_lock = threading.Lock()
_active = 0
_level_before = logging.NOTSET


def _enter_debug_level(logger: logging.Logger) -> None:
    global _active, _level_before
    with _lock:
        if not _active:
            _level_before = logger.level
            logger.setLevel(logging.DEBUG)
        _active += 1


def _leave_debug_level(logger: logging.Logger) -> None:
    global _active
    with _lock:
        _active -= 1
        if not _active:
            logger.setLevel(_level_before)


def debug_requested() -> bool:
    """Whether the caller asked for DEBUG (``-v``), ignoring running captures."""
    logger = logging.getLogger("openkb")
    with _lock:
        if not _active:
            return logger.isEnabledFor(logging.DEBUG)
        level = _level_before or logging.getLogger().getEffectiveLevel()
    return level <= logging.DEBUG


@contextlib.contextmanager
def per_file_debug_log(kb_dir: Path, file_path: Path, *, enabled: bool):
    """Redirect DEBUG logging for one ``add``-pipeline file to its own log file.

    When ``enabled`` (from ``-v``/``--verbose`` or the KB's ``debug: true``
    config key — see ``_add_single_file_locked``), every ``openkb.*`` log
    record produced while this context is active (conversion, PageIndex
    indexing, LLM compilation) is additionally written to
    ``kb_dir/logs/<file_path.name>.log``, overwriting any log from a previous
    run of the same file. The console is untouched: ``_configure_console_logging``
    already caps its handler at WARNING, so this is purely additive. Records
    are redacted (API keys, Authorization headers) by a
    :class:`~openkb.log_redaction.SecretRedactingFilter` on the handler, and
    the file is created ``0600`` — the log is kept on failure and must never
    persist credentials or be readable by other users (#242). A no-op
    (yields ``None`` immediately) when ``enabled`` is falsy, so callers can use
    this unconditionally without branching.

    Yields the log file's path (or ``None`` when disabled) so the caller can
    decide, once the outcome of the add is known and this context has already
    closed the file handler, whether to keep or delete it — see
    ``_add_single_file_locked``, which deletes it only on ``"added"``.
    """
    if not enabled:
        yield None
        return

    logs_dir = kb_dir / DEBUG_LOGS_DIRNAME
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / f"{file_path.name}.log"

    # The log is kept on failure and can carry request context, so it must
    # never be group/world-readable: create it owner-only (0600) before the
    # handler opens it, and force the mode even if an earlier run left a
    # laxer-mode file behind (#242). FileHandler alone would create it with
    # the process umask (0664 in the reviewer's repro).
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.close(fd)
    os.chmod(log_path, 0o600)

    file_handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s: %(message)s"))
    # One redaction filter at the handler covers every call site — e.g. the
    # `LLM kwargs` DEBUG dump would otherwise persist credentials (#242).
    # Handler filters also see child-logger records, logger filters do not.
    file_handler.addFilter(SecretRedactingFilter())
    token = object()
    # Only records emitted in this context: parallel adds share the logger, so
    # without this one KB's records land in another KB's file (#237). asyncio
    # tasks and Starlette's threadpool carry the context along.
    file_handler.addFilter(lambda record: _capture.get() is token)

    openkb_logger = logging.getLogger("openkb")
    reset = _capture.set(token)
    _enter_debug_level(openkb_logger)
    openkb_logger.addHandler(file_handler)
    try:
        yield log_path
    finally:
        openkb_logger.removeHandler(file_handler)
        file_handler.close()
        _leave_debug_level(openkb_logger)
        _capture.reset(reset)
