"""Why a file was not added, as a short text that is safe to show to a user (#665).

The command line prints the exception itself. The REST API must not: it can
hold a path of the server, a key or a raw answer of a model provider. So the
exception is only used to pick one of the fixed texts below.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextvars import ContextVar

import openai

#: ``reason_code`` of an API answer -> English text. The web interface has its
#: own texts for the same codes (``kb:upload.failReason``).
REASONS = {
    "unsupported": "the file type is not supported",
    "empty": "the file is empty",
    "no_text": "the file has no text; if it is a scan, run text recognition (OCR) on it first",
    "unreadable": "the file could not be read; it may be damaged or protected by a password",
    "model_key": "the model provider refused the API key; check the key in the settings",
    "model_not_found": "the model was not found; check the model name in the settings",
    "model_rate_limit": "the model provider is over its request limit; try again later",
    "model_unreachable": "the model provider did not answer; try again later",
    "document_too_long": "the text is too long for the model; choose a model with a larger context",
    "answer_cut_off": "the answer of the model was cut off at its length limit",
    "model_error": "the model provider returned an error; see the server log",
    "storage": "the server could not read or write its files; see the server log",
    "partial": "an earlier add is incomplete; remove the document and add it again",
    "internal": "see server logs",
}

_code: ContextVar[str | None] = ContextVar("openkb_add_failure", default=None)


def error_text(action: str, exc: BaseException) -> str:
    """Log ``exc`` in full and return the fixed text for an API client (#689)."""
    logging.getLogger(__name__).error("%s failed", action, exc_info=exc)
    return f"{action} failed: {REASONS[_classify(exc, reading=False)]}"


def forget_failure() -> None:
    """Drop the reason of an earlier add; call it when an add starts."""
    _code.set(None)


def note_failure(cause: BaseException | str, *, reading: bool = False) -> None:
    """Keep why the current add failed: an exception, or a code of ``REASONS``.

    ``reading`` says that the file was being converted when it happened.
    """
    _code.set(cause if isinstance(cause, str) else _classify(cause, reading))


def failure_code() -> str:
    return _code.get() or "internal"


def failure_message(name: str) -> str:
    """The ``message`` of a failed file in an API answer."""
    code = failure_code()
    if code == "internal":
        return f"Failed to add: {name} ({REASONS[code]})"
    return f"Failed to add: {name}: {REASONS[code]}"


def skip_code() -> str | None:
    """Why the last add skipped its file: ``empty`` or ``no_text`` (#680).

    ``None`` when the file is already in the knowledge base.
    """
    return _code.get()


def skip_message(name: str, code: str) -> str:
    """The text for a file that will not be processed."""
    return f"Not processed: {name}: {REASONS[code]}"


def _chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _classify(exc: BaseException, reading: bool) -> str:
    for error in _chain(exc):
        if code := _model_code(error):
            return code
        if isinstance(error, OSError) and error.errno is not None:
            return "storage"
    if reading:
        return "unreadable"
    return "internal"


def _model_code(error: BaseException) -> str | None:
    """The code for an error of the model provider, or ``None``."""
    # By name: these live in modules that are costly or circular to import.
    name = type(error).__name__
    if name == "TruncatedResponseError":
        return "answer_cut_off"
    if name == "TransientStreamError":
        return "model_unreachable"
    if name == "ContextWindowExceededError":
        return "document_too_long"
    if not isinstance(error, openai.OpenAIError):
        return None
    if isinstance(error, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return "model_key"
    if isinstance(error, openai.NotFoundError):
        return "model_not_found"
    if isinstance(error, openai.RateLimitError):
        return "model_rate_limit"
    status = getattr(error, "status_code", None) or 0
    if isinstance(error, openai.APIConnectionError) or status >= 500:
        return "model_unreachable"
    return "model_error"
