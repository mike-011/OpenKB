"""What the REST API may say about the server: no raw errors, no full paths (#689)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException

from openkb.add_failure import error_text

__all__ = ["error_text", "relative_path", "server_error"]


def server_error(action: str, exc: Exception) -> HTTPException:
    """The ``500`` answer for ``exc``; the full text goes to the server log."""
    return HTTPException(status_code=500, detail=error_text(action, exc))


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


def generation_error(action: str, exc: Exception) -> dict[str, Any]:
    """The ``error`` event of a deck or skill run that ended with ``exc``.

    ``reason_code`` is there when the text is one for the user (#796).
    """
    from openkb.skill.generator import DeckCheckError
    from openkb.skill.workspace import OutputConflictError, OutputExistsError

    event: dict[str, Any] = {"event": "error", "code": 500, "message": str(exc)}
    if isinstance(exc, OutputConflictError):
        code = "exists" if isinstance(exc, OutputExistsError) else "in_use"
        return {**event, "code": 409, "reason_code": code}
    if isinstance(exc, DeckCheckError):
        return {**event, "reason_code": "check_failed"}
    return {**event, "message": error_text(action, exc)}
