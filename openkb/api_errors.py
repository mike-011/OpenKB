"""What the REST API may say about the server: no raw errors, no full paths (#689)."""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse, Response

from openkb.add_failure import error_text

__all__ = [
    "EXCEPTION_HANDLERS",
    "error_text",
    "init_refusal",
    "refusal_text",
    "relative_path",
    "server_error",
]


def _writable(value: Any) -> Any:
    """``value`` with the parts that an answer cannot hold written as plain text.

    A request can hold NaN, infinity and half of a surrogate pair (``"\\ud800"``);
    an answer in UTF-8 and strict JSON cannot.
    """
    if isinstance(value, str):
        return value.encode("utf-8", "backslashreplace").decode("utf-8")
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {_writable(key): _writable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_writable(item) for item in value]
    return value


async def _invalid_request(request: Request, exc: Exception) -> JSONResponse:
    """The ``422`` of ``fastapi``. It repeats the refused value."""
    assert isinstance(exc, RequestValidationError)
    return JSONResponse({"detail": _writable(jsonable_encoder(exc.errors()))}, status_code=422)


async def _refused_request(request: Request, exc: Exception) -> Response:
    """The answer to an ``HTTPException``. Its text can name a value of the request."""
    assert isinstance(exc, StarletteHTTPException)
    exc.detail = _writable(exc.detail)
    return await http_exception_handler(request, exc)


# For ``FastAPI()``: an answer that cannot be written became a 500 (#945).
EXCEPTION_HANDLERS: dict[Any, Any] = {
    RequestValidationError: _invalid_request,
    StarletteHTTPException: _refused_request,
}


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


def init_refusal(exc: Exception, kb_name: str) -> str:
    """The ``detail`` of a ``400`` of init (#703)."""
    if isinstance(exc, FileExistsError) and exc.errno is None:  # from initialize_kb itself
        return f"Knowledge base already initialized: {kb_name.strip()}"
    if isinstance(exc, (FileExistsError, UnicodeError)):  # about a file of the server
        return error_text("Init", exc)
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


def generation_error(action: str, exc: Exception) -> dict[str, Any]:
    """The ``error`` event of a deck or skill run that ended with ``exc``.

    ``reason_code`` is there when the text is one for the user (#796).
    """
    from openkb.skill.generator import DeckCheckError
    from openkb.skill.workspace import OutputConflictError, OutputExistsError, OutputLinkError

    event: dict[str, Any] = {"event": "error", "code": 500, "message": str(exc)}
    if isinstance(exc, OutputConflictError):
        codes = {OutputExistsError: "exists", OutputLinkError: "link"}
        code = codes.get(type(exc), "in_use")
        return {**event, "code": 409, "reason_code": code}
    if isinstance(exc, DeckCheckError):
        return {**event, "reason_code": "check_failed"}
    return {**event, "message": error_text(action, exc)}
