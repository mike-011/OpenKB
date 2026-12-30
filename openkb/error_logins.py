"""Keep the login of a configured address out of error texts, logs and files (#950).

A proxy or a model address may hold a login: ``http://user:password@host``. When a
request fails, the text of the error comes from LiteLLM or its HTTP client and may
repeat the address, or only a part of the password (``Invalid port: 's3cret'`` for
a password with a "/" in it). No pattern finds such a part, so the parts of the
addresses that are set now are looked up in the text. ``openkb.login_links`` is the
counterpart for links that a user has typed.

The API keys in use are cut out too: some servers repeat a refused key (#1070).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import sys
import threading
import traceback
from functools import lru_cache
from types import TracebackType
from typing import Any
from urllib.parse import unquote

HIDDEN = "***"
_NAMES = ("_PROXY", "_API_BASE", "_BASE_URL")
_AT = "[@\uff20\ufe6b]"
# A shorter part of a password is an everyday word or number: it is only cut out
# where an address was read ("Invalid port: '12'").
_SHORTEST = 4
# Addresses of REST requests, which no variable of the server holds.
_seen: set[str] = set()
_KEY_NAMES = (
    "_API_KEY",
    "_API_TOKEN",
    "_AUTH_TOKEN",
    "_ACCESS_KEY",
    "_SECRET",
    "_SECRET_KEY",
    "_BEDROCK",
)
# "ollama" or "not-needed" for a local server is an everyday word, no key.
_KEY = re.compile(r"(?=.*\d)(?=.*[^\W\d_])\S{12,}|\S{20,}")
# API keys of REST requests, which no variable of the server holds.
_seen_keys: set[str] = set()


def remember_address(address: str | None) -> None:
    """Note an address with a login that is not in the environment of this process."""
    if address and _login(address):
        _seen.add(address)


def remember_key(key: str | None) -> None:
    """Note an API key that is not in the environment of this process."""
    if key and _KEY.fullmatch(key.strip()):
        _seen_keys.add(key.strip())


def _keys() -> set[str]:
    names = [n for n in os.environ if n.upper().endswith(_KEY_NAMES)]
    values = [(os.environ.get(n) or "").strip() for n in names]  # another thread may unset one
    return {value for value in values if _KEY.fullmatch(value)} | set(tuple(_seen_keys))


def _login(address: str) -> str:
    """All before the last "@", without the scheme; it may hold "/", "?" and "#"."""
    if not re.search(_AT, address):
        return ""
    rest = address.strip().partition("://")
    return re.sub(_AT, "@", rest[2] or rest[0]).rpartition("@")[0]


@lru_cache(maxsize=1)
def _litellm_names(count: int) -> tuple[str, ...]:
    """The address settings of LiteLLM. It has about 2000 names: read again only for a new one."""
    return tuple(n for n in list(vars(sys.modules["litellm"])) if n.endswith("api_base"))


def _logins() -> set[str]:
    addresses: list[Any] = [os.environ.get(n) for n in os.environ if n.upper().endswith(_NAMES)]
    # Not imported for this: without LiteLLM no request was made.
    if (litellm := sys.modules.get("litellm")) is not None:
        settings = vars(litellm)
        addresses += [settings.get(n) for n in _litellm_names(len(settings))]
    # A copy of the set: another request may add to it now.
    logins = {_login(a) for a in [*addresses, *tuple(_seen)] if isinstance(a, str)}
    return logins - {""}


def _bytes(text: str) -> bytes:
    """*text* as in the environment, where a value may hold bytes that are not UTF-8."""
    try:
        return text.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:  # half of a character pair, from a YAML escape
        return text.encode("utf-8", "surrogatepass")


@lru_cache(maxsize=1024)
def _any_form(char: str) -> str:
    """A pattern for *char* as it is, with percent signs, and as ``repr`` or JSON writes it."""
    if char == "@":
        return f"(?:{_AT}|%40)"
    percent = "".join(f"%{byte:02X}" for byte in _bytes(char))
    forms = {char, repr(char)[1:-1], ascii(char)[1:-1], json.dumps(char)[1:-1]}
    if char in "'\"":
        forms.add(f"\\{char}")
    texts = "|".join(re.escape(form) for form in sorted(forms, key=len, reverse=True))
    return f"(?:{texts}|(?i:{percent}))"


@lru_cache(maxsize=256)
def _pattern(login: str) -> re.Pattern[str]:
    """Finds each text that gives away the password. The user name alone does not."""

    def written(text: str) -> str:
        return "".join(_any_form(char) for char in text)

    user, colon, password = login.partition(":")
    password = password if colon else user  # a token in place of the user name
    pieces = {password, *re.split(r"[/\\?#:@\[\]]", password)}
    pieces |= {unquote(piece) for piece in pieces}
    plain = unquote(login)
    pieces |= {base64.b64encode(_bytes(plain)).decode()}  # the "Basic" header
    pieces |= {base64.b64encode(plain.encode("latin-1", "replace")).decode()}  # of requests
    found = [written(form) + ("" if colon else f"(?={_AT})") for form in (login, plain)]
    for piece in sorted(pieces - {"", HIDDEN}, key=len, reverse=True):
        if len(piece) < _SHORTEST:
            found.append(rf"(?i:(?<=port: ['\"])){written(piece)}(?=['\"])")
        else:
            found.append(rf"(?<!\w){written(piece)}(?!\w)")
    return re.compile("|".join(found))


def without_address_logins(text: str) -> str:
    """*text* with ``***`` for each API key and each login, or part of a password, of an address.

    It never raises: it runs while an error is reported and would hide that error.
    """
    try:
        for login in sorted(_logins(), key=len, reverse=True):
            text = _pattern(login).sub(HIDDEN, text)
        for key in sorted(_keys(), key=len, reverse=True):
            text = text.replace(key, HIDDEN)
        return text
    except Exception as exc:  # any fault of this module: see above; the text may hold a login
        return f"(text not shown: the login in it could not be cut out, {type(exc).__name__})"


def shown_error(exc: BaseException) -> str:
    """The text of *exc* for the console or a file."""
    return without_address_logins(str(exc))


def _clean_argument(value: object) -> object:
    """*value* itself, or its clean text if its text holds a login."""
    if value is None or isinstance(value, (bool, int, float)):
        return value  # "%d" needs the number
    text = str(value)
    shown = without_address_logins(text)
    return value if shown == text else shown


def _clean_message(record: logging.LogRecord) -> None:
    message = record.getMessage()
    shown = without_address_logins(message)
    if shown == message:
        return
    # The access log of uvicorn reads the arguments: they keep their number and order.
    if isinstance(record.args, tuple):
        record.args = tuple(_clean_argument(value) for value in record.args)
        if without_address_logins(message := record.getMessage()) == message:
            return
    record.msg, record.args = shown, ()


def install_log_filter() -> None:
    """Cut the logins out of every log record of this process, tracebacks included.

    A record passes here before any handler, also one of LiteLLM or of the server.
    """
    before = logging.getLogRecordFactory()
    if getattr(before, "cuts_logins", False):
        return

    def record_without_logins(*args, **kwargs) -> logging.LogRecord:
        record = before(*args, **kwargs)
        if not (_logins() or _keys()):
            return record
        try:
            _clean_message(record)
        except Exception:  # malformed %-args: logging reports them itself, with their values
            if isinstance(record.args, tuple):
                record.args = tuple(_clean_argument(value) for value in record.args)
        if record.exc_info and record.exc_info[1] is not None:
            full = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            shown = without_address_logins(full)
            if shown != full:  # a handler would format the exception again
                record.exc_info, record.exc_text = None, shown
        return record

    record_without_logins.cuts_logins = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(record_without_logins)


def _printed_clean(exc: BaseException | None, trace: TracebackType | None) -> bool:
    """Print the traceback of *exc* without logins; False if there is none in it."""
    if exc is None:
        return False
    full = "".join(traceback.format_exception(type(exc), exc, trace))
    shown = without_address_logins(full)
    if shown == full:
        return False
    if sys.stderr is not None:
        sys.stderr.write(shown if shown.endswith("\n") else f"{shown}\n")
    return True


def install_error_hooks() -> None:
    """Cut the logins out of the traceback of an error that nobody catches.

    Every other error is left to the hooks that were there before.
    """
    if getattr(sys.excepthook, "cuts_logins", False):
        return
    of_process, of_thread = sys.excepthook, threading.excepthook

    def process_hook(kind, exc, trace) -> None:
        if not _printed_clean(exc, trace):
            of_process(kind, exc, trace)

    def thread_hook(args) -> None:
        if args.exc_type is SystemExit or not _printed_clean(args.exc_value, args.exc_traceback):
            of_thread(args)

    process_hook.cuts_logins = True  # type: ignore[attr-defined]
    sys.excepthook, threading.excepthook = process_hook, thread_hook
