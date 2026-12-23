"""List-and-download interface shared by remote backends."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeVar

T = TypeVar("T")

# Largest remote file a connector writes to disk; a bigger one is rejected.
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024


class TransientError(Exception):
    """A retryable HTTP failure (throttle, timeout, 5xx)."""


class ProviderError(Exception):
    """A failure of one provider. Other providers still run."""


class AuthExpired(ProviderError):
    """The access token expired or was revoked in the middle of a run.

    Backends renew the token once and retry the request; a second
    :class:`AuthExpired` is a provider failure like any other.
    """


@dataclass(frozen=True)
class RemoteObject:
    """One remote file selected for ingest.

    ``locator`` is the provider's download handle (an S3 key is already in
    ``identity``; Drive stores a file id here). ``version`` is the
    provider's change token (S3 ETag, Drive modifiedTime, OneDrive eTag);
    an empty version is unknown and such an object is always downloaded.
    """

    identity: str
    name: str
    locator: str = ""
    version: str = ""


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
