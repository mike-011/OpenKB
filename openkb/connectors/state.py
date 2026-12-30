"""Derived sync status in ``.openkb/connector-state.json``.

The file is not the wiki. Writes go through :func:`atomic_write_json` while
the exclusive ingest lock is held, and they do not open a mutation journal
of their own (taking the lock does run the existing journal recovery).

Each binding's row carries the sync counters, the error and
``last_sync_at``, plus ``versions`` — a map of remote object identity to
the provider version token (ETag / modifiedTime / eTag) of the copy the
last completed sync compiled. Sync uses it to skip unchanged objects and
to notice remote deletions; an empty string means the provider gave no
version and the object is always re-downloaded. ``not_processed`` maps the
identity of an object that is empty or has no text to that reason (#680).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import portalocker

from openkb.locks import atomic_write_json, kb_lock

LOCK_TIMEOUT_SECONDS = 30
BUSY_MESSAGE = (
    "knowledge base is busy (another `openkb add` or sync is running); retry when it finishes"
)

_COUNT_KEYS = ("added", "skipped", "updated", "failed", "removed")


# What holds the names and addresses that also stand in config.yaml or in the bucket.
_NAMES = ("provider", "location", "versions", "not_processed", "last_sync_at")


class SecretInStateError(ValueError):
    """Refused to persist a state document that contains a credential."""


class KbBusyError(TimeoutError):
    """The ingest lock was not free within the connector wait."""


def state_path(kb_dir: Path) -> Path:
    return kb_dir / ".openkb" / "connector-state.json"


def read_state(kb_dir: Path) -> dict[str, Any]:
    path = state_path(kb_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # also bytes that are no text
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def is_stale(provider: str, location: dict[str, str], entry: dict[str, Any] | None) -> bool:
    """True when the saved result describes a different binding than ``location``."""
    if not entry or not entry.get("last_sync_at"):
        return True
    return not describes(entry, provider, location)


def describes(entry: dict[str, Any], provider: str, location: dict[str, str]) -> bool:
    """Whether ``entry`` was saved for this place, and not for one the source had before."""
    return entry.get("provider") == provider and entry.get("location") == location


def _reject_secrets(row: dict[str, Any], secrets: list[str]) -> None:
    # Only the error is free text. A short key such as "minio" can also be a part of
    # the names of the source, the bucket and the objects, and those are no secret (#1099).
    document = [value for key, value in row.items() if key not in _NAMES]
    # json.dumps escapes quotes and non-ASCII characters, so scan both the
    # default (ascii) serialization and the readable one, and look for each
    # secret in raw AND JSON-escaped form (#246).
    payload = json.dumps(document)
    readable = json.dumps(document, ensure_ascii=False)
    for secret in secrets:
        if not secret:
            continue
        escaped = json.dumps(secret)[1:-1]
        for needle in (secret, escaped):
            if needle in payload or needle in readable:
                raise SecretInStateError(
                    "refusing to write connector state that contains a credential"
                )


def update_state(
    kb_dir: Path,
    name: str,
    entry: dict[str, Any] | None,
    *,
    secrets: list[str] | None = None,
    timeout: float | None = None,
    still_valid: Callable[[], bool] = lambda: True,
) -> None:
    """Insert, replace, or delete one binding's status under the ingest lock.

    ``entry is None`` deletes the key. ``timeout`` defaults to 30 seconds. Nothing is
    changed when ``still_valid``, asked under the lock, says no.
    """

    def mutate(data: dict[str, Any]) -> None:
        if not still_valid():
            return
        if entry is None:
            data.pop(name, None)
        else:
            data[name] = entry

    if entry is not None:
        _reject_secrets(entry, secrets or [])
    _mutate(kb_dir, mutate, timeout=timeout)


def note_started(
    kb_dir: Path,
    name: str,
    place: tuple[str, dict[str, str]],
    identity: str,
    still_valid: Callable[[], bool],
) -> None:
    """Call this before the document of ``identity`` is added or changes.

    A sync that is stopped after that leaves no version of an older text behind, also
    not one of another place that this source had (#1107). And the next sync knows the
    object, so it removes the document when the object is gone by then (#1123).
    ``place`` is the provider and the location of the source.
    """

    def is_noted(data: dict[str, Any]) -> bool:
        entry = data.get(name)
        if not isinstance(entry, dict):
            return False
        versions = entry.get("versions")
        known = versions.get(identity) if isinstance(versions, dict) else None
        # The row of another place gets no object of this one.
        return known == "" or (known is None and not describes(entry, *place))

    def mutate(data: dict[str, Any]) -> None:
        if is_noted(data) or not still_valid():
            return
        if not isinstance(data.get(name), dict):
            data[name] = fresh_entry(*place)
        if not isinstance(data[name].get("versions"), dict):
            data[name]["versions"] = {}
        data[name]["versions"][identity] = ""

    if not is_noted(read_state(kb_dir)):
        # Without a limit, as the add that follows: another one can hold the lock for long.
        with kb_lock(kb_dir / ".openkb", exclusive=True):
            _mutate(kb_dir, mutate, timeout=None)


def _mutate(
    kb_dir: Path,
    mutate,
    *,
    timeout: float | None,
) -> None:
    wait = LOCK_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        with kb_lock(kb_dir / ".openkb", exclusive=True, timeout=wait):
            data = read_state(kb_dir)
            mutate(data)
            atomic_write_json(state_path(kb_dir), data)
    except TimeoutError as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc
    except portalocker.exceptions.LockException as exc:
        raise KbBusyError(BUSY_MESSAGE) from exc


def fresh_entry(provider: str, location: dict[str, str]) -> dict[str, Any]:
    """A status row with zero counts, used when a sync produced no file results."""
    entry: dict[str, Any] = {
        "provider": provider,
        "location": location,
        "last_sync_at": None,
        "error": None,
    }
    for key in _COUNT_KEYS:
        entry[key] = 0
    return entry
