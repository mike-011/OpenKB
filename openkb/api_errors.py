"""What the REST API may say about the server: no raw errors, no full paths (#689)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException

from openkb.add_failure import error_text

__all__ = ["error_text", "generation_error", "relative_path", "server_error"]


def server_error(action: str, exc: Exception) -> HTTPException:
    """The ``500`` answer for ``exc``; the full text goes to the server log."""
    return HTTPException(status_code=500, detail=error_text(action, exc))


def generation_error(action: str, exc: Exception) -> dict[str, Any]:
    """The ``error`` event of a deck or skill run that ended with ``exc``."""
    from openkb.skill.workspace import OutputConflictError

    if isinstance(exc, OutputConflictError):
        return {"event": "error", "code": 409, "message": str(exc)}
    return {"event": "error", "code": 500, "message": error_text(action, exc)}


def relative_path(path: Path | str | None, kb_dir: Path) -> str | None:
    """``path`` as seen from the knowledge base; only its name if it is outside.

    By the text of the path alone: every caller builds it from ``kb_dir``.
    """
    if path is None:
        return None
    try:
        return Path(path).relative_to(kb_dir).as_posix()
    except ValueError:
        return Path(path).name
