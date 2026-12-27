"""Refusals that repeat a value which an answer cannot hold (#945).

A request can hold NaN, infinity and half of a surrogate pair (``"\\ud800"``). An
answer, in UTF-8 and strict JSON, cannot. A refusal that named such a value could
not be written, and the client got a 500 instead of a reason.
"""

from __future__ import annotations

import math
from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response

# Lists and objects inside each other; deeper ones end the encoder with an error (#958).
_MAX_DEPTH = 50


def _writable(value: Any, depth: int = 0) -> Any:
    """``value`` with the parts that an answer cannot hold written as plain text."""
    if isinstance(value, bytes):  # a body that was not sent as JSON
        value = value.decode("utf-8", "replace")
    if isinstance(value, (dict, list, tuple)) and depth >= _MAX_DEPTH:
        return "..."
    if isinstance(value, str):
        return value.encode("utf-8", "backslashreplace").decode("utf-8")
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {_writable(key): _writable(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_writable(item, depth + 1) for item in value]
    return value


async def _invalid_request(request: Request, exc: Exception) -> JSONResponse:
    """The ``422`` of ``fastapi``: the field, the type of the error and what is expected.

    Without the refused value: a key or a password can be in any field and in any form,
    and the client knows what it sent (#964, #968).
    """
    assert isinstance(exc, RequestValidationError)
    errors = [{k: v for k, v in error.items() if k != "input"} for error in exc.errors()]
    return JSONResponse({"detail": _writable(jsonable_encoder(_writable(errors)))}, 422)


async def _refused_request(request: Request, exc: Exception) -> Response:
    """The answer to an ``HTTPException``. Its text can name a value of the request."""
    assert isinstance(exc, HTTPException)
    exc.detail = _writable(exc.detail)
    return await http_exception_handler(request, exc)


# The ``exception_handlers`` argument for ``FastAPI()``.
EXCEPTION_HANDLERS: dict[Any, Any] = {
    RequestValidationError: _invalid_request,
    HTTPException: _refused_request,
}
