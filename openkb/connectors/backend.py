"""List-and-download interface shared by remote backends."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeVar

from openkb import __version__

T = TypeVar("T")

# Largest remote file a connector writes to disk; a bigger one is rejected.
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
# The end of the error for an answer that is no complete listing.
NO_LISTING = "listing failed: the answer is not a list of files. Nothing was removed."
_REPO = "https://github.com/mike-011/OpenKB"


_MAX_PAGES = 10_000


class TransientError(Exception):
    """A retryable HTTP failure (throttle, timeout, 5xx).

    ``wait`` is how many seconds the server asks to wait before the next request.
    """

    def __init__(self, text: str, *, wait: object = None) -> None:
        super().__init__(text)
        # The header can also hold a date; that is rare, and the usual tries are made then.
        self.wait = int(wait) if isinstance(wait, str) and re.fullmatch(r"[0-9]{1,9}", wait) else 0


class ProviderError(Exception):
    """A failure of one provider. Other providers still run."""


class AuthExpired(ProviderError):
    """The access token expired or was revoked in the middle of a run.

    Backends renew the token once and retry the request; a second
    :class:`AuthExpired` is a provider failure like any other.
    """


def check_next_page(service: str, token: str, seen: set[str]) -> None:
    """Stop a listing that comes back to a page it had already, or that never ends."""
    if token in seen or len(seen) >= _MAX_PAGES:
        raise ProviderError(f"{service} listing failed: it has no end. Nothing was removed.")
    seen.add(token)


def missing_library(service: str, extra: str) -> ProviderError:
    """The error for a connector whose libraries (the extra ``extra``) are missing.

    Only a release file holds the built web interface; an installation from git
    replaces the package and removes it (#1008). The address of the file follows
    from a final version alone: the tag of ``0.7.0rc1`` is ``v0.7.0-rc1``.
    """
    if re.fullmatch(r"\d+\.\d+\.\d+", __version__):
        wheel = f"{_REPO}/releases/download/v{__version__}/openkb-{__version__}-py3-none-any.whl"
        how = f'Install it with: pip install "openkb[{extra}] @ {wheel}"'
    else:
        how = (
            f'In a source checkout, install it with: pip install -e ".[{extra}]". '
            f"If you installed a release file, install the same file again with the extra "
            f"{extra}: {_REPO}#install. "
            f'Or from git, WITHOUT the web interface: pip install "openkb[{extra}] @ '
            f'git+{_REPO}.git"'
        )
    return ProviderError(f"{service} support is not installed. {how}")


@dataclass(frozen=True)
class RemoteObject:
    """One remote file selected for ingest.

    ``locator`` is the provider's download handle (an S3 key is already in
    ``identity``; Drive stores a file id here). ``version`` is the
    provider's change token (S3 ETag, Drive modifiedTime, OneDrive eTag);
    an empty version is unknown and such an object is always downloaded.
    ``online_only`` is a file without content to download, such as a Google Doc.
    """

    identity: str
    name: str
    locator: str = ""
    version: str = ""
    online_only: bool = False


class ObjectBackend(Protocol):
    """List objects under a binding and download one of them."""

    def list_objects(self) -> list[RemoteObject]:
        """Return every object under the binding."""

    def download(self, obj: RemoteObject, dest: Path) -> None:
        """Write ``obj`` to ``dest``."""


def call_renewing_once(action: Callable[[], T], renew: Callable[[], None] | None) -> T:
    """Run ``action``; on :class:`AuthExpired` run ``renew`` once and retry.

    ``renew`` is expected to swap the caller's client for one built with a
    fresh access token. ``renew is None`` means the caller has no way to
    refresh, so the failure stands.
    """
    try:
        return action()
    except AuthExpired:
        if renew is None:
            raise
        renew()
        return action()
