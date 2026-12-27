"""Refusals that repeat a value which an answer cannot hold (#945).

A request can hold NaN, infinity and half of a surrogate pair (``"\\ud800"``). An
answer, in UTF-8 and strict JSON, cannot. A refusal that named such a value could
not be written, and the client got a 500 instead of a reason.
"""

from __future__ import annotations

import math
import re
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
    """The ``422`` of ``fastapi``. It repeats the refused value."""
    exc = _without_secrets(exc)
    assert isinstance(exc, RequestValidationError)
    # Before the encoder, which fails on deep values and on bytes, and after it.
    detail = _writable(jsonable_encoder(_writable(exc.errors())))
    return JSONResponse({"detail": detail}, status_code=422)


async def _refused_request(request: Request, exc: Exception) -> Response:
    """The answer to an ``HTTPException``. Its text can name a value of the request."""
    assert isinstance(exc, HTTPException)
    exc.detail = _writable(exc.detail)
    return await http_exception_handler(request, exc)


# Names of fields that hold a key, or an address that can hold a login.
_SECRET_NAME = re.compile(r"key|token|secret|passw|credential|auth|base|url", re.IGNORECASE)
_MAX_LEVELS = 50  # of lists and objects in each other, far below the limit of Python


def _without_secrets(exc: Exception) -> Exception:
    """The refusal without the values that can hold a key (#964).

    ``fastapi`` repeats the ``input`` of every error. For a missing field and for a body
    that is no object, this is the whole request, with the key in it.
    """
    assert isinstance(exc, RequestValidationError)
    errors = []
    for error in exc.errors():
        names = [part for part in error["loc"] if isinstance(part, str)]
        whole = error["type"] == "missing" or len(error["loc"]) < 2
        if whole or any(_SECRET_NAME.search(name) for name in names):
            error = {key: value for key, value in error.items() if key != "input"}
        elif "input" in error:
            error = {**error, "input": _masked(error["input"])}
        errors.append(error)
    return RequestValidationError(errors)


def _masked(value: Any, level: int = 0) -> Any:
    if isinstance(value, (dict, list)) and level >= _MAX_LEVELS:
        return "..."
    if isinstance(value, dict):
        return {
            key: "***" if _SECRET_NAME.search(str(key)) else _masked(item, level + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_masked(item, level + 1) for item in value]
    return value


# The ``exception_handlers`` argument for ``FastAPI()``.
EXCEPTION_HANDLERS: dict[Any, Any] = {
    RequestValidationError: _invalid_request,
    HTTPException: _refused_request,
}
