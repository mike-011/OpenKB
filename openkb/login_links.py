"""Cut the login out of links before a typed line is written to disk (#843)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from openkb.url_ingest import has_login

if TYPE_CHECKING:
    from prompt_toolkit.history import FileHistory

# One link: it ends at a space, at a character that no URL holds, or at the next link.
_LINK_RE = re.compile(r'https?://(?:(?!https?://)[^\s"<>])+', re.IGNORECASE)


def _cut_login(match: re.Match[str]) -> str:
    link = match.group()
    while has_login(link):
        scheme, _, rest = link.partition("://")
        host = re.split(r"[/?#]", rest, maxsplit=1)[0]
        # A "/", "?" or "#" in the password ends the host early: then the "@" is further on.
        end = host.rfind("@") if "@" in host else rest.rfind("@")
        link = f"{scheme}://{rest[end + 1 :]}"
    return link


def without_logins(value: Any) -> Any:
    """``value`` (a string, or lists and dicts with strings) without logins in links."""
    if isinstance(value, str):
        return _LINK_RE.sub(_cut_login, value)
    if isinstance(value, list):
        return [without_logins(item) for item in value]
    if isinstance(value, dict):
        return {key: without_logins(item) for key, item in value.items()}
    return value


def login_free_history(path: Path) -> FileHistory:
    """The prompt's history file, written without logins.

    The running chat still recalls the line as it was typed.
    """
    from prompt_toolkit.history import FileHistory

    class _LoginFreeHistory(FileHistory):
        def store_string(self, string: str) -> None:
            super().store_string(without_logins(string))

    return _LoginFreeHistory(str(path))
