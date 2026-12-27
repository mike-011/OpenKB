"""What the REST API may say about the server: no raw errors, no full paths (#689)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from openkb.add_failure import error_text
from openkb.shown_value import shown

__all__ = [
    "error_text",
    "init_refusal",
    "invalid_setting",
    "refusal_text",
    "relative_path",
    "server_error",
]


def server_error(action: str, exc: Exception) -> HTTPException:
    """The ``500`` answer for ``exc``; the full text goes to the server log."""
    return HTTPException(status_code=500, detail=error_text(action, exc))


def refusal_text(action: str, exc: Exception, check: Callable[[], object]) -> str:
    """The ``detail`` of a ``400``: why ``check`` refuses the request, else a fixed text.

    ``check`` tests the request alone, so its text holds nothing of the server.
    The text of ``exc`` can hold a path and goes to the server log only.
    """
    try:
        check()
    except ValueError as refused:
        return str(refused)
    return error_text(action, exc)


def invalid_setting(exc: ValidationError) -> str:
    """Why a setting is refused. The text of ``exc`` itself holds the value (#968)."""
    first = exc.errors(include_input=False)[0]
    field = ".".join(str(part) for part in first["loc"]) or "config"
    return f"Invalid value for config field '{field}': {first['msg']}"


def init_refusal(exc: Exception, kb_name: str) -> str:
    """The ``detail`` of a ``400`` of init (#703)."""
    if isinstance(exc, FileExistsError) and exc.errno is None:  # from initialize_kb itself
        return f"Knowledge base already initialized: {shown(kb_name.strip())}"
    if isinstance(exc, (FileExistsError, UnicodeError)):  # about a file of the server
        return error_text("Init", exc)
    if isinstance(exc, ValidationError):
        return invalid_setting(exc)
    return str(exc)  # a check of a value of the request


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


def generation_error(action: str, exc: Exception, name: str) -> dict[str, Any]:
    """The ``error`` event of a deck or skill run that ended with ``exc``.

    ``reason_code`` is there when the text is one for the user (#796). ``name`` is the
    name of the deck or skill, which that text holds.
    """
    from openkb.skill.generator import DeckCheckError
    from openkb.skill.workspace import OutputConflictError, OutputExistsError, OutputLinkError

    event: dict[str, Any] = {
        "event": "error",
        "code": 500,
        "message": str(exc).replace(name, shown(name)),
    }
    if isinstance(exc, OutputConflictError):
        codes = {OutputExistsError: "exists", OutputLinkError: "link"}
        code = codes.get(type(exc), "in_use")
        return {**event, "code": 409, "reason_code": code}
    if isinstance(exc, DeckCheckError):
        return {**event, "reason_code": "check_failed"}
    return {**event, "message": error_text(action, exc)}
