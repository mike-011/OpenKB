"""Keep the login of a configured address out of error texts, logs and files (#950).

A proxy or a model address may hold a login: ``http://user:password@host``. When a
request fails, the text of the error comes from LiteLLM or its HTTP client and may
repeat the address, or only a part of the password (``Invalid port: 's3cret'`` for
a password with a "/" in it). No pattern finds such a part, so the parts of the
addresses that are set now are looked up in the text. ``openkb.login_links`` is the
counterpart for links that a user has typed.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import sys
import traceback
from urllib.parse import quote, unquote

HIDDEN = "***"
_NAMES = ("_PROXY", "_API_BASE", "_BASE_URL")
# A shorter part of a password is an everyday word or number: it is only cut out
# where an address was read ("Invalid port: '12'").
_SHORTEST = 4
# Addresses of REST requests, which no variable of the server holds.
_seen: set[str] = set()


def remember_address(address: str | None) -> None:
    """Note an address with a login that is not in the environment of this process."""
    if address and _login(address):
        _seen.add(address)


def _login(address: str) -> str:
    """All before the last "@", without the scheme; it may hold "/", "?" and "#"."""
    rest = address.strip().partition("://")
    plain = re.sub("[\uff20\ufe6b]", "@", rest[2] or rest[0])
    return plain.rpartition("@")[0]


def _logins() -> set[str]:
    addresses = [v for n, v in os.environ.items() if n.upper().endswith(_NAMES)]
    # Not imported for this: without LiteLLM no request was made.
    settings = vars(sys.modules["litellm"]) if "litellm" in sys.modules else {}
    addresses += [v for n, v in list(settings.items()) if n.endswith("api_base")]
    logins = {_login(a) for a in [*addresses, *_seen] if isinstance(a, str)}
    return logins - {""}


def _parts(login: str) -> set[str]:
    """Each text that gives away the password. The user name alone does not."""
    user, colon, password = login.partition(":")
    password = password if colon else user  # a token in place of the user name
    pieces = {password, *re.split(r"[/\\?#:@\[\]]", password)}
    pieces |= {unquote(piece) for piece in pieces}
    header = base64.b64encode(unquote(login).encode()).decode()
    return pieces | {quote(piece, safe="") for piece in pieces} | {header}


def without_address_logins(text: str) -> str:
    """*text* with ``***`` for each login, or part of a password, of a configured address."""
    for login in sorted(_logins(), key=len, reverse=True):
        for form in (login, unquote(login)):
            text = text.replace(f"{form}@", f"{HIDDEN}@")
            if ":" in form:
                text = text.replace(form, HIDDEN)
        for part in sorted(_parts(login) - {"", HIDDEN}, key=len, reverse=True):
            found = rf"(?<!\w){re.escape(part)}(?!\w)"
            if len(part) < _SHORTEST:
                found = rf"(?i:(?<=port: ['\"])){re.escape(part)}(?=['\"])"
            text = re.sub(found, HIDDEN, text)
    return text


def shown_error(exc: BaseException) -> str:
    """The text of *exc* for the console or a file."""
    return without_address_logins(str(exc))


def install_log_filter() -> None:
    """Cut the logins out of every log record of this process, tracebacks included.

    A record passes here before any handler, also one of LiteLLM or of the server.
    """
    before = logging.getLogRecordFactory()
    if getattr(before, "cuts_logins", False):
        return

    def record_without_logins(*args, **kwargs) -> logging.LogRecord:
        record = before(*args, **kwargs)
        if not _logins():
            return record
        try:
            message = record.getMessage()
        except Exception:  # malformed %-args: logging reports them itself
            return record
        shown = without_address_logins(message)
        if shown != message:
            record.msg, record.args = shown, ()
        if record.exc_info and record.exc_info[1] is not None:
            full = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            shown = without_address_logins(full)
            if shown != full:  # a handler would format the exception again
                record.exc_info, record.exc_text = None, shown
        return record

    record_without_logins.cuts_logins = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(record_without_logins)
