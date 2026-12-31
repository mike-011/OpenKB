"""Why a file was not added, as a short text that is safe to show to a user (#665).

The command line prints the exception itself. The REST API must not: it can
hold a path of the server, a key or a raw answer of a model provider. So the
exception is only used to pick one of the fixed texts below.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.request import getproxies, proxy_bypass

import httpx
import openai

from openkb.login_links import traceback_without_logins
from openkb.schema import LinkedRawError, LinkOutsideError


@dataclass(frozen=True)
class TooLong:
    """Why a request is over ``context_length``: our own text and numbers (#708).

    Safe to show, unlike the exception that carries it as ``too_long``.
    """

    text: str
    numbers: dict[str, int]  # size, limit, context_length


#: ``reason_code`` of an API answer -> English text. The web interface has its
#: own texts for the same codes (``kb:upload.failReason``).
REASONS = {
    "unsupported": "the file type is not supported",
    "online_only": "it is only in Google Drive, such as a Google Doc; save it as a file there, "
    "for example as .docx",
    "empty": "the file is empty",
    "no_text": "the file has no text; if it is a scan, run text recognition (OCR) on it first",
    "password": "the file is protected by a password; remove the password and add it again",
    "unreadable": "the file could not be read; it may be damaged or protected by a password",
    "raw_edited": "the copy of the document in raw/ was edited by hand, so nothing was changed; "
    "move that file out of raw/ to keep the edit, or replace it with overwrite_raw "
    "(openkb add --overwrite-raw)",
    "model_key": "the model provider refused the API key; check the key in the settings",
    "model_not_found": "the model was not found; check the model name in the settings",
    "model_rate_limit": "the model provider is over its request limit; try again later",
    "model_unreachable": "the model provider did not answer; try again later",
    "model_refused": "the model server, or the proxy in front of it, refuses connections; start "
    "it or correct its address in the settings, then try again",
    "not_tried": "not tried, because the model server refused the connection for an earlier "
    "file; add this one again when it runs",
    "document_too_long": "the text is too long for the model; choose a model with a larger context",
    "answer_cut_off": "the answer of the model was cut off at its length limit",
    "no_summaries": "the model gave no summary for most sections of the document; choose "
    "another model in the settings and add the file again",
    "model_error": "the model provider returned an error; see the server log",
    "xls_unreadable": "the .xls file could not be read; it may be damaged or protected by a "
    "password; open it in Excel or LibreOffice, save it as .xlsx and add that file",
    "link_outside": "a page of the wiki or the folder raw/ is a link to a place outside; replace "
    "the link with a copy of what it leads to",
    "storage": "the server could not read or write its files; see the server log",
    "partial": "an earlier add is incomplete; remove the document and add it again",
    "internal": "see server logs",
}

#: ``warning_code`` of an API answer: what to check in a file that was added.
#: The web interface has its own texts for the same codes (``kb:upload.warning``).
WARNINGS = {
    "xls_other_reader": "The reader for .xls files could not be used, so another one read this "
    "file. Check the result: empty rows and columns are kept, and dates and numbers can look "
    "different",
    "cloud_pages_missing": "PageIndex Cloud gave no text for these pages: {pages}. The other "
    "pages are used. Check the missing ones in the original",
    "summaries_missing": "The model gave no summary for {missing} of {sections} sections, so "
    "their summary is the start of their text. To repeat it, remove the document and add it "
    "again",
}


@dataclass(frozen=True)
class AddWarning:
    """What to check in a file that was added; safe to show to a user."""

    code: str  # a key of ``WARNINGS``
    details: dict[str, str] | None = None  # the values for the text

    @property
    def text(self) -> str:
        return f"{WARNINGS[self.code].format(**(self.details or {}))}."


_warning: ContextVar[AddWarning | None] = ContextVar("openkb_add_warning", default=None)
_code: ContextVar[str | None] = ContextVar("openkb_add_failure", default=None)
_too_long: ContextVar[TooLong | None] = ContextVar("openkb_add_too_long", default=None)
_kept: ContextVar[str | None] = ContextVar("openkb_add_kept", default=None)
_refused: ContextVar[str | None] = ContextVar("openkb_add_refused", default=None)
_raw_linked: ContextVar[bool] = ContextVar("openkb_add_raw_linked", default=False)


def error_text(action: str, exc: BaseException) -> str:
    """Log ``exc`` in full and return the fixed text for an API client (#689).

    Only a login in a link is cut out of the log (#888).
    """
    logging.getLogger(__name__).error("%s failed\n%s", action, traceback_without_logins(exc))
    too_long = _too_long_of(exc)
    for error in _chain(exc):
        # This attribute holds only the fixed text of the refusal (#1036).
        if type(error).__name__ == "ToolsNotSupported":
            return f"{action} failed: {error.public_text}"  # type: ignore[attr-defined]
    reason = too_long.text if too_long else REASONS[_classify(exc, reading=False)]
    return f"{action} failed: {reason}"


def forget_failure() -> None:
    """Drop the reason of an earlier add; call it when an add starts."""
    _code.set(None)
    _too_long.set(None)
    _kept.set(None)
    _refused.set(None)
    _raw_linked.set(False)
    _warning.set(None)


def note_warning(code: str, **details: str) -> None:
    """Keep what to check when the current add works, a key of ``WARNINGS`` (#958)."""
    _warning.set(AddWarning(code, details or None))


def add_warning() -> AddWarning | None:
    return _warning.get()


def note_kept(text: str) -> None:
    """Keep which file of the user the failed add left alone (#741); no server paths."""
    _kept.set(text)


def with_kept(message: str) -> str:
    return f"{message}. {kept}" if (kept := _kept.get()) else message


def note_failure(cause: BaseException | str, *, reading: bool = False) -> None:
    """Keep why the current add failed: an exception, or a code of ``REASONS``.

    ``reading`` says that the file was being converted when it happened.
    """
    _code.set(cause if isinstance(cause, str) else _classify(cause, reading))
    _too_long.set(None if isinstance(cause, str) else _too_long_of(cause))
    _refused.set(None if isinstance(cause, str) else refused_by(cause))
    _raw_linked.set(
        not isinstance(cause, str) and any(isinstance(e, LinkedRawError) for e in _chain(cause))
    )


def failure_code() -> str:
    return _code.get() or "internal"


def failure_message(name: str) -> str:
    """The ``message`` of a failed file in an API answer."""
    code = failure_code()
    if code == "internal":
        return with_kept(f"Failed to add: {name} ({REASONS[code]})")
    return with_kept(f"Failed to add: {name}: {_reason(code)}")


def skip_code() -> str | None:
    """Why the last add skipped its file: ``empty``, ``no_text`` (#680) or
    ``document_too_long`` (#708).

    ``None`` when the file is already in the knowledge base.
    """
    return _code.get()


def skip_message(name: str, code: str) -> str:
    """The text for a file that will not be processed."""
    return with_kept(f"Not processed: {name}: {_reason(code)}")


def too_long_text() -> str | None:
    """Why the last document was over ``context_length``, or ``None`` (#708)."""
    too_long = _too_long.get()
    return too_long.text if too_long else None


def refused_server() -> str | None:
    """What refused the connection of the last add, see :func:`refused_by` (#1045)."""
    return _refused.get()


def raw_is_linked() -> bool:
    """Whether the last add was refused because ``raw/`` leads out of the knowledge base.

    To try again does not help, so a file that was saved for this add can go (#1137).
    """
    return _raw_linked.get()


def stop_text(refused: str | None, rest: int, what: str = "file(s)") -> str:
    """Why the ``rest`` is not tried, or nothing: the next one would fail the same way."""
    if not refused or not rest:
        return ""
    return (
        f"Stopped: {refused} refuses connections, so {rest} more {what} were not tried.\n"
        "Start the server or correct its address, then run the same command again."
    )


def reason_details() -> dict[str, int] | None:
    """The numbers that belong to the reason of the last add, if it has any."""
    too_long = _too_long.get()
    return too_long.numbers if too_long else None


def _reason(code: str) -> str:
    return (code == "document_too_long" and too_long_text()) or REASONS[code]


def _too_long_of(exc: BaseException) -> TooLong | None:
    return next((e.too_long for e in _chain(exc) if hasattr(e, "too_long")), None)


def refused_by(exc: BaseException) -> str | None:
    """``the model server at <address>`` or ``the proxy at <address>`` when nothing listens there.

    Scheme, host and port only: the address in the settings can hold a login.
    """
    url = None
    for error in _chain(exc):
        if isinstance(error, httpx.ConnectError):
            with suppress(RuntimeError):  # httpx: made without a request
                url = error.request.url
        elif url is not None and isinstance(error, ConnectionRefusedError):
            return _proxy_of(url) or f"the model server at {_origin(url)}"
    return None


def _origin(url: httpx.URL) -> str:
    return str(url.copy_with(userinfo=b"", raw_path=b"/", fragment=None)).rstrip("/")


def _proxy_of(url: httpx.URL) -> str | None:
    """The proxy of the environment that a request to ``url`` goes to (#1091)."""
    proxies = getproxies()
    proxy = proxies.get(url.scheme) or proxies.get("all")
    # Also without the port and the brackets of an IPv6 address: NO_PROXY=::1.
    if not proxy or proxy_bypass(url.netloc.decode()) or proxy_bypass(url.host):
        return None
    try:
        return f"the proxy at {_origin(httpx.URL(proxy if '://' in proxy else f'http://{proxy}'))}"
    except httpx.InvalidURL:
        return "the proxy"


def _chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _classify(exc: BaseException, reading: bool) -> str:
    if refused_by(exc):
        return "model_refused"
    for error in _chain(exc):
        # By name, as in ``_model_code``: the converter is costly to import.
        if type(error).__name__ == "PdfPasswordError":
            return "password"
        if type(error).__name__ == "RawEditedError":
            return "raw_edited"
        if code := _model_code(error):
            return code
        if isinstance(error, LinkOutsideError):
            return "link_outside"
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
    if name == "NoSummariesError":
        return "no_summaries"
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
