"""Cut the login out of links before a typed line is written to disk (#843, #888).

What a login is, :func:`openkb.url_ingest.has_login` says. ``hide_login`` there
is for one path in a message and hides more than is right for a whole text.
"""

from __future__ import annotations

import re
import traceback
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openkb.error_logins import without_address_logins
from openkb.url_ingest import has_login

if TYPE_CHECKING:
    from prompt_toolkit.history import FileHistory

# One link: it ends at a space, at a character that no URL holds, or at the next
# link. Mistyped slashes ("https:/", "https:\\") and other schemes count too.
# A host name with a dot ends the link at a separator when a plain mail address
# follows without a space ("|https://a.org|me@b.org|"). With any other character
# on the way to the "@", or a second "@" before the link ends, it could be a login
# with a password ("https://corp.local;alice@corp:pw@h.org"): then it is one link.
_LINK_RE = re.compile(
    r"(https?:[/\\]*|(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{1,20}:[/\\]+)"
    r"((?:[\w-]+\.)+[\w-]+(?=[|),;'\]}\[({]+[\w.+-]+[@\uff20\ufe6b](?:[\w-]+\.)+\w"
    r"(?!(?:(?!https?:[/\\])[^\s\"<>])*[@\uff20\ufe6b]))"
    r'|(?:(?!https?:[/\\])[^\s"<>])+)',
    re.IGNORECASE,
)


# A link with another scheme inside what looks like one link: "|https://a.org|ftp://u:p@h|".
_INNER_LINK_RE = re.compile(
    r"(?<![a-z0-9+.-])((?!https?:)[a-z][a-z0-9+.-]{1,20}:[/\\]+)"
    r"((?:(?!(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{1,20}:[/\\])[^\s\"<>])+)",
    re.IGNORECASE,
)


def _has_password(rest: str) -> bool:
    """True for ``user:password@…``. Plain searches: a pattern took 16 s for 60,000 colons."""
    plain = re.sub("[\uff20\ufe6b]", "@", rest)
    # The user name may hold an "@" itself: ``me@corp.com:password@host``.
    if ":" in re.split(r"[/?#]", plain, maxsplit=1)[0].rpartition("@")[0]:
        return True
    user, _, after = plain.partition(":")
    return not set("@/") & set(user) and "@" in after


def _cut_login(match: re.Match[str]) -> str:
    scheme, rest = match.groups()
    # Without a password it may be a plain user name, as in ssh://git@host/x.
    if not scheme.lower().startswith("http") and not _has_password(rest):
        return match.group()
    while has_login(f"https://{rest}"):
        plain = re.sub("[\uff20\ufe6b]", "@", rest)
        host = re.split(r"[/?#]", plain, maxsplit=1)[0]
        # A "/", "?" or "#" in the password ends the host early: then the "@" is further on.
        end = host.rfind("@") if "@" in host else plain.rfind("@")
        rest = rest[end + 1 :]
    return scheme + rest


def without_logins(value: Any) -> Any:
    """``value`` (a string, or lists and dicts with strings) without logins in links."""
    if isinstance(value, str):
        return _INNER_LINK_RE.sub(_cut_login, _LINK_RE.sub(_cut_login, value))
    if isinstance(value, list):
        return [without_logins(item) for item in value]
    if isinstance(value, dict):
        return {key: without_logins(item) for key, item in value.items()}
    return value


def traceback_without_logins(exc: BaseException) -> str:
    """The traceback of ``exc`` for a log. A model provider may repeat the question in it."""
    full = "".join(traceback.format_exception(exc)).rstrip()
    return without_logins(without_address_logins(full))


def login_free_history(path: Path) -> FileHistory:
    """The prompt's history file, written without logins.

    The running chat still recalls the line as it was typed.
    """
    from prompt_toolkit.history import FileHistory

    class _LoginFreeHistory(FileHistory):
        def store_string(self, string: str) -> None:
            super().store_string(without_logins(string))

    return _LoginFreeHistory(str(path))
